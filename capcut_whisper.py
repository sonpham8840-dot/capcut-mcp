"""A Whisper (mlx-whisper) process that stays up between calls, so the model is loaded once.

Starting mlx-whisper costs 5-15 s (import + model load) while transcribing a short clip takes well under a
second once loaded; captions and take search used to pay that start for every clip or every 6 files. The
worker runs in its own `uv run --with mlx-whisper` process (the MCP server's env has no mlx), takes one job
per line on stdin and exits on its own after IDLE_S without work, which frees its GPU memory.
"""

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path
from typing import Any

import capcut_captions as ccap

IDLE_S = 600

_WORKER = r"""
import json, select, sys
import mlx_whisper
idle = float(sys.argv[1])
print("ready", flush=True)
while True:
    r, _, _ = select.select([sys.stdin], [], [], idle)
    if not r:
        break  # idle: exit and free the model's memory
    line = sys.stdin.readline()
    if not line:
        break
    job = json.loads(line)
    try:
        res = mlx_whisper.transcribe(job["wav"], **job["kw"])
        if job["shape"] == "words":
            words = [{"w": w["word"].strip(), "s": round(w["start"], 3), "e": round(w["end"], 3),
                      "p": round(w.get("probability", 1.0), 3)}
                     for s in res["segments"] for w in s.get("words", []) if w["word"].strip()]
            out = {"language": res.get("language"), "text": res.get("text", "").strip(), "words": words}
        else:
            out = {"language": res.get("language"), "segments": [
                {"start": s["start"], "end": s["end"], "text": s["text"],
                 "words": [{"word": w["word"], "start": w["start"], "end": w["end"]} for w in s.get("words", [])]}
                for s in res["segments"]]}
        json.dump(out, open(job["out"], "w"), ensure_ascii=False)
        print("ok", flush=True)
    except Exception as e:
        print("err " + repr(e).replace("\n", " ")[:500], flush=True)
"""


class WhisperError(RuntimeError):
    pass


_LOCK = threading.Lock()
_PROC: subprocess.Popen | None = None


def _proc() -> subprocess.Popen:
    global _PROC
    if _PROC is not None and _PROC.poll() is None:
        return _PROC
    _PROC = subprocess.Popen([ccap.UV, "run", "--quiet", "--with", "mlx-whisper", "python", "-c", _WORKER,
                              str(IDLE_S)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, bufsize=1)
    first = _PROC.stdout.readline().strip() if _PROC.stdout else ""
    if first != "ready":
        _PROC.kill()
        _PROC = None
        raise WhisperError("Whisper worker failed to start (is mlx-whisper installable with uv?).")
    return _PROC


def transcribe(wav: Path, out: Path, repo: str, lang: str, shape: str = "segments",
               extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Transcribe one 16 kHz wav into `out` (JSON) and return it. shape: "segments" (captions) or "words"
    (take search). Restarts the worker once if it had exited (idle timeout or crash)."""
    kw: dict[str, Any] = {"path_or_hf_repo": repo, "word_timestamps": True, **(extra or {})}
    if lang and lang != "auto":
        kw["language"] = lang
    job = json.dumps({"wav": str(wav), "out": str(out), "kw": kw, "shape": shape}) + "\n"
    with _LOCK:
        for attempt in (1, 2):
            p = _proc()
            try:
                p.stdin.write(job)
                p.stdin.flush()
                reply = p.stdout.readline().strip()
            except (BrokenPipeError, OSError):
                reply = ""
            if reply == "ok":
                return json.loads(Path(out).read_text(encoding="utf-8"))
            if reply.startswith("err "):
                raise WhisperError(reply[4:])
            # empty reply: the worker went away (idle exit raced us, or it crashed); start a fresh one once
            global _PROC
            _PROC = None
        raise WhisperError("Whisper worker stopped while transcribing.")


def stop() -> None:
    global _PROC
    with _LOCK:
        if _PROC is not None and _PROC.poll() is None:
            _PROC.kill()
        _PROC = None
