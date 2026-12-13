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
