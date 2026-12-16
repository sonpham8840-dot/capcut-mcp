"""Keeps a long Claude session on the current MCP code.

Claude Code talks to this process over stdio; it runs the real server (server.py) as a child and passes every
JSON-RPC line through. Once a day (and at start) it runs capcut_update.update() (git fetch + fast-forward). When
the checkout's commit differs from the one the child started on (an update, or a manual git pull), it waits until
no request is in flight, restarts the child, replays the client's initialize handshake to it, and sends
notifications/tools/list_changed so the client reloads the tool list. A child that dies on its own is restarted
the same way (in-flight requests get an error). The session never has to be reopened for new code.

server.py hands over to this module when it is started directly (so the existing `uv run --script server.py`
registration needs no change); the child runs with CAPCUT_MCP_SUPERVISED=1 and does not update itself.
Settings: CAPCUT_MCP_UPDATE_HOURS (default 24), CAPCUT_MCP_AUTO_UPDATE=0 (no git pull; still restarts after a
manual pull), CAPCUT_MCP_SUPERVISOR=0 (run server.py directly, no restarts). This file itself is not reloaded:
a change here takes effect in the next session. Nothing but MCP traffic is written to stdout; logs go to stderr.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SERVER = HERE / "server.py"
CHILD_ENV = "CAPCUT_MCP_SUPERVISED"
INIT_ID = "capcut-supervisor-init"
IDLE_S = 3.0          # quiet time with nothing in flight before a restart
WATCH_S = 20.0        # how often the checkout's commit is compared
START_TIMEOUT_S = 180.0  # uv may install new dependencies on the first start after an update


def log(msg: str) -> None:
    sys.stderr.write(f"[capcut-supervisor {time.strftime('%H:%M:%S')}] {msg}\n")
    sys.stderr.flush()


def head() -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(HERE), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def child_cmd() -> list[str]:
    for uv in (os.environ.get("CAPCUT_MCP_UV"), shutil.which("uv"), "/opt/homebrew/bin/uv", "/usr/local/bin/uv",
               str(Path.home() / ".local/bin/uv"), str(Path.home() / ".cargo/bin/uv")):
        if uv and Path(uv).is_file():
            return [uv, "run", "--quiet", "--script", str(SERVER)]  # picks up dependency changes in the header
    return [sys.executable, str(SERVER)]


def _key(v: Any) -> str:
    return json.dumps(v, sort_keys=True)


class Supervisor:
    def __init__(self) -> None:
        self.out_lock = threading.Lock()      # writes to the client (our stdout)
        self.state = threading.Condition()    # everything below
        self.child: subprocess.Popen[bytes] | None = None
        self.generation = 0
        self.child_head: str | None = None
        self.ready = False                    # child has answered (replayed) initialize
        self.queue: list[bytes] = []          # client lines that arrived while the child was not ready
        self.pending_client: dict[str, Any] = {}   # client request ids waiting for the child's answer
        self.pending_server: set[str] = set()      # child request ids waiting for the client's answer
        self.init_line: bytes | None = None
        self.init_id: Any = None
        self.replay: list[bytes] = []         # notifications/initialized, logging/setLevel
        self.last_activity = time.monotonic()
        self.restarting = False
        self.closing = False
        self.crashes: list[float] = []
        self.restarts = 0

    # ------------------------------------------------------------------ child process
    def start_child(self) -> None:
        env = dict(os.environ, **{CHILD_ENV: "1"})
        self.child_head = head()
        self.child = subprocess.Popen(child_cmd(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None,
                                      cwd=str(HERE), env=env)
        self.generation += 1
        gen = self.generation
        threading.Thread(target=self.read_child, args=(self.child, gen), name=f"child-out-{gen}", daemon=True).start()
        log(f"server started (pid {self.child.pid}, commit {str(self.child_head)[:7]})")

    def to_child(self, line: bytes) -> None:
        child = self.child
        if child is None or child.stdin is None:
            return
        try:
            child.stdin.write(line if line.endswith(b"\n") else line + b"\n")
            child.stdin.flush()
        except (BrokenPipeError, OSError):
            pass  # the reader notices the exit

    def to_client(self, obj_or_line: Any) -> None:
        line = obj_or_line if isinstance(obj_or_line, bytes) else json.dumps(obj_or_line).encode()
        with self.out_lock:
            sys.stdout.buffer.write(line if line.endswith(b"\n") else line + b"\n")
            sys.stdout.buffer.flush()

    def read_child(self, child: subprocess.Popen[bytes], gen: int) -> None:
        assert child.stdout is not None
        for line in child.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                self.to_client(line)
                continue
            if not isinstance(msg, dict):
                self.to_client(line)
                continue
            mid = msg.get("id")
            with self.state:
                if mid == INIT_ID and "method" not in msg:  # answer to a replayed initialize: not the client's
                    self.ready = True
                    self.state.notify_all()
                    continue
                if "method" not in msg and mid is not None:
                    self.pending_client.pop(_key(mid), None)
                    if mid == self.init_id and isinstance(msg.get("result"), dict):
                        # so the client listens for notifications/tools/list_changed after a restart
                        caps = msg["result"].setdefault("capabilities", {})
                        tools = caps.setdefault("tools", {})
                        if isinstance(tools, dict):
                            tools["listChanged"] = True
                        line = json.dumps(msg).encode()
                        self.ready = True
                elif "method" in msg and mid is not None:
                    self.pending_server.add(_key(mid))
                self.last_activity = time.monotonic()
                self.state.notify_all()
            self.to_client(line)
        child.wait()
        self.on_child_exit(child, gen)

    def on_child_exit(self, child: subprocess.Popen[bytes], gen: int) -> None:
        with self.state:
            if self.closing or gen != self.generation or self.restarting:
                return  # planned stop
            lost = list(self.pending_client.items())
            self.pending_client.clear()
            self.pending_server.clear()
            now = time.monotonic()
            self.crashes = [t for t in self.crashes if now - t < 120] + [now]
            give_up = len(self.crashes) > 3
        log(f"server exited unexpectedly (code {child.returncode})")
        for _, mid in lost:
            self.to_client({"jsonrpc": "2.0", "id": mid, "error": {
                "code": -32603, "message": "The CapCut MCP server stopped while handling this request; it was "
                                           "restarted, try again."}})
        if give_up:
            log("server keeps exiting; giving up")
            os._exit(1)
        self.restart("crash")

    # ------------------------------------------------------------------ client side
    def read_client(self) -> None:
        for line in sys.stdin.buffer:
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                msg = None
            with self.state:
                if isinstance(msg, dict):
                    method, mid = msg.get("method"), msg.get("id")
                    if method == "initialize" and self.init_line is None:
                        self.init_line, self.init_id = line, mid
                    elif method == "notifications/initialized" or method == "logging/setLevel":
                        self.replay = [r for r in self.replay if json.loads(r).get("method") != method] + [line]
                    if method and mid is not None:
                        self.pending_client[_key(mid)] = mid
                    elif not method and mid is not None:
                        self.pending_server.discard(_key(mid))
                self.last_activity = time.monotonic()
                if self.restarting:  # the new child gets it after the replayed handshake
                    self.queue.append(line)
                    continue
            self.to_child(line)
        self.shutdown()

    # ------------------------------------------------------------------ restarts
    def idle(self) -> bool:
        return (not self.pending_client and not self.pending_server and not self.queue
                and time.monotonic() - self.last_activity >= IDLE_S)

    def restart(self, why: str) -> bool:
        with self.state:
            if self.restarting or self.closing:
                return False
            if why != "crash" and not self.idle():
                return False
            self.restarting = True
            self.ready = False
            old = self.child
        log(f"restarting the server ({why})")
        if old is not None and old.poll() is None:
            try:
                if old.stdin:
                    old.stdin.close()
                old.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                old.terminate()
                try:
                    old.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    old.kill()
        self.start_child()
        if self.init_line is not None:
            init = json.loads(self.init_line)
            init["id"] = INIT_ID
            self.to_child(json.dumps(init).encode())
            with self.state:
                if not self.state.wait_for(lambda: self.ready, timeout=START_TIMEOUT_S):
                    log("restarted server did not answer initialize")
            for r in self.replay:
                if json.loads(r).get("method") == "notifications/initialized":
                    self.to_child(r)
            for r in self.replay:
                if json.loads(r).get("method") != "notifications/initialized":
                    self.to_child(r)
        with self.state:
            queued, self.queue = self.queue, []
            self.restarting = False
            self.ready = True
            self.restarts += 1
        for line in queued:
            self.to_child(line)
        if self.init_line is not None:
            self.to_client({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
        self._write_status(why)
        return True

    def _write_status(self, why: str) -> None:
        try:
            import capcut_update
            st = capcut_update.status() or {}
            st["running_commit"] = str(self.child_head or "")[:7]
            st["restarted"] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "why": why, "count": self.restarts}
            capcut_update._write_raw(st)
        except Exception:  # noqa: BLE001 - status only
            pass

    def watch(self) -> None:
        hours = float(os.environ.get("CAPCUT_MCP_UPDATE_HOURS", "24") or 24)
        next_check = time.monotonic()  # check once right after start
        while not self.closing:
            if time.monotonic() >= next_check:
                next_check = time.monotonic() + max(hours, 0.1) * 3600
                try:
                    import capcut_update
                    st = capcut_update.update(supervised=True)
                    capcut_update.note_schedule(hours)
                    log(f"update check: {st.get('state')}")
                except Exception as e:  # noqa: BLE001
                    log(f"update check failed: {e}")
            now_head = head()
            if now_head and self.child_head and now_head != self.child_head:
                self.restart(f"code changed {self.child_head[:7]} -> {now_head[:7]}")
            time.sleep(WATCH_S if now_head == self.child_head else 1.0)

    def shutdown(self) -> None:
        with self.state:
            self.closing = True
            child = self.child
        if child is not None and child.poll() is None:
            try:
                if child.stdin:
                    child.stdin.close()
                child.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                child.terminate()
        os._exit(0)

    def run(self) -> None:
        self.start_child()
        threading.Thread(target=self.watch, name="update-watch", daemon=True).start()
        self.read_client()


def main() -> None:
    Supervisor().run()


if __name__ == "__main__":
    main()
