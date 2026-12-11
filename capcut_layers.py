"""Track (layer) order and cut-outs.

CapCut stacks tracks in their list order in draft_info.json: later tracks are drawn on top (checked in CapCut
9.9 on TradeQ4 / MobilityShow_CTA). Moving a track = moving it in that list and renumbering the segments'
render indexes the way CapCut writes them. A "cut-out" puts a copy of the speaker with Auto removal (background
removal) above the effect tracks, so fireworks / confetti play behind the speaker but in front of the scene."""

from __future__ import annotations

from typing import Any

import capcut_clipfx as cfx
import capcut_writer as cw

US = cw.US
VISUAL = ("video", "sticker", "text", "effect", "filter", "adjust")


class LayerError(cw.WriteError):
    pass


def renumber(d: cw.Draft) -> None:
    for i, t in enumerate(d.tracks):
        layer = [x for x in d.tracks if x["type"] == t["type"]].index(t)
        for s in t["segments"]:
            s["track_render_index"] = i
            if t["type"] == "video":
                s["render_index"] = 0 if layer == 0 else 11000 + layer
            elif t["type"] in ("text", "sticker"):
                s["render_index"] = 14000 + layer
            elif t["type"] == "effect":
                s["render_index"] = 11000 + layer
            elif t["type"] in ("filter", "adjust"):
                s["render_index"] = 10000 + layer


def _label(m: dict[str, Any]) -> str:
    import json as _j
    if m.get("type") == "text" or "content" in m:
        raw = m.get("content") or ""
        try:
            raw = _j.loads(raw).get("text", raw) if raw.startswith("{") else raw
        except ValueError:
            pass
        return str(raw).replace("\n", " ")[:24]
    return str(m.get("name") or m.get("material_name") or (m.get("path") or "").split("/")[-1] or m.get("type") or "")[:24]


def describe(d: cw.Draft) -> list[dict[str, Any]]:
    out = []
    idx = d._mat_index()
    for i, t in enumerate(d.tracks):
        segs = t["segments"]
        names = [_label(idx.get(s["material_id"], ("", {}))[1] or {}) or "?" for s in segs[:3]]
        row: dict[str, Any] = {
            "index": i, "type": t["type"], "name": t.get("name") or "", "segments": len(segs),
            "span_s": [round(min((s["target_timerange"]["start"] for s in segs), default=0) / US, 2),
                       round(max((s["target_timerange"]["start"] + s["target_timerange"]["duration"]
                                  for s in segs), default=0) / US, 2)],
            "first": names,
        }
        attr = int(t.get("attribute") or 0)
        if attr & 1:
            row["muted"] = True
        if attr & 2:
            row["hidden"] = True
        hidden_segs = sum(1 for s in segs if s.get("visible") is False)
        if hidden_segs:
            row["hidden_segments"] = hidden_segs
        out.append(row)
    return out


def move_track(d: cw.Draft, track: int, to: int | None = None, above: int | None = None,
               below: int | None = None) -> dict[str, Any]:
    n = len(d.tracks)
    if not 0 <= track < n:
        raise LayerError(f"track must be 0..{n - 1}.")
    main = next((i for i, t in enumerate(d.tracks) if t["type"] == "video"), None)
    if track == main:
        raise LayerError("The main video track stays at the bottom.")
    t = d.tracks[track]
    ref = d.tracks[above] if above is not None else d.tracks[below] if below is not None else None
    d.tracks.pop(track)
    if ref is not None:
        pos = d.tracks.index(ref) + (1 if above is not None else 0)
    elif to is not None:
        pos = max(0, min(int(to), len(d.tracks)))
    else:
        raise LayerError("Give to, above or below.")
    if main is not None and pos <= d.tracks.index(next(x for x in d.tracks if x["type"] == "video")):
        pos = d.tracks.index(next(x for x in d.tracks if x["type"] == "video")) + 1
    d.tracks.insert(pos, t)
    renumber(d)
    return {"moved": t["type"], "now_index": d.tracks.index(t), "order": describe(d)}


def reorder(d: cw.Draft, order: list[int]) -> dict[str, Any]:
    n = len(d.tracks)
    if sorted(order) != list(range(n)):
        raise LayerError(f"order must list every track index 0..{n - 1} once (bottom first).")
    main = next((i for i, t in enumerate(d.tracks) if t["type"] == "video"), None)
    if main is not None and order[0] != main and any(d.tracks[i]["type"] == "video" for i in order[:order.index(main)]):
        raise LayerError("The main video track must stay below the other video tracks.")
    d.data["tracks"] = [d.tracks[i] for i in order]
    renumber(d)
    return {"order": describe(d)}


def cutout(d: cw.Draft, segment_id: str, start_s: float | None, end_s: float | None,
           above_tracks: list[int] | None = None) -> dict[str, Any]:
    """Copy the clip (span) with background removal onto its own track, placed above every effect track (and any
    given above_tracks) that overlaps it, but below text / stickers / graphics added after."""
    trk, seg, _ = d.find_segment(segment_id)
    if trk["type"] != "video":
        raise LayerError("Cut-outs are made from a video clip.")
    tr = seg["target_timerange"]
    a = int(round((start_s if start_s is not None else tr["start"] / US) * US))
    b = int(round((end_s if end_s is not None else (tr["start"] + tr["duration"]) / US) * US))
    a, b = max(a, tr["start"]), min(b, tr["start"] + tr["duration"])
    f = d._frame()
    a, b = int(round(round(a / f) * f)), int(round(round(b / f) * f))
    if b - a < f:
        raise LayerError("The span is outside the clip.")
    cp = cfx.copy_span(d, seg, a, b, volume=0.0, keep_kinds_skip=("transitions", "common_mask", "material_animations"))
    # keep clip-level effects (colour looks) but as own copies
    idx = d._mat_index()
    for r in list(seg.get("extra_material_refs") or []):
        kind, mm = idx.get(r, ("", None))
        if kind == "video_effects" and mm is not None:
            import copy as _c
            nm = _c.deepcopy(mm)
            nm["id"] = cw.new_id()
            d.materials["video_effects"].append(nm)
            cp["extra_material_refs"].append(nm["id"])
    new = __import__("copy").deepcopy(cw._tpl("video")["track"])
    new.update(id=cw.new_id(), segments=[cp], name="", is_default_name=True, flag=0, attribute=0)
    over = [i for i, t in enumerate(d.tracks) if t["type"] == "effect" and not d._free(t, a, b - a)]
    over += list(above_tracks or [])
    pos = max(over + [d.tracks.index(trk)]) + 1
    d.tracks.insert(pos, new)
    d.set_clip_remove_bg(cp["id"], True)
    renumber(d)
    return {"cutout_segment_id": cp["id"], "track": d.tracks.index(new), "start_s": a / US, "end_s": b / US,
            "placed_above": sorted(set(over)), "order": describe(d),
            "note": "CapCut computes the cut-out (Auto removal) when the project opens; give it a moment."}
