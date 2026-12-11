"""Make a sticker / shape / text / image overlay follow an object in the video under it.

CapCut's own Motion tracking (Tracking tab) is a Pro feature. This does the same job without it: SAM 2.1
(tracker.py, the same tracker as the Brush mask) follows the object through the clip, and the overlay gets
position (and optionally scale) keyframes, which CapCut plays like any hand-made keyframes."""

from __future__ import annotations

import json
import subprocess
from typing import Any

import capcut_writer as cw

US = cw.US


class TrackError(cw.WriteError):
    pass


def _canvas(d: cw.Draft) -> tuple[int, int]:
    cv = d.data.get("canvas_config") or {}
    return int(cv.get("width") or 1080), int(cv.get("height") or 1920)


def _video_under(d: cw.Draft, overlay: dict[str, Any], at_us: int, video_segment_id: str | None,
                 at_xy: tuple[float, float] | None = None):
    """The video clip the object is in: the given one, else the topmost video clip showing at that time whose
    picture covers at_xy (canvas -1..1), so B-roll bands / split layouts pick the clip actually seen there."""
    if video_segment_id:
        tr, seg, _ = d.find_segment(video_segment_id)
        m = d._material_of(seg)
        if tr["type"] != "video" or m.get("type") != "video":
            raise TrackError("video_segment_id must be a video clip (not a photo).")
        return seg, m
    W, H = _canvas(d)
    found = []
    for tr in d.tracks:  # list order = stacking order, later tracks are drawn on top
        if tr["type"] != "video":
            continue
        for seg in tr["segments"]:
            if seg is overlay:
                continue
            t = seg["target_timerange"]
            if t["start"] <= at_us < t["start"] + t["duration"]:
                m = d._material_of(seg)
                if m.get("type") == "video":
                    found.append((seg, m))
    if not found:
        raise TrackError("No video clip under the overlay at that time; pass video_segment_id.")
    if at_xy is not None:
        px, py = at_xy[0] * W / 2, at_xy[1] * H / 2
        for seg, m in reversed(found):
            cx, cy, dw, dh = _display_rect(d, seg, m)
            if abs(px - cx) <= dw / 2 and abs(py - cy) <= dh / 2:
                return seg, m
    return found[0]


_PROBE: dict[str, tuple[int, int, int]] = {}


def _probe(path: str) -> tuple[int, int, int]:
    """(coded width, coded height, rotation) of the file's video stream."""
    if path not in _PROBE:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height:stream_side_data=rotation:stream_tags=rotate", "-of", "json", path],
                           capture_output=True, text=True)
        try:
            st = (json.loads(r.stdout).get("streams") or [{}])[0]
            rot = st.get("tags", {}).get("rotate")
            for sd in st.get("side_data_list") or []:
                rot = sd.get("rotation", rot)
            _PROBE[path] = (int(st.get("width") or 0), int(st.get("height") or 0), int(float(rot or 0)))
        except (ValueError, TypeError):
            _PROBE[path] = (0, 0, 0)
    return _PROBE[path]


def _rotated(path: str) -> bool:
    """True when the file is stored sideways (rotation 90 / 270)."""
    return _probe(path)[2] % 180 != 0


def _dims(vmat: dict[str, Any]) -> tuple[float, float]:
    """Size of the picture as shown. Older drafts store the file's coded size for a sideways (rotation 90) clip;
    CapCut 9.9 stores the shown size. Swap only when the stored size is the coded one."""
    vw, vh = float(vmat.get("width") or 1920), float(vmat.get("height") or 1080)
    if vmat.get("type") == "photo" or not vmat.get("path"):
        return vw, vh
    cw_, ch_, rot = _probe(vmat["path"])
    if rot % 180 and (int(vw), int(vh)) == (cw_, ch_) and cw_ != ch_:
        return vh, vw
    return vw, vh


def _display_rect(d: cw.Draft, vseg: dict[str, Any], vmat: dict[str, Any]) -> tuple[float, float, float, float]:
    """(centre x px, centre y px, width px, height px) of the clip on the canvas; centre-origin, y up."""
    W, H = _canvas(d)
    vw, vh = _dims(vmat)
    crop = vmat.get("crop") or {}
    if crop and crop.get("lower_right_x") is not None:
        cw_ = (crop.get("upper_right_x", 1.0) - crop.get("upper_left_x", 0.0)) or 1.0
        ch_ = (crop.get("lower_left_y", 1.0) - crop.get("upper_left_y", 0.0)) or 1.0
        vw, vh = vw * cw_, vh * ch_
    fit = min(W / vw, H / vh)
    clip = vseg.get("clip") or {}
    sc = clip.get("scale") or {}
    sx, sy = float(sc.get("x", 1.0)), float(sc.get("y", sc.get("x", 1.0)))
    tf = clip.get("transform") or {}
    return float(tf.get("x", 0.0)) * W / 2, float(tf.get("y", 0.0)) * H / 2, vw * fit * sx, vh * fit * sy


def _smooth(vals: list[float], k: int) -> list[float]:
    if k <= 1 or len(vals) < 3:
        return vals
    h = k // 2
    out = []
    for i in range(len(vals)):
        win = vals[max(0, i - h): i + h + 1]
        out.append(sum(win) / len(win))
    return out


def track_path(d: cw.Draft, seg: dict[str, Any], *, point: list[float] | None = None,
               box: list[float] | None = None, at_s: float | None = None, video_segment_id: str | None = None,
               fps: float = 10.0, smooth: int = 3, max_seconds: float = 60.0) -> dict[str, Any]:
    """Track the object under `seg` (the overlay's time span). Returns timeline times (µs) and the object's
    centre (canvas -1..1, y up) and size (px) per tracked frame, plus the reference index (at at_s)."""
    if not point and not box:
        raise TrackError("Say where the object is: point [x, y] or box [x1, y1, x2, y2] (canvas -1..1, y up).")
    if not cw.TRACKER_PY.exists():
        raise TrackError(f"Tracker environment missing ({cw.TRACKER_PY.parent.parent}); see USAGE.md.")
    ot = seg["target_timerange"]
    at_us = ot["start"] if at_s is None else int(round(at_s * US))
    if not ot["start"] <= at_us < ot["start"] + ot["duration"]:
        raise TrackError("at_s must be inside the overlay's time on the timeline.")
    if box:
        at_xy = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    else:
        at_xy = (float(point[0]), float(point[1]))
    vseg, vmat = _video_under(d, seg, at_us, video_segment_id, at_xy)
    if d._is_curve_speed(vseg):
        raise TrackError("The video clip has a speed curve; tracking needs a constant speed.")
    vt, vs = vseg["target_timerange"], vseg["source_timerange"]
    speed = float(vseg.get("speed") or 1.0)
    t0 = max(ot["start"], vt["start"])
    t1 = min(ot["start"] + ot["duration"], vt["start"] + vt["duration"])
    if t1 - t0 > max_seconds * US:
        raise TrackError(f"The overlap is {(t1 - t0) / US:.1f}s; raise max_seconds to track that long.")
    if not t0 <= at_us < t1:
        raise TrackError("at_s is outside the part where the overlay and the video clip overlap.")
    src0 = vs["start"] + int((t0 - vt["start"]) * speed)
    src1 = vs["start"] + int((t1 - vt["start"]) * speed)

    W, H = _canvas(d)
    cx, cy, dw, dh = _display_rect(d, vseg, vmat)

    def to_clip(x: float, y: float) -> list[float]:
        return [(x * W / 2 - cx) / (dw / 2), (y * H / 2 - cy) / (dh / 2)]

    prompt: dict[str, Any] = {"frame_s": (at_us - t0) * speed / US}
    if point:
        prompt["points"] = [to_clip(*point)]
    if box:
        a, b = to_clip(box[0], box[1]), to_clip(box[2], box[3])
        prompt["box"] = [a[0], a[1], b[0], b[1]]
    for v in sum([prompt.get("points") or [], [prompt.get("box") or []]], []):
        if any(abs(c) > 1.05 for c in v):
            raise TrackError("The point / box is outside the video clip's picture.")
    vw, vh = _dims(vmat)
    long_side = 640.0
    tw = int(round(vw * long_side / max(vw, vh) / 2) * 2)
    th = int(round(vh * long_side / max(vw, vh) / 2) * 2)
    out = d.folder / "adjust_mask" / f"track_{seg['id'][:8]}"
    r = subprocess.run([str(cw.TRACKER_PY), str(cw.HERE / "tracker.py"), "--video", vmat["path"],
                        "--start-us", str(src0), "--end-us", str(src1), "--fps", f"{fps * speed:.6f}",
                        "--width", str(tw), "--height", str(th), "--out", str(out),
                        "--prompt-json", json.dumps(prompt)], capture_output=True, text=True)
    import shutil
    shutil.rmtree(out, ignore_errors=True)  # only the boxes are needed
    if r.returncode != 0:
        tail = [ln for ln in r.stderr.strip().splitlines() if ln.strip()][-3:]
        raise TrackError("Object tracking failed: " + " | ".join(tail)[:400])
    res = json.loads(r.stdout.strip().splitlines()[-1])
    xs, ys, ss, ts, last = [], [], [], [], None
    for fr in res["data"]:
        if fr["right"] > fr["left"]:
            ox = (fr["left"] + fr["right"]) - 1
            oy = 1 - (fr["top"] + fr["bottom"])
            size = ((fr["right"] - fr["left"]) * dw * (fr["bottom"] - fr["top"]) * dh) ** 0.5
            last = ((cx + ox * dw / 2) / (W / 2), (cy + oy * dh / 2) / (H / 2), size)
        if last is None:
            continue
        ts.append(vt["start"] + (fr["pts"] - vs["start"]) / speed)
        xs.append(last[0])
        ys.append(last[1])
        ss.append(last[2])
    if len(ts) < 2:
        raise TrackError("The tracker lost the object right away; give a tighter box or a point on the object.")
    xs, ys, ss = _smooth(xs, smooth), _smooth(ys, smooth), _smooth(ss, smooth)
    ref = min(range(len(ts)), key=lambda i: abs(ts[i] - at_us))
    moved = sum(((xs[i] - xs[i - 1]) ** 2 + (ys[i] - ys[i - 1]) ** 2) ** 0.5 for i in range(1, len(xs)))
    return {"t": ts, "x": xs, "y": ys, "s": ss, "ref": ref, "video_segment_id": vseg["id"],
            "span": (t0, t1), "frames": res["frames"], "empty": res["empty_frames"], "device": res.get("device"),
            "moved": moved}


def apply_path(d: cw.Draft, segment_id: str, path: dict[str, Any], follow_scale: bool = False) -> int:
    """Give a segment position (and scale) keyframes that follow a tracked path, keeping the offset it has from
    the object at the reference frame. Returns the number of keyframes."""
    _, seg, _ = d.find_segment(segment_id)
    st, dur = seg["target_timerange"]["start"], seg["target_timerange"]["duration"]
    clip = seg.get("clip") or {}
    ref = path["ref"]
    px0 = float((clip.get("transform") or {}).get("x", 0.0))
    py0 = float((clip.get("transform") or {}).get("y", 0.0))
    dx, dy = px0 - path["x"][ref], py0 - path["y"][ref]
    s0 = float((clip.get("scale") or {}).get("x", 1.0))
    # motion the segment already has (e.g. a line drawn from its start) is kept on top of the tracked motion
    old = {c["property_type"]: c["keyframe_list"] for c in seg.get("common_keyframes") or []
           if c["property_type"] in ("KFTypePositionX", "KFTypePositionY") and c.get("keyframe_list")}

    def own(prop: str, t_rel: float, base: float) -> float:
        kl = old.get(prop)
        return (d._kf_value_at(kl, int(t_rel)) - base) if kl else 0.0

    times = sorted({t - st for t in path["t"]} | {k["time_offset"] for kl in old.values() for k in kl})
    kfs = []
    for rel in times:
        if not 0 <= rel <= dur:
            continue
        t = st + rel
        i = min(range(len(path["t"])), key=lambda j: abs(path["t"][j] - t))
        x, y, s = path["x"][i], path["y"][i], path["s"][i]
        k = {"time_s": round(rel / US, 4), "x": round(x + dx + own("KFTypePositionX", rel, px0), 5),
             "y": round(y + dy + own("KFTypePositionY", rel, py0), 5)}
        if follow_scale and path["s"][ref] > 0:
            k["scale"] = round(s0 * s / path["s"][ref], 5)
        kfs.append(k)
    if not kfs:
        return 0
    drop = {"KFTypePositionX", "KFTypePositionY"} | ({"KFTypeScaleX", "KFTypeScaleY"} if follow_scale else set())
    seg["common_keyframes"] = [c for c in seg.get("common_keyframes") or [] if c["property_type"] not in drop]
    d.add_keyframes(segment_id, kfs, "linear", False)
    return len(kfs)


def track_overlay(d: cw.Draft, segment_id: str, *, point: list[float] | None = None,
                  box: list[float] | None = None, at_s: float | None = None, video_segment_id: str | None = None,
                  follow_scale: bool = False, fps: float = 10.0, smooth: int = 3,
                  max_seconds: float = 60.0, also: list[str] | None = None) -> dict[str, Any]:
    """point / box are canvas coordinates (-1..1, y up) of the object at timeline time at_s. `also`: more
    segments (e.g. a callout's line and label) that should move with the same object."""
    track, seg, _ = d.find_segment(segment_id)
    if track["type"] not in ("sticker", "text", "video"):
        raise TrackError("Tracking works on stickers, shapes, text and image / video overlays.")
    path = track_path(d, seg, point=point, box=box, at_s=at_s, video_segment_id=video_segment_id, fps=fps,
                      smooth=smooth, max_seconds=max_seconds)
    n = apply_path(d, segment_id, path, follow_scale)
    extra = {sid: apply_path(d, sid, path, follow_scale) for sid in (also or [])}
    t0, t1 = path["span"]
    ot = seg["target_timerange"]
    return {"segment_id": segment_id, "video_segment_id": path["video_segment_id"], "keyframes": n,
            "also": extra or None,
            "tracked_s": [round((t0 - ot["start"]) / US, 3), round((t1 - ot["start"]) / US, 3)],
            "frames": path["frames"], "frames_without_object": path["empty"], "device": path["device"],
            "object_moved": round(path["moved"], 3),
            "note": ("The overlay keeps its offset from the object as placed at at_s. "
                     + ("" if t1 - t0 == ot["duration"] else "Only the part over the video clip is tracked. ")
                     + "Clip rotation is not taken into account.")}
