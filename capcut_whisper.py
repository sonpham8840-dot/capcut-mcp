"""A Whisper process that stays up between calls, so the model is loaded once (mlx-whisper on macOS,
faster-whisper on Windows: CUDA when an NVIDIA GPU is there, else CPU).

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
import capcut_paths as cpaths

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


# Windows: faster-whisper (CTranslate2). stdin cannot be select()ed on Windows, so a reader thread feeds a queue.
# CUDA 12 runtime DLLs come from the nvidia-* wheels; without a usable GPU the worker falls back to CPU int8.
_WORKER_WIN = r"""
import json, os, queue, sys, threading
idle = float(sys.argv[1])
for b in filter(None, os.environ.get("CAPCUT_CUDA_DLLS", "").split(os.pathsep)):
    if os.path.isdir(b):
        os.add_dll_directory(b)
        os.environ["PATH"] = b + os.pathsep + os.environ.get("PATH", "")
for mod in ("nvidia.cublas", "nvidia.cudnn", "nvidia.cuda_runtime"):
    try:
        m = __import__(mod, fromlist=["x"])
        for base in list(getattr(m, "__path__", [])):
            b = os.path.join(base, "bin")
            if os.path.isdir(b):
                os.add_dll_directory(b)
                os.environ["PATH"] = b + os.pathsep + os.environ.get("PATH", "")
    except Exception:
        pass
from faster_whisper import WhisperModel
NAMES = {"whisper-small": "small", "whisper-medium": "medium", "whisper-large-v3-turbo": "large-v3-turbo",
         "whisper-large-v3": "large-v3", "turbo": "large-v3-turbo"}
models = {}
def load(name):
    base = name.split("/")[-1].removesuffix("-mlx")
    name = NAMES.get(base, name) if name.startswith("mlx-community/") or base in NAMES else name
    if name not in models:
        try:
            models[name] = (WhisperModel(name, device="cuda", compute_type="float16"), "cuda")
        except Exception:
            models[name] = (WhisperModel(name, device="cpu", compute_type="int8"), "cpu")
    return models[name]
def audio(path):
    # 16 kHz mono wav written by our ffmpeg cut: read it directly (faster-whisper's PyAV path breaks on PyAV 15+)
    import wave
    import numpy as np
    try:
        with wave.open(path, "rb") as w:
            if w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2:
                return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
    except (wave.Error, OSError):
        pass
    return path
q = queue.Queue()
def reader():
    for line in sys.stdin:
        q.put(line)
    q.put(None)
threading.Thread(target=reader, daemon=True).start()
print("ready", flush=True)
while True:
    try:
        line = q.get(timeout=idle)
    except queue.Empty:
        break  # idle: exit and free the model's memory
    if line is None:
        break
    job = json.loads(line)
    try:
        kw = dict(job["kw"])
        model, device = load(kw.pop("path_or_hf_repo"))
        try:
            segs, info = model.transcribe(audio(job["wav"]), **kw)
            segs = list(segs)
        except RuntimeError as e:  # CUDA libraries present but unusable: retry this job on the CPU
            if device != "cuda":
                raise
            from faster_whisper import WhisperModel as WM
            key = [k for k, v in models.items() if v[0] is model][0]
            models[key] = (WM(key, device="cpu", compute_type="int8"), "cpu")
            segs, info = models[key][0].transcribe(audio(job["wav"]), **kw)
            segs = list(segs)
        if job["shape"] == "words":
            words = [{"w": w.word.strip(), "s": round(w.start, 3), "e": round(w.end, 3),
                      "p": round(w.probability if w.probability is not None else 1.0, 3)}
                     for s in segs for w in (s.words or []) if w.word.strip()]
            out = {"language": info.language, "text": "".join(s.text for s in segs).strip(), "words": words}
        else:
            out = {"language": info.language, "segments": [
                {"start": s.start, "end": s.end, "text": s.text,
                 "words": [{"word": w.word, "start": w.start, "end": w.end} for w in (s.words or [])]}
                for s in segs]}
        with open(job["out"], "w", encoding="utf-8") as fh:
            json.dump(out, fh, ensure_ascii=False)
        print("ok", flush=True)
    except Exception as e:
        print("err " + repr(e).replace("\n", " ")[:500], flush=True)
"""
WIN_DEPS = ["faster-whisper>=1.1"]
WIN_CUDA_DEPS = ["nvidia-cublas-cu12", "nvidia-cudnn-cu12>=9,<10"]  # ~1 GB; skipped when torch's copies are there


def _torch_cuda_dlls() -> str | None:
    """CUDA 12 + cuDNN 9 DLLs that the tracker's torch (windows/setup-tracker.ps1) already has: faster-whisper
    can load the same ones instead of downloading the nvidia-* wheels again."""
    import os
    lib = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "CapCutMCP" / "venv-tracker" / "Lib" / "site-packages" / "torch" / "lib"
    return str(lib) if (lib / "cudnn64_9.dll").is_file() and (lib / "cublas64_12.dll").is_file() else None


def _command() -> list[str]:
    if cpaths.WINDOWS:
        deps = [a for d in WIN_DEPS + ([] if _torch_cuda_dlls() else WIN_CUDA_DEPS) for a in ("--with", d)]
        return [ccap.UV, "run", "--quiet", "--no-project", "--python", "3.12", *deps, "python", "-c", _WORKER_WIN,
                str(IDLE_S)]
    return [ccap.UV, "run", "--quiet", "--with", "mlx-whisper", "python", "-c", _WORKER, str(IDLE_S)]


class WhisperError(RuntimeError):
    pass


_LOCK = threading.Lock()
_PROC: subprocess.Popen | None = None


def _proc() -> subprocess.Popen:
    global _PROC
    if _PROC is not None and _PROC.poll() is None:
        return _PROC
    env = None
    flags = 0
    if cpaths.WINDOWS:
        import os
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "CAPCUT_CUDA_DLLS": _torch_cuda_dlls() or ""}
        flags = 0x08000000  # CREATE_NO_WINDOW
    # the first start downloads the packages (and, per model, the weights): give it time
    _PROC = subprocess.Popen(_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, bufsize=1, encoding="utf-8", env=env, creationflags=flags)
    first = _PROC.stdout.readline().strip() if _PROC.stdout else ""
    if first != "ready":
        _PROC.kill()
        _PROC = None
        what = "faster-whisper" if cpaths.WINDOWS else "mlx-whisper"
        raise WhisperError(f"Whisper worker failed to start (is {what} installable with uv at {ccap.UV}?).")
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
