"""Text presets for the CapCut MCP: a "look" (font, size, colours, stroke, shadow, background, glow,
spacing, alignment...) that can be listed, saved from a text and applied to other texts.

Three sources, all local:
  capcut   - presets CapCut has cached from your space (User Data/Cache/onlineMaterial/*.json, "style" block)
  project  - presets CapCut applied in your drafts (texts carrying text_preset_resource_id); the newest use
             of each id is taken as its look. Rescanned with refresh=True, kept in templates/project_text_presets.json
  saved    - looks you saved by name with capcut_save_text_preset (templates/user_text_presets.json)
"""

from __future__ import annotations

import copy
import json
import math
import time
from pathlib import Path
from typing import Any

import capcut_writer as cw

import capcut_paths as cpaths
CAPCUT_CACHE = cpaths.CACHE / "onlineMaterial"
USER_FILE = cw.TEMPLATES / "user_text_presets.json"
PROJECT_FILE = cw.TEMPLATES / "project_text_presets.json"

# per-style keys that make up the look (range is never copied)
STYLE_KEYS = ("font", "size", "fill", "strokes", "shadows", "bold", "italic", "underline", "useLetterColor",
              "effectStyle")
# text-material keys that make up the look
MATERIAL_KEYS = (
    "text_color", "font_path", "font_name", "font_title", "font_id", "font_resource_id", "font_size",
    "border_color", "border_width", "border_alpha", "border_mode",
    "has_shadow", "shadow_color", "shadow_alpha", "shadow_smoothing", "shadow_distance", "shadow_point",
    "shadow_angle",
    "background_color", "background_alpha", "background_style", "background_round_radius", "background_width",
    "background_height", "background_vertical_offset", "background_horizontal_offset", "background_fill",
    "alignment", "typesetting", "letter_spacing", "line_spacing", "line_max_width",
    "bold_width", "italic_degree", "underline", "underline_width", "underline_offset",
    "global_alpha", "text_alpha", "check_flag", "text_preset_resource_id",
)


class PresetError(cw.WriteError):
    pass


# ------------------------------------------------------------------ reading looks

def look_of(d: "cw.Draft", seg: dict[str, Any]) -> dict[str, Any]:
    m = next(x for x in d.materials["texts"] if x["id"] == seg["material_id"])
    styles = [s for s in json.loads(m["content"]).get("styles", []) if isinstance(s, dict)]
    if not styles:
        raise PresetError("This text has no style data to copy.")
    base = styles[0]
    glow = next((e.get("bloom_params") for e in d.materials.get("effects", [])
                 if e.get("type") == "bloom" and e["id"] in seg["extra_material_refs"]), None)
    clip = seg.get("clip") or {}
    return {
        "style": {k: copy.deepcopy(base[k]) for k in STYLE_KEYS if k in base},
        "material": {k: copy.deepcopy(m[k]) for k in MATERIAL_KEYS if k in m},
        "glow": copy.deepcopy(glow),
        "transform": {"x": (clip.get("transform") or {}).get("x", 0.0), "y": (clip.get("transform") or {}).get("y", 0.0),
                      "scale": (clip.get("scale") or {}).get("x", 1.0), "rotation": clip.get("rotation", 0.0)},
        "sample_text": json.loads(m["content"]).get("text", "")[:60],
    }


def _font_path(p: str) -> str:
    """Presets may point at CapCut's old sandbox font folder; fall back to the same font installed elsewhere."""
    if p and Path(p).is_file():
        return p
    try:
        return cw.resolve_font(Path(p).stem) if p else cw.resolve_font(None)
    except cw.WriteError:
        return p


def look_from_capcut_style(st: dict[str, Any], resources: list[dict[str, Any]]) -> dict[str, Any]:
    """Convert a cached CapCut preset ("style" block of Cache/onlineMaterial/*.json) into a look."""
    font = next((r.get("file_path") for r in resources if r.get("panel") == "fonts" and r.get("file_path")), "")
    font = _font_path(font)
    color = st.get("color") or "#ffffff"
    style: dict[str, Any] = {
        "fill": {"content": {"solid": {"color": cw.hex_to_rgb(color)}, "render_type": "solid"}},
        "size": float(st.get("font_size") or 15),
        "font": {"path": font, "id": st.get("font_resource_id") or ""},
        "useLetterColor": True,
    }
    mat: dict[str, Any] = {
        "text_color": color.lower(), "font_path": font, "font_name": st.get("font_name") or "",
        "font_size": float(st.get("font_size") or 15), "alignment": int(st.get("alignment") or 0),
        "typesetting": int(st.get("type_setting") or 0), "letter_spacing": float(st.get("letter_spacing") or 0),
        "line_spacing": float(st.get("line_spacing") or 0), "italic_degree": int(st.get("italic_degree") or 0),
        "bold_width": 0.008 if st.get("has_bold_width") else 0.0, "underline": bool(st.get("has_underline")),
        "global_alpha": float(st.get("global_alpha", 1.0)), "text_alpha": float(st.get("text_alpha", 1.0)),
    }
    if st.get("has_bold_width"):
        style["bold"] = True
    if st.get("italic_degree"):
        style["italic"] = True
    if st.get("has_underline"):
        style["underline"] = True
    if st.get("border_item_checked") and st.get("border_color"):
        style["strokes"] = [{"content": {"solid": {"color": cw.hex_to_rgb(st["border_color"])}, "render_type": "solid"},
                             "width": float(st.get("border_width") or 0.08)}]
        mat.update(border_color=st["border_color"].lower(), border_width=float(st.get("border_width") or 0.08))
    if st.get("shadow_checked"):
        ang = float(st.get("shadow_angle", -45.0))
        sm = float(st.get("shadow_smoothing", 0.45))
        style["shadows"] = [{"thickness_projection_distance": 0, "diffuse": sm / 18, "angle": ang,
                             "thickness_projection_enable": False,
                             "content": {"solid": {"color": cw.hex_to_rgb(st.get("shadow_color") or "#000000")},
                                         "render_type": "solid"},
                             "distance": float(st.get("shadow_distance", 5.0)), "thickness_projection_angle": ang,
                             "alpha": float(st.get("shadow_alpha", 0.5))}]
        rad = math.radians(ang)
        mat.update(has_shadow=True, shadow_color=(st.get("shadow_color") or "#000000").lower(),
                   shadow_alpha=float(st.get("shadow_alpha", 0.5)), shadow_smoothing=sm,
                   shadow_distance=float(st.get("shadow_distance", 5.0)), shadow_angle=ang,
                   shadow_point={"x": 0.9 * math.cos(rad), "y": 0.9 * math.sin(rad)})
    if st.get("frame_item_checked") and st.get("frame_color"):
        mat.update(background_color=st["frame_color"].lower(), background_alpha=float(st.get("frame_alpha") or 1.0),
                   background_style=int(st.get("frame_style") or 1) or 1,
                   background_width=float(st.get("frame_width") or 0.14),
                   background_height=float(st.get("frame_height") or 0.14),
                   background_horizontal_offset=float(st.get("frame_horizontal_offset") or 0),
                   background_vertical_offset=float(st.get("frame_vertical_offset") or 0))
    else:
        mat["background_color"] = ""
    glow = None
    if st.get("light_checked"):
        glow = {"color": (st.get("light_color") or "#ffffff").lower(), "strength": float(st.get("light_strength") or 0.3),
                "range": float(st.get("light_range") or 0.2), "dir_x": 0.5, "dir_y": 0.5}
    return {"style": style, "material": mat, "glow": glow,
            "transform": {"x": float(st.get("transform_x") or 0), "y": float(st.get("transform_y") or 0),
                          "scale": float(st.get("scale_x") or 1), "rotation": float(st.get("rotation") or 0)},
            "sample_text": ""}


# ------------------------------------------------------------------ catalogs

def _capcut_cached() -> list[dict[str, Any]]:
    out = []
    for f in sorted(CAPCUT_CACHE.glob("*.json")) if CAPCUT_CACHE.is_dir() else []:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and isinstance(d.get("style"), dict) and d.get("name"):
            look = look_from_capcut_style(d["style"], d.get("resources") or [])
            look["sample_text"] = d.get("content") or ""
            out.append({"name": d["name"], "source": "capcut", "look": look})
    return out


def _load(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return []


def refresh_project_presets(root: Path) -> int:
    """Scan drafts for texts that came from a CapCut preset (text_preset_resource_id) and keep the newest look
    of each one."""
    found: dict[str, dict[str, Any]] = {}
    for info in sorted(root.glob("*/" + cpaths.DRAFT_JSON), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            d = cw.Draft(info.parent)
        except (cw.WriteError, ValueError, OSError):
            continue
        texts = {m["id"]: m for m in d.materials.get("texts", [])}
        for t in d.tracks:
            if t["type"] != "text":
                continue
            for seg in t["segments"]:
                m = texts.get(seg["material_id"])
                rid = (m or {}).get("text_preset_resource_id")
                if not rid:
                    continue
                entry = found.setdefault(rid, {"name": f"project preset {rid}", "source": "project",
                                               "resource_id": rid, "uses": 0, "last_project": info.parent.name})
                entry["uses"] += 1
                if "look" not in entry:
                    try:
                        entry["look"] = look_of(d, seg)
                    except PresetError:
                        pass
    rows = sorted((e for e in found.values() if "look" in e), key=lambda e: -e["uses"])
    PROJECT_FILE.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return len(rows)


def all_presets() -> list[dict[str, Any]]:
    return _load(USER_FILE) + _capcut_cached() + _load(PROJECT_FILE)


def summary(p: dict[str, Any]) -> dict[str, Any]:
    look = p["look"]
    st, m = look["style"], look["material"]
    fill = ((st.get("fill") or {}).get("content") or {}).get("solid", {}).get("color")
    row = {"name": p["name"], "source": p["source"],
           "font": Path((st.get("font") or {}).get("path") or m.get("font_path") or "").stem or None,
           "size": st.get("size"), "color": _hex(fill) if fill else m.get("text_color"),
           "stroke": bool(st.get("strokes")), "shadow": bool(st.get("shadows")),
           "background": m.get("background_color") or None, "glow": bool(look.get("glow")),
           "sample_text": look.get("sample_text") or None}
    for k in ("uses", "last_project", "resource_id", "saved_at"):
        if k in p:
            row[k] = p[k]
    return row


def _hex(rgb: list[float]) -> str:
    return "#" + "".join(f"{round(max(0, min(1, c)) * 255):02x}" for c in rgb[:3])


def find(name: str) -> dict[str, Any]:
    q = name.strip().lower()
    presets = all_presets()
    hit = next((p for p in presets if p["name"].lower() == q or p.get("resource_id") == name.strip()), None)
    if hit is None:
        close = [p["name"] for p in presets if q in p["name"].lower()]
        if len(close) == 1:
            return next(p for p in presets if p["name"] == close[0])
        hint = f" Close matches: {', '.join(close[:8])}." if close else ""
        raise PresetError(f"No text preset named '{name}'.{hint} See capcut_list_text_presets.")
    return hit


def save(name: str, look: dict[str, Any], overwrite: bool) -> dict[str, Any]:
    name = name.strip()
    if not name:
        raise PresetError("Give the preset a name.")
    rows = _load(USER_FILE)
    if any(r["name"].lower() == name.lower() for r in rows) and not overwrite:
        raise PresetError(f"A saved preset '{name}' exists; pass overwrite=true to replace it.")
    rows = [r for r in rows if r["name"].lower() != name.lower()]
    entry = {"name": name, "source": "saved", "saved_at": time.strftime("%Y-%m-%d %H:%M"), "look": look}
    rows.append(entry)
    USER_FILE.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return entry


def delete(name: str) -> bool:
    rows = _load(USER_FILE)
    keep = [r for r in rows if r["name"].lower() != name.strip().lower()]
    if len(keep) == len(rows):
        raise PresetError(f"No saved preset named '{name}' (only presets you saved can be deleted).")
    USER_FILE.write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding="utf-8")
    return True


# ------------------------------------------------------------------ applying

def apply(d: "cw.Draft", segment_id: str, look: dict[str, Any], with_position: bool) -> dict[str, Any]:
    track, seg, _ = d.find_segment(segment_id)
    if track["type"] != "text":
        raise PresetError("Presets apply to text segments.")
    m = next(x for x in d.materials["texts"] if x["id"] == seg["material_id"])
    users = [s for t in d.tracks for s in t["segments"] if s["material_id"] == m["id"]]
    if len(users) > 1:
        m = copy.deepcopy(m)
        m["id"] = cw.new_id()
        d.materials["texts"].append(m)
        seg["material_id"] = m["id"]
    content = json.loads(m["content"])
    styles = [s for s in content.get("styles", []) if isinstance(s, dict)] or [{"range": [0, cw._u16(content.get("text", ""))]}]
    new_styles = []
    for s in styles:
        ns = {"range": s["range"]}
        ns.update(copy.deepcopy(look["style"]))
        if ns.get("font", {}).get("path"):
            ns["font"]["path"] = _font_path(ns["font"]["path"])
        new_styles.append(ns)
    content["styles"] = cw._merge_styles(new_styles)
    for k, v in look["material"].items():
        m[k] = copy.deepcopy(v)
    if m.get("font_path"):
        m["font_path"] = _font_path(m["font_path"])
    m["content"] = json.dumps(content, ensure_ascii=False)
    m["is_rich_text"] = len(content["styles"]) > 1
    # glow: same bloom params, or none
    glow = look.get("glow")
    if glow:
        d._set_text_glow(seg, True)
        bloom = next(e for e in d.materials["effects"] if e.get("type") == "bloom" and e["id"] in seg["extra_material_refs"])
        bloom["bloom_params"] = copy.deepcopy(glow)
    else:
        d._set_text_glow(seg, False)
    cw._sync_text_flags(m, content["styles"], bool(glow))
    if with_position and look.get("transform"):
        tr = look["transform"]
        clip = seg.setdefault("clip", {})
        clip["transform"] = {"x": float(tr["x"]), "y": float(tr["y"])}
        clip["scale"] = {"x": float(tr["scale"]), "y": float(tr["scale"])}
        clip["rotation"] = float(tr["rotation"])
        seg["uniform_scale"] = {"on": True, "value": float(tr["scale"])}
    return {"segment_id": segment_id, "text": content.get("text"), "position_applied": bool(with_position)}
