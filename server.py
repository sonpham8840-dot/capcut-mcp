# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=2.3,<3", "pillow", "fonttools", "numpy", "pyobjc-framework-Vision"]
# ///
"""CapCut MCP server.

Reads and edits CapCut desktop drafts on macOS straight from disk.
Times in CapCut drafts are microseconds; this server takes and reports seconds.
Edits need CapCut to be closed, and every edit backs up the draft first.
"""

from __future__ import annotations

import os
import sys

if (__name__ == "__main__" and not os.environ.get("CAPCUT_MCP_SUPERVISED")
        and os.environ.get("CAPCUT_MCP_SUPERVISOR", "1").strip().lower() not in ("0", "false", "no", "off")):
    # Run behind capcut_supervisor: it starts this file again as a child (CAPCUT_MCP_SUPERVISED=1), pulls updates
    # once a day and restarts the child when idle, so a long session picks up new code without being reopened.
    import capcut_supervisor
    capcut_supervisor.main()
    sys.exit(0)

import json
import subprocess
import re
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import Image, MCPServer
from mcp.types import ToolAnnotations

import capcut_app_cache as cappcache
import capcut_cache as ccache
import capcut_collect as ccollect
import capcut_portable as cportable
from capcut_glossary import Glossary
from capcut_timing import Timings
import capcut_review as crev
import capcut_audio as caud
import capcut_captions as ccap
import capcut_presets as cpre
import capcut_ui as cui
import capcut_writer as cw
import capcut_library as clib
import capcut_style as cstyle
import capcut_takes as ctake
import capcut_lock as clock
import capcut_audiocheck as cacheck
import capcut_shapes as cshape
import capcut_tracking as ctrack
import capcut_validate as cval
import capcut_broll as cbroll
import capcut_hook as chook
import capcut_keycard as ckey
import capcut_sweep as csweep
import capcut_texttemplate as ctt
import capcut_layout as clayout
import capcut_clipfx as cfx
import capcut_layers as clayers
import capcut_exportplan as cxp
import capcut_timelines as ctim

import capcut_paths as cpaths

DRAFT_ROOT = cpaths.DRAFT_ROOT
US = 1_000_000

mcp = MCPServer("capcut_mcp")

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


# ---------- helpers ----------

class DraftError(Exception):
    pass


def _sec(us: int | float | None) -> float | None:
    return None if us is None else round(us / US, 3)


def _ts(us: int | None) -> str | None:
    if not us:
        return None
    # Meta files use microseconds since epoch; draft_info.json uses seconds.
    secs = us / US if us > 10**12 else us
    return datetime.fromtimestamp(secs).strftime("%Y-%m-%d %H:%M")


def _is_encrypted(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return not f.read(64).removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"{")
    except OSError:
        return False


def _root_entries() -> list[dict[str, Any]]:
    meta = DRAFT_ROOT / "root_meta_info.json"
    if meta.exists():
        return json.loads(meta.read_text(encoding="utf-8")).get("all_draft_store", [])
    # Fallback: scan folders
    return [
        {"draft_name": p.name, "draft_fold_path": str(p), "draft_json_file": str(cw.draft_file(p))}
        for p in DRAFT_ROOT.iterdir()
        if (p / cpaths.DRAFT_JSON).exists()
    ]


def _resolve(draft: str) -> Path:
    """Find a draft folder by exact name, draft id, or unique partial name."""
    entries = _root_entries()
    q = draft.strip().lower()
    exact = [e for e in entries if e.get("draft_name", "").lower() == q or e.get("draft_id", "").lower() == q]
    if not exact:
        exact = [e for e in entries if q in e.get("draft_name", "").lower()]
    if not exact:
        raise DraftError(f"No draft matches '{draft}'. Use capcut_list_drafts to search names.")
    if len(exact) > 1:
        names = ", ".join(e["draft_name"] for e in exact[:10])
        raise DraftError(f"'{draft}' matches {len(exact)} drafts ({names}…). Pass the exact name or draft id.")
    return Path(exact[0]["draft_fold_path"])


def _load(draft: str) -> tuple[Path, dict[str, Any]]:
    folder = _resolve(draft)
    f = cw.draft_file(folder)
    if not f.exists():
        raise DraftError(f"{folder.name} has no draft_info.json.")
    if _is_encrypted(f):
        raise DraftError(
            f"Draft '{folder.name}' is encrypted by CapCut and cannot be read. "
            "Only unencrypted drafts are supported."
        )
    return folder, json.loads(f.read_text(encoding="utf-8-sig"))


def _material_index(d: dict[str, Any]) -> dict[str, tuple[str, dict[str, Any]]]:
    idx: dict[str, tuple[str, dict[str, Any]]] = {}
    for kind, items in d.get("materials", {}).items():
        if isinstance(items, list):
            for m in items:
                if isinstance(m, dict) and "id" in m:
                    idx[m["id"]] = (kind, m)
    return idx


def _text_of(m: dict[str, Any]) -> str:
    raw = m.get("content", "")
    try:
        return json.loads(raw).get("text", raw)
    except (ValueError, AttributeError):
        return raw


def _describe_material(kind: str, m: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": kind, "type": m.get("type")}
    if kind == "texts":
        out["text"] = _text_of(m)
    elif kind in ("videos", "audios"):
        out["name"] = m.get("material_name") or m.get("name")
        out["path"] = m.get("path")
    else:
        name = m.get("name") or m.get("material_name")
        if name:
            out["name"] = name
    return out


# ---------- tools ----------

_BATCH: dict[str, Any] = {}  # set by capcut_batch: {"folder": Path, "d": cw.Draft}


TRACK_PARAMS = ("track_index", "audio_track_index", "above", "below")

BATCH_TOOLS = frozenset({
    "capcut_set_export_range", "capcut_callout", "capcut_edit_marker", "capcut_freeze_frame",
    "capcut_name_track", "capcut_create_track", "capcut_set_track_state",
    "capcut_set_project", "capcut_add_video", "capcut_add_audio", "capcut_add_text",
    "capcut_add_keyframes", "capcut_add_transition", "capcut_remove_transition",
    "capcut_add_effect", "capcut_set_text_animation", "capcut_set_text_effect",
    "capcut_add_text_template", "capcut_set_text_bubble", "capcut_import_subtitles",
    "capcut_auto_captions", "capcut_set_audio_denoise", "capcut_apply_text_preset",
    "capcut_import_media", "capcut_remove_from_media_bin", "capcut_relink_media",
    "capcut_replace_media", "capcut_vary_text_animations", "capcut_add_library_audio",
    "capcut_separate_audio", "capcut_j_cut", "capcut_set_voice_effect", "capcut_set_beats",
    "capcut_set_clip_filter", "capcut_add_sticker", "capcut_set_clip_animation",
    "capcut_set_clip_color", "capcut_add_shape", "capcut_update_shape",
    "capcut_track_object", "capcut_punch_in", "capcut_set_sticker_animation",
    "capcut_keyword_card", "capcut_light_sweep",
    "capcut_add_filter", "capcut_set_clip_mask", "capcut_set_clip_color_wheels",
    "capcut_set_clip_builtin_filter", "capcut_set_clip_remove_bg", "capcut_set_clip_chroma_key",
    "capcut_set_clip_crop", "capcut_set_clip_enhance", "capcut_add_adjustment_layer",
    "capcut_set_clip_stabilize", "capcut_set_clip_noise_reduction", "capcut_set_clip_optical_flow",
    "capcut_set_clip_speed", "capcut_add_mask_keyframes", "capcut_set_clip_hsl",
    "capcut_set_clip_curves", "capcut_split_segment", "capcut_ripple_cut",
    "capcut_update_segment", "capcut_set_audio_fade", "capcut_set_clip_blend",
    "capcut_update_text", "capcut_apply_style", "capcut_align_text",
    "capcut_style_text_range", "capcut_set_clip_canvas", "capcut_delete_segment",
    "capcut_add_clip_effect", "capcut_blur_region", "capcut_move_track",
    "capcut_reorder_tracks", "capcut_cutout_layer", "capcut_audio_fix", "capcut_insert_broll",
})


def _track_ref(draft: str, ref: int | str, allow_new: bool = False) -> int | str:
    """Track index from an index, a track id, or a track name (CapCut's track name, set in CapCut or with
    capcut_name_track). Names are matched exactly (case-insensitive); ids as stored in the draft."""
    if isinstance(ref, str) and ref.strip().lower() == "new":
        if allow_new:
            return "new"
        raise cw.WriteError("track_index='new' only applies when adding or moving a segment.")
    if isinstance(ref, int) or (isinstance(ref, str) and re.fullmatch(r"-?\d+", ref.strip())):
        return int(ref)
    tracks = _BATCH["d"].tracks if _BATCH else json.loads(
        (cw.draft_file(_resolve(draft))).read_text(encoding="utf-8")).get("tracks", [])
    q = ref.strip()
    hit = [i for i, t in enumerate(tracks) if t.get("id") == q]
    if not hit:
        hit = [i for i, t in enumerate(tracks) if (t.get("name") or "").strip().lower() == q.lower()]
    if not hit:
        names = [f"{i}:{t.get('name')}" for i, t in enumerate(tracks) if t.get("name")]
        raise cw.WriteError(f"No track named or with id '{ref}'. Named tracks: {', '.join(names) or 'none'} "
                            "(name tracks with capcut_name_track).")
    if len(hit) > 1:
        raise cw.WriteError(f"Several tracks are named '{ref}' (indexes {hit}); use an index or the track id.")
    return hit[0]


def _tracks(fn=None, *, allow_new: bool = False):
    """Let a tool's track_index / audio_track_index / above / below be an index, name, id (or 'new')."""
    import functools
    import inspect

    def decorate(f):
        sig = inspect.signature(f)
        names = [n for n in TRACK_PARAMS if n in sig.parameters]
        if not names:
            return f

        @functools.wraps(f)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            bound = sig.bind_partial(*args, **kwargs)
            for n in names:
                v = bound.arguments.get(n)
                if isinstance(v, str):
                    try:
                        bound.arguments[n] = _track_ref(
                            bound.arguments.get("draft") or "", v,
                            allow_new=allow_new and n == "track_index",
                        )
                    except (DraftError, cw.WriteError) as e:
                        return {"error": str(e)}
            return f(*bound.args, **bound.kwargs)

        params = [p.replace(annotation="int | str | None") if p.name in names else p for p in sig.parameters.values()]
        wrapper.__signature__ = sig.replace(parameters=params)
        wrapper.__annotations__ = {**f.__annotations__, **{n: "int | str | None" for n in names}}
        return wrapper

    return decorate if fn is None else decorate(fn)


def _source_from_sidecars(folder: Path) -> list[dict[str, Any]]:
    """Find source evidence in CapCut's readable project sidecars."""
    media_suffixes = cw.IMAGE_EXT | {
        ".mp4", ".mov", ".mxf", ".mkv", ".avi", ".webm", ".m4v", ".mts", ".m2ts", ".ts",
        ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".aiff", ".aif", ".wma", ".caf",
    }

    def read(file: Path) -> dict:
        try:
            value = json.loads(file.read_bytes())
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    paths: dict[str, dict] = {}

    def record(path: Any, file: Path) -> None:
        if not isinstance(path, str) or not path.startswith("/"):
            return
        if Path(path).suffix.lower() not in media_suffixes:
            return
        row = paths.setdefault(path.casefold(), {
            "path": path, "filename": Path(path).name, "match_type": "path",
            "usage": "sidecar", "evidence": [],
        })
        evidence = file.relative_to(folder).as_posix()
        if evidence not in row["evidence"]:
            row["evidence"].append(evidence)

    def draft_paths(draft: dict, file: Path) -> None:
        materials = draft.get("materials") or {}
        for kind in ("videos", "audios"):
            for material in materials.get(kind) or []:
                record(material.get("path"), file)
        for nested in materials.get("drafts") or []:
            draft_paths(nested.get("draft") or {}, file)

    agency = folder / "draft_agency_config.json"
    for material in read(agency).get("marterials") or []:
        record(material.get("source_path"), agency)
    for file in sorted(folder.glob("subdraft/*/draft_content.json")):
        draft_paths(read(file), file)
    for file in sorted(folder.glob("Timelines/*/attachment/patch/mini_draft.json")):
        mini = read(file).get("mini_draft_data") or {}
        for draft in [mini, *(mini.get("material_drafts") or [])]:
            for segment in draft.get("segments") or []:
                material = segment.get("material") or {}
                if material.get("type") in ("video", "photo", "sound", "music", "audio"):
                    record(material.get("path"), file)

    results = list(paths.values())
    names = set()
    for material in read(folder / "key_value.json").values():
        if not isinstance(material, dict):
            continue
        name = material.get("materialName")
        if not isinstance(name, str) or not name or Path(name).name != name:
            continue
        folded = name.casefold()
        if folded not in names and Path(name).suffix.lower() in media_suffixes:
            names.add(folded)
            results.append({"filename": name, "match_type": "filename_only",
                            "usage": "sidecar", "evidence": ["key_value.json"]})
    return results


_SOURCE_INDEX = {}
_SOURCE_INDEX_LOCK = threading.Lock()


def _source_stamp(path: Path) -> tuple[int, int, int, int] | None:
    try:
        stat = path.stat()
        return stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size
    except OSError:
        return None


def _sidecar_signature(folder: Path) -> dict:
    paths = [folder / "draft_agency_config.json", folder / "key_value.json",
             *folder.glob("subdraft/*/draft_content.json"),
             *folder.glob("Timelines/*/attachment/patch/mini_draft.json")]
    return {path: _source_stamp(path) for path in paths}


def _source_records(folder: Path):
    cached = _SOURCE_INDEX.get(folder)
    if cached:
        signature, sides, rows, skipped, sidecar_rows = cached
        if (all(_source_stamp(p) == stamp for p, stamp in signature.items())
                and (sides is None or _sidecar_signature(folder) == sides)):
            return rows, skipped, sidecar_rows

    project_file = folder / "Timelines" / "project.json"
    signature = {p: _source_stamp(p) for p in
                 (project_file, cw.draft_file(folder), folder / "draft_meta_info.json")}
    rows, skipped = [], []
    used = set()
    incomplete = False
    main_id, main_name = ctim.active_timeline_id(folder)
    timelines = [(main_id, main_name or "Timeline 01", cw.draft_file(folder))]
    timelines.extend(ctim.secondary_timeline_paths(folder))
    # Watch declared secondary files even if one has not reached disk yet.
    try:
        tabs = json.loads(project_file.read_bytes()).get("timelines") or []
        for tab in tabs:
            if tab.get("id") and not tab.get("is_marked_delete"):
                path = ctim._tl_info_path(folder, tab["id"])
                signature[path] = _source_stamp(path)
    except (OSError, ValueError):
        pass
    for tid, name, file in timelines:
        try:
            info = json.loads(file.read_bytes())
            fps = float(info.get("fps") or 30)
            nominal = max(1, round(fps))
            mats = {m["id"]: m["path"] for group in ("videos", "audios")
                    for m in info["materials"].get(group, []) if m.get("path")}
            for track in info.get("tracks", []):
                for seg in track.get("segments", []):
                    path = mats.get(seg.get("material_id"))
                    if not path:
                        continue
                    used.add(path.casefold())
                    tr = seg["target_timerange"]
                    start = tr["start"] / cw.US
                    seconds, frame = divmod(round(start * fps), nominal)
                    rows.append({"path": path, "timeline": name, "timeline_id": tid,
                                 "segment_id": seg["id"], "start_s": start,
                                 "end_s": (tr["start"] + tr["duration"]) / cw.US,
                                 "timecode": f"{seconds//3600:02}:{seconds//60%60:02}:{seconds%60:02}:{frame:02}",
                                 "usage": "timeline"})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            incomplete = True
            skipped.append({"timeline": name, "error": str(exc)[:120]})
    try:
        meta = json.loads((folder / "draft_meta_info.json").read_bytes())
        for group in meta.get("draft_materials", []):
            if group.get("type") == 0:
                for item in group.get("value") or []:
                    path = item.get("file_Path") or ""
                    if path and path.casefold() not in used:
                        used.add(path.casefold())
                        rows.append({"path": path, "usage": "bin_unverified" if incomplete else "bin_only"})
    except (OSError, ValueError) as exc:
        incomplete = True
        skipped.append({"error": str(exc)[:120]})
    for row in rows:
        row["match_type"] = "path"
    sides = _sidecar_signature(folder) if incomplete else None
    sidecar_rows = _source_from_sidecars(folder) if incomplete else []
    records = [(row["path"].casefold(), row) for row in rows]
    _SOURCE_INDEX[folder] = signature, sides, records, skipped, sidecar_rows
    return records, skipped, sidecar_rows


@mcp.tool(name="capcut_find_source", annotations=READ_ONLY)
def capcut_find_source(query: str, offset: int = 0, limit: int = 100) -> dict[str, Any]:
    """Find uses of a source filename or path fragment across local projects and timeline tabs.
    Returns timeline position in seconds and HH:MM:SS:FF (nominal fps), segment id, and bin-only matches.
    For unreadable projects, also look in CapCut sidecars. match_type is "path" or "filename_only".
    Sidecar matches give evidence filenames. They do not verify a current timeline position.
    Unreadable timelines are reported separately. Match is case insensitive."""
    needle = query.strip().replace("\\", "/").casefold()
    if not needle or offset < 0 or not 1 <= limit <= 500:
        return {"error": "Provide a filename or path, offset >= 0 and limit 1..500."}
    rows, skipped = [], []
    with _SOURCE_INDEX_LOCK:
        seen = set()
        for entry in _root_entries():
            if entry.get("tm_draft_removed") or not entry.get("draft_fold_path"):
                continue
            folder = Path(entry["draft_fold_path"])
            seen.add(folder)
            project = {"draft": entry.get("draft_name") or folder.name, "draft_id": entry.get("draft_id")}
            primary, unreadable, sides = _source_records(folder)
            skipped.extend({**project, **error} for error in unreadable)
            matches = [row for path, row in primary if needle in path]
            rows.extend({**project, **row} for row in matches)
            if not sides:
                continue
            known_paths = {row["path"].casefold() for row in matches}
            known_names = {Path(path).name for path in known_paths}
            for row in sides:
                if "path" in row:
                    path = row["path"].casefold()
                    if needle in path and path not in known_paths:
                        rows.append({**project, **row})
                        known_names.add(row["filename"].casefold())
                elif "/" not in needle:
                    name = row["filename"].casefold()
                    if needle in name and name not in known_names:
                        rows.append({**project, **row})
        for folder in _SOURCE_INDEX.keys() - seen:
            del _SOURCE_INDEX[folder]
    return {"matches": rows[offset:offset + limit], "total": len(rows), "offset": offset,
            "has_more": offset + limit < len(rows), "skipped_count": len(skipped), "skipped": skipped[:20]}


@mcp.tool(name="capcut_list_drafts", annotations=READ_ONLY)
def capcut_list_drafts(query: str = "", limit: int = 20, offset: int = 0, media_query: str = "") -> dict[str, Any]:
    """List CapCut drafts (projects), newest modified first.

    Args:
        query: Optional case-insensitive substring of the draft name, e.g. "TikTok" or "1118".
        limit: Max drafts to return (1-100).
        offset: Skip this many results, for pagination.
        media_query: Optional case-insensitive substring matched against video/audio source paths inside each
            draft (e.g. "/source/Ford/" or "C7856"), useful when project names do not match footage folders.

    Returns {total, count, offset, has_more, next_offset, drafts:[{name, id, modified, duration_s, encrypted}]}.
    """
    limit = max(1, min(limit, 100))
    entries = [e for e in _root_entries() if query.lower() in e.get("draft_name", "").lower()]
    entries.sort(key=lambda e: e.get("tm_draft_modified", 0), reverse=True)
    mq = media_query.strip().lower().replace("\\", "/")
    matched_by_fold: dict[str, list[str]] = {}
    if mq:
        filtered = []
        for e in entries:
            fold = str(e.get("draft_fold_path") or "")
            jp = cw.draft_file(Path(fold)) if fold else Path(e.get("draft_json_file") or "")
            if not jp or not jp.exists():
                continue
            try:
                raw = jp.read_bytes()
            except OSError:
                continue
            if not raw.startswith(b"{"):
                continue
            if mq not in raw.decode("utf-8", "ignore").lower().replace("\\", "/"):
                continue
            try:
                data = json.loads(raw)
            except (UnicodeDecodeError, ValueError):
                continue
            mats = data.get("materials") or {}
            hits: list[str] = []
            seen: set[str] = set()
            for kind in ("videos", "audios"):
                for m in mats.get(kind) or []:
                    mp = str(m.get("path") or "")
                    if mp and mp not in seen and mq in mp.lower().replace("\\", "/"):
                        seen.add(mp)
                        hits.append(mp)
                        if len(hits) >= 5:
                            break
                if len(hits) >= 5:
                    break
            if hits:
                matched_by_fold[fold or e.get("draft_name") or ""] = hits
                filtered.append(e)
        entries = filtered
    page = entries[offset : offset + limit]
    drafts = []
    for e in page:
        fold = str(e.get("draft_fold_path") or "")
        row: dict[str, Any] = {
            "name": e.get("draft_name"),
            "id": e.get("draft_id"),
            "modified": _ts(e.get("tm_draft_modified")),
            "duration_s": _sec(e.get("tm_duration")),
            "encrypted": _is_encrypted(Path(e.get("draft_json_file") or cw.draft_file(Path(fold)))),
        }
        if mq:
            row["matched_media"] = matched_by_fold.get(fold or e.get("draft_name") or "", [])
        drafts.append(row)
    more = offset + len(page) < len(entries)
    return {
        "total": len(entries),
        "count": len(drafts),
        "offset": offset,
        "has_more": more,
        "next_offset": offset + len(page) if more else None,
        "drafts": drafts,
    }


@mcp.tool(name="capcut_get_draft", annotations=READ_ONLY)
def capcut_get_draft(draft: str) -> dict[str, Any]:
    """Summarize one draft: canvas, fps, duration, tracks and material counts.

    Args:
        draft: Exact draft name, draft id, or a unique part of the name.
    """
    try:
        folder, d = _load(draft)
    except DraftError as e:
        return {"error": str(e)}
    canvas = d.get("canvas_config", {})
    out: dict[str, Any] = {
        "name": folder.name,
        "id": d.get("id"),
        "folder": str(folder),
        "duration_s": _sec(d.get("duration")),
        "fps": d.get("fps"),
        "canvas": {"width": canvas.get("width"), "height": canvas.get("height"), "ratio": canvas.get("ratio")},
        "created": _ts(d.get("create_time")),
        "app_version": d.get("last_modified_platform", {}).get("app_version"),
        "tracks": [
            {
                "index": i,
                "type": t.get("type"),
                "name": t.get("name") or None,
                "id": t.get("id"),
                "segments": len(t.get("segments", [])),
            }
            for i, t in enumerate(d.get("tracks", []))
        ],
        "materials": {k: len(v) for k, v in d.get("materials", {}).items() if isinstance(v, list) and v},
    }
    rng = cw.export_range_info(d)
    if rng:
        out["export_range"] = rng  # In / Out marked in CapCut: Export renders only this span
    tl_info = ctim.brief(folder)
    if tl_info:
        out["active_timeline"] = tl_info.get("active_timeline")
        if len(tl_info.get("timelines") or []) > 1:
            out["timelines"] = tl_info["timelines"]
    return out


@mcp.tool(name="capcut_list_segments", annotations=READ_ONLY)
@_tracks
def capcut_list_segments(draft: str, track_index: int | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """List timeline segments (clips, text, audio, effects) with their timing in seconds.

    Args:
        draft: Exact draft name, draft id, or a unique part of the name.
        track_index: (Index, track name or track id.) Only this track (see capcut_get_draft); omit for all tracks.
        limit: Max segments to return (1-200).
        offset: Skip this many segments, for pagination.

    Each segment: {id, track, track_type, visible, start_s, end_s, duration_s, source_start_s, speed, volume, material}.
    """
    try:
        _, d = _load(draft)
    except DraftError as e:
        return {"error": str(e)}
    tracks = d.get("tracks", [])
    if track_index is not None and not (0 <= track_index < len(tracks)):
        return {"error": f"track_index must be 0..{len(tracks) - 1}."}
    idx = _material_index(d)
    rows = []
    for i, t in enumerate(tracks):
        if track_index is not None and i != track_index:
            continue
        t_attr = int(t.get("attribute") or 0)
        for s in t.get("segments", []):
            tr = s.get("target_timerange") or {}
            src = s.get("source_timerange") or {}
            kind, m = idx.get(s.get("material_id"), ("unknown", {}))
            row: dict[str, Any] = {
                "id": s.get("id"),
                "track": i,
                "track_type": t.get("type"),
                "visible": bool(s.get("visible", True)),
                "start_s": _sec(tr.get("start")),
                "end_s": _sec((tr.get("start") or 0) + (tr.get("duration") or 0)),
                "duration_s": _sec(tr.get("duration")),
                "source_start_s": _sec(src.get("start")) if src else None,
                "speed": s.get("speed"),
                "volume": s.get("volume"),
                "material": _describe_material(kind, m) if m else None,
                "keyframes": sorted({c.get("property_type", "").removeprefix("KFType") for c in s.get("common_keyframes") or []}) or None,
                "transition_after": next((idx[r][1].get("name") for r in s.get("extra_material_refs", [])
                                          if r in idx and idx[r][0] == "transitions"), None),
            }
            if t_attr & 1:
                row["track_muted"] = True
            if t_attr & 2:
                row["track_hidden"] = True
            rows.append(row)
    rows.sort(key=lambda r: (r["start_s"] or 0, r["track"]))
    limit = max(1, min(limit, 200))
    page = rows[offset : offset + limit]
    more = offset + len(page) < len(rows)
    return {"total": len(rows), "count": len(page), "has_more": more, "next_offset": offset + len(page) if more else None, "segments": page}


@mcp.tool(name="capcut_get_segment", annotations=READ_ONLY)
def capcut_get_segment(draft: str, segment_id: str) -> dict[str, Any]:
    """Inspect one segment in full detail: timing, visibility, track state, transform, crop, material info,
    attached LUT/color/HSL/curves/wheels/blend/effects/animations/masks/fades, and keyframe points.

    Args:
        draft: Draft name or id.
        segment_id: Segment id from capcut_list_segments.
    """
    try:
        d = cw.Draft(_resolve(draft))
        t, seg, _ = d.find_segment(segment_id)
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}
    ti = d.tracks.index(t)
    t_attr = int(t.get("attribute") or 0)
    tr = seg.get("target_timerange") or {}
    src = seg.get("source_timerange") or {}
    idx = d._mat_index()
    kind, m = idx.get(seg.get("material_id"), ("unknown", {}))

    mat_out: dict[str, Any] = {"kind": kind, "type": m.get("type")} if m else {"kind": kind}
    if m:
        if m.get("material_name") or m.get("name"):
            mat_out["name"] = m.get("material_name") or m.get("name")
        if m.get("path"):
            mat_out["path"] = m.get("path")
        if m.get("width") and m.get("height"):
            mat_out["width"], mat_out["height"] = m.get("width"), m.get("height")
        if m.get("duration") and kind in ("videos", "audios"):
            mat_out["duration_s"] = _sec(m.get("duration"))
        if kind == "videos":
            mat_out["has_audio"] = bool(m.get("has_audio", True))
            if m.get("has_sound_separated"):
                mat_out["has_sound_separated"] = True
            crop = m.get("crop") or {}
            def_crop = {"upper_left_x": 0.0, "upper_left_y": 0.0, "upper_right_x": 1.0, "upper_right_y": 0.0,
                        "lower_left_x": 0.0, "lower_left_y": 1.0, "lower_right_x": 1.0, "lower_right_y": 1.0}
            if any(abs(float(crop.get(k, v)) - v) > 1e-4 for k, v in def_crop.items()):
                mat_out["crop"] = {k: round(float(crop.get(k, v)), 4) for k, v in def_crop.items()}
            algos = [a.get("type") for a in (m.get("video_algorithm") or {}).get("algorithms") or [] if a.get("type")]
            if algos:
                mat_out["algorithms"] = algos
            mat_sub = m.get("matting") or {}
            if mat_sub.get("flag"):
                mat_out["matting_flag"] = mat_sub.get("flag")
        elif kind == "texts":
            mat_out["text"] = _text_of(m)
            for k in ("font_size", "text_color", "border_color", "border_width", "has_shadow",
                      "background_color", "background_alpha", "alignment", "typesetting", "font_path"):
                if m.get(k) not in (None, "", False):
                    mat_out[k] = m.get(k)
        elif kind == "drafts":
            sub = m.get("draft") or {}
            stks = sub.get("tracks") or []
            mat_out["sub_tracks"] = len(stks)
            mat_out["sub_segments"] = sum(len(x.get("segments") or []) for x in stks)

    out: dict[str, Any] = {
        "draft": d.folder.name,
        "id": seg.get("id"),
        "track": ti,
        "track_type": t.get("type"),
        "track_name": t.get("name") or None,
        "track_muted": bool(t_attr & 1),
        "track_hidden": bool(t_attr & 2),
        "visible": bool(seg.get("visible", True)),
        "start_s": _sec(tr.get("start")),
        "end_s": _sec((tr.get("start") or 0) + (tr.get("duration") or 0)),
        "duration_s": _sec(tr.get("duration")),
        "source_start_s": _sec(src.get("start")) if src else None,
        "source_duration_s": _sec(src.get("duration")) if src else None,
        "speed": seg.get("speed"),
        "volume": seg.get("volume"),
    }
    clip = seg.get("clip")
    if isinstance(clip, dict):
        trf = clip.get("transform") or {}
        scl = clip.get("scale") or {}
        flp = clip.get("flip") or {}
        out["transform"] = {
            "x": trf.get("x", 0.0), "y": trf.get("y", 0.0),
            "scale_x": scl.get("x", 1.0), "scale_y": scl.get("y", 1.0),
            "uniform_scale": bool((seg.get("uniform_scale") or {}).get("on", True)),
            "rotation": clip.get("rotation", 0.0),
            "alpha": clip.get("alpha", 1.0),
            "flip_horizontal": bool(flp.get("horizontal", False)),
            "flip_vertical": bool(flp.get("vertical", False)),
        }
    out["material"] = mat_out

    attached: dict[str, Any] = {}
    for r in seg.get("extra_material_refs") or []:
        rk, rm = idx.get(r, ("", None))
        if not rm:
            continue
        if rk == "effects":
            et = rm.get("type")
            if et == "lut":
                attached["lut"] = {"name": rm.get("name"), "intensity": rm.get("value")}
            elif et == "filter":
                attached.setdefault("filters", []).append({"name": rm.get("name"), "intensity": rm.get("value")})
            elif et == "mix_mode":
                attached["blend_mode"] = {"name": rm.get("name"), "opacity": rm.get("value")}
            elif et == "text_shape":
                attached["bubble"] = rm.get("name") or rm.get("effect_id")
            elif et == "text_effect":
                attached["text_effect"] = rm.get("name") or rm.get("effect_id")
            else:
                attached.setdefault("color_adjust", {})[et or rm.get("name") or r] = rm.get("value")
        elif rk == "video_effects":
            attached.setdefault("video_effects", []).append(rm.get("name") or rm.get("effect_id"))
        elif rk == "hsl":
            attached.setdefault("hsl", {})[rm.get("hsl_color_type") or r] = {
                k: rm.get(k) for k in ("hue", "saturation", "luminance") if rm.get(k) is not None
            }
        elif rk == "color_curves":
            attached["curves"] = True
        elif rk in ("log_color_wheels", "primary_color_wheels"):
            attached["color_wheels"] = {"mode": "log" if rk == "log_color_wheels" else "primary",
                                        "intensity": rm.get("intensity")}
        elif rk == "material_animations":
            anims = [{"type": a.get("type"), "name": a.get("name"), "duration_s": _sec(a.get("duration"))}
                     for a in rm.get("animations") or []]
            if anims:
                attached["animations"] = anims
        elif rk == "common_mask":
            attached.setdefault("masks", []).append({
                "shape": rm.get("name") or rm.get("resource_type"),
                "invert": rm.get("invert"),
                "feather": (rm.get("config") or {}).get("feather"),
            })
        elif rk == "transitions":
            attached["transition_after"] = {"name": rm.get("name"), "duration_s": _sec(rm.get("duration"))}
        elif rk == "audio_fades":
            fi, fo = rm.get("fade_in_duration") or 0, rm.get("fade_out_duration") or 0
            if fi or fo:
                attached["audio_fades"] = {"fade_in_s": _sec(fi), "fade_out_s": _sec(fo)}
        elif rk == "audio_effects":
            attached.setdefault("audio_effects", []).append(rm.get("name") or rm.get("tone_type"))
        elif rk == "realtime_denoises" and rm.get("is_denoise"):
            attached["denoise"] = True
        elif rk == "loudnesses" and rm.get("enable"):
            attached["loudness"] = {"target": rm.get("target_loudness")}
        elif rk == "vocal_separations" and rm.get("choice"):
            attached["vocal_separation"] = rm.get("choice")
    if attached:
        out["attached"] = attached

    kfs_out = []
    src0, spd = d._kf_base_rate(seg)
    is_media = t.get("type") in ("video", "audio")
    for c in seg.get("common_keyframes") or []:
        pts = c.get("keyframe_list") or []
        if not pts:
            continue
        row_pts = []
        for kp in pts:
            off = int(kp.get("time_offset") or 0)
            t_seg = round((off - src0) / max(spd, 1e-6) / cw.US, 4) if is_media else round(off / cw.US, 4)
            pt: dict[str, Any] = {"t_s": t_seg, "value": (kp.get("values") or [None])[0]}
            if is_media and (src0 != 0 or abs(spd - 1.0) > 1e-4):
                pt["source_t_s"] = round(off / cw.US, 4)
            row_pts.append(pt)
        kfs_out.append({
            "property": (c.get("property_type") or "").removeprefix("KFType"),
            "count": len(row_pts),
            "points": row_pts,
        })
    if kfs_out:
        out["keyframes"] = kfs_out
    return out


@mcp.tool(name="capcut_list_texts", annotations=READ_ONLY)
def capcut_list_texts(draft: str) -> dict[str, Any]:
    """List every text/caption on the timeline with timing, font, size and color.

    Args:
        draft: Exact draft name, draft id, or a unique part of the name.
    """
    try:
        _, d = _load(draft)
    except DraftError as e:
        return {"error": str(e)}
    idx = _material_index(d)
    out = []
    for i, t in enumerate(d.get("tracks", [])):
        for s in t.get("segments", []):
            kind, m = idx.get(s.get("material_id"), (None, None))
            if kind != "texts":
                continue
            tr = s.get("target_timerange") or {}
            font = None
            try:
                styles = json.loads(m.get("content", "{}")).get("styles", [])
                font = Path(styles[0]["font"]["path"]).stem if styles and styles[0].get("font", {}).get("path") else None
            except (ValueError, KeyError, TypeError):
                pass
            clip = s.get("clip") or {}
            anims = []
            for r in s.get("extra_material_refs") or []:
                k2, h = idx.get(r, (None, None))
                if k2 == "material_animations":
                    anims += [{"kind": a.get("type"), "name": a.get("name"), "duration_s": _sec(a.get("duration"))}
                              for a in h.get("animations", []) if a.get("name")]
            out.append(
                {
                    "segment_id": s.get("id"),
                    "animations": anims,
                    "track": i,
                    "start_s": _sec(tr.get("start")),
                    "end_s": _sec((tr.get("start") or 0) + (tr.get("duration") or 0)),
                    "text": _text_of(m),
                    "font": font,
                    "font_size": round(m.get("font_size", 0), 2) if m.get("font_size") else None,
                    "color": m.get("text_color"),
                    "position": clip.get("transform"),
                    "scale": clip.get("scale"),
                }
            )
    out.sort(key=lambda r: r["start_s"] or 0)
    return {"count": len(out), "texts": out}


@mcp.tool(name="capcut_list_media", annotations=READ_ONLY)
def capcut_list_media(draft: str, only_missing: bool = False) -> dict[str, Any]:
    """List video/image/audio files a draft uses and whether each still exists on disk.

    Args:
        draft: Exact draft name, draft id, or a unique part of the name.
        only_missing: Return only files that are missing (offline media).
    """
    try:
        folder, d = _load(draft)
    except DraftError as e:
        return {"error": str(e)}
    files = []
    for kind in ("videos", "audios"):
        for m in d.get("materials", {}).get(kind, []):
            path = m.get("path") or ""
            if not path:
                continue
            resolved = cw._resolve_draft_path(folder, path)
            exists = Path(resolved).exists()
            if only_missing and exists:
                continue
            files.append(
                {
                    "kind": m.get("type") or kind,
                    "name": m.get("material_name") or m.get("name") or Path(resolved).name,
                    "path": resolved if resolved != path else path,
                    "exists": exists,
                    "duration_s": _sec(m.get("duration")),
                    "size": f"{m['width']}x{m['height']}" if m.get("width") else None,
                }
            )
    return {"count": len(files), "missing": sum(not f["exists"] for f in files), "files": files}


# ---------- write tools ----------

WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)




def _ui_locked(fn):
    """Only one Claude session drives CapCut's window at a time; others wait up to 3 minutes."""
    import functools

    @functools.wraps(fn)
    def run(*a, **k):
        try:
            with clock.UI.hold(fn.__name__, 180):
                return fn(*a, **k)
        except clock.LockBusy as e:
            return {"error": f"CapCut's window is busy: {e}"}
    return run


def _edit(draft: str, fn) -> dict[str, Any]:
    """Load a draft, apply fn(Draft) -> dict, save with backup, return result.
    Inside capcut_batch the shared in-memory draft is used and nothing is saved here."""
    if _BATCH:
        d = _BATCH["d"]
        try:
            if _resolve(draft) != _BATCH["folder"]:
                raise cw.WriteError("Every op in a batch must edit the batch's draft.")
            result = fn(d)
        except (DraftError, cw.WriteError) as e:
            return {"error": str(e)}
        result.update(draft=d.folder.name)
        return result
    try:
        folder = _resolve(draft)
        cw.ensure_closed(folder)
        other = clock.other_writer(folder)
        with clock.draft_lock(folder).hold(f"editing {folder.name}", 60):
            d = cw.Draft(folder)  # loaded inside the lock, so another session's write is never lost
            before = _lint_cached(d)
            result = fn(d)
            backup = d.save()
            clock.note_write(folder, _caller_tool())
    except (DraftError, cw.WriteError, clock.LockBusy) as e:
        return {"error": str(e)}
    result.update(draft=d.folder.name, draft_duration_s=_sec(d.data["duration"]), backup=backup)
    after = _lint_warn(result, before, d.data)
    if after is not None:
        _LINT_CACHE[str(d.info_path)] = (_stat_key(d.info_path), after)
    if other:
        result["warning"] = (f"Another Claude session (pid {other['pid']}) also edited this draft "
                             f"{other['seconds_ago']} s ago; check that the two sets of edits fit together.")
    return result


_LINT_CACHE: dict[str, tuple[tuple | None, dict[str, Any]]] = {}


def _stat_key(p: Path) -> tuple | None:
    """Draft file identity plus the lint inputs (profile, allow-list), so a refreshed profile re-lints."""
    try:
        st = p.stat()
        prof = cval.PROFILE.stat().st_mtime_ns if cval.PROFILE.exists() else 0
        allow = cval.ALLOW.stat().st_mtime_ns if cval.ALLOW.exists() else 0
        return st.st_mtime_ns, st.st_size, prof, allow
    except OSError:
        return None


def _lint_cached(d: "cw.Draft") -> dict[str, Any] | None:
    """Lint of the draft as loaded; reuses the previous edit's result while the file is unchanged on disk."""
    hit = _LINT_CACHE.get(str(d.info_path))
    key = _stat_key(d.info_path)
    if hit and key is not None and hit[0] == key:
        return hit[1]
    return _lint(d.data)


def _lint(data: dict[str, Any]) -> dict[str, Any] | None:
    try:
        return cval.validate(data)
    except Exception:  # noqa: BLE001 - the lint must never break an edit
        return None


def _lint_warn(result: dict[str, Any], before: dict[str, Any] | None,
               data: dict[str, Any]) -> dict[str, Any] | None:
    """Add a warning when the edit wrote values CapCut never writes (they can make CapCut quit on open).
    Returns the lint of the saved draft (reused as the next edit's 'before')."""
    if before is None:
        return None
    after = _lint(data)
    if after is None:
        return None
    new = cval.new_issues(before, after)
    if new:
        result["check"] = {
            "warning": "This edit wrote values CapCut itself never writes; some make CapCut quit a while after the "
                       "project opens. Check them, or undo with capcut_restore_backup; capcut_open_and_watch "
                       "confirms whether CapCut stays up.",
            "issues": new[:10]}
    return after


def _caller_tool() -> str:
    """Name of the capcut_* tool that called _edit. Walks raw frames: inspect.stack() reads every frame's source
    from disk, which cost tens of ms per edit."""
    import sys
    fr = sys._getframe(2)
    for _ in range(6):
        if fr is None:
            break
        if fr.f_code.co_name.startswith("capcut_"):
            return fr.f_code.co_name
        fr = fr.f_back
    return ""


@mcp.tool(name="capcut_name_track", annotations=WRITE)
@_tracks
def capcut_name_track(draft: str, track_index: int, name: str) -> dict[str, Any]:
    """Name a track (or rename it; "" clears the name), as when renaming it in CapCut's track header.
    Other tools then accept the name wherever they take track_index, which stays right when tracks are added or
    removed (indexes shift: deleting the last clip of an unnamed track removes that track). Named tracks are kept
    when their last clip is deleted (so a batch can empty and refill them), but CapCut drops empty tracks when it
    opens the project. CapCut keeps the names (shown nowhere on the timeline header in 9.8). Names must be unique in the draft. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        track_index: The track: index, current name, or track id (see capcut_get_draft).
        name: New name, e.g. "graphics", "watermark", "sfx", "music".
    """
    return _edit(draft, lambda d: d.name_track(int(track_index), name))


@mcp.tool(name="capcut_create_track", annotations=WRITE)
@_tracks
def capcut_create_track(draft: str, track_type: str, name: str = "", above: int | None = None,
                        below: int | None = None) -> dict[str, Any]:
    """Create a new track (optionally named and placed above/below another track). Note: CapCut drops empty
    tracks when it opens the project, so add at least one segment to the track before opening CapCut (works
    great inside capcut_batch). The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        track_type: One of 'video', 'audio', 'text', 'effect', 'sticker', 'filter', 'adjust'.
        name: Optional unique track name, e.g. "SFX 1", "graphics", "music".
        above: Optional track (index, name, or id) to insert right above.
        below: Optional track (index, name, or id) to insert right below.
    """
    return _edit(draft, lambda d: d.create_track(
        track_type, name, int(above) if above is not None else None, int(below) if below is not None else None))


@mcp.tool(name="capcut_set_track_state", annotations=WRITE)
@_tracks
def capcut_set_track_state(draft: str, track_index: int, muted: bool | None = None,
                           hidden: bool | None = None) -> dict[str, Any]:
    """Mute/unmute or hide/show an entire track (same flags CapCut writes for the track header icons).
    The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        track_index: The track (index, name, or id).
        muted: True to mute, False to unmute (video and audio tracks).
        hidden: True to hide, False to show (visual tracks: video, text, sticker, effect, filter, adjust).
    """
    return _edit(draft, lambda d: d.set_track_state(int(track_index), muted, hidden))


@mcp.tool(name="capcut_batch", annotations=WRITE)
def capcut_batch(draft: str, ops: list[dict[str, Any]], dry_run: bool = False) -> dict[str, Any]:
    """Run many edits on one draft as one write: loads the draft once, applies every op in order in memory, then
    saves once with one backup. If any op fails, nothing is written (all or nothing) and the failing op is named.
    Much faster than separate calls for revision passes (dozens of moves, text updates, deletes, adds).

    Each op is {"tool": "<write tool name>", "args": {...}} with the same args as that tool, minus draft (it is
    filled in). "tool" may omit the "capcut_" prefix. To use a value returned by an earlier op, write the string
    "$N.key" (N = 0-based op number), e.g. {"tool": "align_text", "args": {"segment_id": "$0.segment_id",
    "horizontal": "left", "margin": 120}} after an add_text op; nested keys work too ("$2.results.0.x").
    Track args accept names / ids as everywhere. Transitions are checked once, after the last op: move a row of clips
    here and those that end up back to back keep them (transitions_dropped_on lists the rest). Every tool that edits one draft can be used (53: add_*,
    update_*, set_*, delete_segment, split_segment, align_text, name_track, import_media, auto_captions ...);
    not read tools (their data would be stale mid-batch), UI tools, export, or create / rename / duplicate /
    trash / restore. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        ops: The edits, in order (up to 500).
        dry_run: Apply everything in memory and report the results, but write nothing.
    """
    if not ops:
        return {"error": "ops is empty."}
    if len(ops) > 500:
        return {"error": "At most 500 ops per batch."}
    if _BATCH:
        return {"error": "Batches cannot be nested."}
    try:
        folder = _resolve(draft)
        cw.ensure_closed(folder)
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}
    other = clock.other_writer(folder)
    lock = clock.draft_lock(folder)
    try:
        with lock.hold(f"batch on {folder.name}", 60):
            out = _run_batch(draft, folder, ops, dry_run)
    except clock.LockBusy as e:
        return {"error": str(e)}
    if other and isinstance(out, dict) and out.get("written"):
        out["warning"] = (f"Another Claude session (pid {other['pid']}) also edited this draft "
                          f"{other['seconds_ago']} s ago; check that the two sets of edits fit together.")
    return out


def _run_batch(draft: str, folder: Path, ops: list[dict[str, Any]], dry_run: bool) -> dict[str, Any]:
    try:
        d = cw.Draft(folder)
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}
    lint_before = _lint(d.data)
    results: list[Any] = []

    def deref(v: Any) -> Any:
        if isinstance(v, str) and re.fullmatch(r"\$\d+(\.[^.]+)+", v):
            parts = v[1:].split(".")
            cur: Any = results[int(parts[0])] if int(parts[0]) < len(results) else None
            for k in parts[1:]:
                if isinstance(cur, list) and k.lstrip("-").isdigit():
                    cur = cur[int(k)] if -len(cur) <= int(k) < len(cur) else None
                elif isinstance(cur, dict):
                    if k in cur:
                        cur = cur.get(k)
                    elif k == "track_index" and "track" in cur:
                        cur = cur.get("track")
                    elif k == "track" and "track_index" in cur:
                        cur = cur.get("track_index")
                    else:
                        cur = None
                else:
                    cur = None
                if cur is None:
                    raise cw.WriteError(f"Reference {v} points to nothing.")
            return cur
        if isinstance(v, list):
            return [deref(x) for x in v]
        if isinstance(v, dict):
            return {k: deref(x) for k, x in v.items()}
        return v

    _BATCH.update(folder=folder, d=d)
    d.hold_transitions()
    try:
        for i, op in enumerate(ops):
            name = str((op or {}).get("tool") or "")
            name = name if name.startswith("capcut_") else "capcut_" + name
            fn = globals().get(name)
            if not fn or name not in BATCH_TOOLS:
                return {"error": f"op {i}: '{name}' cannot be used in a batch (not a single-step draft edit).",
                        "written": False}
            try:
                args = deref(dict(op.get("args") or {}))
            except cw.WriteError as e:
                return {"error": f"op {i} ({name}): {e}", "written": False, "done": i}
            args.pop("draft", None)
            try:
                r = fn(draft=draft, **args)
            except TypeError as e:
                return {"error": f"op {i} ({name}): bad args: {e}", "written": False, "done": i}
            except Exception as e:  # noqa: BLE001 - any failure aborts the whole batch, nothing is written
                return {"error": f"op {i} ({name}): {type(e).__name__}: {e}", "written": False, "done": i}
            if isinstance(r, dict) and r.get("error"):
                return {"error": f"op {i} ({name}): {r['error']}", "written": False, "done": i}
            if isinstance(r, dict):
                r.pop("draft", None)
            results.append(r)
    finally:
        _BATCH.clear()
    dropped = d.settle_transitions()
    dropped_field = {"transitions_dropped_on": dropped} if dropped else {}
    if dry_run:
        out = {"dry_run": True, "ops": len(results), "results": results, "written": False, **dropped_field}
        _lint_warn(out, lint_before, d.data)
        return out
    try:
        backup = d.save()
        clock.note_write(folder, "capcut_batch")
    except cw.WriteError as e:
        return {"error": str(e), "written": False}
    out = {"ops": len(results), "results": results, "written": True, "draft": folder.name,
           "draft_duration_s": _sec(d.data["duration"]), "backup": backup, **dropped_field}
    _lint_warn(out, lint_before, d.data)
    return out


@mcp.tool(name="capcut_create_draft", annotations=WRITE)
def capcut_create_draft(name: str, width: int = 1080, height: int = 1920, fps: float = 30.0) -> dict[str, Any]:
    """Create a new, empty CapCut project. CapCut must be closed.

    Args:
        name: Project name, also the folder name. Must not exist yet.
        width: Canvas width in px (1080 for 9:16 TikTok, 1920 for 16:9).
        height: Canvas height in px (1920 for 9:16 TikTok, 1080 for 16:9).
        fps: Frame rate, e.g. 25 or 30.
    """
    try:
        folder = cw.create_draft(DRAFT_ROOT, name, width, height, fps)
    except cw.WriteError as e:
        return {"error": str(e)}
    return {"created": name, "folder": str(folder), "canvas": f"{width}x{height}", "fps": fps}


@mcp.tool(name="capcut_rename_draft", annotations=WRITE)
def capcut_rename_draft(draft: str, new_name: str) -> dict[str, Any]:
    """Rename a project (name on CapCut's home screen and in the editor). The project folder is renamed too,
    because CapCut takes the name from the folder and would otherwise undo the rename when it saves.
    CapCut must be closed.

    Args:
        draft: Draft name or id.
        new_name: New project name.
    """
    try:
        return cw.rename_draft(_resolve(draft), new_name)
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}


@mcp.tool(name="capcut_duplicate_draft", annotations=WRITE)
def capcut_duplicate_draft(draft: str, new_name: str | None = None) -> dict[str, Any]:
    """Duplicate a project (CapCut's Duplicate): copies the folder to '<name>-copy' (or new_name) with a new
    project id; media files are referenced, not copied. The copy becomes the first project on CapCut's home
    screen. CapCut must be closed.

    Args:
        draft: Draft name or id.
        new_name: Name (and folder name) for the copy; default '<name>-copy'.
    """
    try:
        return cw.duplicate_draft(_resolve(draft), new_name)
    except (DraftError, cw.WriteError, OSError) as e:
        return {"error": str(e)}


@mcp.tool(name="capcut_trash_draft", annotations=DESTRUCTIVE)
def capcut_trash_draft(draft: str) -> dict[str, Any]:
    """Delete a project: remove it from CapCut's project list and move its folder to the macOS Trash
    (restorable from Finder until the Trash is emptied; the list row is saved in backups/). Ask the user before
    deleting a real project. CapCut must be closed.

    Args:
        draft: Exact draft name or id (partial names are refused here).
    """
    try:
        folder = _resolve(draft)
        if draft.strip().lower() not in (folder.name.lower(), _meta_name(folder).lower()) and \
                not any(e.get("draft_id", "").lower() == draft.strip().lower() for e in _root_entries()):
            return {"error": f"Pass the exact project name or id to delete (matched '{folder.name}')."}
        return cw.trash_draft(folder)
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}


@mcp.tool(name="capcut_list_timelines", annotations=READ_ONLY)
def capcut_list_timelines(draft: str) -> dict[str, Any]:
    """List all timelines inside one CapCut project (name, id, active flag, duration, fps, canvas, tracks).
    All other editing tools operate on whichever timeline is currently active (is_main=true).

    Args:
        draft: Draft name or id.
    """
    try:
        return ctim.list_timelines(_resolve(draft))
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}


@mcp.tool(name="capcut_create_timeline", annotations=WRITE)
def capcut_create_timeline(draft: str, name: str = "", width: int | None = None, height: int | None = None,
                           fps: float | None = None, copy_from: str | None = None,
                           switch: bool = True) -> dict[str, Any]:
    """Create a new timeline inside an existing CapCut project (appears as a new tab in CapCut's timeline dock).
    By default makes the new timeline active so subsequent edits go into it (pass switch=false to keep the
    current active timeline). Optionally clone another timeline via copy_from, or override width/height/fps.
    The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        name: Timeline tab name (default auto: "Timeline 02", "Timeline 03", ...). Must be unique in the project.
        width: Optional canvas width in px (defaults to active/source timeline's width).
        height: Optional canvas height in px (defaults to active/source timeline's height).
        fps: Optional frame rate 1..120 (defaults to active/source timeline's fps).
        copy_from: Optional existing timeline name or id to clone (tracks, clips, materials); omit for a blank timeline.
        switch: Make the new timeline active immediately (default True).
    """
    try:
        folder = _resolve(draft)
        cw.ensure_closed(folder)
        other = clock.other_writer(folder)
        with clock.draft_lock(folder).hold(f"create_timeline on {folder.name}", 60):
            before = _lint(json.loads((cw.draft_file(folder)).read_text(encoding="utf-8"))) if switch else None
            out = ctim.create_timeline(folder, name, width, height, fps, copy_from, switch)
            clock.note_write(folder, "capcut_create_timeline")
            if switch and before is not None:
                _lint_warn(out, before, json.loads((cw.draft_file(folder)).read_text(encoding="utf-8")))
            if other:
                out["warning"] = (f"Another Claude session (pid {other['pid']}) also edited this draft "
                                  f"{other['seconds_ago']} s ago; check that the two sets of edits fit together.")
            return out
    except (DraftError, cw.WriteError, clock.LockBusy, OSError, ValueError) as e:
        return {"error": str(e)}


@mcp.tool(name="capcut_switch_timeline", annotations=WRITE)
def capcut_switch_timeline(draft: str, timeline: str) -> dict[str, Any]:
    """Switch the active timeline in a multi-timeline project so subsequent MCP tools read/edit that timeline
    (and CapCut opens on that tab). The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        timeline: Target timeline name or id (see capcut_list_timelines).
    """
    try:
        folder = _resolve(draft)
        cw.ensure_closed(folder)
        other = clock.other_writer(folder)
        with clock.draft_lock(folder).hold(f"switch_timeline on {folder.name}", 60):
            out = ctim.switch_timeline(folder, timeline)
            clock.note_write(folder, "capcut_switch_timeline")
            if other:
                out["warning"] = (f"Another Claude session (pid {other['pid']}) also edited this draft "
                                  f"{other['seconds_ago']} s ago; check that the two sets of edits fit together.")
            return out
    except (DraftError, cw.WriteError, clock.LockBusy) as e:
        return {"error": str(e)}


@mcp.tool(name="capcut_rename_timeline", annotations=WRITE)
def capcut_rename_timeline(draft: str, timeline: str, new_name: str) -> dict[str, Any]:
    """Rename a timeline tab inside a CapCut project. The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        timeline: Timeline name or id (also accepts 'current').
        new_name: New unique timeline name.
    """
    try:
        folder = _resolve(draft)
        cw.ensure_closed(folder)
        with clock.draft_lock(folder).hold(f"rename_timeline on {folder.name}", 60):
            out = ctim.rename_timeline(folder, timeline, new_name)
            clock.note_write(folder, "capcut_rename_timeline")
            return out
    except (DraftError, cw.WriteError, clock.LockBusy) as e:
        return {"error": str(e)}


@mcp.tool(name="capcut_delete_timeline", annotations=DESTRUCTIVE)
def capcut_delete_timeline(draft: str, timeline: str) -> dict[str, Any]:
    """Delete one timeline from a multi-timeline project (backs up its draft_info.json first). Refuses to delete
    the last remaining timeline (use capcut_trash_draft instead). If deleting the active timeline, automatically
    switches to the first remaining one. The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        timeline: Timeline name or id to delete.
    """
    try:
        folder = _resolve(draft)
        cw.ensure_closed(folder)
        with clock.draft_lock(folder).hold(f"delete_timeline on {folder.name}", 60):
            out = ctim.delete_timeline(folder, timeline)
            clock.note_write(folder, "capcut_delete_timeline")
            return out
    except (DraftError, cw.WriteError, clock.LockBusy) as e:
        return {"error": str(e)}


def _meta_name(folder: Path) -> str:
    for e in _root_entries():
        if cw._same_fold(e.get("draft_fold_path"), folder):
            return e.get("draft_name", "")
    return ""


@mcp.tool(name="capcut_set_project", annotations=WRITE)
def capcut_set_project(draft: str, width: int | None = None, height: int | None = None,
                       fps: float | None = None) -> dict[str, Any]:
    """Change an existing project's canvas size / aspect ratio and frame rate (CapCut: Details > Modify).
    Clips keep their relative place on the canvas. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        width: Canvas width in px (e.g. 1080 for 9:16, 1920 for 16:9, 1080 for 1:1); None keeps it.
        height: Canvas height in px (e.g. 1920 for 9:16, 1080 for 16:9 or 1:1); None keeps it.
        fps: Frame rate, e.g. 25, 30, 60; None keeps it. CapCut snaps clip times to the new frame grid when it
            opens the project.
    """
    if width is None and height is None and fps is None:
        return {"error": "Give width, height and/or fps."}
    return _edit(draft, lambda d: d.set_canvas(width, height, fps))


@mcp.tool(name="capcut_add_video", annotations=WRITE)
@_tracks(allow_new=True)
def capcut_add_video(
    draft: str,
    path: str,
    start_s: float = 0.0,
    duration_s: float | None = None,
    source_start_s: float = 0.0,
    track_index: int | None = None,
    volume: float = 1.0,
    scale: float = 1.0,
    x: float = 0.0,
    y: float = 0.0,
    scale_x: float | None = None,
    scale_y: float | None = None,
) -> dict[str, Any]:
    """Put a video or image file on the timeline. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        path: Absolute path to a video (.mp4/.mov…) or image (.png/.jpg…).
        start_s: Where the clip starts on the timeline, seconds.
        duration_s: Length on the timeline. Video default: rest of the file; image default: 3 s.
        source_start_s: Trim: start this many seconds into the source video.
        track_index: (Index, track name or track id.) Video track to use. Omit to use the first free one (track 0 is the main track);
            a new overlay track is created when all are busy at that time.
        volume: Clip volume, 1.0 = original, 0 = mute.
        scale: 1.0 = fit to canvas; larger zooms in.
        x: Horizontal position, -1 (left edge) .. 1 (right edge), 0 = center.
        y: Vertical position, -1 (bottom) .. 1 (top), 0 = center.
        scale_x: Horizontal scale only (turns CapCut's Uniform scale off); overrides scale for X.
        scale_y: Vertical scale only (turns Uniform scale off); overrides scale for Y.
    """
    return _edit(draft, lambda d: d.add_media(path, start_s, duration_s, source_start_s, track_index, volume, scale, x, y,
                                              scale_x=scale_x, scale_y=scale_y))


@mcp.tool(name="capcut_add_audio", annotations=WRITE)
@_tracks(allow_new=True)
def capcut_add_audio(
    draft: str,
    path: str,
    start_s: float = 0.0,
    duration_s: float | None = None,
    source_start_s: float = 0.0,
    track_index: int | None = None,
    volume: float = 1.0,
) -> dict[str, Any]:
    """Put a music, voice-over or sound-effect file on an audio track. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        path: Absolute path to an audio file (.mp3/.wav/.m4a…) or a video whose sound you want.
        start_s: Where it starts on the timeline, seconds.
        duration_s: Length on the timeline; default is the rest of the file.
        source_start_s: Trim: start this many seconds into the file.
        track_index: (Index, track name or track id.) Audio track to use; omit to auto-pick a free track.
        volume: 1.0 = original, 0.3 for background music under a voice.
    """
    return _edit(draft, lambda d: d.add_audio(path, start_s, duration_s, source_start_s, track_index, volume))


@mcp.tool(name="capcut_add_text", annotations=WRITE)
@_tracks(allow_new=True)
def capcut_add_text(
    draft: str,
    text: str,
    start_s: float,
    duration_s: float = 3.0,
    font: str | None = None,
    font_size: float = 12.0,
    color: str = "#FFFFFF",
    stroke_color: str | None = None,
    stroke_width: float = 0.08,
    x: float = 0.0,
    y: float = 0.0,
    scale: float = 1.0,
    align: str = "center",
    track_index: int | None = None,
    preset: str | None = None,
    preset_position: bool = False,
    scale_x: float | None = None,
    scale_y: float | None = None,
) -> dict[str, Any]:
    """Add a text layer. Use \\n in text for line breaks. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        text: The text, Vietnamese is fine.
        start_s: Start time on the timeline, seconds.
        duration_s: How long it stays on screen.
        font: Font name installed on the Mac (e.g. "Gilmer Heavy", "Gilmer Bold") or a .ttf path. Default Gilmer Heavy.
        font_size: CapCut font size (CapCut's default is about 15).
        color: Fill color #RRGGBB.
        stroke_color: Outline color #RRGGBB, or omit for no outline.
        stroke_width: Outline thickness, CapCut scale 0..1 (0.08 is typical).
        x: -1 left .. 1 right, 0 = center.
        y: -1 bottom .. 1 top, 0 = center (e.g. -0.7 for lower third).
        scale: Overall size multiplier.
        align: "left", "center" or "right".
        track_index: (Index, track name or track id.) Text track to use; omit to auto-pick.
        preset: Text preset name (capcut_list_text_presets) to give the new text that look; the font/colour
            arguments above are then overridden by the preset.
        preset_position: Also take the preset's position, scale and rotation.
        scale_x: Horizontal scale only (turns CapCut's Uniform scale off); overrides scale for X.
        scale_y: Vertical scale only (turns Uniform scale off); overrides scale for Y.
    """
    if align not in ("left", "center", "right"):
        return {"error": "align must be left, center or right."}

    def run(d: cw.Draft) -> dict[str, Any]:
        r = d.add_text(text, start_s, duration_s, track_index, font, font_size, color, stroke_color, stroke_width,
                       x, y, scale, align, scale_x=scale_x, scale_y=scale_y)
        if preset:
            p = cpre.find(preset)
            cpre.apply(d, r["segment_id"], p["look"], preset_position)
            r["preset"] = p["name"]
        return r

    return _edit(draft, run)


@mcp.tool(name="capcut_add_keyframes", annotations=WRITE)
def capcut_add_keyframes(
    draft: str,
    segment_id: str,
    keyframes: list[dict[str, Any]],
    easing: str = "linear",
    replace: bool = False,
) -> dict[str, Any]:
    """Animate a segment with keyframes (zoom, pan, rotate, fade, volume ramps). The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Segment id from capcut_list_segments.
        keyframes: List of points. Each has time_s (seconds from the START OF THE SEGMENT) plus any of:
            x, y (-1..1 position, 0 = center), scale (1.0 = fit), scale_x / scale_y (separate width / height scale; turns Uniform scale off), rotation (degrees),
            alpha (0..1 opacity), volume (1.0 = original).
            Video: all; text: x, y, scale, rotation, alpha; audio: volume only.
            Example slow push-in: [{"time_s": 0, "scale": 1.0}, {"time_s": 3, "scale": 1.3}]
            Example fade in: [{"time_s": 0, "alpha": 0}, {"time_s": 0.5, "alpha": 1}]
        easing: How it moves between keyframes. "linear"; "ease" (slow at both ends: zooms and moves inside the
            frame); "ease_out" (fast start, long soft landing: things coming in); "ease_in" (slow start, fast end:
            things going out); "pop" (goes 6% past the target, then settles; about 0.5-1 s); "bounce" (10% past, a
            little back, settles). pop / bounce add their own keyframes in between; opacity and volume ease out instead.
            A keyframe can carry its own, for the move that ends there: in fast, hold, out fast =
            [{"time_s": 0, "x": -2}, {"time_s": 1, "x": 0, "easing": "ease_out"}, {"time_s": 3, "x": 0},
            {"time_s": 4, "x": 2, "easing": "ease_in"}].
        replace: True removes the segment's existing keyframes first; False merges (same time = overwrite).
    """
    return _edit(draft, lambda d: d.add_keyframes(segment_id, keyframes, easing, replace))


@mcp.tool(name="capcut_cache_report", annotations=READ_ONLY)
def capcut_cache_report(limit: int = 12) -> dict[str, Any]:
    """Report allocated disk bytes for CapCut's cache, MCP's cache and MCP UI previews.
    Lists the largest top-level cache groups. This tool only measures files."""
    if not 1 <= limit <= 100:
        return {"error": "limit must be between 1 and 100."}
    try:
        cache_root = cw.HERE / "cache"
        result = ccache.report({"capcut": clib.CACHE, "mcp": cache_root, "previews": cui.SHOTS}, limit)
        result["maintenance"] = ccache.maintenance_status(cache_root)
        result["app_maintenance"] = cappcache.status(cache_root)
        return result
    except OSError as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_search_resources", annotations=READ_ONLY)
def capcut_search_resources(
    kind: str | None = None,
    query: str = "",
    category: str = "",
    anim_type: str | None = None,
    only_new: bool = False,
    limit: int = 30,
    offset: int = 0,
    refresh: bool = False,
) -> dict[str, Any]:
    """Search CapCut's online resource lists (cached on this Mac by CapCut) for things you can download and use,
    including ones never used before. Each result says whether it is already downloaded and if it is Pro.

    Args:
        kind: "transition", "filter", "effect", "text_animation", "clip_animation", "sticker_animation", "bubble",
            "sticker", "text_effect" (Text > Effects word art), or "font" (Text > Fonts); omit for all.
        query: Words to look for in the name or panel category, e.g. "glitch"; several at once separated by commas
            ("christmas, firework, confetti, snow") return any of them, best matches first. Pro resources are
            listed like the others (this account has Pro), so pick by fit.
        category: Substring of a CapCut panel category, e.g. "Light", "Retro", "Trending", "Mask".
        anim_type: For animations: "in", "out", "loop", "caption" (text) or "group" (clip combo).
        only_new: Only resources not downloaded yet.
        limit: Max results (1-100).
        offset: For paging.
        refresh: Re-read CapCut's cache (done automatically when CapCut has fetched new lists).

    Only panels CapCut has shown at least once are in its cache; to see more of a panel, open it (and scroll) in
    CapCut once.
    """
    try:
        return clib.search(kind, query, category, anim_type, only_new, max(1, min(limit, 100)), offset, refresh)
    except clib.LibraryError as e:
        return {"error": str(e)}


@mcp.tool(name="capcut_download_resources", annotations=WRITE)
def capcut_download_resources(names_or_ids: list[str], kind: str | None = None, anim_type: str | None = None) -> dict[str, Any]:
    """Download CapCut resources (from capcut_search_resources) into CapCut's own cache and add them to this
    server's lists, so they can be used straight away with capcut_add_transition, capcut_add_filter /
    capcut_set_clip_builtin_filter, capcut_add_effect, capcut_set_text_animation, capcut_set_clip_animation,
    capcut_set_sticker_animation, capcut_add_sticker, capcut_set_text_effect, or capcut_add_text (for downloaded fonts). Already-downloaded ones are just registered.
    CapCut can stay open.

    Args:
        names_or_ids: Resource ids (safest) or exact names from capcut_search_resources.
        kind: Narrow down when a name exists in several kinds.
        anim_type: For animations that exist in several slots ("in"/"out"/...): register only this one.
    """
    return clib.download(names_or_ids, kind, anim_type)


@mcp.tool(name="capcut_list_transitions", annotations=READ_ONLY)
def capcut_list_transitions(query: str = "", refresh: bool = False) -> dict[str, Any]:
    """List transitions that CapCut has already downloaded on this Mac (only these can be used).

    Args:
        query: Optional substring filter, e.g. "fade", "zoom", "glare".
        refresh: Rescan all drafts first (after you used a new transition in CapCut).
    """
    if refresh:
        cw.refresh_transitions(DRAFT_ROOT)
    items = [t for t in cw.list_transitions() if query.lower() in t["name"].lower()]
    return {"count": len(items), "transitions": items}


@mcp.tool(name="capcut_add_transition", annotations=WRITE)
def capcut_add_transition(draft: str, segment_id: str, name: str, duration_s: float | None = None) -> dict[str, Any]:
    """Put a transition on the cut AFTER a clip (between it and the next clip on the same video track).
    Replaces any transition already on that cut. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Id of the clip BEFORE the cut (from capcut_list_segments).
        name: Transition name from capcut_list_transitions, e.g. "Cross Fade", "Pull in", "Glare".
        duration_s: Length in seconds; omit for the transition's default.
    """
    return _edit(draft, lambda d: d.add_transition(segment_id, name, duration_s))


@mcp.tool(name="capcut_remove_transition", annotations=DESTRUCTIVE)
def capcut_remove_transition(draft: str, segment_id: str) -> dict[str, Any]:
    """Remove the transition after a clip. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Id of the clip before the cut.
    """
    return _edit(draft, lambda d: d.remove_transition(segment_id))


@mcp.tool(name="capcut_list_effects", annotations=READ_ONLY)
def capcut_list_effects(query: str = "", refresh: bool = False) -> dict[str, Any]:
    """List video effects CapCut has already downloaded on this Mac (only these can be used), with their
    adjustable parameters and default values.

    Args:
        query: Optional substring filter, e.g. "blur", "shake", "flash".
        refresh: Rescan all drafts first (after you used a new effect in CapCut).
    """
    if refresh:
        cw.refresh_catalogs(DRAFT_ROOT)
    items = [e for e in cw.list_effects() if query.lower() in e["name"].lower()]
    return {"count": len(items), "effects": items}


@mcp.tool(name="capcut_add_effect", annotations=WRITE)
@_tracks(allow_new=True)
def capcut_add_effect(
    draft: str,
    name: str,
    start_s: float,
    duration_s: float,
    params: dict[str, float] | None = None,
    track_index: int | None = None,
) -> dict[str, Any]:
    """Add a video effect (e.g. Camera Shake, Flash, Blur) on an effect track; it applies to everything
    below it for that time range. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        name: Effect name from capcut_list_effects.
        start_s: Start time on the timeline, seconds.
        duration_s: How long the effect lasts.
        params: Optional parameter overrides, names from capcut_list_effects, e.g. {"blur": 0.8}.
        track_index: (Index, track name or track id.) Effect track to use; omit to auto-pick a free one.
    """
    return _edit(draft, lambda d: d.add_effect(name, start_s, duration_s, params, track_index))


@mcp.tool(name="capcut_list_text_animations", annotations=READ_ONLY)
def capcut_list_text_animations(kind: str | None = None, query: str = "", refresh: bool = False) -> dict[str, Any]:
    """List text animations CapCut has already downloaded (only these can be used), with each one's default
    length and, where the animation has them, its adjustable options (e.g. mode word/all, direction up/down).

    Args:
        kind: "in", "out", "loop" or "caption" (word-by-word caption animations); omit for all.
        query: Optional substring filter, e.g. "fade", "type", "pop".
        refresh: Rescan all drafts first (after you used a new animation in CapCut).
    """
    if kind not in (None, "in", "out", "loop", "caption"):
        return {"error": "kind must be in, out, loop or caption."}
    if refresh:
        cw.refresh_catalogs(DRAFT_ROOT)
    items = [a for a in cw.list_text_animations(kind) if query.lower() in a["name"].lower()]
    return {"count": len(items), "animations": items}


@mcp.tool(name="capcut_set_text_animation", annotations=WRITE)
@_tracks
def capcut_set_text_animation(
    draft: str,
    segment_id: str | None = None,
    in_name: str | None = None,
    in_duration_s: float | None = None,
    in_params: dict[str, str] | None = None,
    out_name: str | None = None,
    out_duration_s: float | None = None,
    out_params: dict[str, str] | None = None,
    loop_name: str | None = None,
    loop_duration_s: float | None = None,
    loop_params: dict[str, str] | None = None,
    caption_name: str | None = None,
    word_timings: list[list[float]] | None = None,
    clear: bool = False,
    segment_ids: list[str] | None = None,
    track_index: int | None = None,
) -> dict[str, Any]:
    """Set in / out / loop / caption animations on one or many text segments. A loop animation replaces
    in+out and vice versa, and a caption animation replaces all of them, as in CapCut. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Text segment id (capcut_list_texts shows ids). Or use segment_ids / track_index.
        in_name: Entrance animation name (kind "in"), e.g. "Fade In", "Typewriter Fade", "Pop Up".
        in_duration_s: Entrance length; omit for the animation's own default.
        in_params: Adjustable options when the animation has them (see capcut_list_text_animations), e.g.
            {"direction": "down"} for Pop Up, {"mode": "word"} to animate word by word.
        out_name: Exit animation name (kind "out"), e.g. "Fade Out", "Slide Down".
        out_duration_s: Exit length; omit for the default.
        out_params: Options for the exit animation.
        loop_name: Looping animation name (kind "loop"), e.g. "Drift Up".
        loop_duration_s: Length of one loop cycle; omit for the default.
        loop_params: Options for the loop animation.
        caption_name: Word-by-word caption animation (kind "caption"), e.g. "Karaoke Pop 2", "Sprout Up". It runs
            over the whole text and highlights each word at its time.
        word_timings: For caption animations: [[start_s, end_s], ...] per word, seconds from the start of the
            text segment (e.g. from a transcript). Omit to share the time out by word length.
        clear: Remove all existing animations first (with no names given, just removes them).
        segment_ids: Several text segment ids to give the same animations.
        track_index: (Index, track name or track id.) Apply to every text segment on this text track.
    """
    anims = {k: (n, dur, prm) for k, n, dur, prm in (("in", in_name, in_duration_s, in_params),
                                                     ("out", out_name, out_duration_s, out_params),
                                                     ("loop", loop_name, loop_duration_s, loop_params),
                                                     ("caption", caption_name, None, None)) if n}
    if not anims and not clear:
        return {"error": "Give in_name, out_name, loop_name or caption_name (or clear=true to remove animations)."}
    if caption_name and (in_name or out_name or loop_name):
        return {"error": "A caption animation replaces in/out/loop in CapCut; set either caption_name or the others."}

    def run(d: cw.Draft) -> dict[str, Any]:
        ids = list(segment_ids or []) + ([segment_id] if segment_id else [])
        if track_index is not None:
            if not 0 <= track_index < len(d.tracks) or d.tracks[track_index]["type"] != "text":
                raise cw.WriteError(f"Track {track_index} is not a text track.")
            ids += [x["id"] for x in d.tracks[track_index]["segments"]]
        ids = list(dict.fromkeys(ids))
        if not ids:
            raise cw.WriteError("Give segment_id, segment_ids or track_index.")
        if len(ids) > 1 and word_timings is not None:
            raise cw.WriteError("word_timings belongs to one text; set it per segment.")
        results = [d.set_text_animation(i, anims, clear, word_timings) for i in ids]
        return results[0] if len(results) == 1 else {"segments": len(results), "results": results}

    return _edit(draft, run)


def _find_text_effect(name: str) -> dict[str, Any]:
    """Catalog entry for a text effect by id or name; downloads it first when it is only in CapCut's lists."""
    cat_file = cw.TEMPLATES / "text_effects.json"

    def lookup() -> dict[str, Any] | None:
        rows = json.loads(cat_file.read_text(encoding="utf-8")) if cat_file.exists() else []
        w = name.strip().lower()
        hit = [r for r in rows if r["resource_id"] == name.strip() or r["name"].lower() == w]
        return next((r for r in hit if Path(r["path"]).is_dir()), None)

    found = lookup()
    if found:
        return found
    res = clib.download([name], "text_effect", None)
    if res["errors"]:
        raise cw.WriteError(res["errors"][0] + " Find names / ids with capcut_search_resources(kind=\"text_effect\").")
    found = lookup()
    if not found:
        raise cw.WriteError(f"Text effect '{name}' could not be registered.")
    return found


@mcp.tool(name="capcut_set_text_effect", annotations=WRITE)
@_tracks
def capcut_set_text_effect(
    draft: str,
    name: str | None,
    segment_id: str | None = None,
    segment_ids: list[str] | None = None,
    track_index: int | None = None,
) -> dict[str, Any]:
    """Apply a CapCut text effect (Text > Effects, the "ART" word-art styles: textures, glows, 3D outlines) to one
    or many text segments, or remove it with name=None. The effect replaces the text's fill, outline and shadow
    look (font, size and content stay). Not downloaded yet? It is downloaded automatically from CapCut's cached
    list. Find effects with capcut_search_resources(kind="text_effect", query=..., category="Glow"/"Metal"/...).
    The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        name: Effect id (safest) or exact name from capcut_search_resources; None removes the text effect.
        segment_id: Text segment id (capcut_list_texts shows ids). Or use segment_ids / track_index.
        segment_ids: Several text segment ids.
        track_index: (Index, track name or track id.) Every text segment on this text track.
    """
    try:
        eff = _find_text_effect(name) if name else None
    except cw.WriteError as e:
        return {"error": str(e)}

    def run(d: cw.Draft) -> dict[str, Any]:
        ids = list(segment_ids or []) + ([segment_id] if segment_id else [])
        if track_index is not None:
            if not 0 <= track_index < len(d.tracks) or d.tracks[track_index]["type"] != "text":
                raise cw.WriteError(f"Track {track_index} is not a text track.")
            ids += [x["id"] for x in d.tracks[track_index]["segments"]]
        ids = list(dict.fromkeys(ids))
        if not ids:
            raise cw.WriteError("Give segment_id, segment_ids or track_index.")
        results = [d.set_text_effect(i, eff) for i in ids]
        return results[0] if len(results) == 1 else {"segments": len(results), "results": results}

    return _edit(draft, run)


@mcp.tool(name="capcut_list_text_templates", annotations=READ_ONLY)
def capcut_list_text_templates(query: str = "", refresh: bool = False) -> dict[str, Any]:
    """List the CapCut Text templates (Text > Text template: animated title / lower-third / caption designs) that
    can be added with capcut_add_text_template: every template already used in a draft on this Mac, with its
    texts, how many text slots it has, its length and how often it was used.

    Args:
        query: Filter on the template name or its texts.
        refresh: Rescan all drafts (after using new templates in CapCut).
    """
    rows = ctt.catalog(refresh)
    q = query.strip().lower()
    out = [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows
           if not q or q in r["name"].lower() or any(q in t.lower() for t in r["texts"])]
    return {"count": len(out), "templates": out,
            "note": "Only templates used in a draft before can be added; to get a new one, add it once in CapCut."}


@mcp.tool(name="capcut_add_text_template", annotations=WRITE)
@_tracks(allow_new=True)
def capcut_add_text_template(
    draft: str,
    name: str,
    start_s: float,
    texts: list[str] | None = None,
    duration_s: float | None = None,
    x: float | None = None,
    y: float | None = None,
    scale: float | None = None,
    track_index: int | None = None,
) -> dict[str, Any]:
    """Add a CapCut Text template (animated title, lower third, caption card) with your own words. It is copied
    from a draft where it was used before (keeping the font / colours chosen there), with new ids, so it stays a
    real template in CapCut (Text template panel, editable). Each text keeps the first style of its slot. The
    draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        name: Template name or id from capcut_list_text_templates.
        start_s: When it appears.
        texts: New text for each slot, in order (fewer = the rest keep their text; None in the list = keep that one).
        duration_s: Length; default = the template's own length. The parts' inner timing is scaled to fit.
        x: Position, -1..1 (default: where it was in the source draft).
        y: Position, -1..1 (y up).
        scale: Size (default: as in the source draft).
        track_index: (Index, track name or track id.) Text track; omit to pick one above the pictures showing then.
    """
    return _edit(draft, lambda d: ctt.add_template(d, name, texts, start_s, duration_s, x, y, scale,
                                                   None if track_index is None else int(track_index)))


def _find_bubble(name: str) -> dict[str, Any]:
    cat_file = cw.TEMPLATES / "bubbles.json"

    def lookup() -> dict[str, Any] | None:
        rows = json.loads(cat_file.read_text(encoding="utf-8")) if cat_file.exists() else []
        w = name.strip().lower()
        hit = [r for r in rows if r["resource_id"] == name.strip() or r["name"].lower() == w]
        return next((r for r in hit if Path(r["path"]).is_dir()), None)

    found = lookup()
    if found:
        return found
    res = clib.download([name], "bubble", None)
    if res["errors"]:
        raise cw.WriteError(res["errors"][0] + " Find bubbles with capcut_list_bubbles.")
    found = lookup()
    if not found:
        raise cw.WriteError(f"Bubble '{name}' could not be registered.")
    return found


@mcp.tool(name="capcut_list_bubbles", annotations=READ_ONLY)
def capcut_list_bubbles(query: str = "", only_downloaded: bool = False, limit: int = 60, offset: int = 0) -> dict[str, Any]:
    """List CapCut text Bubbles (Text > Bubble: speech-bubble / label backgrounds drawn behind a text) from
    CapCut's cached list. Each comes with a preview image link (cover) where known. Names are CapCut's internal
    ones (e.g. "会话37"); pick by id.

    Args:
        query: Filter on the name.
        only_downloaded: Only bubbles already on this Mac.
        limit: Max rows.
        offset: Skip this many (paging).
    """
    try:
        r = clib.search("bubble", query, "", None, False, 2000, 0, False)
    except clib.LibraryError as e:
        return {"error": str(e)}
    rows = [x for x in r["resources"] if x["downloaded"] or not only_downloaded]
    idx = {it["id"]: it for it in clib.load_index() if it["kind"] == "bubble"}
    page = rows[offset: offset + limit]
    for x in page:
        x["cover"] = idx.get(x["id"], {}).get("cover", "")
    return {"total": len(rows), "count": len(page), "bubbles": page,
            "has_more": offset + len(page) < len(rows)}


@mcp.tool(name="capcut_set_text_bubble", annotations=WRITE)
@_tracks
def capcut_set_text_bubble(
    draft: str,
    name: str | None,
    segment_id: str | None = None,
    segment_ids: list[str] | None = None,
    track_index: int | None = None,
) -> dict[str, Any]:
    """Put a Bubble (speech bubble / label shape from CapCut's Text > Bubble) behind one or more text segments, or
    remove it with name=None. Downloaded automatically if needed. The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        name: Bubble id (from capcut_list_bubbles) or name; None removes the bubble.
        segment_id: Text segment id. Or segment_ids / track_index.
        segment_ids: Several text segment ids.
        track_index: (Index, track name or track id.) Every text segment on this text track.
    """
    try:
        bub = _find_bubble(name) if name else None
    except cw.WriteError as e:
        return {"error": str(e)}

    def run(d: cw.Draft) -> dict[str, Any]:
        ids = list(segment_ids or []) + ([segment_id] if segment_id else [])
        if track_index is not None:
            if not 0 <= track_index < len(d.tracks) or d.tracks[track_index]["type"] != "text":
                raise cw.WriteError(f"Track {track_index} is not a text track.")
            ids += [x["id"] for x in d.tracks[track_index]["segments"]]
        ids = list(dict.fromkeys(ids))
        if not ids:
            raise cw.WriteError("Give segment_id, segment_ids or track_index.")
        results = [ctt.set_bubble(d, i, bub) for i in ids]
        return results[0] if len(results) == 1 else {"segments": len(results), "results": results}

    return _edit(draft, run)


@mcp.tool(name="capcut_import_subtitles", annotations=WRITE)
@_tracks
def capcut_import_subtitles(
    draft: str,
    path: str,
    offset_s: float = 0.0,
    track_index: int | None = None,
    font: str | None = None,
    font_size: float = 8.0,
    color: str = "#FFFFFF",
    stroke_color: str | None = "#000000",
    stroke_width: float = 0.08,
    x: float = 0.0,
    y: float = -0.55,
    scale: float = 1.0,
    align: str = "center",
    uppercase: bool = False,
    style: dict[str, Any] | None = None,
    in_name: str | None = None,
    in_duration_s: float | None = None,
    out_name: str | None = None,
    out_duration_s: float | None = None,
    caption_name: str | None = None,
    use_word_timing: bool = True,
    preset: str | None = None,
    max_chars: int | None = None,
    glossary: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Turn a subtitle file into timed text segments, all with one look, on their own text track.
    Accepts .srt, .vtt, or a Whisper-style .json with word timestamps
    ({"segments": [{"start", "end", "text", "words": [{"word", "start", "end"}]}]}). The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Overlapping cues are shortened so each ends where the next starts. Times snap to whole frames.

    Args:
        draft: Draft name or id.
        path: Subtitle file path.
        offset_s: Shift every cue by this many seconds (e.g. when the voice starts later on the timeline).
        track_index: (Index, track name or track id.) Put them on this existing text track; omit to make a new track.
        font: Font name or file (default CapCut's default).
        font_size: CapCut font size (subtitles usually 6-10 in a 1080x1920 project).
        color: Text colour #RRGGBB.
        stroke_color: Outline colour; None for no outline.
        stroke_width: Outline width (capcut_add_text units).
        x: Horizontal position -1..1.
        y: Vertical position -1 (bottom)..1 (top); default sits in the lower third.
        scale: Text scale.
        align: left, center or right.
        uppercase: Write the subtitles in capitals.
        style: Extra look applied to every cue, same keys as capcut_update_text, e.g.
            {"bold": true, "background": {"color": "#000000", "opacity": 60}, "shadow": true}.
        in_name: Entrance animation for every cue (e.g. "Fade In").
        in_duration_s: Its length.
        out_name: Exit animation for every cue.
        out_duration_s: Its length.
        caption_name: Word-by-word caption animation instead (e.g. "Karaoke Pop 2"); with a Whisper JSON the
            highlight follows the real word timestamps, otherwise words share the cue time by length.
        use_word_timing: Use the JSON's word timestamps for caption animations.
        preset: Text preset name (capcut_list_text_presets) for every cue's look; position still comes from x / y.
        max_chars: Split cues longer than this into shorter ones at word boundaries (needs a Whisper JSON with word
            timestamps; SRT/VTT cues are kept as they are).
        glossary: Words to put right, {"heard": "right"}, e.g. {"cấp kết": "CapCut"}: whole words, case ignored,
            accents matter; word times are kept. The answer lists what was replaced and what was not heard.
    """
    if caption_name and (in_name or out_name):
        return {"error": "A caption animation replaces in/out animations in CapCut; choose one or the other."}
    anims = {k: (n, d) for k, n, d in (("in", in_name, in_duration_s), ("out", out_name, out_duration_s),
                                       ("caption", caption_name, None)) if n} or None

    def run(d: cw.Draft) -> dict[str, Any]:
        look = cpre.find(preset) if preset else None
        r = d.import_subtitles(path, offset_s, track_index, font, font_size, color, stroke_color, stroke_width, x, y,
                               scale, align, uppercase, style, anims, use_word_timing, max_chars, glossary)
        if look:
            for sid in d._last_import_ids:
                cpre.apply(d, sid, look["look"], False)
            r["preset"] = look["name"]
        return r

    return _edit(draft, run)


@mcp.tool(name="capcut_auto_captions", annotations=WRITE)
@_tracks
def capcut_auto_captions(
    draft: str,
    segment_ids: list[str] | None = None,
    track_index: int | None = None,
    language: str = "vi",
    model: str = "small",
    preset: str | None = None,
    font: str | None = None,
    font_size: float = 8.0,
    color: str = "#FFFFFF",
    stroke_color: str | None = "#000000",
    y: float = -0.55,
    uppercase: bool = False,
    style: dict[str, Any] | None = None,
    caption_name: str | None = None,
    in_name: str | None = None,
    out_name: str | None = None,
    max_chars: int | None = 28,
    glossary: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Auto captions made on this Mac (no upload): transcribe the speech in the draft's clips with Whisper and add
    the subtitles as timed texts on a new text track, with word timing for karaoke caption animations.
    Transcription can take a while (roughly real time with "small"); The draft must not be open in CapCut for the final write.

    Args:
        draft: Draft name or id.
        segment_ids: Clips to caption (video or audio). Omit to caption every clip on the main video track.
        track_index: (Index, track name or track id.) Or caption every clip on this video/audio track (e.g. a voice-over track).
        language: Spoken language code ("vi", "en", ...) or "auto".
        model: "small" (cached, fast), "medium", "large-v3-turbo" (better Vietnamese; downloads once), "large-v3",
            or any mlx-whisper Hugging Face repo.
        preset: Text preset for the subtitle look (capcut_list_text_presets).
        font: Font when no preset is given.
        font_size: Size when no preset is given.
        color: Text colour when no preset is given.
        stroke_color: Outline colour; None for none.
        y: Vertical position (-1 bottom .. 1 top).
        uppercase: Capitals.
        style: Extra look keys as in capcut_update_text (background, shadow, bold...).
        caption_name: Karaoke-style caption animation (e.g. "Karaoke Pop 2") following the spoken words.
        in_name: Or an entrance animation per subtitle.
        out_name: And/or an exit animation per subtitle.
        max_chars: Longest subtitle in characters; longer sentences are split at word boundaries using the spoken
            word times (28 suits a 9:16 video; None keeps Whisper's sentences).
        glossary: Words to put right, {"heard": "right"}, e.g. {"cấp kết": "CapCut"}: whole words, case ignored,
            accents matter; word times are kept. The answer lists what was replaced and what was not heard.
    """
    if caption_name and (in_name or out_name):
        return {"error": "A caption animation replaces in/out animations in CapCut; choose one or the other."}
    try:
        Glossary(glossary)  # a mistake in it shows before the transcription, not after
        folder = _resolve(draft)
        clips = ccap.clips_with_sound(cw.Draft(folder), segment_ids, track_index)
        tr = ccap.transcribe(clips, model, language)
    except (DraftError, cw.WriteError, OSError) as e:
        return {"error": str(e)}
    if not tr["segments"]:
        return {"error": "Whisper heard no speech in those clips.", "transcription": tr}
    anims = {k: (n, None) for k, n in (("in", in_name), ("out", out_name), ("caption", caption_name)) if n} or None

    def run(d: cw.Draft) -> dict[str, Any]:
        look = cpre.find(preset) if preset else None
        r = d.import_subtitles(tr["json"], 0.0, None, font, font_size, color, stroke_color, 0.08, 0.0, y, 1.0,
                               "center", uppercase, style, anims, True, max_chars, glossary)
        if look:
            for sid in d._last_import_ids:
                cpre.apply(d, sid, look["look"], False)
            r["preset"] = look["name"]
        r["transcription"] = {k: tr[k] for k in ("language", "model", "seconds", "segments", "text")}
        r["clips_transcribed"] = len(clips)
        return r

    return _edit(draft, run)


@mcp.tool(name="capcut_set_audio_denoise", annotations=WRITE)
@_tracks
def capcut_set_audio_denoise(draft: str, segment_id: str | None = None, enable: bool = True,
                             track_index: int | None = None) -> dict[str, Any]:
    """Turn CapCut's audio noise reduction (Audio > Reduce noise) on or off for a clip's sound, or for every clip
    on a track. Works on audio clips and video clips with sound. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Audio or video clip id from capcut_list_segments.
        enable: True to reduce noise, False to turn it off.
        track_index: (Index, track name or track id.) Apply to every clip on this audio/video track instead (photos and silent clips are skipped).
    """
    def run(d: cw.Draft) -> dict[str, Any]:
        if track_index is None:
            if not segment_id:
                raise cw.WriteError("Give segment_id or track_index.")
            return d.set_audio_denoise(segment_id, enable)
        if not 0 <= track_index < len(d.tracks) or d.tracks[track_index]["type"] not in ("audio", "video"):
            raise cw.WriteError(f"Track {track_index} is not an audio or video track.")
        done, skipped = [], 0
        for s in list(d.tracks[track_index]["segments"]):
            try:
                d.set_audio_denoise(s["id"], enable)
                done.append(s["id"])
            except cw.WriteError:
                skipped += 1
        return {"track": track_index, "noise_reduction": enable, "clips": len(done), "skipped_without_sound": skipped}

    return _edit(draft, run)


@mcp.tool(name="capcut_list_text_presets", annotations=READ_ONLY)
def capcut_list_text_presets(query: str = "", refresh: bool = False) -> dict[str, Any]:
    """List text presets (saved looks: font, size, colours, stroke, shadow, background, glow...) that can be applied
    with capcut_apply_text_preset. Sources: "saved" (yours, via capcut_save_text_preset), "capcut" (presets CapCut
    has cached from your space, e.g. "Text presets3"), "project" (presets CapCut applied in your drafts, by id,
    with how often they were used and the newest project).

    Args:
        query: Optional filter on the name.
        refresh: Rescan all drafts for presets used in them first (takes a few seconds).
    """
    if refresh:
        cpre.refresh_project_presets(DRAFT_ROOT)
    rows = [cpre.summary(p) for p in cpre.all_presets() if query.lower() in p["name"].lower()]
    return {"count": len(rows), "presets": rows,
            "note": "CapCut caches a space preset only after it is shown/used; presets you never opened on this Mac "
                    "are not listed. Save any text's look yourself with capcut_save_text_preset."}


@mcp.tool(name="capcut_save_text_preset", annotations=WRITE)
def capcut_save_text_preset(draft: str, segment_id: str, name: str, overwrite: bool = False) -> dict[str, Any]:
    """Save the look of an existing text (font, size, colours, stroke, shadow, background, glow, spacing,
    alignment, position) as a named preset for later use. Reads the draft only; the project is not changed.

    Args:
        draft: Draft name or id.
        segment_id: Text segment id (capcut_list_texts).
        name: Preset name, e.g. "Vietmap card".
        overwrite: Replace a saved preset with the same name.
    """
    try:
        folder = _resolve(draft)
        d = cw.Draft(folder)
        track, seg, _ = d.find_segment(segment_id)
        if track["type"] != "text":
            return {"error": "That segment is not a text."}
        entry = cpre.save(name, cpre.look_of(d, seg), overwrite)
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}
    return {"saved": cpre.summary(entry)}


@mcp.tool(name="capcut_delete_text_preset", annotations=DESTRUCTIVE)
def capcut_delete_text_preset(name: str) -> dict[str, Any]:
    """Delete one of YOUR saved text presets (CapCut and project presets cannot be deleted here).

    Args:
        name: Saved preset name.
    """
    try:
        cpre.delete(name)
    except cw.WriteError as e:
        return {"error": str(e)}
    return {"deleted": name}


@mcp.tool(name="capcut_apply_text_preset", annotations=WRITE)
@_tracks
def capcut_apply_text_preset(
    draft: str,
    preset: str,
    segment_id: str | None = None,
    segment_ids: list[str] | None = None,
    track_index: int | None = None,
    with_position: bool = False,
) -> dict[str, Any]:
    """Give one or many texts the look of a preset: font, size, colours, stroke, shadow, background box, glow,
    spacing, alignment (the wording stays). Per-word colours of the target are replaced. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        preset: Preset name from capcut_list_text_presets.
        segment_id: Text segment id. Or use segment_ids / track_index.
        segment_ids: Several text segment ids.
        track_index: (Index, track name or track id.) Every text on this text track.
        with_position: Also copy the preset's position, scale and rotation.
    """
    def run(d: cw.Draft) -> dict[str, Any]:
        p = cpre.find(preset)
        ids = list(segment_ids or []) + ([segment_id] if segment_id else [])
        if track_index is not None:
            if not 0 <= track_index < len(d.tracks) or d.tracks[track_index]["type"] != "text":
                raise cw.WriteError(f"Track {track_index} is not a text track.")
            ids += [x["id"] for x in d.tracks[track_index]["segments"]]
        ids = list(dict.fromkeys(ids))
        if not ids:
            raise cw.WriteError("Give segment_id, segment_ids or track_index.")
        res = [cpre.apply(d, i, p["look"], with_position) for i in ids]
        return {"preset": p["name"], "source": p["source"], "texts": len(res), "results": res[:10]}

    return _edit(draft, run)


@mcp.tool(name="capcut_list_media_bin", annotations=READ_ONLY)
def capcut_list_media_bin(draft: str, only_unused: bool = False, only_missing: bool = False) -> dict[str, Any]:
    """List the project's media bin (CapCut's Media panel: everything imported, used on the timeline or not),
    with how many clips use each file and whether the file is missing.

    Args:
        draft: Draft name or id.
        only_unused: Only files not on the timeline.
        only_missing: Only files that no longer exist at their path.
    """
    try:
        d = cw.Draft(_resolve(draft))
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}
    rows = d.list_bin()
    if only_unused:
        rows = [r for r in rows if not r["on_timeline"]]
    if only_missing:
        rows = [r for r in rows if r["missing"]]
    return {"count": len(rows), "items": rows}


@mcp.tool(name="capcut_import_media", annotations=WRITE)
def capcut_import_media(draft: str, paths: list[str], recursive: bool = False) -> dict[str, Any]:
    """Import files into the project's media bin without putting them on the timeline (CapCut's Import button).
    Folders import every video / image / audio inside. Files already in the bin are skipped. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        paths: Files and/or folders.
        recursive: Also import from sub-folders.
    """
    return _edit(draft, lambda d: d.import_media(paths, recursive))


@mcp.tool(name="capcut_remove_from_media_bin", annotations=DESTRUCTIVE)
def capcut_remove_from_media_bin(draft: str, items: list[str], force: bool = False) -> dict[str, Any]:
    """Remove entries from the project's media bin (the files on disk are not touched). Files still used on the
    timeline are kept unless force=true (clips keep working either way). The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        items: Bin ids, full paths or file names (see capcut_list_media_bin).
        force: Also remove entries whose file is used on the timeline.
    """
    return _edit(draft, lambda d: d.remove_from_bin(items, force))


@mcp.tool(name="capcut_set_source_root", annotations=WRITE)
def capcut_set_source_root(draft: str, root_folder: str | None = None,
                           auto_collect: bool = False, clear: bool = False) -> dict[str, Any]:
    """Remember a source directory per draft. Set auto_collect=true to gather external files before export
    when the draft is closed. Omit root_folder to inspect settings, or use clear=true to remove them."""
    try:
        folder = _resolve(draft)
        if root_folder is None and not clear:
            return {"draft": folder.name, "source_settings": cportable.source_settings(folder)}
        with clock.draft_lock(folder).hold(f"setting source root for {folder.name}", 60):
            return {"draft": folder.name, **cportable.set_source(folder, root_folder, auto_collect, clear)}
    except (DraftError, cw.WriteError, clock.LockBusy, OSError, ValueError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_package_project", annotations=WRITE)
def capcut_package_project(draft: str, destination: str, allow_missing: bool = False) -> dict[str, Any]:
    """Create a transferable folder containing the draft, all timeline tabs, source copies and a manifest.
    The draft must be closed. destination must be a new absolute directory. External library dependencies
    are listed in the manifest. allow_missing enables packaging when some source files are already missing."""
    try:
        folder = _resolve(draft)
        target = Path(destination).expanduser()
        if not target.is_absolute():
            return {"error": "destination must be an absolute directory path."}
        with clock.draft_lock(folder).hold(f"packaging {folder.name}", 60):
            return cportable.make_package(folder.resolve(), target.resolve(), allow_missing)
    except (DraftError, cw.WriteError, clock.LockBusy, OSError, ValueError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_import_package", annotations=WRITE)
@_ui_locked
def capcut_import_package(package: str, name: str | None = None,
                          allow_missing: bool = False) -> dict[str, Any]:
    """Install a CapCut MCP package as a new local project and rebase media paths. CapCut must be closed.
    Optional name gives the imported project a new name. Missing package sources block import by default."""
    try:
        return cportable.import_package(Path(package).expanduser().resolve(), DRAFT_ROOT, name, allow_missing)
    except (cw.WriteError, OSError, ValueError, TypeError, KeyError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_collect_source", annotations=WRITE)
def capcut_collect_source(draft: str, root_folder: str | None = None, dry_run: bool = False,
                          allow_missing: bool = False) -> dict[str, Any]:
    """Copy external video, image and audio sources into one directory and relink timeline tabs and the Media bin.
    Original files are kept. Choose a persistent absolute root folder, such as the shoot's source/ directory.
    dry_run previews the copy plan. If a source is missing, writes are blocked unless allow_missing=true.
    Close this project in CapCut before applying. Run again after importing more files."""
    try:
        folder = _resolve(draft)
        if root_folder is None:
            root_folder = (cportable.source_settings(folder) or {}).get("root_folder")
        if not root_folder:
            return {"error": "Pass root_folder or set a default with capcut_set_source_root."}
        root = Path(root_folder).expanduser()
        if not root.is_absolute():
            return {"error": "root_folder must be an absolute directory path."}
        if dry_run:
            return ccollect.collect_source(folder, root.resolve(), True, allow_missing)
        with clock.draft_lock(folder).hold(f"collecting sources for {folder.name}", 60):
            cw.ensure_closed(folder)
            result = ccollect.collect_source(folder, root.resolve(), False, allow_missing)
            if result["written"]:
                clock.note_write(folder, "capcut_collect_source")
            return result
    except (DraftError, cw.WriteError, clock.LockBusy, OSError, ValueError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_relink_media", annotations=WRITE)
def capcut_relink_media(draft: str, search_dir: str | None = None, mapping: dict[str, str] | None = None,
                        dry_run: bool = False, search_dirs: list[str] | None = None,
                        auto: bool = True, all_timelines: bool = True) -> dict[str, Any]:
    """Reconnect missing media (red "Media lost" clips) after files were moved or a drive/user folder changed.
    With no search_dir/mapping (auto=True, default), automatically searches mounted volumes, project sibling
    folders, and macOS Spotlight (mdfind) for matching filenames, then verifies media kind, duration (within
    0.25 s), and image dimensions across candidates. Fixes timeline clips (including secondary timelines in
    Timelines/ when all_timelines=True) and the media bin.
    The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        search_dir: Optional folder to search first, e.g. "/Volumes/Media/Short VIdeo/2026".
        mapping: Optional explicit old path -> new path pairs.
        dry_run: Only report what would be relinked.
        search_dirs: Optional list of extra folders to search.
        auto: Automatically search sibling folders, volume swaps, and Spotlight when search_dir/mapping are omitted or incomplete (default True).
        all_timelines: Also scan and relink non-active timeline tabs under Timelines/ (default True).
    """
    if not search_dir and not search_dirs and not mapping and not auto:
        return {"error": "Give search_dir, search_dirs, mapping, or auto=true."}
    if dry_run:
        try:
            return cw.Draft(_resolve(draft)).relink_media(
                search_dir, mapping, True, search_dirs=search_dirs, auto=auto, all_timelines=all_timelines
            )
        except (DraftError, cw.WriteError) as e:
            return {"error": str(e)}
    return _edit(
        draft,
        lambda d: d.relink_media(
            search_dir, mapping, False, search_dirs=search_dirs, auto=auto, all_timelines=all_timelines
        ),
    )


@mcp.tool(name="capcut_replace_media", annotations=WRITE)
def capcut_replace_media(draft: str, segment_id: str, path: str, source_start_s: float | None = None) -> dict[str, Any]:
    """Replace the file behind a clip but keep everything done to the clip: timing, position, scale, colour,
    LUT, masks, keyframes, animations, transitions (CapCut's Replace). Other clips using the old file keep it.
    The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Video/image/audio clip id (capcut_list_segments).
        path: New media file.
        source_start_s: Where in the new file the clip starts; omit to keep the old in-point (falls back to 0 if the
            new file is too short for it).
    """
    return _edit(draft, lambda d: d.replace_media(segment_id, path, source_start_s))


@mcp.tool(name="capcut_list_library_audio", annotations=READ_ONLY)
def capcut_list_library_audio(query: str = "", kind: str | None = None, refresh: bool = False,
                              limit: int = 60) -> dict[str, Any]:
    """List CapCut library music and sound effects that are already downloaded on this Mac (from your drafts),
    most used first, so they can be added with capcut_add_library_audio.

    Args:
        query: Filter on name or category, e.g. "whoosh", "ding", "pop", "Favorites".
        kind: "sound" (sound effects) or "music"; omit for both.
        refresh: Rescan all drafts first (after using new sounds in CapCut).
        limit: Max rows.
    """
    if kind not in (None, "sound", "music"):
        return {"error": "kind must be sound or music."}
    if refresh:
        caud.refresh(DRAFT_ROOT)
    rows = caud.library(query, kind)
    return {"count": len(rows), "audio": [{k: e[k] for k in ("name", "kind", "category", "duration_s", "uses")}
                                           for e in rows[:limit]]}


TEXT_IN_POOL = [("Pop Up", 0.35), ("Bounce Bigger", 0.45), ("Rebound In", 0.45), ("Blurry Rise", 0.45),
                ("Wave in", 0.5), ("Wipe In LR", 0.45), ("Zoom-In Blur", 0.45), ("Typewriter Fade", 0.6),
                ("Slide Up", 0.4), ("Letter Fade-In", 0.5), ("Bubbly Pop-up", 0.45), ("Little Pop", 0.4),
                ("Random Rise", 0.5), ("Fade-In Reveal", 0.45), ("Step Up", 0.45), ("Stylish Merge", 0.4)]
TEXT_OUT_POOL = [("Fade Out", 0.3), ("Slide Down", 0.35), ("Blurry Fall", 0.35), ("Zoom Out", 0.35)]


@mcp.tool(name="capcut_vary_text_animations", annotations=WRITE)
@_tracks
def capcut_vary_text_animations(draft: str, segment_ids: list[str] | None = None, track_index: int | None = None,
                                pool: list[str] | None = None, overrides: dict[str, str] | None = None,
                                with_out: bool = False, seed: int | None = None, max_share: float = 0.4,
                                dry_run: bool = False) -> dict[str, Any]:
    """Give text cards different entrance animations instead of one style for the whole video: each card gets
    a pick from a pool, no two cards in a row the same, no repeat until the pool is used up (shuffled bag).
    The default pool is 16 clean, readable entrances checked on the SpeedMap M2 TikTok (none pushes text past
    the edges): Pop Up, Bounce Bigger, Rebound In, Blurry Rise, Wave in, Wipe In LR, Zoom-In Blur, Typewriter Fade,
    Slide Up, Letter Fade-In, Bubbly Pop-up, Little Pop, Random Rise, Fade-In Reveal, Step Up, Stylish Merge.
    Only animations CapCut has downloaded are used (others in the pool are skipped and reported). Existing
    animations on those texts are replaced. The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        segment_ids: Texts to animate; omit (and track_index) for every text in the draft.
        track_index: (Index, track name or track id.) Only the texts on this track.
        pool: Entrance names to pick from instead of the default (see capcut_list_text_animations kind "in").
        overrides: {text starts with: animation name}, e.g. {"Mùa lễ hội": "Starlight"} for a festive hook.
        with_out: Also give each card a varied exit (Fade Out, Slide Down, Blurry Fall, Zoom Out).
        seed: Fix the shuffle to get the same result again; omit for a new mix each time.
        max_share: An entrance may take at most this share of the card's length.
        dry_run: Show the plan without writing.
    """
    import random
    have = {(a["kind"], a["name"].lower()): a for a in cw.list_text_animations(None)}
    lens = {n.lower(): dsec for n, dsec in TEXT_IN_POOL + TEXT_OUT_POOL}
    def usable(kind: str, names: list[str]) -> tuple[list[str], list[str]]:
        ok = [have[(kind, n.lower())]["name"] for n in names if (kind, n.lower()) in have]
        return ok, [n for n in names if (kind, n.lower()) not in have]
    in_pool, missing = usable("in", pool or [n for n, _ in TEXT_IN_POOL])
    out_pool, miss_out = usable("out", [n for n, _ in TEXT_OUT_POOL]) if with_out else ([], [])
    if len(in_pool) < 2:
        return {"error": f"Fewer than 2 of the pool's entrances are downloaded (missing: {missing}). Apply some in "
                         "CapCut once, then capcut_list_text_animations(refresh=true)."}
    try:
        d = _BATCH["d"] if _BATCH else cw.Draft(_resolve(draft))
    except DraftError as e:
        return {"error": str(e)}
    texts = []
    for ti, t in enumerate(d.tracks):
        if t["type"] != "text" or (track_index is not None and ti != track_index):
            continue
        for sg in t["segments"]:
            if segment_ids and sg["id"] not in segment_ids:
                continue
            m = d._mat_index().get(sg["material_id"], ("", {}))[1]
            try:
                txt = json.loads(m.get("content") or "{}").get("text", "")
            except ValueError:
                txt = ""
            texts.append((sg["target_timerange"]["start"], sg["id"], sg["target_timerange"]["duration"] / cw.US, txt))
    if not texts:
        return {"error": "No text segments matched."}
    texts.sort()
    rng = random.Random(seed)
    def picker(names: list[str]):
        bag: list[str] = []
        prev = [None]
        def nxt() -> str:
            nonlocal bag
            if not bag:
                bag = names[:]
                rng.shuffle(bag)
            i = next((k for k, n in enumerate(bag) if n != prev[0]), 0)
            prev[0] = bag.pop(i)
            return prev[0]
        return nxt
    pin, pout = picker(in_pool), (picker(out_pool) if out_pool else None)
    plan, ops = [], []
    for _, sid, dur, txt in texts:
        name = next((v for k, v in (overrides or {}).items() if txt.strip().lower().startswith(k.strip().lower())), None)
        if name and ("in", name.lower()) not in have:
            return {"error": f"Override '{name}' is not a downloaded entrance animation."}
        name = have[("in", name.lower())]["name"] if name else pin()
        din = min(lens.get(name.lower(), have[("in", name.lower())]["default_duration_s"]), dur * max_share)
        args: dict[str, Any] = {"segment_id": sid, "clear": True, "in_name": name, "in_duration_s": round(din, 2)}
        row = {"segment_id": sid, "text": txt.replace("\n", " / ")[:40], "in": name, "in_s": round(din, 2)}
        if pout:
            on = pout()
            dout = min(lens.get(on.lower(), 0.3), dur * 0.25)
            args.update(out_name=on, out_duration_s=round(dout, 2))
            row.update(out=on, out_s=round(dout, 2))
        ops.append({"tool": "set_text_animation", "args": args})
        plan.append(row)
    res: dict[str, Any] = {"cards": plan}
    if missing or miss_out:
        res["not_downloaded"] = missing + miss_out
    if _BATCH:
        for op in ops:
            r = capcut_set_text_animation(draft=draft, **op["args"])
            if r.get("error"):
                return r
        return res
    r = capcut_batch(draft=draft, ops=ops, dry_run=dry_run)
    if r.get("error"):
        return r
    res.update({k: v for k, v in r.items() if k not in ("results", "ops")})
    return res


@mcp.tool(name="capcut_analyze_music", annotations=READ_ONLY)
def capcut_analyze_music(names: list[str] | None = None, query: str | None = None, files: list[str] | None = None,
                         video_s: float | None = None, lyrics: bool = True, limit: int = 8) -> dict[str, Any]:
    """Measure candidate background tracks to pick one that fits: tempo (BPM), loudness (LUFS), how busy and
    bright it is, energy every 4 s (dB below the track's full level, 0 = full), how long the intro is, whether it
    has sung lyrics (they fight the voice-over) and, for a video of video_s seconds, the best start point (on a
    beat, full energy from the first second, room before the track ends): feed it to update_segment
    source_start_s. Choose by meaning yourself (mood, theme from the script); this gives the numbers.
    Library tracks come from capcut_list_library_audio (downloaded music); files can be any audio.
    About 2-4 s per track (in parallel), plus lyrics check the first time (cached).

    Args:
        names: Library music names (capcut_list_library_audio kind "music").
        query: Or: analyse the most used library music whose name / category contains this.
        files: Or / also: audio file paths.
        video_s: Length of the video the music goes under (for best_start_s).
        lyrics: Check for sung words with Whisper.
        limit: Max tracks for query.
    """
    import capcut_music as cmus
    rows: list[dict[str, Any]] = []
    try:
        for n in names or []:
            e = caud.find_library(n, "music")
            rows.append({"name": e["name"], "category": e["category"], "path": e["path"]})
        if query:
            for e in caud.library(query, "music")[:max(1, limit)]:
                if all(r["path"] != e["path"] for r in rows):
                    rows.append({"name": e["name"], "category": e["category"], "path": e["path"]})
        for f in files or []:
            p = Path(f).expanduser()
            if not p.is_file():
                return {"error": f"No such file: {f}"}
            rows.append({"name": p.name, "path": str(p)})
    except caud.AudioError as e:
        return {"error": str(e)}
    if not rows:
        return {"error": "Give names, query or files."}
    try:
        meas = {m["path"]: m for m in cmus.analyze([r["path"] for r in rows], video_s)}
    except (cmus.MusicError, subprocess.SubprocessError) as e:
        return {"error": str(e)}
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8) as ex:
        lu = dict(zip([r["path"] for r in rows], ex.map(cmus.lufs, [r["path"] for r in rows])))
    for r in rows:
        m = meas.get(r["path"], {})
        r.update({k: v for k, v in m.items() if k != "path"})
        r["lufs"] = lu.get(r["path"])
        if lyrics and "error" not in m:
            try:
                r.update(cmus.lyrics(r["path"]))
            except Exception as e:  # noqa: BLE001 - lyrics are a hint; keep the other numbers
                r["lyrics"] = f"unknown ({str(e)[:80]})"
        if video_s and r.get("duration_s") and r["duration_s"] < video_s:
            r["note"] = f"Shorter than the video ({r['duration_s']}s < {video_s}s)."
        r.pop("path", None)
    return {"tracks": rows, "energy_4s_db": "dB below the track's full level per 4 s; 0 = full, -10 = quiet part"}


@mcp.tool(name="capcut_add_library_audio", annotations=WRITE)
@_tracks(allow_new=True)
def capcut_add_library_audio(draft: str, name: str, start_s: float, duration_s: float | None = None,
                             kind: str | None = None, track_index: int | None = None, volume: float = 1.0) -> dict[str, Any]:
    """Add a CapCut library sound effect or music track (already downloaded, see capcut_list_library_audio) to
    the timeline, keeping its library name and category as if dragged from CapCut's Audio panel. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        name: Library name, e.g. "Ding", "Shutter", "Funky Up".
        start_s: Timeline position.
        duration_s: Length; omit for the whole sound.
        kind: "sound" or "music" when a name exists as both.
        track_index: (Index, track name or track id.) Audio track; omit to auto-pick.
        volume: 1.0 = 100%.
    """
    return _edit(draft, lambda d: caud.add_library_audio(d, name, kind, start_s, duration_s, track_index, volume))


@mcp.tool(name="capcut_separate_audio", annotations=WRITE)
@_tracks
def capcut_separate_audio(draft: str, segment_id: str | None = None, track_index: int | None = None,
                          audio_track_index: int | None = None) -> dict[str, Any]:
    """Separate a video clip's sound onto its own audio clip, exactly in sync (CapCut's Extract audio); the video
    clip goes silent. Fades, noise reduction, voice effect and volume keyframes move with the sound.
    The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Video clip id. Or track_index for every clip with sound on that video track.
        track_index: (Index, track name or track id.) Video track to separate every clip of.
        audio_track_index: (Index, track name or track id.) Audio track to put the sound on; omit to auto-pick / create one.
    """
    def run(d: cw.Draft) -> dict[str, Any]:
        if track_index is None:
            if not segment_id:
                raise cw.WriteError("Give segment_id or track_index.")
            return caud.separate_audio(d, segment_id, audio_track_index)
        if not 0 <= track_index < len(d.tracks) or d.tracks[track_index]["type"] != "video":
            raise cw.WriteError(f"Track {track_index} is not a video track.")
        done, skipped = [], []
        for s in list(d.tracks[track_index]["segments"]):
            try:
                done.append(caud.separate_audio(d, s["id"], audio_track_index))
            except cw.WriteError as e:
                skipped.append({"segment_id": s["id"], "why": str(e)})
        return {"separated": len(done), "results": done[:20], "skipped": skipped[:20]}

    return _edit(draft, run)


@mcp.tool(name="capcut_j_cut", annotations=WRITE)
def capcut_j_cut(draft: str, segment_ids: list[str], frames: int = 2) -> dict[str, Any]:
    """J-cut: the sound of a clip starts a few frames before its picture, over the end of the clip before it, so that
    cut speech runs on without a gap. The sound is separated first if it still is on the video clip, and goes on a
    second voice track where the two voices overlap. Pictures do not move. What the file holds just before the
    clip's start becomes audible: with many frames, check that it is not the end of a removed sentence.
    The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        segment_ids: The video clips AFTER the cuts (one or more).
        frames: How early, in project frames (1-60). 2 tightens speech; 10-20 lets a scene be heard before it is seen.
    Clips that cannot be done (muted, no footage left before their start, already done) are listed in skipped.
    """
    return _edit(draft, lambda d: caud.j_cut(d, segment_ids, frames))


@mcp.tool(name="capcut_list_voice_effects", annotations=READ_ONLY)
def capcut_list_voice_effects(refresh: bool = False) -> dict[str, Any]:
    """List voice effects (Audio > Voice changer) seen in your drafts and which are still downloaded (usable),
    with their adjustable settings.

    Args:
        refresh: Rescan all drafts first.
    """
    if refresh:
        caud.refresh(DRAFT_ROOT)
    rows = [{"name": v["name"], "category": v["category"], "uses": v["uses"], "usable": bool(v.get("material")),
             "settings": {p["name"].removeprefix("change_voice_param_"): round(p.get("default_value", 0) * 100, 1)
                          for p in (v.get("material") or {}).get("audio_adjust_params") or []}}
            for v in caud.voices()]
    return {"count": len(rows), "voice_effects": rows}


@mcp.tool(name="capcut_set_voice_effect", annotations=WRITE)
def capcut_set_voice_effect(draft: str, segment_id: str, name: str | None,
                            settings: dict[str, float] | None = None) -> dict[str, Any]:
    """Put a voice effect (Audio > Voice changer, e.g. "Mic Echo") on an audio clip or a video clip's sound, or
    remove it with name=None. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Audio or video clip id.
        name: Voice effect name from capcut_list_voice_effects; None removes the effect.
        settings: Slider values 0..100 by name, e.g. {"quantity": 60, "strength": 40}; omit for CapCut's defaults.
    """
    return _edit(draft, lambda d: caud.set_voice_effect(d, segment_id, name, settings))


@mcp.tool(name="capcut_set_beats", annotations=WRITE)
def capcut_set_beats(draft: str, segment_id: str, times_s: list[float] | None = None, auto: bool = False,
                     every: int = 1, replace: bool = True) -> dict[str, Any]:
    """Beat markers on a music (or video) clip, the yellow dots CapCut shows under the clip, to cut on the beat.
    Give timeline times, or auto=true to detect the beats on this Mac (librosa; first run installs it).
    The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Audio or video clip id.
        times_s: Beat times on the timeline, seconds.
        auto: Detect the beats of the clip's audio.
        every: With auto, keep every Nth beat (2 = every other beat, 4 = once a bar in 4/4).
        replace: Replace existing markers (false adds to them).
    """
    if every < 1:
        return {"error": "every must be 1 or more."}
    return _edit(draft, lambda d: caud.set_beats(d, segment_id, times_s, auto, every, replace))


@mcp.tool(name="capcut_list_luts", annotations=READ_ONLY)
def capcut_list_luts(query: str = "") -> dict[str, Any]:
    """List LUT filters (.cube) already in CapCut's LUT library on this Mac.

    Args:
        query: Optional substring filter, e.g. "AFANDREW", "Slog3", "709".
    """
    items = [x for x in cw.list_luts() if query.lower() in x["name"].lower()]
    return {"count": len(items), "luts": [x["name"] for x in items]}


@mcp.tool(name="capcut_set_clip_filter", annotations=WRITE)
def capcut_set_clip_filter(draft: str, segment_id: str, lut: str | None = None, intensity: float = 1.0) -> dict[str, Any]:
    """Apply a LUT colour filter to one video/image clip, replacing any LUT already on it.
    Pass lut=None to remove the clip's LUT. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id from capcut_list_segments (video track).
        lut: A LUT name from capcut_list_luts (e.g. "C1_AFANDREW"), or a path to any .cube file
            (it is imported into CapCut's LUT library automatically). None removes the LUT.
        intensity: Strength 0..1.
    """
    return _edit(draft, lambda d: d.set_clip_filter(segment_id, lut, intensity))


@mcp.tool(name="capcut_list_stickers", annotations=READ_ONLY)
def capcut_list_stickers(query: str = "", refresh: bool = False) -> dict[str, Any]:
    """List stickers CapCut has already downloaded on this Mac (only these can be used).

    Args:
        query: Optional substring filter, e.g. "arrow", "star".
        refresh: Rescan all drafts first (after you used a new sticker in CapCut).
    """
    if refresh:
        cw.refresh_catalogs(DRAFT_ROOT)
    items = cw.list_stickers(query)
    return {"count": len(items), "stickers": items}


@mcp.tool(name="capcut_add_sticker", annotations=WRITE)
@_tracks(allow_new=True)
def capcut_add_sticker(
    draft: str,
    name: str,
    start_s: float,
    duration_s: float = 3.0,
    x: float = 0.0,
    y: float = 0.0,
    scale: float = 0.5,
    rotation: float = 0.0,
    track_index: int | None = None,
    scale_x: float | None = None,
    scale_y: float | None = None,
) -> dict[str, Any]:
    """Add a sticker on a sticker track. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        name: Sticker name or id from capcut_list_stickers (use the id when names repeat).
        start_s: Start time on the timeline, seconds.
        duration_s: How long it stays on screen.
        x: -1 left .. 1 right, 0 = center.
        y: -1 bottom .. 1 top, 0 = center.
        scale: Size multiplier.
        rotation: Degrees.
        track_index: (Index, track name or track id.) Sticker track to use; omit to auto-pick.
        scale_x: Horizontal scale only (turns CapCut's Uniform scale off); overrides scale for X.
        scale_y: Vertical scale only (turns Uniform scale off); overrides scale for Y.
    """
    return _edit(draft, lambda d: d.add_sticker(name, start_s, duration_s, x, y, scale, rotation, track_index,
                                                scale_x=scale_x, scale_y=scale_y))


@mcp.tool(name="capcut_list_clip_animations", annotations=READ_ONLY)
def capcut_list_clip_animations(kind: str | None = None, query: str = "", refresh: bool = False) -> dict[str, Any]:
    """List video/image clip animations CapCut has already downloaded (only these can be used).

    Args:
        kind: "in", "out" or "group" (combo); omit for all.
        query: Optional substring filter, e.g. "zoom", "slide".
        refresh: Rescan all drafts first (after you used a new animation in CapCut).
    """
    if kind not in (None, "in", "out", "group"):
        return {"error": "kind must be in, out or group."}
    if refresh:
        cw.refresh_catalogs(DRAFT_ROOT)
    items = [a for a in cw.list_text_animations(kind, "clip_animations") if query.lower() in a["name"].lower()]
    return {"count": len(items), "animations": items}


@mcp.tool(name="capcut_set_clip_animation", annotations=WRITE)
def capcut_set_clip_animation(
    draft: str,
    segment_id: str,
    in_name: str | None = None,
    in_duration_s: float | None = None,
    out_name: str | None = None,
    out_duration_s: float | None = None,
    combo_name: str | None = None,
    combo_duration_s: float | None = None,
    clear: bool = False,
) -> dict[str, Any]:
    """Set in / out / combo animations on a video or image clip. A combo replaces in/out and vice versa,
    as in CapCut. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id from capcut_list_segments (video track).
        in_name: Entrance animation (kind "in"), e.g. "Zoom 1".
        in_duration_s: Entrance length; omit for the default.
        out_name: Exit animation (kind "out").
        out_duration_s: Exit length; omit for the default.
        combo_name: Combo animation (kind "group") running over the whole clip.
        combo_duration_s: Combo length; omit for the default.
        clear: Remove all existing animations first (with no names given, just removes them).
    """
    anims = {k: (n, dur) for k, n, dur in (("in", in_name, in_duration_s), ("out", out_name, out_duration_s),
                                           ("group", combo_name, combo_duration_s)) if n}
    if not anims and not clear:
        return {"error": "Give in_name, out_name or combo_name (or clear=true to remove animations)."}
    return _edit(draft, lambda d: d.set_clip_animation(segment_id, anims, clear))


@mcp.tool(name="capcut_set_clip_color", annotations=WRITE)
def capcut_set_clip_color(draft: str, segment_id: str, adjust: dict[str, float], reset: bool = False) -> dict[str, Any]:
    """Basic colour adjustment of a video/image clip (CapCut Adjust > Basic), in CapCut's slider units.
    Merges with the clip's current adjustments unless reset=true. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id from capcut_list_segments (video track).
        adjust: Slider values, e.g. {"exposure": 10, "contrast": 15, "saturation": -5, "temperature": 8}.
            Keys: exposure (= brightness), contrast, saturation, vibrance, highlights, shadows, whites, blacks,
            temperature, tint, brilliance, clarity, sharpen, vignette, fade. Use the numbers CapCut's
            Adjust panel shows: most sliders run -50..50.
        reset: Clear all of the clip's basic adjustments first (pass adjust={} to only clear).
    """
    return _edit(draft, lambda d: d.set_clip_color(segment_id, adjust, reset))


@mcp.tool(name="capcut_add_shape", annotations=WRITE)
@_tracks(allow_new=True)
def capcut_add_shape(
    draft: str,
    kind: str,
    start_s: float,
    duration_s: float = 3.0,
    x: float = 0.0,
    y: float = 0.0,
    width: float | None = None,
    height: float | None = None,
    from_xy: list[float] | None = None,
    to_xy: list[float] | None = None,
    points: list[list[float]] | None = None,
    fill: str | None = None,
    fill_alpha: float = 1.0,
    stroke: str | None = None,
    stroke_width: float = 6.0,
    stroke_style: str = "solid",
    roundness: float = 0.0,
    shadow: dict[str, Any] | None = None,
    arrow_start: bool = False,
    arrow_end: bool | None = None,
    rotation: float = 0.0,
    opacity: float = 1.0,
    draw_on_s: float = 0.0,
    gradient: dict[str, Any] | None = None,
    draw_from: str = "center",
    track_index: int | None = None,
) -> dict[str, Any]:
    """Add a CapCut Shape (Stickers > Shapes): a box / rounded box, ellipse, line, arrow or polygon, e.g. for
    callouts, highlight boxes, underlines, pointer arrows and dim panels behind text. Goes on a sticker track, so
    capcut_set_sticker_animation, capcut_add_keyframes (x, y, scale, rotation) and capcut_update_segment work on it.
    The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Positions use the canvas: x / y from -1 (left / bottom) to 1 (right / top), 0 = centre. Sizes and widths are
    canvas pixels (1080 wide for 9:16).

    Args:
        draft: Draft name or id.
        kind: "rect", "ellipse", "line", "arrow" or "polygon".
        start_s: When it appears (s).
        duration_s: How long it stays (s).
        x: Centre x (rect / ellipse / line given by width).
        y: Centre y.
        width: Rect / ellipse width in pixels; or a horizontal line's length.
        height: Rect / ellipse height in pixels.
        from_xy: Line / arrow start [x, y] (canvas -1..1, y up). With to_xy, x / y are ignored.
        to_xy: Line / arrow end [x, y]; an arrow's head is here.
        points: Polygon corners [[x, y], ...] (canvas -1..1, y up), at least 3.
        fill: Fill colour #RRGGBB (rect / ellipse / polygon); omit for an outline-only shape (then give stroke).
            For lines this is the line colour if stroke is omitted.
        fill_alpha: Fill opacity 0..1 (0.3-0.5 for a dim panel behind text).
        stroke: Outline colour (rect / ellipse / polygon) or line colour. Omit for no outline.
        stroke_width: Outline / line thickness in pixels.
        stroke_style: "solid", "dashed" or "dotted".
        roundness: Rect corner radius in pixels.
        shadow: Optional {"color": "#000000", "alpha": 0.5, "distance": 10, "angle": -45} (distance in the same
            numbers as CapCut's Shadow panel). No blur: CapCut has none for shapes, and a blurred shape shadow
            makes CapCut quit.
        arrow_start: Arrowhead at the start of a line / arrow.
        arrow_end: Arrowhead at the end (default: true for kind="arrow").
        rotation: Degrees clockwise.
        opacity: Whole-shape opacity 0..1.
        draw_on_s: Lines / arrows: grow to full length over this many seconds.
        draw_from: "center" (grows both ways from the middle) or "start" (start point stays, grows to the end, like
            drawing it; adds position keyframes).
        gradient: Linear gradient fill instead of a flat colour: {"colors": ["#0550A9", "#00C2FF"], "angle": 0,
            "stops": [0, 1] (optional, 0..1), "alphas": [1, 1] (optional)}. Works on lines / arrows too.
        track_index: Sticker track (index, name or id); omit to pick a free one.
    """
    return _edit(draft, lambda d: cshape.add_shape(
        d, kind, start_s, duration_s, x=x, y=y, width=width, height=height, points=points, from_xy=from_xy,
        to_xy=to_xy, fill=fill, fill_alpha=fill_alpha, stroke=stroke, stroke_width=stroke_width,
        stroke_style=stroke_style, roundness=roundness, shadow=shadow, arrow_start=arrow_start, arrow_end=arrow_end,
        rotation=rotation, opacity=opacity, track_index=None if track_index is None else int(track_index),
        draw_on_s=draw_on_s, gradient=gradient, draw_from=draw_from))


@mcp.tool(name="capcut_update_shape", annotations=WRITE)
def capcut_update_shape(
    draft: str,
    segment_id: str,
    fill: str | None = None,
    fill_alpha: float | None = None,
    stroke: str | None = None,
    stroke_width: float | None = None,
    stroke_style: str | None = None,
    no_stroke: bool = False,
    no_fill: bool = False,
    gradient: dict[str, Any] | None = None,
    roundness: float | None = None,
    width: float | None = None,
    height: float | None = None,
    shadow: dict[str, Any] | None = None,
    no_shadow: bool = False,
    arrow_start: bool | None = None,
    arrow_end: bool | None = None,
) -> dict[str, Any]:
    """Change a shape's look: fill, outline (or line colour / thickness / dash), corner radius, size in pixels,
    shadow, arrowheads. Position, rotation, scale, opacity and timing go through capcut_update_segment.
    The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: The shape's segment (capcut_list_shapes).
        fill: Fill colour #RRGGBB.
        fill_alpha: Fill opacity 0..1.
        stroke: Outline colour (line colour for lines / arrows).
        stroke_width: Outline / line thickness in pixels.
        stroke_style: "solid", "dashed" or "dotted".
        no_stroke: Remove the outline (rect / ellipse / polygon).
        no_fill: Remove the fill (outline only).
        gradient: Switch the fill to a linear gradient {"colors": [...], "angle": 0, "stops": [...], "alphas": [...]};
            giving fill switches it back to a flat colour.
        roundness: Rect corner radius in pixels.
        width: New width in pixels (points are scaled).
        height: New height in pixels.
        shadow: {"color", "alpha", "distance", "angle"}; only given keys change (no blur: CapCut has none for
            shapes). Any shape: also clears a shadow blur written by older versions, which made CapCut quit.
        no_shadow: Turn the shadow off.
        arrow_start: Arrowhead at the start (lines / arrows).
        arrow_end: Arrowhead at the end (lines / arrows).
    """
    return _edit(draft, lambda d: cshape.update_shape(
        d, segment_id, fill=fill, fill_alpha=fill_alpha, stroke=stroke, stroke_width=stroke_width,
        stroke_style=stroke_style, no_stroke=no_stroke, no_fill=no_fill, gradient=gradient, roundness=roundness, width=width, height=height,
        shadow=shadow, no_shadow=no_shadow, arrow_start=arrow_start, arrow_end=arrow_end))


@mcp.tool(name="capcut_list_shapes", annotations=READ_ONLY)
def capcut_list_shapes(draft: str) -> dict[str, Any]:
    """List the shapes (boxes, ellipses, lines, arrows, polygons) in a draft with position, size, colours and
    keyframed properties.

    Args:
        draft: Draft name or id.
    """
    try:
        d = cw.Draft(_resolve(draft))
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}
    return {"draft": d.folder.name, "shapes": cshape.describe(d)}


@mcp.tool(name="capcut_track_object", annotations=WRITE)
def capcut_track_object(
    draft: str,
    segment_id: str,
    point: list[float] | None = None,
    box: list[float] | None = None,
    at_s: float | None = None,
    video_segment_id: str | None = None,
    follow_scale: bool = False,
    fps: float = 10.0,
    smooth: int = 3,
    max_seconds: float = 60.0,
    also: list[str] | None = None,
) -> dict[str, Any]:
    """Make a sticker, shape, text or image overlay follow an object in the video under it (like CapCut's Motion
    tracking, which is Pro-only). SAM 2.1 tracks the object on this Mac, then the overlay gets position keyframes
    (and scale keyframes with follow_scale) at fps per second. The overlay keeps the offset it has from the object
    at at_s, so place it first (e.g. an arrow next to a product) and then track. Takes roughly 1-3 s per second of
    video. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: The overlay to move (sticker / shape / text / image or video overlay).
        point: A point on the object [x, y] in canvas coordinates (-1..1, y up) at at_s.
        box: Or a box around the object [x1, y1, x2, y2] (canvas -1..1, y up); more reliable than a point.
        at_s: Timeline time (s) where point / box is right; default: the overlay's start.
        video_segment_id: The video clip to track in; default: the video clip under the overlay at at_s.
        follow_scale: Also grow / shrink the overlay as the object gets nearer / farther.
        fps: Keyframes per second (5-30).
        smooth: Moving-average window in frames to steady the motion (1 = off).
        max_seconds: Refuse to track longer than this.
        also: More segment ids that should move with the same object (e.g. a callout's line and label); tracked
            once. Motion they already have (a line drawn from its start) is kept on top of the tracking.
    """
    fps = max(2.0, min(float(fps), 30.0))
    return _edit(draft, lambda d: ctrack.track_overlay(
        d, segment_id, point=point, box=box, at_s=at_s, video_segment_id=video_segment_id,
        follow_scale=follow_scale, fps=fps, smooth=max(1, int(smooth)), max_seconds=max_seconds, also=also))


def _canvas_wh(draft: str) -> tuple[int, int]:
    cv = (json.loads((cw.draft_file(_resolve(draft))).read_text(encoding="utf-8")).get("canvas_config") or {})
    return int(cv.get("width") or 1080), int(cv.get("height") or 1920)


@mcp.tool(name="capcut_callout", annotations=WRITE)
def capcut_callout(
    draft: str,
    label: str,
    start_s: float,
    end_s: float,
    target_px: list[float] | None = None,
    target: list[float] | None = None,
    label_px: list[float] | None = None,
    ring_px: float = 30.0,
    color: str = "#FFFFFF",
    label_color: str = "#FFFFFF",
    label_stroke: str | None = "#0550A9",
    label_size: float = 8.0,
    font: str | None = "Gilmer Heavy",
    line_px: float = 3.0,
    draw_s: float = 0.25,
    label_delay_s: float = 0.12,
    label_gap_px: float = 38.0,
    shadow: bool = True,
    sfx: str | None = "Pop (lower) telop sound etc",
    track: bool = False,
    track_box_px: list[float] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Point at a feature in the video: a small ring on it, a thin line drawn out from the ring, and a text label
    at the end of the line, in one call (one write). Default look = the Vietmap TikTok callout: ring 30 px, white
    outline 4 px with a 25 % white fill, 3 px white line drawn out in 0.25 s from the ring, light shadow, label in
    Gilmer Heavy 8 white with a navy outline fading in 0.3 s, 0.12 s after the ring; a pop sound at start_s.
    With track, the ring, line and label follow the object (SAM 2.1 tracking, about 1-3 s per second of video),
    useful for hand-held footage that drifts. The draft must not be open in CapCut.

    Positions: target_px / label_px are canvas pixels from the top-left (as measured on capcut_preview_frame
    with max_size=1920), or target in canvas -1..1 (y up). Put the ring beside a small icon, not on it.

    Args:
        draft: Draft name or id.
        label: Label text ("Tốc độ").
        start_s: When the callout appears (when the voice names the feature).
        end_s: When it disappears.
        target_px: Ring centre [x, y] in canvas pixels from the top-left.
        target: Or the ring centre in canvas -1..1 (y up).
        label_px: Label centre [x, y] in pixels; default 200 px above the ring (below it near the top).
        ring_px: Ring diameter in pixels.
        color: Ring and line colour.
        label_color: Label text colour.
        label_stroke: Label outline colour (None for none).
        label_size: Label font size (CapCut's Font size).
        font: Label font.
        line_px: Line thickness in pixels.
        draw_s: Seconds for the line to draw out (0 = appears at once).
        label_delay_s: Label appears this long after the ring.
        label_gap_px: Space between the line's end and the label centre.
        shadow: Light drop shadow on ring and line.
        sfx: Library sound at start_s (None for silence).
        track: Make the callout follow the object at the ring.
        track_box_px: Box around the object [x1, y1, x2, y2] in pixels for tracking (better than the ring point).
        dry_run: Report what would be added without writing.
    """
    try:
        if _BATCH:
            if _resolve(draft) != _BATCH["folder"]:
                return {"error": "Every op in a batch must edit the batch's draft."}
            cv = (_BATCH["d"].data.get("canvas_config") or {})
            W, H = int(cv.get("width") or 1080), int(cv.get("height") or 1920)
        else:
            W, H = _canvas_wh(draft)
    except DraftError as e:
        return {"error": str(e)}
    if end_s <= start_s:
        return {"error": "end_s must be after start_s."}
    to_n = lambda x, y: [round(x / (W / 2) - 1, 5), round(1 - y / (H / 2), 5)]  # noqa: E731
    if target_px:
        tx, ty = float(target_px[0]), float(target_px[1])
    elif target:
        tx, ty = (float(target[0]) + 1) * W / 2, (1 - float(target[1])) * H / 2
    else:
        return {"error": "Give target_px (pixels from the top-left) or target (-1..1)."}
    if label_px:
        lx, ly = float(label_px[0]), float(label_px[1])
    else:
        lx, ly = tx, (ty - 200 if ty > 400 else ty + 200)
    dx, dy = lx - tx, ly - ty
    dist = (dx * dx + dy * dy) ** 0.5
    r = ring_px / 2
    if dist - r - 2 - label_gap_px < 15:
        return {"error": f"The label is too close to the ring for a line ({dist:.0f} px apart); move label_px away "
                         f"or lower label_gap_px."}
    ux, uy = dx / dist, dy / dist
    a = (tx + ux * (r + 2), ty + uy * (r + 2))
    b = (lx - ux * label_gap_px, ly - uy * label_gap_px)
    dur = round(end_s - start_s, 3)
    sh = {"color": "#000000", "alpha": 0.5, "distance": 3, "angle": -45} if shadow else None
    ops: list[dict[str, Any]] = [
        {"tool": "add_shape", "args": dict(kind="ellipse", start_s=start_s, duration_s=dur, x=to_n(tx, ty)[0],
                                           y=to_n(tx, ty)[1], width=ring_px, height=ring_px, fill=color,
                                           fill_alpha=0.25, stroke=color, stroke_width=4, shadow=sh)},
        {"tool": "set_sticker_animation", "args": {"segment_id": "$0.segment_id", "in_name": "溶解入场",
                                                   "in_duration_s": 0.2}},
        {"tool": "add_shape", "args": dict(kind="line", start_s=start_s, duration_s=dur, from_xy=to_n(*a),
                                           to_xy=to_n(*b), stroke=color, stroke_width=line_px, shadow=sh,
                                           draw_on_s=draw_s, draw_from="start")},
        {"tool": "add_text", "args": dict(text=label, start_s=round(start_s + label_delay_s, 3),
                                          duration_s=round(dur - label_delay_s, 3), font=font, font_size=label_size,
                                          color=label_color, stroke_color=label_stroke,
                                          x=to_n(lx, ly)[0], y=to_n(lx, ly)[1])},
        {"tool": "set_text_animation", "args": {"segment_id": "$3.segment_id", "in_name": "Fade In",
                                                "in_duration_s": 0.3}},
    ]
    if not label_stroke:
        ops[3]["args"].pop("stroke_color")
    if not font:
        ops[3]["args"].pop("font")
    if sfx:
        ops.append({"tool": "add_library_audio", "args": {"name": sfx, "start_s": start_s, "volume": 1.0}})
    if track:
        targs: dict[str, Any] = {"segment_id": "$0.segment_id", "at_s": start_s,
                                 "also": ["$2.segment_id", "$3.segment_id"]}
        if track_box_px:
            x1, y1, x2, y2 = (float(v) for v in track_box_px)
            targs["box"] = to_n(x1, y1) + to_n(x2, y2)
        else:
            targs["point"] = to_n(tx, ty)
        ops.append({"tool": "track_object", "args": targs})
    if _BATCH:
        if dry_run:
            return {"error": "callout(dry_run=true) cannot run inside capcut_batch."}
        sub_results: list[Any] = []

        def _sub_deref(v: Any) -> Any:
            if isinstance(v, str) and re.fullmatch(r"\$\d+(\.[^.]+)+", v):
                parts = v[1:].split(".")
                cur: Any = sub_results[int(parts[0])] if int(parts[0]) < len(sub_results) else None
                for k in parts[1:]:
                    if isinstance(cur, list) and k.lstrip("-").isdigit():
                        cur = cur[int(k)] if -len(cur) <= int(k) < len(cur) else None
                    elif isinstance(cur, dict):
                        cur = cur.get(k)
                    else:
                        cur = None
                    if cur is None:
                        raise cw.WriteError(f"Reference {v} points to nothing.")
                return cur
            if isinstance(v, list):
                return [_sub_deref(x) for x in v]
            if isinstance(v, dict):
                return {k: _sub_deref(x) for k, x in v.items()}
            return v

        for i, op in enumerate(ops):
            tname = "capcut_" + str(op["tool"]).removeprefix("capcut_")
            fn = globals().get(tname)
            if not fn:
                return {"error": f"callout op {i}: unknown tool '{tname}'."}
            args = _sub_deref(dict(op.get("args") or {}))
            args.pop("draft", None)
            sr = fn(draft=draft, **args)
            if isinstance(sr, dict) and sr.get("error"):
                return {"error": f"callout op {i} ({tname}): {sr['error']}"}
            sub_results.append(sr)
        out = {"ring": sub_results[0].get("segment_id"), "line": sub_results[2].get("segment_id"),
               "label": sub_results[3].get("segment_id"), "ring_px": [round(tx), round(ty)],
               "label_px": [round(lx), round(ly)],
               "line_px": [[round(a[0]), round(a[1])], [round(b[0]), round(b[1])]]}
        if track and sub_results:
            tr = sub_results[-1]
            out["tracking"] = {k: tr.get(k) for k in ("keyframes", "also", "frames_without_object", "object_moved", "timings")}
        return out

    r_ = capcut_batch(draft=draft, ops=ops, dry_run=dry_run)
    if r_.get("error"):
        return r_
    res = r_.get("results") or []
    out = {"ring": res[0].get("segment_id"), "line": res[2].get("segment_id"), "label": res[3].get("segment_id"),
           "written": r_.get("written"), "ring_px": [round(tx), round(ty)], "label_px": [round(lx), round(ly)],
           "line_px": [[round(a[0]), round(a[1])], [round(b[0]), round(b[1])]]}
    if track and res:
        tr = res[-1]
        out["tracking"] = {k: tr.get(k) for k in ("keyframes", "also", "frames_without_object", "object_moved", "timings")}
    for k in ("backup", "check", "warning"):
        if r_.get(k):
            out[k] = r_[k]
    return out


@mcp.tool(name="capcut_punch_in", annotations=WRITE)
def capcut_punch_in(
    draft: str,
    at_s: float | None = None,
    phrase: str | None = None,
    hold_s: float | None = None,
    scale: float = 1.15,
    ramp_s: float = 0.15,
    out_ramp_s: float | None = None,
    focus: list[float] | None = None,
    focus_px: list[float] | None = None,
    segment_id: str | None = None,
    min_score: float = 0.6,
) -> dict[str, Any]:
    """Punch in (quick zoom) on the main video at a moment, e.g. on a key word: scale up to `scale` in ramp_s,
    hold, then back to the clip's normal framing (or stay zoomed to the end of the clip). Give the moment with
    at_s, or a phrase the speaker says (found in the clip's audio with Whisper, like capcut_find_words). With
    focus, the zoom centres on that point (a face, a product) instead of the frame centre. Keyframes go on the
    video clip; existing scale / position keyframes in that span are replaced. The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        at_s: Timeline time to punch in.
        phrase: Or a phrase; the punch lands on its first word.
        hold_s: How long to stay zoomed; default: until the phrase ends (1.2 s with at_s); 0 = to the clip's end.
        scale: Zoom factor (1.1-1.3 reads as a punch-in; the Vietmap hook uses 1.15).
        ramp_s: Seconds to zoom in (0.1-0.2 = punch, 0.4-0.6 = smooth push).
        out_ramp_s: Seconds to zoom back out (default = ramp_s).
        focus: Point to keep in view [x, y] canvas -1..1 (y up).
        focus_px: Or in canvas pixels from the top-left.
        segment_id: The video clip; default: the clip on the main track at that time.
        min_score: Phrase match threshold (0..1).
    """
    try:
        folder = _resolve(draft)
        d0 = cw.Draft(folder)
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}
    W, H = _canvas_wh(draft)
    end_hint = None
    found = None
    if phrase:
        r = capcut_find_words(draft=draft, phrase=phrase, min_score=min_score)
        if r.get("error"):
            return r
        hits = r.get("hits") or []
        if not hits:
            return {"error": f"'{phrase}' was not found in the clips' audio (min_score {min_score}).",
                    "transcribed": r.get("clips")}
        found = hits[0]
        at_s = float(found["start_s"])
        end_hint = float(found.get("end_s", at_s + 1.2))
    if at_s is None:
        return {"error": "Give at_s or phrase."}
    at_us = int(round(at_s * 1e6))
    seg = None
    if segment_id:
        _, seg, _ = d0.find_segment(segment_id)
    else:
        vt = next((t for t in d0.tracks if t["type"] == "video"), None)
        for sg in (vt or {}).get("segments", []):
            tr = sg["target_timerange"]
            if tr["start"] <= at_us < tr["start"] + tr["duration"]:
                seg = sg
                break
    if seg is None:
        return {"error": f"No video clip on the main track at {at_s:.2f}s; pass segment_id."}
    st, dur = seg["target_timerange"]["start"], seg["target_timerange"]["duration"]
    rel0 = (at_us - st) / 1e6
    clip_end = dur / 1e6
    if hold_s is None:
        hold_s = max(0.4, (end_hint - at_s) if end_hint else 1.2)
    out_ramp = ramp_s if out_ramp_s is None else out_ramp_s
    stay = hold_s <= 0 or rel0 + ramp_s + hold_s + out_ramp >= clip_end - 0.02
    clip = seg.get("clip") or {}
    s0 = float((clip.get("scale") or {}).get("x", 1.0))
    x0 = float((clip.get("transform") or {}).get("x", 0.0))
    y0 = float((clip.get("transform") or {}).get("y", 0.0))
    if focus_px:
        focus = [float(focus_px[0]) / (W / 2) - 1, 1 - float(focus_px[1]) / (H / 2)]
    zx, zy = x0, y0
    if focus:
        # keep the focus point where it is on screen: p' = c + k (p - c)  ->  c' = p - k (p - c)
        k = scale
        zx = float(focus[0]) - k * (float(focus[0]) - x0)
        zy = float(focus[1]) - k * (float(focus[1]) - y0)
        # do not uncover the canvas edge: the zoomed frame may move at most (k-1) half-widths
        lim = (k * s0 - 1.0)
        zx = max(-lim, min(lim, zx)) if lim > 0 else x0
        zy = max(-lim, min(lim, zy)) if lim > 0 else y0
    s1 = s0 * scale
    kfs = [{"time_s": round(max(0.0, rel0 - 0.001), 3), "scale": s0, "x": x0, "y": y0},
           {"time_s": round(min(clip_end, rel0 + ramp_s), 3), "scale": s1, "x": zx, "y": zy}]
    if not stay:
        t_hold = rel0 + ramp_s + hold_s
        kfs += [{"time_s": round(t_hold, 3), "scale": s1, "x": zx, "y": zy},
                {"time_s": round(min(clip_end, t_hold + out_ramp), 3), "scale": s0, "x": x0, "y": y0}]
    lo, hi = kfs[0]["time_s"], kfs[-1]["time_s"]

    def run(d: cw.Draft) -> dict[str, Any]:
        _, sg, _ = d.find_segment(seg["id"])
        base, rate = d._kf_base_rate(sg)
        keep = []
        for c in sg.get("common_keyframes") or []:
            if c["property_type"] in ("KFTypeScaleX", "KFTypeScaleY", "KFTypePositionX", "KFTypePositionY"):
                c["keyframe_list"] = [k for k in c["keyframe_list"]
                                      if not lo - 0.01 <= (k["time_offset"] - base) / rate / 1e6 <= hi + 0.01]
                if not c["keyframe_list"]:
                    continue
            keep.append(c)
        sg["common_keyframes"] = keep
        r = d.add_keyframes(sg["id"], kfs, "ease", False)
        return {"segment_id": sg["id"], "at_s": round(at_s, 3), "zoom": scale, "keyframes": kfs,
                "held_to_clip_end": stay, "phrase_match": found, "keyframed": r.get("keyframed")}
    return _edit(draft, run)


@mcp.tool(name="capcut_keyword_card", annotations=WRITE)
def capcut_keyword_card(
    draft: str,
    text: str,
    highlight: str,
    style: str = "bar",
    phrase: str | None = None,
    hit_s: float | None = None,
    start_s: float | None = None,
    end_s: float | None = None,
    x: float | None = None,
    y: float = -0.46,
    font: str | None = None,
    font_size: float = 19.0,
    color: str = "#0550A9",
    card_color: str = "#FFFFFF",
    bar_color: str | None = None,
    highlight_color: str | None = None,
    exit: str = "auto",
    sound: str | None = "auto",
    min_score: float = 0.6,
) -> dict[str, Any]:
    """Add a text card with one word or figure stressed at the moment it is spoken, with its own entrance and exit.
    style "bar": a colour bar wipes in behind the highlight, whose letters turn light; the card leaves to the left.
    style "roll": the digits of the highlight roll like a counter and stop on the value; the card fades out.
    Use it for prices, specs and feature names, a few per video. The card is a normal CapCut text and stays editable;
    the bar and the rolling digits are pictures (to change the wording, delete the parts and call this again).
    The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        text: The whole card, e.g. "Chỉ 4.490.000đ". \\n starts a new line.
        highlight: The part to stress, as it is in the text, e.g. "4.490.000đ". On one line.
        style: "bar" or "roll" (needs digits in the highlight).
        phrase: What the speaker says there, if it is spoken, e.g. "4 triệu 490 nghìn": the bar lands on its first
            word (found with Whisper, like capcut_find_words), and the card stays until it has been said.
        hit_s: Or the moment itself, timeline seconds.
        start_s: When the card comes in; default 0.4 s before the moment.
        end_s: When it is gone; default 0.3 s after the phrase, at least 1.7 s after the moment.
        x: Card centre, -1..1; default -0.07 on a vertical video (clear of TikTok's buttons), else 0.
        y: Card centre, -1 bottom..1 top.
        font: Font name or file; default Gilmer Heavy (Arial on Windows).
        font_size: CapCut font size; made smaller by itself if the card would be too wide.
        color: Text colour, and the bar's unless bar_color is given.
        card_color: The box behind the text.
        bar_color: Style "bar" only.
        highlight_color: Highlight letters: default card_color on the bar, or color for rolling digits.
        exit: "auto" (bar: slide, roll: fade), "slide", "fade" or "cut" (no exit).
        sound: Library sound at the moment, "auto" for the style's own, or None.
        min_score: Phrase match threshold (0..1).
    """
    found = None
    if phrase:
        r = capcut_find_words(draft=draft, phrase=phrase, min_score=min_score)
        if r.get("error"):
            return r
        hits = [h for h in r.get("hits") or [] if (start_s is None or h["start_s"] >= start_s - 0.05)
                and (end_s is None or h["start_s"] < end_s)]
        if not hits:
            return {"error": f"'{phrase}' was not found in the clips' audio (min_score {min_score}).",
                    "transcribed": r.get("clips")}
        found = hits[0]
        hit_s = float(found["start_s"])
        if end_s is None:
            end_s = max(hit_s + 1.7, float(found.get("end_s", hit_s)) + 0.3)
    if hit_s is None:
        if start_s is None:
            return {"error": "Say when: phrase, hit_s or start_s."}
        hit_s = start_s + 0.4
    start = max(0.0, hit_s - 0.4) if start_s is None else start_s
    end = hit_s + 1.7 if end_s is None else end_s

    def run(d: cw.Draft) -> dict[str, Any]:
        r = ckey.add_card(d, text, highlight, start, hit_s, end, style=style, x=x, y=y, font=font, font_size=font_size,
                          color=color, card_color=card_color, bar_color=bar_color, highlight_color=highlight_color,
                          exit=exit, sound=sound)
        return {**r, **({"phrase_match": found} if found else {})}
    return _edit(draft, run)


@mcp.tool(name="capcut_light_sweep", annotations=WRITE)
def capcut_light_sweep(
    draft: str,
    segment_id: str,
    box_px: list[float] | None = None,
    points_px: list[list[float]] | None = None,
    not_points_px: list[list[float]] | None = None,
    start_s: float | None = None,
    sweep_s: float = 1.2,
    strength: float = 0.5,
    angle: float = 24.0,
    color: str = "#E6F5FF",
    sound: str | None = None,
) -> dict[str, Any]:
    """Let a band of light cross one object in a clip (a product, a screen) and nothing around it, following the
    object as it or the camera moves. The object is tracked on this computer with SAM 2.1, about 10-30 s for a
    1.2 s sweep. The light is a transparent clip right above the clip, below texts and logos; delete it to undo.
    Look at check_image in the answer (three frames, outline in red) before exporting: if a part is missing or too
    much is included, delete light_segment_id and call again with points. The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        segment_id: The video clip with the object.
        box_px: Box around the object at start_s: [x0, y0, x1, y1] in canvas pixels from the top-left (measure on
            capcut_preview_frame at full size).
        points_px: Points on the object [[x, y], ...], also for parts the box alone misses; with or without box_px.
        not_points_px: Points that do not belong to it (a cable, a hand).
        start_s: When the light starts, timeline seconds; default 0.4 s into the clip.
        sweep_s: How long it takes to cross (0.3-4).
        strength: Brightness 0..1 (0.5 reads as a clean gloss; 0.8 on bright objects).
        angle: Tilt of the band in degrees; negative leans the other way.
        color: Colour of the light.
        sound: Library sound with it, e.g. "Woosh"; default none.
    """
    return _edit(draft, lambda d: csweep.add_sweep(d, segment_id, box_px, points_px, not_points_px, start_s, sweep_s,
                                                    strength, angle, color, sound))


@mcp.tool(name="capcut_list_sticker_animations", annotations=READ_ONLY)
def capcut_list_sticker_animations(kind: str | None = None, query: str = "", refresh: bool = False) -> dict[str, Any]:
    """List sticker animations CapCut has already downloaded (only these can be used).

    Args:
        kind: "in", "out" or "loop"; omit for all.
        query: Optional substring filter.
        refresh: Rescan all drafts first (after you used a new sticker animation in CapCut).
    """
    if kind not in (None, "in", "out", "loop"):
        return {"error": "kind must be in, out or loop."}
    if refresh:
        cw.refresh_catalogs(DRAFT_ROOT)
    items = [a for a in cw.list_text_animations(kind, "sticker_animations") if query.lower() in a["name"].lower()]
    return {"count": len(items), "animations": items}


@mcp.tool(name="capcut_set_sticker_animation", annotations=WRITE)
def capcut_set_sticker_animation(
    draft: str,
    segment_id: str,
    in_name: str | None = None,
    in_duration_s: float | None = None,
    out_name: str | None = None,
    out_duration_s: float | None = None,
    loop_name: str | None = None,
    loop_duration_s: float | None = None,
    clear: bool = False,
) -> dict[str, Any]:
    """Set in / out / loop animations on a sticker. A loop replaces in/out and vice versa. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Sticker segment id from capcut_list_segments.
        in_name: Entrance animation (kind "in").
        in_duration_s: Entrance length; omit for the default.
        out_name: Exit animation (kind "out").
        out_duration_s: Exit length; omit for the default.
        loop_name: Looping animation (kind "loop").
        loop_duration_s: Length of one cycle; omit for the default.
        clear: Remove all existing animations first (with no names given, just removes them).
    """
    anims = {k: (n, dur) for k, n, dur in (("in", in_name, in_duration_s), ("out", out_name, out_duration_s),
                                           ("loop", loop_name, loop_duration_s)) if n}
    if not anims and not clear:
        return {"error": "Give in_name, out_name or loop_name (or clear=true to remove animations)."}
    return _edit(draft, lambda d: d.set_sticker_animation(segment_id, anims, clear))


@mcp.tool(name="capcut_list_filters", annotations=READ_ONLY)
def capcut_list_filters(query: str = "", refresh: bool = False) -> dict[str, Any]:
    """List CapCut's built-in filters that have been downloaded and used in your drafts (only these can be used).

    Args:
        query: Optional substring filter, e.g. "warm", "sky".
        refresh: Rescan all drafts first (after you added a new filter in CapCut).
    """
    if refresh:
        cw.refresh_catalogs(DRAFT_ROOT)
    items = cw.list_filters(query)
    return {"count": len(items), "filters": items}


@mcp.tool(name="capcut_add_filter", annotations=WRITE)
@_tracks(allow_new=True)
def capcut_add_filter(
    draft: str,
    name: str,
    start_s: float,
    duration_s: float,
    intensity: float = 1.0,
    track_index: int | None = None,
) -> dict[str, Any]:
    """Add a built-in CapCut filter on a filter track; it colours everything below it for that time range.
    The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        name: Filter name from capcut_list_filters, e.g. "Warm Country".
        start_s: Start time on the timeline, seconds.
        duration_s: How long the filter lasts.
        intensity: Strength 0..1.
        track_index: (Index, track name or track id.) Filter track to use; omit to auto-pick.
    """
    return _edit(draft, lambda d: d.add_filter(name, start_s, duration_s, intensity, track_index))


@mcp.tool(name="capcut_set_clip_mask", annotations=WRITE)
def capcut_set_clip_mask(
    draft: str,
    segment_id: str,
    shape: str | None,
    x: float = 0.0,
    y: float = 0.0,
    width: float | None = None,
    height: float | None = None,
    rotation: float = 0.0,
    feather: float = 0.0,
    round_corner: float = 0.0,
    invert: bool = False,
    text: str | None = None,
    font: str | None = None,
    font_size: float = 40.0,
    bold: bool = True,
    underline: bool = False,
    points: list[list[float]] | None = None,
    smooth: bool = False,
    brush_image: str | None = None,
    track_points: list[list[float]] | None = None,
    track_negative_points: list[list[float]] | None = None,
    track_box: list[float] | None = None,
    track_object: bool = False,
    track_at_s: float = 0.0,
    track_fps: float = 20.0,
) -> dict[str, Any]:
    """Set one mask on a video/image clip, adjustment layer or independent video effect layer. Replaces all existing masks on the target. shape=None removes them.
    The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip or layer id, including the segment_id returned by capcut_add_effect.
        shape: "Rectangle", "Circle", "Stars", "Heart", "Split" (line), "Filmstrip" (mirror band),
            "Text" (needs text), "Pen" (needs points), "Brush" (needs brush_image and/or track_*), or None.
        x: Mask centre, horizontal (0 = clip centre, 1 = right edge).
        y: Mask centre, vertical (0 = clip centre, 1 = top edge).
        width: Mask width as a fraction of the clip (1.0 = full width); omit to keep the shape's default.
        height: Mask height as a fraction of the clip; omit to keep the default. Ignored by Split.
        rotation: Degrees.
        feather: Edge softness 0..100 (CapCut's Feather slider).
        round_corner: Rectangle corner rounding 0..100.
        invert: Show the outside of the shape instead of the inside.
        text: Text mask only: the words that let the video show through.
        font: Text mask only: font name or .ttf path (default: CapCut's system font).
        font_size: Text mask only: CapCut font size (default 40).
        bold: Text mask only.
        underline: Text mask only.
        points: Pen mask only: closed outline as [[x, y], ...] in clip space, -1..1 with y up,
            e.g. a triangle [[0, 0.6], [0.5, -0.4], [-0.5, -0.4]].
        smooth: Pen mask only: round the corners into curves.
        brush_image: Brush mask only (video clips): path to a black/white image, white = visible. It is
            stretched over the clip and used for every frame (a static mask; CapCut's own AI brush tracks
            objects, this one does not).
        track_points: Brush only: follow an object through the clip with AI (SAM 2.1). Points ON the object,
            [[x, y], ...] in clip space (-1..1, y up), e.g. [[0, -0.15]]. Takes a while: SAM runs on about
            track_fps frames a second (a few per second of clip with a GPU, much slower on CPU).
        track_negative_points: Brush only: points that are NOT part of the object (helps separate it).
        track_box: Brush only: box around the object [x1, y1, x2, y2] in clip space, instead of / with points.
        track_object: Brush only: with brush_image, use that image as the starting shape and track it.
        track_at_s: Brush only: time in the clip (seconds from clip start) where the points/box/image apply;
            tracking runs forward and backward from there.
        track_fps: Brush tracking only: frames a second SAM looks at; the clip's other frames are filled by
            moving and scaling the tracked mask (matched tracking every frame at IoU 0.99 on 60 fps phone
            clips, about 2.7x faster). 0 = run SAM on every frame of the clip.
    """
    track = None
    if track_points or track_box or track_negative_points or track_object:
        track = {"points": track_points, "negative_points": track_negative_points, "box": track_box,
                 "frame_s": track_at_s, "track_fps": track_fps or None}
    return _edit(draft, lambda d: d.set_clip_mask(segment_id, shape, x, y, width, height, rotation, feather,
                                                  round_corner, invert, text, font, font_size, bold, underline,
                                                  points, smooth, brush_image, track))


@mcp.tool(name="capcut_set_clip_color_wheels", annotations=WRITE)
def capcut_set_clip_color_wheels(
    draft: str,
    segment_id: str,
    wheels: dict[str, dict[str, float]],
    mode: str = "log",
    intensity: float | None = None,
    reset: bool = False,
) -> dict[str, Any]:
    """Colour wheels of a video/image clip (CapCut Adjust > Color wheel). Values are the numbers CapCut shows under
    each wheel (-1..1, usually small, e.g. 0.05); each wheel takes any of red, green, blue, luma, saturation.
    A clip has one mode at a time; switching mode replaces the other mode's wheels. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id from capcut_list_segments (video track).
        wheels: e.g. {"shadow": {"blue": 0.04}, "highlight": {"red": 0.02}}.
            Log mode wheels: shadow, midtone, highlight, offset.
            Primary mode wheels: lift (Shadows), gamma (Middle grey), gain (the third wheel), offset;
            shadow/midtone/highlight are accepted as aliases.
        mode: "log" (CapCut's default) or "primary".
        intensity: Overall strength 0..100.
        reset: Zero all wheels of this mode first (pass wheels={} to only reset).
    """
    if not wheels and intensity is None and not reset:
        return {"error": "Give at least one wheel, an intensity, or reset=true."}
    return _edit(draft, lambda d: d.set_clip_color_wheels(segment_id, wheels, intensity, reset, mode))


@mcp.tool(name="capcut_set_clip_builtin_filter", annotations=WRITE)
def capcut_set_clip_builtin_filter(draft: str, segment_id: str, name: str | None, intensity: float = 1.0) -> dict[str, Any]:
    """Apply one of CapCut's built-in filters directly to a video/image clip (like dropping a filter onto the clip),
    replacing any built-in filter already on it. name=None removes it. Works alongside a LUT and colour adjustments.
    The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id from capcut_list_segments (video track).
        name: Filter name from capcut_list_filters, e.g. "Warm Country"; None to remove.
        intensity: Strength 0..1.
    """
    return _edit(draft, lambda d: d.set_clip_builtin_filter(segment_id, name, intensity))


@mcp.tool(name="capcut_set_clip_remove_bg", annotations=WRITE)
def capcut_set_clip_remove_bg(draft: str, segment_id: str, enable: bool = True) -> dict[str, Any]:
    """Turn CapCut's automatic background removal (Remove BG > Auto removal, Pro) on or off for a clip.
    CapCut itself computes the cut-out the next time the project is opened. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id from capcut_list_segments (video track).
        enable: True to remove the background, False to turn it off.
    """
    return _edit(draft, lambda d: d.set_clip_remove_bg(segment_id, enable))


@mcp.tool(name="capcut_set_clip_chroma_key", annotations=WRITE)
def capcut_set_clip_chroma_key(
    draft: str,
    segment_id: str,
    color: str | None,
    intensity: float = 20.0,
    shadow: float = 0.0,
    feather_edge: float = 0.0,
    clean_edge: float = 0.0,
) -> dict[str, Any]:
    """Chroma key (green/blue screen) on a video/image clip, like Remove BG > Chroma key. color=None removes it.
    Values use CapCut's slider units 0..100. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id from capcut_list_segments (video track).
        color: The screen colour to key out, #RRGGBB (e.g. "#14FE07" for a green screen); None to remove.
        intensity: How much of the colour range is removed (CapCut default 20).
        shadow: Keep / remove shadows on the screen.
        feather_edge: Edge softness.
        clean_edge: Spill suppression (removes colour fringes).
    """
    return _edit(draft, lambda d: d.set_clip_chroma_key(segment_id, color, intensity, shadow, feather_edge, clean_edge))


@mcp.tool(name="capcut_set_clip_crop", annotations=WRITE)
def capcut_set_clip_crop(
    draft: str,
    segment_id: str,
    left: float = 0.0,
    top: float = 0.0,
    right: float = 1.0,
    bottom: float = 1.0,
    aspect_ratio: str | None = None,
    center_x: float = 0.5,
    center_y: float = 0.5,
    zoom: float = 1.0,
    rotation_deg: float | None = None,
) -> dict[str, Any]:
    """Crop a video/image clip, either freely via edge fractions (left/top/right/bottom in 0..1) or by preset
    aspect_ratio + center + zoom, with optional rotation_deg (automatically insets crop corners to avoid black
    triangles). Defaults (0, 0, 1, 1) remove the crop. The crop lives on the clip's media, so a clip sharing
    media with others gets its own copy first. For animated/keyframed crop reveals, use
    capcut_set_clip_mask(shape="rectangle") + capcut_add_mask_keyframes.
    The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id from capcut_list_segments (video track).
        left: Left edge kept, 0..1 (ignored when aspect_ratio is set and not "free").
        top: Top edge kept, 0..1.
        right: Right edge kept, 0..1 (must be > left).
        bottom: Bottom edge kept, 0..1 (must be > top).
        aspect_ratio: Optional target aspect ratio: "free", "original", "16:9", "9:16", "1:1", "4:3", "3:4", "4:5",
            "2.35:1", or any "W:H".
        center_x: Horizontal crop center 0..1 when aspect_ratio is set (default 0.5).
        center_y: Vertical crop center 0..1 when aspect_ratio is set (default 0.5).
        zoom: Crop zoom factor >= 1.0 when aspect_ratio is set (default 1.0).
        rotation_deg: Optional clip rotation in degrees; shrinks crop corners so corners stay filled.
    """
    return _edit(
        draft,
        lambda d: d.set_clip_crop(
            segment_id, left, top, right, bottom,
            aspect_ratio=aspect_ratio, center_x=center_x, center_y=center_y, zoom=zoom, rotation_deg=rotation_deg,
        ),
    )


@mcp.tool(name="capcut_freeze_frame", annotations=WRITE)
@_tracks(allow_new=True)
def capcut_freeze_frame(
    draft: str,
    at_s: float,
    duration_s: float = 3.0,
    segment_id: str | None = None,
    mode: str = "insert",
    track_index: int | str | None = None,
) -> dict[str, Any]:
    """Create a native CapCut Freeze frame PNG from a video clip at timeline time at_s and place it on the
    timeline. In mode="insert" (default), splits the video clip at at_s, shifts later clips on that track
    right by duration_s, and inserts the Freeze segment in the gap; in mode="overlay", places it on an
    overlay video track at at_s without shifting the main track. Copies transform/scale/rotation/crop so there
    is no visual jump. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        at_s: Timeline time in seconds of the frame to freeze.
        duration_s: Length of the Freeze frame segment in seconds (default 3.0).
        segment_id: Optional video segment id; omit to pick the video clip spanning at_s automatically.
        mode: "insert" (default, split & push track) or "overlay" (place on overlay track).
        track_index: Optional video track index, name, id, or "new" when mode="overlay".
    """
    return _edit(draft, lambda d: d.freeze_frame(at_s, duration_s, segment_id=segment_id, mode=mode, track_index=track_index))


@mcp.tool(name="capcut_set_clip_enhance", annotations=WRITE)
def capcut_set_clip_enhance(draft: str, segment_id: str, level: str | None = "UHD") -> dict[str, Any]:
    """Turn CapCut's Enhance quality (Video > Basic, Pro) on or off for a video clip. CapCut renders the enhanced
    video the next time the project is opened (slow: minutes for a few seconds of 4K). The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id from capcut_list_segments (video track).
        level: "HD", "UHD" (CapCut's default) or "AI HD"; None turns enhancement off.
    """
    return _edit(draft, lambda d: d.set_clip_enhance(segment_id, level))


@mcp.tool(name="capcut_add_adjustment_layer", annotations=WRITE)
@_tracks(allow_new=True)
def capcut_add_adjustment_layer(draft: str, start_s: float, duration_s: float, track_index: int | None = None) -> dict[str, Any]:
    """Add an Adjustment layer: colour changes on it apply to everything below it for its time range.
    Then grade it with the clip colour tools using the returned segment_id: capcut_set_clip_filter (LUT),
    capcut_set_clip_color, capcut_set_clip_hsl, capcut_set_clip_curves, capcut_set_clip_color_wheels,
    and capcut_set_clip_mask to limit it to an area. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        start_s: Start time on the timeline, seconds.
        duration_s: Length in seconds.
        track_index: (Index, track name or track id.) Adjustment track to use; omit to auto-pick.
    """
    return _edit(draft, lambda d: d.add_adjustment_layer(start_s, duration_s, track_index))


@mcp.tool(name="capcut_set_clip_stabilize", annotations=WRITE)
def capcut_set_clip_stabilize(draft: str, segment_id: str, level: str | None = "Recommended") -> dict[str, Any]:
    """Turn CapCut's Stabilize (Video > Basic, Pro) on or off for a video clip. CapCut analyses the shake the next
    time the project is opened. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id from capcut_list_segments (video track).
        level: "Recommended" (CapCut's default), "Minimum cut" (crops least) or "Most stable"; None turns it off.
    """
    return _edit(draft, lambda d: d.set_clip_stabilize(segment_id, level))


@mcp.tool(name="capcut_set_clip_noise_reduction", annotations=WRITE)
def capcut_set_clip_noise_reduction(draft: str, segment_id: str, level: str | None = "Weak") -> dict[str, Any]:
    """Turn CapCut's Reduce image noise (Video > Basic, Pro) on or off for a video clip. CapCut renders the denoised
    video the next time the project is opened. Works together with Enhance quality. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id from capcut_list_segments (video track).
        level: "Weak" (CapCut's default) or "Strong"; None turns it off.
    """
    return _edit(draft, lambda d: d.set_clip_noise_reduction(segment_id, level))


@mcp.tool(name="capcut_set_clip_optical_flow", annotations=WRITE)
def capcut_set_clip_optical_flow(draft: str, segment_id: str, fps: int | None = 30) -> dict[str, Any]:
    """Turn CapCut's Optical flow (Video > Basic, Pro) on or off for a video clip: AI frame interpolation up to a
    smoother frame rate. CapCut renders it the next time the project is opened. Works together with Enhance
    quality and Reduce image noise. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id from capcut_list_segments (video track).
        fps: Target frame rate (CapCut's default is 30); None turns it off.
    """
    return _edit(draft, lambda d: d.set_clip_optical_flow(segment_id, fps))


@mcp.tool(name="capcut_set_clip_speed", annotations=WRITE)
def capcut_set_clip_speed(
    draft: str,
    segment_id: str,
    speed: float | None = None,
    smooth: str | None = None,
    ripple: bool = True,
    change_pitch: bool = False,
    curve: str | list[list[float]] | None = None,
) -> dict[str, Any]:
    """Change a video or audio clip's speed (CapCut Speed > Normal). The clip gets longer when slower
    (0.5 = half speed, twice as long) and shorter when faster. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id from capcut_list_segments (video or audio track).
        speed: Constant speed 0.1..100, 1.0 = normal. Omit when using curve.
        curve: Speed > Curve instead of a constant speed: a preset name ("Montage", "Hero", "Bullet", "Jump cut",
            "Flash in", "Flash out") or your own points [[x, speed], ...] with x 0..1 through the clip
            (must start at 0 and end at 1) and speed 0.1..10, e.g. [[0, 1], [0.4, 1], [0.5, 5], [0.6, 1], [1, 1]].
        smooth: For slow motion on video: "optical_flow" (AI-generated in-between frames, Pro, rendered when the
            project is opened) or "frame_blending"; None for plain.
        ripple: Shift the later clips on the same track so nothing overlaps (like CapCut's main track).
            Clips on other tracks (text, audio, stickers) are not moved.
        change_pitch: CapCut's "Change audio pitch": let the voice/music go higher when faster and lower when
            slower. Off (default) keeps the original pitch.
    """
    return _edit(draft, lambda d: d.set_clip_speed(segment_id, speed, smooth, ripple, change_pitch, curve))


@mcp.tool(name="capcut_add_mask_keyframes", annotations=WRITE)
def capcut_add_mask_keyframes(
    draft: str,
    segment_id: str,
    keyframes: list[dict[str, Any]],
    easing: str = "linear",
    replace: bool = False,
) -> dict[str, Any]:
    """Animate the mask of a video/image clip, adjustment layer or single-mask Effect layer (add the mask first with
    capcut_set_clip_mask). Values use the same units as capcut_set_clip_mask. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip, adjustment or Effect segment id that already has a mask.
        keyframes: Points, each with time_s (seconds from the START OF THE SEGMENT) plus any of:
            x, y (mask centre, 0 = middle, 1 = edge, y up), width, height (fraction of the clip, or of the
            canvas on an adjustment layer), rotation (degrees), feather (0..100), round_corner (0..100).
            Example: circle reveal growing from small to full:
            [{"time_s": 0, "width": 0.1, "height": 0.1}, {"time_s": 2, "width": 1.5, "height": 1.5}]
        easing: "linear", "ease", "ease_out", "ease_in", "pop" or "bounce", for all or per keyframe, as in
            capcut_add_keyframes.
        replace: Remove the mask's existing keyframes first (other keyframes of the clip are kept).
    Brush masks cannot be keyframed. Replacing or removing the mask also removes its keyframes.
    """
    return _edit(draft, lambda d: d.add_mask_keyframes(segment_id, keyframes, easing, replace))


@mcp.tool(name="capcut_set_clip_hsl", annotations=WRITE)
def capcut_set_clip_hsl(draft: str, segment_id: str, colors: dict[str, dict[str, float]], reset: bool = False) -> dict[str, Any]:
    """HSL colour adjustment of a video/image clip (CapCut Adjust > HSL). Merges with existing HSL unless
    reset=true. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id from capcut_list_segments (video track).
        colors: Per-colour values in CapCut's slider units (-100..100), e.g.
            {"orange": {"saturation": 20, "lightness": 10}, "blue": {"hue": -15, "saturation": 30}}.
            Colours: red, orange, yellow, green, cyan, blue, purple, magenta. Keys: hue, saturation, lightness.
        reset: Clear all HSL on the clip first (pass colors={} to only clear).
    """
    return _edit(draft, lambda d: d.set_clip_hsl(segment_id, colors, reset))


@mcp.tool(name="capcut_set_clip_curves", annotations=WRITE)
def capcut_set_clip_curves(
    draft: str,
    segment_id: str,
    luma: list[list[float]] | None = None,
    red: list[list[float]] | None = None,
    green: list[list[float]] | None = None,
    blue: list[list[float]] | None = None,
    reset: bool = False,
) -> dict[str, Any]:
    """Colour curves of a video/image clip (CapCut Adjust > Curves). Each channel is a list of [x, y] points,
    both 0..1 (x = input level, y = output level); (0,0) and (1,1) are added if missing, and smooth handles
    are computed. Channels you don't pass stay as they are. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id from capcut_list_segments (video track).
        luma: Brightness curve, e.g. gentle S-curve [[0.25, 0.2], [0.75, 0.8]].
        red: Red channel curve.
        green: Green channel curve.
        blue: Blue channel curve, e.g. cooler shadows [[0.25, 0.3]].
        reset: Reset all channels to straight lines first.
    """
    channels = {k: v for k, v in (("luma", luma), ("red", red), ("green", green), ("blue", blue)) if v is not None}
    if not channels and not reset:
        return {"error": "Give at least one channel (luma, red, green, blue) or reset=true."}
    return _edit(draft, lambda d: d.set_clip_curves(segment_id, channels, reset))


@mcp.tool(name="capcut_split_segment", annotations=WRITE)
def capcut_split_segment(draft: str, segment_id: str, at_s: float) -> dict[str, Any]:
    """Split a segment in two at a timeline time, like CapCut's Split (Cmd+B). Works on clips, images, audio,
    text, stickers, effects, filters and adjustment layers. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    The cut snaps to the nearest frame. Each half gets its own copy of colour/LUT/mask/animation settings;
    keyframes are divided at the cut (an interpolated keyframe is added on both sides so nothing jumps);
    an in-animation and fade-in stay on the first half, out-animation and fade-out on the second; a transition
    after the clip moves to the second half.

    Args:
        draft: Draft name or id.
        segment_id: Segment id from capcut_list_segments.
        at_s: Timeline time in seconds (from the start of the project, not of the clip) to cut at.
    """
    return _edit(draft, lambda d: d.split_segment(segment_id, at_s))


@mcp.tool(name="capcut_ripple_cut", annotations=DESTRUCTIVE)
def capcut_ripple_cut(draft: str, ranges: list[list[float]], keep_running: list[str] | None = None,
                      audio_fade_s: float = 0.03, dry_run: bool = False) -> dict[str, Any]:
    """Cut time ranges out of the whole timeline and close the gap (ripple delete), e.g. a stumble in the voice-over
    found with capcut_find_stumbles. Every track follows, so texts, stickers, effects, music and SFX stay in sync.
    The draft must not be open in CapCut.

    Per segment, by where it sits against a range [start_s, end_s):
    - entirely after: moved earlier by the range length; entirely inside: deleted.
    - video / voice / SFX clips that cross the range: the part inside is cut out of the media (jump cut, done with
      Split, so colour, LUT, masks, denoise, loudness, voice effects, keyframes stay on both halves) and a short
      audio fade (audio_fade_s) is put on each side of the splice so it does not click.
    - texts, stickers, effects, filters, adjustment layers, photos and the background music (library music, or an
      audio clip under most of the video) run on through the cut: they are shortened, not spliced, so the music
      does not jump. Name more such segments in keep_running.
    Transitions whose two clips no longer meet are removed (reported). Several ranges are cut in one go (times are
    in the timeline before any cut). Pass dry_run=true to see what would happen without writing.

    Args:
        draft: Draft name or id.
        ranges: [[start_s, end_s], ...] timeline seconds to remove (snapped to frames).
        keep_running: Segment ids to shorten instead of splice (e.g. a long B-roll that should keep playing).
        audio_fade_s: Fade on each side of an audio splice (0 = none).
        dry_run: Report only; nothing is written.
    """
    try:
        rr = [(float(r[0]), float(r[1])) for r in ranges]
    except (TypeError, ValueError, IndexError):
        return {"error": "ranges must be a list of [start_s, end_s] pairs."}
    if any(b <= a for a, b in rr):
        return {"error": "Each range needs end_s > start_s."}
    fn = lambda d: d.ripple_cut(rr, keep_running, audio_fade_s)
    if dry_run and not _BATCH:
        try:
            d = cw.Draft(_resolve(draft))
            return {"dry_run": True, **fn(d), "written": False}
        except (DraftError, cw.WriteError) as e:
            return {"error": str(e)}
    return _edit(draft, fn)


@mcp.tool(name="capcut_update_segment", annotations=WRITE)
@_tracks(allow_new=True)
def capcut_update_segment(
    draft: str,
    segment_id: str,
    start_s: float | None = None,
    duration_s: float | None = None,
    source_start_s: float | None = None,
    track_index: int | None = None,
    volume: float | None = None,
    x: float | None = None,
    y: float | None = None,
    scale: float | None = None,
    rotation: float | None = None,
    alpha: float | None = None,
    flip_horizontal: bool | None = None,
    flip_vertical: bool | None = None,
    scale_x: float | None = None,
    scale_y: float | None = None,
    visible: bool | None = None,
) -> dict[str, Any]:
    """Move, trim or re-position an existing segment. Only the values you pass change. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Refuses to overlap another segment on the destination track (nothing is pushed aside). Transitions that
    stop sitting between two back-to-back clips are removed (reported in notes).

    Args:
        draft: Draft name or id.
        segment_id: Segment id from capcut_list_segments.
        start_s: New position on the timeline (seconds).
        duration_s: New length on the timeline (seconds), i.e. trim/extend the end. For a clip this also changes
            how much of the media is used (length x speed); it stops at the end of the media.
        source_start_s: Video/audio only: where in the media file the clip starts (trim the head). The timeline
            start stays put unless start_s is also given.
        track_index: (Index, track name, track id, or 'new'.) Move to another track of the same type (see capcut_get_draft for tracks).
        volume: 0..10, 1.0 = 100% (video/audio).
        x: Horizontal position, -1 left .. 1 right (video, text, sticker).
        y: Vertical position, -1 bottom .. 1 top.
        scale: 1.0 = fit.
        rotation: Degrees, clockwise.
        alpha: Opacity 0..1.
        flip_horizontal: Mirror left-right.
        flip_vertical: Flip upside down.
        scale_x: Horizontal scale only (turns CapCut's Uniform scale off); overrides scale for X.
        scale_y: Vertical scale only (turns Uniform scale off); overrides scale for Y.
        visible: True to enable/show the clip, False to disable/hide it (like CapCut's Disable clip).
    """
    return _edit(draft, lambda d: d.update_segment(
        segment_id, start_s, duration_s, source_start_s, track_index, volume, x, y, scale, rotation, alpha,
        flip_horizontal, flip_vertical, scale_x=scale_x, scale_y=scale_y, visible=visible))


@mcp.tool(name="capcut_set_audio_fade", annotations=WRITE)
def capcut_set_audio_fade(draft: str, segment_id: str, fade_in_s: float = 0.0, fade_out_s: float = 0.0) -> dict[str, Any]:
    """Fade the sound of an audio clip (or a video clip with sound) in and/or out (CapCut Audio > Fade in /
    Fade out). Both 0 removes the fade. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Audio or video clip id from capcut_list_segments.
        fade_in_s: Fade-in length in seconds (0 = none).
        fade_out_s: Fade-out length in seconds (0 = none). Fade in + out must fit in the clip.
    """
    return _edit(draft, lambda d: d.set_audio_fade(segment_id, fade_in_s, fade_out_s))


@mcp.tool(name="capcut_set_clip_blend", annotations=WRITE)
def capcut_set_clip_blend(draft: str, segment_id: str, mode: str | None = "Screen",
                          opacity: float | None = None) -> dict[str, Any]:
    """Set the blend mode of an overlay clip (CapCut Video > Basic > Blend). Not available on the main track.
    The modes ship with CapCut, so all of them work without downloading. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id on an overlay video track (not the main track).
        mode: Normal, Darken, Screen, Overlay, Multiply, Lighten, Hard light, Soft light, Linear burn, Color burn,
            Color dodge. None or "Normal" removes the blend.
        opacity: Optional Opacity slider 0..100 (the clip's opacity).
    """
    return _edit(draft, lambda d: d.set_clip_blend(segment_id, mode, opacity))


@mcp.tool(name="capcut_update_text", annotations=WRITE)
def capcut_update_text(
    draft: str,
    segment_id: str,
    text: str | None = None,
    font: str | None = None,
    font_size: float | None = None,
    color: str | None = None,
    stroke_color: str | None = None,
    stroke_width: float | None = None,
    align: str | None = None,
    bold: bool | None = None,
    italic: bool | None = None,
    underline: bool | None = None,
    letter_spacing: float | None = None,
    line_spacing: float | None = None,
    background: dict[str, Any] | bool | None = None,
    shadow: dict[str, Any] | bool | None = None,
    case: str | None = None,
    glow: dict[str, Any] | bool | None = None,
    vertical: bool | None = None,
    vertical_align: str | None = None,
    opacity: float | None = None,
    curve: float | bool | None = None,
    fit_width: float | None = None,
    fit_to: str = "text",
) -> dict[str, Any]:
    """Edit an existing text segment: wording, font, size, colours, stroke, background box, shadow, glow, case,
    vertical layout, opacity and curve.
    Only what you pass changes. Position/scale/rotation go through capcut_update_segment. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Text segment id from capcut_list_texts / capcut_list_segments.
        text: New wording. If the text had several styles (mixed colours), it becomes one style (the first).
        font: Font name (e.g. "Gilmer Heavy") or path to a .ttf/.otf.
        font_size: Same number as CapCut's Font size box.
        color: Text colour #RRGGBB.
        stroke_color: Stroke colour #RRGGBB; "" removes the stroke.
        stroke_width: Stroke width (same units as capcut_add_text; CapCut's Thickness slider shows it x 500,
            e.g. 0.08 = 40); 0 removes the stroke.
        align: left, center or right.
        bold: Bold on/off.
        italic: Italic on/off.
        underline: Underline on/off.
        letter_spacing: CapCut's Character spacing number.
        line_spacing: CapCut's Line spacing number.
        background: Background box. Dict with style (1 or 2: the two boxes in CapCut's Background section),
            color (#RRGGBB), opacity, round_corner, width, height, x_offset, y_offset (CapCut slider numbers,
            0..100); true = black box with defaults; false removes it.
        shadow: Drop shadow. Dict with color, opacity (0..100), blur (CapCut's Bluriness %, default 15),
            distance (default 5), angle (degrees, default -45); true = default shadow; false removes it.
        case: CapCut's Case buttons: "upper" (TT), "lower" (tt) or "title" (Tt). Rewrites the letters, as CapCut
            does; per-word colours are kept.
        glow: Text > Glow. Dict with color (#RRGGBB), intensity (1..100, default 30), range (1..100, default 20),
            x_offset / y_offset (-50..50, 0 = centred); true = default glow (black, as CapCut starts it);
            false removes it. Pro feature in CapCut.
        vertical: True for vertical text (letters stacked top to bottom), False for normal horizontal text.
        vertical_align: With vertical text: top, center or bottom (the three vertical alignment buttons).
        opacity: Blend > Opacity, 0..100 (100 = solid). Note: CapCut 9.8 may show 50% the first time you click a
            text after opening a project (also for its own texts); click another clip and back to see the real value.
        curve: Curve > Strength in degrees (CapCut starts at 72; + bends the line up like an arch, - down);
            true = 72; false or 0 turns Curve off.
        fit_width: Pick the font size so the text is this many canvas px wide on screen (after the segment's
            scale and any other change in this call, e.g. new wording). Uses the measured CapCut text model
            (error < 1% on 9:16, 1:1, 4:5, 16:9, 4K). Mixed sizes keep their proportions. Stroke / shadow /
            background are not counted (a stroke adds about its thickness on each side).
        fit_to: "text" = width of the visible letters (default); "box" = CapCut's text box (the frame the
            align buttons snap, a little wider than the letters).
    """
    return _edit(draft, lambda d: d.update_text(segment_id, text, font, font_size, color, stroke_color, stroke_width,
                                                align, bold, italic, underline, letter_spacing, line_spacing,
                                                background, shadow, case, glow, vertical, vertical_align,
                                                opacity, curve, fit_width, fit_to))


@mcp.tool(name="capcut_measure_text", annotations=READ_ONLY)
@_tracks
def capcut_measure_text(
    draft: str,
    segment_id: str | None = None,
    segment_ids: list[str] | None = None,
    track_index: int | None = None,
) -> dict[str, Any]:
    """How big each text really is on the canvas, without opening CapCut: CapCut's text box (size and rect,
    the frame the align buttons snap) and the width of the visible letters, in canvas px (origin top-left,
    y down). Use it to lay out lower-thirds, callout labels and bands before writing, or to check overlaps.
    Model measured on CapCut 9.8 renders (20/11/2026): error < 1% on 9:16, 1:1, 4:5, 16:9 and 4K canvases;
    CapCut draws text larger on wider canvases (size x canvas width / 1080). Stroke / shadow / background
    are not included. Horizontal text only. Omit all ids to measure every text in the draft.

    Args:
        draft: Draft name or id.
        segment_id: Text segment id. Or use segment_ids / track_index.
        segment_ids: Several text segments.
        track_index: (Index, track name or track id.) Every text segment on this text track.
    """
    try:
        folder = _resolve(draft)
        d = cw.Draft(folder)
        ids = list(segment_ids or []) + ([segment_id] if segment_id else [])
        if track_index is not None:
            if not 0 <= track_index < len(d.tracks) or d.tracks[track_index]["type"] != "text":
                raise cw.WriteError(f"Track {track_index} is not a text track.")
            ids += [x["id"] for x in d.tracks[track_index]["segments"]]
        if not ids:
            ids = [x["id"] for t in d.tracks if t["type"] == "text" for x in t["segments"]]
        out = []
        for i in dict.fromkeys(ids):
            try:
                out.append(d.measure_text(i))
            except cw.WriteError as e:
                out.append({"segment_id": i, "error": str(e)})
        return {"draft": folder.name, "texts": out}
    except (DraftError, cw.WriteError, OSError, ValueError) as e:
        return {"error": str(e)}


@mcp.tool(name="capcut_extract_style", annotations=WRITE)
def capcut_extract_style(draft: str, name: str, overwrite: bool = False) -> dict[str, Any]:
    """Learn a house style from a finished draft and save it as a named style profile, to build new videos the
    same way (capcut_apply_style). Reads the draft only. It collects:
    text looks grouped by font / fill / stroke / background (with size range, typical position, the entrance /
    exit animations used and the sound effect that starts with each text), the clip grade (LUT + Adjust values
    used on most video clips), the music bed (library track, volume, fades), full-length image overlays (logo
    frame), the end card (last image on the main track, scale, canvas colour), whooshes placed just before cuts,
    and the transitions used. Saved to templates/styles/<name>.json (readable, editable).

    Args:
        draft: Reference draft (name or id), e.g. "H50_Tinhnang".
        name: Style name, e.g. "TikTok Vietmap".
        overwrite: Replace a saved style with this name.
    """
    try:
        d = cw.Draft(_resolve(draft))
        p = cstyle.extract(d, name)
        f = cstyle.save(p, overwrite)
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}
    return {"saved": str(f), "style": cstyle.summary(p)}


@mcp.tool(name="capcut_list_styles", annotations=READ_ONLY)
def capcut_list_styles(name: str | None = None) -> dict[str, Any]:
    """List saved style profiles (capcut_extract_style), or show one in detail (text styles with their ids,
    grade, music, overlays, end card, cut sound effects, transitions).

    Args:
        name: Show this style in detail; omit to list all.
    """
    try:
        if name:
            return cstyle.summary(cstyle.load(name))
        return {"styles": cstyle.list_styles()}
    except cw.WriteError as e:
        return {"error": str(e)}


@mcp.tool(name="capcut_apply_style", annotations=WRITE)
def capcut_apply_style(
    draft: str,
    style: str,
    parts: list[str] | None = None,
    segment_ids: list[str] | None = None,
    text_style: str | None = None,
    keep_size: bool = True,
    sfx: str = "cycle",
    overwrite_color: bool = False,
) -> dict[str, Any]:
    """Give a draft a saved house style (capcut_extract_style) in one write. Build the cut and add the texts
    first (any font / colour), then apply the style. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    parts (default texts, color, music, overlays):
      texts: each text (or segment_ids) gets the look of text_style (font, fill, stroke, shadow, background,
        spacing; size kept unless keep_size=false; position kept), the reference's entrance animations (cycled so
        texts do not all move alike) and a sound effect at its start (sfx: "cycle" through the reference's
        sounds, "same" = the most used one, "none").
      color: LUT + Adjust on every real video clip (images skipped; clips that already have a grade are skipped
        unless overwrite_color=true).
      music: the music bed over the whole video, same volume and fades (skipped if a long audio bed exists).
      overlays: full-length images such as the logo frame, on a track above everything.
      end_card: the end-card image after the last clip of the main track, same scale and canvas colour.
      transitions: the reference's transitions on main-track cuts that have none (cycled).
      cut_sfx: the cut whoosh at every main-track cut, same offset before the cut.

    Args:
        draft: Draft to style.
        style: Saved style name (capcut_list_styles).
        parts: Which parts to apply (see above).
        segment_ids: Texts to restyle; omit for every text in the draft. Call again with another text_style for
            texts that should look different (e.g. t2 = white text with navy stroke).
        text_style: Text style id from the profile ("t1", "t2" ...); default the most used one.
        keep_size: Keep each text's own font size (the reference sizes vary per text for emphasis).
        sfx: "cycle", "same" or "none" (sound effect at each text's start).
        overwrite_color: Also re-grade clips that already have a LUT / Adjust.
    """
    def run(d: cw.Draft) -> dict[str, Any]:
        p = cstyle.load(style)
        return {"style": p["name"], "applied": cstyle.apply(d, p, list(parts or cstyle.DEFAULT_PARTS), segment_ids,
                                                           text_style, keep_size, sfx, overwrite_color)}

    return _edit(draft, run)


@mcp.tool(name="capcut_transcribe_folder", annotations=READ_ONLY)
def capcut_transcribe_folder(folder: str, recursive: bool = False, model: str = "large-v3-turbo",
                             language: str = "vi", max_minutes: float = 15.0,
                             glossary: dict[str, str] | None = None) -> dict[str, Any]:
    """Transcribe every clip with sound in a source folder on this Mac (mlx-whisper, nothing uploaded), with word
    timings, and cache the result: later calls (and capcut_find_takes / capcut_find_words) reuse it instantly
    until a file changes. Use it to read what was said in each clip before choosing takes by meaning.
    Speed on this Mac: 37 4K clips in ~100 s with large-v3-turbo. Clips with no speech (Whisper's stock phrases
    such as "Cảm ơn các bạn đã theo dõi" are detected) are marked no_speech. Stops after max_minutes and
    reports what is left; call again to continue.

    Args:
        folder: Folder of clips (or one file).
        recursive: Include sub-folders.
        model: "large-v3-turbo" (best for Vietnamese, cached), "small", "medium", "large-v3".
        language: Spoken language code, or "auto".
        max_minutes: Time budget for this call.
        glossary: Words to put right in the answer, {"heard": "right"}, e.g. {"cấp kết": "CapCut"} (whole words, case
            ignored, accents matter). The cached transcript stays as heard.
    """
    try:
        terms = Glossary(glossary)
        files = ctake.media_files(folder, recursive)
        if not files:
            return {"error": f"No video / audio files in {folder}."}
        r = ctake.transcribe(files, model, language, max_minutes * 60)
    except (cw.WriteError, OSError, subprocess.SubprocessError) as e:
        return {"error": str(e)}
    out = []
    for f in files:
        tr = r["transcripts"].get(str(f))
        if tr is None:
            out.append({"name": f.name, "pending": True})
            continue
        w = tr.get("words") or []
        out.append({"name": f.name, "speech": bool(w), "text": terms.text(tr.get("text") or "")[:600],
                    "speech_s": [w[0]["s"], w[-1]["e"]] if w else None,
                    **({"no_audio": True} if tr.get("no_audio") else {})})
    return {"folder": folder, "files": len(files), "transcribed_now": r["transcribed_now"], "seconds": r["seconds"],
            "remaining": len(r["remaining"]), "model": r["model"], "clips": out, **terms.report()}


@mcp.tool(name="capcut_find_takes", annotations=READ_ONLY)
def capcut_find_takes(folder: str, script: str | list[str], recursive: bool = False, model: str = "large-v3-turbo",
                      language: str = "vi", top: int = 3, min_score: float = 0.45,
                      max_minutes: float = 15.0) -> dict[str, Any]:
    """Match a script against the source clips: for each script line, the clip and the exact cut (start / end in
    the source, on word boundaries with a little air, never into a neighbouring word) of the best take, plus
    other takes, ranked by closeness to the script, fluency (repeats, fillers, long pauses) and, on a tie, the
    later take. Lines the presenter said in other words are matched part by part (split at commas / colons).
    Also lists script lines not found and clips that match no line (other scripts, slates, B-roll).
    Transcribes uncached clips first (see capcut_transcribe_folder). Feed start_s as source_start_s and
    duration_s to capcut_add_video. Reads only; nothing is changed.

    Tested 20/11/2026 on the H50 EV TikTok shoot (37 clips, two scripts): picked the same takes as the hand edit
    (C7402 for the VO line, C7404 for the CTA, C7384 for the car list).

    Args:
        folder: Folder of source clips (or one file).
        script: The script: a list of lines, or one text (split into sentences).
        recursive: Include sub-folders.
        model: Whisper model (see capcut_transcribe_folder).
        language: Spoken language code.
        top: Takes to report per line (best + alternatives).
        min_score: Lowest match (0..1, accents ignored) to count as a take.
        max_minutes: Time budget for transcribing new clips.
    """
    try:
        files = ctake.media_files(folder, recursive)
        r = ctake.transcribe(files, model, language, max_minutes * 60)
        if r["remaining"]:
            return {"error": f"{len(r['remaining'])} clips are not transcribed yet (time budget); call again.",
                    "transcribed_now": r["transcribed_now"]}
        lines = ctake.split_script(script)
        if not lines:
            return {"error": "The script is empty."}
        res = ctake.find_takes(lines, r["transcripts"], min_score, max(1, int(top)))
    except (cw.WriteError, OSError, subprocess.SubprocessError) as e:
        return {"error": str(e)}

    def slim(t: dict[str, Any] | None) -> dict[str, Any] | None:
        if not t:
            return None
        return {k: t[k] for k in ("name", "file", "start_s", "end_s", "duration_s", "match", "fluency", "said", "notes")}

    for l in res["lines"]:
        l["best"] = slim(l["best"])
        l["other_takes"] = [slim(t) for t in l["other_takes"]]
        for p in l.get("parts", []):
            p["best"] = slim(p["best"])
            p["other_takes"] = [slim(t) for t in p["other_takes"]]
    return {"folder": folder, "lines": res["lines"], "missing_lines": res["missing_lines"],
            "unmatched_files": res["unmatched_files"], "model": r["model"]}


@mcp.tool(name="capcut_find_words", annotations=READ_ONLY)
def capcut_find_words(draft: str, phrase: str, model: str = "large-v3-turbo", language: str = "vi",
                      min_score: float = 0.6, max_minutes: float = 10.0) -> dict[str, Any]:
    """When is a word or phrase spoken on the draft's timeline? Returns timeline times (start / end, and each
    word) for every place it is said in the draft's clips with sound (muted clips skipped), best match first.
    Use it to start a text exactly when the presenter says it (e.g. "hơn 10 lần"). Uses the cached
    transcripts of the source files (transcribes missing ones first). Reads only.

    Args:
        draft: Draft name or id.
        phrase: Words to find (accents and punctuation ignored, fuzzy).
        model: Whisper model (same as used for capcut_find_takes, so the cache is reused).
        language: Spoken language code.
        min_score: Lowest match (0..1).
        max_minutes: Time budget for transcribing.
    """
    try:
        d = cw.Draft(_resolve(draft))
        clips = ctake.timeline_clips(d)
        if not clips:
            return {"error": "No clips with sound in this draft."}
        files = list(dict.fromkeys(Path(c["path"]) for c in clips if Path(c["path"]).is_file()))
        r = ctake.transcribe(files, model, language, max_minutes * 60)
        hits = ctake.find_words(phrase, clips, r["transcripts"], min_score)
    except (DraftError, cw.WriteError, OSError, subprocess.SubprocessError) as e:
        return {"error": str(e)}
    return {"phrase": phrase, "hits": hits[:20], "count": len(hits)}


def _words_scope(draft: str | None, file: str | None, model: str, language: str, max_minutes: float,
                 start_s: float | None, end_s: float | None) -> dict[str, Any]:
    """Clips (with sound) to read, each with its cached transcript: timeline clips of a draft, or one file."""
    if bool(draft) == bool(file):
        raise cw.WriteError("Pass either draft or file.")
    if file:
        f = Path(file).expanduser()
        if not f.is_file():
            raise cw.WriteError(f"No such file: {file}")
        r = ctake.transcribe([f], model, language, max_minutes * 60)
        tr = r["transcripts"].get(str(f)) or {}
        words = tr.get("words") or []
        lo = start_s if start_s is not None else 0.0
        hi = end_s if end_s is not None else (words[-1]["e"] + 1 if words else 0.0)
        return {"model": r["model"], "clips": [{"path": str(f), "src_lo": lo, "src_hi": hi, "words": words,
                                                "tl": None}]}
    d = cw.Draft(_resolve(draft))
    # library music / SFX live in CapCut's cache: no speech to read, skip them
    clips = [c for c in ctake.timeline_clips(d) if "/User Data/Cache/" not in c["path"]]
    if not clips:
        raise cw.WriteError("No clips with sound in this draft.")
    files = list(dict.fromkeys(Path(c["path"]) for c in clips if Path(c["path"]).is_file()))
    r = ctake.transcribe(files, model, language, max_minutes * 60)
    if r["remaining"]:
        raise cw.WriteError(f"{len(r['remaining'])} files are not transcribed yet (time budget); call again.")
    out = []
    for c in sorted(clips, key=lambda c: (c["start"], c["track"])):
        a, b = c["start"], c["start"] + c["dur"]
        if (start_s is not None and b <= start_s) or (end_s is not None and a >= end_s):
            continue
        tr = r["transcripts"].get(c["path"]) or {}
        lo = c["src"] + (max(a, start_s) - a) * c["speed"] if start_s is not None else c["src"]
        hi = c["src"] + (min(b, end_s) - a) * c["speed"] if end_s is not None else c["src"] + c["dur"] * c["speed"]
        out.append({"path": c["path"], "src_lo": lo, "src_hi": hi, "words": tr.get("words") or [], "tl": c})
    return {"model": r["model"], "clips": out}


@mcp.tool(name="capcut_transcript_words", annotations=READ_ONLY)
def capcut_transcript_words(draft: str | None = None, file: str | None = None, start_s: float | None = None,
                            end_s: float | None = None, model: str = "large-v3-turbo", language: str = "vi",
                            max_minutes: float = 10.0, glossary: dict[str, str] | None = None) -> dict[str, Any]:
    """Every spoken word with its start / end time: on a draft's timeline (timeline seconds, per clip with sound,
    muted clips skipped) or in one source file (source seconds). Use it to place cuts, texts or SFX on a word, or
    to read a stretch of voice-over closely. Words Whisper was unsure of end in "?"; pauses of 0.3 s or more are
    shown as "| 0.45s |". Uses the transcript cache (transcribes missing files first). Reads only.

    Args:
        draft: Draft name or id (timeline times). Give draft or file.
        file: A source video / audio file (source times).
        start_s: Only from this time (timeline for a draft, source for a file).
        end_s: Only up to this time.
        model: Whisper model (same cache as capcut_find_takes).
        language: Spoken language code.
        max_minutes: Time budget for transcribing.
        glossary: Words to put right in the answer, {"heard": "right"} (see capcut_transcribe_folder).
    """
    try:
        terms = Glossary(glossary)
        sc = _words_scope(draft, file, model, language, max_minutes, start_s, end_s)
    except (DraftError, cw.WriteError, OSError, subprocess.SubprocessError) as e:
        return {"error": str(e)}
    res = []
    for c in sc["clips"]:
        ws = [w for w in c["words"] if c["src_lo"] <= (w["s"] + w["e"]) / 2 <= c["src_hi"]]
        ws = terms.words(ws, "w", "s", "e")
        if not ws:
            continue
        t = c["tl"]
        conv = (lambda x: round(t["start"] + (x - t["src"]) / t["speed"], 2)) if t else (lambda x: round(x, 2))
        parts, line = [], []
        for i, w in enumerate(ws):
            if i and w["s"] - ws[i - 1]["e"] >= 0.3:
                line.append(f"| {w['s'] - ws[i - 1]['e']:.2f}s |")
            line.append(w["w"].strip() + ("?" if w.get("p", 1) < 0.5 else ""))
            parts.append([w["w"].strip(), conv(w["s"]), conv(w["e"])])
        item = {"file": Path(c["path"]).name, "text": " ".join(line), "words": parts}
        if t:
            item.update(segment_id=t["segment_id"], track=t["track"],
                        timeline_s=[round(t["start"], 2), round(t["start"] + t["dur"], 2)])
        else:
            item["source_s"] = [round(c["src_lo"], 2), round(c["src_hi"], 2)]
        res.append(item)
    return {"clips": res, "times": "source" if file else "timeline", "words_are": "[word, start_s, end_s]",
            "model": sc["model"], **terms.report()}


@mcp.tool(name="capcut_find_stumbles", annotations=READ_ONLY)
def capcut_find_stumbles(draft: str | None = None, file: str | None = None, start_s: float | None = None,
                         end_s: float | None = None, deep: bool = True, model: str = "large-v3-turbo",
                         language: str = "vi", max_minutes: float = 10.0) -> dict[str, Any]:
    """Find stumbles in the voice: a phrase started and said again ("Thao tác… Thao tác đơn giản"), repeated words,
    fillers (ờ, ừm…). For each: what was said, the words to remove and the cut that keeps the second (fluent)
    attempt, placed in the pause before each attempt. With a draft the cuts are also given in timeline time, and
    ripple_ranges is ready for capcut_ripple_cut (high / medium confidence only).

    Whisper over a whole file often merges a restart into one long syllable, so suspects (a syllable held over
    0.7 s, unsure words, long pauses) are listened to again in short windows (deep=true, about 2-5 s each).
    Suspects that still show no repeat are listed as "hesitation" (low confidence): check them by ear or with
    capcut_transcript_words. Tested on SpeedMap M2 VO (C6654): found the restart the hand edit removed
    (32.10-33.81 s vs 32.12-33.84 s by hand). Reads only.

    Args:
        draft: Draft name or id (scan the clips on its timeline). Give draft or file.
        file: One source file instead.
        start_s / end_s: Limit the scan (timeline time for a draft, source time for a file).
        deep: Re-listen to suspects (slower, finds merged restarts).
        model: Whisper model.
        language: Spoken language code.
        max_minutes: Time budget for transcribing.
    """
    import capcut_stumbles as cst
    try:
        sc = _words_scope(draft, file, model, language, max_minutes, start_s, end_s)
    except (DraftError, cw.WriteError, OSError, subprocess.SubprocessError) as e:
        return {"error": str(e)}
    out, ranges, seen = [], [], set()
    for c in sc["clips"]:
        key = (c["path"], round(c["src_lo"], 2), round(c["src_hi"], 2))
        if key in seen or not c["words"]:
            continue
        seen.add(key)
        try:
            hits = cst.scan(c["path"], c["words"], c["src_lo"], c["src_hi"], sc["model"], language, deep)
        except (OSError, subprocess.SubprocessError) as e:
            return {"error": f"{Path(c['path']).name}: {e}"}
        t = c["tl"]
        for h in hits:
            h["file"] = Path(c["path"]).name
            if t:
                conv = lambda x: round(t["start"] + (x - t["src"]) / t["speed"], 3)
                h["segment_id"] = t["segment_id"]
                if "source_cut_s" in h:
                    h["timeline_cut_s"] = [conv(x) for x in h["source_cut_s"]]
                    if h["confidence"] in ("high", "medium"):
                        ranges.append(h["timeline_cut_s"])
                else:
                    h["at_timeline_s"] = [conv(x) for x in h["at_source_s"]]
            elif "source_cut_s" in h and h["confidence"] in ("high", "medium"):
                ranges.append(h["source_cut_s"])
            out.append(h)
    res: dict[str, Any] = {"stumbles": out, "count": len([h for h in out if h["kind"] != "hesitation"]),
                           "hesitations": len([h for h in out if h["kind"] == "hesitation"])}
    if draft:
        res["ripple_ranges"] = sorted(ranges)
        res["next"] = ("Check each cut (capcut_transcript_words around it), then capcut_ripple_cut(ranges=...). "
                       "Several clips at the same time (presenter + VO) are listed once each.")
    else:
        res["source_cut_ranges"] = sorted(ranges)
    return res


@mcp.tool(name="capcut_align_text", annotations=WRITE)
@_tracks
def capcut_align_text(
    draft: str,
    horizontal: str | None = None,
    vertical: str | None = None,
    margin: float = 0.0,
    segment_id: str | None = None,
    segment_ids: list[str] | None = None,
    track_index: int | None = None,
) -> dict[str, Any]:
    """Snap text to the canvas edges or centre, like the six align buttons under Text > Transform (left /
    centre / right, top / middle / bottom). Measures the text box from the font files (CapCut 9.8 model, any canvas
    size: error < 1%; letter spacing included). Unrotated, horizontal text
    only. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        horizontal: "left", "center" or "right"; None keeps x.
        vertical: "top", "center" or "bottom"; None keeps y.
        margin: Gap from the edge in canvas pixels (0 = flush, as CapCut's buttons); ignored for "center".
        segment_id: Text segment id. Or use segment_ids / track_index.
        segment_ids: Several text segments.
        track_index: (Index, track name or track id.) Every text segment on this text track.
    """
    if horizontal is None and vertical is None:
        return {"error": "Give horizontal and/or vertical."}

    def run(d: cw.Draft) -> dict[str, Any]:
        ids = list(segment_ids or []) + ([segment_id] if segment_id else [])
        if track_index is not None:
            if not 0 <= track_index < len(d.tracks) or d.tracks[track_index]["type"] != "text":
                raise cw.WriteError(f"Track {track_index} is not a text track.")
            ids += [x["id"] for x in d.tracks[track_index]["segments"]]
        ids = list(dict.fromkeys(ids))
        if not ids:
            raise cw.WriteError("Give segment_id, segment_ids or track_index.")
        res = [d.align_text(i, horizontal, vertical, margin) for i in ids]
        return res[0] if len(res) == 1 else {"segments": len(res), "results": res}

    return _edit(draft, run)


@mcp.tool(name="capcut_style_text_range", annotations=WRITE)
def capcut_style_text_range(draft: str, segment_id: str, ranges: list[dict[str, Any]]) -> dict[str, Any]:
    """Give part of a text its own look (rich text), e.g. "Camera 4K" with "4K" in yellow and bigger.
    The rest of the text keeps its look. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Text segment id from capcut_list_texts.
        ranges: List of parts to restyle. Each picks the part by match (the exact characters, first occurrence;
            add nth=2 for the second one, or all=true for every one) or by start/end character positions, and
            sets any of: color (#RRGGBB), font_size, font, bold, italic, underline, stroke_color, stroke_width
            ("" / 0 removes the stroke on that part). Example:
            [{"match": "4K", "color": "#FFD400", "font_size": 14, "bold": true}, {"match": "Vietmap", "color": "#1A73E8"}]
    """
    if not ranges:
        return {"error": "Give at least one range."}
    return _edit(draft, lambda d: d.style_text_ranges(segment_id, ranges))


@mcp.tool(name="capcut_set_clip_canvas", annotations=WRITE)
def capcut_set_clip_canvas(
    draft: str,
    segment_id: str | None = None,
    mode: str | None = "blur",
    color: str | None = None,
    blur: int | None = 2,
    image: str | None = None,
    all_clips: bool = False,
) -> dict[str, Any]:
    """Background behind a main-track clip that doesn't fill the frame (CapCut Video > Basic > Background /
    Canvas), e.g. a 16:9 clip in a 9:16 project. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        segment_id: Clip id on the main video track. Omit with all_clips=true.
        mode: "blur" (blurred copy of the clip), "color", "image", or None for no background (black).
        color: For mode="color": #RRGGBB or #RRGGBBAA.
        blur: For mode="blur": CapCut's level 1 (light) .. 4 (strongest).
        image: For mode="image": path to a picture.
        all_clips: Apply to every clip on the main track (CapCut's "Apply to all").
    """
    return _edit(draft, lambda d: d.set_clip_canvas(segment_id, mode, color, blur, image, all_clips))


@mcp.tool(name="capcut_delete_segment", annotations=DESTRUCTIVE)
def capcut_delete_segment(draft: str, segment_id: str) -> dict[str, Any]:
    """Remove one clip/text/audio segment (ids come from capcut_list_segments). A backup is kept.

    Args:
        draft: Draft name or id.
        segment_id: The segment's id.
    """
    return _edit(draft, lambda d: d.delete_segment(segment_id))


@mcp.tool(name="capcut_restore_backup", annotations=DESTRUCTIVE)
def capcut_restore_backup(draft: str, backup_name: str | None = None, list_only: bool = False) -> dict[str, Any]:
    """List or restore the backups this server made before each edit. The draft must not be open in CapCut (CapCut itself may stay open on another project).

    Args:
        draft: Draft name or id.
        backup_name: Backup file to restore; omit to restore the newest one (undo the last edit).
        list_only: Just list backups, change nothing.
    """
    try:
        folder = _resolve(draft)
        if list_only:
            return {"draft": folder.name, "backups": cw.list_backups(folder.name)}
        restored = cw.restore_backup(folder, backup_name)
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}
    return {"draft": folder.name, "restored": restored}


# ---------------------------------------------------------------- CapCut UI (scroll / look)

def _ui_payload(info: dict[str, Any], shot: tuple[Path, dict[str, Any]] | None) -> Any:
    if shot is None:
        return info
    path, meta = shot
    info["screenshot"] = meta
    return [json.dumps(info, ensure_ascii=False, default=str), Image(path=path)]


def _open_in_editor(folder: Path, switch: bool, auto_relink: bool = False,
                    dismiss_popups: bool = True, timeline: str | None = None) -> dict[str, Any]:
    timer = Timings()
    tl_meta: dict[str, Any] | None = None
    if timeline is not None and str(timeline).strip():
        _, tl_meta = ctim.resolve_timeline_info(folder, timeline)
    cur_tl_id, _ = ctim.active_timeline_id(folder)
    need_tl_switch = bool(tl_meta and tl_meta.get("id") and tl_meta["id"] != cur_tl_id)

    cur = cui.open_project_folder() if cui.capcut_pids() else None
    if cur and Path(cur) == folder:
        if need_tl_switch:
            if not switch:
                raise cui.UIError(
                    f"Project '{folder.name}' is open on another timeline. Pass switch=true to save, "
                    f"close CapCut, and switch to '{tl_meta['name']}'."
                )
            cui.quit_capcut()
        else:
            out: dict[str, Any] = {"opened": _meta_name(folder) or folder.name, "already_open": True}
            if tl_meta:
                out["timeline"] = tl_meta["name"]
            pop = cui.recover_popups("resume editor", automatic=dismiss_popups)
            if pop:
                out["dismissed_popups"] = pop
            timer.lap("already_open_s")
            out["timings"] = timer.report()
            return out
    elif cur and not switch:
        raise cui.UIError(f"CapCut has another project open ('{Path(cur).name}'). Pass switch=true to quit it "
                          "(CapCut saves it) and open this one.")
    elif cur:
        cui.quit_capcut()
    if cui.capcut_pids() and cui.in_editor():
        raise cui.UIError("CapCut is in an editor window that is not a saved project; close it first.")

    if need_tl_switch:
        try:
            with clock.draft_lock(folder).hold(f"switch_timeline on {folder.name}", 20):
                ctim.switch_timeline(folder, str(timeline))
                clock.note_write(folder, "switch_timeline")
        except (cw.WriteError, clock.LockBusy) as e:
            raise cui.UIError(str(e)) from e

    timer.lap("resolve_and_switch_s")
    relink_summary: dict[str, Any] | None = None
    if auto_relink and cw.count_missing_media(folder, all_timelines=True) > 0:
        try:
            with clock.draft_lock(folder).hold(f"auto_relink on {folder.name}", 20):
                d = cw.Draft(folder)
                rr = d.relink_media(auto=True, dry_run=False, all_timelines=True)
                if rr.get("relinked"):
                    d.save()
                    clock.note_write(folder, "auto_relink")
                relink_summary = {
                    "relinked": len(rr.get("relinked") or []),
                    "still_missing": len(rr.get("still_missing") or []),
                    "files": rr.get("relinked") or [],
                }
        except (cw.WriteError, clock.LockBusy, OSError):
            pass

    timer.lap("media_check_s")
    dismissed: list[str] = []
    shown = _meta_name(folder) or folder.name
    if not cui.capcut_pids():
        lres = cui.launch_capcut(dismiss_popups_on_launch=dismiss_popups, project_name=shown)
        dismissed.extend(lres.get("dismissed_popups") or [])
        tile = lres.get("project_tile")
    else:
        dismissed.extend(cui.recover_popups("find project", automatic=dismiss_popups, max_rounds=3))
        tile = None
    timer.lap("home_ready_s")
    if tile is None:
        tile = cui._tile(shown)
    if tile is None:
        newly_dismissed = cui.recover_popups("find project", automatic=dismiss_popups, max_rounds=3)
        if newly_dismissed:
            dismissed.extend(newly_dismissed)
            tile = cui._tile(shown)
    if tile is None:  # not visible on the home screen: make it the newest project
        cui.quit_capcut()
        cw.bump_draft(folder)
        lres = cui.launch_capcut(dismiss_popups_on_launch=dismiss_popups, project_name=shown)
        dismissed.extend(lres.get("dismissed_popups") or [])
        tile = lres.get("project_tile")
    timer.lap("find_tile_s")
    res = cui.click_project_tile(shown, tile=tile, dismiss_popups_on_open=dismiss_popups)
    dismissed.extend(res.get("dismissed_popups") or [])
    timer.lap("enter_editor_s")
    opened = cui.open_project_folder()
    if not opened or Path(opened) != folder:
        raise cui.UIError(f"CapCut opened '{Path(opened).name if opened else '?'}' instead of '{folder.name}'.")
    out = {"opened": shown, "seconds": res["seconds"]}
    if tl_meta:
        out["timeline"] = tl_meta["name"]
    timer.lap("verify_s")
    out["timings"] = timer.report()
    if relink_summary:
        out["auto_relink"] = relink_summary
    if dismissed:
        out["dismissed_popups"] = list(dict.fromkeys(dismissed))
    return out


@mcp.tool(name="capcut_open_project", annotations=WRITE)
@_ui_locked
def capcut_open_project(draft: str, switch: bool = False, auto_relink: bool = True,
                        dismiss_popups: bool = True, timeline: str | None = None) -> dict[str, Any]:
    """Open a project in CapCut's editor (starts CapCut if needed), to look at it or before
    capcut_preview_frame. Optionally switch to a specific timeline tab first (timeline="..."). By default
    automatically relinks any moved missing source files before opening (auto_relink=True) and dismisses
    blocking 'Link media' / 'Version update' popups after opening (dismiss_popups=True). Needs CapCutHelper's
    Accessibility permission (see capcut_ui_status) and an unlocked screen; CapCut comes to the front for
    the click.

    Args:
        draft: Draft name or id.
        switch: If another project (or another timeline when switching tabs) is open, quit CapCut (it saves that
            project) and open this one. Without it, the call refuses so an open project the user is working on is
            never closed by surprise.
        auto_relink: Automatically relink missing source files (via sibling folders / Spotlight) before opening.
        dismiss_popups: Automatically dismiss blocking 'Link media' / 'Version update' popups after opening.
        timeline: Optional timeline tab name or id to switch to before opening.
    """
    try:
        return _open_in_editor(
            _resolve(draft), switch, auto_relink=auto_relink, dismiss_popups=dismiss_popups, timeline=timeline
        )
    except (DraftError, cui.UIError, cw.WriteError) as e:
        return cui.error_result(e)


@mcp.tool(name="capcut_preview_frame", annotations=READ_ONLY)
@_ui_locked
def capcut_preview_frame(time_s: float = 0.0, draft: str | None = None, switch: bool = False,
                         max_size: int = 1200, crop: bool = True,
                         auto_relink: bool = False, dismiss_popups: bool = True,
                         timeline: str | None = None) -> Any:
    """See what the project looks like at a moment: moves CapCut's playhead to time_s (exact frame, any project
    length) and returns a screenshot of the player. Use it to check edits made with the other tools (open the
    project first, or pass draft). CapCut renders it, so effects, text styles and transitions look as in the
    final video. To check several moments at once use capcut_preview_grid.

    Args:
        time_s: Timeline time in seconds.
        draft: Project to open first (if it is not the one open). Omit to use the open project.
        switch: With draft/timeline: allow closing another open project/tab (CapCut saves it).
        max_size: Longest side of the returned image in pixels.
        crop: Return only the video frame (no rulers / panel). False returns the whole player panel.
        auto_relink: If draft is given and has missing media, relink automatically before opening.
        dismiss_popups: Automatically dismiss blocking 'Link media' / 'Version update' popups.
        timeline: Optional timeline tab name or id to switch to before previewing.
    """
    timer = Timings()
    try:
        cur, fps, aspect = _preview_project(
            draft, switch, auto_relink=auto_relink, dismiss_popups=dismiss_popups, timeline=timeline
        )
        timer.lap("open_s")
        pos = cui.seek(time_s, fps, dismiss_popups_on_stuck=dismiss_popups)
        timer.lap("seek_s")
        time.sleep(0.25)  # let the frame render (0.05 s was already enough for a plain clip; margin for effects)
        timer.lap("settle_s")
        if not crop:
            shot = cui.capture("player", max_size)
            timer.lap("capture_s")
            return _ui_payload({"ok": True, "project": Path(cur).name, **pos, "timings": timer.report()}, shot)
        img, meta = cui.player_frame(aspect)
        timer.lap("capture_s")
        img.thumbnail((max_size, max_size))
        out = cui.SHOTS / f"frame-{time.strftime('%H%M%S')}-{time.time_ns() // 1000 % 1000000:06d}.jpg"
        img.save(out, quality=85)
        meta.update({"path": str(out), "size": {"width": img.width, "height": img.height}})
        timer.lap("image_s")
        return _ui_payload({"ok": True, "project": Path(cur).name, **pos, "timings": timer.report()}, (out, meta))
    except (DraftError, cui.UIError, cw.WriteError, OSError, ValueError) as e:
        return cui.error_result(e)


def _preview_project(draft: str | None, switch: bool, auto_relink: bool = False,
                     dismiss_popups: bool = True, timeline: str | None = None) -> tuple[str, float, float]:
    if draft:
        folder = _resolve(draft)
        _open_in_editor(folder, switch, auto_relink=auto_relink, dismiss_popups=dismiss_popups, timeline=timeline)
        cur = str(folder)
    else:
        cur = cui.open_project_folder() if cui.capcut_pids() else None
        if timeline and cur:
            _open_in_editor(Path(cur), switch, auto_relink=auto_relink, dismiss_popups=dismiss_popups, timeline=timeline)
        elif cur:
            cui.recover_popups("preview", automatic=dismiss_popups)
    if not cur:
        raise cui.UIError("No project is open in CapCut; pass draft=... or use capcut_open_project.")
    info = json.loads(cw.draft_file(Path(cur)).read_text(encoding="utf-8-sig"))
    cv = info.get("canvas_config") or {}
    aspect = float(cv.get("width") or 1080) / float(cv.get("height") or 1920)
    return cur, float(info.get("fps") or 30), aspect


@mcp.tool(name="capcut_preview_grid", annotations=READ_ONLY)
@_ui_locked
def capcut_preview_grid(times_s: list[float], draft: str | None = None, switch: bool = False,
                        columns: int = 3, tile_width: int = 480, labels: bool = True,
                        auto_relink: bool = False, dismiss_popups: bool = True,
                        timeline: str | None = None, captions: list[str] | None = None) -> Any:
    """Check many moments in one picture: seeks CapCut's player to each time (exact frame), crops the video
    frame, and returns one contact sheet (left to right, top to bottom) labelled with the time. Use it after a
    batch of edits to review titles, callouts, B-roll and cuts in a single look. About 2-3 s per frame.

    Args:
        times_s: Timeline times in seconds (up to 24).
        draft: Project to open first (if it is not the one open). Omit to use the open project.
        switch: With draft/timeline: allow closing another open project/tab (CapCut saves it).
        columns: Tiles per row.
        tile_width: Width of each tile in pixels.
        labels: Draw the time (and frame timecode) in the top-left corner of each tile.
        auto_relink: If draft is given and has missing media, relink automatically before opening.
        dismiss_popups: Automatically dismiss blocking 'Link media' / 'Version update' popups.
        timeline: Optional timeline tab name or id to switch to before previewing.
        captions: Optional note per requested frame, drawn below the timecode.
    """
    from PIL import Image as PILImage, ImageDraw, ImageFont
    timer = Timings()
    try:
        if not times_s:
            return {"error": "times_s is empty."}
        if len(times_s) > 24:
            return {"error": "At most 24 times per grid."}
        if captions is not None and len(captions) != len(times_s):
            return {"error": "Provide one caption per time."}
        cur, fps, aspect = _preview_project(
            draft, switch, auto_relink=auto_relink, dismiss_popups=dismiss_popups, timeline=timeline
        )
        timer.lap("open_s")
        tw = max(160, min(int(tile_width), 1200))
        th = int(round(tw / aspect))
        cols = max(1, min(int(columns), len(times_s)))
        rows = (len(times_s) + cols - 1) // cols
        sheet = PILImage.new("RGB", (cols * tw + (cols - 1) * 4, rows * th + (rows - 1) * 4), (20, 20, 20))
        try:
            font = cpaths.ui_font(max(14, tw // 22))
        except OSError:
            font = ImageFont.load_default()
        frames, uncropped = [], 0
        timer.lap("image_s")
        for i, t in enumerate(times_s):
            pos = cui.seek(float(t), fps, fit=(i == 0), dismiss_popups_on_stuck=dismiss_popups)  # zoom to fit once; later seeks reuse the ruler scale
            timer.lap("seek_s")
            time.sleep(0.25)
            timer.lap("settle_s")
            img, meta = cui.player_frame(aspect)
            timer.lap("capture_s")
            uncropped += not meta["cropped"]
            img = img.resize((tw, th)) if meta["cropped"] else img.resize((tw, int(tw * img.height / img.width))).crop((0, 0, tw, th))
            if labels:
                d = ImageDraw.Draw(img)
                txt = f"{float(t):g}s  {pos['timecode'] or ''}"
                if captions and captions[i]:
                    note = " ".join(captions[i].split())
                    caption = note[:tw]
                    while caption and font.getlength(caption + "…") > tw - 16:
                        caption = caption[:-1]
                    if caption:
                        txt += "\n" + caption + ("…" if caption != note else "")
                bx = d.multiline_textbbox((8, 6), txt, font=font)
                d.rectangle((bx[0] - 4, bx[1] - 3, bx[2] + 4, bx[3] + 3), fill=(0, 0, 0))
                d.multiline_text((8, 6), txt, font=font, fill=(255, 220, 0))
            sheet.paste(img, ((i % cols) * (tw + 4), (i // cols) * (th + 4)))
            frames.append({"time_s": float(t), **pos, **({"caption": captions[i]} if captions else {})})
            timer.lap("image_s")
        out = cui.SHOTS / f"grid-{time.strftime('%H%M%S')}-{time.time_ns() // 1000 % 1000000:06d}.jpg"
        cui.SHOTS.mkdir(parents=True, exist_ok=True)
        sheet.save(out, quality=85)
        timer.lap("image_s")
        info = {"timings": timer.report(), "ok": True, "project": Path(cur).name, "frames": frames,
                "all_exact": all(f["exact"] for f in frames)}
        if uncropped:
            info["note"] = f"{uncropped} tile(s) could not find the video canvas and show the player panel instead."
        return _ui_payload(info, (out, {"path": str(out), "size": {"width": sheet.width, "height": sheet.height}}))
    except (DraftError, cui.UIError, cw.WriteError, OSError, ValueError) as e:
        return cui.error_result(e)


@mcp.tool(name="capcut_review_grid", annotations=READ_ONLY)
def capcut_review_grid(draft: str, timeline: str | None = None, compare_from: str | None = None,
                       switch: bool = False, columns: int = 3, tile_width: int = 480,
                       offset: int = 0, limit: int = 24) -> Any:
    """Build a captioned preview grid from markers and, optionally, changes since another timeline tab.
    Captures the selected tab. Offset and limit paginate the sorted review points."""
    if offset < 0 or not 1 <= limit <= 24:
        return {"error": "Use offset >= 0 and limit 1..24."}
    try:
        folder = _resolve(draft)
        info, tab = ctim.resolve_timeline_info(folder, timeline)
        previous = ctim.resolve_timeline_info(folder, compare_from)[0] if compare_from else None
        points = crev.review_points(info, previous)
        page = points[offset:offset + limit]
        if not page:
            return {"error": "No review points in this page.", "total": len(points), "offset": offset}
        result = capcut_preview_grid([p["time_s"] for p in page], draft=draft, switch=switch,
                                     columns=columns, tile_width=tile_width, timeline=tab["id"] if tab else timeline,
                                     captions=[p["caption"] for p in page])
        if isinstance(result, list):
            detail = json.loads(result[0])
            detail.update(review_points=page, total=len(points), offset=offset, has_more=offset + limit < len(points))
            result[0] = json.dumps(detail, ensure_ascii=False)
        return result
    except (DraftError, cw.WriteError, OSError, ValueError) as exc:
        return {"error": str(exc)}


def _fps_option(fps: float) -> str:
    opts = {24: "24fps", 25: "25fps", 29.97: "29.97fps", 30: "30fps", 50: "50fps", 59.94: "59.94fps", 60: "60fps",
            120: "120fps"}
    best = min(opts, key=lambda v: abs(v - fps))
    if abs(best - fps) > 0.05:
        raise cw.WriteError(f"fps {fps} is not a CapCut export option ({', '.join(opts.values())}).")
    return opts[best]


def _project_folder(info: dict[str, Any], project: str = "") -> Path | None:
    """The shoot's project folder from the media the draft uses: first a folder on the clips' paths named like
    the project (H50EV_TikTok, "H50 EV - Long vid - Source da loc"); else the folder holding the "source" folder
    most clips come from (.../T11/H50EV_TikTok/source/C7395.MP4 -> .../T11/H50EV_TikTok); else their common folder."""
    paths = [Path(m["path"]) for m in (info.get("materials") or {}).get("videos", [])
             if m.get("type") == "video" and m.get("path") and Path(m["path"]).exists()]
    if not paths:
        return None
    key = re.sub(r"[^a-z0-9]", "", ctake.plain(project).lower()) if project else ""
    if len(key) >= 4:
        named: dict[Path, int] = {}
        for p in paths:
            for parent in p.parents:
                if key in re.sub(r"[^a-z0-9]", "", ctake.plain(parent.name).lower()):
                    named[parent] = named.get(parent, 0) + 1
                    break
        if named:
            return max(named, key=named.get)
    votes: dict[Path, int] = {}
    for p in paths:
        for parent in p.parents:
            if parent.name.lower() in ("source", "sources", "footage", "raw"):
                votes[parent.parent] = votes.get(parent.parent, 0) + 1
                break
    if votes:
        return max(votes, key=votes.get)
    common = Path(os.path.commonpath([str(p.parent) for p in paths]))
    return common if str(common) not in ("/", str(Path.home())) else None


def _export_target(folder: Path, info: dict[str, Any], output_path: str | None, subfolder: str | None,
                   name: str | None, version: bool | None, fmt: str, overwrite: bool,
                   create_folders: bool) -> tuple[Path, dict[str, Any]]:
    how: dict[str, Any] = {}
    base_name = (name or _meta_name(folder) or folder.name).strip()
    if output_path:
        out = Path(output_path).expanduser()
        is_dir = out.is_dir() or output_path.endswith(("/", "\\")) or not out.suffix
    else:
        proj = _project_folder(info, _meta_name(folder) or folder.name)
        if proj is None:
            raise cw.WriteError("No output_path, and the project folder could not be found from the media paths; "
                                "pass output_path.")
        out, is_dir = proj, True
        how["project_folder"] = str(proj)
        if subfolder is None:
            subfolder = "edit"
    if is_dir:
        if subfolder:
            out = out / subfolder
        auto_version = version if version is not None else True
        if auto_version:
            pat = re.compile(re.escape(base_name) + r"_v(\d+)\.(mp4|mov)$", re.I)
            nums = [int(m.group(1)) for f in (out.iterdir() if out.is_dir() else [])
                    for m in [pat.match(f.name)] if m]
            n = max(nums, default=0) + 1
            out = out / f"{base_name}_v{n}.{fmt}"
            how["version"] = n
        else:
            out = out / f"{base_name}.{fmt}"
    else:
        if subfolder:
            out = out.parent / subfolder / out.name
        if out.suffix.lower().strip(".") != fmt:
            out = out.with_suffix(f".{fmt}")
    if not out.parent.is_dir():
        if not create_folders:
            raise cw.WriteError(f"Folder does not exist: {out.parent} (pass create_folders=true).")
        how["created_folder"] = str(out.parent)
    if out.exists() and not overwrite:
        raise cw.WriteError(f"{out} exists; pass overwrite=true or another output_path.")
    return out, how


def _source_preflight(folder: Path, dry_run: bool) -> dict[str, Any]:
    try:
        with clock.draft_lock(folder).hold(f"checking sources for {folder.name}", 60):
            report = cportable.preflight(folder, dry_run)
            if report and report.get("written"):
                clock.note_write(folder, "capcut_collect_source")
            return {"source_preflight": report} if report is not None else {}
    except (cw.WriteError, clock.LockBusy, OSError, ValueError) as exc:
        return {"source_preflight": {"error": str(exc)}}


def _export_qc(path: Path, info: dict[str, Any], resolution: str, fps: float,
               duration_s: float) -> dict[str, Any]:
    """Check a finished render without treating QC failure as export failure."""
    canvas = info.get("canvas_config") or {}
    w, h = canvas.get("width"), canvas.get("height")
    short = {"480P": 480, "720P": 720, "1080P": 1080, "2K": 1440, "4K": 2160, "8K": 4320}
    height = width = None
    if w and h and abs(max(w, h) / min(w, h) - 16 / 9) < .005:
        size = short.get(resolution.upper())
        if size:
            long = 2 * round(size * 8 / 9)
            width, height = (long, size) if w > h else (size, long)
    try:
        return crev.check_render(path, width, height, fps, duration_s or None, 0.5, 1.0, 600)
    except (cw.WriteError, OSError, ValueError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_export", annotations=WRITE)
@_ui_locked
def capcut_export(
    draft: str,
    output_path: str | None = None,
    resolution: str = "1080P",
    fps: float | None = None,
    format: str = "mp4",
    codec: str = "H.264",
    bitrate: str | int = "Recommended",
    switch: bool = False,
    overwrite: bool = False,
    timeout_s: float = 1800,
    subfolder: str | None = None,
    name: str | None = None,
    version: bool | None = None,
    create_folders: bool = True,
    dry_run: bool = False,
    auto_relink: bool = True,
    dismiss_popups: bool = True,
    timeline: str | None = None,
    export_range: str | list[float] | None = None,
    qc: bool = False,
    check_sources: bool = True,
) -> dict[str, Any]:
    """Render a project to a video file with CapCut's own Export (so every effect, font and transition comes out
    exactly as in CapCut). Optionally switch to a specific timeline tab first (timeline="..."). Opens the
    project if needed, fills in the export dialog, waits for the render, then moves the file to output_path
    and checks it with ffprobe. Needs CapCutHelper (Accessibility) and an unlocked screen; CapCut comes to the
    front while it runs. Pro-only settings may stop the export in CapCut.

    Args:
        draft: Draft name or id.
        output_path: Where the video goes: a full file path (e.g. ~/Desktop/final.mp4) or a folder (the file is
            then named <project>_vN). Omit it to use the shoot's own folder: the folder holding the "source" folder
            the clips come from, plus subfolder (default "edit"), e.g. .../T11/H50EV_TikTok/edit/H50EV_TikTok_v3.mp4.
        resolution: "480P", "720P", "1080P", "2K", "4K" or "8K".
        fps: Frame rate; default = the project's fps. Options: 24, 25, 29.97, 30, 50, 59.94, 60, 120.
        format: "mp4" or "mov".
        codec: "H.264", "HEVC", "HEVC（Alpha）" or an Apple ProRes variant (exact text as in CapCut).
        bitrate: "Lower", "Recommended", "Higher", or a number in Kbps for CapCut's Custom bit rate (e.g. 25000 =
            25 Mbps, what the Vietmap TikTok exports use). "Custom" alone keeps CapCut's preset 25000.
        switch: Allow closing another open project/tab first (CapCut saves it).
        overwrite: Replace an existing file at output_path.
        timeout_s: Give up waiting after this many seconds (the render may continue in CapCut).
        subfolder: Subfolder (may be nested, e.g. "edit/review") under output_path / the project folder; default
            "edit" when output_path is omitted.
        name: File name without extension; default: the project name.
        version: Number the file <name>_vN after the highest _vN already in the folder (default when the target is
            a folder); false = plain <name>.mp4.
        create_folders: Create missing folders on the way.
        dry_run: Only work out and return the file path; nothing is exported.
        auto_relink: Automatically relink missing media before opening.
        dismiss_popups: Automatically dismiss blocking popups.
        check_sources: Run source preflight if the draft has a remembered source root.
        qc: Decode and check the export for black, silence, near-full-scale peaks and expected settings.
        timeline: Optional timeline tab name or id to switch to and export.
        export_range: CapCut exports only the In / Out range marked on the timeline (I / O keys) when one is set;
            the result's export_range says which. None = keep what is marked; "full" = clear it and export the
            whole timeline; [start_s, end_s] = mark that range and export it. Changing it writes the draft, so a
            project open in CapCut is closed first (needs switch=true); the new range stays marked when timeline is omitted. With a named timeline the original marks are preserved.
    """
    import shutil as _sh
    import subprocess as _sp
    timer = Timings()
    render_copy = None
    preserve_copy = False
    try:
        folder = _resolve(draft)
        info, tl_meta = ctim.resolve_timeline_info(folder, timeline)
        timer.lap("resolve_s")
        source_report = _source_preflight(folder, dry_run) if check_sources else {}
        timer.lap("source_preflight_s")
        if source_report.get("source_preflight", {}).get("written"):
            info, tl_meta = ctim.resolve_timeline_info(folder, timeline)
        range_changed = None
        if export_range is not None and not dry_run:
            if isinstance(export_range, str):
                if export_range.strip().lower() not in ("full", "all", "whole", "clear"):
                    return {"error": 'export_range is "full" or [start_s, end_s].'}
                want = (None, None)
            else:
                if len(export_range) != 2:
                    return {"error": "export_range is [start_s, end_s]."}
                want = (float(export_range[0]), float(export_range[1]))
            cur_rng = cw.export_range_of(info)
            same = (cur_rng is None and want == (None, None)) or (
                cur_rng is not None and want[0] is not None
                and cur_rng == (round(want[0] * cw.US), round(want[1] * cw.US)))
            if not same:
                if timeline:
                    # The user's saved tab and I/O marks survive render failures and process exits.
                    if cui.capcut_pids():
                        if not switch:
                            return {"error": "Exporting a temporary timeline copy needs CapCut closed or switch=true."}
                        cui.quit_capcut()
                    with clock.draft_lock(folder).hold("copy timeline for export", 60):
                        duplicate = cw.duplicate_draft(folder, "zz_export_" + cw.new_id())
                    render_copy = Path(duplicate["folder"])
                    if not tl_meta["is_main"]:
                        ctim.switch_timeline(render_copy, tl_meta["id"])
                    render = cw.Draft(render_copy)
                    render.set_export_range(*want)
                    render.save()
                    info = render.data
                else:
                    if cui.capcut_pids() and any(Path(x) == folder for x in cw.open_draft_folders()):
                        if not switch:
                            return {"error": f"'{folder.name}' is open in CapCut; changing its In / Out range needs "
                                             "switch=true (CapCut saves and closes it first)."}
                        cui.quit_capcut()
                    r = _edit(draft, lambda d: d.set_export_range(*want))
                    if r.get("error"):
                        return r
                    range_changed = {"before": r.get("before"), "after": r.get("export_range")}
                    info, tl_meta = ctim.resolve_timeline_info(folder, timeline)
        fmt = format.lower().strip(".")
        if fmt not in ("mp4", "mov"):
            return {"error": "format must be mp4 or mov."}
        out, how = _export_target(folder, info, output_path, subfolder, name, version, fmt, overwrite, create_folders)
        if dry_run:
            timer.lap("prepare_s")
            return {"dry_run": True, "file": str(out), **({"timeline": tl_meta["name"]} if timeline and tl_meta else {}), **how, **source_report, "timings": timer.report()}
        out.parent.mkdir(parents=True, exist_ok=True)
        kbps = None
        if isinstance(bitrate, (int, float)) or str(bitrate).strip().isdigit():
            kbps = int(float(bitrate))
            if not 1000 <= kbps <= 200000:
                return {"error": "Custom bit rate is 1000..200000 Kbps."}
            bitrate = "Custom"
        settings = {"resolution": resolution, "bitrate": bitrate, "codec": codec, "format": fmt, "kbps": kbps,
                    "fps": _fps_option(float(fps if fps is not None else info.get("fps") or 30))}
        timer.lap("prepare_s")
        open_info = _open_in_editor(
            render_copy or folder, switch, auto_relink=auto_relink, dismiss_popups=dismiss_popups,
            timeline=None if render_copy else timeline
        )
        timer.lap("open_s")
        temp = f"mcp{int(time.time()) % 100000:05d}"  # typed key by key (Telex-safe): keep it short
        res = cui.export_open_project(settings, temp, timeout_s, dismiss_popups_on_stuck=dismiss_popups)
        timer.lap("export_ui_and_render_s")
        made = Path(res["file"])
        for _ in range(20):  # the file can appear a moment after the dialog says done
            if made.exists() and made.stat().st_size > 0:
                break
            time.sleep(0.5)
        if not made.exists():
            return {"error": f"CapCut reported done but {made} is missing."}
        if out.exists():
            out.unlink()
        _sh.move(str(made), str(out))
        timer.lap("move_output_s")
        probe = _sp.run(["ffprobe", "-v", "error", "-show_entries",
                         "stream=codec_type,codec_name,width,height,r_frame_rate,bit_rate:format=duration,size,bit_rate",
                         "-of", "json", str(out)], capture_output=True, text=True)
        timer.lap("probe_s")
        meta = json.loads(probe.stdout or "{}")
        v = next((st for st in meta.get("streams", []) if st.get("codec_type") == "video"), {})
        a = next((st for st in meta.get("streams", []) if st.get("codec_type") == "audio"), None)
        vbr = v.get("bit_rate") or meta.get("format", {}).get("bit_rate")
        video_kbps = round(int(vbr) / 1000) if str(vbr or "").isdigit() else None
        check = {}
        # the Custom Kbps box is clicked by position (CapCut hides it from accessibility): if the click missed,
        # CapCut keeps its previous rate and nothing says so; compare what came out with what was asked for
        if kbps and video_kbps and not 0.6 <= video_kbps / kbps <= 1.4:
            check["bitrate_warning"] = (f"Video came out at {video_kbps} Kbps, asked for {kbps} Kbps. CapCut may "
                                        "have kept its previous bit rate (the Kbps box is clicked by position); "
                                        "check the Export dialog. Very simple footage can also encode below target.")
        extra_open = {k: open_info[k] for k in ("auto_relink", "dismissed_popups") if open_info.get(k)}
        rng = cw.export_range_info(info)
        out_dur = round(float(meta.get("format", {}).get("duration", 0)), 3)
        want_dur = rng["duration_s"] if rng else round(info.get("duration", 0) / 1_000_000, 3)
        if rng:
            check["export_range"] = rng
            if not rng["whole_timeline"] and export_range is None:
                check["note"] = (f"In / Out is marked in CapCut: only {rng['start_s']}-{rng['end_s']}s was exported "
                                 f"({rng['duration_s']}s of {round(info.get('duration', 0) / 1e6, 1)}s). "
                                 'export_range="full" exports the whole timeline.')
        if range_changed:
            check["export_range_changed"] = range_changed
        timer.lap("interpret_s")
        if qc:
            check["qc"] = _export_qc(out, info, resolution, float(settings["fps"].removesuffix("fps")), want_dur)
            timer.lap("qc_s")
        if want_dur and abs(out_dur - want_dur) > 0.25:
            check["duration_warning"] = f"The file is {out_dur}s, expected {want_dur}s."
        return {"ok": True, "file": str(out), **({"timeline": tl_meta["name"]} if timeline and tl_meta else {}),
                **how, "render_seconds": res["seconds"], "settings": settings, "timings": timer.report(),
                **check, **extra_open, **source_report,
                "unchanged_settings": res.get("unchanged_settings"),
                "video": {"codec": v.get("codec_name"), "width": v.get("width"), "height": v.get("height"),
                          "fps": v.get("r_frame_rate"), "kbps": video_kbps},
                "audio": a.get("codec_name") if a else None,
                "duration_s": round(float(meta.get("format", {}).get("duration", 0)), 3),
                "project_duration_s": round(info.get("duration", 0) / 1_000_000, 3),
                "size_mb": round(int(meta.get("format", {}).get("size", 0)) / 1e6, 2)}
    except cui.PopupBlocked as exc:
        preserve_copy = True
        result = cui.error_result(exc)
        if render_copy is not None:
            result["temporary_project"] = render_copy.name
        return result
    except (DraftError, cui.UIError, cw.WriteError, OSError, ValueError) as e:
        return cui.error_result(e)
    finally:
        if render_copy is not None and not preserve_copy:
            try:
                if cui.open_project_folder() == str(render_copy):
                    cui.quit_capcut()
                cw.trash_draft(render_copy)
            except (cw.WriteError, cui.UIError, OSError) as exc:
                import logging
                logging.getLogger(__name__).warning("Temporary export copy retained at %s: %s", render_copy, exc)



@mcp.tool(name="capcut_set_export_range", annotations=WRITE)
def capcut_set_export_range(draft: str, start_s: float | None = None, end_s: float | None = None,
                            clear: bool = False, timeline: str | None = None) -> dict[str, Any]:
    """Mark or clear the In / Out range on the timeline (what CapCut's I / O keys do, CapCut 9.9.7+; stored in
    config.export_range). When a range is marked, CapCut's Export renders only that span. Shows the range in
    CapCut as the lighter band with the floating "Cancel" pill. Optionally pass timeline="..." to inspect or
    update a specific timeline tab. The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        start_s: In point (timeline seconds; default 0).
        end_s: Out point (default the end of the timeline).
        clear: Remove the range (Export renders the whole timeline).
        timeline: Optional timeline tab name or id (default: active timeline).
    """
    if timeline is None or not str(timeline).strip():
        if clear:
            return _edit(draft, lambda d: d.set_export_range(None, None))
        if start_s is None and end_s is None:
            try:
                info = cw.Draft(_resolve(draft)).data
            except (DraftError, cw.WriteError) as e:
                return {"error": str(e)}
            return {"draft": draft, "export_range": cw.export_range_info(info),
                    "note": "Give start_s / end_s to mark a range, or clear=true to remove it."}
        return _edit(draft, lambda d: d.set_export_range(start_s if start_s is not None else 0.0, end_s))
    try:
        folder = _resolve(draft)
        info, tab = ctim.resolve_timeline_info(folder, timeline)
        if not clear and start_s is None and end_s is None:
            return {"draft": folder.name, "timeline": tab["name"] if tab else None,
                    "export_range": cw.export_range_info(info),
                    "note": "Give start_s / end_s to mark a range, or clear=true to remove it."}
        a, b = (None, None) if clear else (start_s if start_s is not None else 0.0, end_s)
        if tab is None or tab["is_main"]:
            res = _edit(draft, lambda d: d.set_export_range(a, b))
            if tab and "error" not in res:
                res["timeline"] = tab["name"]
            return res
        import shutil
        with clock.draft_lock(folder).hold(f"setting export_range on {folder.name}", 60):
            cw.ensure_closed(folder)
            info, tab = ctim.resolve_timeline_info(folder, timeline)
            file = ctim._tl_info_path(folder, tab["id"])
            d = cw.Draft.__new__(cw.Draft)
            d.folder = folder
            d.info_path = file
            d.data = info
            res = d.set_export_range(a, b)
            backup_dir = cw.BACKUPS / folder.name / "timelines" / tab["id"]
            backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            tab_backup = backup_dir / f"{stamp}_{time.time_ns()}_draft_info.json"
            shutil.copy2(file, tab_backup)
            ctim._write_json_atomic(file, d.data)
            cw._prune_backups(backup_dir)
            clock.note_write(folder, "capcut_set_export_range")
        return {"draft": folder.name, "timeline": tab["name"], **res, "timeline_backup": str(tab_backup)}
    except (DraftError, cw.WriteError, clock.LockBusy, OSError, ValueError) as e:
        return {"error": str(e)}


@mcp.tool(name="capcut_quit", annotations=WRITE)
@_ui_locked
def capcut_quit() -> dict[str, Any]:
    """Quit CapCut the normal way (CapCut > Quit; it saves the open project) and wait until it has closed, so
    the editing tools can write. Do not call it while the user is working in CapCut without asking them."""
    try:
        cur = cui.open_project_folder() if cui.capcut_pids() else None
        res = cui.quit_capcut()
        res["closed_project"] = Path(cur).name if cur else None
        return res
    except cui.UIError as e:
        return cui.error_result(e)


@mcp.tool(name="capcut_dismiss_popups", annotations=WRITE)
@_ui_locked
def capcut_dismiss_popups(
    max_rounds: int = 4,
    allow_export: bool = False,
    click_button: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Detect, inspect, and safely dismiss unexpected blocking CapCut modal popups (such as 'Link media',
    'Version update', promo/tip sheets, or untitled modal dialogs) that can block UI automation.

    Automatically uses explicit dismiss actions and verifies closure before proceeding. A popup with only
    ambiguous or consequential actions is reported for manual handling. Export windows are ignored by
    default. Use click_button only after deciding which exact button to use.

    Args:
        max_rounds: Maximum number of stacked popups to dismiss (1-10, default 4).
        allow_export: Also inspect/close stuck Export dialogs (default False).
        click_button: Click one unique exact button label on the popup, then verify closure.
        dry_run: Only inspect and report open popups (title, texts, buttons) without clicking or pressing keys.
    """
    if not cui.capcut_pids():
        return {"capcut_running": False, "dismissed": [], "still_open": [], "count": 0}
    try:
        res = cui.dismiss_popups_detailed(
            max_rounds=max(1, min(int(max_rounds), 10)),
            allow_export=allow_export,
            click_button=click_button,
            dry_run=dry_run,
        )
    except cui.UIError as e:
        return {"error": str(e)}
    return {"capcut_running": True, **res}


@mcp.tool(name="capcut_ui_status", annotations=READ_ONLY)
def capcut_ui_status(request_permissions: bool = False) -> dict[str, Any]:
    """Check the UI helper CapCutHelper.app (scroll, screenshots, clicks, keys: needs Accessibility and Screen
    Recording), where
    CapCut's main window is, and which project is open.

    Args:
        request_permissions: Ask macOS for the permissions of both helpers (shows the system prompts and adds
            them to System Settings > Privacy & Security so the user can switch them on).
    """
    try:
        res = cui.request_permissions() if request_permissions else cui.status()
        try:
            ck = cui.click_request() if request_permissions else cui.click_status()
            res["click_helper"] = {"accessibility": ck.get("accessibility")}
        except cui.UIError as e:
            res["click_helper"] = {"error": str(e)}
        cur = cui.open_project_folder() if cui.capcut_pids() else None
        res["open_project"] = Path(cur).name if cur else None
        if cui.capcut_pids():
            try:
                pops = cui.inspect_popups(allow_export=False)
                if pops:
                    res["popups"] = cui._public_popups(pops)
            except cui.UIError:
                pass
    except cui.UIError as e:
        return {"error": str(e)}
    res["capcut_version"] = cui.capcut_version()
    if res["capcut_version"] and res["capcut_version"] not in cui.TESTED_CAPCUT:
        res["version_warning"] = (f"CapCut {res['capcut_version']} has not been checked with this MCP (tested: "
                                  f"{', '.join(sorted(cui.TESTED_CAPCUT))}). Run capcut_ui_selfcheck before "
                                  "relying on open / preview / export.")
    res["sessions"] = clock.status()
    try:
        import capcut_update
        up = capcut_update.status()
        if up:
            res["mcp_update"] = up
    except Exception:  # noqa: BLE001 - status only
        pass
    res["areas"] = {k: dict(zip(("x0", "y0", "x1", "y1"), v)) for k, v in cui.AREAS.items()}
    return res


@mcp.tool(name="capcut_ui_selfcheck", annotations=WRITE)
@_ui_locked
def capcut_ui_selfcheck(popup_check: bool = True) -> dict[str, Any]:
    """Check that the tools which drive CapCut's window still work with the installed CapCut build (run it after
    CapCut updates, or when open / preview / export fail). Takes about a minute: checks CapCutHelper's permissions,
    quits CapCut, makes a throwaway project zz_mcp_selfcheck (3 s test clip + text), opens it, checks the editor's
    controls, reads the player timecode at three moments, exports it (1080P mp4), then (popup_check) opens a second
    throwaway project with a missing source to check the 'Link media' popup is reported and dismissed. Quits CapCut
    and moves both projects to the Trash. Refuses while a project that is not zz_* is open. Reports each step
    (capcut_version, helper_permissions, quit, open_project, editor_controls, timecode_and_seek, export,
    popup_reported, popup_dismissed) with ok / detail; failed lists the broken ones.

    Args:
        popup_check: Also check the 'Link media' popup handling (adds ~20 s).
    """
    import sys as _sys

    import capcut_selfcheck
    return capcut_selfcheck.run(_sys.modules[__name__], popup_check=popup_check)


@mcp.tool(name="capcut_mcp_update", annotations=WRITE)
def capcut_mcp_update(check: bool = True) -> dict[str, Any]:
    """Check GitHub for a newer version of this MCP now, instead of waiting for the daily check, and fast-forward
    to it. In a normal session (the server runs behind capcut_supervisor) the server restarts itself a few seconds
    after this call returns, as soon as no other request is running, and the tool list is reloaded: the new code
    is used in this same session. Skips (and says why) when offline, when this copy has its own commits, or when
    files edited here are also changed by the update. check=false only reports the last status.

    Args:
        check: Fetch and update now (default). False: return the last saved status only.
    """
    import capcut_update
    supervised = bool(os.environ.get("CAPCUT_MCP_SUPERVISED"))
    st = capcut_update.update(supervised=supervised) if check else (capcut_update.status() or {})
    st = dict(st)
    st["supervised"] = supervised
    if st.get("state") == "updated":
        st["note"] = ("The server restarts itself in a few seconds, when idle, and the tool list is reloaded; the new "
                      "code is used in this session." if supervised else
                      "Not running behind the supervisor: the new code is used from the next session.")
    return st


@mcp.tool(name="capcut_audio_check", annotations=READ_ONLY)
def capcut_audio_check(draft: str | None = None, file: str | None = None, target_lufs: float = -14.0,
                       max_true_peak: float = -1.0, music_gap_lu: float = 15.0,
                       kinds: dict[str, str] | None = None, save_mix: str | None = None) -> dict[str, Any]:
    """Check a video's sound before export: rebuilds the draft's audio with ffmpeg (clip volume, fades, speed,
    volume keyframes, mutes, channel mapping) and measures loudness (LUFS, EBU R128), true peak, peaks over full
    scale, clipping recorded into the voice, music vs voice balance while speaking, sound effects much louder than
    the voice, and silent gaps. Returns issues with timeline times and suggested volumes (apply them with
    capcut_update_segment / capcut_batch). Takes ~1-3 s for a short video. Works while CapCut is open (a project
    open in CapCut is read as last saved). Or measure an exported file instead.

    Targets: TikTok / Reels / Shorts / YouTube play at about -14 LUFS; keep true peak under -1 dBTP; music about
    15 LU under the voice while someone speaks (12 for energetic edits, 18-20 for calm explanations).

    Args:
        draft: Draft name or id to check (give draft or file).
        file: An exported video / audio file to measure instead (mix only, no voice / music split).
        target_lufs: Loudness target for the whole mix.
        max_true_peak: Highest acceptable true peak, dBTP.
        music_gap_lu: How far under the voice the music should sit while speaking, in LU.
        kinds: Override how clips are classified, {segment_id: "voice" | "music" | "sfx" | "other"}. By default
            sound of video clips and voiceovers = voice, music clips / long audio = music, short sounds = sfx.
        save_mix: Also write the rebuilt mix to this .wav path (to listen to it).
    """
    try:
        if file:
            fp = Path(file).expanduser()
            if not fp.is_file():
                return {"error": f"File not found: {fp}"}
            return cacheck.check_file(str(fp), target_lufs, max_true_peak)
        if not draft:
            return {"error": "Give draft or file."}
        folder = _resolve(draft)
        d = cw.Draft(folder)
        res = cacheck.check_draft(d, target_lufs, max_true_peak, music_gap_lu, kinds, save_mix)
        res["draft"] = folder.name
        if cw.capcut_running() and cw.draft_open_in_capcut(folder):
            res["notes"].insert(0, "This draft is open in CapCut: measured as last saved; unsaved changes are not "
                                   "included.")
        return res
    except (DraftError, cw.WriteError, cacheck.CheckError) as e:
        return {"error": str(e)}


@mcp.tool(name="capcut_safe_zone_check", annotations=READ_ONLY)
def capcut_safe_zone_check(
    draft: str,
    safe: list[float] | None = None,
    faces: bool = True,
    start_s: float | None = None,
    end_s: float | None = None,
    ignore: list[str] | None = None,
    include_brand: bool = False,
    include_footage: bool = False,
    image: bool = True,
) -> Any:
    """Check that every text, shape and overlay graphic (PNG / alpha video popups) stays inside the platform safe
    zone and off the speaker's face, at several moments while it is on screen (start, middle, end, keyframes).
    Default safe zone on 9:16 = the Vietmap reviewers' TikTok zone x 60-940, y 220-1500 px (1080x1920); other
    shapes 5 % margins. Faces are found with Apple Vision in the clip behind the graphics. Graphics boxes are their
    visible (non-transparent) part, so a 1080x1920 PNG with a small logo counts as the logo. Reports, per item, how
    far it pokes out (px per side) or how much of a face it covers, and a suggested move. Brand frames / logos,
    cut-outs of the speaker and effects placed under them are left out (listed in not_checked). Text templates and
    stickers cannot be measured from the draft. Reads the draft only; CapCut may be open.

    Args:
        draft: Draft name or id.
        safe: Safe zone [x0, y0, x1, y1] in canvas pixels from the top-left, to override the default.
        faces: Also check overlap with faces.
        start_s: Only items on screen after this time.
        end_s: Only items on screen before this time.
        ignore: Skip items whose name / text / segment id contains any of these strings.
        include_brand: Also check brand frames and logos.
        include_footage: Also check opaque video overlays (B-roll bands, picture-in-picture); off by default
            because they are pictures, not graphics.
        image: Return a contact sheet of the problem moments (source frame, green safe zone, red item box,
            yellow faces), drawn from the source files (not CapCut's render).
    """
    try:
        d = cw.Draft(_resolve(draft))
        res = clayout.check(d, safe, faces, 10.0, start_s, end_s, ignore, include_brand, include_footage)
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}
    res["draft"] = d.folder.name
    if image and res["issues"]:
        out = Path(tempfile.gettempdir()) / "capcut-mcp-ui" / f"safezone-{int(time.time())}.jpg"
        out.parent.mkdir(parents=True, exist_ok=True)
        p = clayout.annotate(d, res, str(out))
        if p:
            res["image"] = p
            return [json.dumps(res, ensure_ascii=False, default=str), Image(path=p)]
    return res


@mcp.tool(name="capcut_add_clip_effect", annotations=WRITE)
def capcut_add_clip_effect(draft: str, segment_id: str, name: str | None, params: dict[str, float] | None = None,
                           remove: bool = False) -> dict[str, Any]:
    """Put a video effect on ONE clip only (CapCut's effect applied to a clip, not on an effect track over
    everything): e.g. Blur on a B-roll, Edge Glow / Light Sweep on a product shot. Uses effects CapCut has
    downloaded (capcut_list_effects; get new ones with capcut_download_resources). Same effect again = updated.
    remove=true removes it (name=None: all clip effects). The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        segment_id: The video / image clip.
        name: Effect name or id, e.g. "Blur".
        params: Effect parameters, names from capcut_list_effects, e.g. {"blur": 0.8}.
        remove: Remove the effect instead.
    """
    if remove:
        return _edit(draft, lambda d: cfx.remove_clip_effect(d, segment_id, name))
    if not name:
        return {"error": "Give the effect name."}
    return _edit(draft, lambda d: cfx.add_clip_effect(d, segment_id, name, params))


@mcp.tool(name="capcut_blur_region", annotations=WRITE)
def capcut_blur_region(
    draft: str,
    segment_id: str,
    box_px: list[float],
    start_s: float | None = None,
    end_s: float | None = None,
    strength: float = 0.6,
    feather: float = 8.0,
    round_corner: float | None = None,
    track: bool = False,
    effect_layer: bool = False,
    follow_scale: bool = False,
) -> dict[str, Any]:
    """Blur part of a clip (phone number, licence plate, someone's face, a screen) only while it is visible, the
    way the Vietmap edits do it: a copy of the clip for start_s..end_s on a track just above it, with CapCut's
    Blur effect on the copy and a Rectangle mask over box_px. With track=true the mask follows the region (SAM 2.1,
    ~1-3 s per second), for hand-held footage or scrolling screens. Measure box_px on capcut_preview_frame
    (max_size=1920 gives ~canvas pixels). The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        segment_id: The clip to blur part of.
        box_px: Region [x0, y0, x1, y1] in canvas pixels from the top-left, at start_s.
        start_s: When the region appears (timeline s); default the clip's start.
        end_s: When it is gone; default the clip's end.
        strength: Blur amount 0..1 (CapCut's Blur effect parameter; 0.6 hides digits on 1080 wide).
        feather: Mask edge softness 0..100.
        round_corner: Mask corner rounding 0..100.
        effect_layer: Create an independent purple Effect layer on the canvas.
        follow_scale: With tracking, also animate mask width and height.
        track: Follow the region with object tracking.
    """
    if round_corner is None:
        round_corner = 0.0 if effect_layer else 20.0
    return _edit(draft, lambda d: cfx.blur_region(d, segment_id, box_px, start_s, end_s, strength, feather,
                                                  round_corner, "Blur", track, effect_layer=effect_layer, follow_scale=follow_scale))


@mcp.tool(name="capcut_list_tracks", annotations=READ_ONLY)
def capcut_list_tracks(draft: str) -> dict[str, Any]:
    """Show the tracks in stacking order (index 0 = bottom; CapCut draws later tracks on top), with type, name,
    number of clips, time span and the first items. Use before capcut_move_track / capcut_reorder_tracks.

    Args:
        draft: Draft name or id.
    """
    try:
        d = cw.Draft(_resolve(draft))
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}
    return {"draft": d.folder.name, "tracks": clayers.describe(d)}


@mcp.tool(name="capcut_move_track", annotations=WRITE)
@_tracks
def capcut_move_track(draft: str, track_index: int, to: int | None = None, above: int | None = None,
                      below: int | None = None) -> dict[str, Any]:
    """Move a track up or down the stack (CapCut draws later tracks on top): e.g. put a cut-out of the speaker
    above the confetti effect track, or graphics above a B-roll overlay. The main video track stays at the bottom.
    The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        track_index: (Index, track name or track id.) The track to move.
        to: New index (0 = bottom).
        above: Or put it right above this track index.
        below: Or right below this track index.
    """
    return _edit(draft, lambda d: clayers.move_track(
        d, int(track_index), to,
        int(above) if above is not None else None,
        int(below) if below is not None else None))


@mcp.tool(name="capcut_reorder_tracks", annotations=WRITE)
def capcut_reorder_tracks(draft: str, order: list[int]) -> dict[str, Any]:
    """Set the whole track stack at once: order lists every current track index, bottom first (see
    capcut_list_tracks). The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        order: All track indexes in the new order, bottom first.
    """
    return _edit(draft, lambda d: clayers.reorder(d, [int(x) for x in order]))


@mcp.tool(name="capcut_cutout_layer", annotations=WRITE)
def capcut_cutout_layer(draft: str, segment_id: str, start_s: float | None = None, end_s: float | None = None,
                        above_tracks: list[int] | None = None) -> dict[str, Any]:
    """Put the speaker in front of an effect (confetti, fireworks, light leaks) while the scene stays behind it:
    copies the clip (or start_s..end_s of it) with its LUT / colour / keyframes onto its own track, turns on Auto
    removal (background removal) and places that track above every effect track playing then (and above_tracks,
    e.g. a fireworks overlay), but below text and graphics. Avoid effects that zoom the frame (Snowy Flurry):
    the zoomed scene shows a second, larger speaker behind the cut-out. The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        segment_id: The speaker's clip (usually on the main track).
        start_s: Only from this time (timeline s).
        end_s: Only until this time.
        above_tracks: Extra track indexes the cut-out must sit above (overlay videos like fireworks).
    """
    return _edit(draft, lambda d: clayers.cutout(d, segment_id, start_s, end_s, above_tracks))


@mcp.tool(name="capcut_export_check", annotations=READ_ONLY)
def capcut_export_check(draft: str, resolution: str = "1080P", bitrate: str | int | None = None,
                        output_path: str | None = None, timeline: str | None = None) -> dict[str, Any]:
    """Check before exporting whether the render fits this Mac: free space on the internal disk (swap lives there:
    on 29/11/2026 a 4K export with 9.8 GB free froze the Mac until it reset) and at the destination, swap already
    in use, big apps running, upscaling (exporting larger than the project canvas), and what makes the project
    heavy (video layers at once, 4K sources, Enhance / stabilise / background removal). Returns risk low / medium /
    high, the reasons and what to do first. Reads only.

    Args:
        draft: Draft name or id.
        resolution: Planned export resolution: 480P, 720P, 1080P, 2K, 4K, 8K.
        bitrate: Planned Custom bitrate in Kbps (for the file size estimate).
        output_path: Where the file will go (to check its free space); default the shoot's folder.
        timeline: Optional timeline tab name or id to inspect (default: active timeline).
    """
    try:
        folder = _resolve(draft)
        if timeline is not None and str(timeline).strip():
            info, tab = ctim.resolve_timeline_info(folder, timeline)
            d = cw.Draft.__new__(cw.Draft)
            d.folder = folder
            d.info_path = cw.draft_file(folder)
            d.data = info
        else:
            d = cw.Draft(folder)
            tab = None
        dest = output_path
        if not dest:
            proj = _project_folder(d.data, _meta_name(folder) or folder.name)
            dest = str(proj) if proj else None
        kb = int(bitrate) if bitrate is not None and str(bitrate).isdigit() else None
        res = cxp.check(d, resolution, kb, str(Path(dest).expanduser()) if dest else None)
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}
    res["draft"] = folder.name
    if tab:
        res["timeline"] = tab["name"]
    return res


@mcp.tool(name="capcut_export_parts", annotations=WRITE)
@_ui_locked
def capcut_export_parts(
    draft: str,
    parts: int | None = None,
    output_path: str | None = None,
    resolution: str = "1080P",
    fps: float | None = None,
    format: str = "mp4",
    codec: str = "H.264",
    bitrate: str | int = "Recommended",
    switch: bool = False,
    overwrite: bool = False,
    keep_parts: bool = False,
    dry_run: bool = False,
    qc: bool = False,
) -> dict[str, Any]:
    """Export a long or heavy project in parts and join them, so each CapCut render is short and needs less memory
    (use when capcut_export_check says the risk is high, or an export froze / crashed). Splits at main-track cuts
    without a transition, near equal lengths, crossing as few other items as possible; each part is a temporary
    copy of the draft trimmed to its range (zz_part_*), exported with the same settings, then joined with ffmpeg
    (video copied, sound re-encoded once) and checked against the project length. Temporary drafts go to the
    Trash. Quits CapCut between steps (switch=true if another project is open). Same naming as capcut_export.
    If a part fails, call again with the same arguments: finished parts are reused (reused: true) as long as the
    project, its media and the settings are unchanged.

    Args:
        draft: Draft name or id.
        parts: Number of parts; default one per ~2 minutes (at least 2).
        output_path: As capcut_export (file or folder; default the shoot's edit/ folder, <project>_vN).
        resolution: As capcut_export.
        fps: As capcut_export.
        format: mp4 or mov.
        codec: As capcut_export.
        bitrate: As capcut_export (Kbps number for Custom).
        switch: Allow closing another open project.
        overwrite: Replace an existing output file.
        qc: Check the final joined file for picture, audio and settings issues.
        keep_parts: Keep the part files next to the output.
        dry_run: Only report where it would split and where the file goes.
    """
    import math
    timer = Timings()
    try:
        folder = _resolve(draft)
        timer.lap("resolve_s")
        source_report = _source_preflight(folder, dry_run)
        timer.lap("source_preflight_s")
        d = cw.Draft(folder)
        info = d.data
        fmt = format.lower().strip(".")
        out, how = _export_target(folder, info, output_path, None, None, None, fmt, overwrite, True)
        total = int(info.get("duration") or 0) / 1e6
        rr = cw.export_range_of(info)  # In / Out marked in CapCut: only that span is the video
        lo, hi = (rr[0] / 1e6, min(total, rr[1] / 1e6)) if rr else (0.0, total)
        n = int(parts) if parts else max(2, math.ceil((hi - lo) / 120))
        cuts = cxp.cut_points(d, n, (int(lo * 1e6), int(hi * 1e6)) if rr else None)
    except (DraftError, cw.WriteError) as e:
        return {"error": str(e)}
    if not cuts:
        return {"error": "No clean place to split (no main-track cut without a transition); export it whole."}
    bounds = [lo] + cuts + [hi]
    total = hi - lo
    plan = [{"part": i + 1, "start_s": round(a, 3), "end_s": round(b, 3)} for i, (a, b) in enumerate(zip(bounds, bounds[1:]))]
    timer.lap("plan_s")
    if dry_run:
        return {"dry_run": True, "file": str(out), "parts": plan, **source_report, "timings": timer.report()}
    cur = cui.open_project_folder() if cui.capcut_pids() else None
    if cur and Path(cur) != folder and not switch:
        return {"error": f"CapCut has another project open ('{Path(cur).name}'); pass switch=true to close it."}
    if cui.capcut_pids():
        cui.quit_capcut()
    tmpdir = out.parent / f".{out.stem}_parts"
    tmpdir.mkdir(parents=True, exist_ok=True)
    made, files, errors = [], [], []
    blocker = None
    key = cxp.parts_key(d, [resolution, fps, fmt, codec, bitrate])
    state = cxp.load_parts(tmpdir)
    for name in state.get("temporary_projects") or []:  # copies an interrupted run could not clean up
        left = folder.parent / name
        if name.startswith("zz_part") and left.is_dir():
            try:
                cw.trash_draft(left)
            except Exception as ex:  # noqa: BLE001
                errors.append({"cleanup": name, "error": str(ex)[:120]})
    for p in plan:
        row = cxp.finished_part(state, key, p)
        if row:
            p.update(file=row["file"], exported_s=row.get("exported_s"), reused=True)
    todo = [p for p in plan if not p.get("reused")]
    state = {"key": key, "temporary_projects": [],
             "done": {str(p["part"]): state["done"][str(p["part"])] for p in plan if p.get("reused")}}
    cxp.save_parts(tmpdir, state)
    try:
        for p in todo:
            name = f"zz_part{p['part']}_{folder.name}"[:60]
            r = cw.duplicate_draft(folder, name)
            pf = Path(r["folder"]) if isinstance(r, dict) and r.get("folder") else folder.parent / name
            made.append(pf)
            state["temporary_projects"].append(pf.name)
            cxp.save_parts(tmpdir, state)
            dd = cw.Draft(pf)
            cxp.trim_to(dd, p["start_s"], p["end_s"])
            dd.save()
        timer.lap("prepare_parts_s")
        for p, pf in zip(todo, made):
            e = capcut_export(draft=pf.name, output_path=str(tmpdir), name=f"part{p['part']}", version=False,
                              overwrite=True, resolution=resolution, fps=fps, format=fmt, codec=codec, bitrate=bitrate,
                              switch=True, check_sources=False)
            if not e.get("ok"):
                if e.get("error_code") == "CAPCUT_POPUP_BLOCKED":
                    blocker = {**e, "part": p["part"]}
                errors.append({"part": p["part"], "error": e.get("error")})
                break
            p["file"] = e["file"]
            p["exported_s"] = e.get("duration_s")
            p["timings"] = e.get("timings", {})
            state["done"][str(p["part"])] = {"start_s": p["start_s"], "end_s": p["end_s"], "file": e["file"],
                                             "size": Path(e["file"]).stat().st_size, "exported_s": e.get("duration_s")}
            cxp.save_parts(tmpdir, state)
        files = [p["file"] for p in plan if p.get("file")]
        timer.lap("export_parts_s")
    finally:
        if blocker is None:
            if cui.capcut_pids():
                cui.quit_capcut()
            for pf in made:
                try:
                    cw.trash_draft(pf)
                except Exception as ex:  # noqa: BLE001
                    errors.append({"cleanup": pf.name, "error": str(ex)[:120]})
    resume = "Call again with the same arguments: finished parts are reused, only the rest is rendered."
    if blocker is not None:
        return {**blocker, "parts": plan, "part_files_in": str(tmpdir), "resume": resume,
                "temporary_projects": [folder.name for folder in made], "timings": timer.report()}
    timer.lap("cleanup_parts_s")
    if len(files) != len(plan):
        return {"error": "A part failed to export; nothing was joined.", "parts": plan, "errors": errors,
                "part_files_in": str(tmpdir), "resume": resume}
    cxp.join(files, str(out))
    (tmpdir / cxp.PARTS_STATE).unlink(missing_ok=True)  # complete: the next export starts fresh
    timer.lap("join_s")
    import shutil as _sh
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration,size", "-of", "json", str(out)],
                           capture_output=True, text=True)
    fmeta = json.loads(probe.stdout or "{}").get("format", {})
    dur = round(float(fmeta.get("duration", 0)), 3)
    if not keep_parts:
        _sh.rmtree(tmpdir, ignore_errors=True)
    res = {"ok": True, "file": str(out), **how, **source_report, "parts": plan, "duration_s": dur, "project_duration_s": round(total, 3),
           "size_mb": round(int(fmeta.get("size", 0)) / 1e6, 1)}
    if abs(dur - total) > 0.2:
        res["warning"] = f"Joined file is {dur:.2f}s, the project {total:.2f}s; check the joins."
    timer.lap("probe_and_cleanup_s")
    if qc:
        expected_fps = float(_fps_option(float(fps if fps is not None else info.get("fps") or 30)).removesuffix("fps"))
        res["qc"] = _export_qc(out, info, resolution, expected_fps, total)
        timer.lap("qc_s")
    if errors:
        res["cleanup_errors"] = errors
    res["timings"] = timer.report()
    return res


@mcp.tool(name="capcut_validate", annotations=READ_ONLY)
def capcut_validate(draft: str, refresh_profile: bool = False) -> dict[str, Any]:
    """Check a draft for values CapCut itself never writes (learned from every draft on this Mac) and for broken
    structure (missing materials, overlapping clips on one track, keyframes outside their clip). CapCut does not
    reject odd values: some make it quit 10-70 s after the project opens with no crash report (e.g. a shape
    shadow blur). Every write tool already runs this and adds a "check" warning when an edit introduces a new
    problem; call it directly to check a whole draft, e.g. one written by a script or an older version.

    Args:
        draft: Draft name or id.
        refresh_profile: Rebuild the profile of CapCut's values from all drafts on this Mac (about 20 s); do it
            after CapCut updates or after making drafts with features not used before.
    """
    try:
        folder = _resolve(draft)
        data = json.loads((cw.draft_file(folder)).read_text(encoding="utf-8"))
    except (DraftError, OSError, ValueError) as e:
        return {"error": str(e)}
    res = cval.validate(data, build=refresh_profile)
    res["draft"] = folder.name
    if not res["ok"]:
        res["next"] = ("Fix or remove the listed items; if a value was checked in CapCut and is fine, add its field "
                       "to templates/validate_allow.json. capcut_open_and_watch confirms whether CapCut stays up.")
    return res


@mcp.tool(name="capcut_open_and_watch", annotations=READ_ONLY)
@_ui_locked
def capcut_open_and_watch(draft: str, seconds: float = 90.0, scrub: bool = True, switch: bool = False,
                          auto_relink: bool = False, dismiss_popups: bool = True) -> dict[str, Any]:
    """Open a project in CapCut and watch it for a while to be sure CapCut does not quit on it (bad values can make
    CapCut quit 10-70 s after opening, with no crash report and only "Cannot read the player timecode" in the
    preview). With scrub, the player is moved through the whole timeline so every part gets drawn. Use it after
    writing new kinds of content into a draft, instead of watching CapCut by hand.

    Args:
        draft: Draft name or id.
        seconds: How long to watch (30-300).
        scrub: Seek through the timeline while watching (draws every part of the project).
        switch: Allow closing another open project first (CapCut saves it).
        auto_relink: Automatically relink missing media before opening (default False).
        dismiss_popups: Automatically dismiss blocking 'Link media' / 'Version update' popups (default True).
    """
    seconds = max(30.0, min(float(seconds), 300.0))
    try:
        folder = _resolve(draft)
    except DraftError as e:
        return cui.error_result(e)
    lint = cval.validate(json.loads((cw.draft_file(folder)).read_text(encoding="utf-8")))
    t0 = time.monotonic()
    try:
        open_res = _open_in_editor(folder, switch, auto_relink=auto_relink, dismiss_popups=dismiss_popups)
    except (cui.UIError, cw.WriteError) as e:
        if not cui.capcut_pids():
            return {"stable": False, "quit_after_s": round(time.monotonic() - t0, 1), "while": "opening",
                    "detail": str(e), "lint": lint}
        return cui.error_result(e)
    info = json.loads((cw.draft_file(folder)).read_text(encoding="utf-8"))
    fps = float(info.get("fps") or 30)
    dur = int(info.get("duration") or 0) / 1e6
    times = [dur * f for f in (0.05, 0.25, 0.5, 0.75, 0.95, 0.15, 0.35, 0.6, 0.85)] if dur > 0 else []
    seeks, i = 0, 0
    while time.monotonic() - t0 < seconds:
        if not cui.capcut_pids():
            return {"stable": False, "quit_after_s": round(time.monotonic() - t0, 1), "seeks": seeks,
                    "detail": "CapCut quit while the project was open.", "lint": lint,
                    "next": "Restore the last backup (capcut_restore_backup) or remove the items lint lists."}
        if scrub and times:
            try:
                cui.seek(times[i % len(times)], fps, dismiss_popups_on_stuck=dismiss_popups)
                seeks += 1
            except cui.PopupBlocked as exc:
                return cui.error_result(exc)
            except Exception:  # noqa: BLE001 - a failed seek is checked by the next liveness test
                pass
            i += 1
            time.sleep(4)
        else:
            time.sleep(3)
    still = bool(cui.capcut_pids())
    out_w: dict[str, Any] = {"stable": still, "watched_s": round(time.monotonic() - t0, 1), "seeks": seeks,
                            "open_project": Path(cui.open_project_folder() or "").name if still else None, "lint": lint}
    if open_res.get("dismissed_popups"):
        out_w["dismissed_popups"] = open_res["dismissed_popups"]
    return out_w


@mcp.tool(name="capcut_audio_fix", annotations=WRITE)
def capcut_audio_fix(
    draft: str,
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
    dry_run: bool = False,
) -> dict[str, Any]:
    """Fix the sound levels the way capcut_audio_check suggests, by changing clip volumes (and their volume
    keyframes): 1) even out the voice clips (each take to the same loudness, at most +-voice_range_db), 2) pull
    down sound effects that are much louder than the voice, 3) optionally duck background music under speech
    with eased KFTypeVolume keyframes (-duck_db when talking, smoothly lifted in pauses), 4) one gain on every
    clip so the whole video reaches target_lufs (-14 for TikTok / Reels / Shorts / YouTube). Measures before
    and after (rebuilt mix, within ~1 LU of CapCut's export). Takes ~5-20 s. The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        target_lufs: Loudness of the whole video.
        level_voice: Even out the loudness of the voice clips.
        voice_range_db: Largest change per voice clip when evening out.
        fix_sfx: Lower sound effects peaking more than sfx_over_voice_lu above the voice.
        sfx_over_voice_lu: How far over the voice a sound effect may peak.
        kinds: Override clip classification {segment_id: "voice" | "music" | "sfx" | "other"}.
        duck_music: Duck background music under speech with eased volume keyframes. Off by default (the Vietmap
            edits set music levels by hand); turn on only when asked.
        duck_db: How many dB to lower music under speech (default 10.0).
        duck_fade_s: Fade duration in/out of each duck in seconds (default 0.35).
        duck_hold_s: Bridge speech pauses shorter than this so music stays down smoothly (default 0.7).
        duck_overwrite: Replace volume keyframes a music clip already has (hand-made fades, an earlier duck);
            otherwise such clips are left alone and listed in notes.
        dry_run: Work everything out and report, but write nothing.
    """
    if dry_run:
        try:
            d = cw.Draft(_resolve(draft))
            res = cacheck.fix_draft(
                d, target_lufs, level_voice, voice_range_db, fix_sfx, sfx_over_voice_lu, kinds,
                duck_music=duck_music, duck_db=duck_db, duck_fade_s=duck_fade_s, duck_hold_s=duck_hold_s,
                duck_overwrite=duck_overwrite,
            )
        except (DraftError, cw.WriteError, cacheck.CheckError) as e:
            return {"error": str(e)}
        res["dry_run"] = True
        return res

    def run(d: cw.Draft) -> dict[str, Any]:
        try:
            return cacheck.fix_draft(
                d, target_lufs, level_voice, voice_range_db, fix_sfx, sfx_over_voice_lu, kinds,
                duck_music=duck_music, duck_db=duck_db, duck_fade_s=duck_fade_s, duck_hold_s=duck_hold_s,
                duck_overwrite=duck_overwrite,
            )
        except cacheck.CheckError as e:
            raise cw.WriteError(str(e))
    return _edit(draft, run)


def _fmt_srt_time(us: int, sep: str) -> str:
    ms = max(0, int(round(us / 1000)))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms_rem = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms_rem:03d}"


@mcp.tool(name="capcut_export_subtitles", annotations=WRITE)
def capcut_export_subtitles(
    draft: str,
    output_path: str | None = None,
    format: str = "srt",
    track_index: int | str | None = None,
    only_captions: bool = False,
    include_hidden: bool = False,
    timeline: str | None = None,
    overwrite: bool = True,
) -> dict[str, Any]:
    """Export text/caption cues on a CapCut timeline to .srt, .vtt, or plain .txt (or return inline when
    output_path is omitted). Read-only on the draft: works even while CapCut is open and supports any
    timeline tab via timeline="...".

    Args:
        draft: Draft name or id.
        output_path: Destination file path (.srt / .vtt / .txt). Omit to return the subtitle text inline.
        format: "srt" (default), "vtt", or "txt".
        track_index: Optional text track index, name, or id; omit to export from all visible text tracks.
        only_captions: Keep only auto-caption/subtitle segments (material type="subtitle" or word timing).
        include_hidden: Also include hidden tracks or visible=False segments (default False).
        timeline: Optional timeline tab name or id (default: active timeline).
        overwrite: Replace output_path if it already exists (default True).
    """
    try:
        fmt = (format or "srt").strip().lower().lstrip(".")
        if fmt not in ("srt", "vtt", "txt"):
            return {"error": "format must be 'srt', 'vtt', or 'txt'."}
        folder = _resolve(draft)
        data, tl_meta = ctim.resolve_timeline_info(folder, timeline)
        tracks = data.get("tracks") or []

        target_ti: int | None = None
        if track_index is not None:
            if isinstance(track_index, int) and not isinstance(track_index, bool):
                target_ti = track_index
            else:
                q = str(track_index).strip()
                if q.lstrip("-").isdigit():
                    target_ti = int(q)
                else:
                    ql = q.lower()
                    for ti, tr in enumerate(tracks):
                        if (tr.get("id") or "").lower() == ql or (tr.get("name") or "").strip().lower() == ql:
                            target_ti = ti
                            break
            if target_ti is None or not 0 <= target_ti < len(tracks):
                return {"error": f"Track '{track_index}' not found."}

        idx = _material_index(data)
        cues: list[dict[str, Any]] = []
        for ti, t in enumerate(tracks):
            if target_ti is not None and ti != target_ti:
                continue
            if not include_hidden and (int(t.get("attribute") or 0) & 2):
                continue
            for s in t.get("segments") or []:
                if not include_hidden and s.get("visible") is False:
                    continue
                kind, m = idx.get(s.get("material_id"), (None, None))
                if kind != "texts" or not m:
                    continue
                if only_captions and m.get("type") != "subtitle" and not (m.get("words") or {}).get("text"):
                    continue
                txt = _text_of(m).strip()
                if not txt:
                    continue
                tr = s.get("target_timerange") or {}
                start_us = int(tr.get("start") or 0)
                dur_us = int(tr.get("duration") or 0)
                if dur_us <= 0:
                    continue
                cues.append({
                    "track": ti,
                    "start_us": start_us,
                    "end_us": start_us + dur_us,
                    "start_s": round(start_us / US, 3),
                    "end_s": round((start_us + dur_us) / US, 3),
                    "text": txt,
                })
        cues.sort(key=lambda c: (c["start_us"], c["track"]))

        if fmt == "srt":
            content = "\n\n".join(
                f"{i}\n{_fmt_srt_time(c['start_us'], ',')} --> {_fmt_srt_time(c['end_us'], ',')}\n{c['text']}"
                for i, c in enumerate(cues, 1)
            )
            if content:
                content += "\n"
        elif fmt == "vtt":
            body = "\n\n".join(
                f"{_fmt_srt_time(c['start_us'], '.')} --> {_fmt_srt_time(c['end_us'], '.')}\n{c['text']}"
                for c in cues
            )
            content = "WEBVTT\n\n" + (body + "\n" if body else "")
        else:
            content = "\n".join(c["text"] for c in cues) + ("\n" if cues else "")

        dur_s = round(max((c["end_us"] for c in cues), default=0) / US, 3)
        out_res: dict[str, Any] = {
            "ok": True,
            "draft": folder.name,
            "timeline": tl_meta["name"] if tl_meta else None,
            "format": fmt,
            "count": len(cues),
            "duration_s": dur_s,
        }
        if output_path:
            dest = Path(output_path).expanduser()
            if dest.exists() and not overwrite:
                return {"error": f"{dest} already exists; pass overwrite=true or another output_path."}
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            out_res["file"] = str(dest)
            out_res["preview"] = [{"start_s": c["start_s"], "end_s": c["end_s"], "text": c["text"]} for c in cues[:10]]
        else:
            out_res["content"] = content
        return out_res
    except (DraftError, cw.WriteError, OSError) as e:
        return {"error": str(e)}


@mcp.tool(name="capcut_export_audio", annotations=WRITE)
def capcut_export_audio(
    draft: str,
    output_path: str,
    stem: str = "voice",
    format: str | None = None,
    sample_rate: int = 48000,
    kinds: dict[str, str] | None = None,
    timeline: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Export the cut timeline audio (e.g. just the dialogue/voice stem for external noise cleanup, or mix /
    music / sfx / all stems) rebuilt with ffmpeg matching CapCut's cuts, speeds, fades, and keyframes.
    Read-only on the draft: works even while CapCut is open and supports any timeline tab via timeline="...".

    Args:
        draft: Draft name or id.
        output_path: Destination file path (.wav, .mp3, .m4a, .aac, .flac) or folder when stem="all".
        stem: Which stem to export: "voice" (default), "mix", "music", "sfx", "other", or "all".
        format: Audio format ("wav", "mp3", "m4a", "aac", "flac"); inferred from output_path suffix if omitted.
        sample_rate: Output sample rate in Hz (default 48000).
        kinds: Override clip classification {segment_id: "voice" | "music" | "sfx" | "other"}.
        timeline: Optional timeline tab name or id (default: active timeline).
        overwrite: Replace existing file(s) if present (default False).
    """
    try:
        folder = _resolve(draft)
        data, tl_meta = ctim.resolve_timeline_info(folder, timeline)
        d = cw.Draft.__new__(cw.Draft)
        d.folder = folder
        d.info_path = cw.draft_file(folder)
        d.data = data
        res = cacheck.export_audio(
            d, output_path, stem=stem, fmt=format, sample_rate=sample_rate, kinds=kinds, overwrite=overwrite
        )
        res["draft"] = folder.name
        if tl_meta:
            res["timeline"] = tl_meta["name"]
        return res
    except (DraftError, cw.WriteError, cacheck.CheckError, OSError) as e:
        return {"error": str(e)}


@mcp.tool(name="capcut_insert_broll", annotations=WRITE)
def capcut_insert_broll(
    draft: str,
    items: list[dict[str, Any]],
    mode: str = "main",
    transition: str | None = "auto",
    transition_s: float = 0.4,
    woosh: str | list[str | dict[str, Any]] | None = "Woosh",
    fill: bool = True,
    lead_s: float = 0.1,
    tail_s: float = 0.3,
    min_score: float = 0.6,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Cut to B-roll when the speaker says something (Vietmap TikTok style). Each item names a B-roll file and
    either a phrase (found in the draft's audio with Whisper, like capcut_find_words) or at_s. In mode "main"
    the B-roll replaces the MC picture on the main track for that span: the MC clip's sound is first moved to an
    audio track (so the voice never drops), the span is cut out and the B-roll put in, muted and filling the frame;
    each MC <-> B-roll cut gets a transition (auto: Pull in, Swoosh Left, Left, Pull the screen left in turn, never
    Wave Left) and a Woosh 0.24 s before it; B-roll next to B-roll is a straight cut. Mode "overlay" puts the B-roll
    on a track above instead (nothing cut, fade in / out). One write; run capcut_preview_grid afterwards.
    The draft must not be open in CapCut.

    Args:
        draft: Draft name or id.
        items: [{"path": "/…/broll.mp4", "phrase": "màn hình trung tâm", "source_start_s": 2.0,
            "duration_s": 2.4, "lead_s": 0.1, "occurrence": 1}] or with "at_s" instead of phrase. Without duration_s
            the B-roll lasts until tail_s after the phrase ends (at least 1.2 s); it never runs past the MC clip.
        mode: "main" (replace the picture on the main track) or "overlay".
        transition: "auto", a transition name, or None for straight cuts.
        transition_s: Transition length.
        woosh: Library sound before each transitioned cut (None for none). A list is used in turn, so that the same
            sound does not come back at every cut: ["Woosh", {"name": "Swish", "before_s": 0.15}]. before_s: how long
            before the cut it starts (default 0.24, right for "Woosh"); its loudest point should fall on the cut.
        fill: Scale the B-roll to fill the frame (a landscape clip in a 9:16 project is cropped, not letterboxed).
        lead_s: Start the B-roll this long before the phrase's first word.
        tail_s: Keep it this long after the phrase's last word.
        min_score: Phrase match threshold (0..1).
        dry_run: Find the phrases and report the spans, write nothing.
    """
    hits: dict[int, dict[str, Any]] = {}
    missing = []
    for i, it in enumerate(items or []):
        if it.get("phrase") and it.get("at_s") is None:
            r = capcut_find_words(draft=draft, phrase=it["phrase"], min_score=min_score)
            if r.get("error"):
                return r
            allh = r.get("hits") or []
            best = max((h.get("match", 0) for h in allh), default=0)
            # occurrences = the good matches in time order (a weaker look-alike must not count as the first)
            hs = sorted([h for h in allh if h.get("match", 0) >= best - 0.08], key=lambda h: h["start_s"])
            n = int(it.get("occurrence") or 1)
            if len(hs) >= n:
                hits[i] = hs[n - 1]
            else:
                missing.append({"item": i, "phrase": it["phrase"], "found": len(hs)})
    if missing:
        return {"error": "Some phrases were not found in the audio.", "missing": missing,
                "next": "Check the wording against capcut_find_words, lower min_score, or give at_s."}
    if not items:
        return {"error": "items is empty."}
    if dry_run:
        try:
            d = cw.Draft(_resolve(draft))
            spans = cbroll.plan(d, items, hits, lead_s, tail_s)
        except (DraftError, cw.WriteError) as e:
            return {"error": str(e)}
        return {"dry_run": True, "spans": [{"item": sp["i"], "start_s": sp["t0"] / 1e6, "end_s": sp["t1"] / 1e6,
                                            "file": sp["path"], "said": sp.get("_said"), "match": sp.get("_match")}
                                           for sp in spans]}
    return _edit(draft, lambda d: cbroll.insert(d, items, hits, mode=mode, transition=transition,
                                                transition_s=transition_s, woosh=woosh, fill=fill, lead_s=lead_s,
                                                tail_s=tail_s))


@mcp.tool(name="capcut_wait_closed", annotations=READ_ONLY)
def capcut_wait_closed(draft: str | None = None, timeout_s: float = 300, poll_s: float = 2.0) -> dict[str, Any]:
    """Wait (without touching CapCut) until it is safe to write: with draft, until that project is no longer open
    in CapCut's editor (the user went back to the home screen, opened another project or quit); without draft,
    until CapCut has quit. Also waits for another Claude session that is driving CapCut's window or writing this
    draft. Use it instead of asking the user to tell you when they are done, or instead of quitting CapCut.

    Args:
        draft: Draft name or id to wait for; omit to wait for CapCut to quit completely.
        timeout_s: Give up after this many seconds (max 1800).
        poll_s: Seconds between checks.
    """
    try:
        folder = _resolve(draft) if draft else None
    except DraftError as e:
        return {"error": str(e)}
    timeout_s = max(0.0, min(float(timeout_s), 1800.0))
    t0 = time.monotonic()
    waited_for: set[str] = set()
    while True:
        running = cw.capcut_running()
        open_now = cw.open_draft_folders() if running else []
        if folder is None:
            blocked = running
            if blocked:
                waited_for.add("CapCut running")
        else:
            blocked = str(folder) in open_now
            if blocked:
                waited_for.add("draft open in CapCut")
            else:
                h = clock.draft_lock(folder).holder()
                if h and h.get("pid") != os.getpid():
                    blocked = True
                    waited_for.add("another session writing it")
        if not blocked:
            ui = clock.UI.holder()
            if ui and ui.get("pid") != os.getpid():
                blocked = True
                waited_for.add(f"another session using CapCut's window ({ui.get('what')})")
        waited = round(time.monotonic() - t0, 1)
        if not blocked:
            return {"ready": True, "waited_s": waited, "waited_for": sorted(waited_for), "capcut_running": running,
                    "open_projects": [Path(f).name for f in open_now]}
        if waited >= timeout_s:
            return {"ready": False, "waited_s": waited, "blocked_by": sorted(waited_for),
                    "capcut_running": running, "open_projects": [Path(f).name for f in open_now]}
        time.sleep(max(0.5, min(float(poll_s), 30.0)))


@mcp.tool(name="capcut_sessions", annotations=READ_ONLY)
def capcut_sessions() -> dict[str, Any]:
    """Show what other Claude sessions are doing with CapCut: who drives CapCut's window now, which drafts are
    being written, which drafts other sessions edited in the last 15 minutes, and which project the user has open.
    Pick a draft nobody else is touching before starting a long edit."""
    out = clock.status()
    running = cw.capcut_running()
    out["capcut_running"] = running
    out["open_in_capcut"] = [Path(f).name for f in cw.open_draft_folders()] if running else []
    return out


@mcp.tool(name="capcut_ui_screenshot", annotations=READ_ONLY)
def capcut_ui_screenshot(area: str | None = None, max_size: int = 1600) -> Any:
    """Capture CapCut's main window (even if it is behind other windows) and return the image, to see where
    things are before/after scrolling. Needs Screen Recording for CapCutHelper.

    Args:
        area: Crop to one part of the default layout: window, toolbar, media (library panel: media,
            stickers, effects, transitions, filters...), library_categories, properties (right-hand
            inspector), player, timeline. Omit for the whole window.
        max_size: Longest side of the returned image in pixels.
    """
    try:
        return _ui_payload({"ok": True}, cui.capture(area, max_size))
    except (cui.UIError, OSError) as e:
        return {"error": str(e)}


@mcp.tool(name="capcut_ui_scroll", annotations=WRITE)
@_ui_locked
def capcut_ui_scroll(
    direction: str,
    amount: float = 300,
    area: str = "properties",
    x: float | None = None,
    y: float | None = None,
    style: str = "trackpad",
    activate: bool = True,
    restore_focus: bool = True,
    screenshot: bool = True,
    dismiss_popups: bool = True,
) -> Any:
    """Scroll a part of CapCut's UI up, down, left or right, to reach tools/sections/items that are out of
    view (inspector sections, sticker/effect lists, the timeline). This does NOT edit the project.
    Needs Accessibility (and Screen Recording for the screenshot) for CapCutHelper; see capcut_ui_status.

    CapCut only reacts to scrolling while it is the front app, so by default it is brought to the front for
    the scroll, then the app that was in front gets focus back and the mouse pointer goes back where it was.
    Don't move the mouse during the scroll (about half a second).

    Args:
        direction: up, down, left or right (direction you want to move through the content: "down" shows
            what is below).
        amount: Distance in points (about one screen pixel each); 300 is roughly a third of a panel.
        area: Where to scroll, in the default layout: properties (inspector), media (library list),
            library_categories, timeline, player, toolbar, window. Ignored if x and y are given.
        x: Exact point to scroll at, as a fraction of the CapCut window width (0 = left, 1 = right).
        y: Exact point as a fraction of the window height (0 = top, 1 = bottom).
        style: "trackpad" (default; the only kind CapCut accepts, tested in CapCut 9.8), "wheel" or "both".
        activate: Bring CapCut to the front first (needed: without it CapCut ignores the scroll).
        restore_focus: Give focus back to the app that was in front before.
        screenshot: Return a screenshot of the scrolled area afterwards.
        dismiss_popups: Automatically dismiss any blocking popup before scrolling.
    """
    try:
        res = cui.scroll(direction, amount, area, x, y, style, activate, restore_focus, dismiss_popups=dismiss_popups)
        shot = None
        if screenshot:
            time.sleep(0.35)
            shot = cui.capture(area if x is None and y is None else None)
        return _ui_payload(res, shot)
    except (cui.UIError, OSError) as e:
        return cui.error_result(e)


@mcp.tool(name="capcut_list_markers", annotations=READ_ONLY)
def capcut_list_markers(draft: str, timeline: str | None = None) -> dict[str, Any]:
    """List native CapCut timeline markers. Pass a tab name or id, or omit for the active tab."""
    try:
        info, tab = ctim.resolve_timeline_info(_resolve(draft), timeline)
        return {"timeline": tab, "markers": [crev.marker_row(item) for item in crev.markers(info)]}
    except (DraftError, cw.WriteError, OSError, ValueError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_edit_marker", annotations=WRITE)
def capcut_edit_marker(draft: str, action: str, marker_id: str | None = None,
                       time_s: float | None = None, title: str | None = None,
                       color: str | None = None, timeline: str | None = None) -> dict[str, Any]:
    """Add, update or delete a native timeline marker. Add needs time_s and title (the visible note);
    update/delete need marker_id from capcut_list_markers. Optional color is #RRGGBB.
    Time snaps to the tab's frame rate. The project must be closed in CapCut."""
    try:
        folder = _resolve(draft)
        if _BATCH:
            if folder != _BATCH["folder"]:
                return {"error": "Every op in a batch must edit the batch's draft."}
            if timeline is not None and str(timeline).strip():
                _, tab = ctim.resolve_timeline_info(folder, timeline)
                if tab and not tab["is_main"]:
                    return {"error": "capcut_edit_marker inside capcut_batch only supports the active timeline."}
            result = crev.edit_marker(_BATCH["d"].data, action, marker_id, time_s, title, color)
            return {"draft": folder.name, **result}
        with clock.draft_lock(folder).hold(f"editing marker on {folder.name}", 60):
            cw.ensure_closed(folder)
            info, tab = ctim.resolve_timeline_info(folder, timeline)
            result = crev.edit_marker(info, action, marker_id, time_s, title, color)
            if tab is None or tab["is_main"]:
                d = cw.Draft(folder)
                d.data = info
                backup = d.save()
                backup_fields = {"backup": backup}
            else:
                file = ctim._tl_info_path(folder, tab["id"])
                import shutil
                backup_dir = cw.BACKUPS / folder.name / "timelines" / tab["id"]
                backup_dir.mkdir(parents=True, exist_ok=True)
                stamp = time.strftime("%Y%m%d-%H%M%S")
                tab_backup = backup_dir / f"{stamp}_{time.time_ns()}_draft_info.json"
                shutil.copy2(file, tab_backup)
                ctim._write_json_atomic(file, info)
                cw._prune_backups(backup_dir)
                backup_fields = {"timeline_backup": str(tab_backup)}
            clock.note_write(folder, "capcut_edit_marker")
        return {"draft": folder.name, "timeline": tab, **result, **backup_fields}
    except (DraftError, cw.WriteError, clock.LockBusy, OSError, ValueError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_compare_timelines", annotations=READ_ONLY)
def capcut_compare_timelines(draft: str, before: str, after: str,
                             offset: int = 0, limit: int = 100) -> dict[str, Any]:
    """Compare two tabs by name or id. Lists added, removed and modified segments with timeline times and
    before/after fields. Matches IDs first, then unique matching media paths or text when IDs differ."""
    if offset < 0 or not 1 <= limit <= 500:
        return {"error": "Use offset >= 0 and limit 1..500."}
    try:
        folder = _resolve(draft)
        old, base = ctim.resolve_timeline_info(folder, before)
        new, target = ctim.resolve_timeline_info(folder, after)
        changes = crev.compare(old, new)
        settings = {key: {"before": old.get(key), "after": new.get(key)}
                    for key in ("canvas_config", "fps") if old.get(key) != new.get(key)}
        if old.get("duration") != new.get("duration"):
            settings["duration_s"] = {"before": _sec(old.get("duration")), "after": _sec(new.get("duration"))}
        return {"draft": folder.name, "before": base, "after": target, "settings": settings,
                "total": len(changes), "offset": offset, "has_more": offset + limit < len(changes),
                "changes": changes[offset:offset + limit]}
    except (DraftError, cw.WriteError, OSError, ValueError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_hook_check", annotations=READ_ONLY)
def capcut_hook_check(draft: str, until_s: float = 5.0, repeat_s: float = 5.0,
                      timeline: str | None = None) -> dict[str, Any]:
    """Check the opening of a short video (the hook). Reads the edit, not the picture: movement inside the footage is
    not seen, so look at a flagged second with capcut_preview_grid before changing it. Changes nothing.

    seconds: what changes in each second: cut, overlay, sticker, effect, animation, zoom, move, turn, fade, mask,
    speed ramp, text. A slow drift (under 5% zoom in the second) and a split of one shot do not count.
    Issues:
        nothing_changes / text_only: a second without any change / where only words change.
        silent_start: no sound in the first 0.2 s. no_effect_sound: no sound effect starts in the first 2 s.
        effect_repeated: the same sound file again within repeat_s (hits up to 0.3 s apart, like typing, are one).

    Args:
        draft: Draft name or id.
        until_s: How much of the opening to check (1-60 s).
        repeat_s: Shortest time before the same effect may come back.
        timeline: Timeline name or id; default: the active one.
    """
    try:
        folder = _resolve(draft)
        data, tl_meta = ctim.resolve_timeline_info(folder, timeline)
        d = cw.Draft.__new__(cw.Draft)
        d.folder, d.info_path, d.data = folder, cw.draft_file(folder), data
        return {"draft": folder.name, **({"timeline": tl_meta["name"]} if tl_meta else {}),
                **chook.check(d, until_s, repeat_s)}
    except (DraftError, cw.WriteError, cacheck.CheckError, OSError, ValueError, KeyError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_review_edits", annotations=READ_ONLY)
def capcut_review_edits(draft: str, before: str | None = None, changes_limit: int = 40) -> dict[str, Any]:
    """After someone edited the project by hand in CapCut: compare it with the version this server wrote before and
    list what the edit left behind. Call it first when asked to check a project again after hand edits. Changes
    nothing; a project open in CapCut is read as last saved.

    Issues (new=false: it was already so before the hand edit):
        black_gap: no visible video clip at all. overlay_only: a hole in the main track, only an overlay shows.
        transition_lost: cut_moved = its cut no longer exists; cut_still_there = the two clips still meet, so it was
            taken off on purpose or fell off while trimming. Ask before putting it back.
        leftover_sound / sound_off: a short sound whose text, sticker, transition or cut is gone or hidden / was
            moved while the sound stayed (off_s = how far to move the sound).
        leftover_layer / layer_off: an adjustment, effect or filter made for one clip that is gone or hidden / no
            longer has the clip's range.
        black_tail: the project goes on after the last visible picture (because = the items that make it longer).

    Args:
        draft: Draft name or id.
        before: Backup file name to compare with (capcut_restore_backup list_only=true). Default: the version this
            server last wrote before the hand edits; for drafts not written since 23/12/2026, the last backup.
        changes_limit: How many changes to list besides the issues (0-300).
    """
    try:
        folder = _resolve(draft)
        now = json.loads(cw.draft_file(folder).read_text(encoding="utf-8-sig"))
        old, source = cw.edit_baseline(folder, now, before)
        res = crev.review_edits(old, now)
        rows = res.pop("changes")
        n = max(0, min(int(changes_limit), 300))
        return {"draft": folder.name, "compared_with": source, **res, "changes_total": len(rows), "changes": rows[:n]}
    except (DraftError, cw.WriteError, OSError, ValueError, KeyError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_check_render", annotations=READ_ONLY)
def capcut_check_render(path: str, width: int | None = None, height: int | None = None,
                        fps: float | None = None, duration_s: float | None = None,
                        black_s: float = 0.5, silence_s: float = 1.0, timeout_s: float = 600) -> dict[str, Any]:
    """Decode a rendered video and check optional expected width, height, fps and duration.
    Reports black ranges, silence below -50 dB, and sample peaks near full scale. Times use seconds.
    Checks the first video and audio streams. CapCut can remain open."""
    try:
        return crev.check_render(Path(path).expanduser().resolve(), width, height, fps, duration_s,
                                 black_s, silence_s, timeout_s)
    except (cw.WriteError, OSError, ValueError) as exc:
        return {"error": str(exc)}


if __name__ == "__main__":
    if not DRAFT_ROOT.exists():
        raise SystemExit(f"CapCut draft folder not found: {DRAFT_ROOT} (set CAPCUT_DRAFT_ROOT)")
    if not os.environ.get("CAPCUT_MCP_SUPERVISED"):
        import capcut_update
        capcut_update.start_background()  # unsupervised: git pull now, new code from the next session
    ccache.start_background(cw.HERE / "cache", cui.SHOTS, clib.CACHE, DRAFT_ROOT)
    mcp.run()
