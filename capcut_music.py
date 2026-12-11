"""Measure music tracks to choose a background bed: tempo, loudness, energy over time, intro length, lyrics,
and where to start the track so a video of a given length gets full energy from the first frame and the track
does not run out. Runs librosa in its own uv process (the server env has no librosa), one process for all
tracks, in parallel across cores.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import capcut_captions as ccap

_SCRIPT = r'''
import json, os, sys
from concurrent.futures import ProcessPoolExecutor
import numpy as np

def one(args):
    path, video_s = args
    import librosa
    import subprocess
    sr = 22050
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"],
                       capture_output=True)
    if r.returncode != 0 or not r.stdout:
        return {"path": path, "error": (r.stderr or b"").decode(errors="ignore")[-200:] or "no audio"}
    y = np.frombuffer(r.stdout, dtype=np.float32).copy()
    dur = len(y) / sr
    tempo, beats = librosa.beat.beat_track(y=y, sr=sr)
    tempo = float(np.atleast_1d(tempo)[0])
    bt = librosa.frames_to_time(beats, sr=sr)
    hop = sr // 2                                   # energy every 0.5 s
    n = max(1, len(y) // hop)
    rms = np.sqrt((y[:n * hop].reshape(n, hop) ** 2).mean(axis=1) + 1e-12)
    db = 20 * np.log10(rms)
    full = np.percentile(db, 80)
    loud = db >= full - 6
    intro = float(np.argmax(loud) * 0.5) if loud.any() else 0.0
    cent = float(librosa.feature.spectral_centroid(y=y[: sr * 60], sr=sr).mean())
    onset_rate = float(len(librosa.onset.onset_detect(y=y[: sr * 60], sr=sr)) / min(60, dur))
    # 4 s energy summary (dB below the track's 80th percentile, 0 = full)
    step = 8
    curve = [round(float(db[i:i + step].mean() - full), 1) for i in range(0, n, step)]
    best = None
    if video_s and dur > video_s:
        cands = [t for t in bt if t + video_s <= dur - 0.5] or [0.0]
        def score(t):
            a, b = int(t / 0.5), int((t + video_s) / 0.5)
            w = db[a:b]
            if len(w) == 0:
                return -1e9
            # full from the first second, few dips, a little room left after the video ends
            start_full = (db[a:a + 4] >= full - 6).mean()
            return (w >= full - 6).mean() + 0.5 * start_full - 0.02 * w.std() - 0.002 * t
        best = round(float(max(cands, key=score)), 2)
    return {"path": path, "duration_s": round(dur, 2), "bpm": round(tempo, 1), "beats": len(bt),
            "intro_s": intro, "brightness_hz": round(cent), "onsets_per_s": round(onset_rate, 2),
            "energy_4s_db": curve, "best_start_s": best}

if __name__ == "__main__":
    jobs = json.loads(sys.argv[1])
    if len(jobs) <= 1:
        out = [one(j) for j in jobs]
    else:
        workers = min(3, len(jobs), os.cpu_count() or 2)
        try:
            with ProcessPoolExecutor(max_workers=workers) as ex:
                out = list(ex.map(one, jobs))
        except Exception:
            out = [one(j) for j in jobs]
    print(json.dumps(out))
'''


class MusicError(RuntimeError):
    pass


def analyze(paths: list[str], video_s: float | None) -> list[dict[str, Any]]:
    jobs = [[p, video_s] for p in paths]
    # a process pool needs a real script file (spawn re-imports __main__), not python -c
    script = Path(tempfile.gettempdir()) / "capcut-mcp-music.py"
    if not script.exists() or script.read_text() != _SCRIPT:
        script.write_text(_SCRIPT)
    r = subprocess.run([ccap.UV, "run", "--quiet", "--python", "3.11", "--with", "librosa<1.0", "python", str(script), json.dumps(jobs)],
                       capture_output=True, text=True, timeout=1200)
    if r.returncode != 0:
        raise MusicError(f"Music analysis failed (exit {r.returncode}): {(r.stderr or '').strip()[-500:]}")
    return json.loads(r.stdout.strip().splitlines()[-1])


def lufs(path: str) -> float | None:
    r = subprocess.run(["ffmpeg", "-v", "info", "-nostats", "-i", path, "-vn", "-af", "ebur128", "-f", "null", "-"],
                       capture_output=True, text=True)
    for line in reversed(r.stderr.splitlines()):
        line = line.strip()
        if line.startswith("I:") and "LUFS" in line:
            try:
                return float(line.split()[1])
            except (IndexError, ValueError):
                return None
    return None


def lyrics(path: str, model: str = "large-v3-turbo") -> dict[str, Any]:
    """Words per minute Whisper hears in the track (cached like source transcripts)."""
    import capcut_takes as ctake
    r = ctake.transcribe([Path(path)], model, "auto", 600)
    tr = r["transcripts"].get(str(Path(path))) or {}
    words = tr.get("words") or []
    if not words:
        return {"lyrics": False, "words_per_min": 0}
    # Whisper fills instrumental music with stock phrases ("Thank you.", "Cảm ơn các bạn đã theo dõi"):
    # sung words are varied, those are not
    toks = [ctake.plain(w["w"]) for w in words]
    distinct = len(set(toks)) / max(1, len(toks))
    real = [w for w, t in zip(words, toks) if t not in ("thank", "you", "thanks", "so", "much", "bye", "music")]
    span = max(1.0, words[-1]["e"] - words[0]["s"])
    wpm = round(len(real) / span * 60, 1)
    sung = wpm >= 15 and distinct > 0.25
    out = {"lyrics": sung, "words_per_min": wpm}
    if sung:
        out.update(language=tr.get("language"), sample=" ".join(w["w"] for w in real[:12]))
    return out
