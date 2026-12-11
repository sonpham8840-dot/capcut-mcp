"""Multi-timeline support inside a single CapCut desktop project.

Verified on 8 unencrypted multi-timeline CapCut projects (CapCut 9.x on macOS):
- ``Timelines/project.json`` holds ``main_timeline_id`` and ``timelines[]`` (id, name, create_time, update_time).
- ``Timelines/<timeline_id>/draft_info.json`` holds each timeline's full draft_info JSON (``id == <timeline_id>``).
- ``<project>/draft_info.json`` is byte-identical to ``Timelines/<main_timeline_id>/draft_info.json``.
- ``timeline_layout.json`` lists the open tabs in ``dockItems[0].timelineIds`` / ``timelineNames``.
- ``draft_biz_config.json`` keeps ``timeline_settings[<timeline_id>] = {"linkage_enabled": false}``.
"""

from __future__ import annotations

import copy
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

import capcut_writer as cw

US = cw.US


def _project_path(folder: Path) -> Path:
    return folder / "Timelines" / "project.json"


def _layout_path(folder: Path) -> Path:
    return folder / "timeline_layout.json"


def _biz_path(folder: Path) -> Path:
    return folder / "draft_biz_config.json"


def _tl_info_path(folder: Path, tl_id: str) -> Path:
    return folder / "Timelines" / tl_id / "draft_info.json"


def _read_json(path: Path, label: str) -> dict[str, Any]:
    if not path.exists():
        raise cw.WriteError(f"Missing {label} ({path.name}).")
    raw = path.read_bytes()
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise cw.WriteError(f"{label} cannot be read as JSON (may be encrypted by CapCut): {e}") from e


def _write_json_atomic(path: Path, data: Any, indent: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if indent is None:
        blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    else:
        blob = json.dumps(data, ensure_ascii=False, indent=indent)
    tmp = path.with_name(path.name + ".mcp-tmp")
    tmp.write_text(blob, encoding="utf-8")
    tmp.replace(path)


def _active_entries(proj: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in proj.get("timelines") or [] if not e.get("is_marked_delete")]


def _ensure_project(folder: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Load Timelines/project.json (initializing it from top-level draft_info.json if absent)."""
    top = _read_json(folder / "draft_info.json", f"{folder.name}/draft_info.json")
    pp = _project_path(folder)
    if pp.exists():
        proj = _read_json(pp, "Timelines/project.json")
    else:
        t = cw.now_us()
        tl_id = top.get("id") or cw.new_id()
        top["id"] = tl_id
        proj = {
            "config": {
                "color_space": -1,
                "hdr_vivid": False,
                "mixed_track_mode_on": False,
                "render_index_track_mode_on": False,
                "use_float_render": True,
            },
            "create_time": int(top.get("create_time") or t // US) * US if int(top.get("create_time") or 0) < 10**12 else t,
            "id": cw.new_id(),
            "main_timeline_id": tl_id,
            "timelines": [{
                "create_time": t,
                "id": tl_id,
                "is_marked_delete": False,
                "name": "Timeline 01",
                "update_time": t,
            }],
            "update_time": t,
            "version": 0,
        }
        _write_json_atomic(pp, proj)
    main_id = proj.get("main_timeline_id") or top.get("id")
    if main_id:
        sub = _tl_info_path(folder, main_id)
        if not sub.exists():
            sub.parent.mkdir(parents=True, exist_ok=True)
            _write_json_atomic(sub, top)
    return proj, top


def _sync_main_to_subdir(folder: Path, proj: dict[str, Any]) -> None:
    """Copy top-level draft_info.json into Timelines/<id>/draft_info.json so no prior edit is lost."""
    top_p = folder / "draft_info.json"
    if not top_p.exists():
        return
    top = _read_json(top_p, "draft_info.json")
    tid = top.get("id") or proj.get("main_timeline_id")
    active_ids = {e.get("id") for e in _active_entries(proj)}
    if tid and (tid in active_ids or tid == proj.get("main_timeline_id")):
        sub = _tl_info_path(folder, tid)
        sub.parent.mkdir(parents=True, exist_ok=True)
        tmp = sub.with_name(sub.name + ".mcp-tmp")
        tmp.write_bytes(top_p.read_bytes())
        tmp.replace(sub)


def _sync_layout(folder: Path, proj: dict[str, Any]) -> None:
    active = _active_entries(proj)
    by_id = {e["id"]: e.get("name") or "Timeline" for e in active if e.get("id")}
    lp = _layout_path(folder)
    layout: dict[str, Any] = {"dockItems": [{"dockIndex": 0, "ratio": 1, "timelineIds": [], "timelineNames": []}],
                              "layoutOrientation": 1}
    if lp.exists():
        try:
            loaded = json.loads(lp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("dockItems"), list) and loaded["dockItems"]:
                layout = loaded
        except (OSError, ValueError):
            pass
    dock0 = layout["dockItems"][0]
    existing_ids = [i for i in (dock0.get("timelineIds") or []) if i in by_id]
    seen = set(existing_ids)
    for e in active:
        eid = e.get("id")
        if eid and eid not in seen:
            existing_ids.append(eid)
            seen.add(eid)
    dock0["timelineIds"] = existing_ids
    dock0["timelineNames"] = [by_id[i] for i in existing_ids]
    _write_json_atomic(lp, layout)


def _sync_biz(folder: Path, proj: dict[str, Any]) -> None:
    bp = _biz_path(folder)
    biz: dict[str, Any] = {}
    if bp.exists():
        try:
            loaded = json.loads(bp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                biz = loaded
        except (OSError, ValueError):
            pass
    settings = biz.get("timeline_settings")
    if not isinstance(settings, dict):
        settings = {}
    active_ids = [e["id"] for e in _active_entries(proj) if e.get("id")]
    new_settings = {tid: settings.get(tid) or {"linkage_enabled": False} for tid in active_ids}
    biz["timeline_settings"] = new_settings
    _write_json_atomic(bp, biz, indent=4)


def _backup_timeline_files(folder: Path, extra_paths: list[tuple[str, Path]] | None = None) -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
    bdir = cw.BACKUPS / folder.name
    bdir.mkdir(parents=True, exist_ok=True)
    backup = bdir / f"{stamp}_draft_info.json"
    info_p = folder / "draft_info.json"
    if info_p.exists():
        shutil.copy2(info_p, backup)
    pp = _project_path(folder)
    if pp.exists():
        shutil.copy2(pp, bdir / f"{stamp}_project.json")
    for suffix, src in extra_paths or []:
        if src.exists():
            shutil.copy2(src, bdir / f"{stamp}_{suffix}")
    cw._prune_backups(bdir)
    return str(backup)


def _find_timeline(proj: dict[str, Any], ref: str) -> dict[str, Any]:
    active = _active_entries(proj)
    q = (ref or "").strip()
    if not q:
        raise cw.WriteError("Pass a timeline name or id.")
    if q.lower() in ("current", "main"):
        mid = proj.get("main_timeline_id")
        hit = [e for e in active if e.get("id") == mid]
        if hit:
            return hit[0]
    hit = [e for e in active if (e.get("id") or "").lower() == q.lower()]
    if not hit:
        hit = [e for e in active if (e.get("name") or "").strip().lower() == q.lower()]
    if not hit:
        avail = [f"'{e.get('name')}' ({e.get('id', '')[:8]})" for e in active]
        raise cw.WriteError(f"No timeline matching '{ref}'. Available: {', '.join(avail) or 'none'}.")
    if len(hit) > 1:
        raise cw.WriteError(f"Several timelines match '{ref}'; pass the timeline id.")
    return hit[0]


def _next_name(proj: dict[str, Any]) -> str:
    used = {(e.get("name") or "").strip().lower() for e in _active_entries(proj)}
    n = max(2, len(used) + 1)
    while f"timeline {n:02d}" in used:
        n += 1
    return f"Timeline {n:02d}"


def _summarize_entry(folder: Path, entry: dict[str, Any], main_id: str | None,
                     top_data: dict[str, Any] | None = None) -> dict[str, Any]:
    tid = entry.get("id") or ""
    is_main = tid == main_id
    row: dict[str, Any] = {
        "id": tid,
        "name": entry.get("name") or "",
        "is_main": is_main,
    }
    src = (folder / "draft_info.json") if is_main and top_data is not None else _tl_info_path(folder, tid)
    data = top_data if (is_main and top_data is not None) else None
    if data is None and src.exists():
        try:
            data = json.loads(src.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            row["encrypted"] = True
            return row
    if data:
        cv = data.get("canvas_config") or {}
        tracks = data.get("tracks") or []
        row.update(
            duration_s=round((data.get("duration") or 0) / US, 3),
            fps=data.get("fps"),
            width=cv.get("width"),
            height=cv.get("height"),
            ratio=cv.get("ratio"),
            tracks=len(tracks),
            segments=sum(len(t.get("segments") or []) for t in tracks),
        )
    else:
        row["missing_file"] = True
    return row


def list_timelines(folder: Path) -> dict[str, Any]:
    """Read-only summary of all timelines inside a CapCut project."""
    top_p = folder / "draft_info.json"
    top_data: dict[str, Any] | None = None
    if top_p.exists():
        try:
            top_data = json.loads(top_p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            top_data = None
    pp = _project_path(folder)
    if not pp.exists():
        if top_data is None:
            raise cw.WriteError(f"{folder.name} has no readable draft_info.json or Timelines/project.json.")
        tid = top_data.get("id") or ""
        entry = {"id": tid, "name": "Timeline 01"}
        return {
            "draft": folder.name,
            "main_timeline_id": tid,
            "count": 1,
            "timelines": [_summarize_entry(folder, entry, tid, top_data=top_data)],
        }
    proj = _read_json(pp, "Timelines/project.json")
    main_id = proj.get("main_timeline_id")
    active = _active_entries(proj)
    rows = [_summarize_entry(folder, e, main_id, top_data=top_data) for e in active]
    return {
        "draft": folder.name,
        "main_timeline_id": main_id,
        "count": len(rows),
        "timelines": rows,
    }


def brief(folder: Path) -> dict[str, Any] | None:
    """Compact multi-timeline summary for capcut_get_draft (None if no project.json)."""
    pp = _project_path(folder)
    if not pp.exists():
        return None
    try:
        proj = json.loads(pp.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    main_id = proj.get("main_timeline_id")
    active = _active_entries(proj)
    items = [{"id": e.get("id"), "name": e.get("name"), "is_main": e.get("id") == main_id} for e in active]
    cur = next((x for x in items if x["is_main"]), None)
    return {"active_timeline": {"id": cur["id"], "name": cur["name"]} if cur else None, "timelines": items}


def active_timeline_id(folder: Path) -> tuple[str | None, str | None]:
    """Return (main_timeline_id, main_timeline_name) without modifying disk."""
    pp = _project_path(folder)
    if pp.exists():
        try:
            proj = json.loads(pp.read_text(encoding="utf-8"))
            mid = proj.get("main_timeline_id")
            for e in _active_entries(proj):
                if e.get("id") == mid:
                    return mid, e.get("name") or None
            if mid:
                return mid, None
        except (OSError, UnicodeDecodeError, ValueError):
            pass
    top_p = folder / "draft_info.json"
    if top_p.exists():
        try:
            top = json.loads(top_p.read_text(encoding="utf-8"))
            return top.get("id"), "Timeline 01"
        except (OSError, UnicodeDecodeError, ValueError):
            pass
    return None, None


def resolve_timeline_info(folder: Path, timeline: str | None = None) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Read-only load of the active timeline (timeline=None) or any named/id timeline tab.
    Works safely even while CapCut has the project open. Returns (draft_info_dict, meta_dict_or_None)."""
    mid, mname = active_timeline_id(folder)
    if timeline is None or not str(timeline).strip():
        data = _read_json(folder / "draft_info.json", f"{folder.name}/draft_info.json")
        tid = mid or data.get("id")
        meta = {"id": tid, "name": mname or "Timeline 01", "is_main": True} if tid or mname else None
        return data, meta

    pp = _project_path(folder)
    q = str(timeline).strip()
    if not pp.exists():
        top = _read_json(folder / "draft_info.json", f"{folder.name}/draft_info.json")
        tid = top.get("id") or ""
        if q.lower() in ("current", "main", "timeline 01", tid.lower()):
            return top, {"id": tid, "name": "Timeline 01", "is_main": True}
        raise cw.WriteError(f"No timeline matching '{timeline}'. Only 'Timeline 01' exists in '{folder.name}'.")

    proj = _read_json(pp, "Timelines/project.json")
    entry = _find_timeline(proj, q)
    tid = entry.get("id") or ""
    main_id = proj.get("main_timeline_id")
    is_main = tid == main_id
    if is_main:
        data = _read_json(folder / "draft_info.json", f"timeline '{entry.get('name')}'")
    else:
        data = _read_json(_tl_info_path(folder, tid), f"timeline '{entry.get('name')}'")
    return data, {"id": tid, "name": entry.get("name") or tid, "is_main": is_main}


def secondary_timeline_paths(folder: Path) -> list[tuple[str, str, Path]]:
    """Return [(timeline_id, name, path), ...] for active non-main timelines whose draft_info.json exists."""
    pp = _project_path(folder)
    if not pp.exists():
        return []
    try:
        proj = json.loads(pp.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    main_id = proj.get("main_timeline_id")
    out: list[tuple[str, str, Path]] = []
    for e in _active_entries(proj):
        tid = e.get("id") or ""
        if not tid or tid == main_id:
            continue
        p = _tl_info_path(folder, tid)
        if p.exists():
            out.append((tid, e.get("name") or tid, p))
    return out


def create_timeline(folder: Path, name: str = "", width: int | None = None, height: int | None = None,
                    fps: float | None = None, copy_from: str | None = None,
                    switch: bool = True) -> dict[str, Any]:
    cw.ensure_closed(folder)
    backup = _backup_timeline_files(folder)
    proj, top = _ensure_project(folder)
    _sync_main_to_subdir(folder, proj)

    name = name.strip()
    if not name:
        name = _next_name(proj)
    if "/" in name:
        raise cw.WriteError("Timeline name must not contain '/'.")
    used = {(e.get("name") or "").strip().lower() for e in _active_entries(proj)}
    if name.lower() in used:
        raise cw.WriteError(f"A timeline named '{name}' already exists in '{folder.name}'.")

    t = cw.now_us()
    new_id = cw.new_id()
    copied_name: str | None = None
    if copy_from:
        src_entry = _find_timeline(proj, copy_from)
        copied_name = src_entry.get("name")
        if src_entry.get("id") == proj.get("main_timeline_id"):
            info = copy.deepcopy(top)
        else:
            info = copy.deepcopy(_read_json(_tl_info_path(folder, src_entry["id"]),
                                           f"timeline '{copied_name}'"))
        info.update(id=new_id, create_time=t // US, update_time=t // US)
    else:
        info = cw._tpl("skeleton_info")
        base_cv = top.get("canvas_config") or {}
        info.update(
            id=new_id,
            name="",
            duration=0,
            fps=float(top.get("fps") or 30.0),
            create_time=t // US,
            update_time=t // US,
            canvas_config={
                "ratio": base_cv.get("ratio") or "original",
                "width": int(base_cv.get("width") or 1080),
                "height": int(base_cv.get("height") or 1920),
                "background": base_cv.get("background"),
            },
        )

    cv = info.setdefault("canvas_config", {})
    if width is not None or height is not None:
        w = int(width if width is not None else cv.get("width") or 1080)
        h = int(height if height is not None else cv.get("height") or 1920)
        if w <= 0 or h <= 0:
            raise cw.WriteError("width and height must be positive.")
        info["canvas_config"] = {"ratio": cw._ratio(w, h), "width": w, "height": h, "background": None}
        cv = info["canvas_config"]
    if fps is not None:
        if not 1 <= fps <= 120:
            raise cw.WriteError("fps must be 1..120.")
        info["fps"] = float(fps)

    _write_json_atomic(_tl_info_path(folder, new_id), info)
    proj.setdefault("timelines", []).append({
        "create_time": t,
        "id": new_id,
        "is_marked_delete": False,
        "name": name,
        "update_time": t,
    })
    proj["update_time"] = t
    if switch:
        proj["main_timeline_id"] = new_id
        _write_json_atomic(folder / "draft_info.json", info)
        cw._touch_meta(folder, int(info.get("duration") or 0), t)

    _write_json_atomic(_project_path(folder), proj)
    _sync_layout(folder, proj)
    _sync_biz(folder, proj)

    out: dict[str, Any] = {
        "draft": folder.name,
        "id": new_id,
        "name": name,
        "active": bool(switch),
        "width": cv.get("width"),
        "height": cv.get("height"),
        "ratio": cv.get("ratio"),
        "fps": info.get("fps"),
        "duration_s": round((info.get("duration") or 0) / US, 3),
        "backup": backup,
        "timelines": [{"id": e["id"], "name": e["name"], "is_main": e["id"] == proj["main_timeline_id"]}
                      for e in _active_entries(proj)],
    }
    if copied_name:
        out["copied_from"] = copied_name
    return out


def switch_timeline(folder: Path, timeline: str) -> dict[str, Any]:
    cw.ensure_closed(folder)
    backup = _backup_timeline_files(folder)
    proj, _ = _ensure_project(folder)
    _sync_main_to_subdir(folder, proj)

    old_id = proj.get("main_timeline_id")
    old_entry = next((e for e in _active_entries(proj) if e.get("id") == old_id), None)
    target = _find_timeline(proj, timeline)
    tid = target["id"]
    target_info = _read_json(_tl_info_path(folder, tid), f"timeline '{target.get('name')}'")

    t = cw.now_us()
    proj["main_timeline_id"] = tid
    proj["update_time"] = t
    _write_json_atomic(_project_path(folder), proj)
    _write_json_atomic(folder / "draft_info.json", target_info)
    cw._touch_meta(folder, int(target_info.get("duration") or 0), t)

    return {
        "draft": folder.name,
        "switched_from": old_entry.get("name") if old_entry else old_id,
        "active": _summarize_entry(folder, target, tid, top_data=target_info),
        "backup": backup,
        "timelines": [{"id": e["id"], "name": e["name"], "is_main": e["id"] == tid}
                      for e in _active_entries(proj)],
    }


def rename_timeline(folder: Path, timeline: str, new_name: str) -> dict[str, Any]:
    cw.ensure_closed(folder)
    new_name = new_name.strip()
    if not new_name or "/" in new_name:
        raise cw.WriteError("New timeline name must be non-empty and contain no '/'.")
    proj, _ = _ensure_project(folder)
    target = _find_timeline(proj, timeline)
    others = [e for e in _active_entries(proj)
              if e.get("id") != target.get("id") and (e.get("name") or "").strip().lower() == new_name.lower()]
    if others:
        raise cw.WriteError(f"Another timeline is already named '{new_name}'.")
    _backup_timeline_files(folder)
    old = target.get("name") or ""
    t = cw.now_us()
    target["name"] = new_name
    target["update_time"] = t
    proj["update_time"] = t
    _write_json_atomic(_project_path(folder), proj)
    _sync_layout(folder, proj)
    return {
        "draft": folder.name,
        "id": target["id"],
        "was": old,
        "name": new_name,
        "is_main": target["id"] == proj.get("main_timeline_id"),
    }


def delete_timeline(folder: Path, timeline: str) -> dict[str, Any]:
    cw.ensure_closed(folder)
    proj, _ = _ensure_project(folder)
    _sync_main_to_subdir(folder, proj)
    active = _active_entries(proj)
    if len(active) <= 1:
        raise cw.WriteError("Cannot delete the only timeline in the project; use capcut_trash_draft to remove the project.")
    target = _find_timeline(proj, timeline)
    tid = target["id"]
    tname = target.get("name") or ""
    sub_p = _tl_info_path(folder, tid)
    backup = _backup_timeline_files(folder, extra_paths=[(f"deleted_tl_{tid[:8]}_draft_info.json", sub_p)])

    proj["timelines"] = [e for e in proj.get("timelines") or [] if e.get("id") != tid]
    sub_dir = folder / "Timelines" / tid
    if sub_dir.exists():
        shutil.rmtree(sub_dir)

    t = cw.now_us()
    proj["update_time"] = t
    remaining = _active_entries(proj)
    if tid == proj.get("main_timeline_id"):
        new_main = remaining[0]
        new_id = new_main["id"]
        proj["main_timeline_id"] = new_id
        new_info = _read_json(_tl_info_path(folder, new_id), f"timeline '{new_main.get('name')}'")
        _write_json_atomic(folder / "draft_info.json", new_info)
        cw._touch_meta(folder, int(new_info.get("duration") or 0), t)

    _write_json_atomic(_project_path(folder), proj)
    _sync_layout(folder, proj)
    _sync_biz(folder, proj)

    cur_id = proj.get("main_timeline_id")
    cur_entry = next((e for e in remaining if e.get("id") == cur_id), remaining[0])
    return {
        "draft": folder.name,
        "deleted": tname,
        "deleted_id": tid,
        "active": {"id": cur_entry["id"], "name": cur_entry["name"]},
        "backup": backup,
        "timelines": [{"id": e["id"], "name": e["name"], "is_main": e["id"] == cur_id} for e in remaining],
    }
