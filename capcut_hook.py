"""Check the opening seconds of a video: does something change in every second, is there a sound effect at the very
start, does the same effect come back too soon. Reads the edit only: movement inside the footage is not seen."""

from __future__ import annotations

from typing import Any

import capcut_audiocheck as cacheck
import capcut_writer as cw

US = cw.US
# smallest change within one second that a viewer notices (scale: share of its value)
MOVES = {"Position": 0.05, "Scale": 0.05, "Rotation": 3.0, "Alpha": 0.2, "Mask": 0.05}
SMALL = {"text"}  # new words alone do not refresh the picture
OPENING_S = 2.0   # an effect sound belongs in here
BURST_S = 0.3     # effects closer than this are one run (typing clicks)


def _where(seg: dict[str, Any]) -> tuple[int, int]:
    tr = seg["target_timerange"]
    return tr["start"], tr["start"] + tr["duration"]


def _same_shot(a: dict[str, Any], b: dict[str, Any], mats: dict[str, Any], frame: float) -> bool:
    """b goes on exactly where a stopped: a split, not a cut."""
    ma, mb = (mats.get(s["material_id"], ("", {}))[1] for s in (a, b))
    sa, sb = a.get("source_timerange") or {}, b.get("source_timerange") or {}
    if ma.get("path") != mb.get("path") or a.get("clip") != b.get("clip"):
        return False
    if ma.get("type") == "photo":
        return True
    return abs(sa.get("start", 0) + sa.get("duration", 0) - sb.get("start", 0)) <= frame * 1.5


def _keyframe_moves(d: cw.Draft, seg: dict[str, Any], lo: int, hi: int) -> list[str]:
    """Kinds of keyframed movement seen between lo and hi (timeline µs)."""
    base, rate = d._kf_base_rate(seg)
    start, end = _where(seg)
    a, b = (base + int((min(max(t, start), end) - start) * rate) for t in (lo, hi))
    seen = []
    for c in seg.get("common_keyframes") or []:
        kl = c.get("keyframe_list") or []
        kind = next((k for k in MOVES if k in c.get("property_type", "")), None)
        if kind is None or len(kl) < 2:
            continue
        values = [d._kf_value_at(kl, t) for t in (a, b)] + [k["values"][0] for k in kl if a < k["time_offset"] < b]
        size = max(values) - min(values)
        if kind == "Scale":
            size /= max(abs(v) for v in values) or 1.0
        if size >= MOVES[kind]:
            seen.append("mask" if "Mask" in c["property_type"] else {"Position": "move", "Scale": "zoom",
                                                                    "Rotation": "turn", "Alpha": "fade"}[kind])
    return sorted(set(seen))


def _changes(d: cw.Draft, limit: int) -> tuple[list[tuple[int, int, str]], list[dict[str, Any]]]:
    """(from, to, what) of every visible change before limit, and the segments to look for keyframes in."""
    mats = d._mat_index()
    main = next((t for t in d.tracks if t["type"] == "video"), None)
    out, movers = [], []
    for t in d.tracks:
        kind = t["type"]
        if kind == "audio" or int(t.get("attribute") or 0) & 2:
            continue
        segs = sorted((s for s in t["segments"] if s.get("visible") is not False), key=lambda s: _where(s)[0])
        for i, s in enumerate(segs):
            a, b = _where(s)
            if a >= limit:
                break
            movers.append({"seg": s, "kind": kind})
            before = segs[i - 1] if i and abs(_where(segs[i - 1])[1] - a) < d._frame() / 2 else None
            if t is main:
                if before is None or not _same_shot(before, s, mats, d._frame()):
                    out.append((a, a, "cut"))
            else:
                name = {"video": "overlay", "text": "text", "sticker": "sticker"}.get(kind, "effect")
                if kind != "video" or before is None or not _same_shot(before, s, mats, d._frame()):
                    out.append((a, a, name))
                out.append((b, b, name))
            small = "text" if kind == "text" else "animation"
            for r in s.get("extra_material_refs") or []:
                group, m = mats.get(r, ("", {}))
                for an in m.get("animations") or [] if group == "material_animations" else []:
                    length = int(an.get("duration") or 0)
                    if an.get("type") == "in":
                        out.append((a, a + length, small))
                    elif an.get("type") == "out":
                        out.append((b - length, b, small))
                    else:  # loop, group, caption
                        out.append((a, b, small))
            if kind == "video" and d._is_curve_speed(s):
                out.append((a, b, "speed ramp"))
    return out, movers


def check(d: cw.Draft, until_s: float = 5.0, repeat_s: float = 5.0) -> dict[str, Any]:
    if not 1 <= until_s <= 60:
        raise cw.WriteError("until_s must be 1..60.")
    total = max((_where(s)[1] for t in d.tracks for s in t["segments"]), default=0)
    if not total:
        raise cw.WriteError("The project is empty.")
    limit = min(int(until_s * US), total)
    slack = int(d._frame() / 2)
    changes, movers = _changes(d, limit)
    seconds, issues = [], []
    for lo in range(0, limit, US):
        hi = min(lo + US, limit)
        if lo and hi - lo < US // 2:
            break  # a short rest at the end of the project
        seen = {what for a, b, what in changes if a < hi - slack and
                (b > lo + slack if b > a else a >= max(lo - slack, slack))}  # there from the first frame: no change
        for m in movers:
            a, b = _where(m["seg"])
            if a < hi and b > lo:
                found = _keyframe_moves(d, m["seg"], lo, hi)
                seen |= {"text"} if found and m["kind"] == "text" else set(found)
        seconds.append({"from_s": lo / US, "to_s": round(hi / US, 3), "changes": sorted(seen)})
        if not seen - SMALL:
            issues.append({"type": "text_only" if seen else "nothing_changes", "from_s": lo / US,
                           "to_s": round(hi / US, 3)})

    rows, _ = cacheck.collect(d)
    spans = {s["id"]: _where(s) for t in d.tracks for s in t["segments"]}
    heard = sorted((spans[r["segment_id"]][0], r["kind"], r.get("path") or r.get("missing"), r.get("name") or "")
                   for r in rows)
    first = heard[0][0] if heard else None
    if first is None or first > 0.2 * US:
        issues.append({"type": "silent_start", "sound_from_s": None if first is None else round(first / US, 3)})
    effects = [h for h in heard if h[1] == "sfx"]
    if not any(h[0] < OPENING_S * US for h in effects):
        issues.append({"type": "no_effect_sound", "from_s": 0.0, "to_s": OPENING_S})
    last: dict[str, int] = {}
    for at, _, path, name in effects:
        gap = (at - last[path]) / US if path in last else None
        if gap is not None and BURST_S < gap < repeat_s and last[path] < limit:
            issues.append({"type": "effect_repeated", "name": name, "at_s": round(at / US, 3),
                           "again_after_s": round(gap, 2)})
        last[path] = at
    return {"ok": not issues, "checked_s": round(limit / US, 3), "seconds": seconds, "issues": issues,
            "note": "Counts edits only (cuts, zooms, overlays, effects, sounds). A second with strong movement in the "
                    "footage itself can be fine: look at it with capcut_preview_grid."}
