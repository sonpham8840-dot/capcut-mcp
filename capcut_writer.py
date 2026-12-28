"""Write support for CapCut desktop drafts (macOS, CapCut 9.x format).

Every new object is cloned from a real CapCut 9.x draft stored in ./templates,
so field sets match what CapCut itself writes. Every save first backs up the
draft's JSON to ./backups, and refuses to run while CapCut is open (CapCut
rewrites drafts on close and would discard or corrupt our changes).
"""

from __future__ import annotations

import collections
import copy
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import capcut_paths as cpaths

HERE = Path(__file__).resolve().parent
TEMPLATES = HERE / "templates"
WINDOWS = os.name == "nt"
BACKUPS = Path(os.environ["CAPCUT_MCP_BACKUPS"]) if os.environ.get("CAPCUT_MCP_BACKUPS") else (
    (Path(os.environ["LOCALAPPDATA"]) / "CapCutMCP" if WINDOWS else HERE) / "backups")


def draft_file(folder: Path) -> Path:
    info = folder / "draft_info.json"
    content = folder / "draft_content.json"
    return content if WINDOWS and (content.exists() or not info.exists()) else info


def timeline_file(folder: Path, tid: str) -> Path:
    root = folder / "Timelines"
    target = root / tid
    if not tid or target.resolve().parent != root.resolve() or root.resolve().parent != folder.resolve():
        raise WriteError("Invalid timeline folder")
    return draft_file(target)



US = 1_000_000
PHOTO_DURATION = 10_800_000_000  # CapCut gives stills a 3 h source length

# Companion materials worth keeping from the templates; the rest carried
# template-specific looks (LUT, HSL, denoise) that a fresh clip must not inherit.
KEEP_REFS = {
    "speeds", "placeholder_infos", "canvases", "sound_channel_mappings",
    "material_colors", "vocal_separations", "loudnesses", "beats", "material_animations",
}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".heic", ".gif", ".tif", ".tiff"}
FONT_DIRS = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts",
             Path(os.environ.get("LOCALAPPDATA", ".")) / "Microsoft/Windows/Fonts"] if WINDOWS else [
    Path.home() / "Library/Fonts",
    Path("/Library/Fonts"),
    Path("/System/Library/Fonts"),
    Path("/System/Library/Fonts/Supplemental"),  # Arial, Times, Georgia ... live here on macOS
    Path.home() / "Library/Containers/com.lemon.lvoverseas/Data/Library/Fonts",
]


KF_PROPS = {
    "x": "KFTypePositionX", "y": "KFTypePositionY", "scale": "KFTypeScaleX",
    "scale_x": "KFTypeScaleX", "scale_y": "KFTypeScaleY",
    "rotation": "KFTypeRotation", "alpha": "KFTypeAlpha", "volume": "KFTypeVolume",
}
KF_BY_TRACK = {
    "video": ["x", "y", "scale", "scale_x", "scale_y", "rotation", "alpha", "volume"],
    "text": ["x", "y", "scale", "scale_x", "scale_y", "rotation", "alpha"],
    "audio": ["volume"],
    "sticker": ["x", "y", "scale", "scale_x", "scale_y", "rotation"],
}


# Colour adjustments: friendly name -> CapCut material type. Values are given in CapCut's slider units
# (CapCut shows -50..50 for most); the draft stores slider / COLOR_SCALE.
COLOR_ALIASES = {
    "brightness": "brightness", "exposure": "brightness", "contrast": "contrast", "saturation": "saturation",
    "highlights": "highlight", "highlight": "highlight", "shadows": "shadow", "shadow": "shadow",
    "whites": "white", "white": "white", "blacks": "black", "black": "black",
    "temperature": "temperature", "temp": "temperature", "tint": "tone", "tone": "tone",
    "sharpen": "sharpen", "vignette": "vignetting", "vignetting": "vignetting", "fade": "fade",
    "brilliance": "light_sensation", "light_sensation": "light_sensation", "clarity": "clear", "clear": "clear",
    "vibrance": "natural_saturation", "natural_saturation": "natural_saturation",
}
COLOR_NAMES = {"brightness": "exposure", "highlight": "highlights", "shadow": "shadows", "white": "whites", "black": "blacks",
               "tone": "tint", "vignetting": "vignette", "light_sensation": "brilliance", "clear": "clarity",
               "natural_saturation": "vibrance"}
COLOR_SCALE = 50.0  # verified in CapCut 9.8: stored 0.5 shows as 25 on the slider


HSL_COLORS = {  # CapCut HSL panel colour -> (hsl_color_type, swatch)
    "red": (1, "#FFE64444"), "orange": (2, "#FFE69444"), "yellow": (3, "#FFF2F224"), "green": (4, "#FF45E644"),
    "cyan": (5, "#FF45E6E6"), "blue": (6, "#FF4595E6"), "purple": (7, "#FF9545E6"), "magenta": (8, "#FFE644E6"),
}
CURVE_CHANNELS = ("luma", "red", "green", "blue")
WHEELS = ("shadow", "midtone", "highlight", "offset")
WHEEL_MODES = {  # mode -> (material kind, wheel names, accepted aliases)
    "log": ("log_color_wheels", ("shadow", "midtone", "highlight", "offset"),
            {"shadows": "shadow", "midtones": "midtone", "middle": "midtone", "highlights": "highlight"}),
    "primary": ("primary_color_wheels", ("lift", "gamma", "gain", "offset"),
                {"shadow": "lift", "shadows": "lift", "midtone": "gamma", "middle_grey": "gamma", "middle": "gamma",
                 "highlight": "gain", "highlights": "gain", "tint": "gain"}),
}
WHEEL_KEYS = ("red", "green", "blue", "luma", "saturation")


def curve_points(points: list[list[float]]) -> list[dict[str, Any]]:
    """Turn [[x, y], ...] (0..1) into CapCut curve anchors with smooth (Catmull-Rom) bezier handles."""
    pts = sorted((float(x), float(y)) for x, y in points)
    for x, y in pts:
        if not (0 <= x <= 1 and 0 <= y <= 1):
            raise WriteError("Curve points must be [x, y] with both between 0 and 1.")
    if not pts or pts[0][0] > 0:
        pts.insert(0, (0.0, 0.0))
    if pts[-1][0] < 1:
        pts.append((1.0, 1.0))
    if len({x for x, _ in pts}) != len(pts):
        raise WriteError("Two curve points share the same x.")
    out = []
    clamp = lambda v: min(1.0, max(0.0, v))  # noqa: E731
    for i, (x, y) in enumerate(pts):
        prev = pts[i - 1] if i > 0 else None
        nxt = pts[i + 1] if i + 1 < len(pts) else None
        if prev and nxt:
            slope = (nxt[1] - prev[1]) / (nxt[0] - prev[0])
        elif nxt:
            slope = (nxt[1] - y) / (nxt[0] - x)
        else:
            slope = (y - prev[1]) / (x - prev[0])
        dl = (x - prev[0]) / 3 if prev else 0.0
        dr = (nxt[0] - x) / 3 if nxt else 0.0
        out.append({"sync_direction_control": True, "anchor": {"x": x, "y": y},
                    "left_control": {"x": x - dl, "y": clamp(y - slope * dl)},
                    "right_control": {"x": x + dr, "y": clamp(y + slope * dr)}})
    return out


DRAFT_PLACEHOLDER = "##_draftpath_placeholder_0E685133-18CE-45ED-8CB8-2904A212EC80_##"  # constant in CapCut drafts
# blend modes ship inside the app; drafts reference them through this exact path
MIXMODE_PREFIX = cpaths.MIXMODE_PREFIX
MIXMODE_DIR = cpaths.MIXMODE_DIR
DENOISE_PATH = cpaths.DENOISE_PATH
DENOISE_MODEL = cpaths.DENOISE_MODEL


def pen_path(points: list[list[float]], smooth: bool) -> list[dict[str, Any]]:
    """Closed bezier path for a Pen mask. Points are [x, y] in clip space (-1..1, y up)."""
    pts = [(float(x), float(y)) for x, y in points]
    out = []
    n = len(pts)
    for i, (x, y) in enumerate(pts):
        if smooth:
            (px, py), (nx, ny) = pts[i - 1], pts[(i + 1) % n]
            tx, ty = (nx - px) / 6, (ny - py) / 6
        else:
            tx = ty = 0.0
        out.append({"sync_direction_control": True, "anchor": {"x": x, "y": y},
                    "left_control": {"x": -tx, "y": -ty}, "right_control": {"x": tx, "y": ty}})
    return out


# Python with torch + transformers for tracker.py (SAM 2.1). Windows: windows/setup-tracker.ps1 makes it.
TRACKER_PY = Path(os.environ["CAPCUT_TRACKER_PYTHON"]) if os.environ.get("CAPCUT_TRACKER_PYTHON") else (
    Path(os.environ.get("LOCALAPPDATA", Path.home())) / "CapCutMCP" / "venv-tracker" / "Scripts" / "python.exe"
    if WINDOWS else HERE / ".venv-tracker" / "bin" / "python")


def write_brush_frames(draft_folder: Path, folder_id: str, seg: dict[str, Any], video: dict[str, Any],
                       image: str | None, track: dict[str, Any] | None = None) -> dict[str, Any]:
    """Write a Brush mask the way CapCut 9.8 stores one: one raw 8-bit alpha frame per source frame.
    Without `track` the image is used as a static mask; with `track` SAM 2.1 follows the object."""
    if video.get("type") != "video":
        raise WriteError("Brush masks work on video clips (CapCut tracks them per frame).")
    w, h = video["width"], video["height"]
    W, H = (512, max(2, round(512 * h / w))) if w >= h else (max(2, round(512 * w / h)), 512)
    if track is not None:
        return _track_brush(draft_folder, folder_id, seg, video, W, H, image, track)
    if not image:
        raise WriteError("Give brush_image, or track_points / track_box to follow an object.")
    img = Path(image).expanduser()
    if not img.is_file():
        raise WriteError(f"Image not found: {img}")
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(img), "-vf", f"scale={W}:{H},format=gray",
                        "-frames:v", "1", "-f", "rawvideo", "-"], capture_output=True)
    if r.returncode != 0 or len(r.stdout) != W * H:
        raise WriteError(f"ffmpeg could not read {img.name}: {r.stderr.decode()[:200]}")
    raw = r.stdout
    rows = [i for i in range(H) if any(raw[i * W:(i + 1) * W])]
    cols = [j for j in range(W) if any(raw[i * W + j] for i in rows)] if rows else []
    if not rows:
        raise WriteError("The brush image is completely black, so the mask would hide everything.")
    box = {"top": rows[0] / H, "bottom": (rows[-1] + 1) / H, "left": cols[0] / W, "right": (cols[-1] + 1) / W}
    fps = _fps(video["path"])
    start, end = _src_range(seg)
    out = draft_folder / "adjust_mask" / folder_id
    out.mkdir(parents=True)
    data, k = [], 0
    while True:
        pts = start + round(k * US / fps)
        if pts > end:
            break
        (out / str(pts)).write_bytes(raw)
        data.append({**box, "contourInfo": [], "height": H, "path": str(pts), "pts": pts, "width": W})
        k += 1
    (out / "interactiveFrame").write_bytes(raw)
    (out / "data.json").write_text(json.dumps({"baseline": None, "data": data}), encoding="utf-8")
    (out / "desc.json").write_text(json.dumps({"baselinePts": [], "endTime": end, "resType": 2, "startTime": start}),
                                   encoding="utf-8")
    return {"brush_frames": len(data), "brush_size": f"{W}x{H}"}


def _fps(path: str) -> float:
    fr = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate",
                         "-of", "csv=p=0", path], capture_output=True, text=True).stdout.strip()
    num, _, den = fr.partition("/")
    return float(num) / float(den or 1) if num else 30.0


def _src_range(seg: dict[str, Any]) -> tuple[int, int]:
    src = seg.get("source_timerange") or {"start": 0, "duration": seg["target_timerange"]["duration"]}
    return src["start"], src["start"] + src["duration"]


def _track_brush(draft_folder: Path, folder_id: str, seg: dict[str, Any], video: dict[str, Any], W: int, H: int,
                 image: str | None, track: dict[str, Any]) -> dict[str, Any]:
    if not TRACKER_PY.exists():
        raise WriteError(f"Tracker environment missing ({TRACKER_PY.parent.parent}); " + ("run windows\\setup-tracker.ps1 to create it." if WINDOWS else "see USAGE.md to recreate it."))
    prompt = {k: v for k, v in track.items() if v is not None}
    track_fps = prompt.pop("track_fps", None)
    if image:
        img = Path(image).expanduser()
        if not img.is_file():
            raise WriteError(f"Image not found: {img}")
        prompt["mask_image"] = str(img)
    if not any(k in prompt for k in ("points", "box", "mask_image")):
        raise WriteError("Tracking needs track_points, track_box or brush_image to say which object to follow.")
    fps = _fps(video["path"])
    start, end = _src_range(seg)
    out = draft_folder / "adjust_mask" / folder_id
    import capcut_sam as sam
    try:
        res = sam.run(TRACKER_PY, HERE / "tracker.py", video=video["path"], start_us=start, end_us=end,
                      fps=fps, width=W, height=H, out=str(out), prompt=prompt,
                      track_fps=track_fps if track_fps and track_fps < fps else None)
    except sam.SamError as exc:
        shutil.rmtree(out, ignore_errors=True)
        raise WriteError(f"Object tracking failed: {exc}") from exc
    (out / "data.json").write_text(json.dumps({"baseline": None, "data": res["data"]}), encoding="utf-8")
    (out / "desc.json").write_text(json.dumps({"baselinePts": [], "endTime": end, "resType": 2, "startTime": start}),
                                   encoding="utf-8")
    return {"brush_frames": res["frames"], "brush_size": f"{W}x{H}", "tracked": True,
            "frames_without_object": res["empty_frames"], "device": res["device"], "timings": res["timings"]}


CUSTOM_CURVE_ID = "6768730851543880206"  # id CapCut gives every hand-made ("Custom") curve


def speed_curve(curve: str | list[list[float]]) -> tuple[dict[str, Any], float]:
    """Build a CapCut curve_speed object and the clip's average speed (source length / timeline length).
    x is the position through the clip (0..1), y the speed multiplier at that point (0.1..10).
    The average is computed with straight lines between points; CapCut smooths the curve slightly,
    so its own figure can differ by a few percent."""
    presets = _tpl("speed_curves")
    if isinstance(curve, str):
        key = next((k for k in presets if k.lower() == curve.strip().lower()), None)
        if key is None:
            raise WriteError(f"Unknown curve preset '{curve}'. Presets: {', '.join(sorted(presets))}; "
                             "or pass points [[x, speed], ...].")
        obj = copy.deepcopy(presets[key])
    else:
        pts = sorted((float(x), float(y)) for x, y in curve)
        if len(pts) < 2 or pts[0][0] != 0 or pts[-1][0] != 1:
            raise WriteError("Curve points must start at x=0 and end at x=1, e.g. [[0, 1], [0.5, 4], [1, 1]].")
        if any(not 0.1 <= y <= 10 for _, y in pts):
            raise WriteError("Curve speeds (y) must be between 0.1 and 10.")
        obj = {"id": CUSTOM_CURVE_ID, "source_platform": 0, "name": "Custom",
               "speed_points": [{"x": x, "y": y} for x, y in pts]}
    pts = [(p["x"], p["y"]) for p in obj["speed_points"]]
    n = 20000
    inv = 0.0
    for i in range(n):  # mean of 1/speed over the source = timeline length / source length
        x = (i + 0.5) / n
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            if x0 <= x <= x1:
                y = y0 + (y1 - y0) * ((x - x0) / (x1 - x0) if x1 > x0 else 0)
                break
        inv += 1 / y
    return obj, 1 / (inv / n)


# mask keyframe value -> (CapCut property, divisor from the tool's units to the stored value)
MASK_KF = {
    "x": ("KFTypeCommonMaskPositionX", 1.0), "y": ("KFTypeCommonMaskPositionY", 1.0),
    "width": ("KFTypeCommonMaskSizeWidth", 1.0), "height": ("KFTypeCommonMaskSizeHeight", 1.0),
    "rotation": ("KFTypeCommonMaskRotation", 1.0), "feather": ("KFTypeCommonMaskFeather", 100.0),
    "round_corner": ("KFTypeCommonMaskRoundCorner", 100.0),
}


# Easing of a move between two keyframes: how far the handle after its first keyframe and the one before its second
# reach, as a share of the time between them. CapCut's own graph presets are stored the same way: "Ease Out" is
# (0, 0.42), read from drafts CapCut wrote. Ours reach further: a fast start and a long soft landing.
EASE_HANDLES = {"linear": (0.0, 0.0), "ease": (0.4, 0.4), "ease_out": (0.0, 0.8), "ease_in": (0.8, 0.0)}
# Moves that go past the target: (share of the time, share of the way) of the points added between two keyframes.
EASE_SWINGS = {"pop": [(0.6, 1.06)], "bounce": [(0.4, 1.1), (0.7, 0.96)]}
EASINGS = (*EASE_HANDLES, *EASE_SWINGS)
SWING_MIN_US = 200_000  # a swing needs a few frames for each of its points
SWING_PROPS = ("Position", "Scale", "Rotation", "Size")  # opacity, volume, feather ... just ease out


def check_easing(name: Any) -> str:
    if name not in EASINGS:
        raise WriteError(f"easing must be one of {', '.join(EASINGS)}.")
    return name


def eased_keyframes(old: list[dict[str, Any]], points: dict[int, float], arrive: dict[int, str], easing: str,
                    prop: str, rate: float = 1.0) -> list[dict[str, Any]]:
    """keyframe_list of one property: the keyframes it has (old) plus points {time_offset: value}. arrive: easing of
    the move that ends at a point, where it is not `easing`. Moves between two old keyframes get `easing` too, unless
    their handles are uneven (ease_out, ease_in or a curve drawn in CapCut)."""
    was = sorted(old, key=lambda k: k["time_offset"])
    kept = {}
    for a, b in zip(was, was[1:]):
        gap = b["time_offset"] - a["time_offset"]
        out, into = (a.get("right_control") or {}), (b.get("left_control") or {})
        if gap and (abs(out.get("x", 0) + into.get("x", 0)) > gap * 0.01 or out.get("y") or into.get("y")):
            kept[a["time_offset"], b["time_offset"]] = (out, into, b.get("graphID") or "")
    pts = {k["time_offset"]: k["values"][0] for k in was}
    pts.update(points)
    kind: dict[int, str] = {}  # end of a move -> its easing, where a swing was split into several moves
    for b in sorted(points):
        how = arrive.get(b, easing)
        given = [t for t in points if t < b]
        a = max(given) if given else max((t for t in pts if t < b), default=None)
        if how not in EASE_SWINGS or a is None:
            continue
        v0, v1 = pts[a], pts[b]
        if v0 == v1 or not any(p in prop for p in SWING_PROPS):
            kind[b] = "ease_out"
            continue
        if (b - a) / (rate or 1.0) < SWING_MIN_US:
            raise WriteError(f"easing '{how}' needs at least {SWING_MIN_US / US:g} s between two keyframes; "
                             "use ease_out for a shorter move.")
        for t in [t for t in pts if a < t < b]:
            del pts[t]  # points of an earlier swing here
        for i, (share, way) in enumerate(EASE_SWINGS[how]):
            t, v = a + int(round((b - a) * share)), v0 + (v1 - v0) * way
            pts[t] = max(0.0, v) if "Scale" in prop or "Size" in prop else v
            kind[t] = "ease" if i else "ease_out"
        kind[b] = "ease"
    times = sorted(pts)
    moves = []  # one per gap: (handle after its first key, handle before its second, graph id, straight?)
    for a, b in zip(times, times[1:]):
        if (a, b) in kept and a not in points and b not in points:
            moves.append((*kept[a, b], False))
            continue
        how = kind.get(b) or arrive.get(b, easing)
        after, before = EASE_HANDLES["ease_out" if how in EASE_SWINGS else how]
        gap = b - a
        moves.append(({"x": gap * after, "y": 0.0}, {"x": -gap * before, "y": 0.0}, "", how == "linear"))
    none = {"x": 0.0, "y": 0.0}
    klist = []
    for i, t in enumerate(times):
        left = moves[i - 1] if i else None
        right = moves[i] if i < len(moves) else None
        near = [m[3] for m in (left, right) if m] or [easing == "linear"]
        klist.append({
            "id": new_id(),
            "curveType": "Line" if all(near) else "FreeCurveInOut",
            "time_offset": t,
            "left_control": dict(left[1] if left else none),
            "right_control": dict(right[0] if right else none),
            "values": [pts[t]],
            "string_value": "",
            "graphID": left[2] if left else "",
        })
    return klist


# CapCut (10.0.7 on macOS, 28/12/2026) draws a picture / video clip that has X keyframes but no Y keyframes at +y and
# -y in turn, one frame each: anything off the vertical centre flickers. Y alone, texts, shapes and masks are fine.
# So a move along X also gets a flat Y curve; its id ends like this, so that later edits know it is only a companion.
FLAT_Y_ID = "F1A7F1A7F1A7"


def flat_y(curve: dict[str, Any] | None) -> bool:
    """True for a companion Y curve that still holds one value."""
    return bool(curve) and str(curve.get("id", "")).endswith(FLAT_Y_ID) \
        and len({k["values"][0] for k in curve["keyframe_list"]}) == 1


def pair_x_with_y(seg: dict[str, Any], y: float) -> None:
    """Give a video clip's X keyframes their flat Y curve (see FLAT_Y_ID), or remake it after X changed."""
    curves = {c["property_type"]: c for c in seg.get("common_keyframes") or []}
    x, old = curves.get("KFTypePositionX"), curves.get("KFTypePositionY")
    if not (x and x["keyframe_list"]) or (old and old["keyframe_list"] and not flat_y(old)):
        return
    points = {k["time_offset"]: float(y) for k in x["keyframe_list"]}
    new = {"id": new_id()[:-len(FLAT_Y_ID)] + FLAT_Y_ID, "material_id": "", "property_type": "KFTypePositionY",
           "keyframe_list": eased_keyframes([], points, {}, "linear", "KFTypePositionY")}
    seg["common_keyframes"] = [c for c in seg["common_keyframes"] if c is not old] + [new]


def set_scale(seg: dict[str, Any], scale: float | None, scale_x: float | None, scale_y: float | None,
              current: dict[str, float] | None = None) -> None:
    """Write clip scale like CapCut: equal X/Y -> Uniform scale on; different X/Y -> Uniform scale off."""
    cur = current or {"x": 1.0, "y": 1.0}
    base_x = float(scale) if scale is not None else float(cur.get("x", 1.0))
    base_y = float(scale) if scale is not None else float(cur.get("y", base_x))
    sx = float(scale_x) if scale_x is not None else base_x
    sy = float(scale_y) if scale_y is not None else base_y
    if sx <= 0 or sy <= 0:
        raise WriteError("scale, scale_x and scale_y must be > 0.")
    seg.setdefault("clip", {})["scale"] = {"x": sx, "y": sy}
    if abs(sx - sy) < 1e-9 and scale_x is None and scale_y is None:
        # always 1.0 as CapCut writes it: another value divides Y of a clip with scale keyframes (22/12/2026)
        seg["uniform_scale"] = {"on": True, "value": 1.0}
    else:
        seg["uniform_scale"] = {"on": False, "value": 1.0}  # what CapCut writes with Uniform scale off


class WriteError(Exception):
    pass


def _transition_catalog() -> list[dict[str, Any]]:
    """Transitions already downloaded by CapCut (cached effect files still on disk)."""
    return _catalog("transitions")


def list_transitions() -> list[dict[str, Any]]:
    seen, out = set(), []
    for m in _transition_catalog():
        if m["name"].lower() in seen:
            continue
        seen.add(m["name"].lower())
        out.append({"name": m["name"], "default_duration_s": round(m["duration"] / US, 3)})
    return sorted(out, key=lambda x: x["name"])


def find_transition(name: str) -> dict[str, Any]:
    cat = _transition_catalog()
    q = name.strip().lower()
    hit = next((m for m in cat if m["name"].lower() == q or m["effect_id"] == q), None)
    if not hit:
        close = [m["name"] for m in cat if q in m["name"].lower()]
        hint = f" Close matches: {', '.join(sorted(set(close))[:8])}." if close else ""
        raise WriteError(f"Transition '{name}' is not downloaded in CapCut.{hint} "
                         "Use capcut_list_transitions; to get a new one, apply it once in CapCut, then run "
                         "capcut_list_transitions with refresh=true.")
    return hit


def refresh_catalogs(root: Path) -> dict[str, int]:
    """Rescan all readable drafts for transitions, effects and text animations whose
    resource files CapCut has cached on disk (only those can be used)."""
    trans: dict[str, dict[str, Any]] = {}
    effects: dict[str, dict[str, Any]] = {}
    anims: dict[str, dict[str, Any]] = {}
    anim_durs: dict[str, collections.Counter] = {}
    clip_anims: dict[str, dict[str, Any]] = {}
    sticker_anims: dict[str, dict[str, Any]] = {}
    filters: dict[str, dict[str, Any]] = {}
    stickers: dict[str, dict[str, Any]] = {}
    files = sorted(root.glob("*/draft_info.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    ok = lambda m: bool(m.get("path")) and Path(m["path"]).exists()  # noqa: E731
    for f in files:
        try:
            raw = f.read_bytes()
            if not raw.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"{"):
                continue
            d = json.loads(raw)
        except (OSError, ValueError):
            continue
        mats = d.get("materials", {})
        for m in mats.get("transitions", []):
            if not m.get("is_ai_transition") and ok(m):
                trans.setdefault(m["effect_id"], m)
        for m in mats.get("video_effects", []):
            if m.get("type") == "video_effect" and ok(m) and m["effect_id"] not in effects:
                m = copy.deepcopy(m)
                m.update(enable_mask=True, effect_mask=[], common_keyframes=[], bind_segment_id="", request_id="")
                effects[m["effect_id"]] = m
        for m in mats.get("effects", []):
            if m.get("type") == "filter" and ok(m) and m.get("name"):
                filters.setdefault(m["effect_id"], m)
        for m in mats.get("stickers", []):
            if m.get("type") == "sticker" and ok(m) and m.get("resource_id"):
                stickers.setdefault(m["resource_id"], m)
        anim_mats = {m["id"]: m for m in mats.get("material_animations", [])}
        for t in d.get("tracks", []):
            if t.get("type") not in ("text", "video", "sticker"):
                continue
            for seg in t.get("segments", []):
                for r in seg.get("extra_material_refs", []):
                    for a in (anim_mats.get(r) or {}).get("animations", []):
                        if not (a.get("name") and ok(a)):
                            continue
                        if t["type"] == "text" and a.get("type") in ("in", "out", "loop", "caption") and a.get("name"):
                            anims.setdefault(f"{a['type']}:{a['resource_id']}", a)
                            anim_durs.setdefault(f"{a['type']}:{a['resource_id']}", collections.Counter())[a["duration"]] += 1
                        elif t["type"] == "video" and a.get("material_type") == "video" and a.get("type") in ("in", "out", "group"):
                            clip_anims.setdefault(f"{a['type']}:{a['resource_id']}", a)
                        elif t["type"] == "sticker" and a.get("material_type") == "sticker" and a.get("type") in ("in", "out", "loop"):
                            sticker_anims.setdefault(f"{a['type']}:{a['resource_id']}", a)
    # default length = the one used most across drafts (the first one seen may have been a one-off tweak)
    for key, cnt in anim_durs.items():
        if cnt:
            anims[key] = dict(anims[key], duration=cnt.most_common(1)[0][0])
    cats = {"transitions": trans, "effects": effects, "text_animations": anims,
            "clip_animations": clip_anims, "sticker_animations": sticker_anims, "stickers": stickers,
            "filters": filters}
    for name, cat in cats.items():
        for m in _catalog(name):  # keep entries whose resource is still cached even if their draft is gone
            key = m.get("effect_id") or m.get("resource_id") or m.get("id")
            if name in ("text_animations", "clip_animations", "sticker_animations"):
                key = f"{m['type']}:{m['resource_id']}"
            cat.setdefault(key, m)
        (TEMPLATES / f"{name}.json").write_text(json.dumps(list(cat.values()), ensure_ascii=False, indent=1),
                                                encoding="utf-8")
    return {k: len(v) for k, v in cats.items()}


refresh_transitions = refresh_catalogs


def _catalog(name: str) -> list[dict[str, Any]]:
    f = TEMPLATES / f"{name}.json"
    if not f.exists():
        return []
    return [m for m in json.loads(f.read_text(encoding="utf-8")) if Path(m.get("path", "")).exists()]


def list_effects() -> list[dict[str, Any]]:
    seen, out = set(), []
    for m in _catalog("effects"):
        if m["name"].lower() in seen:
            continue
        seen.add(m["name"].lower())
        out.append({"name": m["name"],
                    "params": {p["name"].removeprefix("effects_adjust_"): p.get("default_value")
                               for p in m.get("adjust_params") or []}})
    return sorted(out, key=lambda x: x["name"])


def find_effect(name: str) -> dict[str, Any]:
    q = name.strip().lower()
    cat = _catalog("effects")
    hit = next((m for m in cat if m["name"].lower() == q or m["effect_id"] == q), None)
    if not hit:
        close = sorted({m["name"] for m in cat if q in m["name"].lower()})
        hint = f" Close matches: {', '.join(close[:8])}." if close else ""
        raise WriteError(f"Effect '{name}' is not downloaded in CapCut.{hint} Use capcut_list_effects; to get a new "
                         "one, apply it once in CapCut, then call capcut_list_effects with refresh=true.")
    return hit


# effect_key in an animation resource's extra.json -> (our parameter name, key stored in anim_adjust_params)
ANIM_PARAM_KEYS = {
    "animation_adjust_content_mode": ("mode", "anim_mode"),     # options seen: word, all
    "animation_adjust_direction": ("direction", "direction"),   # options seen: up, down, left, right
}


def anim_resource_info(a: dict[str, Any]) -> dict[str, Any]:
    """Adjustable parameters declared by the animation's own resource (extra.json). Its animation_duration
    is read too but not used as a default: it does not match what CapCut applies."""
    info: dict[str, Any] = {"default_duration_us": None, "params": {}}
    path = Path(a.get("path") or "")
    extra = path / "extra.json"
    if not extra.is_file():
        return info
    try:
        setting = (json.loads(extra.read_text(encoding="utf-8")) or {}).get("setting") or {}
    except (OSError, ValueError):
        return info
    if isinstance(setting.get("animation_duration"), (int, float)) and setting["animation_duration"] > 0:
        info["default_duration_us"] = int(round(setting["animation_duration"] * US))
    for p in setting.get("animation_adjust_params") or []:
        key = ANIM_PARAM_KEYS.get(p.get("effect_key"))
        if key:
            info["params"][key[0]] = {"options": list(p.get("options") or []), "default": p.get("default"),
                                      "stored_as": key[1]}
    return info


def list_text_animations(kind: str | None, catalog: str = "text_animations") -> list[dict[str, Any]]:
    seen, out = set(), []
    for a in _catalog(catalog):
        key = (a["type"], a["name"].lower())
        if (kind and a["type"] != kind) or key in seen:
            continue
        seen.add(key)
        info = anim_resource_info(a)
        row: dict[str, Any] = {"kind": a["type"], "name": a["name"], "default_duration_s": round(a["duration"] / US, 3)}
        if a["type"] == "caption":
            row["default_duration_s"] = "whole text"
        if info["params"]:
            row["params"] = {k: {"options": v["options"], "default": v["default"]} for k, v in info["params"].items()}
        out.append(row)
    return sorted(out, key=lambda x: (x["kind"], x["name"]))


def words_timing(text: str, dur_us: int, timings: list[list[float]] | None) -> dict[str, list]:
    """CapCut's per-word timing for caption animations: tokens are words and the whitespace between
    them (whitespace gets a zero-length slot at the end of the previous word); times in ms from the
    segment start. Without timings, the segment is shared out by word length."""
    tokens = re.findall(r"\S+|\s+", text)
    words = [t for t in tokens if not t.isspace()]
    if not words:
        raise WriteError("The text has no words to time.")
    total_ms = max(1, dur_us // 1000)
    if timings is not None:
        if len(timings) != len(words):
            raise WriteError(f"word_timings has {len(timings)} entries but the text has {len(words)} words "
                             f"({' | '.join(words[:12])}{' ...' if len(words) > 12 else ''}).")
        spans = []
        last = 0
        for i, pair in enumerate(timings):
            if len(pair) != 2:
                raise WriteError("Each word timing is [start_s, end_s] from the start of the text segment.")
            a, b = int(round(float(pair[0]) * 1000)), int(round(float(pair[1]) * 1000))
            if -50 <= a < 0:  # rounding to whole frames can leave a word a few ms outside the text: clamp it
                a = 0
            if total_ms < b <= total_ms + 50:
                b = total_ms
            a = min(a, b)
            if a < last and last - a <= 50:
                a = last
                b = max(a, b)
            if not (0 <= a <= b <= total_ms) or a < last:
                raise WriteError(f"Word {i + 1} ('{words[i]}') timing {pair} must be inside the segment "
                                 f"(0..{total_ms / 1000:.3f}s), in order and not overlapping.")
            spans.append((a, b))
            last = b
    else:
        weights = [len(w) + 1 for w in words]
        tot, acc, spans = sum(weights), 0, []
        for w in weights:
            a = round(total_ms * acc / tot)
            acc += w
            spans.append((a, round(total_ms * acc / tot)))
    out: dict[str, list] = {"start_time": [], "end_time": [], "text": []}
    wi, prev_end = 0, 0
    for t in tokens:
        if t.isspace():
            a = b = prev_end
        else:
            a, b = spans[wi]
            wi += 1
            prev_end = b
        out["start_time"].append(a)
        out["end_time"].append(b)
        out["text"].append(t)
    return out


def find_text_animation(kind: str, name: str, catalog: str = "text_animations") -> dict[str, Any]:
    q = name.strip().lower()
    cat = [a for a in _catalog(catalog) if a["type"] == kind]
    hit = next((a for a in cat if a["name"].lower() == q or a["resource_id"] == q), None)
    if not hit:
        close = sorted({a["name"] for a in cat if q in a["name"].lower()})
        hint = f" Close matches: {', '.join(close[:8])}." if close else ""
        what = {"text_animations": "Text", "clip_animations": "Clip", "sticker_animations": "Sticker"}[catalog]
        raise WriteError(f"{what} '{kind}' animation '{name}' is not downloaded in CapCut.{hint} List what is "
                         "available first; to get a new one, apply it once in CapCut, then list with refresh=true.")
    return hit


def list_filters(query: str = "") -> list[dict[str, Any]]:
    seen, out = set(), []
    for m in _catalog("filters"):
        key = m["name"].lower()
        if key in seen or query.lower() not in key:
            continue
        seen.add(key)
        out.append({"name": m["name"], "category": m.get("category_name", "")})
    return sorted(out, key=lambda x: x["name"])


def find_filter(name: str) -> dict[str, Any]:
    q = name.strip().lower()
    cat = _catalog("filters")
    hit = next((m for m in cat if m["name"].lower() == q or m["effect_id"] == q), None)
    if not hit:
        close = sorted({m["name"] for m in cat if q in m["name"].lower()})
        hint = f" Close matches: {', '.join(close[:8])}." if close else ""
        raise WriteError(f"Filter '{name}' is not in the list of filters used in your drafts.{hint} Use "
                         "capcut_list_filters; to get a new one, add it once in CapCut (Filters), then call "
                         "capcut_list_filters with refresh=true.")
    return hit


def list_stickers(query: str = "") -> list[dict[str, Any]]:
    seen, out = set(), []
    for m in _catalog("stickers"):
        key = m["name"].lower()
        if key in seen or query.lower() not in key:
            continue
        seen.add(key)
        out.append({"name": m["name"], "id": m["resource_id"]})
    return sorted(out, key=lambda x: x["name"])


def find_sticker(name: str) -> dict[str, Any]:
    q = name.strip().lower()
    cat = _catalog("stickers")
    hit = next((m for m in cat if m["name"].lower() == q or m["resource_id"] == q), None)
    if not hit:
        close = sorted({m["name"] for m in cat if q in m["name"].lower()})
        hint = f" Close matches: {', '.join(close[:8])}." if close else ""
        raise WriteError(f"Sticker '{name}' is not downloaded in CapCut.{hint} Use capcut_list_stickers; to get a "
                         "new one, add it once in CapCut, then call capcut_list_stickers with refresh=true. "
                         "Several stickers share a name: pass the id from the list to pick one.")
    return hit


LUT_DIR = cpaths.LUT_DIR


LUT_REGISTRY = LUT_DIR / "LutImportCfg.json"


def _lut_registry() -> list[dict[str, str]]:
    if not LUT_REGISTRY.exists():
        return []
    return json.loads(LUT_REGISTRY.read_text(encoding="utf-8"))


def list_luts() -> list[dict[str, str]]:
    """LUTs CapCut has registered as imported (shown in its LUT menu)."""
    out = [{"name": Path(e["path"]).stem, "path": e["path"]} for e in _lut_registry() if Path(e.get("path", "")).exists()]
    return sorted(out, key=lambda x: x["name"].lower())


def import_lut(lut: str) -> Path:
    """Resolve a LUT name or .cube path to a LUT registered in CapCut's library, importing it if needed
    (copies the file, makes a preview, and adds it to LutImportCfg.json like CapCut's own Import)."""
    p = Path(lut).expanduser()
    registered = {e["path"]: e for e in _lut_registry()}
    if not p.suffix:
        hit = next((Path(x["path"]) for x in list_luts() if x["name"].lower() == lut.strip().lower()), None)
        if not hit:
            raise WriteError(f"LUT '{lut}' is not in CapCut's LUT library. Use capcut_list_luts, or pass a .cube file path.")
        return hit
    if p.suffix.lower() != ".cube" or not p.is_file():
        raise WriteError(f"{p} is not an existing .cube file.")
    if str(p) in registered:
        return p
    dest_dir = LUT_DIR / p.stem
    dest = dest_dir / p.name
    if dest.exists() and dest.read_bytes() != p.read_bytes():
        raise WriteError(f"CapCut already has a different LUT named '{p.stem}'. Rename your .cube file.")
    if str(dest) in registered:
        return dest
    donor = next((Path(e["path"]).parent for e in registered.values()
                  if (Path(e["path"]).parent / "config.json").exists()
                  and (Path(e["path"]).parent / "algorithmConfig.json").exists()), None)
    if donor is None:
        raise WriteError("Import one LUT in CapCut by hand first (Adjust > LUT > Import); its settings are needed as a pattern.")
    dest_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(p, dest)
    for f in ("config.json", "algorithmConfig.json"):
        shutil.copy2(donor / f, dest_dir / f)
    preview = dest_dir / f"{p.stem}.jpeg"
    esc = str(dest).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=200x200:rate=1",
                        "-frames:v", "1", "-vf", f"lut3d='{esc}'", str(preview)], capture_output=True, text=True)
    if r.returncode != 0:  # fall back to a neighbour's preview; it is only a thumbnail
        shutil.copy2(next(donor.glob("*.jpeg")), preview)
    reg = _lut_registry()
    shutil.copy2(LUT_REGISTRY, BACKUPS / f"LutImportCfg.{time.strftime('%Y%m%d-%H%M%S')}.json")
    reg.append({"imagePath": str(preview), "originPath": str(p), "path": str(dest), "title": p.name})
    LUT_REGISTRY.write_text(json.dumps(reg, ensure_ascii=False, indent=4), encoding="utf-8")
    return dest


def new_id() -> str:
    return str(uuid.uuid4()).upper()


def now_us() -> int:
    return int(time.time() * US)


def _tpl(name: str) -> dict[str, Any]:
    return json.loads((TEMPLATES / f"{name}.json").read_text(encoding="utf-8"))


_RUN_CACHE: dict[str, Any] = {"t": 0.0, "v": False}


def capcut_running(max_age: float = 0.0) -> bool:
    """True while CapCut runs. max_age > 0 reuses an answer that is at most that many seconds old."""
    now = time.monotonic()
    if max_age and now - _RUN_CACHE["t"] <= max_age:
        return _RUN_CACHE["v"]
    if WINDOWS:
        _RUN_CACHE.update(t=time.monotonic(), v=bool(cpaths.capcut_pids()))
        return _RUN_CACHE["v"]
    r = subprocess.run(["pgrep", "-x", "CapCut"], capture_output=True)
    _RUN_CACHE.update(t=time.monotonic(), v=r.returncode == 0)
    return _RUN_CACHE["v"]


def draft_open_in_capcut(folder: Path) -> bool:
    """Whether CapCut's editor holds this one draft open. No .locked file means it is not open, which skips
    lsof (about 0.15-0.35 s) for almost every draft."""
    lock = Path(folder) / ".locked"
    if WINDOWS:
        return lock.exists() and any(Path(f) == Path(folder) for f in cpaths.open_draft_folders(Path(folder).parent))
    if not lock.exists():
        return False
    out = subprocess.run(["/usr/sbin/lsof", "-Fn", "--", str(lock)], capture_output=True, text=True,
                         timeout=20).stdout
    return any(line.startswith("n") and line.endswith("/.locked") for line in out.splitlines())


def open_draft_folders() -> list[str]:
    """Draft folders open in CapCut's editor right now. CapCut keeps <draft>/.locked open while a project is
    open (a stale .locked can stay after a crash, so ask lsof which ones are really held)."""
    return cpaths.open_draft_folders()


def ensure_closed(folder: Path | None = None) -> None:
    """Writing is safe when CapCut is not running, or (folder given) when CapCut runs but that draft is not
    open in its editor: CapCut only overwrites the project it has open. Without a folder (actions that touch
    CapCut's project list) CapCut must be closed."""
    if not capcut_running(max_age=1.0):  # an edit checks before and again at save: one pgrep is enough
        return
    if folder is None:
        raise WriteError(
            "CapCut is open. This action changes CapCut's project list, so quit CapCut first "
            f"({'capcut_quit or close its window' if WINDOWS else 'Cmd+Q'}).")
    if draft_open_in_capcut(Path(folder)):
        raise WriteError(
            f"'{Path(folder).name}' is open in CapCut. Close that project (go back to CapCut's home screen, or "
            "quit CapCut) before editing it here; otherwise CapCut overwrites the changes when it saves. Other "
            "drafts can be edited while CapCut is open.")


# ---------------------------------------------------------------- media probe

def _stream_rotation(stream: dict[str, Any]) -> int:
    rot = (stream.get("tags") or {}).get("rotate")
    for sd in stream.get("side_data_list") or []:
        rot = sd.get("rotation", rot)
    try:
        return int(float(rot or 0))
    except (TypeError, ValueError):
        return 0


def probe(path: str) -> dict[str, Any]:
    """Kind, duration (us) and size of a media file. The size is the one shown (rotation flag applied)."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise WriteError(f"File not found: {p}")
    if p.suffix.lower() in IMAGE_EXT:
        kind = "photo"
    else:
        kind = None
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,width,height:stream_side_data=rotation:stream_tags=rotate",
         "-of", "json", str(p)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if r.returncode != 0:
        raise WriteError(f"ffprobe cannot read {p.name}: {r.stderr.strip()[:200]}")
    info = json.loads(r.stdout)
    streams = info.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    dur = float(info.get("format", {}).get("duration") or 0)
    if kind is None:
        kind = "video" if v else ("audio" if has_audio else None)
    if kind is None:
        raise WriteError(f"{p.name} has no video or audio stream.")
    w, h = (int(v["width"]), int(v["height"])) if v else (0, 0)
    turned = bool(v) and _stream_rotation(v) % 180 != 0
    if turned:  # filmed upright, stored sideways: CapCut writes the size as shown (2160x3840)
        w, h = h, w
    return {
        "path": str(p),
        "kind": kind,
        "duration_us": PHOTO_DURATION if kind == "photo" else int(round(dur * US)),
        "width": w,
        "height": h,
        "turned": turned,
        "has_audio": has_audio,
    }


def resolve_font(font: str | None) -> str:
    """Accept a font file path or a font name like 'Gilmer Heavy' (system, CapCut cache, or downloaded fonts)."""
    if not font:
        font = "Arial" if WINDOWS else "Gilmer Heavy"
    p = Path(font).expanduser()
    if p.is_file():
        return str(p)
    want = font.lower().replace(" ", "").replace("-", "")
    for d in FONT_DIRS:
        if not d.is_dir():
            continue
        for f in d.iterdir():
            if f.suffix.lower() in (".ttf", ".otf", ".ttc") and f.stem.lower().replace(" ", "").replace("-", "") == want:
                return str(f)
    fonts_cat = TEMPLATES / "fonts.json"
    if fonts_cat.is_file():
        try:
            for entry in json.loads(fonts_cat.read_text(encoding="utf-8")):
                ff = Path(entry.get("font_file") or "")
                if not ff.is_file():
                    continue
                nm = str(entry.get("name") or "").lower().replace(" ", "").replace("-", "")
                rid = str(entry.get("resource_id") or "").lower()
                if nm == want or rid == font.strip().lower() or ff.stem.lower().replace(" ", "").replace("-", "") == want:
                    return str(ff)
        except (OSError, ValueError):
            pass
    eff = cpaths.CACHE / "effect"
    if eff.is_dir():
        for f in eff.glob("*/*/*"):
            if f.is_file() and f.suffix.lower() in (".ttf", ".otf", ".ttc") and f.stem.lower().replace(" ", "").replace("-", "") == want:
                return str(f)
    raise WriteError(
        f"Font '{font}' not found in {', '.join(str(d) for d in FONT_DIRS)}. "
        "Pass a .ttf/.otf path or download one with capcut_search_resources(kind='font')."
    )


def hex_to_rgb(color: str) -> list[float]:
    c = color.lstrip("#")
    if len(c) != 6:
        raise WriteError(f"Color must look like #RRGGBB, got '{color}'.")
    return [round(int(c[i : i + 2], 16) / 255, 6) for i in (0, 2, 4)]


# check_flag on a text material switches its look features on: 8 = stroke, 16 = background box, 32 = shadow
# (bits 1|2|4 are always set). Matches ~99% of the texts in this Mac's CapCut drafts; without bit 16 CapCut
# ignores the background box entirely (seen in CapCut 9.8).
TEXT_FLAG_STROKE, TEXT_FLAG_BG, TEXT_FLAG_SHADOW, TEXT_FLAG_GLOW = 8, 16, 32, 64  # 64 seen in CapCut 9.8 (Glow on)
TEXT_FLAG_CURVE = 128  # Curve on (CapCut 9.8, 20/11/2026)


def _sync_text_flags(m: dict[str, Any], styles: list[dict[str, Any]], glow: bool | None = None) -> None:
    f = int(m.get("check_flag") or 7) | 7
    on = {TEXT_FLAG_STROKE: any(s.get("strokes") for s in styles),
          TEXT_FLAG_BG: bool(m.get("background_color")) and (m.get("background_alpha") or 0) > 0,
          TEXT_FLAG_SHADOW: any(s.get("shadows") for s in styles)}
    if glow is not None:
        on[TEXT_FLAG_GLOW] = glow
    for bit, enabled in on.items():
        f = (f | bit) if enabled else (f & ~bit)
    m["check_flag"] = f
    m["has_shadow"] = on[TEXT_FLAG_SHADOW]


_FONT_CACHE: dict[str, Any] = {}


def _glyph_metrics(font_path: str, ch: str) -> tuple[float, float]:
    """(advance in em, OS/2 typo height in em) for one character, via Pillow + fontTools."""
    if font_path not in _FONT_CACHE:
        try:
            from PIL import ImageFont
            from fontTools.ttLib import TTFont
        except ImportError as e:
            raise WriteError(f"Text measuring needs pillow and fonttools ({e}).")
        if not font_path or not Path(font_path).is_file():
            raise WriteError(f"Font file not found for measuring: {font_path or '(none)'}")
        tt = TTFont(font_path, fontNumber=0, lazy=True)
        upm = tt["head"].unitsPerEm
        try:
            o = tt["OS/2"]
            typo = (o.sTypoAscender - o.sTypoDescender) / upm
        except KeyError:
            hh = tt["hhea"]
            typo = (hh.ascent - hh.descent) / upm
        _FONT_CACHE[font_path] = (ImageFont.truetype(font_path, 1000), typo or 1.0)
    pil, typo = _FONT_CACHE[font_path]
    return pil.getlength(ch) / 1000, typo


def _side_bearings(font_path: str, ch: str) -> tuple[float, float]:
    """(left, right) side bearing of one character in em: blank space inside its advance."""
    _glyph_metrics(font_path, ch)
    pil, _ = _FONT_CACHE[font_path]
    if ch.isspace():
        return 0.0, 0.0
    bb = pil.getbbox(ch)
    if not bb:
        return 0.0, 0.0
    return bb[0] / 1000, (pil.getlength(ch) - bb[2]) / 1000


def _u16(t: str) -> int:
    """Length in UTF-16 code units, the unit CapCut uses for style ranges."""
    return len(t.encode("utf-16-le")) // 2


def _u16_slice(t: str, a: int, b: int) -> str:
    return t.encode("utf-16-le")[a * 2:b * 2].decode("utf-16-le", errors="replace")


def _split_styles(styles: list[dict[str, Any]], a: int, b: int, total: int) -> list[dict[str, Any]]:
    """Cut style runs so that a and b fall on run edges (ranges are [start, end) in UTF-16 units)."""
    out = []
    for st in styles:
        s0, s1 = st["range"]
        cuts = [x for x in (a, b) if s0 < x < s1]
        edges = [s0, *cuts, s1]
        for x0, x1 in zip(edges, edges[1:]):
            piece = copy.deepcopy(st)
            piece["range"] = [x0, x1]
            out.append(piece)
    return out


def _merge_styles(styles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for st in sorted(styles, key=lambda x: x["range"][0]):
        if out:
            prev = out[-1]
            same = {k: v for k, v in prev.items() if k != "range"} == {k: v for k, v in st.items() if k != "range"}
            if same and prev["range"][1] == st["range"][0]:
                prev["range"] = [prev["range"][0], st["range"][1]]
                continue
        out.append(st)
    return out


def _style_props(st: dict[str, Any], spec: dict[str, Any]) -> None:
    if "color" in spec:
        st["fill"] = {"content": {"solid": {"color": hex_to_rgb(spec["color"])}, "render_type": "solid"}}
        st["useLetterColor"] = True
    if "font_size" in spec:
        st["size"] = float(spec["font_size"])
    if "font" in spec:
        st["font"] = {"path": resolve_font(spec["font"]), "id": ""}
    for k in ("bold", "italic", "underline"):
        if k in spec:
            if spec[k]:
                st[k] = True
            else:
                st.pop(k, None)
    if spec.get("stroke_color") == "" or spec.get("stroke_width") == 0:
        st.pop("strokes", None)
    elif "stroke_color" in spec or "stroke_width" in spec:
        old = (st.get("strokes") or [{}])[0]
        col = hex_to_rgb(spec["stroke_color"]) if spec.get("stroke_color") else \
            old.get("content", {}).get("solid", {}).get("color") or [0, 0, 0]
        w = float(spec["stroke_width"]) if spec.get("stroke_width") is not None else float(old.get("width") or 0.08)
        st["strokes"] = [{"content": {"solid": {"color": col}, "render_type": "solid"}, "width": w}]


def _apply_case(t: str, case: str) -> str:
    c = case.strip().lower()
    if c in ("upper", "tt", "uppercase"):
        return t.upper()
    if c in ("lower", "lowercase"):
        return t.lower()
    if c in ("title", "capitalize"):  # CapCut's "Tt": first letter of every word
        return re.sub(r"(\S)(\S*)", lambda mo: mo.group(1).upper() + mo.group(2).lower(), t)
    raise WriteError("case must be upper, lower or title.")


_DRAFT_PH = re.compile(r"##_draftpath_placeholder_[0-9A-Fa-f-]+_##")
_SKIP_WALK_DIRS = {".Trash", ".git", "node_modules", "__pycache__", ".venv", ".venv-tracker"}
_SHALLOW_ROOTS = {"/", "/Volumes", "/Volumes/Media", "/Users", str(Path.home())}


def _resolve_draft_path(folder: Path, p: str) -> str:
    return _DRAFT_PH.sub(lambda _: str(folder), p or "")


def _is_internal_capcut_path(p: str) -> bool:
    if not p:
        return True
    norm = p.replace("\\", "/")
    return ("/Movies/CapCut/User Data/Cache/" in norm
            or "/Library/Containers/com.lemon.lvoverseas/" in norm
            or "/CapCut/User Data/Cache/" in norm or "/CapCut/Apps/" in norm)


def export_range_of(data: dict[str, Any]) -> tuple[int, int] | None:
    """The In / Out range marked on the timeline (I / O keys in CapCut 9.9.7+), as (start_us, end_us), or None.
    CapCut stores it in config.export_range {start, duration} (µs) and exports only that span."""
    er = (data.get("config") or {}).get("export_range")
    if not isinstance(er, dict):
        return None
    try:
        a, dur = int(er.get("start") or 0), int(er.get("duration") or 0)
    except (TypeError, ValueError):
        return None
    if dur <= 0:
        return None
    return a, a + dur


def export_range_info(data: dict[str, Any]) -> dict[str, Any] | None:
    """export_range_of for reports: seconds, plus whether it is the whole timeline."""
    r = export_range_of(data)
    if r is None:
        return None
    total = int(data.get("duration") or 0)
    a, b = r
    return {"start_s": round(a / US, 3), "end_s": round(b / US, 3), "duration_s": round((b - a) / US, 3),
            "whole_timeline": a <= 0 and b >= total - 50_000}


def count_missing_media(folder: Path, all_timelines: bool = True) -> int:
    """Fast read-only count of missing source files across draft_info.json and optional secondary timelines."""
    paths_to_check: list[Path] = [draft_file(folder)]
    if all_timelines:
        pp = folder / "Timelines" / "project.json"
        if pp.exists():
            try:
                proj = json.loads(pp.read_bytes())
                main_id = proj.get("main_timeline_id")
                for e in proj.get("timelines") or []:
                    if e.get("is_marked_delete"):
                        continue
                    tid = e.get("id") or ""
                    if not tid or tid == main_id:
                        continue
                    try:
                        tp = timeline_file(folder, tid)
                    except WriteError:  # an id that is not a plain folder name: skip it, as a missing file
                        continue
                    if tp.exists():
                        paths_to_check.append(tp)
            except (OSError, ValueError):
                pass
    seen: set[str] = set()
    missing = 0
    # the media bin (draft_meta_info.json) too: CapCut's "Link media" popup also lists files that are only in the
    # bin and on no timeline (Teyes_CC4, 11/12/2026: one such file kept the popup coming back on every open)
    try:
        meta = json.loads((folder / "draft_meta_info.json").read_bytes())
        for g in meta.get("draft_materials") or []:
            if g.get("type") != 0:
                continue
            for m in g.get("value") or []:
                mp = m.get("file_Path") or ""
                if not mp or mp in seen or _is_internal_capcut_path(mp):
                    continue
                seen.add(mp)
                if not Path(_resolve_draft_path(folder, mp)).exists():
                    missing += 1
    except (OSError, ValueError, AttributeError):
        pass
    for p in paths_to_check:
        try:
            raw = p.read_bytes()
            if not raw.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"{"):
                continue
            data = json.loads(raw)
        except (OSError, ValueError):
            continue
        mats = data.get("materials") or {}
        for k in ("videos", "audios"):
            for m in mats.get(k) or []:
                mp = m.get("path") or ""
                if not mp or mp in seen or _is_internal_capcut_path(mp):
                    continue
                seen.add(mp)
                if not Path(_resolve_draft_path(folder, mp)).exists():
                    missing += 1
    return missing


def _walk_match(root: Path, names: set[str], out: dict[str, list[Path]], max_entries: int = 15000) -> None:
    seen_entries = 0
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in _SKIP_WALK_DIRS and not d.startswith(".")]
        for fn in fns:
            seen_entries += 1
            if fn.lower() in names:
                out.setdefault(fn.lower(), []).append(Path(dp) / fn)
            if seen_entries >= max_entries:
                return


def _mdfind_names(names: set[str]) -> dict[str, list[Path]]:
    out: dict[str, list[Path]] = {}
    unique = sorted(names)
    junk = ("/.Trash/", "/Movies/CapCut/User Data/Cache/", "/Movies/CapCut/User Data/Projects/com.lveditor.draft/",
            "/Library/Caches/", "/tools/capcut-mcp/backups/")
    for i in range(0, len(unique), 20):
        batch = unique[i : i + 20]
        clauses = []
        for nm in batch:
            esc = nm.replace("\\", "\\\\").replace('"', '\\"')
            clauses.append(f'kMDItemFSName == "{esc}"c')
        expr = " || ".join(clauses)
        try:
            r = subprocess.run(["/usr/bin/mdfind", expr], capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if r.returncode != 0:
            continue
        for line in r.stdout.splitlines():
            line = line.strip()
            if not line or any(j in line for j in junk):
                continue
            p = Path(line)
            if p.is_file():
                out.setdefault(p.name.lower(), []).append(p)
    return out


def _auto_find_candidates(folder: Path, missing: set[str], existing_paths: set[str],
                          search_dirs: list[str] | None = None,
                          use_spotlight: bool = True) -> dict[str, list[Path]]:
    by_name: dict[str, list[Path]] = {}
    names = {Path(m).name.lower() for m in missing}

    # Tier 1: explicit search_dirs
    for sd in search_dirs or []:
        _walk_match(Path(sd).expanduser(), names, by_name, max_entries=100000)

    # Tier 2: home / volume swaps
    mounted_vols = [v for v in Path("/Volumes").iterdir() if v.is_dir()] if Path("/Volumes").is_dir() else []
    home_parts = Path.home().parts
    for old in missing:
        parts = Path(old).parts
        if len(parts) >= 4 and parts[1] == "Users" and parts[2] != home_parts[-1]:
            cand = Path.home().joinpath(*parts[3:])
            if cand.is_file():
                by_name.setdefault(cand.name.lower(), []).append(cand)
        if len(parts) >= 4 and parts[1] == "Volumes":
            for vol in mounted_vols:
                cand = vol.joinpath(*parts[3:])
                if cand.is_file():
                    by_name.setdefault(cand.name.lower(), []).append(cand)

    # Tier 3: bounded sibling / existing-parent scans
    scan_roots: list[Path] = []
    seen_roots: set[str] = set()

    def _add_scan_root(r: Path) -> None:
        rs = str(r)
        if rs in _SHALLOW_ROOTS or len(r.parts) < 4 or not r.is_dir() or rs in seen_roots:
            return
        seen_roots.add(rs)
        scan_roots.append(r)

    for ex in existing_paths:
        ep = Path(ex)
        _add_scan_root(ep.parent)
        _add_scan_root(ep.parent.parent)
    for old in missing:
        cur = Path(old).parent
        for _ in range(3):
            if cur.is_dir():
                _add_scan_root(cur)
                _add_scan_root(cur.parent)
                break
            if len(cur.parts) <= 4:
                break
            cur = cur.parent
    for sr in scan_roots:
        _walk_match(sr, names, by_name, max_entries=15000)

    # Tier 4: macOS Spotlight mdfind (when auto=True; Windows has no equivalent here, tiers 1-3 cover it)
    if use_spotlight and not WINDOWS:
        spot_names = {nm for nm in names if not (search_dirs and by_name.get(nm))}
        if spot_names:
            for nm, hits in _mdfind_names(spot_names).items():
                by_name.setdefault(nm, []).extend(hits)

    # Deduplicate and rank per missing path
    existing_parents = {str(Path(ex).parent) for ex in existing_paths} | {
        str(Path(ex).parent.parent) for ex in existing_paths if len(Path(ex).parent.parent.parts) >= 4
    }
    dl_dir = str(Path.home() / "Downloads")
    out: dict[str, list[Path]] = {}
    for old in missing:
        raw_cands = by_name.get(Path(old).name.lower(), [])
        dedup: dict[str, Path] = {}
        for c in raw_cands:
            try:
                key = str(c.resolve())
            except OSError:
                key = str(c)
            dedup.setdefault(key, c)
        old_parts = Path(old).parts
        cands = list(dedup.values())

        def _score(c: Path) -> tuple[int, int, int]:
            tail_match = sum(1 for a, b in zip(reversed(c.parts), reversed(old_parts)) if a == b)
            shared_anc = 1 if (str(c.parent) in existing_parents or str(c.parent.parent) in existing_parents) else 0
            not_dl = 0 if (str(c).startswith(dl_dir) and not old.startswith(dl_dir)) else 1
            return (-tail_match, -shared_anc, -not_dl)

        cands.sort(key=_score)
        out[old] = cands
    return out


# ---------------------------------------------------------------- draft I/O

class Draft:
    """A loaded draft that can be edited in memory and saved with a backup."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.info_path = draft_file(folder)
        raw = self.info_path.read_bytes()
        if not raw.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"{"):
            raise WriteError(f"Draft '{folder.name}' is encrypted by CapCut; it cannot be edited.")
        self.data: dict[str, Any] = json.loads(raw)
        if WINDOWS:
            if self.info_path.resolve().parent != folder.resolve():
                raise WriteError("Draft points outside the project.")
            if not isinstance(self.data.get("tracks"), list) or not isinstance(self.data.get("materials"), dict):
                raise WriteError("Unsupported draft schema.")
            self._original = raw

    # -- helpers
    @property
    def materials(self) -> dict[str, list]:
        return self.data["materials"]

    @property
    def tracks(self) -> list[dict[str, Any]]:
        return self.data["tracks"]

    def _timeline_copy(self) -> Path | None:
        p = timeline_file(self.folder, self.data["id"]) if self.data.get("id") else None
        return p if p and p.exists() else None

    def set_export_range(self, start_s: float | None, end_s: float | None) -> dict[str, Any]:
        """Mark In / Out (CapCut exports only [start_s, end_s)); both None clears it (whole timeline)."""
        cfg = self.data.setdefault("config", {})
        before = export_range_info(self.data)
        if start_s is None and end_s is None:
            cfg["export_range"] = None
            return {"export_range": None, "before": before}
        total = int(self.data.get("duration") or 0)
        f = self._frame()
        a = int(round(round(float(start_s or 0.0) * US / f) * f))
        b = total if end_s is None else int(round(round(float(end_s) * US / f) * f))
        a, b = max(0, a), min(total, b)
        if b - a < f:
            raise WriteError(f"The In / Out range must be inside the timeline (0..{total / US:.3f} s) and at least "
                             "one frame long.")
        cfg["export_range"] = {"start": a, "duration": b - a}
        return {"export_range": export_range_info(self.data), "before": before}

    def recompute_duration(self) -> int:
        end = 0
        for t in self.tracks:
            for s in t["segments"]:
                tr = s["target_timerange"]
                end = max(end, tr["start"] + tr["duration"])
        self.data["duration"] = end
        return end

    # -- tracks
    def _free(self, track: dict[str, Any], start: int, dur: int) -> bool:
        for s in track["segments"]:
            a = s["target_timerange"]["start"]
            b = a + s["target_timerange"]["duration"]
            if start < b and a < start + dur:
                return False
        return True

    def _new_track(self, ttype: str, name: str = "") -> dict[str, Any]:
        tpl_map = {"video": "video", "audio": "audio", "text": "text", "effect": "effect",
                   "sticker": "sticker", "filter": "filter", "adjust": "adjust_layer"}
        if ttype not in tpl_map:
            raise WriteError(f"track_type must be one of {', '.join(tpl_map)}.")
        t = copy.deepcopy(_tpl(tpl_map[ttype])["track"])
        flag = 2 if (ttype == "video" and any(x["type"] == "video" for x in self.tracks)) else 0
        t.update(id=new_id(), segments=[], name=name, is_default_name=not name, flag=flag, attribute=0)
        return t

    def pick_track(self, ttype: str, start: int, dur: int, track_index: int | str | None) -> dict[str, Any]:
        if track_index == "new":
            t = self._new_track(ttype)
            self.tracks.append(t)
            return t
        if track_index is not None:
            idx = int(track_index)
            if idx == 0 and len(self.tracks) == 0:
                t = self._new_track(ttype)
                self.tracks.append(t)
                return t
            if not 0 <= idx < len(self.tracks):
                raise WriteError(f"track_index must be 0..{len(self.tracks) - 1} (or omit it to auto-pick, or 'new').")
            t = self.tracks[idx]
            if t["type"] != ttype:
                raise WriteError(f"Track {idx} is a '{t['type']}' track; this needs a '{ttype}' track.")
            if not self._free(t, start, dur):
                raise WriteError(f"Track {idx} already has a clip in that time range. Pick another track or omit track_index.")
            return t
        # CapCut stacks tracks in list order (later = drawn on top). A text / sticker / shape must land above
        # every picture already showing at that time, or a video overlay can hide it (seen in CapCut 9.8: a
        # ring put on a free sticker track below a full-width B-roll track was invisible).
        floor = -1
        if ttype in ("sticker", "text"):
            for i, t in enumerate(self.tracks):
                if t["type"] in ("video", "sticker", "text") and not self._free(t, start, dur):
                    floor = i
        for i, t in enumerate(self.tracks):
            if t["type"] == ttype and i > floor and self._free(t, start, dur):
                return t
        t = self._new_track(ttype)
        self.tracks.append(t)
        return t

    def _render_layer(self, track: dict[str, Any]) -> int:
        same = [t for t in self.tracks if t["type"] == track["type"]]
        return same.index(track)

    # -- adding objects
    def _clone_refs(self, tpl: dict[str, Any], duration: int) -> list[str]:
        ids = []
        for r in tpl["refs"]:
            kind = r["kind"]
            if kind not in KEEP_REFS:
                continue
            m = copy.deepcopy(r["material"])
            m["id"] = new_id()
            if kind == "speeds":
                m["speed"] = 1.0
                m["curve_speed"] = None
            elif kind == "material_animations":
                m["animations"] = []
            elif kind == "loudnesses":
                m.update(enable=False, file_id="")
                if "time_range" in m:
                    m["time_range"] = {"start": 0, "duration": duration}
            elif kind == "canvases":
                m.update(type="canvas_color", color="", image="", blur=0.0)
            self.materials.setdefault(kind, []).append(m)
            ids.append(m["id"])
        return ids

    def _segment(self, tpl: dict[str, Any], material_id: str, start: int, dur: int,
                 source_start: int | None, refs: list[str]) -> dict[str, Any]:
        s = copy.deepcopy(tpl["segment"])
        s.update(
            id=new_id(), material_id=material_id, extra_material_refs=refs,
            target_timerange={"start": start, "duration": dur},
            speed=1.0, keyframe_refs=[], common_keyframes=[], group_id="", raw_segment_id="",
            segment_color_tag="",
        )
        if source_start is not None:
            s["source_timerange"] = {"start": source_start, "duration": dur}
        return s

    def add_media(self, path: str, start_s: float, duration_s: float | None, source_start_s: float,
                  track_index: int | None, volume: float, scale: float, x: float, y: float,
                  scale_x: float | None = None, scale_y: float | None = None) -> dict[str, Any]:
        info = probe(path)
        if info["kind"] == "audio":
            raise WriteError(f"{Path(path).name} is audio-only; use capcut_add_audio.")
        src_start = int(round(source_start_s * US))
        if info["kind"] == "photo":
            dur = int(round((duration_s or 3.0) * US))
        else:
            avail = info["duration_us"] - src_start
            if avail <= 0:
                raise WriteError(f"source_start_s is past the end of {Path(path).name} ({info['duration_us'] / US:.2f}s).")
            dur = min(int(round(duration_s * US)), avail) if duration_s else avail
        start = int(round(start_s * US))
        tpl = _tpl(info["kind"])
        m = copy.deepcopy(tpl["material"])
        m.update(
            id=new_id(), type=info["kind"], path=info["path"], material_name=Path(path).name,
            duration=info["duration_us"], width=info["width"], height=info["height"],
            has_audio=info["has_audio"], local_material_id=str(uuid.uuid4()), category_name="local",
            media_path="", extra_type_option=0,
        )
        self.materials["videos"].append(m)
        track = self.pick_track("video", start, dur, track_index)
        seg = self._segment(tpl, m["id"], start, dur, src_start if info["kind"] == "video" else 0,
                            self._clone_refs(tpl, dur))
        seg["volume"] = volume
        seg["last_nonzero_volume"] = volume or 1.0
        seg["clip"]["transform"] = {"x": x, "y": y}
        set_scale(seg, scale, scale_x, scale_y)
        layer = self._render_layer(track)
        seg["track_render_index"] = layer
        seg["render_index"] = 0 if layer == 0 else 11000 + layer
        track["segments"].append(seg)
        track["segments"].sort(key=lambda s: s["target_timerange"]["start"])
        return {"kind": info["kind"], "track": self.tracks.index(track), "start_s": start / US,
                "duration_s": dur / US, "segment_id": seg["id"]}

    def add_audio(self, path: str, start_s: float, duration_s: float | None, source_start_s: float,
                  track_index: int | None, volume: float) -> dict[str, Any]:
        info = probe(path)
        if not info["has_audio"]:
            raise WriteError(f"{Path(path).name} has no audio stream.")
        src_start = int(round(source_start_s * US))
        avail = info["duration_us"] - src_start
        if avail <= 0:
            raise WriteError(f"source_start_s is past the end of {Path(path).name} ({info['duration_us'] / US:.2f}s).")
        dur = min(int(round(duration_s * US)), avail) if duration_s else avail
        start = int(round(start_s * US))
        tpl = _tpl("audio")
        m = copy.deepcopy(tpl["material"])
        m.update(id=new_id(), type="extract_music", name=Path(path).name, path=info["path"],
                 duration=info["duration_us"], local_material_id=str(uuid.uuid4()), category_name="local",
                 music_id="", wave_points=[])
        self.materials["audios"].append(m)
        track = self.pick_track("audio", start, dur, track_index)
        seg = self._segment(tpl, m["id"], start, dur, src_start, self._clone_refs(tpl, dur))
        seg["volume"] = volume
        seg["last_nonzero_volume"] = 1.0  # CapCut keeps 1.0 on audio segments whatever the volume
        seg["track_render_index"] = self._render_layer(track)
        track["segments"].append(seg)
        track["segments"].sort(key=lambda s: s["target_timerange"]["start"])
        return {"track": self.tracks.index(track), "start_s": start / US, "duration_s": dur / US,
                "segment_id": seg["id"]}

    def add_text(self, text: str, start_s: float, duration_s: float, track_index: int | None,
                 font: str | None, font_size: float, color: str, stroke_color: str | None,
                 stroke_width: float, x: float, y: float, scale: float, align: str,
                 scale_x: float | None = None, scale_y: float | None = None) -> dict[str, Any]:
        if not text.strip():
            raise WriteError("text is empty.")
        font_path = resolve_font(font)
        start, dur = int(round(start_s * US)), int(round(duration_s * US))
        n = len(text.encode("utf-16-le")) // 2  # CapCut ranges count UTF-16 units
        style: dict[str, Any] = {
            "fill": {"content": {"solid": {"color": hex_to_rgb(color)}, "render_type": "solid"}},
            "range": [0, n],
            "size": font_size,
            "font": {"path": font_path, "id": ""},
        }
        if stroke_color and stroke_width > 0:
            style["strokes"] = [{"content": {"solid": {"color": hex_to_rgb(stroke_color)}, "render_type": "solid"},
                                 "width": stroke_width}]
        tpl = _tpl("text")
        m = copy.deepcopy(tpl["material"])
        m.update(
            id=new_id(), name=text, content=json.dumps({"styles": [style], "text": text}, ensure_ascii=False),
            text_color=color.lower(), font_size=font_size, font_path=font_path, font_title="none",
            font_name="", font_id="", font_resource_id="", text_preset_resource_id="",
            has_shadow=False, border_color=(stroke_color or "").lower(), border_width=stroke_width if stroke_color else 0.08,
            alignment={"left": 0, "center": 1, "right": 2}[align], recognize_type=0, base_content="",
        )
        _sync_text_flags(m, [style])
        self.materials["texts"].append(m)
        track = self.pick_track("text", start, dur, track_index)
        seg = self._segment(tpl, m["id"], start, dur, None, [])
        seg["source_timerange"] = None
        seg["clip"]["transform"] = {"x": x, "y": y}
        set_scale(seg, scale, scale_x, scale_y)
        layer = self._render_layer(track)
        seg["track_render_index"] = layer
        seg["render_index"] = 14000 + layer
        track["segments"].append(seg)
        track["segments"].sort(key=lambda s: s["target_timerange"]["start"])
        return {"track": self.tracks.index(track), "start_s": start / US, "duration_s": dur / US,
                "segment_id": seg["id"], "font": Path(font_path).stem}

    def name_track(self, index: int, name: str) -> dict[str, Any]:
        """Set a track's name (CapCut shows it in the track header; same fields as renaming it in CapCut)."""
        if not 0 <= index < len(self.tracks):
            raise WriteError(f"No track {index} (draft has {len(self.tracks)} tracks).")
        name = name.strip()
        others = [i for i, t in enumerate(self.tracks) if i != index and (t.get("name") or "").strip().lower() == name.lower()]
        if name and others:
            raise WriteError(f"Track {others[0]} is already named '{name}'; track names must be unique.")
        t = self.tracks[index]
        old = t.get("name") or ""
        t["name"] = name
        t["is_default_name"] = not name
        return {"track": index, "id": t.get("id"), "type": t.get("type"), "name": name or None, "was": old or None}

    def create_track(self, track_type: str, name: str = "", above: int | None = None,
                     below: int | None = None) -> dict[str, Any]:
        """Create a new track (optionally named and positioned above/below an existing track)."""
        if above is not None and below is not None:
            raise WriteError("Give at most one of 'above' or 'below'.")
        name = name.strip()
        if name:
            others = [i for i, t in enumerate(self.tracks)
                      if (t.get("name") or "").strip().lower() == name.lower()]
            if others:
                raise WriteError(f"Track {others[0]} is already named '{name}'; track names must be unique.")
        if above is not None:
            if not 0 <= above < len(self.tracks):
                raise WriteError(f"above must be 0..{len(self.tracks) - 1}.")
            pos = above + 1
        elif below is not None:
            if not 0 <= below < len(self.tracks):
                raise WriteError(f"below must be 0..{len(self.tracks) - 1}.")
            pos = below
        else:
            pos = len(self.tracks)
        main = next((i for i, t in enumerate(self.tracks) if t["type"] == "video"), None)
        if main is not None and pos <= main:
            raise WriteError("Cannot insert a track below the main video track (index 0).")
        t = self._new_track(track_type, name=name)
        self.tracks.insert(pos, t)
        if pos < len(self.tracks) - 1:
            import capcut_layers as clayers
            clayers.renumber(self)
        return {"track": pos, "track_index": pos, "id": t["id"], "type": track_type, "name": name or None}

    def set_track_state(self, index: int, muted: bool | None = None,
                        hidden: bool | None = None) -> dict[str, Any]:
        """Mute/unmute (bit 0) or hide/show (bit 1) a track in CapCut."""
        if not 0 <= index < len(self.tracks):
            raise WriteError(f"No track {index} (draft has {len(self.tracks)} tracks).")
        if muted is None and hidden is None:
            raise WriteError("Nothing to change: pass muted and/or hidden.")
        t = self.tracks[index]
        ttype = t["type"]
        if muted is not None and ttype not in ("video", "audio"):
            raise WriteError(f"muted only applies to video and audio tracks (track {index} is '{ttype}').")
        if hidden is not None and ttype == "audio":
            raise WriteError("hidden does not apply to audio tracks; use muted=True instead.")
        attr = int(t.get("attribute") or 0)
        if muted is not None:
            attr = (attr | 1) if muted else (attr & ~1)
        if hidden is not None:
            attr = (attr | 2) if hidden else (attr & ~2)
        t["attribute"] = attr
        return {"track": index, "track_index": index, "id": t.get("id"), "type": ttype,
                "name": t.get("name") or None, "muted": bool(attr & 1), "hidden": bool(attr & 2)}

    def find_segment(self, segment_id: str) -> tuple[dict[str, Any], dict[str, Any], int]:
        for t in self.tracks:
            for i, s in enumerate(t["segments"]):
                if s["id"] == segment_id:
                    return t, s, i
        raise WriteError(f"No segment with id {segment_id}. Use capcut_list_segments to get ids.")

    def add_keyframes(self, segment_id: str, keyframes: list[dict[str, Any]], easing: str,
                      replace: bool) -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        allowed = KF_BY_TRACK.get(track["type"])
        if not allowed:
            raise WriteError(f"Keyframes are not supported on '{track['type']}' tracks.")
        check_easing(easing)
        dur = seg["target_timerange"]["duration"]
        # CapCut times a clip's keyframes in SOURCE time: time_offset = source start + segment time * speed
        # (checked in CapCut 9.8 on trimmed 1x and 2x clips). Text/sticker/effect segments have no source
        # range, so their offsets are plain segment time.
        base, rate = self._kf_base_rate(seg)
        # collect (property -> {time_offset_us: value})
        want: dict[str, dict[int, float]] = {}
        arrive: dict[int, str] = {}  # easing of the move that ends at this time
        for kf in keyframes:
            if "time_s" not in kf:
                raise WriteError("Each keyframe needs time_s (seconds from the start of the segment).")
            t_us = int(round(float(kf["time_s"]) * US))
            if not 0 <= t_us <= dur:
                raise WriteError(f"time_s {kf['time_s']} is outside the segment (0..{dur / US:.3f}s).")
            keys = [k for k in kf if k not in ("time_s", "easing")]
            how = check_easing(kf.get("easing") or easing)
            if not keys:
                raise WriteError(f"Keyframe at {kf['time_s']}s sets nothing; give x, y, scale, rotation, alpha or volume.")
            for k in keys:
                if k not in allowed:
                    raise WriteError(f"'{k}' cannot be keyframed on a {track['type']} segment. Allowed: {', '.join(allowed)}.")
                prop = "KFTypeGlobalAlpha" if (k == "alpha" and track["type"] == "text") else KF_PROPS[k]
                when = base + int(round(t_us * rate))
                arrive[when] = how
                if k in ("scale_x", "scale_y"):
                    seg["uniform_scale"] = {"on": False, "value": 1.0}  # separate X/Y needs Uniform scale off
                    sx = (seg.get("clip") or {}).get("scale") or {}
                    if sx and "x" in sx and "y" not in sx:
                        sx["y"] = sx["x"]
                uniform = seg.get("uniform_scale") or {}
                if k == "scale" and uniform.get("on"):
                    uniform["value"] = 1.0  # drafts written before 22/12/2026 hold the scale here
                if k == "scale" and uniform.get("on") is False:
                    want.setdefault("KFTypeScaleY", {})[when] = float(kf[k])  # non-uniform clip: scale both axes
                want.setdefault(prop, {})[when] = float(kf[k])
        existing = {} if replace else {c["property_type"]: c for c in seg.get("common_keyframes") or []}
        if "KFTypePositionY" in want and flat_y(existing.get("KFTypePositionY")):
            del existing["KFTypePositionY"]  # real Y keyframes take the place of the flat companion
        for prop, points in want.items():
            curve = existing.get(prop) or {"id": new_id(), "material_id": "", "property_type": prop, "keyframe_list": []}
            old = curve["keyframe_list"]
            if len({k["time_offset"] for k in old} | set(points)) == 1 and base not in points:
                # a lone keyframe after 0 would just hold one value: start from the clip's current value
                points = {base: self._static_value(seg, prop), **points}
            curve["keyframe_list"] = eased_keyframes(old, points, arrive, easing, prop, rate)
            existing[prop] = curve
        seg["common_keyframes"] = list(existing.values())
        if track["type"] == "video":
            pair_x_with_y(seg, self._static_value(seg, "KFTypePositionY"))
        return {"segment_id": segment_id,
                "keyframed": {c["property_type"]: len(c["keyframe_list"]) for c in seg["common_keyframes"]}}

    def add_mask_keyframes(self, segment_id: str, keyframes: list[dict[str, Any]], easing: str,
                           replace: bool) -> dict[str, Any]:
        """Animate the clip's (or adjustment layer's) mask. Values use the same units as capcut_set_clip_mask."""
        track, seg, _ = self.find_segment(segment_id)
        check_easing(easing)
        if track["type"] == "effect":
            effect = next((m for m in self.materials.get("video_effects", [])
                           if m["id"] == seg["material_id"]), {})
            attached = effect.get("effect_mask") or []
            if len(attached) > 1:
                raise WriteError("This effect has several masks. Select a layer with a single mask.")
            mask = attached[0] if attached else None
        elif track["type"] in ("video", "adjust"):
            masks = {m["id"]: m for m in self.materials.get("common_mask", [])}
            mask = next((masks[r] for r in seg["extra_material_refs"] if r in masks), None)
        else:
            raise WriteError("Mask keyframes need a clip, adjustment layer or effect layer.")
        if mask is None:
            raise WriteError("That segment has no mask yet; add one with capcut_set_clip_mask first.")
        if mask.get("resource_type") in ("custom",):
            raise WriteError("Brush masks are drawn per frame and cannot be keyframed.")
        cfg = mask["config"]
        dur = seg["target_timerange"]["duration"]
        # clips: keyframes in SOURCE time (source start + t * speed); adjustment layers: plain segment time
        base, rate = self._kf_base_rate(seg)
        want: dict[str, dict[int, float]] = {}
        arrive: dict[int, str] = {}  # easing of the move that ends at this time
        for kf in keyframes:
            if "time_s" not in kf:
                raise WriteError("Each mask keyframe needs time_s (seconds from the start of the segment).")
            t_us = int(round(float(kf["time_s"]) * US))
            if not 0 <= t_us <= dur:
                raise WriteError(f"time_s {kf['time_s']} is outside the segment (0..{dur / US:.3f}s).")
            keys = [k for k in kf if k not in ("time_s", "easing")]
            how = check_easing(kf.get("easing") or easing)
            if not keys:
                raise WriteError(f"Mask keyframe at {kf['time_s']}s sets nothing; give x, y, width, height, "
                                 "rotation, feather or round_corner.")
            for k in keys:
                if k not in MASK_KF:
                    raise WriteError(f"Unknown mask keyframe value '{k}'. Use: {', '.join(MASK_KF)}.")
                prop, scale = MASK_KF[k]
                v = float(kf[k])
                if k in ("feather", "round_corner") and not 0 <= v <= 100:
                    raise WriteError(f"{k} must be 0..100.")
                when = base + int(round(t_us * rate))
                arrive[when] = how
                want.setdefault(prop, {})[when] = v / scale
        kept = [c for c in seg.get("common_keyframes") or []
                if not (replace and c["property_type"].startswith("KFTypeCommonMask"))]
        existing = {c["property_type"]: c for c in kept}
        static = {"KFTypeCommonMaskPositionX": cfg.get("centerX", 0.0), "KFTypeCommonMaskPositionY": cfg.get("centerY", 0.0),
                  "KFTypeCommonMaskSizeWidth": cfg.get("width", 0.5), "KFTypeCommonMaskSizeHeight": cfg.get("height", 0.5),
                  "KFTypeCommonMaskRotation": cfg.get("rotation", 0.0), "KFTypeCommonMaskFeather": cfg.get("feather", 0.0),
                  "KFTypeCommonMaskRoundCorner": cfg.get("roundCorner", 0.0)}
        for prop, points in want.items():
            curve = existing.get(prop) or {"id": new_id(), "material_id": mask.get("constant_material_id", ""),
                                           "property_type": prop, "keyframe_list": []}
            curve["material_id"] = mask.get("constant_material_id", "")
            old = curve["keyframe_list"]
            if len({k["time_offset"] for k in old} | set(points)) == 1 and base not in points:
                points = {base: float(static[prop]), **points}  # lone later keyframe: start from the current value
            curve["keyframe_list"] = eased_keyframes(old, points, arrive, easing, prop, rate)
            existing[prop] = curve
        seg["common_keyframes"] = list(existing.values())
        names = {v[0]: k for k, v in MASK_KF.items()}
        return {"segment_id": segment_id, "mask": mask.get("name"),
                "keyframed": {names[p]: len(c["keyframe_list"]) for p, c in existing.items() if p in names}}

    @staticmethod
    def _kf_base_rate(seg: dict[str, Any]) -> tuple[int, float]:
        """(source start in µs, speed) used to turn segment time into a keyframe time_offset.
        With a speed curve CapCut maps time non-linearly; the clip's average speed is an approximation."""
        src = seg.get("source_timerange")
        if not src:
            return 0, 1.0
        return int(src.get("start") or 0), float(seg.get("speed") or 1.0)

    @staticmethod
    def _static_value(seg: dict[str, Any], prop: str) -> float:
        clip = seg.get("clip") or {}
        return float({
            "KFTypePositionX": (clip.get("transform") or {}).get("x", 0.0),
            "KFTypePositionY": (clip.get("transform") or {}).get("y", 0.0),
            "KFTypeScaleX": (clip.get("scale") or {}).get("x", 1.0),
            "KFTypeScaleY": (clip.get("scale") or {}).get("y", 1.0),
            "KFTypeRotation": clip.get("rotation", 0.0),
            "KFTypeAlpha": clip.get("alpha", 1.0),
            "KFTypeGlobalAlpha": clip.get("alpha", 1.0),
            "KFTypeVolume": seg.get("volume", 1.0),
        }[prop])

    def add_transition(self, segment_id: str, name: str, duration_s: float | None) -> dict[str, Any]:
        track, seg, i = self.find_segment(segment_id)
        if track["type"] != "video":
            raise WriteError("Transitions only go between clips on a video track.")
        if i + 1 >= len(track["segments"]):
            raise WriteError("This is the last clip on its track; a transition goes on the clip BEFORE a cut.")
        nxt = track["segments"][i + 1]
        end = seg["target_timerange"]["start"] + seg["target_timerange"]["duration"]
        if nxt["target_timerange"]["start"] != end:
            raise WriteError("The next clip does not start exactly where this one ends; transitions need back-to-back clips.")
        tpl = find_transition(name)
        m = copy.deepcopy(tpl)
        m["id"] = new_id()
        m["request_id"] = ""
        if duration_s is not None:
            m["duration"] = int(round(duration_s * US))
        limit = min(seg["target_timerange"]["duration"], nxt["target_timerange"]["duration"])
        if m["duration"] > limit:
            raise WriteError(f"Transition {m['duration'] / US:.2f}s is longer than the shorter clip ({limit / US:.2f}s).")
        # one transition per cut: drop any existing one on this clip
        old = {x["id"] for x in self.materials.get("transitions", [])}
        seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in old]
        self.materials.setdefault("transitions", []).append(m)
        seg["extra_material_refs"].append(m["id"])
        return {"segment_id": segment_id, "transition": m["name"], "duration_s": m["duration"] / US,
                "between_s": end / US}

    def remove_transition(self, segment_id: str) -> dict[str, Any]:
        _, seg, _ = self.find_segment(segment_id)
        old = {x["id"] for x in self.materials.get("transitions", [])}
        gone = [r for r in seg["extra_material_refs"] if r in old]
        if not gone:
            raise WriteError("That clip has no transition.")
        seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in old]
        self.materials["transitions"] = [x for x in self.materials["transitions"] if x["id"] not in gone]
        return {"segment_id": segment_id, "removed_transition": True}

    def add_effect(self, name: str, start_s: float, duration_s: float, params: dict[str, float] | None,
                   track_index: int | None) -> dict[str, Any]:
        if duration_s <= 0:
            raise WriteError("duration_s must be > 0.")
        m = copy.deepcopy(find_effect(name))
        m["id"] = new_id()
        m.update(enable_mask=True, effect_mask=[])
        for p in m.get("adjust_params") or []:  # start from CapCut defaults, not the source draft's tweaks
            if p.get("default_value") is not None:
                p["value"] = p["default_value"]
        if params:
            known = {p["name"].removeprefix("effects_adjust_"): p for p in m.get("adjust_params") or []}
            for k, v in params.items():
                key = k.removeprefix("effects_adjust_")
                if key not in known:
                    raise WriteError(f"Effect '{m['name']}' has no parameter '{k}'. It has: {', '.join(known) or 'none'}.")
                known[key]["value"] = float(v)
        start, dur = int(round(start_s * US)), int(round(duration_s * US))
        self.materials.setdefault("video_effects", []).append(m)
        track = self.pick_track("effect", start, dur, track_index)
        tpl = _tpl("effect")
        seg = self._segment(tpl, m["id"], start, dur, None, [])
        seg["source_timerange"] = None
        layer = self._render_layer(track)
        seg["track_render_index"] = layer
        seg["render_index"] = 11000 + layer
        track["segments"].append(seg)
        track["segments"].sort(key=lambda s: s["target_timerange"]["start"])
        return {"effect": m["name"], "track": self.tracks.index(track), "start_s": start / US,
                "duration_s": dur / US, "segment_id": seg["id"],
                "params": {p["name"].removeprefix("effects_adjust_"): p["value"] for p in m.get("adjust_params") or []}}

    def set_text_animation(self, segment_id: str, anims: dict[str, tuple], clear: bool,
                           word_timings: list[list[float]] | None = None) -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] != "text":
            raise WriteError("Text animations only apply to text segments.")
        if word_timings is not None and "caption" not in anims:
            raise WriteError("word_timings only goes with a caption animation (caption_name).")
        res = self._set_animation(seg, anims, clear, "text_animations", "loop")
        if "caption" in anims:
            m = next(x for x in self.materials["texts"] if x["id"] == seg["material_id"])
            text = json.loads(m["content"]).get("text", "")
            m["words"] = words_timing(text, seg["target_timerange"]["duration"], word_timings)
            m["current_words"] = {"start_time": [], "end_time": [], "text": []}
            w = m["words"]
            res["words"] = [{"word": t, "start_s": a / 1000, "end_s": b / 1000}
                            for t, a, b in zip(w["text"], w["start_time"], w["end_time"]) if not t.isspace()]
            res["word_timing"] = "given" if word_timings is not None else "auto (by word length)"
        return res

    @staticmethod
    def _effect_fill(folder: Path) -> dict[str, Any]:
        """The fill CapCut copies from a text effect's effectStyle.json into each text style (seen in drafts:
        texture keys range / scale / path, plus blend and alpha when not default; solid colour; render_type)."""
        try:
            fc = json.loads((folder / "effectStyle.json").read_text(encoding="utf-8"))["fill"]["content"]
        except (OSError, ValueError, KeyError) as e:
            raise WriteError(f"Text effect files at {folder} are missing or unreadable ({e}).")
        rt = fc.get("render_type", "solid")
        out: dict[str, Any] = {}
        if rt == "texture":
            tx = fc.get("texture") or {}
            t: dict[str, Any] = {"range": tx.get("range", 1)}
            if tx.get("blend", "no") != "no":
                t["blend"] = tx["blend"]
            t["scale"] = tx.get("scale", 1.0)
            if tx.get("alpha", 1.0) != 1.0:
                t["alpha"] = tx["alpha"]
            t["path"] = str(folder / tx.get("path", ""))
            out["texture"] = t
        elif rt == "gradient" and fc.get("gradient"):
            out["gradient"] = fc["gradient"]
        if (fc.get("solid") or {}).get("color") is not None:
            out["solid"] = {"color": fc["solid"]["color"]}
        out["render_type"] = rt
        return {"content": out}

    def text_box(self, m: dict[str, Any]) -> tuple[float, float]:
        """Size in canvas px of CapCut's text box (the frame its align buttons snap), unscaled."""
        mt = self.text_metrics(m)
        return mt["box_w"], mt["box_h"]

    def text_metrics(self, m: dict[str, Any]) -> dict[str, float]:
        """CapCut's text box and the visible letters' width, in canvas px, before the segment's scale.

        Fitted on CapCut 9.8 (20/11/2026). On a 1080-wide canvas (9:16, 1:1, 4:5):
          box width  = sum(6.242 x size x advance_em / typo_height_em) + 2.551 x size
                       + 6.19 x size x letter_spacing per gap between letters,
          box height = 8.75 x size for the first line + 6.27 x size x (1 + line_spacing) per extra line,
        with typo_height_em = (OS/2 sTypoAscender - sTypoDescender) / unitsPerEm (error < 1 px; Gilmer Bold /
        Heavy, Arial, size 4..20, Vietnamese diacritics). Everything scales with canvas width / 1080: CapCut draws the
        same font size 1.78x larger on 1920x1080 and 3.56x larger on 3840x2160 (measured on rendered frames;
        the old model had no such factor, so 16:9 projects came out ~1.7x too big / mis-aligned)."""
        content = json.loads(m["content"])
        text = content.get("text", "")
        styles = [s for s in content.get("styles", []) if isinstance(s, dict)] or [{"range": [0, _u16(text)]}]
        if m.get("typesetting") == 1:
            raise WriteError("Vertical text box size is not calibrated (horizontal text only).")
        cv = self.data.get("canvas_config") or {}
        f = float(cv.get("width") or 1080) / 1080.0
        def_size = float(m.get("font_size") or 12)
        ls = float(m.get("letter_spacing") or 0.0)
        lines: list[dict[str, Any]] = [{"w": 0.0, "s": 0.0, "n": 0, "first": None, "last": None}]
        pos = 0
        for ch in text:
            n = _u16(ch)
            st = next((x for x in styles if x.get("range", [0, 0])[0] <= pos < x.get("range", [0, 0])[1]), styles[-1])
            pos += n
            size = float(st.get("size") or def_size)
            if ch == "\n":
                lines.append({"w": 0.0, "s": 0.0, "n": 0, "first": None, "last": None})
                continue
            font = (st.get("font") or {}).get("path") or m.get("font_path") or ""
            adv, typo = _glyph_metrics(font, ch)
            ln = lines[-1]
            if ln["n"]:
                ln["w"] += 6.19 * size * ls
            ln["w"] += 6.242 * size * adv / typo
            ln["s"] = max(ln["s"], size)
            ln["n"] += 1
            sb = _side_bearings(font, ch)
            em = 6.242 * size / typo
            if ln["first"] is None:
                ln["first"] = sb[0] * em
            ln["last"] = sb[1] * em
        box_w = max(ln["w"] + 2.551 * (ln["s"] or def_size) for ln in lines)
        ink_w = max((ln["w"] - (ln["first"] or 0) - (ln["last"] or 0)) for ln in lines)
        sp = float(m.get("line_spacing") or 0.0)
        sizes = [ln["s"] or def_size for ln in lines]
        box_h = 8.75 * sizes[0] + sum(6.27 * sz * (1 + sp) for sz in sizes[1:])
        return {"box_w": box_w * f, "box_h": box_h * f, "ink_w": max(0.0, ink_w) * f, "canvas_factor": f}

    def measure_text(self, segment_id: str) -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] != "text":
            raise WriteError(f"{segment_id} is not a text segment.")
        m = next(x for x in self.materials["texts"] if x["id"] == seg["material_id"])
        cv = self.data.get("canvas_config") or {}
        W, H = float(cv.get("width") or 1080), float(cv.get("height") or 1920)
        mt = self.text_metrics(m)
        clip = seg["clip"]
        sx, sy = abs(clip["scale"]["x"]), abs(clip["scale"]["y"])
        t = clip["transform"]
        cx, cy = W / 2 + t["x"] * W / 2, H / 2 - t["y"] * H / 2  # from the top-left corner, y down
        bw, bh, iw = mt["box_w"] * sx, mt["box_h"] * sy, mt["ink_w"] * sx
        content = json.loads(m["content"])
        out = {"segment_id": segment_id, "text": content.get("text"),
               "start_s": seg["target_timerange"]["start"] / US,
               "font_size": m.get("font_size"), "scale": [sx, sy],
               "box_px": [round(bw, 1), round(bh, 1)],
               "box_rect": {"left": round(cx - bw / 2, 1), "top": round(cy - bh / 2, 1),
                            "right": round(cx + bw / 2, 1), "bottom": round(cy + bh / 2, 1)},
               "text_width_px": round(iw, 1),
               "text_left_right": [round(cx - iw / 2, 1), round(cx + iw / 2, 1)],
               "center_px": [round(cx, 1), round(cy, 1)], "canvas": [int(W), int(H)]}
        notes = []
        if abs(float(clip.get("rotation") or 0)) > 0.01:
            notes.append("rotated: the rects ignore rotation")
        if (m.get("text_curve") or {}).get("enable"):
            notes.append("curved text: width is for the straight line")
        if seg.get("common_keyframes"):
            notes.append("has keyframes: position/scale shown are the static values")
        if notes:
            out["note"] = "; ".join(notes)
        return out

    def align_text(self, segment_id: str, horizontal: str | None, vertical: str | None,
                   margin: float) -> dict[str, Any]:
        """CapCut's Transform align buttons: snap the text box to a canvas edge or centre."""
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] != "text":
            raise WriteError("Align works on text segments.")
        m = next(x for x in self.materials["texts"] if x["id"] == seg["material_id"])
        cv = self.data.get("canvas_config") or {}
        W, H = float(cv.get("width") or 1080), float(cv.get("height") or 1920)
        clip = seg["clip"]
        if abs(float(clip.get("rotation") or 0)) > 0.01:
            raise WriteError("The text is rotated; align only handles unrotated text.")
        w, h = self.text_box(m)
        sx, sy = abs(clip["scale"]["x"]), abs(clip["scale"]["y"])
        bw, bh = w * sx, h * sy
        t = clip["transform"]
        if horizontal is not None:
            cx = {"left": -W / 2 + bw / 2 + margin, "center": 0.0, "right": W / 2 - bw / 2 - margin}.get(horizontal)
            if cx is None:
                raise WriteError("horizontal must be left, center or right.")
            t["x"] = cx / (W / 2)
        if vertical is not None:
            cy = {"top": H / 2 - bh / 2 - margin, "center": 0.0, "bottom": -H / 2 + bh / 2 + margin}.get(vertical)
            if cy is None:
                raise WriteError("vertical must be top, center or bottom.")
            t["y"] = cy / (H / 2)
        if seg.get("common_keyframes"):
            note = "This text has keyframes; position keyframes (if any) still override the static position."
        else:
            note = None
        out = {"segment_id": segment_id, "x": round(t["x"], 4), "y": round(t["y"], 4),
               "box_px": [round(bw), round(bh)], "capcut_position": [round(t["x"] * W), round(t["y"] * H)]}
        if note:
            out["note"] = note
        return out

    def set_text_effect(self, segment_id: str, effect: dict[str, Any] | None) -> dict[str, Any]:
        """Text > Effects (word art). effect = catalog entry {resource_id, name, path, category_id, category_name};
        None removes it. CapCut lists the effect material twice in materials.effects and in the segment's
        extra_material_refs (both in old drafts and in a fresh one made 20/11/2026); this copies that."""
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] != "text":
            raise WriteError("Text effects only apply to text segments.")
        m = next(x for x in self.materials["texts"] if x["id"] == seg["material_id"])
        effs = self.materials.setdefault("effects", [])
        te_ids = {e["id"] for e in effs if e.get("type") == "text_effect"}
        old = [r for r in seg["extra_material_refs"] if r in te_ids]
        seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in te_ids]
        still = {r for t in self.tracks for x in t["segments"] for r in x.get("extra_material_refs", [])}
        self.materials["effects"] = effs = [e for e in effs if not (e["id"] in old and e["id"] not in still)]
        content = json.loads(m["content"])
        styles = content.get("styles") or []
        if effect is None:
            if not old:
                raise WriteError("That text has no text effect.")
            rgb = hex_to_rgb(m.get("text_color") or "#ffffff")
            for st in styles:
                st.pop("effectStyle", None)
                st["fill"] = {"content": {"solid": {"color": rgb}, "render_type": "solid"}}
            m["content"] = json.dumps(content, ensure_ascii=False)
            _sync_text_flags(m, styles)
            return {"segment_id": segment_id, "removed_text_effect": True}
        folder = Path(effect["path"])
        fill = self._effect_fill(folder)
        for st in styles:
            st["fill"] = copy.deepcopy(fill)
            st.pop("strokes", None)
            st.pop("shadows", None)
            st["effectStyle"] = {"path": str(folder), "id": effect["resource_id"]}
        content["styles"] = [{k: st[k] for k in ("fill", "range", "effectStyle", "size", "font") if k in st}
                             | {k: v for k, v in st.items() if k not in ("fill", "range", "effectStyle", "size", "font")}
                             for st in styles]
        m["content"] = json.dumps(content, ensure_ascii=False)
        m["use_effect_default_color"] = False
        _sync_text_flags(m, content["styles"])
        mat = copy.deepcopy(_tpl("text_effect")["material"])
        mat.update(id=new_id(), effect_id=effect["resource_id"], resource_id=effect["resource_id"],
                   name=effect["name"], path=str(folder), category_id=str(effect.get("category_id", "")),
                   category_name=effect.get("category_name", ""), request_id="", value=1.0)
        effs.extend([mat, copy.deepcopy(mat)])
        seg["extra_material_refs"] += [mat["id"], mat["id"]]
        return {"segment_id": segment_id, "text_effect": effect["name"], "id": effect["resource_id"]}

    def set_clip_animation(self, segment_id: str, anims: dict[str, tuple[str, float | None]],
                           clear: bool) -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] != "video":
            raise WriteError("Clip animations only apply to video/image clips on video tracks.")
        return self._set_animation(seg, anims, clear, "clip_animations", "group")

    def set_sticker_animation(self, segment_id: str, anims: dict[str, tuple[str, float | None]],
                              clear: bool) -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] != "sticker":
            raise WriteError("Sticker animations only apply to sticker segments.")
        return self._set_animation(seg, anims, clear, "sticker_animations", "loop")

    def set_clip_color(self, segment_id: str, adjust: dict[str, float], reset: bool) -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] not in ("video", "adjust"):
            raise WriteError("Colour adjustments go on a video/image clip on a video track.")
        tpls = _tpl("adjust")
        wanted: dict[str, float] = {}
        for k, v in adjust.items():
            typ = COLOR_ALIASES.get(k.lower(), k.lower())
            if typ not in tpls:
                raise WriteError(f"Unknown adjustment '{k}'. Use: {', '.join(sorted(COLOR_ALIASES))}.")
            v = float(v)
            if not -100 <= v <= 100:
                raise WriteError(f"{k} must be between -100 and 100 (CapCut slider units; most sliders run -50..50).")
            wanted[typ] = v
        effects = self.materials.setdefault("effects", [])
        by_id = {m["id"]: m for m in effects}
        mine = {by_id[r]["type"]: by_id[r] for r in seg["extra_material_refs"] if r in by_id and by_id[r]["type"] in tpls}
        if reset:
            drop = {m["id"] for m in mine.values()}
            seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in drop]
            self.materials["effects"] = [m for m in effects if m["id"] not in drop]
            effects = self.materials["effects"]
            mine = {}
        for typ, v in wanted.items():
            m = mine.get(typ)
            if m is None:
                m = copy.deepcopy(tpls[typ])
                m["id"] = new_id()
                effects.append(m)
                seg["extra_material_refs"].append(m["id"])
                mine[typ] = m
            m["value"] = v / COLOR_SCALE
        return {"segment_id": segment_id,
                "color": {COLOR_NAMES.get(t, t): round(m["value"] * COLOR_SCALE, 2) for t, m in mine.items()}}

    def add_filter(self, name: str, start_s: float, duration_s: float, intensity: float,
                   track_index: int | None) -> dict[str, Any]:
        if duration_s <= 0:
            raise WriteError("duration_s must be > 0.")
        if not 0 <= intensity <= 1:
            raise WriteError("intensity must be 0..1.")
        m = copy.deepcopy(find_filter(name))
        m.update(id=new_id(), value=float(intensity), request_id="", sub_type="manual_stretch")
        start, dur = int(round(start_s * US)), int(round(duration_s * US))
        self.materials.setdefault("effects", []).append(m)
        track = self.pick_track("filter", start, dur, track_index)
        tpl = _tpl("filter")
        seg = self._segment(tpl, m["id"], start, dur, None, [])
        seg["source_timerange"] = None
        layer = self._render_layer(track)
        seg["track_render_index"] = layer
        seg["render_index"] = 10000 + layer
        track["segments"].append(seg)
        track["segments"].sort(key=lambda s: s["target_timerange"]["start"])
        return {"filter": m["name"], "intensity": intensity, "track": self.tracks.index(track),
                "start_s": start / US, "duration_s": dur / US, "segment_id": seg["id"]}

    def set_clip_mask(self, segment_id: str, shape: str | None, x: float, y: float, width: float | None,
                      height: float | None, rotation: float, feather: float, round_corner: float,
                      invert: bool, text: str | None = None, font: str | None = None, font_size: float = 40.0,
                      bold: bool = True, underline: bool = False, points: list[list[float]] | None = None,
                      smooth: bool = False, brush_image: str | None = None,
                      track_prompt: dict[str, Any] | None = None) -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        effect = None
        if track["type"] == "effect":
            effect = next((m for m in self.materials.get("video_effects", [])
                           if m["id"] == seg["material_id"]), None)
            if effect is None:
                raise WriteError("This layer has no video effect material.")
            if shape and shape.strip().lower() == "brush":
                raise WriteError("Brush tracking needs a source video clip.")
            old = effect.get("effect_mask") or []
        elif track["type"] in ("video", "adjust"):
            mats = self.materials.setdefault("common_mask", [])
            ids = {m["id"] for m in mats}
            old = [r for r in seg["extra_material_refs"] if r in ids]
            seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in ids]
            self.materials["common_mask"] = mats = [m for m in mats if m["id"] not in old]
        else:
            raise WriteError("Masks go on video clips, adjustment layers or video effect layers.")
        if old:  # keyframes of the old mask point at it; drop them with it
            seg["common_keyframes"] = [c for c in seg.get("common_keyframes") or []
                                       if not c["property_type"].startswith("KFTypeCommonMask")]
        if shape is None:
            if not old:
                raise WriteError("That clip has no mask.")
            if effect is not None:
                effect.update(enable_mask=True, effect_mask=[])
            return {"segment_id": segment_id, "removed_mask": True}
        tpls = _tpl("masks")
        key = next((k for k in tpls if k.lower() == shape.strip().lower()), None)
        if key is None:
            raise WriteError(f"Unknown mask '{shape}'. Available: {', '.join(sorted(tpls))}.")
        if not (0 <= feather <= 100 and 0 <= round_corner <= 100):
            raise WriteError("feather and round_corner are 0..100.")
        m = copy.deepcopy(tpls[key])
        m.update(id=new_id(), constant_material_id=new_id())
        if track["type"] == "adjust":
            if key in ("Brush", "Stars", "Heart"):
                raise WriteError(f"{key} masks are not available on adjustment layers in CapCut "
                                 "(use Rectangle, Circle, Split, Filmstrip, Text or Pen).")
            m["category"] = "adjust"
        cfg = m["config"]
        cfg.update(centerX=float(x), centerY=float(y), rotation=float(rotation), feather=feather / 100,
                   roundCorner=round_corner / 100, invert=bool(invert), expansion=0.0)
        if width is not None:
            cfg["width"] = float(width)
        if height is not None:
            cfg["height"] = float(height)
        extra: dict[str, Any] = {}
        if key == "Text":
            if not text or not text.strip():
                raise WriteError("A Text mask needs text=...")
            tc = m["text_config"]
            tc.update(content=text, font_size=float(font_size), bold_width=1.0 if bold else 0.0,
                      has_underline=bool(underline))
            if font:
                fp = resolve_font(font)
                tc.update(font_path=fp, font_name=Path(fp).stem, font_resource_id="")
            extra = {"text": text, "font": tc["font_name"], "font_size": tc["font_size"]}
        elif key == "Pen":
            if not points or len(points) < 3:
                raise WriteError("A Pen mask needs points=[[x, y], ...] with at least 3 points (-1..1, y up).")
            m["contour_path"].update(closure=True, constant_material_id=m["constant_material_id"],
                                     coutour_path=pen_path(points, smooth))
            cfg.update(width=1.0, height=1.0, centerX=0.0, centerY=0.0, aspectRatio=1.0)
            extra = {"points": len(points), "smooth": smooth}
        elif key == "Brush":
            folder_id = new_id()
            info = write_brush_frames(self.folder, folder_id, seg, self._material_of(seg), brush_image, track_prompt)
            m.update(loader_work_space=f"{DRAFT_PLACEHOLDER}/adjust_mask/{folder_id}", track_segment=seg["id"])
            extra = info
        if effect is not None:
            m["category"] = "effect"
            effect.update(enable_mask=True, effect_mask=[m])
        else:
            mats.append(m)
            seg["extra_material_refs"].append(m["id"])
        return {"segment_id": segment_id, "mask": key, **extra, "config": {k: cfg[k] for k in
                ("centerX", "centerY", "width", "height", "rotation", "feather", "roundCorner", "invert")}}

    def set_clip_color_wheels(self, segment_id: str, wheels: dict[str, dict[str, float]], intensity: float | None,
                              reset: bool, mode: str = "log") -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] not in ("video", "adjust"):
            raise WriteError("Colour wheels go on a video/image clip on a video track.")
        if mode not in WHEEL_MODES:
            raise WriteError("mode must be 'log' or 'primary'.")
        kind, names, aliases = WHEEL_MODES[mode]
        # one wheel mode per clip, as in CapCut: drop the other mode's wheels
        other = "primary_color_wheels" if kind == "log_color_wheels" else "log_color_wheels"
        other_ids = {x["id"] for x in self.materials.get(other, [])}
        if any(r in other_ids for r in seg["extra_material_refs"]):
            seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in other_ids]
            self.materials[other] = [x for x in self.materials[other] if x["id"] in
                                     {r for t in self.tracks for sg in t["segments"] for r in sg["extra_material_refs"]}]
        mats = self.materials.setdefault(kind, [])
        m = next((x for x in mats if x["id"] in seg["extra_material_refs"]), None)
        if m is None:
            m = copy.deepcopy(_tpl("color_tools")[kind])
            m["id"] = new_id()
            mats.append(m)
            seg["extra_material_refs"].append(m["id"])
        if reset:
            for w in names:
                m[w] = {c: 0.0 for c in WHEEL_KEYS}
            m["intensity"] = 1.0
        for name, vals in wheels.items():
            w = aliases.get(name.lower(), name.lower())
            if w not in names:
                raise WriteError(f"In {mode} mode the wheels are {', '.join(names)} "
                                 f"(also accepted: {', '.join(sorted(aliases))}).")
            for k, v in vals.items():
                if k not in WHEEL_KEYS:
                    raise WriteError(f"Wheel values are {', '.join(WHEEL_KEYS)}.")
                v = float(v)
                if not -1 <= v <= 1:
                    raise WriteError(f"{w}.{k} must be -1..1 (CapCut shows two decimals, e.g. 0.06).")
                m[w][k] = v
        if intensity is not None:
            if not 0 <= intensity <= 100:
                raise WriteError("intensity is 0..100.")
            m["intensity"] = intensity / 100
        return {"segment_id": segment_id, "mode": mode, "intensity": round(m["intensity"] * 100),
                "wheels": {w: {k: round(v, 3) for k, v in m[w].items() if v} for w in names if any(m[w].values())}}

    def _material_of(self, seg: dict[str, Any]) -> dict[str, Any]:
        return next(m for m in self.materials.get("videos", []) if m["id"] == seg["material_id"])

    def set_clip_builtin_filter(self, segment_id: str, name: str | None, intensity: float) -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] != "video":
            raise WriteError("A filter goes on a video/image clip on a video track (or use capcut_add_filter for a filter track).")
        if not 0 <= intensity <= 1:
            raise WriteError("intensity must be 0..1.")
        effects = self.materials.setdefault("effects", [])
        mine = {m["id"] for m in effects if m.get("type") == "filter"} & set(seg["extra_material_refs"])
        seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in mine]
        self.materials["effects"] = effects = [m for m in effects if m["id"] not in mine]
        if name is None:
            if not mine:
                raise WriteError("That clip has no built-in filter.")
            return {"segment_id": segment_id, "removed_filter": True}
        m = copy.deepcopy(find_filter(name))
        m.update(id=new_id(), value=float(intensity), request_id="", sub_type="none")
        effects.append(m)
        # CapCut puts the clip filter right after speed + placeholder refs
        refs = seg["extra_material_refs"]
        refs.insert(min(2, len(refs)), m["id"])
        return {"segment_id": segment_id, "filter": m["name"], "intensity": intensity}

    def _video_seg(self, segment_id: str, what: str) -> tuple[dict[str, Any], dict[str, Any]]:
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] != "video":
            raise WriteError(f"{what} goes on a video/image clip on a video track.")
        mat = self._material_of(seg)
        users = [s for t in self.tracks for s in t["segments"] if s["material_id"] == mat["id"]]
        if len(users) > 1:  # matting/enhance live on the shared media material; give this clip its own copy
            mat = copy.deepcopy(mat)
            mat["id"] = new_id()
            self.materials["videos"].append(mat)
            seg["material_id"] = mat["id"]
        return seg, mat

    def set_clip_remove_bg(self, segment_id: str, enable: bool) -> dict[str, Any]:
        seg, mat = self._video_seg(segment_id, "Background removal")
        tools = _tpl("color_tools")
        if not enable:
            mat["matting"] = copy.deepcopy(tools["matting_off"])
            return {"segment_id": segment_id, "remove_bg": False}
        m = copy.deepcopy(tools["matting_on"])
        key = hashlib.md5(mat["path"].encode()).hexdigest()  # CapCut names the result folder md5(media path)
        m.update(flag=3, path=f"{DRAFT_PLACEHOLDER}/matting/{key}", custom_matting_id=new_id(), strokes=[],
                 interactiveTime=[], has_use_quick_brush=False, has_use_quick_eraser=False)
        mat["matting"] = m
        return {"segment_id": segment_id, "remove_bg": True,
                "note": "CapCut computes the cut-out when the project is opened (Pro feature)."}

    def _set_video_algorithm(self, seg: dict[str, Any], mat: dict[str, Any], alg_type: str, field: str,
                             value: dict[str, Any] | None) -> None:
        """Add/remove one algorithm (QualityEnhance, NoiseReduction…) in the material's video_algorithm,
        keeping the others, the way CapCut combines them."""
        tools = _tpl("color_tools")
        alg = mat.get("video_algorithm") or copy.deepcopy(tools["video_algorithm_off"])
        algos = [a for a in alg.get("algorithms") or [] if a.get("type") != alg_type]
        if value is not None:
            entry = copy.deepcopy(tools["video_algorithm_enhance"]["algorithms"][0])
            entry["type"] = alg_type
            algos.append(entry)
        alg["algorithms"] = algos
        alg[field] = value
        if algos:
            start, end = _src_range(seg)
            alg["time_range"] = {"start": start, "duration": end - start}
            if not alg.get("path"):
                key = hashlib.md5(f"{mat['path']}#alg".encode()).hexdigest()
                alg["path"] = f"{DRAFT_PLACEHOLDER}/Resources/videoAlg/{key}_{start}_{end - start}.mp4"
        else:
            alg = copy.deepcopy(tools["video_algorithm_off"])
        mat["video_algorithm"] = alg

    def set_clip_enhance(self, segment_id: str, level: str | None) -> dict[str, Any]:
        seg, mat = self._video_seg(segment_id, "Quality enhancement")
        if mat.get("type") != "video":
            raise WriteError("Enhance quality works on video clips.")
        if level is None:
            self._set_video_algorithm(seg, mat, "QualityEnhance", "quality_enhance", None)
            return {"segment_id": segment_id, "enhance": False}
        levels = {"hd": 0, "uhd": 1, "ai hd": 3, "aihd": 3}  # all three checked in CapCut 9.8
        key_l = str(level).strip().lower()
        if key_l not in levels:
            raise WriteError("level must be 'HD', 'UHD' or 'AI HD' (or None to turn enhancement off).")
        lv = levels[key_l]
        self._set_video_algorithm(seg, mat, "QualityEnhance", "quality_enhance",
                                  {"level": lv, "from": "multi_track", "func_from": ""})
        return {"segment_id": segment_id, "enhance_level": {0: "HD", 1: "UHD", 3: "AI HD"}[lv],
                "note": "CapCut renders the enhanced video when the project is opened (Pro feature)."}

    def set_clip_noise_reduction(self, segment_id: str, level: str | None) -> dict[str, Any]:
        seg, mat = self._video_seg(segment_id, "Noise reduction")
        if mat.get("type") != "video":
            raise WriteError("Reduce image noise works on video clips.")
        if level is None:
            self._set_video_algorithm(seg, mat, "NoiseReduction", "noise_reduction", None)
            return {"segment_id": segment_id, "noise_reduction": False}
        levels = {"weak": 0, "strong": 1}  # both checked in CapCut 9.8
        key_l = str(level).strip().lower()
        if key_l not in levels:
            raise WriteError("level must be 'Weak' or 'Strong' (or None to turn it off).")
        self._set_video_algorithm(seg, mat, "NoiseReduction", "noise_reduction",
                                  {"level": levels[key_l], "generation": 0})
        return {"segment_id": segment_id, "noise_reduction": key_l.capitalize(),
                "note": "CapCut renders the denoised video when the project is opened (Pro feature)."}

    def set_clip_optical_flow(self, segment_id: str, fps: int | None) -> dict[str, Any]:
        seg, mat = self._video_seg(segment_id, "Optical flow")
        if mat.get("type") != "video":
            raise WriteError("Optical flow works on video clips.")
        if fps is None:
            self._set_video_algorithm(seg, mat, "SmartComplementFrame", "smart_complement_frame", None)
            return {"segment_id": segment_id, "optical_flow": False}
        if not 24 <= int(fps) <= 120:
            raise WriteError("fps must be a frame rate CapCut offers, e.g. 30 or 60.")
        self._set_video_algorithm(seg, mat, "SmartComplementFrame", "smart_complement_frame",
                                  {"fps": int(fps), "sub_type": 0})
        return {"segment_id": segment_id, "optical_flow_fps": int(fps),
                "note": "CapCut interpolates the frames when the project is opened (Pro feature)."}

    def set_clip_speed(self, segment_id: str, speed: float | None, smooth: str | None, ripple: bool,
                       change_pitch: bool = False, curve: str | list[list[float]] | None = None) -> dict[str, Any]:
        track, seg, idx = self.find_segment(segment_id)
        if track["type"] not in ("video", "audio"):
            raise WriteError("Speed applies to video and audio clips.")
        curve_obj = None
        if curve is not None:
            curve_obj, speed = speed_curve(curve)
        if speed is None or not 0.1 <= speed <= 100:
            raise WriteError("speed must be between 0.1 and 100 (CapCut's range), or give a curve.")
        mat = self._material_of(seg) if track["type"] == "video" else None
        if mat is not None and mat.get("type") == "photo":
            raise WriteError("Images have no speed; change the clip duration instead.")
        if smooth not in (None, "optical_flow", "frame_blending"):
            raise WriteError("smooth must be 'optical_flow', 'frame_blending' or None.")
        if smooth and track["type"] != "video":
            raise WriteError("Smooth slow-mo works on video clips only.")
        src = seg["source_timerange"]
        old_dur = seg["target_timerange"]["duration"]
        frame = US / float(self.data.get("fps") or 30)  # CapCut snaps clip lengths to whole frames
        new_dur = max(1, round(round(src["duration"] / speed / frame) * frame))
        delta = new_dur - old_dur
        seg["speed"] = float(speed)
        seg["is_tone_modify"] = bool(change_pitch)
        seg["target_timerange"]["duration"] = new_dur
        speeds = {m["id"]: m for m in self.materials.get("speeds", [])}
        for r in seg["extra_material_refs"]:
            if r in speeds:
                speeds[r].update(speed=float(speed), mode=1 if curve_obj else 0, curve_speed=curve_obj)
        # keyframes are stored in source time (see add_keyframes), so they already follow the
        # source frames when the speed changes: nothing to rescale here.
        moved = 0
        if ripple and delta:
            end_old = seg["target_timerange"]["start"] + old_dur
            for other in track["segments"]:
                if other is not seg and other["target_timerange"]["start"] >= end_old:
                    other["target_timerange"]["start"] += delta
                    moved += 1
        else:
            nxt = track["segments"][idx + 1] if idx + 1 < len(track["segments"]) else None
            if nxt and seg["target_timerange"]["start"] + new_dur > nxt["target_timerange"]["start"]:
                raise WriteError("The slower clip would overlap the next clip; use ripple=true to push later clips.")
        if mat is not None:
            seg2, mat = self._video_seg(segment_id, "Speed")
            self._set_video_algorithm(seg2, mat, "ComplementFrame", "complement_frame_config",
                                      {"mode": smooth} if smooth else None)
        return {"segment_id": segment_id, "speed": round(speed, 4), "curve": curve_obj["name"] if curve_obj else None,
                "duration_s": new_dur / US,
                "smooth": smooth or False, "change_pitch": bool(change_pitch), "later_clips_moved": moved}

    def set_clip_stabilize(self, segment_id: str, level: str | None) -> dict[str, Any]:
        seg, mat = self._video_seg(segment_id, "Stabilize")
        if mat.get("type") != "video":
            raise WriteError("Stabilize works on video clips.")
        levels = {"minimum cut": 1, "recommended": 2, "most stable": 3}  # all checked in CapCut 9.8
        if level is None:
            lv = 0
        else:
            key_l = str(level).strip().lower()
            if key_l not in levels:
                raise WriteError("level must be 'Recommended', 'Minimum cut' or 'Most stable' (or None to turn it off).")
            lv = levels[key_l]
        mat["stable"] = {"stable_level": lv, "matrix_path": "", "time_range": {"start": 0, "duration": 0}}
        return {"segment_id": segment_id, "stabilize": level if lv else False,
                "note": "CapCut analyses the shake when the project is opened (Pro feature)." if lv else ""}

    def set_clip_chroma_key(self, segment_id: str, color: str | None, intensity: float, shadow: float,
                            feather_edge: float, clean_edge: float) -> dict[str, Any]:
        seg, _ = self._video_seg(segment_id, "Chroma key")
        mats = self.materials.setdefault("chromas", [])
        ids = {m["id"] for m in mats}
        old = [r for r in seg["extra_material_refs"] if r in ids]
        seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in ids]
        self.materials["chromas"] = mats = [m for m in mats if m["id"] not in old]
        if color is None:
            if not old:
                raise WriteError("That clip has no chroma key.")
            return {"segment_id": segment_id, "removed_chroma_key": True}
        rgb = hex_to_rgb(color)  # validates #RRGGBB
        for name, v in (("intensity", intensity), ("shadow", shadow), ("feather_edge", feather_edge),
                        ("clean_edge", clean_edge)):
            if not 0 <= v <= 100:
                raise WriteError(f"{name} must be 0..100.")
        m = copy.deepcopy(_tpl("color_tools")["chroma"])
        m.update(id=new_id(), color="#" + "".join(f"{round(c * 255):02x}" for c in rgb) + "ff",
                 intensity_value=intensity / 100, shadow_value=shadow / 100, edge_smooth_value=feather_edge / 100,
                 spill_value=clean_edge / 100)
        mats.append(m)
        refs = seg["extra_material_refs"]
        refs.insert(min(2, len(refs)), m["id"])
        return {"segment_id": segment_id, "chroma_key": m["color"][:7], "intensity": intensity}

    def _fix_turned_size(self, mat: dict[str, Any]) -> None:
        """Drafts written before 22/12/2026 hold the coded size (3840x2160) of a clip filmed upright; CapCut
        stores the shown one (2160x3840). Correct it, so proportions are computed on the picture as seen."""
        path = _resolve_draft_path(self.folder, mat.get("path") or "")
        if mat.get("type") != "video" or not path or not Path(path).is_file():
            return
        try:
            info = probe(path)
        except WriteError:
            return
        if info["turned"] and (mat.get("width"), mat.get("height")) == (info["height"], info["width"]):
            mat["width"], mat["height"] = info["width"], info["height"]

    def set_clip_crop(
        self,
        segment_id: str,
        left: float = 0.0,
        top: float = 0.0,
        right: float = 1.0,
        bottom: float = 1.0,
        aspect_ratio: str | None = None,
        center_x: float = 0.5,
        center_y: float = 0.5,
        zoom: float = 1.0,
        rotation_deg: float | None = None,
    ) -> dict[str, Any]:
        """Crop as fractions of the source frame (0..1, from left/top), or by preset aspect_ratio + center + zoom,
        and optionally apply inscribed clip rotation. Stores corners on the media material (crop_ratio 'free')."""
        seg, mat = self._video_seg(segment_id, "Crop")
        self._fix_turned_size(mat)
        w, h = float(mat.get("width") or 0), float(mat.get("height") or 0)
        src_ar = (w / h) if (w > 0 and h > 0) else (16.0 / 9.0)

        ratio_label = "free"
        if aspect_ratio is not None and str(aspect_ratio).strip():
            rq = str(aspect_ratio).strip().lower()
            if rq != "free":
                if not 0.0 <= float(center_x) <= 1.0 or not 0.0 <= float(center_y) <= 1.0:
                    raise WriteError("center_x and center_y must be 0..1.")
                if float(zoom) < 1.0:
                    raise WriteError("zoom must be >= 1.0.")
                if rq == "original":
                    target_ar = src_ar
                elif ":" in rq:
                    num_s, den_s = rq.split(":", 1)
                    try:
                        num, den = float(num_s), float(den_s)
                    except ValueError as exc:
                        raise WriteError(f"Invalid aspect_ratio '{aspect_ratio}'.") from exc
                    if num <= 0 or den <= 0:
                        raise WriteError(f"Invalid aspect_ratio '{aspect_ratio}'.")
                    target_ar = num / den
                else:
                    raise WriteError("aspect_ratio must be 'free', 'original', or 'W:H' (e.g. '16:9', '9:16', '1:1').")
                if target_ar >= src_ar:
                    bw, bh = 1.0, src_ar / target_ar
                else:
                    bh, bw = 1.0, target_ar / src_ar
                bw /= float(zoom)
                bh /= float(zoom)
                left = max(0.0, min(1.0 - bw, float(center_x) - bw / 2.0))
                top = max(0.0, min(1.0 - bh, float(center_y) - bh / 2.0))
                right = left + bw
                bottom = top + bh
                ratio_label = aspect_ratio.strip()

        for name, v in (("left", left), ("top", top), ("right", right), ("bottom", bottom)):
            if not 0 <= v <= 1:
                raise WriteError(f"{name} must be 0..1 (fraction of the source width / height).")
        if right - left < 0.01 or bottom - top < 0.01:
            raise WriteError("Need left < right and top < bottom (keep at least 1% of the frame).")

        if rotation_deg is not None:
            rot = round(float(rotation_deg), 3)
            seg.setdefault("clip", {})["rotation"] = rot
            ang = abs(float(rotation_deg)) % 180.0
            rad = math.radians(min(ang, 180.0 - ang))
            if rad > 1e-4:
                bw = right - left
                bh = bottom - top
                box_ar = (bw * w) / (bh * h) if (w > 0 and h > 0) else (bw / bh)
                k = min(
                    1.0 / (math.cos(rad) + math.sin(rad) * max(box_ar, 1e-6)),
                    1.0 / (math.cos(rad) + math.sin(rad) / max(box_ar, 1e-6)),
                )
                cx = (left + right) / 2.0
                cy = (top + bottom) / 2.0
                hw = (bw * k) / 2.0
                hh = (bh * k) / 2.0
                left = max(0.0, cx - hw)
                right = min(1.0, cx + hw)
                top = max(0.0, cy - hh)
                bottom = min(1.0, cy + hh)

        left, top, right, bottom = (round(v, 6) for v in (left, top, right, bottom))
        mat["crop"] = {"upper_left_x": left, "upper_left_y": top, "upper_right_x": right, "upper_right_y": top,
                       "lower_left_x": left, "lower_left_y": bottom, "lower_right_x": right, "lower_right_y": bottom}
        mat["crop_ratio"], mat["crop_scale"] = "free", 1.0
        iw, ih = int(w), int(h)
        out: dict[str, Any] = {
            "segment_id": segment_id,
            "aspect_ratio": ratio_label,
            "crop": {"left": left, "top": top, "right": right, "bottom": bottom},
            "kept_px": [round((right - left) * iw), round((bottom - top) * ih)] if iw and ih else None,
            "reset": (left, top, right, bottom) == (0, 0, 1, 1),
        }
        if rotation_deg is not None:
            out["rotation_deg"] = seg["clip"]["rotation"]
        return out

    def freeze_frame(
        self,
        at_s: float,
        duration_s: float = 3.0,
        segment_id: str | None = None,
        mode: str = "insert",
        track_index: int | str | None = None,
    ) -> dict[str, Any]:
        """Create a native CapCut Freeze frame PNG from a video clip at timeline time at_s."""
        if duration_s <= 0:
            raise WriteError("duration_s must be > 0.")
        if mode not in ("insert", "overlay"):
            raise WriteError("mode must be 'insert' or 'overlay'.")
        frame = self._frame()
        dur_us = max(frame, int(round(round(duration_s * US / frame) * frame)))
        at_us = int(round(at_s * US))

        if segment_id:
            track, seg, _ = self.find_segment(segment_id)
        else:
            video_tracks = [t for t in self.tracks if t["type"] == "video"]
            if not video_tracks:
                raise WriteError("This draft has no video track.")
            track, seg = None, None
            for vt in video_tracks:
                for cand in vt["segments"]:
                    tr = cand["target_timerange"]
                    if tr["start"] - frame <= at_us <= tr["start"] + tr["duration"] + frame:
                        track, seg = vt, cand
                        break
                if seg is not None:
                    break
            if seg is None or track is None:
                raise WriteError(f"No video clip spans {at_s:.3f}s; pass segment_id explicitly.")

        if track["type"] != "video":
            raise WriteError("Freeze frame only applies to video tracks.")
        orig_mat = self._material_of(seg)
        if orig_mat.get("type") != "video":
            raise WriteError("Selected clip is not a video clip (already a still image or freeze).")
        src_path = Path(_resolve_draft_path(self.folder, orig_mat.get("path") or ""))
        if not src_path.is_file():
            raise WriteError(f"Source video file not found: {src_path}")

        tr = seg["target_timerange"]
        seg_start = int(tr["start"])
        seg_dur = int(tr["duration"])
        seg_end = seg_start + seg_dur
        if at_us < seg_start - frame or at_us > seg_end + frame:
            raise WriteError(
                f"at_s {at_s:.3f}s is outside the clip ({seg_start / US:.3f}..{seg_end / US:.3f}s)."
            )
        clamped_at = max(seg_start, min(seg_end, at_us))
        speed = float(seg.get("speed") or 1.0)
        src_tr = seg.get("source_timerange") or {"start": 0, "duration": seg_dur}
        src_start = int(src_tr.get("start") or 0)
        mat_dur = int(orig_mat.get("duration") or 0)
        src_ts_us = src_start + int(round((clamped_at - seg_start) * speed))
        if mat_dur > frame:
            src_ts_us = max(0, min(mat_dur - frame, src_ts_us))
        else:
            src_ts_us = max(0, src_ts_us)

        png_name = f"freeze_{new_id()[:8].lower()}_{src_ts_us}.png"
        out_png = self.folder / png_name
        cmd = [
            "ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y",
            "-ss", f"{src_ts_us / US:.6f}", "-i", str(src_path),
            "-frames:v", "1", str(out_png),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not out_png.is_file():
            raise WriteError(
                f"ffmpeg failed extracting frame at {src_ts_us / US:.3f}s: "
                + (res.stderr.strip()[-250:] if res.stderr else "no output")
            )
        img_info = probe(str(out_png))

        tpl = _tpl("photo")
        m = copy.deepcopy(tpl["material"])
        m.update(
            id=new_id(),
            type="photo",
            material_name="Freeze",
            path=f"{DRAFT_PLACEHOLDER}/{png_name}",
            duration=10_800_000_000,
            width=img_info["width"],
            height=img_info["height"],
            has_audio=False,
            local_material_id=str(uuid.uuid4()),
            category_name="local",
            media_path="",
            extra_type_option=0,
            crop=copy.deepcopy(orig_mat.get("crop")) if orig_mat.get("crop") else m.get("crop"),
            crop_ratio="free",
            crop_scale=1.0,
            freeze={
                "reverse_material_path": "",
                "source_material_id": orig_mat["id"],
                "source_material_path": orig_mat.get("path") or "",
                "timestamp": src_ts_us,
            },
        )
        self.materials["videos"].append(m)

        insert_us = int(round(round(clamped_at / frame) * frame))
        if mode == "insert":
            if seg_start + frame <= insert_us <= seg_end - frame:
                self.split_segment(seg["id"], insert_us / US)
            elif insert_us < seg_start + frame:
                insert_us = seg_start
            else:
                insert_us = seg_end
            for s in track["segments"]:
                st = s["target_timerange"]
                if int(st["start"]) >= insert_us:
                    st["start"] = int(st["start"]) + dur_us
            target_track = track
        else:
            ti_arg: int | str | None = track_index
            if ti_arg is None:
                overlay_idx = next(
                    (i for i, t in enumerate(self.tracks)
                     if t["type"] == "video" and t is not track and self._free(t, insert_us, dur_us)),
                    None,
                )
                ti_arg = overlay_idx if overlay_idx is not None else "new"
            target_track = self.pick_track("video", insert_us, dur_us, ti_arg)

        fseg = self._segment(tpl, m["id"], insert_us, dur_us, 0, self._clone_refs(tpl, dur_us))
        fseg["volume"] = 1.0
        fseg["last_nonzero_volume"] = 1.0
        if seg.get("clip"):
            fseg["clip"] = copy.deepcopy(seg["clip"])
        if "uniform_scale" in seg:
            fseg["uniform_scale"] = copy.deepcopy(seg["uniform_scale"])
        layer = self._render_layer(target_track)
        fseg["track_render_index"] = layer
        fseg["render_index"] = 0 if layer == 0 else 11000 + layer
        target_track["segments"].append(fseg)
        target_track["segments"].sort(key=lambda x: x["target_timerange"]["start"])
        self.recompute_duration()
        return {
            "segment_id": fseg["id"],
            "material_id": m["id"],
            "track": self.tracks.index(target_track),
            "start_s": round(insert_us / US, 3),
            "duration_s": round(dur_us / US, 3),
            "source_timestamp_s": round(src_ts_us / US, 3),
            "image": str(out_png),
            "mode": mode,
        }

    def add_adjustment_layer(self, start_s: float, duration_s: float, track_index: int | None) -> dict[str, Any]:
        if duration_s <= 0:
            raise WriteError("duration_s must be > 0.")
        start, dur = int(round(start_s * US)), int(round(duration_s * US))
        tpl = _tpl("adjust_layer")
        n = 1 + sum(1 for m in self.materials.get("placeholders", []) if m.get("type") == "adjust")
        m = copy.deepcopy(tpl["material"])
        m.update(id=new_id(), name=f"Adjust{n}")
        self.materials.setdefault("placeholders", []).append(m)
        track = self.pick_track("adjust", start, dur, track_index)
        seg = self._segment(tpl, m["id"], start, dur, None, [])
        seg.update(source_timerange=None, clip=None, render_index=0, track_render_index=self._render_layer(track) + 1)
        track["segments"].append(seg)
        track["segments"].sort(key=lambda x: x["target_timerange"]["start"])
        return {"adjustment_layer": m["name"], "track": self.tracks.index(track), "start_s": start / US,
                "duration_s": dur / US, "segment_id": seg["id"],
                "next": "Use this segment_id with capcut_set_clip_filter (LUT), capcut_set_clip_color, "
                        "capcut_set_clip_hsl, capcut_set_clip_curves, capcut_set_clip_color_wheels or capcut_set_clip_mask."}

    def set_clip_hsl(self, segment_id: str, colors: dict[str, dict[str, float]], reset: bool) -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] not in ("video", "adjust"):
            raise WriteError("HSL goes on a video/image clip on a video track.")
        tpl = _tpl("color_tools")["hsl"]
        hsl = self.materials.setdefault("hsl", [])
        by_id = {m["id"]: m for m in hsl}
        mine = {by_id[r]["hsl_color_type"]: by_id[r] for r in seg["extra_material_refs"] if r in by_id}
        if reset:
            drop = {m["id"] for m in mine.values()}
            seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in drop]
            self.materials["hsl"] = hsl = [m for m in hsl if m["id"] not in drop]
            mine = {}
        for name, vals in colors.items():
            if name.lower() not in HSL_COLORS:
                raise WriteError(f"Unknown HSL colour '{name}'. Use: {', '.join(HSL_COLORS)}.")
            ctype, swatch = HSL_COLORS[name.lower()]
            bad = set(vals) - {"hue", "saturation", "lightness"}
            if bad:
                raise WriteError(f"HSL keys are hue, saturation, lightness (got {', '.join(bad)}).")
            m = mine.get(ctype)
            if m is None:
                m = copy.deepcopy(tpl)
                m.update(id=new_id(), constant_material_id=new_id(), hsl_color_type=ctype, custom_color=swatch,
                         hue=0, saturation=0, lightness=0)
                hsl.append(m)
                seg["extra_material_refs"].append(m["id"])
                mine[ctype] = m
            for k, v in vals.items():
                v = int(round(float(v)))
                if not -100 <= v <= 100:
                    raise WriteError(f"HSL {name}.{k} must be -100..100.")
                m[k] = v
        names = {c: n for n, (c, _) in HSL_COLORS.items()}
        return {"segment_id": segment_id,
                "hsl": {names[c]: {k: m[k] for k in ("hue", "saturation", "lightness")} for c, m in sorted(mine.items())}}

    def set_clip_curves(self, segment_id: str, channels: dict[str, list[list[float]] | None], reset: bool) -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] not in ("video", "adjust"):
            raise WriteError("Curves go on a video/image clip on a video track.")
        mats = self.materials.setdefault("color_curves", [])
        m = next((x for x in mats if x["id"] in seg["extra_material_refs"]), None)
        if m is None:
            m = copy.deepcopy(_tpl("color_tools")["color_curves"])
            m["id"] = new_id()
            mats.append(m)
            seg["extra_material_refs"].append(m["id"])
        if reset:
            for ch in CURVE_CHANNELS:
                m[ch] = []
        for ch, pts in channels.items():
            if ch not in CURVE_CHANNELS:
                raise WriteError(f"Curve channel must be one of {', '.join(CURVE_CHANNELS)}.")
            m[ch] = [] if not pts else curve_points(pts)
        return {"segment_id": segment_id,
                "curves": {ch: [[round(p["anchor"]["x"], 3), round(p["anchor"]["y"], 3)] for p in m[ch]] for ch in CURVE_CHANNELS if m[ch]}}

    def _set_animation(self, seg: dict[str, Any], anims: dict[str, tuple], clear: bool,
                       catalog: str, solo: str) -> dict[str, Any]:
        """anims: kind -> (name, duration_s | None[, params dict | None]). `solo` (loop for text/stickers,
        group for clips) replaces in+out; a text `caption` animation replaces everything, as CapCut stores it."""
        segment_id = seg["id"]
        seg_dur = seg["target_timerange"]["duration"]
        mats = self.materials.setdefault("material_animations", [])
        holder = next((m for m in mats if m["id"] in seg["extra_material_refs"]), None)
        if holder is None:
            holder = {"id": new_id(), "type": "sticker_animation", "animations": [], "multi_language_current": "none"}
            mats.append(holder)
            seg["extra_material_refs"].append(holder["id"])
        current = {} if clear else {a["type"]: a for a in holder.get("animations", []) if a.get("name")}
        for kind, spec in anims.items():
            name, dur_s = spec[0], spec[1]
            params = spec[2] if len(spec) > 2 else None
            a = copy.deepcopy(find_text_animation(kind, name, catalog))
            info = anim_resource_info(a)
            a["start"] = 0  # CapCut stores 0 for in/out/loop and places them itself
            a["request_id"] = ""
            if dur_s is not None:
                if dur_s <= 0:
                    raise WriteError(f"{kind} duration must be > 0.")
                a["duration"] = int(round(dur_s * US))
            elif kind == "caption":
                a["duration"] = seg_dur  # caption animations run over the whole text
            # else: keep the catalog length. The resource's extra.json "animation_duration" is NOT what CapCut
            # applies (Fade Out declares 1.6s; 953 real uses are ~0.52s), so it is deliberately not used.
            # adjustable options (mode / direction), validated against what the resource declares
            adj = {"anim_mode": "", "direction": ""}
            for pname, p in info["params"].items():
                adj[p["stored_as"]] = p["default"] or ""
            for k, v in (params or {}).items():
                p = info["params"].get(k)
                if p is None:
                    have = ", ".join(info["params"]) or "none"
                    raise WriteError(f"'{a['name']}' has no '{k}' option (it has: {have}).")
                if v not in p["options"]:
                    raise WriteError(f"'{a['name']}' {k} must be one of {', '.join(p['options'])}.")
                adj[p["stored_as"]] = v
            if info["params"] or params:  # otherwise keep what the catalog entry had (null for most clip/sticker anims)
                a["anim_adjust_params"] = adj
            if kind == "caption":
                current.clear()
            else:
                current.pop("caption", None)
                if kind == solo:  # loop (text) / combo (clip) replaces in+out, as in CapCut
                    current.pop("in", None)
                    current.pop("out", None)
                else:
                    current.pop(solo, None)
            current[kind] = a
        used = sum(current[k]["duration"] for k in ("in", "out") if k in current)
        if used > seg_dur:
            raise WriteError(f"In + out animations ({used / US:.2f}s) are longer than the segment ({seg_dur / US:.2f}s).")
        holder["animations"] = [current[k] for k in ("in", solo, "out", "caption") if k in current]
        return {"segment_id": segment_id,
                "animations": [{"kind": a["type"], "name": a["name"], "duration_s": a["duration"] / US,
                                **({"params": {k: v for k, v in a["anim_adjust_params"].items() if v}}
                                   if any((a.get("anim_adjust_params") or {}).values()) else {})}
                               for a in holder["animations"]]}

    def set_clip_filter(self, segment_id: str, lut: str | None, intensity: float) -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] not in ("video", "adjust"):
            raise WriteError("A LUT filter goes on a video/image clip on a video track.")
        if not 0 <= intensity <= 1:
            raise WriteError("intensity must be 0..1.")
        luts = {m["id"] for m in self.materials.get("effects", []) if m.get("type") == "lut"}
        old = [r for r in seg["extra_material_refs"] if r in luts]
        seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in luts]
        if old:
            self.materials["effects"] = [m for m in self.materials["effects"] if m["id"] not in old]
        if lut is None:
            if not old:
                raise WriteError("That clip has no LUT filter.")
            return {"segment_id": segment_id, "removed_lut": True}
        cube = import_lut(lut)
        tpl = next(r["material"] for r in _tpl("video")["refs"] if r["kind"] == "effects" and r["material"].get("type") == "lut")
        m = copy.deepcopy(tpl)
        engine = tpl["path"].split(";", 1)[1] if ";" in tpl["path"] else ""
        m.update(id=new_id(), name=cube.name, path=f"{cube};{engine}" if engine else str(cube), value=float(intensity),
                 request_id="")
        self.materials.setdefault("effects", []).append(m)
        seg["extra_material_refs"].append(m["id"])
        return {"segment_id": segment_id, "lut": cube.stem, "intensity": intensity}

    def add_sticker(self, name: str, start_s: float, duration_s: float, x: float, y: float, scale: float,
                    rotation: float, track_index: int | None, scale_x: float | None = None,
                    scale_y: float | None = None) -> dict[str, Any]:
        if duration_s <= 0:
            raise WriteError("duration_s must be > 0.")
        m = copy.deepcopy(find_sticker(name))
        m["id"] = new_id()
        start, dur = int(round(start_s * US)), int(round(duration_s * US))
        self.materials.setdefault("stickers", []).append(m)
        track = self.pick_track("sticker", start, dur, track_index)
        tpl = _tpl("sticker")
        seg = self._segment(tpl, m["id"], start, dur, None, self._clone_refs(tpl, dur))
        seg["source_timerange"] = None
        seg["clip"]["transform"] = {"x": x, "y": y}
        seg["clip"]["rotation"] = rotation
        set_scale(seg, scale, scale_x, scale_y)
        layer = self._render_layer(track)
        seg["track_render_index"] = layer
        seg["render_index"] = 14000 + layer
        track["segments"].append(seg)
        track["segments"].sort(key=lambda s: s["target_timerange"]["start"])
        return {"sticker": m["name"], "track": self.tracks.index(track), "start_s": start / US,
                "duration_s": dur / US, "segment_id": seg["id"]}

    # -- editing existing segments: split, move/trim/transform, audio fade, blend mode
    def _mat_index(self) -> dict[str, tuple[str, dict[str, Any]]]:
        idx: dict[str, tuple[str, dict[str, Any]]] = {}
        for kind, items in self.materials.items():
            if isinstance(items, list):
                for m in items:
                    if isinstance(m, dict) and "id" in m:
                        idx[m["id"]] = (kind, m)
        return idx

    def _frame(self) -> float:
        return US / float(self.data.get("fps") or 30)

    def _is_curve_speed(self, seg: dict[str, Any]) -> bool:
        speeds = {m["id"]: m for m in self.materials.get("speeds", [])}
        return any(speeds[r].get("mode") == 1 for r in seg["extra_material_refs"] if r in speeds)

    _unsettled: list[dict[str, Any]] | None = None  # tracks to check at the end of a batch; None outside one

    def hold_transitions(self) -> None:
        self._unsettled = []

    def settle_transitions(self) -> list[str]:
        """End of a batch: drop the transitions that are still broken. Returns the clips they were on."""
        tracks, self._unsettled = self._unsettled or [], None
        return [sid for t in tracks if any(t is x for x in self.tracks) for sid in self._drop_broken_transitions(t)]

    def _drop_broken_transitions(self, track: dict[str, Any]) -> list[str]:
        """Transitions need the next clip to start exactly where this one ends; remove the ones an edit broke.
        In a batch this waits for settle_transitions: clips moved one after the other are only apart meanwhile."""
        if self._unsettled is not None:
            if not any(t is track for t in self._unsettled):
                self._unsettled.append(track)
            return []
        trans = {m["id"] for m in self.materials.get("transitions", [])}
        segs = track["segments"]
        gone: list[str] = []
        for i, s in enumerate(segs):
            mine = [r for r in s["extra_material_refs"] if r in trans]
            if not mine:
                continue
            end = s["target_timerange"]["start"] + s["target_timerange"]["duration"]
            nxt = segs[i + 1] if i + 1 < len(segs) else None
            if nxt is None or nxt["target_timerange"]["start"] != end:
                s["extra_material_refs"] = [r for r in s["extra_material_refs"] if r not in mine]
                self.materials["transitions"] = [m for m in self.materials["transitions"] if m["id"] not in mine]
                gone.append(s["id"])
        return gone

    @staticmethod
    def _kf_value_at(klist: list[dict[str, Any]], t: int) -> float:
        pts = sorted(klist, key=lambda k: k["time_offset"])
        if t <= pts[0]["time_offset"]:
            return pts[0]["values"][0]
        for a, b in zip(pts, pts[1:]):
            if a["time_offset"] <= t <= b["time_offset"]:
                span = b["time_offset"] - a["time_offset"]
                f = (t - a["time_offset"]) / span if span else 0.0
                return a["values"][0] + (b["values"][0] - a["values"][0]) * f
        return pts[-1]["values"][0]

    def _split_keyframes(self, curves: list[dict[str, Any]], boundary: int, keep_before: bool,
                         shift: int) -> list[dict[str, Any]]:
        """Keep one side of each keyframe curve, adding an interpolated point at the cut."""
        out = []
        for c in curves or []:
            kl = c.get("keyframe_list") or []
            if not kl:
                continue
            v = self._kf_value_at(kl, boundary)
            side = [copy.deepcopy(k) for k in kl
                    if (k["time_offset"] < boundary if keep_before else k["time_offset"] > boundary)]
            edge = {"id": new_id(), "curveType": "Line", "time_offset": boundary,
                    "left_control": {"x": 0.0, "y": 0.0}, "right_control": {"x": 0.0, "y": 0.0},
                    "values": [v], "string_value": "", "graphID": ""}
            side = side + [edge] if keep_before else [edge] + side
            for k in side:
                k["id"] = new_id()
                k["time_offset"] -= shift
            nc = copy.deepcopy(c)
            nc.update(id=new_id(), keyframe_list=side)
            out.append(nc)
        return out

    def split_segment(self, segment_id: str, at_s: float) -> dict[str, Any]:
        track, seg, idx = self.find_segment(segment_id)
        tr = seg["target_timerange"]
        frame = self._frame()
        cut = int(round(round((at_s * US - tr["start"]) / frame) * frame))
        if not frame <= cut <= tr["duration"] - frame:
            raise WriteError(f"at_s must fall inside the segment, at least one frame from either end "
                             f"({tr['start'] / US:.3f}..{(tr['start'] + tr['duration']) / US:.3f}s).")
        if self._is_curve_speed(seg):
            raise WriteError("Clips with a speed curve cannot be split here; split in CapCut or set a constant speed first.")
        mats = self._mat_index()
        for r in seg["extra_material_refs"]:
            k, m = mats.get(r, ("", {}))
            if k == "common_mask" and m.get("loader_work_space"):
                raise WriteError("This clip has a Brush mask (per-frame images); split it in CapCut instead.")
        speed = float(seg.get("speed") or 1.0)
        a, b = seg, copy.deepcopy(seg)
        b["id"] = new_id()
        # timing: first half keeps the start, second half starts at the cut
        a["target_timerange"] = {"start": tr["start"], "duration": cut}
        b["target_timerange"] = {"start": tr["start"] + cut, "duration": tr["duration"] - cut}
        src = seg.get("source_timerange")
        if src:
            src_cut = int(round(cut * speed))
            b["source_timerange"] = {"start": src["start"] + src_cut, "duration": src["duration"] - src_cut}
            a["source_timerange"] = {"start": src["start"], "duration": src_cut}
        # keyframes: clips store them in source time (no shift); text/sticker/effect in segment time
        base, rate = self._kf_base_rate(seg)
        boundary = base + int(round(cut * rate))
        curves = seg.get("common_keyframes") or []
        a["common_keyframes"] = self._split_keyframes(curves, boundary, True, 0)
        b["common_keyframes"] = self._split_keyframes(curves, boundary, False, 0 if src else cut)
        # the main material: media is shared (as CapCut does); text/sticker/effect objects get their own copy
        kind, main = mats.get(seg["material_id"], ("", None))
        if main is not None and kind not in ("videos", "audios"):
            nm = copy.deepcopy(main)
            nm["id"] = new_id()
            self.materials[kind].append(nm)
            b["material_id"] = nm["id"]
        # companion materials: each half gets its own copy; the transition stays on the second half (the cut it sits on)
        new_refs = []
        for r in b["extra_material_refs"]:
            k, m = mats.get(r, ("", None))
            if m is None:
                new_refs.append(r)
                continue
            if k == "transitions":
                a["extra_material_refs"] = [x for x in a["extra_material_refs"] if x != r]
                new_refs.append(r)
                continue
            nm = copy.deepcopy(m)
            nm["id"] = new_id()
            if k == "material_animations":  # in-animation stays on the first half, out on the second
                m["animations"] = [x for x in m.get("animations", []) if x.get("type") != "out"]
                nm["animations"] = [x for x in nm.get("animations", []) if x.get("type") != "in"]
            elif k == "audio_fades":
                m["fade_out_duration"] = 0
                nm["fade_in_duration"] = 0
            elif k == "loudnesses" and isinstance(nm.get("time_range"), dict):
                nm["time_range"] = {"start": 0, "duration": b["target_timerange"]["duration"]}
            self.materials[k].append(nm)
            new_refs.append(nm["id"])
        b["extra_material_refs"] = new_refs
        # animations that no longer fit in a shorter half are trimmed
        for half in (a, b):
            for r in half["extra_material_refs"]:
                k, m = self._mat_index().get(r, ("", None))
                if k == "material_animations":
                    for an in m.get("animations", []):
                        an["duration"] = min(an["duration"], half["target_timerange"]["duration"])
        track["segments"].insert(idx + 1, b)
        return {"left_id": a["id"], "right_id": b["id"],
                "first": {"segment_id": a["id"], "start_s": a["target_timerange"]["start"] / US,
                          "duration_s": a["target_timerange"]["duration"] / US},
                "second": {"segment_id": b["id"], "start_s": b["target_timerange"]["start"] / US,
                           "duration_s": b["target_timerange"]["duration"] / US},
                "track": self.tracks.index(track)}

    def update_segment(self, segment_id: str, start_s: float | None = None, duration_s: float | None = None,
                       source_start_s: float | None = None, track_index: int | str | None = None,
                       volume: float | None = None, x: float | None = None, y: float | None = None,
                       scale: float | None = None, rotation: float | None = None, alpha: float | None = None,
                       flip_horizontal: bool | None = None, flip_vertical: bool | None = None,
                       scale_x: float | None = None, scale_y: float | None = None,
                       visible: bool | None = None) -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        ttype = track["type"]
        changed: list[str] = []
        notes: list[str] = []
        tr = seg["target_timerange"]
        new_start, new_dur = tr["start"], tr["duration"]
        src = seg.get("source_timerange")
        speed = float(seg.get("speed") or 1.0)
        mats = self._mat_index()
        main_kind, main = mats.get(seg["material_id"], ("", {}))
        is_photo = main_kind == "videos" and main.get("type") == "photo"
        if start_s is not None:
            if start_s < 0:
                raise WriteError("start_s must be >= 0.")
            new_start = int(round(start_s * US))
            changed.append("start")
        if (duration_s is not None or source_start_s is not None) and self._is_curve_speed(seg):
            raise WriteError("This clip has a speed curve; trimming it here would desync the curve. Move it only, "
                             "or trim in CapCut.")
        if source_start_s is not None:
            if not src or is_photo or main_kind not in ("videos", "audios"):
                raise WriteError("source_start_s (trim the start of the media) only applies to video and audio clips.")
            if source_start_s < 0:
                raise WriteError("source_start_s must be >= 0.")
            src = dict(src)
            src["start"] = int(round(source_start_s * US))
            changed.append("source_start")
        if duration_s is not None:
            if duration_s <= 0:
                raise WriteError("duration_s must be > 0.")
            frame = self._frame()
            new_dur = max(1, int(round(round(duration_s * US / frame) * frame)))
            changed.append("duration")
        if src and (duration_s is not None or source_start_s is not None):
            src = dict(src)
            src["duration"] = int(round(new_dur * speed)) if not is_photo else new_dur
            if not is_photo:
                total = int(main.get("duration") or 0)
                if total and src["start"] + src["duration"] > total:
                    avail = total - src["start"]
                    if avail <= 0:
                        raise WriteError(f"source_start_s is past the end of the media ({total / US:.2f}s).")
                    src["duration"] = avail
                    new_dur = int(round(avail / speed))
                    notes.append(f"Shortened to {new_dur / US:.3f}s: the media ends at {total / US:.2f}s.")
        # where it goes
        dest = track
        if track_index == "new":
            dest = self._new_track(ttype)
            self.tracks.append(dest)
            changed.append("track")
        elif track_index is not None:
            idx = int(track_index)
            if not 0 <= idx < len(self.tracks):
                raise WriteError(f"track_index must be 0..{len(self.tracks) - 1}.")
            dest = self.tracks[idx]
            if dest["type"] != ttype:
                raise WriteError(f"Track {idx} is a '{dest['type']}' track; this segment needs a '{ttype}' track.")
            if dest is not track:
                changed.append("track")
        for other in dest["segments"]:
            if other is seg:
                continue
            a = other["target_timerange"]["start"]
            b = a + other["target_timerange"]["duration"]
            if new_start < b and a < new_start + new_dur:
                raise WriteError(f"That would overlap segment {other['id']} ({a / US:.3f}..{b / US:.3f}s) on track "
                                 f"{self.tracks.index(dest)}. Pick another time/track, or trim/move that one first.")
        # in + out animations must still fit
        for r in seg["extra_material_refs"]:
            k, m = mats.get(r, ("", None))
            if k == "material_animations":
                used = sum(an["duration"] for an in m.get("animations", []) if an.get("type") in ("in", "out"))
                if used > new_dur:
                    raise WriteError(f"The in + out animations ({used / US:.2f}s) would be longer than the new "
                                     f"duration ({new_dur / US:.2f}s). Shorten or remove them first.")
                for an in m.get("animations", []):
                    an["duration"] = min(an["duration"], new_dur)
            elif k == "audio_fades":
                fi, fo = m.get("fade_in_duration", 0), m.get("fade_out_duration", 0)
                if fi + fo > new_dur:
                    scale_f = new_dur / (fi + fo)
                    m["fade_in_duration"], m["fade_out_duration"] = int(fi * scale_f), int(fo * scale_f)
                    notes.append("Audio fades shortened to fit.")
        seg["target_timerange"] = {"start": new_start, "duration": new_dur}
        if src:
            seg["source_timerange"] = src
        old_track_removed = False
        if dest is not track:
            track["segments"].remove(seg)
            dest["segments"].append(seg)
            layer = self._render_layer(dest)
            seg["track_render_index"] = layer
            if ttype == "video":
                seg["render_index"] = 0 if layer == 0 else 11000 + layer
            elif ttype in ("text", "sticker"):
                seg["render_index"] = 14000 + layer
            if not track["segments"] and self.tracks.index(track) != 0 and not track.get("name"):
                self.tracks.remove(track)  # named tracks stay, even empty (they are addressed by name)
                old_track_removed = True
        dest["segments"].sort(key=lambda s: s["target_timerange"]["start"])
        # look and sound
        has_clip = isinstance(seg.get("clip"), dict)
        kf_props = {c["property_type"] for c in seg.get("common_keyframes") or [] if c.get("keyframe_list")
                    and not flat_y(c)}
        look = {"x": x, "y": y, "scale": scale, "scale_x": scale_x, "scale_y": scale_y, "rotation": rotation,
                "alpha": alpha, "flip_horizontal": flip_horizontal, "flip_vertical": flip_vertical}
        if any(v is not None for v in look.values()):
            if not has_clip:
                raise WriteError(f"Position/scale/rotation/opacity don't apply to '{ttype}' segments.")
            clip = seg["clip"]
            if x is not None or y is not None:
                t = clip.setdefault("transform", {"x": 0.0, "y": 0.0})
                if x is not None:
                    t["x"] = float(x)
                if y is not None:
                    t["y"] = float(y)
                    if ttype == "video":
                        pair_x_with_y(seg, t["y"])  # a flat Y curve moves along
            if scale is not None or scale_x is not None or scale_y is not None:
                cur = clip.get("scale") or {"x": 1.0, "y": 1.0}
                set_scale(seg, scale, scale_x, scale_y, cur)
            if rotation is not None:
                clip["rotation"] = float(rotation)
            if alpha is not None:
                if not 0 <= alpha <= 1:
                    raise WriteError("alpha (opacity) is 0..1.")
                clip["alpha"] = float(alpha)
            if flip_horizontal is not None or flip_vertical is not None:
                f = clip.setdefault("flip", {"horizontal": False, "vertical": False})
                if flip_horizontal is not None:
                    f["horizontal"] = bool(flip_horizontal)
                if flip_vertical is not None:
                    f["vertical"] = bool(flip_vertical)
            for k, v in look.items():
                if v is not None:
                    changed.append(k)
                    prop = KF_PROPS.get(k)
                    if prop and (prop in kf_props or (k == "alpha" and "KFTypeGlobalAlpha" in kf_props)):
                        notes.append(f"'{k}' has keyframes on this segment; the keyframes win over the static value.")
        if volume is not None:
            if ttype not in ("video", "audio"):
                raise WriteError("volume applies to video and audio clips.")
            if not 0 <= volume <= 10:
                raise WriteError("volume is 0..10 (1.0 = 100% = 0 dB, 0 = mute).")
            seg["volume"] = float(volume)
            if volume and ttype == "video":  # audio segments: CapCut keeps it at 1.0
                seg["last_nonzero_volume"] = float(volume)
            changed.append("volume")
            if "KFTypeVolume" in kf_props:
                notes.append("'volume' has keyframes on this segment; the keyframes win over the static value.")
        if visible is not None:
            seg["visible"] = bool(visible)
            changed.append("visible")
        if not changed:
            raise WriteError("Nothing to change: pass start_s, duration_s, source_start_s, track_index, volume, x, y, "
                             "scale, scale_x, scale_y, rotation, alpha, visible or a flip.")
        broken = self._drop_broken_transitions(dest) + (self._drop_broken_transitions(track) if dest is not track else [])
        if broken:
            notes.append(f"Removed transitions that no longer sit between back-to-back clips (after {', '.join(broken)}). "
                         "To move several clips and keep them, send the moves in one capcut_batch.")
        out = {"segment_id": segment_id, "changed": changed, "track": self.tracks.index(dest),
               "start_s": new_start / US, "duration_s": new_dur / US}
        if visible is not None:
            out["visible"] = bool(seg.get("visible", True))
        if src:
            out["source_start_s"] = src["start"] / US
        if old_track_removed:
            out["removed_empty_track"] = True
        if notes:
            out["notes"] = notes
        return out

    def set_audio_fade(self, segment_id: str, fade_in_s: float, fade_out_s: float) -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] not in ("video", "audio"):
            raise WriteError("Audio fades apply to audio clips and video clips with sound.")
        if track["type"] == "video":
            mat = self._material_of(seg)
            if mat.get("type") == "photo" or not mat.get("has_audio", True):
                raise WriteError("This clip has no sound to fade.")
        if fade_in_s < 0 or fade_out_s < 0:
            raise WriteError("Fade lengths must be >= 0.")
        fi, fo = int(round(fade_in_s * US)), int(round(fade_out_s * US))
        dur = seg["target_timerange"]["duration"]
        if fi + fo > dur:
            raise WriteError(f"Fade in + fade out ({(fi + fo) / US:.2f}s) is longer than the clip ({dur / US:.2f}s).")
        fades = self.materials.setdefault("audio_fades", [])
        ids = {m["id"]: m for m in fades}
        mine = next((ids[r] for r in seg["extra_material_refs"] if r in ids), None)
        if fi == 0 and fo == 0:
            if mine is None:
                raise WriteError("That clip has no audio fade.")
            seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r != mine["id"]]
            self.materials["audio_fades"] = [m for m in fades if m["id"] != mine["id"]]
            return {"segment_id": segment_id, "removed_fade": True}
        if mine is None:
            # same shape CapCut 7.x-9.8 writes; ref sits after speeds + placeholder_infos, as in CapCut drafts
            mine = {"id": new_id(), "type": "audio_fade", "fade_type": 0, "fade_in_duration": 0, "fade_out_duration": 0}
            fades.append(mine)
            refs = seg["extra_material_refs"]
            refs.insert(min(2, len(refs)), mine["id"])
        mine["fade_in_duration"], mine["fade_out_duration"] = fi, fo
        return {"segment_id": segment_id, "fade_in_s": fi / US, "fade_out_s": fo / US}

    def set_clip_blend(self, segment_id: str, mode: str | None, opacity: float | None) -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] != "video":
            raise WriteError("Blend modes apply to video/image clips on a video track.")
        main_track = next(t for t in self.tracks if t["type"] == "video")
        if track is main_track:
            raise WriteError("CapCut has no blend mode on the main track; move the clip to an overlay track "
                             "(capcut_update_segment with track_index, or add it with a track_index above the main one).")
        tpl = _tpl("mix_modes")
        effects = self.materials.setdefault("effects", [])
        mine = {m["id"] for m in effects if m.get("type") == "mix_mode"} & set(seg["extra_material_refs"])
        seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in mine]
        self.materials["effects"] = effects = [m for m in effects if m["id"] not in mine]
        out: dict[str, Any] = {"segment_id": segment_id}
        if opacity is not None:
            if not 0 <= opacity <= 100:
                raise WriteError("opacity is 0..100 (CapCut's Opacity slider).")
            seg["clip"]["alpha"] = opacity / 100
            out["opacity"] = opacity
        if mode is None or mode.strip().lower() == "normal":
            if not mine and opacity is None:
                raise WriteError("That clip already uses Normal blending.")
            out["blend"] = "Normal"
            return out
        entry = next((m for m in tpl["modes"] if m["name"].lower() == mode.strip().lower()
                      or m["name_id"] == mode.strip().lower()), None)
        if entry is None:
            raise WriteError(f"Unknown blend mode '{mode}'. Use: Normal, {', '.join(m['name'] for m in tpl['modes'])}.")
        res = MIXMODE_DIR / entry["path"]
        if not res.exists():
            raise WriteError(f"CapCut's blend resource is missing ({res}); has CapCut been moved or updated?")
        m = copy.deepcopy(tpl["material"])
        m.update(id=new_id(), name=entry["name"], effect_id=entry["effect_id"], resource_id=entry["resource_id"],
                 path=f"{MIXMODE_PREFIX}/{entry['path']}", value=1.0, request_id="")
        effects.append(m)
        refs = seg["extra_material_refs"]
        refs.insert(min(1, len(refs)), m["id"])  # CapCut drafts put it right after the speed ref
        out["blend"] = entry["name"]
        return out

    # -- editing text and clip backgrounds
    def update_text(self, segment_id: str, text: str | None = None, font: str | None = None,
                    font_size: float | None = None, color: str | None = None, stroke_color: str | None = None,
                    stroke_width: float | None = None, align: str | None = None, bold: bool | None = None,
                    italic: bool | None = None, underline: bool | None = None,
                    letter_spacing: float | None = None, line_spacing: float | None = None,
                    background: dict[str, Any] | bool | None = None,
                    shadow: dict[str, Any] | bool | None = None, case: str | None = None,
                    glow: dict[str, Any] | bool | None = None, vertical: bool | None = None,
                    vertical_align: str | None = None, opacity: float | None = None,
                    curve: float | bool | None = None, fit_width: float | None = None,
                    fit_to: str = "text") -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] != "text":
            raise WriteError("capcut_update_text works on text segments (see capcut_list_texts).")
        if fit_width is not None and (fit_width <= 0 or fit_to not in ("text", "box")):
            raise WriteError("fit_width must be > 0 canvas px and fit_to 'text' or 'box'.")
        m = next(x for x in self.materials["texts"] if x["id"] == seg["material_id"])
        users = [s for t in self.tracks for s in t["segments"] if s["material_id"] == m["id"]]
        if len(users) > 1:  # never edit a text that another segment shares
            m = copy.deepcopy(m)
            m["id"] = new_id()
            self.materials["texts"].append(m)
            seg["material_id"] = m["id"]
        content = json.loads(m["content"])
        styles = [s for s in content.get("styles", []) if isinstance(s, dict)]
        if not styles:
            raise WriteError("This text has no style data CapCut can be edited through (template/preset text?).")
        changed: list[str] = []
        if case is not None:
            src = text if text is not None else content.get("text", "")
            new_text = _apply_case(src, case)
            if text is None and _u16(new_text) == _u16(src):
                content["text"] = new_text  # same length: keep every per-range style (what CapCut's TT/tt/Tt does)
                m["name"] = new_text
                changed.append(f"case={case}")
            else:
                text = new_text
                changed.append(f"case={case}")
        if text is not None:
            if not text.strip():
                raise WriteError("text is empty.")
            n = len(text.encode("utf-16-le")) // 2
            base = styles[0]
            base["range"] = [0, n]
            styles = [base]
            content["text"] = text
            m["name"] = text
            m["base_content"] = ""
            changed.append("text" + (" (mixed styles reset to the first one)" if len(content["styles"]) > 1 else ""))
            m["is_rich_text"] = False
        if font is not None:
            fp = resolve_font(font)
            for s in styles:
                s["font"] = {"path": fp, "id": ""}
            m.update(font_path=fp, font_name="", font_id="", font_resource_id="", font_title="none")
            changed.append("font")
        if font_size is not None:
            if font_size <= 0:
                raise WriteError("font_size must be > 0.")
            for s in styles:
                s["size"] = float(font_size)
            m["font_size"] = float(font_size)
            changed.append("font_size")
        if color is not None:
            rgb = hex_to_rgb(color)
            for s in styles:
                s["fill"] = {"content": {"solid": {"color": rgb}, "render_type": "solid"}}
            m["text_color"] = color.lower()
            changed.append("color")
        if stroke_color is not None or stroke_width is not None:
            if stroke_color == "" or stroke_width == 0:
                for s in styles:
                    s.pop("strokes", None)
                m["border_color"] = ""
                changed.append("stroke removed")
            else:
                for s in styles:
                    old = (s.get("strokes") or [{}])[0]
                    col = hex_to_rgb(stroke_color) if stroke_color else \
                        old.get("content", {}).get("solid", {}).get("color") or hex_to_rgb(m.get("border_color") or "#000000")
                    w = float(stroke_width) if stroke_width is not None else float(old.get("width") or m.get("border_width") or 0.08)
                    s["strokes"] = [{"content": {"solid": {"color": col}, "render_type": "solid"}, "width": w}]
                if stroke_color:
                    m["border_color"] = stroke_color.lower()
                if stroke_width is not None:
                    m["border_width"] = float(stroke_width)
                changed.append("stroke")
        if align is not None:
            amap = {"left": 0, "center": 1, "right": 2}
            if align not in amap:
                raise WriteError("align must be left, center or right.")
            if m.get("typesetting") == 1 and vertical is not False:
                raise WriteError("This text is vertical; use vertical_align (top, center, bottom) or vertical=false.")
            m["alignment"] = amap[align]
            changed.append("align")
        for flag, key, mat_key, on, off in (("bold", "bold", "bold_width", 0.008, 0.0),
                                            ("italic", "italic", "italic_degree", 10, 0),
                                            ("underline", "underline", "underline", True, False)):
            val = {"bold": bold, "italic": italic, "underline": underline}[flag]
            if val is None:
                continue
            for s in styles:
                if val:
                    s[key] = True
                else:
                    s.pop(key, None)
            m[mat_key] = on if val else off
            changed.append(f"{flag}={'on' if val else 'off'}")
        if letter_spacing is not None:
            m["letter_spacing"] = float(letter_spacing) / 20  # CapCut slider units, see USAGE.md
            changed.append("letter_spacing")
        if line_spacing is not None:
            m["line_spacing"] = float(line_spacing) / 20
            changed.append("line_spacing")
        if background is not None:
            if background is False:
                m["background_color"] = ""
                changed.append("background removed")
            else:
                if background is True:
                    background = {}
                bg = dict(background)
                bstyle = int(bg.pop("style", m.get("background_style") or 1) or 1)
                if bstyle not in (1, 2):
                    raise WriteError("background style is 1 or 2 (the two boxes in CapCut's Background section).")
                bcol = bg.pop("color", m.get("background_color") or "#000000")
                hex_to_rgb(bcol)  # validates
                op = float(bg.pop("opacity", 100))
                rc = float(bg.pop("round_corner", 0))
                w = float(bg.pop("width", 14))
                h = float(bg.pop("height", 14))
                xo = float(bg.pop("x_offset", 0))
                yo = float(bg.pop("y_offset", 0))
                if bg:
                    raise WriteError(f"Unknown background keys {sorted(bg)}; use style, color, opacity, round_corner, "
                                     "width, height, x_offset, y_offset.")
                for v, nm in ((op, "opacity"), (rc, "round_corner"), (w, "width"), (h, "height")):
                    if not 0 <= v <= 100:
                        raise WriteError(f"background {nm} is 0..100.")
                m.update(background_color=bcol.lower(), background_alpha=op / 100, background_style=bstyle,
                         background_round_radius=rc / 100, background_width=w / 100, background_height=h / 100,
                         background_horizontal_offset=xo / 100, background_vertical_offset=yo / 100,
                         background_fill="")
                changed.append("background")
        if shadow is not None:
            if shadow is False:
                m["has_shadow"] = False
                for s in styles:
                    s.pop("shadows", None)
                changed.append("shadow removed")
            else:
                if shadow is True:
                    shadow = {}
                sh = dict(shadow)
                scol = sh.pop("color", m.get("shadow_color") or "#000000")
                op = float(sh.pop("opacity", 50))
                blur = float(sh.pop("blur", 15))  # CapCut "Bluriness" %, stored as smoothing = % x 0.03 (9.8: 0.30 shows 10%)
                dist = float(sh.pop("distance", 5))
                ang = float(sh.pop("angle", -45))
                if sh:
                    raise WriteError(f"Unknown shadow keys {sorted(sh)}; use color, opacity, blur, distance, angle.")
                if not (0 <= op <= 100 and 0 <= blur <= 100):
                    raise WriteError("shadow opacity and blur are 0..100.")
                rad = math.radians(ang)
                smoothing = blur * 0.03
                m.update(has_shadow=True, shadow_color=scol.lower(), shadow_alpha=op / 100, shadow_smoothing=smoothing,
                         shadow_distance=dist, shadow_angle=ang,
                         shadow_point={"x": 0.9 * math.cos(rad), "y": 0.9 * math.sin(rad)})
                entry = {"thickness_projection_distance": 0, "diffuse": smoothing / 18, "angle": ang,
                         "thickness_projection_enable": False,
                         "content": {"solid": {"color": hex_to_rgb(scol)}, "render_type": "solid"},
                         "distance": dist, "thickness_projection_angle": ang, "alpha": op / 100}
                for s in styles:
                    s["shadows"] = [copy.deepcopy(entry)]
                changed.append("shadow")
        glow_on: bool | None = None
        if glow is not None:
            glow_on = self._set_text_glow(seg, glow)
            changed.append("glow" if glow_on else "glow removed")
        if vertical is not None or vertical_align is not None:
            if vertical is not None:
                m["typesetting"] = 1 if vertical else 0
            # CapCut 9.8 stores alignment 0 left, 1 center, 2 right, 3 top, 4 bottom; vertical "center" reuses 1
            # (top=3 / center=1 / bottom=4 read back from CapCut after clicking each vertical button)
            if m.get("typesetting") == 1 and m.get("alignment") not in (1, 3, 4):
                m["alignment"] = 1
            if m.get("typesetting") != 1 and m.get("alignment") not in (0, 1, 2):
                m["alignment"] = 1
            amap = ({"top": 3, "center": 1, "bottom": 4} if m.get("typesetting") == 1 else
                    {"left": 0, "center": 1, "right": 2})
            if vertical_align is not None:
                if m.get("typesetting") != 1:
                    raise WriteError("vertical_align needs vertical=true (horizontal text uses align).")
                if vertical_align not in amap:
                    raise WriteError("vertical_align must be top, center or bottom.")
                m["alignment"] = amap[vertical_align]
            changed.append("vertical" if m.get("typesetting") == 1 else "horizontal")
        if opacity is not None:
            if not 0 <= opacity <= 100:
                raise WriteError("opacity is CapCut's Blend > Opacity, 0..100.")
            m["global_alpha"] = opacity / 100  # CapCut keeps text opacity here (70% -> 0.698)
            changed.append(f"opacity={opacity:g}")
        if curve is not None:
            cur = m.get("text_curve") or {"enable": False, "angle": 72.0}
            if curve is False or curve == 0:
                m["text_curve"] = {"enable": False, "angle": float(cur.get("angle", 72.0))}
                m["check_flag"] = int(m.get("check_flag") or 7) & ~TEXT_FLAG_CURVE
                changed.append("curve off")
            else:
                ang = 72.0 if curve is True else float(curve)
                if not -360 <= ang <= 360:
                    raise WriteError("curve is CapCut's Curve > Strength in degrees (-360..360; + bends up, - down).")
                m["text_curve"] = {"enable": True, "angle": ang}
                m["check_flag"] = int(m.get("check_flag") or 7) | TEXT_FLAG_CURVE
                changed.append(f"curve={ang:g}")
        if not changed and fit_width is None:
            raise WriteError("Nothing to change.")
        content["styles"] = styles
        m["content"] = json.dumps(content, ensure_ascii=False)
        fit_info = None
        if fit_width is not None:  # every size in the text scales the width linearly, so one ratio is exact
            mt = self.text_metrics(m)
            sx = abs(seg["clip"]["scale"]["x"]) or 1.0
            now = (mt["ink_w"] if fit_to == "text" else mt["box_w"]) * sx
            if now <= 0:
                raise WriteError("The text has no visible width to fit.")
            r = float(fit_width) / now
            for st in styles:
                if st.get("size") is not None:
                    st["size"] = round(float(st["size"]) * r, 3)
            m["font_size"] = round(float(m.get("font_size") or 12) * r, 3)
            content["styles"] = styles
            m["content"] = json.dumps(content, ensure_ascii=False)
            changed.append(f"font_size={m['font_size']:g} (fit {fit_to} width {fit_width:g} px)")
            fit_info = {"font_size": m["font_size"], "was_px": round(now, 1), "width_px": round(float(fit_width), 1)}
        _sync_text_flags(m, styles, glow_on if glow is not None else None)
        out = {"segment_id": segment_id, "changed": changed, "text": content.get("text")}
        if fit_info:
            out["fit"] = fit_info
        if text is not None and (m.get("words") or {}).get("text"):
            # per-word caption timing belongs to the old wording: share the time out again
            m["words"] = words_timing(text, seg["target_timerange"]["duration"], None)
            out["note"] = "Caption word timing was re-spread over the new words (by word length)."
        return out

    def _set_text_glow(self, seg: dict[str, Any], glow: dict[str, Any] | bool) -> bool:
        """Text > Glow: a 'bloom' effect material referenced by the text segment (CapCut 9.8)."""
        effects = self.materials.setdefault("effects", [])
        mine = [m for m in effects if m.get("type") == "bloom" and m["id"] in seg["extra_material_refs"]]
        if glow is False:
            ids = {m["id"] for m in mine}
            seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r not in ids]
            self.materials["effects"] = [m for m in effects if m["id"] not in ids]
            return False
        g = {} if glow is True else dict(glow)
        tpl = copy.deepcopy(_tpl("text_glow")["styles"][0])
        if not Path(tpl["path"]).exists():
            raise WriteError("CapCut's Glow resource is not downloaded on this Mac; apply Glow once in CapCut first.")
        m = mine[0] if mine else None
        if m is None:
            m = tpl
            m["id"] = new_id()
            effects.append(m)
            seg["extra_material_refs"].insert(0, m["id"])  # CapCut puts it first
        bp = m.setdefault("bloom_params", dict(tpl["bloom_params"]))
        col = g.pop("color", None)
        if col is not None:
            hex_to_rgb(col)
            bp["color"] = col.lower()
        for key, field, lo in (("intensity", "strength", 1), ("range", "range", 1)):
            if key in g:
                v = float(g.pop(key))
                if not lo <= v <= 100:
                    raise WriteError(f"glow {key} is {lo}..100 (CapCut's slider).")
                bp[field] = v / 100
        for key, field in (("x_offset", "dir_x"), ("y_offset", "dir_y")):
            if key in g:
                v = float(g.pop(key))
                if not -50 <= v <= 50:
                    raise WriteError(f"glow {key} is -50..50 (0 = centred).")
                bp[field] = 0.5 + v / 100
        if g:
            raise WriteError(f"Unknown glow keys {sorted(g)}; use color, intensity, range, x_offset, y_offset.")
        return True

    def style_text_ranges(self, segment_id: str, ranges: list[dict[str, Any]]) -> dict[str, Any]:
        """Give part of a text its own look (rich text), e.g. one word in another colour or size."""
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] != "text":
            raise WriteError("Ranges can only be styled on text segments.")
        m = next(x for x in self.materials["texts"] if x["id"] == seg["material_id"])
        users = [s for t in self.tracks for s in t["segments"] if s["material_id"] == m["id"]]
        if len(users) > 1:
            m = copy.deepcopy(m)
            m["id"] = new_id()
            self.materials["texts"].append(m)
            seg["material_id"] = m["id"]
        content = json.loads(m["content"])
        text = content.get("text", "")
        styles = sorted([s for s in content.get("styles", []) if isinstance(s, dict)], key=lambda s: s["range"][0])
        if not styles:
            raise WriteError("This text has no editable styles.")
        total = _u16(text)
        allowed = {"match", "nth", "all", "start", "end", "color", "font_size", "font", "bold", "italic",
                   "underline", "stroke_color", "stroke_width"}
        report = []
        for spec in ranges:
            bad = set(spec) - allowed
            if bad:
                raise WriteError(f"Unknown range keys {sorted(bad)}; use match/nth/all or start/end, plus "
                                 "color, font_size, font, bold, italic, underline, stroke_color, stroke_width.")
            spans: list[tuple[int, int]] = []
            if "match" in spec:
                word = str(spec["match"])
                hits = [mo.start() for mo in re.finditer(re.escape(word), text)]
                if not hits:
                    raise WriteError(f"'{word}' is not in the text: {text!r}")
                if spec.get("all"):
                    pick = hits
                else:
                    n = int(spec.get("nth", 1))
                    if not 1 <= n <= len(hits):
                        raise WriteError(f"'{word}' appears {len(hits)} time(s); nth must be 1..{len(hits)}.")
                    pick = [hits[n - 1]]
                spans = [(_u16(text[:i]), _u16(text[:i + len(word)])) for i in pick]
            elif "start" in spec and "end" in spec:  # character positions in the text (Python string indices)
                a, b = int(spec["start"]), int(spec["end"])
                if not 0 <= a < b <= len(text):
                    raise WriteError(f"start/end must satisfy 0 <= start < end <= {len(text)}.")
                spans = [(_u16(text[:a]), _u16(text[:b]))]
            else:
                raise WriteError("Each range needs match=... (optionally nth / all) or start and end.")
            for a, b in spans:
                styles = _split_styles(styles, a, b, total)
                for st in styles:
                    if a <= st["range"][0] and st["range"][1] <= b:
                        _style_props(st, spec)
                report.append({"text": _u16_slice(text, a, b), "range": [a, b]})
        styles = _merge_styles(styles)
        content["styles"] = styles
        m["content"] = json.dumps(content, ensure_ascii=False)
        m["is_rich_text"] = len(styles) > 1
        _sync_text_flags(m, styles)
        return {"segment_id": segment_id, "text": text, "styled": report, "styles": len(styles)}

    CANVAS_BLUR = {1: 0.0625, 2: 0.375, 3: 0.75, 4: 1.0}

    def set_clip_canvas(self, segment_id: str | None, mode: str | None, color: str | None, blur: int | None,
                        image: str | None, all_clips: bool) -> dict[str, Any]:
        main = next(t for t in self.tracks if t["type"] == "video")
        if all_clips:
            segs = list(main["segments"])
        else:
            if not segment_id:
                raise WriteError("Give segment_id, or all_clips=true.")
            track, seg, _ = self.find_segment(segment_id)
            if track is not main:
                raise WriteError("Background (canvas) applies to clips on the main video track only, as in CapCut.")
            segs = [seg]
        if mode not in (None, "none", "color", "blur", "image"):
            raise WriteError("mode must be 'color', 'blur', 'image' or None (no background = black).")
        patch: dict[str, Any] = {"type": "canvas_color", "color": "", "image": "", "blur": 0.0,
                                 "album_image": "", "image_id": "", "image_name": ""}
        if mode == "color":
            c = (color or "#000000").lstrip("#")
            if len(c) == 6:
                c += "ff"
            if len(c) != 8:
                raise WriteError("color must be #RRGGBB or #RRGGBBAA.")
            int(c, 16)
            patch["color"] = "#" + c.lower()
        elif mode == "blur":
            lv = int(blur or 2)
            if lv not in self.CANVAS_BLUR:
                raise WriteError("blur is the CapCut level 1..4 (light to strongest).")
            patch.update(type="canvas_blur", blur=self.CANVAS_BLUR[lv])
        elif mode == "image":
            if not image or not Path(image).expanduser().is_file():
                raise WriteError("mode='image' needs image=<path to a picture>.")
            p = Path(image).expanduser().resolve()
            if p.suffix.lower() not in IMAGE_EXT:
                raise WriteError(f"{p.name} is not an image.")
            patch.update(type="canvas_image", image=str(p), image_name=p.stem)
        canv = {m["id"]: m for m in self.materials.setdefault("canvases", [])}
        tpl = next(r["material"] for r in _tpl("video")["refs"] if r["kind"] == "canvases")
        done = 0
        for s in segs:
            mine = next((canv[r] for r in s["extra_material_refs"] if r in canv), None)
            if mine is None:
                mine = copy.deepcopy(tpl)
                mine["id"] = new_id()
                self.materials["canvases"].append(mine)
                s["extra_material_refs"].append(mine["id"])
            mine.update(patch)
            done += 1
        return {"clips": done, "background": mode or "none",
                **({"color": patch["color"]} if mode == "color" else {}),
                **({"blur_level": int(blur or 2)} if mode == "blur" else {}),
                **({"image": patch["image"]} if mode == "image" else {})}

    def import_subtitles(self, path: str, offset_s: float, track_index: int | None, font: str | None,
                         font_size: float, color: str, stroke_color: str | None, stroke_width: float, x: float,
                         y: float, scale: float, align: str, uppercase: bool, text_style: dict[str, Any] | None,
                         anims: dict[str, tuple] | None, use_word_timing: bool,
                         max_chars: int | None = None, glossary: dict[str, str] | None = None) -> dict[str, Any]:
        cues, fixed = parse_subtitles(path), {}
        if glossary:
            from capcut_glossary import Glossary  # here, not at the top: it imports this module
            terms = Glossary(glossary)
            cues = terms.cues(cues)  # before long lines are split, so a term is never cut in two
            fixed = terms.report()
        cues = sorted(split_cues(cues, max_chars), key=lambda c: c["start"])
        frame = self._frame()
        if track_index is None:  # a fresh text track keeps the subtitles together
            tpl_track = copy.deepcopy(_tpl("text")["track"])
            tpl_track.update(id=new_id(), segments=[], name="", is_default_name=True, flag=0, attribute=0)
            self.tracks.append(tpl_track)
            track_index = len(self.tracks) - 1
        elif not 0 <= track_index < len(self.tracks) or self.tracks[track_index]["type"] != "text":
            raise WriteError(f"Track {track_index} is not a text track.")
        made, skipped, notes = [], 0, []
        for i, c in enumerate(cues):
            start = max(0.0, c["start"] + offset_s)
            end = c["end"] + offset_s
            if i + 1 < len(cues):  # never overlap the next cue on the same track
                end = min(end, cues[i + 1]["start"] + offset_s)
            start_us = int(round(round(start * US / frame) * frame))
            end_us = int(round(round(end * US / frame) * frame))
            if end_us - start_us < frame:
                skipped += 1
                continue
            text = c["text"].upper() if uppercase else c["text"]
            try:
                r = self.add_text(text, start_us / US, (end_us - start_us) / US, track_index, font, font_size, color,
                                  stroke_color, stroke_width, x, y, scale, align)
            except WriteError as e:
                if "already has a clip" in str(e):
                    skipped += 1
                    continue
                raise
            sid = r["segment_id"]
            if text_style:
                self.update_text(sid, **text_style)
            if anims:
                wt = None
                if "caption" in anims and use_word_timing and c.get("words"):
                    base = start_us / US
                    seg_len = (end_us - start_us) / US
                    wt = [[min(max(0.0, w["start"] + offset_s - base), seg_len),
                           min(max(0.0, w["end"] + offset_s - base), seg_len)] for w in c["words"]]
                    for j in range(1, len(wt)):  # keep words in order even if the JSON overlaps slightly
                        wt[j][0] = max(wt[j][0], wt[j - 1][1])
                        wt[j][1] = max(wt[j][1], wt[j][0])
                self.set_text_animation(sid, anims, False, wt)
            made.append({"segment_id": sid, "start_s": start_us / US, "end_s": end_us / US, "text": text})
        if skipped:
            notes.append(f"{skipped} cue(s) skipped: shorter than one frame or clashing with an existing text.")
        with_words = sum(1 for c in cues if c.get("words"))
        self._last_import_ids = [x["segment_id"] for x in made]
        return {"track": track_index, "imported": len(made), "cues_in_file": len(cues),
                "cues_with_word_timing": with_words, "first": made[:5], "last": made[-1:] if len(made) > 5 else [],
                **fixed, **({"notes": notes} if notes else {})}

    def set_audio_denoise(self, segment_id: str, enable: bool) -> dict[str, Any]:
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] not in ("video", "audio"):
            raise WriteError("Noise reduction applies to audio clips and video clips with sound.")
        if track["type"] == "video":
            mat = self._material_of(seg)
            if mat.get("type") == "photo" or not mat.get("has_audio", True):
                raise WriteError("This clip has no sound.")
        if enable and not DENOISE_MODEL.exists():
            raise WriteError(f"CapCut's noise model is missing ({DENOISE_MODEL}); has CapCut been moved or updated?")
        mats = self.materials.setdefault("realtime_denoises", [])
        ids = {m["id"]: m for m in mats}
        mine = next((ids[r] for r in seg["extra_material_refs"] if r in ids), None)
        if mine is None:
            mine = {"id": new_id(), "type": "realtime_denoise", "is_denoise": False, "denoise_mode": 1.0,
                    "denoise_rate": 1.0, "path": DENOISE_PATH, "sami_name": "denoise_v2", "sami_version": "1.0",
                    "sami_type": 2, "is_from_hd_sounds": False}
            mats.append(mine)
            seg["extra_material_refs"].append(mine["id"])
        # as CapCut 9.8 writes it: on = is_denoise true + rate 0.85; off = false + 1.0 (2390 / 143 real drafts)
        mine.update(is_denoise=bool(enable), denoise_rate=0.85 if enable else 1.0, path=DENOISE_PATH)
        return {"segment_id": segment_id, "noise_reduction": bool(enable)}

    # -- the project's media bin (Media panel), kept in draft_meta_info.json "draft_materials"
    @property
    def meta(self) -> dict[str, Any]:
        if not hasattr(self, "_meta"):
            mp = self.folder / "draft_meta_info.json"
            self._meta = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {}
            self._meta_dirty = False
        return self._meta

    def _bin_group(self, gtype: int = 0) -> list[dict[str, Any]]:
        groups = self.meta.setdefault("draft_materials", [])
        g = next((x for x in groups if x.get("type") == gtype), None)
        if g is None:
            g = {"type": gtype, "value": []}
            groups.append(g)
        return g.setdefault("value", [])

    def _used_paths(self) -> dict[str, int]:
        used: dict[str, int] = {}
        mats = {m["id"]: m for k in ("videos", "audios") for m in self.materials.get(k, [])}
        for t in self.tracks:
            for s in t["segments"]:
                m = mats.get(s["material_id"])
                if m and m.get("path"):
                    used[m["path"]] = used.get(m["path"], 0) + 1
        return used

    def list_bin(self) -> list[dict[str, Any]]:
        used = self._used_paths()
        out = []
        for x in self._bin_group(0):
            path = x.get("file_Path") or ""
            if not path:
                continue
            out.append({"id": x.get("id"), "name": Path(path).name, "path": path, "kind": x.get("metetype"),
                        "duration_s": round((x.get("duration") or 0) / US, 3) if x.get("metetype") != "photo" else None,
                        "size": f"{x.get('width')}x{x.get('height')}" if x.get("width") else None,
                        "on_timeline": used.get(path, 0), "missing": not Path(path).exists()})
        return out

    def import_media(self, paths: list[str], recursive: bool) -> dict[str, Any]:
        files: list[Path] = []
        for raw in paths:
            p = Path(raw).expanduser()
            if p.is_dir():
                it = p.rglob("*") if recursive else p.iterdir()
                files += sorted(f for f in it if f.is_file() and not f.name.startswith("."))
            elif p.is_file():
                files.append(p)
            else:
                raise WriteError(f"Not found: {p}")
        bin_ = self._bin_group(0)
        have = {x.get("file_Path") for x in bin_}
        added, skipped = [], []
        now = int(time.time())
        for f in files:
            if str(f) in have:
                skipped.append({"name": f.name, "why": "already in the media bin"})
                continue
            try:
                info = probe(str(f))
            except WriteError as e:
                skipped.append({"name": f.name, "why": str(e)[:120]})
                continue
            kind = {"video": "video", "photo": "photo", "audio": "music"}[info["kind"]]
            if f.suffix.lower() == ".gif":
                kind = "gif"
            dur = 5_000_000 if kind == "photo" else info["duration_us"]  # CapCut lists stills as 5 s
            entry = {"ai_group_type": "", "create_time": -1, "duration": dur, "enter_from": 0, "extra_info": f.name,
                     "file_Path": str(f), "height": info["height"], "id": str(uuid.uuid4()).upper(),
                     "import_time": now, "import_time_ms": now * 1_000_000, "item_source": 1, "material_color_tag": "",
                     "md5": "", "metetype": kind,
                     "roughcut_time_range": {"duration": -1, "start": -1} if kind == "photo" else {"duration": dur, "start": 0},
                     "sub_time_range": {"duration": -1, "start": -1}, "type": 0, "width": info["width"]}
            bin_.append(entry)
            have.add(str(f))
            added.append({"name": f.name, "kind": kind, "id": entry["id"]})
        if added:
            self._meta_dirty = True
        return {"imported": len(added), "skipped": skipped[:20], "skipped_count": len(skipped), "items": added[:50]}

    def remove_from_bin(self, items: list[str], force: bool) -> dict[str, Any]:
        bin_ = self._bin_group(0)
        used = self._used_paths()
        keep, removed, refused = [], [], []
        wanted = {i.strip() for i in items}
        for x in bin_:
            path = x.get("file_Path") or ""
            if x.get("id") in wanted or path in wanted or Path(path).name in wanted:
                if used.get(path) and not force:
                    refused.append(Path(path).name)
                    keep.append(x)
                else:
                    removed.append(Path(path).name)
            else:
                keep.append(x)
        if refused and not removed:
            raise WriteError(f"Still used on the timeline: {', '.join(refused[:8])}. Delete those clips first "
                             "(the timeline does not need the bin entry, so force=true also works).")
        if not removed:
            raise WriteError("None of those are in the media bin (see capcut_list_media_bin).")
        bin_[:] = keep
        self._meta_dirty = True
        return {"removed": removed, "kept_because_used": refused}

    def relink_media(self, search_dir: str | None = None, mapping: dict[str, str] | None = None,
                     dry_run: bool = False, search_dirs: list[str] | None = None,
                     auto: bool = True, all_timelines: bool = True) -> dict[str, Any]:
        """Point missing media (timeline clips, secondary timelines, and bin entries) at their new location."""
        missing: set[str] = set()
        existing: set[str] = set()

        def _scan_mats(mats_dict: dict[str, Any]) -> None:
            for k in ("videos", "audios"):
                for m in mats_dict.get(k, []) or []:
                    raw = m.get("path") or ""
                    if not raw:
                        continue
                    res = _resolve_draft_path(self.folder, raw)
                    if Path(res).exists():
                        existing.add(res)
                    elif not _is_internal_capcut_path(raw) or (mapping and raw in mapping):
                        missing.add(raw)

        _scan_mats(self.materials)

        secondary: list[tuple[str, str, Path, dict[str, Any]]] = []
        skipped_timelines: list[dict[str, Any]] = []
        if all_timelines:
            import capcut_timelines as ctl
            for tid, tname, tpath in ctl.secondary_timeline_paths(self.folder):
                try:
                    raw_bytes = tpath.read_bytes()
                    if not raw_bytes.startswith(b"{"):
                        skipped_timelines.append({"id": tid, "name": tname, "reason": "encrypted"})
                        continue
                    tdata = json.loads(raw_bytes.decode("utf-8"))
                except (OSError, UnicodeDecodeError, ValueError):
                    skipped_timelines.append({"id": tid, "name": tname, "reason": "unreadable"})
                    continue
                secondary.append((tid, tname, tpath, tdata))
                _scan_mats(tdata.get("materials") or {})

        for x in self._bin_group(0):
            raw = x.get("file_Path") or ""
            if not raw:
                continue
            res = _resolve_draft_path(self.folder, raw)
            if Path(res).exists():
                existing.add(res)
            elif not _is_internal_capcut_path(raw) or (mapping and raw in mapping):
                missing.add(raw)

        extra_meta = {}
        if secondary or skipped_timelines:
            extra_meta["timelines_checked"] = 1 + len(secondary)
        if skipped_timelines:
            extra_meta["skipped_timelines"] = skipped_timelines

        if not missing:
            return {"missing_before": 0, "relinked": [], "rejected": [], "still_missing": [],
                    "dry_run": dry_run, **({"timelines_updated": []} if secondary else {}), **extra_meta}

        cands_map: dict[str, list[Path]] = {old: [] for old in missing}
        if mapping:
            for old, new in mapping.items():
                p = Path(new).expanduser()
                if not p.is_file():
                    raise WriteError(f"New file not found: {new}")
                if old in cands_map:
                    cands_map[old].append(p)
                else:
                    cands_map[old] = [p]
                    missing.add(old)

        dirs = [d for d in ([search_dir] if search_dir else []) + list(search_dirs or []) if d]
        for sd in dirs:
            if not Path(sd).expanduser().is_dir():
                raise WriteError(f"Folder not found: {sd}")
        if dirs or auto:
            auto_map = _auto_find_candidates(self.folder, missing, existing, dirs or None, use_spotlight=auto)
            for old, found_list in auto_map.items():
                seen = {str(p) for p in cands_map.get(old, [])}
                for p in found_list:
                    if str(p) not in seen:
                        cands_map.setdefault(old, []).append(p)
                        seen.add(str(p))

        # sanity: verify up to top 8 candidates per missing path (kind, duration within 0.25 s, photo dimensions)
        report, bad = [], []
        for old in sorted(missing):
            cands = cands_map.get(old) or []
            if not cands:
                continue
            mats = [m for k in ("videos", "audios") for m in self.materials.get(k, []) if m.get("path") == old]
            sec_mats = [m for _, _, _, tdata in secondary for k in ("videos", "audios")
                        for m in (tdata.get("materials") or {}).get(k, []) or [] if m.get("path") == old]
            all_mats = mats or sec_mats
            total_clip_refs = len(mats) + len(sec_mats)
            is_photo_mat = bool(all_mats and all_mats[0].get("type") == "photo")
            exp_dur = int(all_mats[0].get("duration") or 0) if all_mats else 0
            exp_w = int(all_mats[0].get("width") or 0) if all_mats else 0
            exp_h = int(all_mats[0].get("height") or 0) if all_mats else 0
            matched: dict[str, Any] | None = None
            last_fail: dict[str, Any] | None = None
            for cand in cands[:8]:
                new = str(cand)
                try:
                    info = probe(new)
                except WriteError as e:
                    last_fail = {"old": old, "new": new, "why": str(e)[:100]}
                    continue
                if all_mats:
                    if is_photo_mat != (info["kind"] == "photo"):
                        last_fail = {"old": old, "new": new, "why": f"kind mismatch ({info['kind']})"}
                        continue
                    if is_photo_mat and exp_w > 0 and exp_h > 0:
                        if {(info["width"], info["height"]), (info["height"], info["width"])}.isdisjoint({(exp_w, exp_h)}):
                            last_fail = {"old": old, "new": new, "why": "different image dimensions"}
                            continue
                    if not is_photo_mat and exp_dur > 0:
                        if abs(info["duration_us"] - exp_dur) > 250_000:
                            last_fail = {"old": old, "new": new, "why": "different length; looks like another file"}
                            continue
                matched = {"old": old, "new": new, "clips": total_clip_refs}
                break
            if matched:
                report.append(matched)
            elif last_fail:
                bad.append(last_fail)

        timelines_updated: list[dict[str, Any]] = []
        if not dry_run and report:
            ok = {r["old"]: r["new"] for r in report}
            for k in ("videos", "audios"):
                for m in self.materials.get(k, []):
                    if m.get("path") in ok:
                        m["path"] = ok[m["path"]]
            for x in self._bin_group(0):
                if x.get("file_Path") in ok:
                    x["file_Path"] = ok[x["file_Path"]]
                    self._meta_dirty = True
            if secondary:
                stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
                bdir = BACKUPS / self.folder.name
                for tid, tname, tpath, tdata in secondary:
                    updated_mats = 0
                    tmats = tdata.get("materials") or {}
                    for k in ("videos", "audios"):
                        for m in tmats.get(k, []) or []:
                            if m.get("path") in ok:
                                m["path"] = ok[m["path"]]
                                updated_mats += 1
                    if updated_mats:
                        bdir.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(tpath, bdir / f"{stamp}_tl_{tid[:8]}_draft_info.json")
                        tdata["update_time"] = now_us() // US
                        blob = json.dumps(tdata, ensure_ascii=False, separators=(",", ":"))
                        tmp = tpath.with_name(tpath.name + ".mcp-tmp")
                        tmp.write_text(blob, encoding="utf-8")
                        tmp.replace(tpath)
                        timelines_updated.append({"id": tid, "name": tname, "updated_materials": updated_mats})
                        _prune_backups(bdir)
        elif dry_run and report and secondary:
            ok_paths = {r["old"] for r in report}
            for tid, tname, _, tdata in secondary:
                tmats = tdata.get("materials") or {}
                cnt = sum(1 for k in ("videos", "audios") for m in (tmats.get(k, []) or []) if m.get("path") in ok_paths)
                if cnt:
                    timelines_updated.append({"id": tid, "name": tname, "updated_materials": cnt})

        still = sorted(m for m in missing if m not in {r["old"] for r in report})
        out: dict[str, Any] = {"missing_before": len(missing), "relinked": report, "rejected": bad,
                              "still_missing": still[:30], "dry_run": dry_run, **extra_meta}
        if secondary:
            out["timelines_updated"] = timelines_updated
        return out

    def replace_media(self, segment_id: str, path: str, source_start_s: float | None) -> dict[str, Any]:
        """Swap a clip's media file, keeping its timing, position, colour, masks, keyframes and animations."""
        track, seg, _ = self.find_segment(segment_id)
        if track["type"] not in ("video", "audio"):
            raise WriteError("Replace works on video, image and audio clips.")
        info = probe(path)
        kind = "videos" if track["type"] == "video" else "audios"
        old = next(m for m in self.materials[kind] if m["id"] == seg["material_id"])
        if track["type"] == "video" and info["kind"] == "audio":
            raise WriteError("That file has no picture; a video-track clip needs a video or image.")
        if track["type"] == "audio" and not info["has_audio"]:
            raise WriteError("That file has no sound.")
        if self._is_curve_speed(seg):
            raise WriteError("Clips with a speed curve cannot be replaced here.")
        users = [s for t in self.tracks for s in t["segments"] if s["material_id"] == old["id"]]
        m = copy.deepcopy(old) if len(users) > 1 else old
        if m is not old:
            m["id"] = new_id()
            self.materials[kind].append(m)
            seg["material_id"] = m["id"]
        notes = []
        speed = float(seg.get("speed") or 1.0)
        need = int(round(seg["target_timerange"]["duration"] * speed))
        if kind == "videos":
            m.update(type=info["kind"], path=info["path"], material_name=Path(path).name, duration=info["duration_us"],
                     width=info["width"], height=info["height"], has_audio=info["has_audio"],
                     local_material_id=str(uuid.uuid4()))
            if m.get("matting", {}).get("flag"):
                notes.append("Background removal was on: CapCut recomputes it for the new file when opened.")
        else:
            m.update(path=info["path"], name=Path(path).name, duration=info["duration_us"],
                     local_material_id=str(uuid.uuid4()), wave_points=[])
        src = seg.get("source_timerange") or {"start": 0, "duration": need}
        if info["kind"] == "photo":
            seg["source_timerange"] = {"start": 0, "duration": seg["target_timerange"]["duration"]}
        else:
            start = int(round(source_start_s * US)) if source_start_s is not None else int(src.get("start") or 0)
            if start + need > info["duration_us"]:
                if source_start_s is None and need <= info["duration_us"]:
                    start = 0
                    notes.append("The old in-point is past the new file's end; using the new file from its start.")
                else:
                    raise WriteError(f"The new file is {info['duration_us'] / US:.2f}s long but the clip needs "
                                     f"{need / US:.2f}s from {start / US:.2f}s. Shorten the clip first "
                                     "(capcut_update_segment duration_s) or pick a longer file.")
            seg["source_timerange"] = {"start": start, "duration": need}
        if seg.get("common_keyframes") and info["kind"] != "photo" and seg["source_timerange"]["start"] != src.get("start"):
            notes.append("Keyframes follow source time; the in-point changed, so check their timing.")
        return {"segment_id": segment_id, "new_file": Path(path).name, "kind": info["kind"],
                "source_start_s": seg["source_timerange"]["start"] / US, **({"notes": notes} if notes else {})}

    def delete_segment(self, segment_id: str) -> dict[str, Any]:
        for ti, t in enumerate(self.tracks):
            for s in t["segments"]:
                if s["id"] == segment_id:
                    t["segments"].remove(s)
                    drop = {s["material_id"], *s.get("extra_material_refs", [])}
                    still_used = {x["material_id"] for tr in self.tracks for x in tr["segments"]}
                    for kind, items in self.materials.items():
                        if isinstance(items, list):
                            self.materials[kind] = [
                                m for m in items
                                if not (isinstance(m, dict) and m.get("id") in drop and m.get("id") not in still_used)
                            ]
                    removed_track = False
                    if not t["segments"] and ti != 0 and not t.get("name"):
                        # drop the now-empty extra track; keep the main one and named tracks
                        self.tracks.remove(t)
                        removed_track = True
                    return {"deleted": segment_id, "track": ti, "removed_empty_track": removed_track}
        raise WriteError(f"No segment with id {segment_id}. Use capcut_list_segments to get ids.")

    # -- ripple cut
    def _fade_of(self, seg: dict[str, Any]) -> tuple[float, float]:
        ids = {m["id"]: m for m in self.materials.get("audio_fades", [])}
        m = next((ids[r] for r in seg["extra_material_refs"] if r in ids), None)
        return ((m["fade_in_duration"] / US, m["fade_out_duration"] / US) if m else (0.0, 0.0))

    def _soften_cut(self, seg_id: str, side: str, fade_s: float) -> None:
        """Short audio fade on the side of a clip that now sits on a splice (no click)."""
        if fade_s <= 0:
            return
        try:
            track, seg, _ = self.find_segment(seg_id)
        except WriteError:
            return
        if track["type"] not in ("video", "audio"):
            return
        mat = self._mat_index().get(seg["material_id"], ("", {}))[1]
        if mat.get("type") == "photo" or (track["type"] == "video" and not mat.get("has_audio", True)):
            return
        if float(seg.get("volume") if seg.get("volume") is not None else 1.0) <= 0:
            return
        fi, fo = self._fade_of(seg)
        dur = seg["target_timerange"]["duration"] / US
        if side == "in":
            fi = max(fi, fade_s)
        else:
            fo = max(fo, fade_s)
        if fi + fo <= dur:
            self.set_audio_fade(seg_id, fi, fo)

    def _is_bed(self, track: dict[str, Any], seg: dict[str, Any], bed_ids: set[str]) -> bool:
        """Segments that should run on through a cut (shortened) instead of being spliced (jump cut)."""
        if seg["id"] in bed_ids:
            return True
        kind, mat = self._mat_index().get(seg["material_id"], ("", {}))
        if kind not in ("videos", "audios"):
            return True  # text, sticker, effect, filter, adjustment layer: no media to splice
        if kind == "videos" and mat.get("type") == "photo":
            return True
        if kind == "audios":
            if mat.get("type") in ("music",):
                return True
            total = max(1, self.data.get("duration") or 1)
            if track["type"] == "audio" and seg["target_timerange"]["duration"] > 0.6 * total:
                return True  # a background music bed laid under most of the video
        return False

    @staticmethod
    def _shift_seg_kf(seg: dict[str, Any], lo: int, hi: int, delta: int) -> None:
        """Segment-time keyframes (text / sticker / effect): drop those in [lo, hi), move later ones by -delta."""
        for c in seg.get("common_keyframes") or []:
            kl = []
            for k in c.get("keyframe_list") or []:
                t = k["time_offset"]
                if lo <= t < hi:
                    continue
                if t >= hi:
                    k["time_offset"] = t - delta
                kl.append(k)
            c["keyframe_list"] = kl

    def ripple_cut(self, ranges: list[tuple[float, float]], bed_ids: list[str] | None = None,
                   audio_fade_s: float = 0.03) -> dict[str, Any]:
        """Remove timeline ranges on every track and close the gap (Ripple Delete over a time range)."""
        frame = self._frame()
        snap = lambda t: int(round(round(t * US / frame) * frame))
        rs = sorted({(snap(a), snap(b)) for a, b in ranges}, reverse=True)
        if not rs:
            raise WriteError("Pass at least one range [start_s, end_s].")
        for (a, b), nxt in zip(rs, rs[1:] + [None]):
            if b - a < frame:
                raise WriteError(f"Range {a / US:.3f}..{b / US:.3f}s is shorter than one frame.")
            if a < 0:
                raise WriteError("Ranges must start at >= 0 s.")
            if nxt and nxt[1] > a:
                raise WriteError("Ranges overlap; merge them first.")
        beds = set(bed_ids or [])
        report: list[dict[str, Any]] = []
        before_dur = self.recompute_duration()
        for a, b in rs:  # last range first: earlier times stay valid
            d = b - a
            acts: dict[str, list[str]] = {"spliced": [], "trimmed": [], "shortened": [], "deleted": [], "moved": 0}
            for track in list(self.tracks):
                for seg in list(track["segments"]):
                    if seg not in track["segments"]:
                        continue
                    s = seg["target_timerange"]["start"]
                    e = s + seg["target_timerange"]["duration"]
                    if e <= a:
                        continue
                    if s >= b:
                        seg["target_timerange"]["start"] = s - d
                        acts["moved"] += 1
                        continue
                    bed = self._is_bed(track, seg, beds)
                    sid = seg["id"]
                    if s >= a and e <= b:
                        self.delete_segment(sid)
                        acts["deleted"].append(sid)
                    elif s < a and e > b:  # spans the whole range
                        if bed:
                            seg["target_timerange"]["duration"] -= d
                            if seg.get("source_timerange"):
                                spd = float(seg.get("speed") or 1.0)
                                seg["source_timerange"]["duration"] = int(round(seg["target_timerange"]["duration"] * spd))
                            else:
                                self._shift_seg_kf(seg, a - s, b - s, d)
                            acts["shortened"].append(sid)
                        else:
                            right = self.split_segment(sid, b / US)["second"]["segment_id"]
                            mid = self.split_segment(sid, a / US)["second"]["segment_id"]
                            self.delete_segment(mid)
                            _, rseg, _ = self.find_segment(right)
                            rseg["target_timerange"]["start"] = a
                            self._soften_cut(sid, "out", audio_fade_s)
                            self._soften_cut(right, "in", audio_fade_s)
                            acts["spliced"].append(sid)
                    elif s < a:  # tail inside the range
                        if bed or e - a < frame or a - s < frame:
                            seg["target_timerange"]["duration"] = a - s
                            if seg.get("source_timerange"):
                                spd = float(seg.get("speed") or 1.0)
                                seg["source_timerange"]["duration"] = int(round((a - s) * spd))
                        else:
                            self.delete_segment(self.split_segment(sid, a / US)["second"]["segment_id"])
                        self._soften_cut(sid, "out", audio_fade_s if not bed else 0)
                        acts["trimmed"].append(sid)
                    else:  # head inside the range
                        if bed or b - s < frame or e - b < frame:
                            cut = b - s
                            seg["target_timerange"] = {"start": a, "duration": e - b}
                            src = seg.get("source_timerange")
                            if src:
                                spd = float(seg.get("speed") or 1.0)
                                src_cut = int(round(cut * spd))
                                seg["source_timerange"] = {"start": src["start"] + src_cut,
                                                           "duration": src["duration"] - src_cut}
                            else:
                                self._shift_seg_kf(seg, 0, cut, cut)
                            keep = sid
                        else:
                            keep = self.split_segment(sid, b / US)["second"]["segment_id"]
                            self.delete_segment(sid)
                            _, kseg, _ = self.find_segment(keep)
                            kseg["target_timerange"]["start"] = a
                        self._soften_cut(keep, "in", audio_fade_s if not bed else 0)
                        acts["trimmed"].append(keep)
            for track in self.tracks:
                track["segments"].sort(key=lambda x: x["target_timerange"]["start"])
            dropped = [x for t in self.tracks for x in self._drop_broken_transitions(t)]
            report.append({"start_s": a / US, "end_s": b / US, "removed_s": round(d / US, 3),
                           **{k: (len(v) if isinstance(v, list) else v) for k, v in acts.items()},
                           "spliced_ids": acts["spliced"], "shortened_ids": acts["shortened"],
                           **({"transitions_dropped_on": dropped} if dropped else {})})
        after = self.recompute_duration()
        result = {"cuts": report[::-1], "duration_before_s": round(before_dur / US, 3),
                  "duration_s": round(after / US, 3)}
        marks = self.data.get("time_marks")
        if isinstance(marks, dict) and marks.get("mark_items"):
            kept, moved, removed = [], [], []
            for mark in marks["mark_items"]:
                timerange = mark.get("time_range") or {}
                start = timerange.get("start")
                if not isinstance(start, int):
                    kept.append(mark)
                    continue
                item = {"marker_id": mark.get("id"), "title": mark.get("title"), "before_s": start / US}
                if any(a <= start < b for a, b in rs):
                    removed.append(item)
                    continue
                new_start = start - sum(b - a for a, b in rs if b <= start)
                if new_start != start:
                    timerange["start"] = new_start
                    moved.append({**item, "after_s": new_start / US})
                kept.append(mark)
            marks["mark_items"] = kept
            result["markers"] = {"moved": moved, "removed": removed}
        return result

    # -- save
    def set_canvas(self, width: int | None, height: int | None, fps: float | None) -> dict[str, Any]:
        """Project settings (Details > Modify): canvas size / ratio and frame rate. Clip positions are stored
        relative to the canvas, so they keep their place."""
        cv = self.data.setdefault("canvas_config", {})
        old = {"width": cv.get("width"), "height": cv.get("height"), "fps": self.data.get("fps")}
        if width is not None or height is not None:
            w = int(width if width is not None else cv.get("width") or 1080)
            h = int(height if height is not None else cv.get("height") or 1920)
            if not (16 <= w <= 8192 and 16 <= h <= 8192):
                raise WriteError("width / height must be 16..8192 px.")
            cv.update(width=w, height=h, ratio=_ratio(w, h))
        if fps is not None:
            if not 1 <= fps <= 120:
                raise WriteError("fps must be 1..120.")
            self.data["fps"] = float(fps)
        return {"before": old, "after": {"width": cv.get("width"), "height": cv.get("height"),
                                          "ratio": cv.get("ratio"), "fps": self.data.get("fps")}}

    def save(self) -> str:
        ensure_closed(self.folder)
        if WINDOWS and hasattr(self, "_original") and self.info_path.read_bytes() != self._original:
            raise WriteError("Draft changed since loading. Reload before editing.")
        tl = self._timeline_copy()
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
        bdir = BACKUPS / self.folder.name
        bdir.mkdir(parents=True, exist_ok=True)
        backup = bdir / f"{stamp}_draft_info.json"
        shutil.copy2(self.info_path, backup)

        dur = self.recompute_duration()
        t = now_us()
        self.data["update_time"] = t // US
        blob = json.dumps(self.data, ensure_ascii=False, separators=(",", ":"))
        _note_hand_edit(bdir, backup)
        tmp = self.info_path.with_suffix(".json.mcp-tmp")
        tmp.write_text(blob, encoding="utf-8")
        tmp.replace(self.info_path)
        if tl:
            try:
                _atomic_text(tl, blob)
            except OSError:
                shutil.copy2(backup, self.info_path)
                raise
        if WINDOWS:
            self._original = blob.encode("utf-8")
        _touch_project_timeline(self.folder, self.data.get("id"), t, set_main=False)
        if getattr(self, "_meta_dirty", False):
            meta_path = self.folder / "draft_meta_info.json"
            if meta_path.exists():
                shutil.copy2(meta_path, bdir / f"{stamp}_draft_meta_info.json")
            mtmp = meta_path.with_suffix(".json.mcp-tmp")
            mtmp.write_text(json.dumps(self._meta, ensure_ascii=False), encoding="utf-8")
            mtmp.replace(meta_path)
            self._meta_dirty = False
        _touch_meta(self.folder, dur, t)
        _remember_written(bdir, self.data.get("id"), blob)
        _prune_backups(bdir)
        return str(backup)


# What this server last wrote, kept per timeline next to the backups (a backup is the state BEFORE an edit), so
# capcut_review_edits can tell what was changed by hand in CapCut since.
def _written_path(bdir: Path, timeline_id: Any) -> Path:
    return bdir / f"written_{re.sub(r'[^0-9A-Za-z-]', '', str(timeline_id or 'main'))}.json"


def _hand_path(bdir: Path, timeline_id: Any) -> Path:
    p = _written_path(bdir, timeline_id)
    return p.with_name("before_hand_" + p.name.removeprefix("written_"))


def _remember_written(bdir: Path, timeline_id: Any, blob: str) -> None:
    try:
        bdir.mkdir(parents=True, exist_ok=True)
        _atomic_text(_written_path(bdir, timeline_id), blob)
    except OSError:
        pass  # only a convenience: never fail an edit for it


def edit_signature(data: dict[str, Any]) -> list[Any]:
    """The timeline as an editor sees it; equal for a draft CapCut merely opened and saved again."""
    texts = {m["id"]: m.get("content") for m in data.get("materials", {}).get("texts") or [] if isinstance(m, dict)}
    trans = {m["id"]: m.get("name") for m in data.get("materials", {}).get("transitions") or [] if isinstance(m, dict)}
    rows = []
    for t in data.get("tracks") or []:
        for s in t.get("segments") or []:
            r = s["target_timerange"]
            try:
                text = json.loads(texts[s["material_id"]])["text"] if s["material_id"] in texts else None
            except (ValueError, KeyError, TypeError):
                text = None
            rows.append([s["id"], round(r["start"] / 1000), round(r["duration"] / 1000),
                         round(((s.get("source_timerange") or {}).get("start") or 0) / 1000),
                         s.get("visible") is not False, bool(int(t.get("attribute") or 0) & 2), text,
                         round(float(s.get("volume", 1.0)), 3),
                         [trans[x] for x in s.get("extra_material_refs") or [] if x in trans]])
    return sorted(rows, key=lambda x: x[0])


def _note_hand_edit(bdir: Path, on_disk: Path) -> None:
    """Before a write: if the draft on disk is no longer what this server last wrote, keep that version as the
    baseline of the hand edits (the write below would otherwise replace it)."""
    try:
        now = json.loads(on_disk.read_text(encoding="utf-8-sig"))
        last = _written_path(bdir, now.get("id"))
        if last.exists() and edit_signature(json.loads(last.read_text(encoding="utf-8"))) != edit_signature(now):
            shutil.copy2(last, _hand_path(bdir, now.get("id")))
    except (OSError, ValueError, KeyError, TypeError):
        pass


def edit_baseline(folder: Path, data: dict[str, Any], before: str | None = None) -> tuple[dict[str, Any], str]:
    """(draft data, where it comes from) to compare the current draft with: a named backup, or the version this
    server wrote before the hand edits."""
    bdir = BACKUPS / folder.name
    if before:
        if before not in list_backups(folder.name):
            raise WriteError(f"Backup '{before}' not found. Use capcut_restore_backup(list_only=true) for the names.")
        return json.loads((bdir / before).read_text(encoding="utf-8-sig")), f"backup {before}"
    now = edit_signature(data)
    for p, what in ((_written_path(bdir, data.get("id")), "last version written by this server"),
                    (_hand_path(bdir, data.get("id")), "version before the last hand edits")):
        if p.exists():
            old = json.loads(p.read_text(encoding="utf-8"))
            if edit_signature(old) != now:
                return old, f"{what} ({time.strftime('%d/%m/%Y %H:%M', time.localtime(p.stat().st_mtime))})"
    if _written_path(bdir, data.get("id")).exists():
        raise WriteError("No hand edits since this server last wrote the draft. To compare with an older version "
                         "pass before=<backup name>.")
    for name in list_backups(folder.name):
        old = json.loads((bdir / name).read_text(encoding="utf-8-sig"))
        if old.get("id") == data.get("id") and edit_signature(old) != now:
            return old, f"backup {name} (may include edits made by this server too)"
    raise WriteError("No earlier version to compare with; pass before=<backup name>.")


def _prune_backups(bdir: Path, keep: int | None = None) -> None:
    if keep is None:
        keep = int(os.environ.get("CAPCUT_MCP_MAX_BACKUPS") or 30)
    if keep <= 0 or not bdir.is_dir():
        return
    infos = sorted(bdir.glob("*_draft_info.json"), key=lambda p: p.name, reverse=True)
    for old in infos[keep:]:
        stamp = old.name.removesuffix("_draft_info.json")
        old.unlink(missing_ok=True)
        (bdir / f"{stamp}_draft_meta_info.json").unlink(missing_ok=True)


def _prune_root_backups(keep: int = 20) -> None:
    if keep <= 0 or not BACKUPS.is_dir():
        return
    roots = sorted(BACKUPS.glob("root_meta_info.*.json"), key=lambda p: p.name, reverse=True)
    for old in roots[keep:]:
        old.unlink(missing_ok=True)


def _touch_project_timeline(folder: Path, tl_id: str | None, t: int, set_main: bool = False) -> None:
    if not tl_id:
        return
    pp = folder / "Timelines" / "project.json"
    if not pp.exists():
        return
    try:
        proj = json.loads(pp.read_text(encoding="utf-8"))
        changed = False
        for e in proj.get("timelines") or []:
            if e.get("id") == tl_id:
                e["update_time"] = t
                changed = True
        if set_main and any(e.get("id") == tl_id and not e.get("is_marked_delete") for e in proj.get("timelines") or []):
            proj["main_timeline_id"] = tl_id
            proj["update_time"] = t
            changed = True
        if changed:
            tmp = pp.with_name(pp.name + ".mcp-tmp")
            tmp.write_text(json.dumps(proj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            tmp.replace(pp)
    except (OSError, UnicodeDecodeError, ValueError):
        pass


def _atomic_text(path: Path, blob: str) -> None:
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        tmp.write_text(blob, encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _touch_meta(folder: Path, duration: int, t: int) -> None:
    meta = folder / "draft_meta_info.json"
    if meta.exists():
        m = json.loads(meta.read_text(encoding="utf-8"))
        m["tm_duration"] = duration
        m["tm_draft_modified"] = t
        _atomic_text(meta, json.dumps(m, ensure_ascii=False))
    root = folder.parent / "root_meta_info.json"
    if root.exists() and not capcut_running(max_age=1.0):  # CapCut owns the project list while it runs
        r = json.loads(root.read_text(encoding="utf-8"))
        for e in r.get("all_draft_store", []):
            if Path(e.get("draft_fold_path") or ".") == folder:
                e["tm_duration"] = duration
                e["tm_draft_modified"] = t
        _atomic_text(root, json.dumps(r, ensure_ascii=False))


# ---------------------------------------------------------------- new draft

def _ratio(w: int, h: int) -> str:
    for name, (a, b) in {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1), "4:3": (4, 3),
                         "3:4": (3, 4), "4:5": (4, 5), "21:9": (21, 9), "2:1": (2, 1)}.items():
        if w * b == h * a:
            return name
    return "custom"


def create_draft(root: Path, name: str, width: int, height: int, fps: float) -> Path:
    ensure_closed()
    if not name.strip() or "/" in name:
        raise WriteError("Draft name must be non-empty and contain no '/'.")
    if WINDOWS and (Path(name).name != name or name in (".", "..") or name.endswith((" ", "."))
                    or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or Path(name).is_reserved()):
        raise WriteError("Invalid Windows project name.")
    BACKUPS.mkdir(parents=True, exist_ok=True)
    folder = root / name
    if folder.exists():
        raise WriteError(f"A draft folder named '{name}' already exists. Choose another name.")
    t = now_us()
    timeline_id, project_id, draft_id = new_id(), new_id(), new_id()

    info = _tpl("skeleton_info")
    if WINDOWS:
        for key in ("platform", "last_modified_platform"):
            info[key] = dict(os="windows", app_source="cc", app_id=359289, app_version="9.8.0",
                             os_version="", device_id="", hard_disk_id="", mac_address="")
    info.update(id=timeline_id, name="", duration=0, fps=float(fps), create_time=t // US, update_time=t // US)
    info["canvas_config"] = {"ratio": _ratio(width, height), "width": width, "height": height, "background": None}
    blob = json.dumps(info, ensure_ascii=False, separators=(",", ":"))

    tdir = folder / "Timelines" / timeline_id
    tdir.mkdir(parents=True)
    (draft_file(folder)).write_text(blob, encoding="utf-8")
    (draft_file(tdir)).write_text(blob, encoding="utf-8")
    (folder / "Timelines" / "project.json").write_text(json.dumps({
        "config": {"color_space": -1, "hdr_vivid": False, "mixed_track_mode_on": False,
                   "render_index_track_mode_on": False, "use_float_render": True},
        "create_time": t, "id": project_id, "main_timeline_id": timeline_id,
        "timelines": [{"create_time": t, "id": timeline_id, "is_marked_delete": False,
                       "name": "Timeline 01", "update_time": t}],
        "update_time": t, "version": 0}, separators=(",", ":")), encoding="utf-8")
    (folder / "timeline_layout.json").write_text(json.dumps({
        "dockItems": [{"dockIndex": 0, "ratio": 1, "timelineIds": [timeline_id], "timelineNames": ["Timeline 01"]}],
        "layoutOrientation": 1}, separators=(",", ":")), encoding="utf-8")
    (folder / "draft_settings").write_text(
        f"[General]\ncloud_last_modify_platform={'windows' if WINDOWS else 'mac'}\ndraft_create_time={t // US}\n"
        f"draft_last_edit_time={t // US}\nreal_edit_keys=0\nreal_edit_seconds=0\n", encoding="utf-8")

    meta = _tpl("skeleton_meta")
    meta.update(draft_id=draft_id, draft_name=name, draft_fold_path=_fold(folder), draft_root_path=_fold(root),
                draft_cover="", tm_draft_create=t, tm_draft_modified=t, tm_duration=0,
                draft_timeline_materials_size_=0)
    (folder / "draft_meta_info.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    rootf = root / "root_meta_info.json"
    if rootf.exists():
        r = json.loads(rootf.read_text(encoding="utf-8"))
        shutil.copy2(rootf, BACKUPS / f"root_meta_info.{time.strftime('%Y%m%d-%H%M%S')}.json")
        _prune_root_backups()
        entry = copy.deepcopy(r["all_draft_store"][0]) if not WINDOWS and r.get("all_draft_store") else {}
        entry.update(draft_id=draft_id, draft_name=name, draft_fold_path=_fold(folder),
                     draft_json_file=_json_file_s(folder), draft_root_path=_fold(root),
                     draft_cover="", draft_timeline_materials_size=0, tm_draft_create=t,
                     tm_draft_modified=t, tm_duration=0, draft_is_invisible=False)
        # a folder deleted outside CapCut can leave a stale row with the same path: drop it so the list has one
        r["all_draft_store"] = [e for e in r.get("all_draft_store", [])
                                if not _same_fold(e.get("draft_fold_path"), folder)]
        r["all_draft_store"].insert(0, entry)
        if isinstance(r.get("draft_ids"), int):
            r["draft_ids"] += 1
        _atomic_text(rootf, json.dumps(r, ensure_ascii=False))
    return folder


def _fold(p: Path) -> str:
    """A project folder as CapCut stores it in root_meta_info.json (Windows: C:/Users/... with forward slashes)."""
    return cpaths.draft_path(p)


def _json_file_s(folder: Path) -> str:
    return _fold(folder) + ("\\" if WINDOWS else "/") + draft_file(folder).name


def _same_fold(stored: Any, folder: Path) -> bool:
    if not stored:
        return False
    if WINDOWS:
        return str(stored).replace("\\", "/").rstrip("/").casefold() == _fold(folder).rstrip("/").casefold()
    return stored == str(folder)


def bump_draft(folder: Path) -> None:
    """Make a project the most recent one (first tile on CapCut's home screen), as opening it would."""
    ensure_closed()
    t = now_us()
    rootf = folder.parent / "root_meta_info.json"
    r = json.loads(rootf.read_text(encoding="utf-8"))
    shutil.copy2(rootf, BACKUPS / f"root_meta_info.{time.strftime('%Y%m%d-%H%M%S')}.json")
    _prune_root_backups()
    rows = r.get("all_draft_store", [])
    mine = [e for e in rows if _same_fold(e.get("draft_fold_path"), folder)]
    if not mine:
        raise WriteError(f"'{folder.name}' is not in CapCut's project list.")
    for e in mine:
        e["tm_draft_modified"] = t
    r["all_draft_store"] = mine + [e for e in rows if not _same_fold(e.get("draft_fold_path"), folder)]
    _atomic_text(rootf, json.dumps(r, ensure_ascii=False))
    meta = folder / "draft_meta_info.json"
    if meta.exists():
        m = json.loads(meta.read_text(encoding="utf-8"))
        m["tm_draft_modified"] = t
        _atomic_text(meta, json.dumps(m, ensure_ascii=False))


def _root_rows(root: Path) -> tuple[Path, dict[str, Any]]:
    rootf = root / "root_meta_info.json"
    r = json.loads(rootf.read_text(encoding="utf-8"))
    shutil.copy2(rootf, BACKUPS / f"root_meta_info.{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 1000:03d}.json")
    _prune_root_backups()
    return rootf, r


def _repath(dest: Path, old_s: str, new_s: str) -> None:
    """Point absolute paths inside a moved / copied draft at its new folder."""
    for f in list(dest.glob("*.json")) + list(dest.glob("Timelines/**/*.json")):
        try:
            txt = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # encrypted / binary drafts keep their bytes
        pairs = [(old_s, new_s)]
        if WINDOWS:  # CapCut on Windows stores C:/Users/... ; JSON-escaped backslashes are a second form
            pairs += [(old_s.replace("\\", "/"), new_s.replace("\\", "/")),
                      (old_s.replace("\\", "\\\\"), new_s.replace("\\", "\\\\"))]
        new_txt = txt
        for o, n in pairs:
            for tail in ("/", '"', "\\"):
                new_txt = new_txt.replace(o + tail, n + tail)
        if new_txt != txt:
            f.write_text(new_txt, encoding="utf-8")


def rename_draft(folder: Path, new_name: str) -> dict[str, Any]:
    """Rename a project. CapCut's editor names a project after its folder and writes that name back to the list
    when it saves (tested 20/11/2026: changing only draft_name was undone after opening the project), so the
    folder is renamed too and the paths stored inside the draft follow it."""
    ensure_closed()
    new_name = new_name.strip()
    if not new_name or "/" in new_name or new_name.startswith("."):
        raise WriteError("New name must be non-empty, contain no '/' and not start with '.'.")
    if WINDOWS and (re.search(r'[<>:"/\\|?*\x00-\x1f]', new_name) or new_name.endswith((" ", "."))):
        raise WriteError("Invalid Windows project name.")
    root = folder.parent
    dest = root / new_name
    if dest.exists() and dest != folder:
        raise WriteError(f"A folder named '{new_name}' already exists.")
    rootf, r = _root_rows(root)
    rows = [e for e in r.get("all_draft_store", []) if _same_fold(e.get("draft_fold_path"), folder)]
    if not rows:
        raise WriteError(f"'{folder.name}' is not in CapCut's project list.")
    old = rows[0].get("draft_name")
    bdir = BACKUPS / folder.name
    bdir.mkdir(parents=True, exist_ok=True)
    meta = folder / "draft_meta_info.json"
    if meta.exists():
        shutil.copy2(meta, bdir / f"{time.strftime('%Y%m%d-%H%M%S')}_draft_meta_info.json")
    if dest != folder:
        folder.rename(dest)
        _repath(dest, str(folder), str(dest))
        for p in [*bdir.glob("written_*.json"), *bdir.glob("before_hand_*.json")]:
            (BACKUPS / dest.name).mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, BACKUPS / dest.name / p.name)
    for e in rows:
        e.update(draft_name=new_name, draft_fold_path=_fold(dest), draft_json_file=_json_file_s(dest))
        if e.get("draft_cover"):
            e["draft_cover"] = _fold(dest / Path(e["draft_cover"].replace("\\", "/")).name)
    _atomic_text(rootf, json.dumps(r, ensure_ascii=False))
    meta = dest / "draft_meta_info.json"
    if meta.exists():
        m = json.loads(meta.read_text(encoding="utf-8"))
        m.update(draft_name=new_name, draft_fold_path=_fold(dest))
        _atomic_text(meta, json.dumps(m, ensure_ascii=False))
    return {"renamed": old, "to": new_name, "folder": dest.name}


def duplicate_draft(folder: Path, new_name: str | None) -> dict[str, Any]:
    """Like CapCut's Duplicate: copy the folder to '<name>-copy' with a new draft id (timeline ids stay, as in
    CapCut's own copies on this Mac) and put it first in the project list."""
    ensure_closed()
    root = folder.parent
    rootf, r = _root_rows(root)
    rows = r.get("all_draft_store", [])
    src = next((e for e in rows if _same_fold(e.get("draft_fold_path"), folder)), None)
    if not src:
        raise WriteError(f"'{folder.name}' is not in CapCut's project list.")
    name = (new_name or f"{src.get('draft_name') or folder.name}-copy").strip()
    if not name or "/" in name:
        raise WriteError("Name must be non-empty and contain no '/'.")
    dest = root / name
    if dest.exists():
        raise WriteError(f"A folder named '{name}' already exists; pass another new_name.")
    shutil.copytree(folder, dest, ignore=shutil.ignore_patterns(".locked", "*.mcp-tmp"))
    old_s, new_s = str(folder), str(dest)
    _repath(dest, old_s, new_s)
    t = now_us()
    did = new_id()
    meta = dest / "draft_meta_info.json"
    if meta.exists():
        m = json.loads(meta.read_text(encoding="utf-8"))
        m.update(draft_id=did, draft_name=name, draft_fold_path=_fold(dest), draft_root_path=_fold(root),
                 tm_draft_create=t, tm_draft_modified=t, tm_draft_removed=0)
        if m.get("draft_cover"):
            m["draft_cover"] = "draft_cover.jpg"
        _atomic_text(meta, json.dumps(m, ensure_ascii=False))
    e = copy.deepcopy(src)
    e.update(draft_id=did, draft_name=name, draft_fold_path=_fold(dest), draft_json_file=_json_file_s(dest),
             draft_root_path=_fold(root), tm_draft_create=t, tm_draft_modified=t, tm_draft_removed=0,
             draft_cover=_fold(dest / "draft_cover.jpg") if (dest / "draft_cover.jpg").exists() else "")
    r["all_draft_store"] = [e] + rows
    if isinstance(r.get("draft_ids"), int):
        r["draft_ids"] += 1
    _atomic_text(rootf, json.dumps(r, ensure_ascii=False))
    return {"duplicated": src.get("draft_name"), "as": name, "folder": new_s}


def trash_draft(folder: Path) -> dict[str, Any]:
    """Remove a project from CapCut's list and move its folder to the macOS Trash (restorable from Finder; the
    removed list row is saved in backups/ so it can be put back). CapCut's own Trash uses tm_draft_removed with
    values whose meaning is unclear, so this does not imitate it."""
    ensure_closed()
    rootf, r = _root_rows(folder.parent)
    rows = r.get("all_draft_store", [])
    gone = [e for e in rows if _same_fold(e.get("draft_fold_path"), folder)]
    if not gone:
        raise WriteError(f"'{folder.name}' is not in CapCut's project list.")
    keep = BACKUPS / f"removed_row.{folder.name}.{time.strftime('%Y%m%d-%H%M%S')}.json"
    keep.write_text(json.dumps(gone, ensure_ascii=False), encoding="utf-8")
    try:
        cpaths.move_to_trash(folder)
    except OSError as exc:
        raise WriteError(str(exc)) from exc
    r["all_draft_store"] = [e for e in rows if not _same_fold(e.get("draft_fold_path"), folder)]
    _atomic_text(rootf, json.dumps(r, ensure_ascii=False))
    return {"trashed": gone[0].get("draft_name"), "folder_in_trash": folder.name, "row_backup": str(keep)}


def list_backups(folder_name: str) -> list[str]:
    d = BACKUPS / folder_name
    return sorted((p.name for p in d.glob("*_draft_info.json")), reverse=True) if d.is_dir() else []


def restore_backup(folder: Path, backup_name: str | None) -> str:
    ensure_closed(folder)
    names = list_backups(folder.name)
    if not names:
        raise WriteError(f"No backups for '{folder.name}'.")
    name = backup_name or names[0]
    if name not in names:
        raise WriteError(f"Backup '{name}' not found. Available: {', '.join(names[:10])}")
    d = Draft(folder)
    d.save()  # backs up the current state first, so the restore itself can be undone
    data = json.loads((BACKUPS / folder.name / name).read_text(encoding="utf-8-sig"))
    d.data = data
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    d.info_path.write_text(blob, encoding="utf-8")
    tl = d._timeline_copy()
    if tl:
        tl.write_text(blob, encoding="utf-8")
    t = now_us()
    _touch_project_timeline(folder, data.get("id"), t, set_main=True)
    _touch_meta(folder, d.recompute_duration(), t)
    _remember_written(BACKUPS / folder.name, data.get("id"), blob)
    return name


# ---------------------------------------------------------------- subtitles

_TS = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[,.](\d{1,3})")


def _ts(s: str) -> float:
    m = _TS.search(s)
    if not m:
        raise WriteError(f"Bad timestamp '{s}'.")
    h, mi, se, ms = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(se) + int(ms.ljust(3, "0")) / 1000


def split_cues(cues: list[dict[str, Any]], max_chars: int | None) -> list[dict[str, Any]]:
    """Break long cues that carry word timing into shorter ones (<= max_chars, at word boundaries), each timed
    from its own words. Cues without word timing are left as they are."""
    if not max_chars:
        return cues
    out = []
    for c in cues:
        words = c.get("words") or []
        if not words or len(c["text"]) <= max_chars:
            out.append(c)
            continue
        chunk: list[dict[str, Any]] = []
        for w in words:
            if chunk and len(" ".join(x["word"] for x in chunk + [w])) > max_chars:
                out.append({"start": chunk[0]["start"], "end": chunk[-1]["end"],
                            "text": " ".join(x["word"] for x in chunk), "words": chunk})
                chunk = []
            chunk.append(w)
        if chunk:
            prev = out[-1] if out and out[-1].get("words") and out[-1]["words"][-1] in words else None
            if prev is not None and chunk[-1]["end"] - chunk[0]["start"] < 0.4:
                # a last scrap too short to read (often a word cut by the clip end): join it to the line before
                prev["words"] = prev["words"] + chunk
                prev["end"] = chunk[-1]["end"]
                prev["text"] = " ".join(x["word"] for x in prev["words"])
            else:
                out.append({"start": chunk[0]["start"], "end": max(chunk[-1]["end"], chunk[0]["start"]),
                            "text": " ".join(x["word"] for x in chunk), "words": chunk})
    return out


def parse_subtitles(path: str) -> list[dict[str, Any]]:
    """Cues [{start, end, text, words?}] in seconds from an .srt / .vtt file, or a Whisper-style .json
    ({"segments": [{"start", "end", "text", "words": [{"word", "start", "end"}]}]}) with word timing."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise WriteError(f"Subtitle file not found: {p}")
    raw = p.read_text(encoding="utf-8-sig", errors="replace")
    cues: list[dict[str, Any]] = []
    if p.suffix.lower() == ".json":
        data = json.loads(raw)
        segs = data.get("segments") if isinstance(data, dict) else data
        if not isinstance(segs, list):
            raise WriteError("JSON must be Whisper-style: {\"segments\": [{\"start\", \"end\", \"text\", \"words\"}]}.")
        for s in segs:
            words: list[dict[str, Any]] = []
            for w in s.get("words") or []:
                raw = str(w.get("word", w.get("text", "")))
                if not raw.strip():
                    continue
                if words and not raw[:1].isspace():
                    # Whisper splits "angrobots.bf10" into "angrobots" + ".bf10": glue pieces with no leading space
                    words[-1]["word"] += raw.strip()
                    words[-1]["end"] = float(w["end"])
                else:
                    words.append({"word": raw.strip(), "start": float(w["start"]), "end": float(w["end"])})
            text = " ".join(w["word"] for w in words) if words else str(s.get("text", "")).strip()
            if text:
                cues.append({"start": float(s["start"]), "end": float(s["end"]), "text": text, "words": words or None})
        return cues
    blocks = re.split(r"\n\s*\n", raw.replace("\r\n", "\n").replace("\r", "\n"))
    for b in blocks:
        lines = [l for l in b.strip().split("\n") if l.strip()]
        ti = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if ti is None:
            continue
        a, b2 = lines[ti].split("-->", 1)
        text = "\n".join(re.sub(r"<[^>]+>|\{[^}]+\}", "", l).strip() for l in lines[ti + 1:]).strip()
        if text:
            cues.append({"start": _ts(a), "end": _ts(b2), "text": text, "words": None})
    if not cues:
        raise WriteError(f"No subtitles found in {p.name} (expected .srt, .vtt or Whisper .json).")
    return cues
