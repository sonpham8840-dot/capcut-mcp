"""A band of light that crosses one object (a product) in a clip and nothing around it. SAM 2.1 (tracker.py) follows
the object for the second or so the light needs; the light is drawn inside its outline on a transparent clip that lies
right above the clip, with the same position, crop and zoom."""

from __future__ import annotations

import copy
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import capcut_tracking as ctrack
import capcut_writer as cw
from capcut_timing import Timings

US = cw.US
MASK_LONG = 960      # px, long side of the outline SAM gives
TRACK_FPS = 12.5     # SAM looks at about this many frames a second, the others are interpolated
MAX_S = 4.0
JUMP = 0.035         # an outline whose area differs by more from its neighbours' is replaced
PREFIX = "sweep_"


class SweepError(cw.WriteError):
    pass


def _shift(m: Any, dx: float, dy: float) -> Any:
    import numpy as np
    dx, dy = int(round(dx)), int(round(dy))
    out = np.zeros_like(m)
    h, w = m.shape
    out[max(0, dy):h + min(0, dy), max(0, dx):w + min(0, dx)] = m[max(0, -dy):h - max(0, dy), max(0, -dx):w - max(0, dx)]
    return out


def steady(masks: Any) -> tuple[Any, list[int]]:
    """Outlines (n, h, w; bool) with the odd ones out replaced by a neighbour's, moved to where the object is then."""
    import numpy as np
    n = len(masks)
    area = masks.reshape(n, -1).sum(1).astype(float)
    med = np.array([np.median(area[max(0, i - 6):i + 7]) for i in range(n)])
    good = [i for i in range(n) if med[i] > 0 and abs(area[i] - med[i]) <= JUMP * med[i]]
    if not good:
        raise SweepError("The object was lost while tracking: give a tighter box, or points on the object.")
    cen = {i: [float(v.mean()) for v in np.nonzero(masks[i])] for i in good}
    out, fixed = masks.copy(), []
    for i in range(n):
        if i in cen:
            continue
        fixed.append(i)
        lo, hi = max((g for g in good if g < i), default=None), min((g for g in good if g > i), default=None)
        j = lo if hi is None or (lo is not None and i - lo <= hi - i) else hi
        if lo is None or hi is None:
            out[i] = masks[j]
            continue
        t = (i - lo) / (hi - lo)
        cy, cx = (cen[lo][k] * (1 - t) + cen[hi][k] * t for k in (0, 1))
        out[i] = _shift(masks[j], cx - cen[j][1], cy - cen[j][0])
    return out, fixed


def draw(out: Path, masks: Any, ow: int, oh: int, fps: float, strength: float, angle: float, color: str) -> list[Any]:
    """Write the light as a transparent clip, one frame per outline. Returns three frames to look at (index, RGBA)."""
    import numpy as np
    from PIL import Image, ImageFilter
    n, mh, mw = masks.shape
    k = ow / mw
    rgb = np.array(cw.hex_to_rgb(color), np.float32)
    th = np.deg2rad(angle)
    c, s = float(np.cos(th)), float(np.sin(th))
    lo, hi = [], []
    for m in masks:
        y, x = np.nonzero(m)
        p = (x * c + y * s) * k
        lo.append(float(p.min()))
        hi.append(float(p.max()))

    def smooth(v: list[float]) -> Any:
        e = np.pad(np.array(v), 3, mode="edge")
        return np.convolve(e, np.ones(7) / 7, "valid")
    lo, hi = smooth(lo), smooth(hi)
    yy, xx = np.mgrid[0:oh, 0:ow].astype(np.float32)
    proj = xx * c + yy * s
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{ow}x{oh}", "-r",
                          f"{fps:g}", "-i", "-", "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-c:v", "prores_ks",
                          "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-vendor", "apl0", "-colorspace", "bt709",
                          "-color_primaries", "bt709", "-color_trc", "bt709", str(out)],
                         stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    seen = []
    for i, m in enumerate(masks):
        im = Image.fromarray(m.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.MinFilter(9))
        im = im.filter(ImageFilter.GaussianBlur(5)).resize((ow, oh), Image.BICUBIC)
        r = np.asarray(im, np.float32) / 255
        inside = np.clip((r - 0.45) / 0.3, 0, 1)
        rim = np.clip(1 - np.abs(r - 0.6) / 0.12, 0, 1)
        t = i / max(1, n - 1)
        t = t * t * (3 - 2 * t)
        size = hi[i] - lo[i]
        at = lo[i] - 0.17 * size + t * 1.34 * size
        band = np.exp(-((proj - at) / (0.072 * size)) ** 2) + 0.56 * np.exp(-((proj - at + 0.125 * size) / (0.023 * size)) ** 2)
        a = np.clip(strength * band, 0, 1) * inside
        # faint: a strong glint shows every bump of the outline
        glint = 0.7 * strength * rim * np.exp(-((proj - at) / (0.125 * size)) ** 2)
        a = a + glint * (1 - a)
        frame = np.dstack([a * v * 255 for v in rgb] + [a * 255]).round().astype(np.uint8)  # premultiplied
        try:
            p.stdin.write(frame.tobytes())
        except BrokenPipeError:
            break
        if i in (n // 3, n // 2, 2 * n // 3):
            seen.append((i, frame))
    p.stdin.close()
    err = p.stderr.read().decode(errors="replace")
    if p.wait() or not out.is_file():
        raise SweepError(f"ffmpeg could not write the light: {err[-250:]}")
    return seen


def _check_image(video: str, src0: int, step: float, seen: list[Any], masks: Any, ow: int, oh: int) -> str | None:
    """Three frames with the light and the outline (red), side by side."""
    import numpy as np
    from PIL import Image, ImageFilter
    tiles = []
    for i, light in seen:
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{(src0 + i * step) / US:.6f}", "-i", video, "-frames:v",
                            "1", "-vf", f"scale={ow}:{oh}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
        if len(r.stdout) != ow * oh * 3:
            return None
        pic = np.frombuffer(r.stdout, np.uint8).reshape(oh, ow, 3).astype(np.float32)
        pic = pic * (1 - light[..., 3:] / 255) + light[..., :3]
        m = Image.fromarray(masks[i].astype(np.uint8) * 255).resize((ow, oh), Image.NEAREST)
        edge = np.asarray(m.filter(ImageFilter.MaxFilter(5)), int) - np.asarray(m.filter(ImageFilter.MinFilter(3)), int) > 0
        pic[edge] = (255, 40, 40)
        im = Image.fromarray(pic.clip(0, 255).astype(np.uint8))
        im.thumbnail((640, 640))
        tiles.append(im)
    if not tiles:
        return None
    sheet = Image.new("RGB", (sum(t.width for t in tiles), tiles[0].height))
    x = 0
    for t in tiles:
        sheet.paste(t, (x, 0))
        x += t.width
    out = Path(tempfile.gettempdir()) / "capcut-mcp-ui" / f"sweep-{cw.new_id()[:8].lower()}.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, quality=88)
    return str(out)


def add_sweep(d: cw.Draft, segment_id: str, box_px: list[float] | None, points_px: list[list[float]] | None,
              not_points_px: list[list[float]] | None, start_s: float | None, sweep_s: float, strength: float, angle: float,
              color: str, sound: str | None) -> dict[str, Any]:
    timer = Timings()
    if not box_px and not points_px:
        raise SweepError("Say where the object is: box_px [x0, y0, x1, y1] and / or points_px (canvas pixels, top-left origin).")
    if not 0.3 <= sweep_s <= MAX_S:
        raise SweepError(f"sweep_s must be 0.3..{MAX_S:g}.")
    if not 0 < strength <= 1:
        raise SweepError("strength is 0..1.")
    if not cw.TRACKER_PY.exists():
        raise SweepError(f"Tracker environment missing ({cw.TRACKER_PY.parent.parent}); "
                         + ("run windows\\setup-tracker.ps1." if cw.WINDOWS else "see USAGE.md."))
    trk, seg, _ = d.find_segment(segment_id)
    m = d._material_of(seg)
    if trk["type"] != "video" or m.get("type") != "video":
        raise SweepError("The light goes on a video clip (not a photo).")
    if d._is_curve_speed(seg):
        raise SweepError("The clip has a speed curve; tracking needs a constant speed.")
    video = cw._resolve_draft_path(d.folder, m.get("path") or "")
    f, tr = d._frame(), seg["target_timerange"]
    st, en = tr["start"], tr["start"] + tr["duration"]
    want = st + min(0.4 * US, max(0.0, (tr["duration"] - sweep_s * US) / 2)) if start_s is None else start_s * US
    a = int(round(round(want / f) * f))
    n = int(round(sweep_s * US / f))
    b = int(round(a + n * f))
    if a < st or b > en + f / 2:
        raise SweepError(f"The light ({a / US:.2f}..{b / US:.2f} s) must fit inside the clip ({st / US:.2f}..{en / US:.2f} s).")
    W, H = ctrack._canvas(d)
    base, rate = d._kf_base_rate(seg)
    curves = {c["property_type"]: c["keyframe_list"] for c in seg.get("common_keyframes") or [] if c.get("keyframe_list")}
    moves = [p for p in curves if p in ("KFTypePositionX", "KFTypePositionY", "KFTypeScaleX", "KFTypeScaleY", "KFTypeRotation",
                                        "KFTypeAlpha")]

    def at(prop: str, t: float) -> float:
        return float(d._kf_value_at(curves[prop], int(base + (t - st) * rate)))

    # where the picture is on the canvas when the light starts: the box and points are seen there
    then = copy.deepcopy(seg)
    clip = then["clip"]
    if "KFTypePositionX" in curves:
        clip["transform"]["x"] = at("KFTypePositionX", a)
    if "KFTypePositionY" in curves:
        clip["transform"]["y"] = at("KFTypePositionY", a)
    if "KFTypeScaleX" in curves:
        clip["scale"]["x"] = at("KFTypeScaleX", a)
        clip["scale"]["y"] = at("KFTypeScaleY", a) if "KFTypeScaleY" in curves else clip["scale"]["x"]
    if abs(float(clip.get("rotation") or 0)) > 0.5 or "KFTypeRotation" in curves:
        raise SweepError("The clip is rotated on the canvas; the box cannot be placed. Take the rotation off first.")
    cx, cy, dw, dh = ctrack._display_rect(d, then, m)
    crop = m.get("crop") or {}
    x0, x1 = float(crop.get("upper_left_x", 0.0)), float(crop.get("upper_right_x", 1.0))
    y0, y1 = float(crop.get("upper_left_y", 0.0)), float(crop.get("lower_left_y", 1.0))
    flip = clip.get("flip") or {}

    def to_file(p: list[float]) -> list[float]:
        """Canvas px (top-left origin) -> the file's picture, -1..1 with y up."""
        u = (float(p[0]) - W / 2 - cx) / dw + 0.5
        v = (float(p[1]) - H / 2 + cy) / dh + 0.5
        u, v = (1 - u if flip.get("horizontal") else u), (1 - v if flip.get("vertical") else v)
        if not (-0.05 <= u <= 1.05 and -0.05 <= v <= 1.05):
            raise SweepError(f"{[round(q) for q in p]} is outside the clip's picture.")
        return [(x0 + u * (x1 - x0)) * 2 - 1, 1 - (y0 + v * (y1 - y0)) * 2]

    prompt: dict[str, Any] = {"frame_s": 0.0}
    if box_px:
        if len(box_px) != 4 or box_px[2] <= box_px[0] or box_px[3] <= box_px[1]:
            raise SweepError("box_px is [x0, y0, x1, y1] with x1 > x0 and y1 > y0 (canvas pixels from the top-left).")
        prompt["box"] = [*to_file(box_px[:2]), *to_file(box_px[2:])]
    if points_px:
        prompt["points"] = [to_file(p) for p in points_px]
    if not_points_px:
        prompt["negative_points"] = [to_file(p) for p in not_points_px]
    vw, vh = ctrack._dims(m)
    long = max(vw, vh)
    even = lambda v: max(2, int(round(v / 2)) * 2)  # noqa: E731
    mw, mh = (even(v * min(1.0, MASK_LONG / long)) for v in (vw, vh))
    ow, oh = (even(v * min(1.0, max(W, H) / long)) for v in (vw, vh))
    speed = float(seg.get("speed") or 1.0)
    fps = US / f
    src0 = int(seg["source_timerange"]["start"] + (a - st) * speed)
    step = f * speed
    timer.lap("prepare_s")
    import numpy as np
    import capcut_sam as sam
    tmp = Path(tempfile.mkdtemp(prefix="capcut-sweep-"))
    try:
        try:
            res = sam.run(cw.TRACKER_PY, cw.HERE / "tracker.py", video=video, start_us=src0, end_us=int(src0 + (n - 1) * step),
                          fps=fps / speed, width=mw, height=mh, out=str(tmp), prompt=prompt, track_fps=TRACK_FPS / speed)
        except sam.SamError as exc:
            raise SweepError(f"Object tracking failed: {exc}") from exc
        files = sorted((p for p in tmp.iterdir() if p.name.isdigit()), key=lambda p: int(p.name))[:n]
        masks = np.stack([np.frombuffer(p.read_bytes(), np.uint8).reshape(mh, mw) > 127 for p in files])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if len(masks) < n:
        masks = np.concatenate([masks, np.repeat(masks[-1:], n - len(masks), 0)])
    timer.lap("track_s")
    masks, fixed = steady(masks)
    mov = d.folder / f"{PREFIX}{cw.new_id()[:8].lower()}.mov"
    seen = draw(mov, masks, ow, oh, fps, strength, angle, color)
    timer.lap("draw_s")

    # right above the clip's own track, below every overlay, text and logo; reuse the track if it only holds lights
    i = d.tracks.index(trk)
    nxt = d.tracks[i + 1] if i + 1 < len(d.tracks) else None
    if not (nxt and nxt["type"] == "video" and nxt["segments"] and d._free(nxt, a, b - a) and
            all(PREFIX in (d._material_of(s).get("path") or "").rsplit("/", 1)[-1] for s in nxt["segments"])):
        d.tracks.insert(i + 1, d._new_track("video"))
    new = d.add_media(str(mov), a / US, (b - a) / US, 0.0, i + 1, 0.0, 1.0, 0.0, 0.0)["segment_id"]
    from capcut_layers import renumber
    renumber(d)
    _, light, _ = d.find_segment(new)
    lm = d._material_of(light)
    lm["path"] = f"{cw.DRAFT_PLACEHOLDER}/{mov.name}"
    if crop:
        lm["crop"] = copy.deepcopy(crop)
        lm.update({k: m[k] for k in ("crop_ratio", "crop_scale") if k in m})
    light["clip"] = copy.deepcopy(seg["clip"])
    light["uniform_scale"] = copy.deepcopy(seg.get("uniform_scale") or {"on": True, "value": 1.0})
    for prop in moves:  # the clip's own zoom / move, read off every second frame
        ts = sorted({*range(0, n, 2), n - 1})
        pts = {int(round(q * f)): at(prop, a + q * f) for q in ts}
        if len(set(pts.values())) > 1:
            light["common_keyframes"].append({"id": cw.new_id(), "material_id": "", "property_type": prop,
                                              "keyframe_list": cw.eased_keyframes([], pts, {}, "linear", prop)})
        else:
            v = next(iter(pts.values()))
            if prop in ("KFTypePositionX", "KFTypePositionY"):
                light["clip"]["transform"][prop[-1].lower()] = v
            elif prop in ("KFTypeScaleX", "KFTypeScaleY"):
                light["clip"]["scale"][prop[-1].lower()] = v
                if prop == "KFTypeScaleX" and "KFTypeScaleY" not in curves:
                    light["clip"]["scale"]["y"] = v
            elif prop == "KFTypeAlpha":
                light["clip"]["alpha"] = v
    cw.pair_x_with_y(light, float(light["clip"]["transform"]["y"]))
    out: dict[str, Any] = {"light_segment_id": new, "track": i + 1, "start_s": a / US, "end_s": b / US,
                           "object_share": round(float(masks.mean()), 3), "frames": n, "repaired_frames": fixed,
                           "check_image": _check_image(video, src0, step, seen, masks, ow, oh)}
    notes = []
    if res.get("empty_frames"):
        notes.append(f"the object was not found in {res['empty_frames']} of the tracked frames")
    if len(fixed) > n * 0.3:
        notes.append("the outline changed a lot: look at check_image, and give points_px / not_points_px if it is wrong")
    if sound:
        try:
            import capcut_audio as caud
            out["sound"] = caud.add_library_audio(d, sound, "sound", a / US + 0.2, None, None, 0.4)["segment_id"]
        except (cw.WriteError, OSError) as e:
            notes.append(f"no sound added: {str(e)[:140]}")
    if notes:
        out["notes"] = notes
    out["timings"] = {**timer.report(), "sam": res.get("timings")}
    return out
