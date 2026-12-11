"""Audio tools for the CapCut MCP: CapCut's own music / sound-effect library (what is already downloaded to this
Mac), separating a video's sound onto an audio track, voice effects, and beat markers (manual or detected locally).
"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import capcut_writer as cw

CACHE = Path.home() / "Movies/CapCut/User Data/Cache"
LIB_FILE = cw.TEMPLATES / "library_audio.json"
VOICE_FILE = cw.TEMPLATES / "voice_effects.json"
UV = shutil.which("uv") or "/opt/homebrew/bin/uv"
WORK = Path(tempfile.gettempdir()) / "capcut-mcp-audio"

# material keys that describe where a library sound came from (copied onto new clips so CapCut shows the same item)
LIB_KEYS = ("name", "type", "category_name", "category_id", "music_id", "effect_id", "resource_id", "third_resource_id",
            "source_platform", "team_id", "check_flag", "copyright_limit_type", "music_source", "source_from",
            "query", "search_id", "request_id", "app_id", "pgc_id", "pgc_name")


class AudioError(cw.WriteError):
    pass


def _remap(path: str, sub: str) -> str | None:
    """Drafts made by older CapCut versions point into the old sandbox cache; try the same file in today's cache."""
    if path and Path(path).exists():
        return path
    if "/Cache/" in path:
        tail = path.split("/Cache/", 1)[1]
        cand = CACHE / tail
        if cand.exists():
            return str(cand)
    return None


# ------------------------------------------------------------------ catalogs

def refresh(root: Path) -> dict[str, int]:
    lib: dict[tuple[str, str], dict[str, Any]] = {}
    voices: dict[str, dict[str, Any]] = {}
    for info in sorted(root.glob("*/draft_info.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            d = json.loads(info.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        m = d.get("materials") or {}
        for a in m.get("audios", []):
            if a.get("type") not in ("sound", "music") or not a.get("name") or a.get("category_name") == "local":
                continue
            key = (a["name"].strip(), a["type"])
            e = lib.setdefault(key, {"name": key[0], "kind": a["type"], "uses": 0, "category": a.get("category_name") or "",
                                     "duration_s": round((a.get("duration") or 0) / cw.US, 2), "path": None,
                                     "material": None, "last_project": info.parent.name})
            e["uses"] += 1
            if e["path"] is None:
                p = _remap(a.get("path", ""), "music")
                if p:
                    e["path"] = p
                    e["material"] = {k: a.get(k) for k in LIB_KEYS if k in a}
        for x in m.get("audio_effects", []):
            if not x.get("name"):
                continue
            e = voices.setdefault(x["name"], {"name": x["name"], "category": x.get("category_name") or "", "uses": 0,
                                              "material": None})
            e["uses"] += 1
            if e["material"] is None:
                p = _remap(x.get("path", ""), "effect")
                if p:
                    mat = copy.deepcopy(x)
                    mat["path"] = p
                    for prm in mat.get("audio_adjust_params") or []:  # start from CapCut's defaults
                        prm["value"] = prm.get("default_value", prm.get("value"))
                    e["material"] = mat
    rows = sorted((e for e in lib.values() if e["path"]), key=lambda e: (-e["uses"], e["name"]))
    LIB_FILE.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    vrows = sorted(voices.values(), key=lambda e: -e["uses"])
    VOICE_FILE.write_text(json.dumps(vrows, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"library_audio": len(rows), "voice_effects_usable": sum(1 for v in vrows if v["material"]),
            "voice_effects_seen": len(vrows)}


def _load(f: Path) -> list[dict[str, Any]]:
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def library(query: str = "", kind: str | None = None) -> list[dict[str, Any]]:
    q = query.lower()
    return [e for e in _load(LIB_FILE) if Path(e["path"]).exists() and (not kind or e["kind"] == kind)
            and (q in e["name"].lower() or q in e["category"].lower())]


def find_library(name: str, kind: str | None) -> dict[str, Any]:
    rows = library("", kind)
    q = name.strip().lower()
    hit = next((e for e in rows if e["name"].lower() == q), None)
    if hit is None:
        close = [e["name"] for e in rows if q in e["name"].lower()]
        if len(close) == 1:
            return next(e for e in rows if e["name"] == close[0])
        hint = f" Close matches: {', '.join(close[:10])}." if close else ""
        raise AudioError(f"'{name}' is not in CapCut's downloaded library on this Mac.{hint} "
                         "Use capcut_list_library_audio (refresh=true after using new sounds in CapCut).")
    return hit


def voices() -> list[dict[str, Any]]:
    return _load(VOICE_FILE)


# ------------------------------------------------------------------ editing

def add_library_audio(d: "cw.Draft", name: str, kind: str | None, start_s: float, duration_s: float | None,
                      track_index: int | None, volume: float) -> dict[str, Any]:
    e = find_library(name, kind)
    r = d.add_audio(e["path"], start_s, duration_s, 0.0, track_index, volume)
    _, seg, _ = d.find_segment(r["segment_id"])
    m = next(x for x in d.materials["audios"] if x["id"] == seg["material_id"])
    for k, v in (e.get("material") or {}).items():
        m[k] = copy.deepcopy(v)
    m["path"] = e["path"]
    # library items carry no local id (that is what marks an imported file); CapCut then keeps them out of the
    # Media panel, as when dragged from its Audio panel
    m["local_material_id"] = ""
    m["unique_id"] = ""
    lib_dur = int(round(float(e.get("duration_s") or 0) * cw.US))
    if lib_dur and abs(lib_dur - int(m.get("duration") or 0)) < 100_000:
        m["duration"] = lib_dur  # CapCut's own length for the item
    # register it in the bin's library group (type 8) like a drag from CapCut's Audio panel; otherwise CapCut adds
    # the cached mp3 to the Media panel under its hash name
    lib_group = d._bin_group(8)
    if not any(x.get("file_Path") == e["path"] for x in lib_group):
        mat = e.get("material") or {}
        rid = (mat.get("effect_id") if e["kind"] == "sound" else mat.get("music_id")) or ""
        extra = {"musicPanelType": "musictype_sound" if e["kind"] == "sound" else "musictype_audio",
                 "resouceType": "Platform_SongLib", "resourceID": rid, "signHeader": False, "url": ""}
        lib_group.append({"ai_group_type": "", "create_time": 0, "duration": 0, "enter_from": 0,
                          "extra_info": json.dumps(extra, indent=2), "file_Path": e["path"], "height": 0,
                          "id": cw.new_id(), "import_time": int(time.time()), "import_time_ms": -1, "item_source": 1,
                          "material_color_tag": "", "md5": "", "metetype": "none",
                          "roughcut_time_range": {"duration": -1, "start": -1},
                          "sub_time_range": {"duration": -1, "start": -1}, "type": 8, "width": 0})
        d._meta_dirty = True
    r.update(name=e["name"], kind=e["kind"], category=e["category"])
    return r


def separate_audio(d: "cw.Draft", segment_id: str, track_index: int | None) -> dict[str, Any]:
    """CapCut's Extract audio: the clip's sound becomes its own audio clip, and the video clip goes silent."""
    track, seg, _ = d.find_segment(segment_id)
    if track["type"] != "video":
        raise AudioError("Separate audio works on video clips.")
    vmat = d._material_of(seg)
    if vmat.get("type") != "video" or not vmat.get("has_audio", True):
        raise AudioError("This clip has no sound to separate.")
    if vmat.get("has_sound_separated"):
        raise AudioError("This clip's sound is already separated.")
    if d._is_curve_speed(seg):
        raise AudioError("Clips with a speed curve cannot be separated here; do it in CapCut.")
    users = [s for t in d.tracks for s in t["segments"] if s["material_id"] == vmat["id"]]
    if len(users) > 1:  # only this clip loses its sound
        vmat = copy.deepcopy(vmat)
        vmat["id"] = cw.new_id()
        d.materials["videos"].append(vmat)
        seg["material_id"] = vmat["id"]
    tr, src = seg["target_timerange"], seg["source_timerange"]
    speed = float(seg.get("speed") or 1.0)
    r = d.add_audio(vmat["path"], tr["start"] / cw.US, src["duration"] / cw.US, src["start"] / cw.US, track_index,
                    float(seg.get("volume", 1.0)))
    _, aseg, _ = d.find_segment(r["segment_id"])
    aseg["target_timerange"] = dict(tr)
    aseg["source_timerange"] = dict(src)
    aseg["speed"] = speed
    aseg["is_tone_modify"] = bool(seg.get("is_tone_modify"))
    speeds = {x["id"]: x for x in d.materials.get("speeds", [])}
    for ref in aseg["extra_material_refs"]:
        if ref in speeds:
            speeds[ref]["speed"] = speed
    am = next(x for x in d.materials["audios"] if x["id"] == aseg["material_id"])
    am.update(type="video_original_sound", name=Path(vmat["path"]).stem, video_id=vmat["id"],
              unique_id=vmat.get("unique_id") or cw.new_id().replace("-", "").lower(), category_name="", music_id="")
    # sound settings that belonged to the video clip move with the sound
    moved = []
    kinds = {"audio_fades", "realtime_denoises", "audio_effects"}
    idx = d._mat_index()
    for ref in list(seg["extra_material_refs"]):
        k, _m = idx.get(ref, ("", None))
        if k in kinds:
            seg["extra_material_refs"].remove(ref)
            aseg["extra_material_refs"] = [x for x in aseg["extra_material_refs"]
                                           if idx.get(x, ("", None))[0] != k] + [ref]
            moved.append(k)
    vol_kf = [c for c in seg.get("common_keyframes") or [] if c.get("property_type") == "KFTypeVolume"]
    if vol_kf:
        seg["common_keyframes"] = [c for c in seg["common_keyframes"] if c.get("property_type") != "KFTypeVolume"]
        aseg["common_keyframes"] = vol_kf
        moved.append("volume keyframes")
    vmat["has_sound_separated"] = True
    # CapCut's own Extract audio also sets bit 1 of extra_type_option; without it CapCut keeps playing the video's
    # sound under the separated copy (voice twice as loud: +3..6 dB, found 22/11/2026 comparing an export)
    vmat["extra_type_option"] = int(vmat.get("extra_type_option") or 0) | 1
    return {"video_segment_id": segment_id, "audio_segment_id": aseg["id"], "audio_track": r["track"],
            "moved_to_audio": moved}


def set_voice_effect(d: "cw.Draft", segment_id: str, name: str | None, params: dict[str, float] | None) -> dict[str, Any]:
    track, seg, _ = d.find_segment(segment_id)
    if track["type"] not in ("audio", "video"):
        raise AudioError("Voice effects go on audio clips or video clips with sound.")
    mats = d.materials.setdefault("audio_effects", [])
    mine = {x["id"] for x in mats} & set(seg["extra_material_refs"])
    seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in mine]
    d.materials["audio_effects"] = mats = [x for x in mats if x["id"] not in mine]
    if name is None:
        if not mine:
            raise AudioError("That clip has no voice effect.")
        return {"segment_id": segment_id, "voice_effect": None}
    rows = voices()
    e = next((v for v in rows if v["name"].lower() == name.strip().lower()), None)
    if e is None:
        raise AudioError(f"Unknown voice effect '{name}'. Seen in your drafts: {', '.join(v['name'] for v in rows)}.")
    if not e.get("material"):
        usable = [v["name"] for v in rows if v.get("material")]
        raise AudioError(f"'{e['name']}' is not downloaded on this Mac any more; apply it once in CapCut, then "
                         f"capcut_list_voice_effects(refresh=true). Usable now: {', '.join(usable) or 'none'}.")
    m = copy.deepcopy(e["material"])
    m["id"] = cw.new_id()
    m["constant_material_id"] = cw.new_id()
    known = {p["name"].removeprefix("change_voice_param_"): p for p in m.get("audio_adjust_params") or []}
    for k, v in (params or {}).items():
        key = k.removeprefix("change_voice_param_")
        if key not in known:
            raise AudioError(f"'{m['name']}' has no '{k}' setting; it has: {', '.join(known) or 'none'}.")
        if not 0 <= float(v) <= 100:
            raise AudioError(f"{k} is 0..100 (CapCut's slider).")
        known[key]["value"] = float(v) / 100
    mats.append(m)
    seg["extra_material_refs"].append(m["id"])
    return {"segment_id": segment_id, "voice_effect": m["name"],
            "settings": {k: round(p["value"] * 100, 1) for k, p in known.items()}}


def detect_beats(path: str, start_s: float, dur_s: float) -> list[float]:
    """Beat times (seconds from start_s) found by librosa on this Mac."""
    WORK.mkdir(parents=True, exist_ok=True)
    wav = WORK / f"beats-{time.time_ns()}.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start_s:.3f}", "-t", f"{dur_s:.3f}", "-i", path, "-vn",
                    "-ac", "1", "-ar", "22050", str(wav)], check=True, capture_output=True)
    script = ("import sys, json, librosa\n"
              "y, sr = librosa.load(sys.argv[1], sr=None)\n"
              "tempo, frames = librosa.beat.beat_track(y=y, sr=sr)\n"
              "print(json.dumps([float(t) for t in librosa.frames_to_time(frames, sr=sr)]))\n")
    r = subprocess.run([UV, "run", "--quiet", "--python", "3.11", "--with", "librosa<1.0", "python", "-c", script, str(wav)],
                       capture_output=True, text=True, timeout=900)
    wav.unlink(missing_ok=True)
    if r.returncode != 0:
        raise AudioError(f"Beat detection failed: {(r.stderr or '')[-400:]}")
    return json.loads(r.stdout.strip().splitlines()[-1])


def set_beats(d: "cw.Draft", segment_id: str, times_s: list[float] | None, auto: bool, every: int,
              replace: bool) -> dict[str, Any]:
    """Beat markers on a clip (the dots CapCut draws under music). Stored in the clip's 'beats' material as
    source-time microseconds; the tool takes timeline seconds."""
    track, seg, _ = d.find_segment(segment_id)
    if track["type"] not in ("audio", "video"):
        raise AudioError("Beat markers go on audio or video clips.")
    tr, src = seg["target_timerange"], seg.get("source_timerange") or {"start": 0}
    speed = float(seg.get("speed") or 1.0)
    t0, t1 = tr["start"] / cw.US, (tr["start"] + tr["duration"]) / cw.US
    if auto:
        kind, mat = d._mat_index().get(seg["material_id"], ("", {}))
        found = detect_beats(mat["path"], src["start"] / cw.US, src.get("duration", tr["duration"]) / cw.US)
        times_s = [t0 + t / speed for t in found][:: max(1, every)]
    if not times_s:
        raise AudioError("Give times_s, or auto=true to detect the beats.")
    bad = [t for t in times_s if not t0 <= t <= t1]
    if bad:
        raise AudioError(f"Beat times must fall inside the clip ({t0:.2f}..{t1:.2f}s on the timeline); "
                         f"outside: {', '.join(f'{b:.2f}' for b in bad[:6])}.")
    us = [int(round(src["start"] + (t - t0) * speed * cw.US)) for t in times_s]
    beats = {x["id"]: x for x in d.materials.setdefault("beats", [])}
    bm = next((beats[r] for r in seg["extra_material_refs"] if r in beats), None)
    if bm is None:
        tpl = next(r["material"] for r in cw._tpl("audio")["refs"] if r["kind"] == "beats")
        bm = copy.deepcopy(tpl)
        bm["id"] = cw.new_id()
        d.materials["beats"].append(bm)
        seg["extra_material_refs"].append(bm["id"])
    users = [s for t in d.tracks for s in t["segments"] if bm["id"] in s["extra_material_refs"]]
    if len(users) > 1:  # never change the markers of another clip that shares this material
        bm = copy.deepcopy(bm)
        bm["id"] = cw.new_id()
        d.materials["beats"].append(bm)
        seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in beats] + [bm["id"]]
    old = [] if replace else list(bm.get("user_beats") or [])
    bm["user_beats"] = sorted(set(old + us))
    return {"segment_id": segment_id, "beats": len(bm["user_beats"]),
            "timeline_s": [round(t0 + (b - src["start"]) / cw.US / speed, 3) for b in bm["user_beats"]][:40],
            **({"detected": True, "every": every} if auto else {})}
