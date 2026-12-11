"""CapCut Text templates (Text > Text template) and Bubbles (Text > Bubble).

Text templates: a template instance in a draft = one segment on a text track whose material is in
materials.text_templates; that material lists its texts (text_info_resources -> materials.texts) and other parts
(non_text_info_resources: shapes / stickers), each with its own animation materials, which the segment also
references. Building one from the online package means running its layout script, so templates are copied from
instances already used in drafts on this Mac (with the look they were given there), new ids, new texts.

Bubbles: an effect material of type "text_shape" (category "bubble") referenced once by the text segment; the
package is a PNG plus content.json {"textRect": [...]}. Downloaded from CapCut's cached list (effect_type 49)."""

from __future__ import annotations

import copy
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

import capcut_writer as cw

HERE = Path(__file__).resolve().parent
ROOT = Path.home() / "Movies/CapCut/User Data/Projects/com.lveditor.draft"
CATALOG = HERE / "cache" / "text_templates.json"
US = cw.US
_UUID = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}")


class TemplateError(cw.WriteError):
    pass


def _plain_text(m: dict[str, Any] | None) -> str:
    """Text of a text material: content is JSON {"text": ...} in current CapCut, plain text in old drafts."""
    if not m:
        return ""
    raw = m.get("content") or ""
    try:
        c = json.loads(raw)
    except (ValueError, TypeError):
        return str(raw)
    return str(c.get("text", "")) if isinstance(c, dict) else str(raw)


def _texts_of(d: dict[str, Any], M: dict[str, Any]) -> list[str]:
    tm = {m["id"]: m for m in d["materials"].get("texts", [])}
    out = []
    for r in M.get("text_info_resources") or []:
        m = tm.get(r.get("text_material_id"))
        out.append(_plain_text(m))
    return out


def build_catalog() -> list[dict[str, Any]]:
    """Every distinct template used in a draft (by effect id; the most recent use wins)."""
    seen: dict[str, dict[str, Any]] = {}
    for f in ROOT.glob("*/draft_info.json"):
        if f.parent.name.startswith("zz_"):
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (ValueError, OSError, UnicodeDecodeError):
            continue
        T = {m["id"]: m for m in d["materials"].get("text_templates", [])}
        if not T:
            continue
        mt = f.stat().st_mtime
        for t in d.get("tracks") or []:
            for s in t["segments"]:
                M = T.get(s["material_id"])
                if not M:
                    continue
                key = str(M.get("effect_id") or M.get("resource_id") or M["name"])
                vis = s.get("visible", True) is not False
                if key in seen and (seen[key]["_vis"], seen[key]["_mt"]) >= (vis, mt):
                    seen[key]["uses"] += 1
                    continue
                uses = seen[key]["uses"] + 1 if key in seen else 1
                seen[key] = {"id": key, "name": M.get("name") or "", "texts": _texts_of(d, M),
                             "slots": len(M.get("text_info_resources") or []),
                             "parts": len(M.get("non_text_info_resources") or []),
                             "duration_s": s["target_timerange"]["duration"] / US,
                             "package_on_disk": Path(M.get("path") or "/nonexistent").exists(),
                             "source_draft": f.parent.name, "segment_id": s["id"], "uses": uses, "_mt": mt,
                             "_vis": vis}
    rows = sorted(seen.values(), key=lambda r: (-r["uses"], r["name"]))
    CATALOG.parent.mkdir(exist_ok=True)
    CATALOG.write_text(json.dumps({"built": time.strftime("%Y-%m-%d %H:%M"), "templates": rows},
                                  ensure_ascii=False), encoding="utf-8")
    return rows


def catalog(refresh: bool = False) -> list[dict[str, Any]]:
    if refresh or not CATALOG.exists() or time.time() - CATALOG.stat().st_mtime > 6 * 3600:
        return build_catalog()
    return json.loads(CATALOG.read_text(encoding="utf-8"))["templates"]


def find(name: str) -> dict[str, Any]:
    rows = catalog()
    w = name.strip().lower()
    hit = [r for r in rows if r["id"] == name.strip() or r["name"].lower() == w] or \
          [r for r in rows if w in r["name"].lower()]
    if not hit:
        rows = catalog(refresh=True)
        hit = [r for r in rows if r["id"] == name.strip() or r["name"].lower() == w] or \
              [r for r in rows if w in r["name"].lower()]
    if not hit:
        raise TemplateError(f"No text template '{name}' in the drafts on this Mac. Use one in CapCut once (Text > "
                            "Text template), then it can be reused; capcut_list_text_templates shows what there is.")
    if len(hit) > 1 and not any(h["name"].lower() == w or h["id"] == name.strip() for h in hit):
        raise TemplateError(f"'{name}' matches {', '.join(h['name'] for h in hit[:8])}; give the exact name or id.")
    return next((h for h in hit if h["name"].lower() == w or h["id"] == name.strip()), hit[0])


def _set_text(m: dict[str, Any], text: str) -> None:
    """Replace a text material's text, keeping the first style for all of it."""
    try:
        c = json.loads(m["content"])
    except (ValueError, TypeError):
        c = None
    if not isinstance(c, dict):  # old plain-text content
        m["content"] = text
        return
    styles = c.get("styles") or []
    n = len(text.encode("utf-16-le")) // 2
    if styles:
        first = styles[0]
        first["range"] = [0, n]
        c["styles"] = [first]
    c["text"] = text
    m["content"] = json.dumps(c, ensure_ascii=False)


def add_template(d: cw.Draft, name: str, texts: list[str] | None, start_s: float, duration_s: float | None,
                 x: float | None, y: float | None, scale: float | None, track_index: int | None) -> dict[str, Any]:
    row = find(name)
    src_path = ROOT / row["source_draft"] / "draft_info.json"
    src = json.loads(src_path.read_text(encoding="utf-8"))
    idx = {m["id"]: (k, m) for k, v in src["materials"].items() if isinstance(v, list)
           for m in v if isinstance(m, dict) and "id" in m}
    seg = next((s for t in src["tracks"] for s in t["segments"] if s["id"] == row["segment_id"]), None)
    if seg is None:
        raise TemplateError(f"The template instance in '{row['source_draft']}' changed; run "
                            "capcut_list_text_templates(refresh=true).")
    M = idx[seg["material_id"]][1]
    need: list[str] = [M["id"]]
    for r in M.get("text_info_resources") or []:
        need.append(r["text_material_id"])
        need += r.get("extra_material_refs") or []
    for r in M.get("non_text_info_resources") or []:
        need += r.get("extra_material_refs") or []
    need += seg.get("extra_material_refs") or []
    need = list(dict.fromkeys(i for i in need if i in idx))
    # copy the whole bundle with fresh ids (ids are UUID strings; swap them all in one pass)
    bundle = {"seg": seg, "mats": [[idx[i][0], idx[i][1]] for i in need]}
    blob = json.dumps(bundle, ensure_ascii=False)
    # paths inside the source draft are written as a placeholder holding that draft's id: make them absolute
    blob = re.sub(r"##_draftpath_placeholder_[0-9A-Fa-f-]+_##", str(src_path.parent).replace("\\", "/"), blob)
    # only material / segment ids get new ids; the ids of the template's own parts (text_info_resources[].id,
    # non_text_info_resources[].name) are the layer names in the package script and must stay as they are,
    # or CapCut falls back to the package's sample texts (or draws nothing)
    old_ids = {seg["id"], *need}
    remap = {o: str(uuid.uuid4()).upper() for o in old_ids}
    blob = _UUID.sub(lambda m_: remap.get(m_.group(0), m_.group(0)), blob)
    bundle = json.loads(blob)
    seg2 = bundle["seg"]
    mats = bundle["mats"]
    M2 = next(m for k, m in mats if k == "text_templates")
    texts_by_id = {m["id"]: m for k, m in mats if k == "texts"}
    slots = M2.get("text_info_resources") or []
    if texts:
        if len(texts) > len(slots):
            raise TemplateError(f"'{row['name']}' has {len(slots)} text(s); got {len(texts)}.")
        for r, t in zip(slots, texts):
            if t is not None and r["text_material_id"] in texts_by_id:
                _set_text(texts_by_id[r["text_material_id"]], str(t))
    # timing: the template's parts keep their own timing inside the template; scale it to a new length
    old_dur = seg2["target_timerange"]["duration"]
    dur = int(round((duration_s if duration_s else old_dur / US) * US))
    f = dur / old_dur if old_dur else 1.0
    if abs(f - 1) > 1e-6:
        for r in (M2.get("text_info_resources") or []) + (M2.get("non_text_info_resources") or []):
            ai = r.get("attach_info") or {}
            if "start_time" in ai:
                ai["start_time"] = int(round(ai["start_time"] * f))
            if "duration" in ai:
                ai["duration"] = int(round(ai["duration"] * f))
    start = int(round(start_s * US))
    for k, m in mats:
        d.materials.setdefault(k, []).append(m)
    track = d.pick_track("text", start, dur, track_index)
    seg2["target_timerange"] = {"start": start, "duration": dur}
    clip = seg2.setdefault("clip", {})
    tf = clip.setdefault("transform", {"x": 0.0, "y": 0.0})
    if x is not None:
        tf["x"] = float(x)
    if y is not None:
        tf["y"] = float(y)
    if scale is not None:
        clip["scale"] = {"x": float(scale), "y": float(scale)}
    seg2["common_keyframes"] = []
    seg2["visible"] = True  # the source instance may have been hidden in its draft
    layer = d._render_layer(track)
    seg2["track_render_index"] = layer
    seg2["render_index"] = 14000 + layer
    track["segments"].append(seg2)
    track["segments"].sort(key=lambda s: s["target_timerange"]["start"])
    out = {"segment_id": seg2["id"], "template": row["name"], "id": row["id"], "track": d.tracks.index(track),
           "start_s": start / US, "duration_s": dur / US, "texts": _texts_of(d.data, M2),
           "copied_from": row["source_draft"]}
    if not row["package_on_disk"]:
        out["note"] = ("The template's package is no longer in CapCut's cache; CapCut downloads it again when the "
                       "project opens (needs internet).")
    if abs(f - 1) > 1e-6:
        out["timing"] = f"Inner timing scaled x{f:.2f} to the new length."
    return out


# ---------------------------------------------------------------- bubbles

BUBBLE_TPL = HERE / "templates" / "text_shape.json"


def set_bubble(d: cw.Draft, segment_id: str, bubble: dict[str, Any] | None) -> dict[str, Any]:
    track, seg, _ = d.find_segment(segment_id)
    if track["type"] != "text":
        raise TemplateError("Bubbles go on text segments.")
    effs = d.materials.setdefault("effects", [])
    shp = {e["id"] for e in effs if e.get("type") == "text_shape"}
    old = [r for r in seg["extra_material_refs"] if r in shp]
    seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in shp]
    still = {r for t in d.tracks for x in t["segments"] for r in x.get("extra_material_refs", [])}
    d.materials["effects"] = [e for e in effs if not (e["id"] in old and e["id"] not in still)]
    if bubble is None:
        if not old:
            raise TemplateError("That text has no bubble.")
        return {"segment_id": segment_id, "removed_bubble": True}
    m = copy.deepcopy(json.loads(BUBBLE_TPL.read_text(encoding="utf-8")))
    m.update(id=cw.new_id(), effect_id=bubble["resource_id"], resource_id=bubble["resource_id"],
             third_resource_id="", name=bubble["name"], path=bubble["path"], category_id="bubble",
             category_name="Bubble", sub_type="manual_stretch", request_id="", value=1.0, visible=True)
    d.materials["effects"].append(m)
    seg["extra_material_refs"].append(m["id"])
    return {"segment_id": segment_id, "bubble": bubble["name"], "id": bubble["resource_id"]}
