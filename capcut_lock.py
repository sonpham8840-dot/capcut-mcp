"""Locks shared by every Claude session that runs this MCP server (each session = its own server process).

- UI lock: only one session drives CapCut's window at a time (open project, preview, export, quit, scroll ...).
- Draft lock: one write (load -> edit -> save) per draft at a time, so two sessions never overwrite each other.
- Last writer: who wrote each draft last, so a session is warned when another session edited the same draft recently.

Locks are flock()s on files in locks/; the OS frees them when a process dies, so they never go stale.
Inside one process they are re-entrant (a UI tool may call another UI helper)."""

from __future__ import annotations

import sys
if sys.platform == "win32":
    import msvcrt
    import psutil
else:
    import fcntl
import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

LOCK_DIR = Path(os.environ["CAPCUT_MCP_LOCKS"]) if os.environ.get("CAPCUT_MCP_LOCKS") else (
    (Path(os.environ["LOCALAPPDATA"]) / "CapCutMCP" if sys.platform == "win32"
     else Path(__file__).resolve().parent) / "locks")


def _lock(fd, release=False, shared=False):
    if sys.platform != "win32":
        flags = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(fd, fcntl.LOCK_UN if release else flags | fcntl.LOCK_NB)
        return
    os.lseek(fd, 65536, os.SEEK_SET)
    try:
        msvcrt.locking(fd, msvcrt.LK_UNLCK if release else msvcrt.LK_NBLCK, 1)
    except PermissionError as exc:
        raise BlockingIOError from exc
    finally:
        os.lseek(fd, 0, os.SEEK_SET)



RECENT_S = 15 * 60  # another session's write younger than this triggers a warning


class LockBusy(Exception):
    pass


def _me() -> dict[str, Any]:
    return {"pid": os.getpid(), "ppid": os.getppid()}


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        return psutil.pid_exists(pid)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class XLock:
    """Inter-process exclusive lock, re-entrant within the process."""

    def __init__(self, path: Path):
        self.path = path
        self.rlock = threading.RLock()
        self.depth = 0
        self.fd: int | None = None

    def holder(self) -> dict[str, Any] | None:
        """Who holds it right now (None when free)."""
        try:
            fd = os.open(self.path, os.O_RDWR)
        except FileNotFoundError:
            return None
        try:
            try:
                _lock(fd, shared=True)
                _lock(fd, release=True)
                return None  # nobody holds it exclusively
            except BlockingIOError:
                pass
            raw = os.read(fd, 4096).decode("utf-8", "replace")
        finally:
            os.close(fd)
        try:
            info = json.loads(raw)
        except ValueError:
            info = {}
        if info.get("since"):
            info["held_s"] = round(time.time() - info["since"], 1)
        return info or {"what": "?"}

    @contextmanager
    def hold(self, what: str, timeout_s: float) -> Iterator[None]:
        if not self.rlock.acquire(timeout=max(timeout_s, 0.01)):
            raise LockBusy(f"Another task in this session is still using it ({self.path.stem}).")
        try:
            if self.depth == 0:
                LOCK_DIR.mkdir(parents=True, exist_ok=True)
                fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
                deadline = time.monotonic() + timeout_s
                while True:
                    try:
                        _lock(fd)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            os.close(fd)
                            h = self.holder() or {}
                            raise LockBusy(
                                f"Another Claude session is using it: {h.get('what', '?')} "
                                f"(pid {h.get('pid', '?')}, for {h.get('held_s', '?')} s). Waited {timeout_s:.0f} s; "
                                "try again later.")
                        time.sleep(0.25)
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, json.dumps({**_me(), "what": what, "since": time.time()}).encode())
                self.fd = fd
            self.depth += 1
            try:
                yield
            finally:
                self.depth -= 1
                if self.depth == 0 and self.fd is not None:
                    try:
                        os.ftruncate(self.fd, 0)
                        _lock(self.fd, release=True)
                    finally:
                        os.close(self.fd)
                        self.fd = None
        finally:
            self.rlock.release()


UI = XLock(LOCK_DIR / "ui.lock")
_DRAFT_LOCKS: dict[str, XLock] = {}
_DL_GUARD = threading.Lock()


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name)[:120]


def draft_lock(folder: Path) -> XLock:
    key = _safe(folder.name)
    with _DL_GUARD:
        if key not in _DRAFT_LOCKS:
            _DRAFT_LOCKS[key] = XLock(LOCK_DIR / f"draft-{key}.lock")
        return _DRAFT_LOCKS[key]


# ---------------------------------------------------------------- last writer

def _last_path(folder: Path) -> Path:
    return LOCK_DIR / f"draft-{_safe(folder.name)}.last"


def _writers(folder: Path) -> dict[str, dict[str, Any]]:
    """{pid: {t, tool, ppid}} of sessions that wrote this draft within RECENT_S and are still running."""
    try:
        raw = json.loads(_last_path(folder).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict) or "pid" in raw:  # old single-writer format
        raw = {str(raw.get("pid")): raw} if isinstance(raw, dict) and raw.get("pid") else {}
    now = time.time()
    return {k: v for k, v in raw.items()
            if isinstance(v, dict) and now - float(v.get("t") or 0) <= RECENT_S and _alive(int(k))}


def other_writer(folder: Path) -> dict[str, Any] | None:
    """The most recent other live session that wrote this draft within RECENT_S, else None."""
    others = [(int(k), v) for k, v in _writers(folder).items() if int(k) != os.getpid()]
    if not others:
        return None
    pid, v = max(others, key=lambda kv: kv[1].get("t") or 0)
    return {"pid": pid, "seconds_ago": round(time.time() - float(v["t"])), "tool": v.get("tool")}


def note_write(folder: Path, tool: str = "") -> None:
    """Call while holding the draft's lock (read-modify-write of the writers file)."""
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    w = _writers(folder)
    w[str(os.getpid())] = {"t": time.time(), "tool": tool, "ppid": os.getppid()}
    tmp = _last_path(folder).with_suffix(".tmp")
    tmp.write_text(json.dumps(w))
    tmp.replace(_last_path(folder))


def status() -> dict[str, Any]:
    """UI lock holder + drafts being written now / written recently by other live sessions."""
    out: dict[str, Any] = {"this_session_pid": os.getpid(), "ui": UI.holder()}
    busy, recent = [], []
    if LOCK_DIR.exists():
        for f in LOCK_DIR.glob("draft-*.lock"):
            h = XLock(f).holder()
            if h:
                busy.append({"draft": f.stem[6:], **h})
        for f in LOCK_DIR.glob("draft-*.last"):
            name = f.stem[6:]
            for k, v in _writers(LOCK_DIR / name).items():
                recent.append({"draft": name, "pid": int(k), "seconds_ago": round(time.time() - float(v["t"])),
                               "tool": v.get("tool"), "this_session": int(k) == os.getpid()})
    out["drafts_being_written"] = busy
    out["recent_writes"] = sorted(recent, key=lambda r: r["seconds_ago"])
    return out
