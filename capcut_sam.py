"""One lazy SAM process per MCP session, shared by tracking and Brush masks."""

from __future__ import annotations

import atexit
import json
import select
import subprocess
import threading
from pathlib import Path

IDLE_S = 300
_TIMEOUT_S = 3600
_LOCK = threading.Lock()
_PROC: subprocess.Popen | None = None
_COMMAND: tuple[str, ...] | None = None


class SamError(RuntimeError):
    pass


def _stop() -> None:
    global _PROC
    if _PROC is None:
        return
    if _PROC.poll() is None:
        _PROC.kill()
    _PROC.wait()
    _PROC.stdin.close()
    _PROC.stdout.close()
    _PROC = None


def stop() -> None:
    with _LOCK:
        _stop()


atexit.register(stop)


def run(python: Path, script: Path, **job) -> dict:
    global _PROC, _COMMAND
    command = (str(python), str(script), "--worker", str(IDLE_S))
    payload = json.dumps(job) + "\n"
    with _LOCK:
        for _ in range(2):
            try:
                if _PROC is None or _PROC.poll() is not None or _COMMAND != command:
                    _stop()
                    _PROC = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
                    _COMMAND = command
                _PROC.stdin.write(payload)
                _PROC.stdin.flush()
                if not select.select([_PROC.stdout], [], [], _TIMEOUT_S)[0]:
                    _stop()
                    raise SamError("SAM worker timed out.")
                reply = _PROC.stdout.readline()
                if reply:
                    message = json.loads(reply)
                    if "error" in message:
                        raise SamError(message["error"])
                    return message["result"]
            except (OSError, ValueError, KeyError):
                pass
            _stop()
        raise SamError("SAM worker stopped while tracking. Check the tracker environment and available memory.")
