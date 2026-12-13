"""Local auto captions: transcribe a draft's clips with Whisper (mlx-whisper on a Mac, faster-whisper on Windows)
and hand the result
to Draft.import_subtitles. Nothing is sent online.

Times: Whisper works on audio cut from the media file at the clip's source range; a word at t seconds into that
cut lands on the timeline at  target_start + t / speed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import capcut_writer as cw

import capcut_paths as cpaths
UV = cpaths.UV
WORK = Path(tempfile.gettempdir()) / "capcut-mcp-captions"
MODELS = {
    "small": "mlx-community/whisper-small-mlx",            # cached on this Mac; fast, rougher Vietnamese
    "medium": "mlx-community/whisper-medium-mlx",
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",  # best quality / speed balance (downloads ~1.6 GB once)
    "large-v3": "mlx-community/whisper-large-v3-mlx",
}
if cpaths.WINDOWS:  # faster-whisper model names (CTranslate2 weights from Hugging Face, downloaded once)
    MODELS = {"small": "small", "medium": "medium", "large-v3-turbo": "large-v3-turbo", "large-v3": "large-v3"}



class CaptionError(cw.WriteError):
    pass


def clips_with_sound(d: "cw.Draft", segment_ids: list[str] | None, track_index: int | None) -> list[dict[str, Any]]:
    segs: list[tuple[dict, dict]] = []
    if track_index is not None:
        if not 0 <= track_index < len(d.tracks) or d.tracks[track_index]["type"] not in ("video", "audio"):
            raise CaptionError(f"Track {track_index} is not a video or audio track.")
        segs = [(d.tracks[track_index], s) for s in d.tracks[track_index]["segments"]]
    for sid in segment_ids or []:
        t, s, _ = d.find_segment(sid)
        if t["type"] not in ("video", "audio"):
            raise CaptionError(f"Segment {sid} is a {t['type']} segment; captions need a clip with sound.")
        segs.append((t, s))
    if not segs:  # default: the main video track
        main = next((t for t in d.tracks if t["type"] == "video"), None)
        segs = [(main, s) for s in (main or {}).get("segments", [])]
    mats = d._mat_index()
    out = []
    for t, s in segs:
        kind, m = mats.get(s["material_id"], ("", {}))
        if kind not in ("videos", "audios") or m.get("type") == "photo" or not m.get("path"):
            continue
        if kind == "videos" and not m.get("has_audio", True):
            continue
        if d._is_curve_speed(s):
            raise CaptionError(f"Clip {s['id']} has a speed curve; caption it in CapCut or set a constant speed.")
        src = s.get("source_timerange") or {}
        out.append({"segment_id": s["id"], "path": m["path"], "src_start": (src.get("start") or 0) / cw.US,
                    "src_dur": (src.get("duration") or s["target_timerange"]["duration"]) / cw.US,
                    "start": s["target_timerange"]["start"] / cw.US,
                    "end": (s["target_timerange"]["start"] + s["target_timerange"]["duration"]) / cw.US,
                    "speed": float(s.get("speed") or 1.0),
                    "volume": float(s.get("volume", 1.0))})
    out = [c for c in out if c["volume"] > 0]  # muted clips are not what the viewer hears
    if not out:
        raise CaptionError("No clip with sound found to caption (photos, silent and muted clips are skipped).")
    return sorted(out, key=lambda c: c["start"])


def transcribe(clips: list[dict[str, Any]], model: str, language: str) -> dict[str, Any]:
    repo = MODELS.get(model, model)
    WORK.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    segments: list[dict[str, Any]] = []
    detected = None
    t0 = time.time()
    import capcut_whisper as cwh  # here, not at the top: capcut_whisper imports this module

    def cut(i: int) -> Path:  # one 16 kHz mono wav per clip; ffmpeg runs for all clips at once
        c = clips[i]
        wav = WORK / f"{stamp}-{i}.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{c['src_start']:.3f}", "-t", f"{c['src_dur']:.3f}",
                        "-i", c["path"], "-vn", "-ac", "1", "-ar", "16000", str(wav)], check=True, capture_output=True)
        return wav

    with ThreadPoolExecutor(max_workers=min(8, len(clips) or 1)) as ex:
        wavs = list(ex.map(cut, range(len(clips))))
    for i, c in enumerate(clips):
        wav = wavs[i]
        js = WORK / f"{stamp}-{i}.json"
        try:
            res = cwh.transcribe(wav, js, repo, language, "segments")  # model stays loaded between clips / calls
        except cwh.WhisperError as e:
            for w in wavs:
                w.unlink(missing_ok=True)
            raise CaptionError(f"Whisper failed on clip {c['segment_id']}: {e}") from None
        wav.unlink(missing_ok=True)
        js.unlink(missing_ok=True)
        detected = detected or res.get("language")

        def tl(t: float) -> float:  # cut-relative seconds -> timeline seconds, clamped to the clip
            return min(c["end"], max(c["start"], c["start"] + t / c["speed"]))

        for s in res["segments"]:
            if not s["text"].strip():
                continue
            segments.append({"start": tl(s["start"]), "end": tl(s["end"]), "text": s["text"].strip(),
                             "words": [{"word": w["word"], "start": tl(w["start"]), "end": tl(w["end"])}
                                       for w in s.get("words", [])]})
    out = WORK / f"{stamp}-captions.json"
    out.write_text(json.dumps({"segments": segments}, ensure_ascii=False), encoding="utf-8")
    return {"json": str(out), "segments": len(segments), "language": detected, "model": repo,
            "seconds": round(time.time() - t0, 1), "text": " ".join(s["text"] for s in segments)[:2000]}
