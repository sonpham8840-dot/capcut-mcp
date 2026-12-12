"""Clip-level video effects (an effect that applies to one clip only, CapCut's "apply to clip") and blurring a
region of a clip (phone number, licence plate, face) the way the Vietmap edits do it: a copy of the clip on a
track above, only for the seconds the region is visible, with CapCut's Blur effect on the copy and a Rectangle
mask over the region (optionally following it with object tracking)."""

from __future__ import annotations

import copy
from typing import Any

import capcut_tracking as ctrack
import capcut_writer as cw

US = cw.US


class ClipFxError(cw.WriteError):
    pass


def add_clip_effect(d: cw.Draft, segment_id: str, name: str, params: dict[str, float] | None = None) -> dict[str, Any]:
    """Put a downloaded video effect on one clip (materials.video_effects + the clip's extra_material_refs, as
    CapCut writes it: 68 clip-level Blur uses in the drafts on this Mac). Replaces the same effect if present."""
    track, seg, _ = d.find_segment(segment_id)
    if track["type"] != "video":
        raise ClipFxError("Clip effects go on video / image clips.")
    m = copy.deepcopy(cw.find_effect(name))
    m["id"] = cw.new_id()
    for k in ("enable_mask", "effect_mask", "bind_segment_id"):
        m.pop(k, None)
    m.update(apply_target_type=0, render_index=11000, track_render_index=0, time_range=None, common_keyframes=[],
             value=1.0, request_id="")
    for p in m.get("adjust_params") or []:
        if p.get("default_value") is not None:
            p["value"] = p["default_value"]
    if params:
        known = {p["name"].removeprefix("effects_adjust_"): p for p in m.get("adjust_params") or []}
        for k, v in params.items():
            key = k.removeprefix("effects_adjust_")
            if key not in known:
                raise ClipFxError(f"Effect '{m['name']}' has no parameter '{k}'. It has: {', '.join(known) or 'none'}.")
            known[key]["value"] = float(v)
    ve = d.materials.setdefault("video_effects", [])
    mine = {x["id"]: x for x in ve}
    same = [r for r in seg["extra_material_refs"] if r in mine and mine[r].get("name") == m["name"]]
    seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in same]
    used = {r for t in d.tracks for s in t["segments"] for r in s.get("extra_material_refs", [])}
    d.materials["video_effects"] = [x for x in ve if not (x["id"] in same and x["id"] not in used)]
    d.materials["video_effects"].append(m)
    seg["extra_material_refs"].append(m["id"])
    return {"segment_id": segment_id, "effect": m["name"],
            "params": {p["name"].removeprefix("effects_adjust_"): p["value"] for p in m.get("adjust_params") or []},
            **({"replaced": True} if same else {})}


def remove_clip_effect(d: cw.Draft, segment_id: str, name: str | None) -> dict[str, Any]:
    _, seg, _ = d.find_segment(segment_id)
    ve = {x["id"]: x for x in d.materials.get("video_effects", [])}
    drop = [r for r in seg["extra_material_refs"] if r in ve and (name is None or ve[r].get("name", "").lower() == name.lower())]
    if not drop:
        raise ClipFxError("That clip has no such effect.")
    seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in drop]
    used = {r for t in d.tracks for s in t["segments"] for r in s.get("extra_material_refs", [])}
    d.materials["video_effects"] = [x for x in d.materials["video_effects"] if not (x["id"] in drop and x["id"] not in used)]
    return {"segment_id": segment_id, "removed": [ve[r]["name"] for r in drop]}


def list_clip_effects(d: cw.Draft, segment_id: str) -> list[dict[str, Any]]:
    _, seg, _ = d.find_segment(segment_id)
    ve = {x["id"]: x for x in d.materials.get("video_effects", [])}
    return [{"effect": ve[r]["name"], "params": {p["name"].removeprefix("effects_adjust_"): p.get("value")
                                                 for p in ve[r].get("adjust_params") or []}}
            for r in seg["extra_material_refs"] if r in ve]


def _canvas(d: cw.Draft) -> tuple[int, int]:
    cv = d.data.get("canvas_config") or {}
    return int(cv.get("width") or 1080), int(cv.get("height") or 1920)


def copy_span(d: cw.Draft, seg: dict[str, Any], a: int, b: int, volume: float = 0.0,
              keep_kinds_skip: tuple[str, ...] = ("transitions", "video_effects", "common_mask", "material_animations")
              ) -> dict[str, Any]:
    """A copy of seg for timeline span [a, b) with its own companion materials (colour, LUT, speed, canvas ...);
    keyframes kept (they are in source time). Not placed on a track."""
    tr = seg["target_timerange"]
    cp = copy.deepcopy(seg)
    cp["id"] = cw.new_id()
    speed = float(seg.get("speed") or 1.0)
    src = seg.get("source_timerange")
    if src:
        cp["source_timerange"] = {"start": int(src["start"] + (a - tr["start"]) * speed), "duration": int((b - a) * speed)}
    cp["target_timerange"] = {"start": a, "duration": b - a}
    cp["volume"] = volume
    idx = d._mat_index()
    refs = []
    for r in seg.get("extra_material_refs") or []:
        kind, mm = idx.get(r, ("", None))
        if mm is None or kind in keep_kinds_skip:
            continue
        nm = copy.deepcopy(mm)
        nm["id"] = cw.new_id()
        if kind == "speeds":
            nm["speed"] = speed
        d.materials.setdefault(kind, []).append(nm)
        refs.append(nm["id"])
    cp["extra_material_refs"] = refs
    return cp


def blur_region(d: cw.Draft, segment_id: str, box_px: list[float], start_s: float | None, end_s: float | None,
                strength: float = 0.6, feather: float = 8.0, round_corner: float = 20.0, effect: str = "Blur",
                track: bool = False, fps: float = 10.0, effect_layer: bool = False, follow_scale: bool = False) -> dict[str, Any]:
    """Blur box_px [x0, y0, x1, y1] (canvas pixels, top-left origin) of a clip between start_s and end_s
    (timeline seconds; default the clip's whole time): copy the clip onto a track above for that span, put the
    Blur effect on the copy and a Rectangle mask over the box. track=True follows the region with SAM 2.1."""
    trk, seg, _ = d.find_segment(segment_id)
    if trk["type"] != "video":
        raise ClipFxError("blur_region works on a video / image clip.")
    m = d._material_of(seg)
    tr = seg["target_timerange"]
    a = int(round((start_s if start_s is not None else tr["start"] / US) * US))
    b = int(round((end_s if end_s is not None else (tr["start"] + tr["duration"]) / US) * US))
    a, b = max(a, tr["start"]), min(b, tr["start"] + tr["duration"])
    f = d._frame()
    a, b = int(round(round(a / f) * f)), int(round(round(b / f) * f))
    if b - a < f:
        raise ClipFxError("The blur span is outside the clip or shorter than a frame.")
    W, H = _canvas(d)
    x0, y0, x1, y1 = (float(v) for v in box_px)
    if x1 <= x0 or y1 <= y0:
        raise ClipFxError("box_px is [x0, y0, x1, y1] with x1 > x0 and y1 > y0 (canvas pixels from the top-left).")
    if effect_layer:
        fx = d.add_effect(effect, a / US, (b - a) / US, {"blur": strength}, None)
        dest, cp, _ = d.find_segment(fx["segment_id"])
        mx, my = (x0 + x1) / W - 1, 1 - (y0 + y1) / H
        dw, dh = W, H
        mw, mh = (x1 - x0) / W, (y1 - y0) / H
    else:
        cx, cy, dw, dh = ctrack._display_rect(d, seg, m)  # centre-origin px, y up

        def to_mask(bx: float, by: float) -> tuple[float, float]:
            """canvas px (top-left origin) -> mask centre in clip units (0 = clip centre, 1 = edge, y up)."""
            return ((bx - W / 2) - cx) / (dw / 2), ((H / 2 - by) - cy) / (dh / 2)

        mx, my = to_mask((x0 + x1) / 2, (y0 + y1) / 2)
        mw, mh = (x1 - x0) / dw, (y1 - y0) / dh
        # copy the clip for [a, b): same media, transform, colour; on a free video track above every picture showing
        cp = copy_span(d, seg, a, b, volume=0.0)
        # right above the clip's own track, so every overlay / text / logo above stays on top of the blur;
        # reuse that track only if it already holds nothing but earlier blur copies
        src_i = d.tracks.index(trk)
        nxt = d.tracks[src_i + 1] if src_i + 1 < len(d.tracks) else None
        idx = d._mat_index()

        def is_blur_copy(sg: dict[str, Any]) -> bool:
            return any(idx.get(r, ("", {}))[0] == "video_effects" and
                       str((idx.get(r, ("", {}))[1] or {}).get("name", "")).lower() == effect.lower()
                       for r in sg.get("extra_material_refs", [])) and sg.get("volume", 1) == 0
        if nxt is not None and nxt["type"] == "video" and nxt["segments"] and \
                all(is_blur_copy(sg) for sg in nxt["segments"]) and d._free(nxt, a, b - a):
            dest = nxt
        else:
            dest = copy.deepcopy(cw._tpl("video")["track"])
            dest.update(id=cw.new_id(), segments=[], name="", is_default_name=True, flag=0, attribute=0)
            d.tracks.insert(src_i + 1, dest)
        dest["segments"].append(cp)
        dest["segments"].sort(key=lambda s: s["target_timerange"]["start"])
        from capcut_layers import renumber
        renumber(d)
        fx = add_clip_effect(d, cp["id"], effect, {"blur": strength} if effect.lower() == "blur" else None)
    d.set_clip_mask(cp["id"], "Rectangle", mx, my, mw, mh, 0.0, feather, round_corner, False)
    out = {"blur_segment_id": cp["id"], "track": d.tracks.index(dest), "start_s": a / US, "end_s": b / US,
           "box_px": [round(x0), round(y0), round(x1), round(y1)], "effect": fx["params"],
           "mask": {"x": round(mx, 4), "y": round(my, 4), "width": round(mw, 4), "height": round(mh, 4)}}
    if seg.get("common_keyframes"):
        out["note"] = ("The clip has keyframes (zoom / move): the copy moves with it, but the mask is placed for the "
                       "framing at the start; if the region slides in the frame, use track=true.")
    if track:
        path = ctrack.track_path(d, cp, box=[(x0 - W / 2) / (W / 2), (H / 2 - y0) / (H / 2),
                                             (x1 - W / 2) / (W / 2), (H / 2 - y1) / (H / 2)],
                                 at_s=a / US, video_segment_id=seg["id"], fps=fps)
        ref = path["ref"]
        kfs = []
        for t, x, y, size in zip(path["t"], path["x"], path["y"], path["s"]):
            rel = t - a
            if not 0 <= rel <= b - a:
                continue
            dx = (x - path["x"][ref]) * (W / 2) / (dw / 2)
            dy = (y - path["y"][ref]) * (H / 2) / (dh / 2)
            kfs.append({"time_s": round(rel / US, 4), "x": round(mx + dx, 5), "y": round(my + dy, 5)})
            if follow_scale and path["s"][ref] > 0:
                ratio = size / path["s"][ref]
                kfs[-1].update(width=mw * ratio, height=mh * ratio)
        if kfs:
            d.add_mask_keyframes(cp["id"], kfs, "linear", False)
        out["tracked_keyframes"] = len(kfs)
        out["object_moved"] = round(path["moved"], 3)
        out["timings"] = path["timings"]
    return out
