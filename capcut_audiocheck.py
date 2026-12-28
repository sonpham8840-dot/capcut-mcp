"""Audio QC for a CapCut draft: rebuild the timeline's sound with ffmpeg (clip volume, fades, speed, volume
keyframes, channel mapping, mutes), then measure loudness (EBU R128 / LUFS), true peak, clipping, voice vs music
balance, loud SFX and dead air. Can also measure an exported file.

Stems: voice (sound of video clips, extracted video sound, voiceover), music (music clips / long audio),
sfx (short sounds), other. The mix = sum of the stems, as CapCut adds clips without auto-ducking."""

from __future__ import annotations

import math
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

import capcut_writer as cw

SR = 48000
US = 1_000_000
FRAME = 0.1  # ebur128 framelog step (s)


class CheckError(Exception):
    pass


# ---------------------------------------------------------------- collect clips

def _mats(d: cw.Draft) -> dict[str, tuple[str, dict[str, Any]]]:
    out = {}
    for k, v in d.materials.items():
        if isinstance(v, list):
            for m in v:
                if isinstance(m, dict) and "id" in m:
                    out[m["id"]] = (k, m)
    return out


def _resolve_path(d: cw.Draft, p: str) -> str:
    # a function: in a replacement text the backslashes of a Windows path would be escapes
    return re.sub(r"##_draftpath_placeholder_[0-9A-Fa-f-]+_##", lambda _: str(d.folder), p or "")


def collect(d: cw.Draft, kinds: dict[str, str] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Every clip that makes sound, with what is needed to rebuild it. Returns (clips, notes)."""
    mats = _mats(d)
    total = int(d.data.get("duration") or 0)
    notes: set[str] = set()
    clips = []
    video_paths = set()
    for t in d.tracks:
        if t["type"] == "video":
            for s in t["segments"]:
                m = mats.get(s["material_id"], ("", {}))[1]
                if m.get("type") == "video":
                    video_paths.add(m.get("path"))
    for ti, t in enumerate(d.tracks):
        if t["type"] not in ("video", "audio"):
            continue
        attr = int(t.get("attribute") or 0)
        muted_track = bool(attr & 1) or (t["type"] == "audio" and bool(attr & 2))
        for s in t["segments"]:
            if s.get("visible") is False:
                continue
            kind_m, m = mats.get(s["material_id"], ("", {}))
            if t["type"] == "video":
                if m.get("type") != "video" or not m.get("has_audio", True) or m.get("has_sound_separated"):
                    continue
                kind = "voice"
            else:
                at = m.get("type")
                dur = s["target_timerange"]["duration"]
                if at in ("video_original_sound", "record", "text_to_audio"):
                    kind = "voice"
                elif at == "music":
                    kind = "music"
                elif at == "sound":
                    kind = "sfx" if dur < 8 * US else "music"
                elif at == "extract_music" and (m.get("path") in video_paths or Path(m.get("path") or "").suffix.lower()
                                                in (".mp4", ".mov", ".m4v", ".mxf", ".mts")):
                    kind = "voice"
                else:
                    kind = "music" if total and dur >= 0.4 * total else ("sfx" if dur < 4 * US else "other")
            if kinds and s["id"] in kinds:
                kind = kinds[s["id"]]
            vol = float(s.get("volume", 1.0))
            if muted_track or vol <= 0:
                continue
            path = _resolve_path(d, m.get("path") or "")
            src, tr = s["source_timerange"], s["target_timerange"]
            src_start = int(src.get("start") or 0)
            refs = [mats.get(r) for r in s.get("extra_material_refs", [])]
            fi = fo = 0
            gain_db = 0.0
            chmap = 0
            for r in refs:
                if not r:
                    continue
                k, rm = r
                if k == "audio_fades":
                    fi, fo = int(rm.get("fade_in_duration") or 0), int(rm.get("fade_out_duration") or 0)
                elif k == "loudnesses" and rm.get("enable") and rm.get("loudness_param"):
                    gain_db = float(rm.get("target_loudness") or 0) - float(rm["loudness_param"].get("avg_loudness") or 0)
                    notes.add("Normalize loudness is on for some clips: applied as target minus the clip's measured "
                              "loudness (approximation of CapCut's processing).")
                elif k == "sound_channel_mappings" and rm.get("is_config_open"):
                    chmap = int(rm.get("audio_channel_mapping") or 0)
                elif k == "vocal_separations" and int(rm.get("choice") or 0) and rm.get("production_path"):
                    alt = Path(_resolve_path(d, rm["production_path"]))
                    mm = re.search(r"_(\d+)_(\d+)\.wav$", alt.name)
                    if alt.exists() and mm:
                        path = str(alt)
                        src_start -= int(mm.group(1))
                        notes.add("Some clips use CapCut's processed voice (Isolate / remove vocals): measured from "
                                  "CapCut's processed file.")
                    else:
                        notes.add("Some clips use Isolate voice / Remove vocals, but CapCut's processed file is "
                                  "missing: measured from the original sound.")
                elif k in ("audio_effects",):
                    notes.add("Voice effects are not rebuilt (measured without them).")
                elif k == "realtime_denoises" and rm.get("is_denoise"):
                    notes.add("Noise reduction is not rebuilt (measured without it).")
            if d._is_curve_speed(s) if hasattr(d, "_is_curve_speed") else False:
                notes.add("Clips with a speed curve are measured at their average speed.")
            speed = float(s.get("speed") or 1.0)
            kf = []
            for c in s.get("common_keyframes") or []:
                if c.get("property_type") == "KFTypeVolume":
                    for k_ in c.get("keyframe_list") or []:
                        tt = (int(k_.get("time_offset") or 0) - int(src.get("start") or 0)) / speed / US
                        kf.append((max(0.0, tt), float((k_.get("values") or [vol])[0])))
            if not path or not Path(path).exists():
                notes.add("Some clips' files are missing and were skipped (see missing_files).")
                clips.append({"segment_id": s["id"], "kind": kind, "missing": path or "(no path)"})
                continue
            clips.append({
                "segment_id": s["id"], "track": ti, "kind": kind,
                "name": m.get("name") or m.get("material_name") or Path(path).name, "path": path,
                "src_start": src_start / US, "src_dur": int(src["duration"]) / US, "speed": speed,
                "tl_start": int(tr["start"]) / US, "tl_dur": int(tr["duration"]) / US,
                "volume": vol, "fade_in": fi / US, "fade_out": fo / US, "kf": sorted(kf),
                "gain_db": gain_db, "chmap": chmap,
            })
    return clips, sorted(notes)


# ---------------------------------------------------------------- render

def _atempo(speed: float) -> list[str]:
    out = []
    while speed > 2.0:
        out.append("atempo=2.0")
        speed /= 2.0
    while speed < 0.5:
        out.append("atempo=0.5")
        speed /= 0.5
    if abs(speed - 1.0) > 1e-4:
        out.append(f"atempo={speed:.6f}")
    return out


def _vol_expr(c: dict[str, Any]) -> str:
    g = 10 ** (c["gain_db"] / 20)
    if not c["kf"]:
        return f"volume={c['volume'] * g:.6f}"
    pts = c["kf"]
    expr = f"{pts[-1][1] * g:.6f}"
    for (t0, v0), (t1, v1) in reversed(list(zip(pts, pts[1:]))):
        seg = f"{v0 * g:.6f}+({(v1 - v0) * g:.6f})*(t-{t0:.4f})/{max(t1 - t0, 1e-4):.4f}"
        expr = f"if(lt(t\\,{t1:.4f})\\,{seg}\\,{expr})"
    expr = f"if(lt(t\\,{pts[0][0]:.4f})\\,{pts[0][1] * g:.6f}\\,{expr})"
    return f"volume='{expr}':eval=frame"


def _render_clip(c: dict[str, Any]) -> np.ndarray:
    """One clip as it sounds on the timeline (volume, fades, speed, keyframes), from its own start: (frames, 2)."""
    f = [f"aresample={SR}", "aformat=sample_fmts=fltp:channel_layouts=stereo"]
    if c["chmap"] == 1:
        f.append("pan=stereo|c0=c0|c1=c0")
    elif c["chmap"] == 2:
        f.append("pan=stereo|c0=c1|c1=c1")
    f += _atempo(c["speed"])
    f += [f"atrim=duration={c['tl_dur']:.6f}", "asetpts=PTS-STARTPTS", _vol_expr(c)]
    if c["fade_in"] > 0:
        f.append(f"afade=t=in:st=0:d={c['fade_in']:.4f}")
    if c["fade_out"] > 0:
        f.append(f"afade=t=out:st={max(0.0, c['tl_dur'] - c['fade_out']):.4f}:d={c['fade_out']:.4f}")
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-ss", f"{c['src_start']:.6f}",
                        "-t", f"{c['src_dur'] + 0.05:.6f}", "-i", c["path"], "-map", "0:a:0", "-af", ",".join(f),
                        "-f", "f32le", "-ac", "2", "-ar", str(SR), "-"], capture_output=True)
    if r.returncode != 0:
        raise CheckError(f"ffmpeg could not read {Path(c['path']).name}: "
                         + r.stderr.decode("utf-8", "replace").strip()[-400:])
    return np.frombuffer(r.stdout, dtype=np.float32).reshape(-1, 2)


def render(clips: list[dict[str, Any]], total_s: float, out_dir: Path) -> dict[str, Path]:
    """Rebuild each clip with ffmpeg (in parallel), place it at its timeline start and sum per kind (stems) and
    overall (mix). Files are raw float32 stereo 48 kHz."""
    from concurrent.futures import ThreadPoolExecutor
    live = [c for c in clips if "path" in c]
    if not live:
        raise CheckError("This draft has no clips with sound.")
    n = int(round(total_s * SR))
    kinds = sorted({c["kind"] for c in live})
    bufs = {k: np.memmap(out_dir / f"{k}.f32", dtype=np.float32, mode="w+", shape=(n, 2)) for k in kinds + ["mix"]}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for c, a in zip(live, ex.map(_render_clip, live)):
            off = int(round(c["tl_start"] * SR))
            m = max(0, min(len(a), n - off))
            if m:
                bufs[c["kind"]][off:off + m] += a[:m]
                bufs["mix"][off:off + m] += a[:m]
    outs = {}
    for k, b in bufs.items():
        b.flush()
        outs[k] = out_dir / f"{k}.f32"
    del bufs
    return outs


def decode_file(path: str, out_dir: Path) -> Path:
    p = out_dir / "mix.f32"
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y", "-i", path, "-vn",
                        "-f", "f32le", "-ac", "2", "-ar", str(SR), str(p)], capture_output=True, text=True)
    if r.returncode != 0 or not p.exists() or p.stat().st_size == 0:
        raise CheckError(f"Could not read the sound of {path}: {r.stderr.strip()[-400:]}")
    return p


# ---------------------------------------------------------------- measure

_NUM = r"(-?(?:inf|nan|[\d.]+))"
_FRAME_RE = re.compile(r"t:\s*([\d.]+)\s+TARGET:.*?M:\s*" + _NUM + r"\s+S:\s*" + _NUM)


def _f(x: str) -> float:
    v = float(x)
    return -120.0 if not math.isfinite(v) else v


def ebur128(raw: Path) -> dict[str, Any]:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-f", "f32le", "-ar", str(SR), "-ac", "2",
                        "-i", str(raw), "-af", "ebur128=peak=true:framelog=info", "-f", "null", "-"],
                       capture_output=True, text=True)
    err = r.stderr
    m_, s_ = [], []
    for line in err.splitlines():
        mm = _FRAME_RE.search(line)
        if mm:
            m_.append(_f(mm.group(2)))
            s_.append(_f(mm.group(3)))
    summ = err[err.rfind("Summary:"):] if "Summary:" in err else ""

    def grab(pat: str) -> float | None:
        x = re.search(pat, summ, re.S)
        return float(x.group(1)) if x else None
    return {"I": grab(r"I:\s*(-?[\d.]+|-inf) LUFS"), "LRA": grab(r"LRA:\s*([\d.]+) LU"),
            "TP": grab(r"True peak:\s*Peak:\s*(-?[\d.]+|-inf) dBFS"),
            "M": np.array(m_, dtype=np.float32), "S": np.array(s_, dtype=np.float32)}


def _ranges(mask: np.ndarray, step: float, min_len: float, merge_gap: float = 0.3) -> list[list[float]]:
    out: list[list[float]] = []
    idx = np.flatnonzero(mask)
    if not len(idx):
        return out
    start = prev = idx[0]
    for i in idx[1:]:
        if (i - prev) * step > merge_gap:
            out.append([start * step, (prev + 1) * step])
            start = i
        prev = i
    out.append([start * step, (prev + 1) * step])
    return [[round(float(a), 2), round(float(b), 2)] for a, b in out if b - a >= min_len]


def _peaks(raw: Path) -> dict[str, Any]:
    """Sample peak, samples over full scale (they clip on export), and flat-topped runs (clipped at recording)."""
    x = np.memmap(raw, dtype=np.float32, mode="r")
    n = len(x) // 2
    peak = 0.0
    over_t: list[float] = []
    flat_t: list[float] = []
    chunk = SR * 2 * 20
    for off in range(0, len(x), chunk):
        a = np.abs(np.asarray(x[off:off + chunk]))
        if not len(a):
            break
        peak = max(peak, float(a.max()))
        o = np.flatnonzero(a > 1.0)
        if len(o):
            over_t += list(((off + o) // 2 / SR)[:: max(1, len(o) // 200)])
        # flat tops: 4+ equal consecutive samples per channel with |x| >= 0.5
        for ch in (0, 1):
            c = a[ch::2]
            if len(c) < 4:
                continue
            same = (c[1:] == c[:-1]) & (c[1:] >= 0.5)
            run = same[:-2] & same[1:-1] & same[2:]
            hits = np.flatnonzero(run)
            if len(hits):
                flat_t += list(((off // 2) + hits) / SR)[:: max(1, len(hits) // 200)]
    x._mmap.close()  # type: ignore[attr-defined]

    def spans(ts: list[float]) -> list[list[float]]:
        if not ts:
            return []
        ts = sorted(ts)
        out = [[ts[0], ts[0]]]
        for t in ts[1:]:
            if t - out[-1][1] <= 0.5:
                out[-1][1] = t
            else:
                out.append([t, t])
        return [[round(float(a), 2), round(float(b) + 0.05, 2)] for a, b in out][:20]
    return {"sample_peak_dbfs": round(20 * math.log10(peak), 2) if peak > 0 else None,
            "over_full_scale_at": spans(over_t), "flat_tops_at": spans(flat_t), "duration_s": n / SR}


def _db(x: float | None) -> float | None:
    return None if x is None or not math.isfinite(x) else round(x, 1)


def analyse(raws: dict[str, Path], clips: list[dict[str, Any]], target_lufs: float, max_true_peak: float,
            music_gap_lu: float, is_file: bool = False) -> dict[str, Any]:
    # every stem's loudness pass is its own ffmpeg run: start them all at once
    with ThreadPoolExecutor(max_workers=len(raws) + 2) as ex:
        loud_f = {k: ex.submit(ebur128, p) for k, p in raws.items()}
        peak_f = {k: ex.submit(_peaks, raws[k]) for k in ("mix", "voice") if k in raws}
        loud = {k: f.result() for k, f in loud_f.items()}
        peaks = {k: f.result() for k, f in peak_f.items()}
    mix = loud["mix"]
    pk = peaks["mix"]
    res: dict[str, Any] = {
        "mix": {"integrated_lufs": _db(mix["I"]), "loudness_range_lu": _db(mix["LRA"]),
                "true_peak_dbtp": _db(mix["TP"]), "sample_peak_dbfs": pk["sample_peak_dbfs"],
                "max_short_term_lufs": _db(float(mix["S"].max())) if len(mix["S"]) else None,
                "duration_s": round(pk["duration_s"], 2)},
    }
    issues: list[dict[str, Any]] = []
    fixes: list[str] = []
    I, TP = mix["I"], mix["TP"]
    if I is not None and math.isfinite(I):
        delta = target_lufs - I
        res["mix"]["to_target_db"] = round(delta, 1)
        if abs(delta) > 1.0:
            issues.append({"type": "loudness", "detail": f"Mix is {I:.1f} LUFS; target {target_lufs:.0f} LUFS "
                                                         f"({'raise' if delta > 0 else 'lower'} {abs(delta):.1f} dB)."})
            if TP is not None and delta > 0 and TP + delta > max_true_peak:
                fixes.append(f"Raising {delta:.1f} dB would push peaks to {TP + delta:.1f} dBTP: raise the voice clips "
                             f"less and tame peaks (or turn on Normalize loudness in CapCut's export).")
            else:
                fixes.append(f"Change every clip's volume by {delta:+.1f} dB (×{10 ** (delta / 20):.2f}).")
    if TP is not None and math.isfinite(TP) and TP > max_true_peak and (is_file or not pk["over_full_scale_at"]):
        issues.append({"type": "true_peak", "detail": f"True peak {TP:.1f} dBTP is above {max_true_peak:.0f} dBTP; "
                                                      "platforms may distort it when they re-encode."})
    if is_file and pk["flat_tops_at"]:
        issues.append({"type": "hard_clipping", "detail": "The file has flat-topped (clipped) waveforms.",
                       "at_s": pk["flat_tops_at"]})
    if pk["over_full_scale_at"] and not is_file:
        over = round(pk["sample_peak_dbfs"] or 0, 1)
        issues.append({"type": "over_full_scale",
                       "detail": f"The mix goes up to {over:+.1f} dBFS. CapCut's export limiter pulls these peaks "
                                 "under 0 dB (checked against real exports: no hard clipping), but strong limiting "
                                 "flattens hits and words; above about +3 dBFS lower the loudest clips.",
                       "at_s": pk["over_full_scale_at"]})
    # ---- stems
    stems = {}
    for k, p in raws.items():
        if k == "mix":
            continue
        e = loud[k]
        stems[k] = e
        res.setdefault("stems", {})[k] = {"integrated_lufs": _db(e["I"]), "true_peak_dbtp": _db(e["TP"]),
                                          "clips": sum(1 for c in clips if c.get("kind") == k and "path" in c)}
        if k == "voice":
            fp = peaks["voice"]
            if fp["flat_tops_at"]:
                issues.append({"type": "recorded_clipping",
                               "detail": "The voice has flat-topped (clipped) waveforms, distorted when recorded; "
                                         "lowering the volume does not fix it.", "at_s": fp["flat_tops_at"]})
    voice, music, sfx = stems.get("voice"), stems.get("music"), stems.get("sfx")
    # ---- voice vs music while speaking
    if voice is not None and music is not None and voice["I"] is not None and math.isfinite(voice["I"]):
        n = min(len(voice["M"]), len(music["M"]))
        vm, mm = voice["M"][:n], np.maximum(music["M"][:n], -70.0)
        speaking = (vm > voice["I"] - 10) & (vm > -50)
        if speaking.sum() >= 10:
            gap = vm[speaking] - mm[speaking]
            med = float(np.median(gap))
            low = np.zeros(n, bool)
            low[speaking] = (vm[speaking] - mm[speaking]) < music_gap_lu - 4
            res["voice_vs_music"] = {
                "median_gap_lu": round(med, 1), "target_gap_lu": music_gap_lu,
                "speech_time_s": round(float(speaking.sum()) * FRAME, 1),
                "share_too_close": round(float((gap < music_gap_lu - 4).mean()), 2)}
            spans = _ranges(low, FRAME, 1.0)
            if med < music_gap_lu - 2 or spans:
                change = med - music_gap_lu
                mus = [c for c in clips if c.get("kind") == "music" and "path" in c]
                sugg = [{"segment_id": c["segment_id"], "name": c["name"], "volume": round(c["volume"], 4),
                         "suggested_volume": round(c["volume"] * 10 ** (min(change, 0) / 20), 4)} for c in mus]
                issues.append({"type": "music_over_voice",
                               "detail": f"Music sits {med:.1f} LU under the voice while speaking (aim for about "
                                         f"{music_gap_lu:.0f}).", "at_s": spans[:15]})
                if change < 0:
                    fixes.append(f"Lower the music {abs(change):.1f} dB: " + ", ".join(
                        f"{s['name']} {s['volume']} → {s['suggested_volume']}" for s in sugg))
                res["voice_vs_music"]["music_clips"] = sugg
            elif med > music_gap_lu + 8:
                res["voice_vs_music"]["note"] = "Music is very quiet under the voice; it may be inaudible on phones."
    # ---- loud SFX
    if sfx is not None and voice is not None and voice["I"] is not None and math.isfinite(voice["I"]):
        loud = []
        for c in clips:
            if c.get("kind") != "sfx" or "path" not in c:
                continue
            a, b = int(c["tl_start"] / FRAME), int((c["tl_start"] + c["tl_dur"]) / FRAME) + 4
            seg = sfx["M"][a:b]
            if len(seg) and float(seg.max()) > voice["I"] + 6:
                loud.append({"segment_id": c["segment_id"], "name": c["name"], "at_s": round(c["tl_start"], 2),
                             "peak_lufs": round(float(seg.max()), 1), "volume": round(c["volume"], 3),
                             "suggested_volume": round(c["volume"] * 10 ** ((voice["I"] + 3 - float(seg.max())) / 20), 3)})
        if loud:
            issues.append({"type": "loud_sfx", "detail": f"{len(loud)} sound effect(s) peak more than 6 LU over the "
                                                          "voice.", "clips": loud[:20]})
    # ---- dead air
    if len(mix["M"]):
        quiet = mix["M"] < -50
        quiet[:5] = False  # the first 0.4 s of momentary loudness is still filling
        spans = _ranges(quiet, FRAME, 0.7, merge_gap=0.15)
        if spans:
            issues.append({"type": "silence", "detail": "Near-silent stretches (no voice, music or SFX).",
                           "at_s": spans[:15]})
    res["issues"] = issues
    res["fixes"] = fixes
    res["ok"] = not issues
    return res


def check_draft(d: cw.Draft, target_lufs: float = -14.0, max_true_peak: float = -1.0, music_gap_lu: float = 15.0,
                kinds: dict[str, str] | None = None, keep_mix: str | None = None) -> dict[str, Any]:
    clips, notes = collect(d, kinds)
    total = int(d.data.get("duration") or 0) / US
    if total <= 0:
        raise CheckError("The draft is empty.")
    tmp = Path(tempfile.mkdtemp(prefix="capcut_audio_"))
    try:
        raws = render(clips, total, tmp)
        res = analyse(raws, clips, target_lufs, max_true_peak, music_gap_lu)
        if keep_mix:
            out = Path(keep_mix).expanduser()
            subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR),
                            "-ac", "2", "-i", str(raws["mix"]), "-c:a", "pcm_s24le", str(out)], check=True)
            res["mix_file"] = str(out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    res["clips_measured"] = sum(1 for c in clips if "path" in c)
    res["kinds"] = {k: sum(1 for c in clips if c.get("kind") == k and "path" in c) for k in ("voice", "music", "sfx", "other")}
    missing = [c["missing"] for c in clips if "missing" in c]
    if missing:
        res["missing_files"] = sorted(set(missing))[:20]
    res["notes"] = notes + ["Rebuilt from the draft with ffmpeg. Checked against 2 real CapCut exports: loudness "
                            "within 0.3-1 LU, same timing; CapCut's export limiter keeps true peak near 0 dBTP and "
                            "can make the export up to ~1 LU quieter. Measure the exported file for the final number."]
    return res


def check_file(path: str, target_lufs: float = -14.0, max_true_peak: float = -1.0) -> dict[str, Any]:
    tmp = Path(tempfile.mkdtemp(prefix="capcut_audio_"))
    try:
        raw = decode_file(path, tmp)
        res = analyse({"mix": raw}, [], target_lufs, max_true_peak, 15.0, is_file=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    res["file"] = path
    return res


# ---------------------------------------------------------------- fix (levels + auto-ducking)

def _speech_spans(raw_voice: Path, total_s: float, hold_s: float = 0.7) -> list[list[float]]:
    """Detect timeline intervals [start_s, end_s] containing speech from a rendered voice stem."""
    e = ebur128(raw_voice)
    I, M = e["I"], e["M"]
    if I is None or not math.isfinite(I) or not len(M):
        return []
    speaking = (M > I - 12.0) & (M > -50.0)
    raw = _ranges(speaking, FRAME, min_len=0.25, merge_gap=max(0.1, float(hold_s)))
    if not raw:
        return []
    padded = sorted([max(0.0, a - 0.15), min(total_s, b + 0.15)] for a, b in raw)
    merged: list[list[float]] = [padded[0]]
    for a, b in padded[1:]:
        if a - merged[-1][1] <= 0.1:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [[round(a, 3), round(b, 3)] for a, b in merged if b - a >= 0.15]


def _duck_music_clip(d: cw.Draft, clip: dict[str, Any], speech_spans: list[list[float]],
                     duck_db: float, fade_s: float, overwrite: bool = False) -> dict[str, Any] | None:
    """Write eased KFTypeVolume keyframes on one music clip to duck under speech_spans."""
    tl_s, tl_d = clip["tl_start"], clip["tl_dur"]
    if tl_d <= 0.1:
        return None
    local: list[list[float]] = []
    for a, b in speech_spans:
        la, lb = max(0.0, a - tl_s), min(tl_d, b - tl_s)
        if lb - la >= 0.15:
            local.append([la, lb])
    if not local:
        return None
    fade = max(0.05, min(float(fade_s), tl_d * 0.45))
    merged: list[list[float]] = [local[0]]
    for la, lb in local[1:]:
        if la - merged[-1][1] < 2 * fade + 0.15:
            merged[-1][1] = max(merged[-1][1], lb)
        else:
            merged.append([la, lb])

    _, seg, _ = d.find_segment(clip["segment_id"])
    if not overwrite and any(c.get("property_type") == "KFTypeVolume" and c.get("keyframe_list")
                             for c in seg.get("common_keyframes") or []):
        return {"segment_id": clip["segment_id"], "name": clip["name"],
                "skipped": "already has volume keyframes (hand-made fades / earlier ducking); "
                           "pass duck_overwrite=true to replace them"}
    base_vol = float(seg.get("volume", 1.0))
    if base_vol <= 0:
        return None
    full_vol = round(base_vol, 5)
    duck_vol = round(base_vol * (10 ** (-abs(float(duck_db)) / 20.0)), 5)

    raw_pts: list[tuple[float, float]] = [
        (0.0, duck_vol if merged[0][0] <= 0.05 else full_vol)
    ]
    for la, lb in merged:
        if la > 0.05:
            raw_pts.append((max(0.0, la - fade), full_vol))
            raw_pts.append((la, duck_vol))
        raw_pts.append((lb, duck_vol))
        if lb < tl_d - 0.05:
            raw_pts.append((min(tl_d, lb + fade), full_vol))
    if raw_pts[-1][0] < tl_d - 0.02:
        raw_pts.append((tl_d, raw_pts[-1][1]))

    raw_pts.sort(key=lambda p: p[0])
    pts: list[tuple[float, float]] = []
    for t, v in raw_pts:
        tc = max(0.0, min(tl_d, t))
        if pts and abs(tc - pts[-1][0]) < 0.005:
            pts[-1] = (tc, v)
        else:
            pts.append((tc, v))

    seg["common_keyframes"] = [
        c for c in (seg.get("common_keyframes") or []) if c.get("property_type") != "KFTypeVolume"
    ]
    d.add_keyframes(
        clip["segment_id"],
        [{"time_s": round(t, 4), "volume": v} for t, v in pts],
        easing="ease",
        replace=False,
    )
    return {
        "segment_id": clip["segment_id"],
        "name": clip["name"],
        "duck_db": round(abs(float(duck_db)), 1),
        "keyframes": len(pts),
        "spans": len(merged),
    }


def _clip_loudness(c: dict[str, Any], tmp: Path) -> dict[str, Any]:
    """Integrated loudness and max momentary loudness of one clip as it plays (volume, fades included)."""
    a = _render_clip(c)
    p = tmp / f"clip-{c['segment_id']}.f32"
    a.astype(np.float32).tofile(p)
    e = ebur128(p)
    p.unlink(missing_ok=True)
    m = float(e["M"].max()) if len(e["M"]) else -120.0
    return {"I": e["I"] if e["I"] is not None and math.isfinite(e["I"]) else -120.0, "M_max": m,
            "dur": len(a) / SR}


def _loudness_many(clips: list[dict[str, Any]], tmp: Path) -> dict[str, dict[str, Any]]:
    """_clip_loudness for many clips at once (each is two ffmpeg runs)."""
    if not clips:
        return {}
    with ThreadPoolExecutor(max_workers=min(8, len(clips))) as ex:
        return dict(zip((c["segment_id"] for c in clips), ex.map(lambda c: _clip_loudness(c, tmp), clips)))


def _set_gain(d: cw.Draft, segment_id: str, gain_db: float, max_volume: float = 10.0) -> dict[str, Any]:
    """Multiply a clip's volume (and its volume keyframes) by gain_db. CapCut's volume tops out at 10 (+20 dB)."""
    _, seg, _ = d.find_segment(segment_id)
    f = 10 ** (gain_db / 20)
    old = float(seg.get("volume", 1.0))
    new = min(max_volume, old * f)
    seg["volume"] = round(new, 5)  # last_nonzero_volume stays as is: CapCut always keeps it at 1
    for c in seg.get("common_keyframes") or []:
        if c.get("property_type") == "KFTypeVolume":
            for k in c.get("keyframe_list") or []:
                k["values"] = [round(min(max_volume, float(v) * f), 5) for v in k.get("values") or []]
    return {"segment_id": segment_id, "volume": [round(old, 4), round(new, 4)],
            "gain_db": round(20 * math.log10(new / old), 2) if old > 0 and new > 0 else 0.0,
            "capped": new < old * f - 1e-9}


def _mix_I(d: cw.Draft, kinds: dict[str, str] | None) -> tuple[float, float | None]:
    clips, _ = collect(d, kinds)
    total = int(d.data.get("duration") or 0) / US
    tmp = Path(tempfile.mkdtemp(prefix="capcut_audio_"))
    try:
        raws = render(clips, total, tmp)
        e = ebur128(raws["mix"])
        return (e["I"] if e["I"] is not None else -120.0), e["TP"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def fix_draft(
    d: cw.Draft,
    target_lufs: float = -14.0,
    level_voice: bool = True,
    voice_range_db: float = 6.0,
    fix_sfx: bool = True,
    sfx_over_voice_lu: float = 3.0,
    kinds: dict[str, str] | None = None,
    duck_music: bool = False,
    duck_db: float = 10.0,
    duck_fade_s: float = 0.35,
    duck_hold_s: float = 0.7,
    duck_overwrite: bool = False,
) -> dict[str, Any]:
    """1) even out the voice clips, 2) pull down loud sound effects, 3) optionally duck background music under
    speech with eased KFTypeVolume keyframes, 4) apply global gain to hit target_lufs."""
    clips, notes = collect(d, kinds)
    live = [c for c in clips if "path" in c]
    if not live:
        raise CheckError("This draft has no clips with sound.")
    I0, TP0 = _mix_I(d, kinds)
    tmp = Path(tempfile.mkdtemp(prefix="capcut_audio_"))
    changes: dict[str, dict[str, Any]] = {}
    duck_info: dict[str, Any] | None = None

    def note(sid: str, r: dict[str, Any], why: str) -> None:
        ch = changes.setdefault(sid, {"segment_id": sid, "steps": []})
        ch["steps"].append({"why": why, "gain_db": r["gain_db"]})
        ch["volume_after"] = r["volume"][1]
        ch.setdefault("volume_before", r["volume"][0])
        if r["capped"]:
            ch["capped_at_max"] = True

    try:
        voice = [c for c in live if c["kind"] == "voice"]
        lv = _loudness_many(voice, tmp)
        usable = [(c, lv[c["segment_id"]]) for c in voice
                  if lv[c["segment_id"]]["dur"] >= 1.0 and lv[c["segment_id"]]["I"] > -50]
        voice_level = None
        if usable:
            ws = sorted((x["I"], x["dur"]) for _, x in usable)
            half, acc = sum(w for _, w in ws) / 2, 0.0
            for v, w in ws:  # duration-weighted median
                acc += w
                if acc >= half:
                    voice_level = v
                    break
        if level_voice and voice_level is not None:
            for c, x in usable:
                g = max(-voice_range_db, min(voice_range_db, voice_level - x["I"]))
                if abs(g) >= 0.5:
                    note(c["segment_id"], _set_gain(d, c["segment_id"], g), f"voice {x['I']:.1f} -> {voice_level:.1f} LUFS")
        if fix_sfx and voice_level is not None:
            sfx_l = _loudness_many([c for c in live if c["kind"] == "sfx"], tmp)
            for c in live:
                if c["kind"] != "sfx":
                    continue
                x = sfx_l[c["segment_id"]]
                over = x["M_max"] - (voice_level + sfx_over_voice_lu)
                if over > 0.5:
                    note(c["segment_id"], _set_gain(d, c["segment_id"], -over),
                         f"sound effect peaks {x['M_max']:.1f}, voice {voice_level:.1f} LUFS")
        if duck_music and duck_db > 0:
            clips_now, _ = collect(d, kinds)
            v_now = [c for c in clips_now if "path" in c and c["kind"] == "voice"]
            m_now = [c for c in clips_now if "path" in c and c["kind"] == "music"]
            total_s = int(d.data.get("duration") or 0) / US
            if v_now and m_now and total_s > 0:
                duck_dir = tmp / "duck_voice"
                duck_dir.mkdir(parents=True, exist_ok=True)
                raws_v = render(v_now, total_s, duck_dir)
                spans = _speech_spans(raws_v["voice"], total_s, hold_s=duck_hold_s)
                if spans:
                    ducked_clips, duck_skipped = [], []
                    for mc in m_now:
                        dr = _duck_music_clip(d, mc, spans, duck_db=duck_db, fade_s=duck_fade_s,
                                              overwrite=duck_overwrite)
                        if dr and dr.get("skipped"):
                            duck_skipped.append(dr)
                        elif dr:
                            ducked_clips.append(dr)
                            ch = changes.setdefault(mc["segment_id"], {"segment_id": mc["segment_id"], "steps": []})
                            ch["steps"].append({"why": f"duck -{abs(duck_db):.1f} dB under {dr['spans']} speech span(s)",
                                                "keyframes": dr["keyframes"]})
                    if duck_skipped:
                        notes = [*notes, *(f"music '{x['name']}' not ducked: {x['skipped']}" for x in duck_skipped)]
                    if ducked_clips:
                        duck_info = {
                            "duck_db": round(abs(float(duck_db)), 1),
                            "fade_s": round(float(duck_fade_s), 2),
                            "hold_s": round(float(duck_hold_s), 2),
                            "speech_spans_s": spans[:30],
                            "ducked_clips": ducked_clips,
                        }
        # global gain, twice: the first pass lands within ~1 LU, the second corrects what the mix adds up to
        for step in range(2):
            I, _ = _mix_I(d, kinds)
            g = target_lufs - I
            if abs(g) < 0.3:
                break
            for c in live:
                note(c["segment_id"], _set_gain(d, c["segment_id"], g), f"mix {I:.1f} -> {target_lufs:.0f} LUFS")
        I1, TP1 = _mix_I(d, kinds)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    capped = [c for c in changes.values() if c.get("capped_at_max")]
    out: dict[str, Any] = {
        "before": {"integrated_lufs": round(I0, 1), "true_peak_dbtp": _db(TP0)},
        "after": {"integrated_lufs": round(I1, 1), "true_peak_dbtp": _db(TP1)},
        "voice_level_lufs": round(voice_level, 1) if voice_level is not None else None,
        "changed_clips": len(changes),
        "changes": list(changes.values())[:40],
        "notes": notes,
    }
    if duck_info:
        out["ducking"] = duck_info
    if capped:
        out["warning"] = (f"{len(capped)} clip(s) hit CapCut's maximum volume (10 = +20 dB); the target may not be "
                          "reached. Check the recording level.")
    if TP1 is not None and math.isfinite(TP1) and TP1 > 0:
        out["peaks"] = (f"Rebuilt mix peaks at {TP1:+.1f} dBTP; CapCut's export limiter keeps the file under 0 dB "
                        "(heavy limiting above ~+3 dB can sound squashed).")
    return out


_AUDIO_CODECS: dict[str, tuple[str, list[str]]] = {
    "wav": ("wav", ["-c:a", "pcm_s24le"]),
    "mp3": ("mp3", ["-c:a", "libmp3lame", "-b:a", "320k"]),
    "m4a": ("ipod", ["-c:a", "aac", "-b:a", "256k"]),
    "aac": ("adts", ["-c:a", "aac", "-b:a", "256k"]),
    "flac": ("flac", ["-c:a", "flac"]),
}


def export_audio(
    d: cw.Draft,
    output_path: str,
    stem: str = "voice",
    fmt: str | None = None,
    sample_rate: int = 48000,
    kinds: dict[str, str] | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Render one stem ('voice', 'mix', 'music', 'sfx', 'other') or 'all' stems from a draft's cut timeline."""
    stem_q = (stem or "voice").strip().lower()
    if stem_q not in ("voice", "mix", "music", "sfx", "other", "all"):
        raise CheckError("stem must be 'voice', 'mix', 'music', 'sfx', 'other', or 'all'.")
    sr = int(sample_rate)
    if not 8000 <= sr <= 96000:
        raise CheckError("sample_rate must be between 8000 and 96000 Hz.")
    out_raw = Path(output_path).expanduser()
    inferred_fmt = out_raw.suffix.lstrip(".").lower() if out_raw.suffix else ""
    fmt_q = (fmt or inferred_fmt or "wav").strip().lower().lstrip(".")
    if fmt_q not in _AUDIO_CODECS:
        raise CheckError(f"Unsupported format '{fmt_q}'. Use: {', '.join(_AUDIO_CODECS)}.")
    muxer, codec_args = _AUDIO_CODECS[fmt_q]

    clips, notes = collect(d, kinds)
    total = int(d.data.get("duration") or 0) / US
    if total <= 0:
        raise CheckError("The draft timeline is empty (duration 0 s).")
    live = [c for c in clips if "path" in c]
    if not live:
        raise CheckError("This draft has no playable audio clips on the timeline.")
    if stem_q not in ("mix", "all"):
        has_stem = any(c["kind"] == stem_q for c in live)
        if not has_stem:
            avail = sorted({c["kind"] for c in live}) + ["mix"]
            raise CheckError(f"No '{stem_q}' clips on this timeline. Available stems: {', '.join(avail)}.")

    tmp = Path(tempfile.mkdtemp(prefix="capcut_export_audio_"))
    try:
        raws = render(clips, total, tmp)
        target_stems = list(raws.keys()) if stem_q == "all" else [stem_q]
        is_dir_target = (stem_q == "all") and (out_raw.is_dir() or output_path.endswith(("/", "\\")) or not out_raw.suffix)
        dest_map: dict[str, Path] = {}
        for sk in target_stems:
            if stem_q == "all":
                dest = (out_raw / f"{sk}.{fmt_q}") if is_dir_target else out_raw.with_name(f"{out_raw.stem}_{sk}.{fmt_q}")
            else:
                dest = (out_raw / f"{sk}.{fmt_q}") if (out_raw.is_dir() or output_path.endswith(("/", "\\"))) else out_raw.with_suffix(f".{fmt_q}")
            if dest.exists() and not overwrite:
                raise CheckError(f"{dest} already exists; pass overwrite=true or a different output_path.")
            dest_map[sk] = dest

        exported: dict[str, dict[str, Any]] = {}
        for sk, dest in dest_map.items():
            dest.parent.mkdir(parents=True, exist_ok=True)
            cmd = [
                "ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y",
                "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", str(raws[sk]),
                "-ar", str(sr), *codec_args, "-f", muxer, str(dest),
            ]
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0 or not dest.exists():
                raise CheckError(f"ffmpeg failed writing {dest.name}: {r.stderr.strip()[-300:]}")
            eb = ebur128(raws[sk])
            exported[sk] = {
                "file": str(dest),
                "size_mb": round(dest.stat().st_size / 1e6, 3),
                "integrated_lufs": _db(eb["I"]),
                "true_peak_dbtp": _db(eb["TP"]),
                "clips": sum(1 for c in live if sk == "mix" or c["kind"] == sk),
            }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    missing = sorted({c["missing"] for c in clips if "missing" in c})[:20]
    res: dict[str, Any] = {
        "ok": True,
        "stem": stem_q,
        "format": fmt_q,
        "sample_rate": sr,
        "duration_s": round(total, 3),
    }
    if stem_q == "all":
        res["files"] = exported
    else:
        res.update(exported[stem_q])
    if missing:
        res["missing_files"] = missing
    if notes:
        res["notes"] = notes
    return res
