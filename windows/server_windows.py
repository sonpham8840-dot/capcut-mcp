"""CapCut MCP Windows build. Read-only draft tools and file-based render QC."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capcut_review as review
import capcut_writer as writer

mcp = MCPServer("capcut_mcp_windows")
READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
MAIN_NAMES = ("draft_info.json", "draft_content.json")
US = 1_000_000


def _root() -> Path:
    if os.environ.get("CAPCUT_DRAFT_ROOT"):
        return Path(os.environ["CAPCUT_DRAFT_ROOT"]).expanduser().resolve()
    user_data = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "CapCut" / "User Data"
    standard = user_data / "Projects" / "com.lveditor.draft"
    alternatives = (standard, Path.home() / "Documents" / "CapCut" / "Projects" / "com.lveditor.draft")
    return next((root for root in alternatives if root.is_dir()), standard)


def _json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path.name}.")
    return value


def _timeline_path(folder: Path) -> Path | None:
    return next((folder / name for name in MAIN_NAMES if (folder / name).is_file()), None)


def _draft_data(folder: Path) -> dict[str, Any]:
    issue = "No draft_info.json or draft_content.json."
    for name in MAIN_NAMES:
        path = folder / name
        if not path.is_file():
            continue
        try:
            info = _json(path)
            if isinstance(info.get("tracks"), list) and isinstance(info.get("materials"), dict):
                return info
            issue = f"{name} uses an unsupported draft schema."
        except (ValueError, OSError) as exc:
            issue = f"{name} is unreadable, encrypted or invalid JSON ({type(exc).__name__})."
    raise ValueError(f"{folder.name}: {issue}")


def _projects() -> list[dict[str, Any]]:
    root = _root()
    if not root.is_dir():
        raise ValueError(f"Draft root does not exist: {root}. Set CAPCUT_DRAFT_ROOT.")
    entries = {}
    removed = set()
    index = root / "root_meta_info.json"
    if index.is_file():
        try:
            for row in _json(index).get("all_draft_store", []):
                raw = row.get("draft_fold_path")
                if raw:
                    folder = Path(raw)
                    candidate = (folder if folder.is_absolute() else root / folder).resolve()
                    if candidate.parent == root and _timeline_path(candidate):
                        if row.get("tm_draft_removed"):
                            removed.add(candidate)
                            continue
                        entries[candidate] = (row.get("draft_name") or candidate.name, row.get("draft_id"))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    for path in sorted(root.iterdir()):
        if path.is_symlink() or not path.is_dir() or not _timeline_path(path):
            continue
        if path not in entries and path not in removed and path.resolve().parent == root:
            try:
                meta = _json(path / "draft_meta_info.json")
            except (OSError, ValueError):
                meta = {}
            if not meta.get("tm_draft_removed"):
                entries[path] = (meta.get("draft_name") or path.name, meta.get("draft_id"))
    return [{"name": name, "id": did, "folder": str(folder)} for folder, (name, did) in entries.items()]


def _resolve(query: str) -> Path:
    key = query.strip().casefold()
    if not key:
        raise ValueError("Provide a project name or id.")
    projects = _projects()
    matches = [p for p in projects if key in {p["name"].casefold(), (p["id"] or "").casefold(),
                                              Path(p["folder"]).name.casefold()}]
    if not matches:
        matches = [p for p in projects if key in p["name"].casefold()]
    if len(matches) != 1:
        raise ValueError(f"{query!r} matches {len(matches)} projects. Pass an exact name or id.")
    return Path(matches[0]["folder"])


def _tabs(folder: Path) -> list[dict]:
    index = folder / "Timelines" / "project.json"
    if not index.is_file():
        return [{"name": "Timeline 01", "id": None, "is_main": True}]
    data = _json(index)
    return [{"name": tab.get("name") or tab["id"], "id": tab["id"],
             "is_main": tab["id"] == data.get("main_timeline_id")}
            for tab in data.get("timelines", []) if tab.get("id") and not tab.get("is_marked_delete")] or [
                {"name": "Timeline 01", "id": None, "is_main": True}]


def _read_tab(folder: Path, tab: dict) -> dict:
    if tab["is_main"]:
        return _draft_data(folder)
    root = (folder / "Timelines").resolve()
    path = (root / tab["id"]).resolve()
    if path.parent != root:
        raise ValueError("Invalid timeline id in project metadata.")
    return _draft_data(path)


def _select(folder: Path, timeline: str | None) -> tuple[dict, dict]:
    tabs = _tabs(folder)
    if timeline is None:
        matches = [t for t in tabs if t["is_main"]]
    else:
        key = timeline.strip().casefold()
        matches = [t for t in tabs if key in {t["name"].casefold(), (t["id"] or "").casefold()}]
    if len(matches) != 1:
        raise ValueError(f"Could not resolve a unique timeline: {timeline!r}.")
    return _read_tab(folder, matches[0]), matches[0]


def _path(text: str, folder: Path) -> Path:
    path = Path(writer._resolve_draft_path(folder, text))
    return path if path.drive or path.root else folder / path


def _rows(info: dict) -> list[dict]:
    return list(review._segments(info))


@mcp.tool(name="capcut_windows_status", annotations=READ)
def capcut_windows_status() -> dict:
    """Check the draft root and optional FFmpeg tools on this machine."""
    root = _root()
    return {"platform": sys.platform, "draft_root": str(root), "root_exists": root.is_dir(),
            "ffmpeg": shutil.which("ffmpeg"), "ffprobe": shutil.which("ffprobe"),
            "draft_access": "read_only"}


@mcp.tool(name="capcut_list_drafts", annotations=READ)
def capcut_list_drafts(query: str = "", limit: int = 20, offset: int = 0) -> dict:
    """List local CapCut projects with either supported draft filename."""
    try:
        rows = [p for p in _projects() if query.casefold() in p["name"].casefold()]
        return {"total": len(rows), "drafts": rows[max(0, offset):max(0, offset) + max(1, min(100, limit))]}
    except (OSError, ValueError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_get_draft", annotations=READ)
def capcut_get_draft(draft: str, timeline: str | None = None) -> dict:
    """Read the canvas, FPS and duration of a local draft tab."""
    try:
        info, tab = _select(_resolve(draft), timeline)
        return {"draft": draft, "timeline": tab, "canvas": info.get("canvas_config"), "fps": info.get("fps"),
                "duration_s": (info.get("duration") or 0) / US, "tracks": len(info["tracks"])}
    except (OSError, ValueError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_list_segments", annotations=READ)
def capcut_list_segments(draft: str, timeline: str | None = None, limit: int = 100, offset: int = 0) -> dict:
    """List timeline segments with track, timeline range, source path, text and audio level."""
    try:
        info, tab = _select(_resolve(draft), timeline)
        rows = _rows(info)
        return {"draft": draft, "timeline": tab, "total": len(rows),
                "segments": rows[max(0, offset):max(0, offset) + max(1, min(500, limit))]}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_list_timelines", annotations=READ)
def capcut_list_timelines(draft: str) -> dict:
    """List declared CapCut timeline tabs."""
    try:
        return {"draft": draft, "timelines": _tabs(_resolve(draft))}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_list_media", annotations=READ)
def capcut_list_media(draft: str, timeline: str | None = None, only_missing: bool = False) -> dict:
    """List media paths stored in the selected tab and check their local existence."""
    try:
        folder = _resolve(draft)
        info, tab = _select(folder, timeline)
        rows = []
        for kind in ("videos", "audios"):
            for media in info["materials"].get(kind) or []:
                raw = media.get("path")
                if isinstance(raw, str) and raw:
                    path = _path(raw, folder)
                    missing = not path.is_absolute() or not path.is_file()
                    if missing or not only_missing:
                        rows.append({"material_id": media.get("id"), "path": str(path),
                                     "kind": media.get("type") or kind, "missing": missing})
        return {"draft": draft, "timeline": tab, "items": rows}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"error": str(exc)}


def _bin(folder: Path):
    data = _json(folder / "draft_meta_info.json")
    for group in data.get("draft_materials") or []:
        if group.get("type") == 0:
            for item in group.get("value") or []:
                if isinstance(item.get("file_Path"), str) and item["file_Path"]:
                    yield item


@mcp.tool(name="capcut_list_media_bin", annotations=READ)
def capcut_list_media_bin(draft: str, only_missing: bool = False) -> dict:
    """List media imported into the CapCut project library."""
    try:
        folder = _resolve(draft)
        rows = []
        for item in _bin(folder):
            path = _path(item["file_Path"], folder)
            missing = not path.is_absolute() or not path.is_file()
            if missing or not only_missing:
                rows.append({"path": str(path), "missing": missing, "id": item.get("id")})
        return {"draft": draft, "items": rows}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_find_source", annotations=READ)
def capcut_find_source(query: str, limit: int = 100, offset: int = 0) -> dict:
    """Find a media path or filename across readable drafts, timeline tabs and media bins."""
    needle = query.strip().replace("\\", "/").casefold()
    if not needle or offset < 0 or not 1 <= limit <= 500:
        return {"error": "Provide a query, offset >= 0 and limit 1–500."}
    rows, skipped = [], []
    try:
        projects = _projects()
    except (OSError, ValueError) as exc:
        return {"error": str(exc)}
    for project in projects:
        folder = Path(project["folder"])
        used = set()
        complete = True
        try:
            tabs = _tabs(folder)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            tabs, complete = [], False
            skipped.append({"draft": project["name"], "error": str(exc)})
        for tab in tabs:
            try:
                for seg in _rows(_read_tab(folder, tab)):
                    path = seg.get("path")
                    if not path:
                        continue
                    path = str(_path(path, folder))
                    key = path.replace("\\", "/").casefold()
                    if needle in key:
                        used.add(key)
                        rows.append({"draft": project["name"], "timeline": tab["name"], "path": path,
                                     "segment_id": seg["segment_id"], "start_s": seg["timeline"]["start_s"],
                                     "usage": "timeline"})
            except (OSError, ValueError, TypeError, KeyError) as exc:
                complete = False
                skipped.append({"draft": project["name"], "timeline": tab["name"], "error": str(exc)})
        try:
            for item in _bin(folder):
                path = str(_path(item["file_Path"], folder))
                key = path.replace("\\", "/").casefold()
                if needle in key and key not in used:
                    used.add(key)
                    rows.append({"draft": project["name"], "path": path,
                                 "usage": "bin_only" if complete else "bin_unverified"})
        except (OSError, ValueError, TypeError, KeyError) as exc:
            skipped.append({"draft": project["name"], "error": str(exc)})
    return {"matches": rows[offset:offset + limit], "total": len(rows), "has_more": offset + limit < len(rows),
            "skipped_count": len(skipped), "skipped": skipped[:20]}


@mcp.tool(name="capcut_list_markers", annotations=READ)
def capcut_list_markers(draft: str, timeline: str | None = None) -> dict:
    """Read native markers from the selected CapCut timeline."""
    try:
        info, tab = _select(_resolve(draft), timeline)
        return {"timeline": tab, "markers": [review.marker_row(m) for m in review.markers(info)]}
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_compare_timelines", annotations=READ)
def capcut_compare_timelines(draft: str, before: str, after: str, offset: int = 0, limit: int = 100) -> dict:
    """Compare segment additions, removals and edits across two local tabs."""
    try:
        folder = _resolve(draft)
        first, _ = _select(folder, before)
        second, _ = _select(folder, after)
        changes = review.compare(first, second)
        return {"total": len(changes), "changes": changes[max(0, offset):max(0, offset) + max(1, min(500, limit))]}
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return {"error": str(exc)}


@mcp.tool(name="capcut_check_render", annotations=READ)
def capcut_check_render(path: str, width: int | None = None, height: int | None = None,
                        fps: float | None = None, duration_s: float | None = None,
                        black_s: float = 0.5, silence_s: float = 1.0, timeout_s: float = 600) -> dict:
    """Check a rendered local file with FFmpeg and ffprobe."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        return {"error": "Install ffmpeg and ffprobe and add them to PATH."}
    try:
        return review.check_render(Path(path).expanduser().resolve(), width, height, fps, duration_s,
                                   black_s, silence_s, timeout_s)
    except (writer.WriteError, OSError, ValueError) as exc:
        return {"error": str(exc)}


def _timestamp(ms: int) -> str:
    seconds, millis = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{millis:03}"


@mcp.tool(name="capcut_get_srt", annotations=READ)
def capcut_get_srt(draft: str, timeline: str | None = None, track: int | None = None,
                   offset: int = 0, limit: int = 200) -> dict:
    """Return visible text segments as SRT without writing files. Track is a zero-based timeline index."""
    if offset < 0 or not 1 <= limit <= 500 or (track is not None and track < 0):
        return {"error": "Use nonnegative track and offset, and limit 1–500."}
    try:
        info, tab = _select(_resolve(draft), timeline)
        cues = []
        for row in review._segments(info):
            if not row["visible"] or (track is not None and row["track"] != track):
                continue
            text = row["text"]
            if not isinstance(text, str) or not text.strip():
                continue
            timing = row["timeline"]
            start = max(0, round(timing["start_s"] * 1000))
            end = round((timing["start_s"] + timing["duration_s"]) * 1000)
            if end > start:
                lines = "\n".join(line for line in text.strip().splitlines() if line.strip())
                cues.append((start, end, lines))
        cues.sort(key=lambda cue: cue[0])
        blocks = [f"{i}\n{_timestamp(a)} --> {_timestamp(b)}\n{text}\n\n"
                  for i, (a, b, text) in enumerate(cues[offset:offset + limit], offset + 1)]
        return {"timeline": tab, "total": len(cues), "has_more": offset + limit < len(cues),
                "srt": "".join(blocks)}
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return {"error": str(exc)}


if __name__ == "__main__":
    mcp.run()
