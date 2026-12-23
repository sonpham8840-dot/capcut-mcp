"""Timeline marks, timeline comparisons and checks on rendered media."""

from __future__ import annotations

import json
import math
import re
import subprocess
from collections import defaultdict
from pathlib import Path

import capcut_writer as cw


def markers(info):
    group = info.get("time_marks") or {}
    return sorted(group.get("mark_items") or [], key=lambda item: item["time_range"]["start"])


def marker_row(item):
    return {"marker_id": item["id"], "time_s": item["time_range"]["start"] / cw.US,
            "title": item["title"], "color": item["color"]}


def edit_marker(info, action, marker_id, time_s, title, color):
    items = markers(info)
    item = next((m for m in items if m["id"] == marker_id), None)
    if action not in ("add", "update", "delete"):
        raise cw.WriteError("action must be add, update or delete.")
    if action != "add" and item is None:
        raise cw.WriteError("Marker id not found on this timeline.")
    if action == "add" and (marker_id is not None or time_s is None or title is None):
        raise cw.WriteError("Adding a marker requires time_s and title. Omit marker_id.")
    if action == "delete":
        items.remove(item)
    else:
        if title is not None and not title.strip():
            raise cw.WriteError("Marker title must not be blank.")
        if color is not None and not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise cw.WriteError("Marker color must be #RRGGBB.")
        if time_s is not None:
            if not math.isfinite(time_s) or not 0 <= time_s <= (info.get("duration") or 0) / cw.US:
                raise cw.WriteError("Marker time is outside the timeline.")
            fps = info.get("fps") or 30
            start = min(info.get("duration") or 0, round(round(time_s * fps) * cw.US / fps))
        if action == "add":
            item = {"id": cw.new_id(), "time_range": {"start": start, "duration": 0},
                    "title": title, "color": color or "#00c1cd"}
            items.append(item)
        else:
            if time_s is not None:
                item["time_range"]["start"] = start
            if title is not None:
                item["title"] = title
            if color is not None:
                item["color"] = color
    group = info.get("time_marks") or {"id": cw.new_id()}
    group["mark_items"] = sorted(items, key=lambda m: m["time_range"]["start"])
    info["time_marks"] = group
    return {"action": action, **marker_row(item)}


def _range(value):
    if value is None:
        return None
    return {key + "_s": value.get(key, 0) / cw.US for key in ("start", "duration")}


def _segments(info):
    index = {m["id"]: (kind, m) for kind, materials in info.get("materials", {}).items()
             for m in materials or [] if isinstance(m, dict) and m.get("id")}
    for i, track in enumerate(info.get("tracks", [])):
        for seg in track.get("segments", []):
            kind, m = index.get(seg.get("material_id"), ("", {}))
            text = m.get("content") if kind == "texts" else None
            if text:
                try:
                    text = json.loads(text).get("text", text)
                except (ValueError, AttributeError, TypeError):
                    pass
            refs = []
            for ref in seg.get("extra_material_refs") or []:
                group, mat = index.get(ref, ("", {}))
                if group in ("effects", "video_effects", "common_mask", "material_animations"):
                    refs.append({"type": group, **{k: mat[k] for k in
                                 ("name", "resource_id", "value", "adjust_params", "config", "effect_mask")
                                 if k in mat}})
            yield {"segment_id": seg["id"], "track": i, "track_type": track["type"],
                   "track_name": track.get("name") or "", "timeline": _range(seg["target_timerange"]),
                   "source_range": _range(seg.get("source_timerange")), "path": m.get("path") or None,
                   "name": m.get("name") or m.get("material_name") or None, "text": text,
                   "volume": seg.get("volume", 1), "visible": seg.get("visible", True),
                   "track_attribute": track.get("attribute", 0),
                   "speed": seg.get("speed", 1), "transform": seg.get("clip"), "effects": refs}


def compare(before, after):
    old = {s["segment_id"]: s for s in _segments(before)}
    new = {s["segment_id"]: s for s in _segments(after)}
    pairs = [(old.pop(key), new.pop(key)) for key in old.keys() & new.keys()]
    # Independent copies can regenerate IDs. Only pair a unique asset on each side.
    def by_asset(rows):
        groups = defaultdict(list)
        for row in rows.values():
            asset = row["path"] or row["text"]
            if asset:
                groups[row["track_type"], asset].append(row)
        return groups

    right = by_asset(new)
    for asset, left in by_asset(old).items():
        items = right.get(asset, [])
        if len(left) == len(items) == 1:
            pairs.append((old.pop(left[0]["segment_id"]), new.pop(items[0]["segment_id"])))
    changes = []
    for a, b in pairs:
        fields = {k: {"before": a[k], "after": b[k]} for k in a
                  if k != "segment_id" and a[k] != b[k]}
        if fields:
            changes.append({"change": "modified", "before_id": a["segment_id"],
                            "after_id": b["segment_id"], "time_s": b["timeline"]["start_s"], "fields": fields})
    for label, rows in (("removed", old), ("added", new)):
        changes.extend({"change": label, "time_s": row["timeline"]["start_s"], **row} for row in rows.values())
    return sorted(changes, key=lambda row: (row["time_s"], row["change"], row.get("segment_id", row.get("after_id"))))


# ---------------------------------------------------------------- what a hand edit left behind

SFX_MAX_S = 8.0       # as capcut_audio_check: a library sound shorter than this is an effect
LAYERS = ("adjust", "effect", "filter")


def _fills(info, seg, m):
    """Whether a clip covers the whole canvas (CapCut fits it inside the canvas at scale 1). A PNG can be
    transparent, so it never counts."""
    canvas = info.get("canvas_config") or {}
    cw_, ch, w, h = (float(v or 0) for v in (canvas.get("width"), canvas.get("height"), m.get("width"), m.get("height")))
    clip = seg.get("clip") or {}
    if min(cw_, ch, w, h) <= 0 or str(m.get("path") or "").lower().endswith(".png") or (clip.get("rotation") or 0) % 360:
        return False
    crop = m.get("crop") or {}
    w *= abs(crop.get("upper_right_x", 1) - crop.get("upper_left_x", 0)) or 1
    h *= abs(crop.get("lower_left_y", 1) - crop.get("upper_left_y", 0)) or 1
    fit = min(cw_ / w, ch / h)
    scale, at = clip.get("scale") or {}, clip.get("transform") or {}
    # transform: 1.0 = half the canvas
    return all(size * fit * float(scale.get(k, 1)) / 2 - abs(float(at.get(k, 0))) * side / 2 >= side * .49
               for k, size, side in (("x", w, cw_), ("y", h, ch)))


def _items(info):
    """Every segment with the fields the review needs; times in seconds."""
    index = {m["id"]: (kind, m) for kind, materials in info.get("materials", {}).items() if isinstance(materials, list)
             for m in materials if isinstance(m, dict) and m.get("id")}
    main = next((t for t in info.get("tracks", []) if t["type"] == "video"), None)
    rows = []
    for track in info.get("tracks", []):
        attr = int(track.get("attribute") or 0)
        for seg in track.get("segments", []):
            kind, m = index.get(seg.get("material_id"), ("", {}))
            name = m.get("name") or m.get("material_name") or ""
            if kind == "texts":
                try:
                    name = json.loads(m.get("content") or "{}").get("text") or name
                except (ValueError, AttributeError):
                    pass
            start = seg["target_timerange"]["start"] / cw.US
            length = seg["target_timerange"]["duration"] / cw.US
            shown = seg.get("visible") is not False and not (attr & 2)
            alpha = (seg.get("clip") or {}).get("alpha")
            if track["type"] == "video" and alpha == 0 and not seg.get("common_keyframes"):
                shown = False
            if track["type"] == "audio":
                shown = shown and not (attr & 1) and float(seg.get("volume", 1.0)) > 0
            rows.append({"id": seg["id"], "type": track["type"], "main": track is main, "name": name[:60],
                         "start": start, "end": start + length, "shown": shown,
                         "fills": track["type"] == "video" and _fills(info, seg, m),
                         "sfx": track["type"] == "audio" and m.get("type") == "sound" and length < SFX_MAX_S,
                         "transition": next((index[r][1].get("name") or "transition"
                                             for r in seg.get("extra_material_refs") or []
                                             if index.get(r, ("",))[0] == "transitions"), None)})
    return sorted(rows, key=lambda r: (r["start"], r["end"]))


def _row(item):
    return {"segment_id": item["id"], "track_type": item["type"], "name": item["name"],
            "start_s": round(item["start"], 3), "end_s": round(item["end"], 3)}


def _holes(spans, start, end, least):
    """Parts of start..end that no span covers."""
    out, at = [], start
    for a, b in sorted(spans):
        if a - at > least:
            out.append((at, min(a, end)))
        at = max(at, b)
        if at >= end:
            break
    if end - at > least:
        out.append((at, end))
    return [(a, b) for a, b in out if b - a > least]


def _picture_issues(items, frame, window):
    clips = [i for i in items if i["type"] == "video" and i["shown"]]
    everything = max((i["end"] for i in items), default=0.0)
    start, end = window or (0.0, everything)
    if not clips:
        return []
    last = min(end, max(i["end"] for i in clips))
    issues = []
    holes = _holes([(i["start"], i["end"]) for i in clips], start, last, frame * .5)
    for a, b in holes:
        issues.append({"type": "black_gap", "start_s": a, "end_s": b})
    for a, b in _holes([(i["start"], i["end"]) for i in clips if i["main"] or i["fills"]],
                       start, last, frame * .5):
        if not any(x < b and a < y for x, y in holes):
            issues.append({"type": "overlay_only", "start_s": a, "end_s": b,
                           "overlays": [_row(i) for i in clips if i["start"] < b and a < i["end"]][:4]})
    if end - last > frame * .5:
        because = [i for i in items if i["end"] > last + frame * .5]
        issues.append({"type": "black_tail", "start_s": last, "end_s": end,
                       "because": [{**_row(i), "hidden_or_muted": not i["shown"]} for i in because][:8]})
    for issue in issues:  # the clips around it name the same hole before and after an edit that moved it
        a, b = issue["start_s"], issue["end_s"]
        issue["key"] = (issue["type"], next((i["id"] for i in reversed(clips) if i["end"] <= a + frame), None),
                        next((i["id"] for i in clips if i["start"] >= b - frame), None))
    return issues


def _events(items, frame):
    """What a sound can belong to: something appearing (text, sticker, overlay), a transition, a cut."""
    out = []
    clips = [i for i in items if i["type"] == "video" and i["shown"]]
    for i in items:
        if i["type"] in ("text", "sticker") and i["shown"]:
            out.append({"kind": i["type"], "id": i["id"], "at": i["start"], "name": i["name"]})
    for i in clips:
        if i["transition"]:
            out.append({"kind": "transition", "id": i["id"], "at": i["end"], "name": i["transition"]})
        out.append({"kind": "cut" if i["main"] else "overlay", "id": i["id"], "at": i["start"], "name": i["name"]})
    return out


APPEARS = ("text", "sticker", "overlay")


def _owner(sound, events):
    """The event a sound was placed on: the text it starts with, else a transition it sounds over, else a text or
    cut inside it."""
    def near(kinds, a, b):
        found = [e for e in events if e["kind"] in kinds and a <= e["at"] <= b]
        return min(found, key=lambda e: abs(e["at"] - sound["start"])) if found else None
    s, e = sound["start"], sound["end"]
    return (near(("text", "sticker"), s - .05, s + .05) or near(("transition",), s - .1, e)
            or near(("text", "sticker"), s - .15, e) or near(("overlay", "cut"), s - .1, e))


def _sound_issues(old, new, frame):
    issues = []
    old_by_id = {i["id"]: i for i in old}
    before, after = _events(old, frame), _events(new, frame)
    for sound in (i for i in new if i["sfx"] and i["shown"]):
        was = old_by_id.get(sound["id"])
        if not was or not was["shown"]:
            continue  # added by hand: meant to be there
        owner = _owner(was, before)
        if owner is None:
            continue
        offset = owner["at"] - was["start"]
        want = sound["start"] + offset
        # still matched: the same kind of event sits at the same point of the sound
        kinds = APPEARS if owner["kind"] in APPEARS else (owner["kind"],)
        if any(e["kind"] in kinds and abs(e["at"] - want) <= .1 for e in after):
            continue
        # a loose match (text somewhere inside the sound) loses to a transition the sound now plays over
        if abs(offset) > .05 and owner["kind"] in APPEARS and any(
                e["kind"] == "transition" and sound["start"] - .1 <= e["at"] <= sound["end"] for e in after):
            continue
        same = next((e for e in after if e["kind"] == owner["kind"] and e["id"] == owner["id"]), None)
        row = {**_row(sound), "belonged_to": {"kind": owner["kind"], "name": owner["name"],
                                             "segment_id": owner["id"], "was_at_s": owner["at"]}}
        if same:
            issues.append({"type": "sound_off", **row, "now_at_s": same["at"], "off_s": same["at"] - want})
        else:
            others = [{"kind": e["kind"], "name": e["name"], "at_s": round(e["at"], 3)} for e in after
                      if sound["start"] - .1 <= e["at"] <= sound["end"]]
            issues.append({"type": "leftover_sound", **row, **({"still_under_it": others[:4]} if others else {})})
    return issues


def _transition_issues(old, new, frame):
    issues = []
    now = {i["id"]: i for i in new}
    clips = [i for i in old if i["type"] == "video" and i["shown"]]
    for a in clips:
        if not a["transition"]:
            continue
        b = next((i for i in clips if i["main"] == a["main"] and i is not a and abs(i["start"] - a["end"]) < frame * .5), None)
        a2, b2 = now.get(a["id"]), now.get(b["id"]) if b else None
        if not a2 or not a2["shown"] or a2["transition"]:
            continue  # the clip itself was removed, or the cut still has one
        meet = bool(b2 and b2["shown"] and abs(b2["start"] - a2["end"]) < frame * .5)
        issues.append({"type": "transition_lost", "start_s": a2["end"], "end_s": a2["end"],
                       "transition": a["transition"], "segment_id": a2["id"], "name": a2["name"],
                       "why": "cut_still_there" if meet else "cut_moved"})
    return issues


def _layer_issues(old, new, frame):
    issues = []
    now = {i["id"]: i for i in new}
    clips = [i for i in old if i["type"] == "video" and i["shown"]]
    tol = 2.5 * frame

    def fits(layer, clip):
        return abs(layer["start"] - clip["start"]) <= tol and abs(layer["end"] - clip["end"]) <= tol

    for was in (i for i in old if i["type"] in LAYERS and i["shown"]):
        layer = now.get(was["id"])
        clip = next((c for c in clips if fits(was, c)), None)
        if not layer or not layer["shown"] or not clip:
            continue
        clip2 = now.get(clip["id"])
        made_for = {"segment_id": clip["id"], "name": clip["name"]}
        if not clip2 or not clip2["shown"]:
            issues.append({"type": "leftover_layer", **_row(layer), "made_for": made_for,
                           "clip_is": "hidden" if clip2 else "deleted"})
        elif not fits(layer, clip2):
            issues.append({"type": "layer_off", **_row(layer), "made_for": {
                **made_for, "start_s": round(clip2["start"], 3), "end_s": round(clip2["end"], 3)}})
    return issues


def _change_rows(before, after):
    """compare(), one short row per change."""
    rows = []
    for c in compare(before, after):
        if c["change"] != "modified":
            rows.append({"change": c["change"], "time_s": round(c["time_s"], 3), "segment_id": c["segment_id"],
                         "track_type": c["track_type"], "name": (c["text"] or c["name"] or "")[:60]})
            continue
        fields = {k: v for k, v in c["fields"].items() if k != "track"}  # track numbers shift on their own
        if fields:
            short = {k: v for k, v in fields.items()
                     if k in ("timeline", "source_range", "text", "volume", "visible", "speed", "path")}
            rows.append({"change": "modified", "time_s": round(c["time_s"], 3), "segment_id": c["after_id"],
                         "fields": short, **({"also": sorted(set(fields) - set(short))} if set(fields) - set(short) else {})})
    return rows


def review_edits(before, after):
    """What a hand edit changed (before -> after) and what it left behind."""
    frame = 1 / float(after.get("fps") or 30)
    old, new = _items(before), _items(after)

    def span(info):
        r = cw.export_range_of(info)
        return (r[0] / cw.US, r[1] / cw.US) if r else None

    window = span(after)
    known = {i["key"] for i in _picture_issues(old, frame, span(before))}
    issues = [{**i, "new": i["key"] not in known} for i in _picture_issues(new, frame, window)]
    issues += [{**i, "new": True} for i in (*_transition_issues(old, new, frame), *_sound_issues(old, new, frame),
                                            *_layer_issues(old, new, frame))]
    if window:  # outside In / Out nothing is exported
        issues = [i for i in issues if i["start_s"] < window[1] and i["end_s"] >= window[0]]
    issues = [{k: round(v, 3) if isinstance(v, float) else v for k, v in i.items() if k != "key"} for i in issues]
    for i in issues:
        if "belonged_to" in i:
            i["belonged_to"]["was_at_s"] = round(i["belonged_to"]["was_at_s"], 3)
    issues.sort(key=lambda i: (not i["new"], i["start_s"]))
    return {"duration_s": {"before": round((before.get("duration") or 0) / cw.US, 3),
                           "after": round((after.get("duration") or 0) / cw.US, 3)},
            **({"export_range_s": [round(v, 3) for v in window]} if window else {}),
            "issues_total": len(issues), "issues": issues, "changes": _change_rows(before, after)}


def _run(command, timeout):
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise cw.WriteError(f"{command[0]} timed out after {timeout:g}s.") from exc
    if result.returncode:
        raise cw.WriteError(f"{command[0]} failed: {result.stderr.strip()[-500:]}")
    return result


def check_render(path: Path, width, height, fps, duration_s, black_s, silence_s, timeout_s):
    if not path.is_file():
        raise cw.WriteError(f"File does not exist: {path}")
    limits = [black_s, silence_s, timeout_s, *(v for v in (width, height, fps, duration_s) if v is not None)]
    if not all(math.isfinite(v) and v > 0 for v in limits):
        raise cw.WriteError("Thresholds, timeout and expected values must be positive and finite.")
    probe = _run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                 min(timeout_s, 30))
    data = json.loads(probe.stdout)
    video = next((s for s in data["streams"] if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    if video is None:
        raise cw.WriteError("File has no video stream.")
    from fractions import Fraction
    rate = video.get("avg_frame_rate") or "0/0"
    actual_fps = float(Fraction(rate)) if rate != "0/0" else None
    duration = float(data["format"].get("duration") or 0)
    actual = {"width": video["width"], "height": video["height"], "fps": actual_fps, "duration_s": duration}
    issues = []
    for key, expected, tolerance in (("width", width, 0), ("height", height, 0), ("fps", fps, 0.05),
                                     ("duration_s", duration_s, max(.08, 2 / (actual_fps or 30)))):
        got = actual[key]
        if expected is not None and (got is None or abs(got - expected) > tolerance):
            issues.append({"type": "mismatch", "field": key, "expected": expected, "actual": got})
    command = ["ffmpeg", "-hide_banner", "-nostats", "-xerror", "-i", str(path),
               "-map", f"0:{video['index']}", "-vf", f"blackdetect=d={black_s}:pix_th=0.10"]
    if audio:
        command += ["-map", f"0:{audio['index']}", "-af", f"silencedetect=n=-50dB:d={silence_s},astats"]
    else:
        issues.append({"type": "no_audio_stream"})
    log = _run([*command, "-f", "null", "-"], timeout_s).stderr
    # Some Windows builds print "invalid param" for a zero timestamp.
    for line in log.splitlines():
        match = re.search(r"black_start:([\d.]+|invalid param)\s+black_end:([\d.]+)(?:\s+black_duration:([\d.]+))?", line)
        if not match:
            continue
        raw_start, raw_end, length = match.groups()
        end = float(raw_end)
        if raw_start == "invalid param" and not length:
            issues.append({"type": "unknown_black_start", "end_s": end})
            continue
        begin = max(0, end - float(length)) if raw_start == "invalid param" else float(raw_start)
        if end - begin + 1e-6 >= black_s:
            issues.append({"type": "black", "start_s": begin, "end_s": end})
    start = None
    for event, value in re.findall(r"silence_(start|end): (-?[\d.]+)", log):
        if event == "start":
            start = float(value)
        elif start is not None:
            issues.append({"type": "silence", "start_s": start, "end_s": float(value)})
            start = None
    peaks = re.findall(r"Peak level dB:\s+(-?\d+(?:\.\d+)?)", log)
    peak = max(map(float, peaks), default=None)
    if peak is not None and peak >= -0.1:
        issues.append({"type": "near_full_scale", "sample_peak_dbfs": peak})
    return {"file": str(path), **actual, "sample_peak_dbfs": peak, "issues": issues, "passed": not issues}


def review_points(info, previous=None):
    """Group notes and comparison changes by frame on the selected timeline."""
    fps = info.get("fps") or 30
    duration = (info.get("duration") or 0) / cw.US
    if duration <= 0:
        return []
    last_frame = max(0, math.ceil(duration * fps - 1e-4) - 1)
    groups = defaultdict(list)

    def add(time_s, label):
        frame = min(last_frame, max(0, round(time_s * fps)))
        if label not in groups[frame]:
            groups[frame].append(label)

    for marker in markers(info):
        row = marker_row(marker)
        add(row["time_s"], row["title"])
    if previous is not None:
        for change in compare(previous, info):
            kind = change["change"]
            label = {"added": "Thêm đoạn", "removed": "Xóa đoạn", "modified": "Sửa đoạn"}[kind]
            add(change["time_s"], label)
    return [{"time_s": frame / fps, "caption": " · ".join(labels)} for frame, labels in sorted(groups.items())]
