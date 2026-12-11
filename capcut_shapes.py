"""CapCut Shapes (sticker track, materials.shapes): rectangle (rounded), ellipse, line, arrow, custom polygon.

Geometry is in canvas pixels, centred on the shape's own position, y pointing UP (CapCut's convention):
custom_points = [x0, y0, x1, y1, ...]; shape_size = [width, height] of the points' bounding box.
The segment's clip.transform x / y place the shape (-1..1 = canvas edges, like stickers and text).

Field meanings come from the user's drafts (21 shapes made in CapCut 8.4 - 9.6) and are being confirmed
in CapCut 9.8; see USAGE.md for what has been checked."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import capcut_writer as cw

TEMPLATE = Path(__file__).resolve().parent / "templates" / "shape.json"
KINDS = ("rect", "ellipse", "line", "arrow", "polygon")
LINE_STYLES = {"solid": 0, "dashed": 1, "dotted": 2}

# check_flag bits (checked against shapes made in CapCut 9.8): 1 always, 8 shadow, 16 fill, 32 stroke / line,
# 64 rounded corners
F_BASE, F_SHADOW, F_FILL, F_STROKE, F_ROUND = 1, 8, 16, 32, 64


class ShapeError(cw.WriteError):
    pass


def _hex(c: str | None, default: str) -> str:
    if not c:
        return default
    c = c.strip()
    if not c.startswith("#"):
        c = "#" + c
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", c):
        raise ShapeError(f"Colors are #RRGGBB, got {c!r}.")
    return c.lower()


def _style(name: str) -> int:
    style = LINE_STYLES.get(str(name).lower().strip())
    if style is None:
        raise ShapeError(f"stroke_style is one of {', '.join(LINE_STYLES)}.")
    return style


def _unit_range(name: str, v: float | None) -> None:
    if v is not None and not 0.0 <= float(v) <= 1.0:
        raise ShapeError(f"{name} is 0..1, got {v}.")


def _check_shadow(shadow: dict[str, Any] | None) -> None:
    """CapCut 9.8's shape Shadow has Color / Distance / Angle / Opacity and no blur; every CapCut-made shape stores
    shadow_ambiguity 0. A non-zero value made CapCut quit 10-70 s after opening the project (no crash report,
    "Cannot read the player timecode"), so it is always written as 0 and a blur request is refused."""
    if shadow and float(shadow.get("blur") or 0) != 0:
        raise ShapeError("CapCut has no blur for shape shadows (a blurred shape shadow makes CapCut quit); "
                         "leave blur out or 0. For a soft glow use a text shadow or a blurred PNG instead.")
    if shadow:
        _unit_range("shadow alpha", shadow.get("alpha"))


def _line_like(m: dict[str, Any]) -> bool:
    """Lines, arrows and pen paths (shape_type 5) are drawn with the fill colour, thickness = border_width."""
    return m.get("shape_type") == 5 and m.get("name") != "ellipse_item"


def _bbox(pts: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), max(xs), min(ys), max(ys)


def _canvas(d: cw.Draft) -> tuple[int, int]:
    cv = d.data.get("canvas_config") or {}
    return int(cv.get("width") or 1080), int(cv.get("height") or 1920)


def unit(d: cw.Draft) -> float:
    """Canvas pixels per shape unit = canvas width / 720 (checked in CapCut 9.8: x1.5 on 1080x1920, x2.667 on
    1920x1080), the same width-based scaling CapCut uses for text."""
    w, _ = _canvas(d)
    return w / 720.0


def _to_px(d: cw.Draft, x: float, y: float) -> tuple[float, float]:
    """Canvas position -1..1 (y up) -> shape units from the canvas centre (y up)."""
    w, h = _canvas(d)
    u = unit(d)
    return x * w / 2 / u, y * h / 2 / u


def _gradient(g: dict[str, Any]) -> dict[str, Any]:
    """{"colors": ["#ff0000", "#0000ff"], "stops": [0, 1], "alphas": [1, 1], "angle": 0} -> CapCut gradient."""
    cols = [_hex(c, "#ffffff") for c in (g.get("colors") or [])]
    if len(cols) < 2:
        raise ShapeError("A gradient needs at least 2 colors.")
    n = len(cols)
    stops = [float(v) for v in (g.get("stops") or [i / (n - 1) for i in range(n)])]
    alphas = [float(v) for v in (g.get("alphas") or [1.0] * n)]
    if len(stops) != n or len(alphas) != n:
        raise ShapeError("gradient stops / alphas need one value per color.")
    return {"color": cols, "alpha": alphas, "percent": stops, "angle": float(g.get("angle", 0.0)), "mode": "all",
            "style": "linear"}


def _apply_fill(m: dict[str, Any], gradient: dict[str, Any] | None) -> None:
    fr = m["fill_render_style"]
    if gradient:
        fr["color"]["gradient"] = _gradient(gradient)
        fr["color"]["render_type"] = "gradient"
    else:
        fr["color"]["render_type"] = "solid"


def build_material(kind: str, points: list[tuple[float, float]], *, fill: str | None, fill_alpha: float,
                   stroke: str | None, stroke_width: float, stroke_style: str, roundness: float,
                   shadow: dict[str, Any] | None, arrow_start: bool, arrow_end: bool,
                   handles: tuple[list[float], list[float]] | None = None,
                   gradient: dict[str, Any] | None = None) -> dict[str, Any]:
    m = copy.deepcopy(json.loads(TEMPLATE.read_text(encoding="utf-8")))
    m["id"] = cw.new_id()
    flat = [round(v, 4) for p in points for v in p]
    x0, x1, y0, y1 = _bbox(points)
    m["custom_points"] = flat
    m["shape_size"] = [max(x1 - x0, 1e-5), max(y1 - y0, 1e-5)]
    n = len(flat)
    m["custom_points_in"], m["custom_points_out"] = (handles if handles else ([0.0] * n, [0.0] * n))
    m["shape_scale"] = []
    m["global_alpha"] = 1.0
    style = _style(stroke_style)
    fr = m["fill_render_style"]
    fr["color"]["render_type"] = "solid"
    fr["color"]["gradient"] = {"color": [], "alpha": [], "percent": [], "angle": 0.0, "mode": "all", "style": "linear"}
    flag = F_BASE
    if kind in ("line", "arrow"):
        # a line is drawn with the fill colour; its thickness is border_width
        m["shape_type"] = 5
        m["name"] = "arrow_item" if kind == "arrow" else "line_item"
        m["roundness"] = []
        fr["color"]["solid"] = {"color": _hex(stroke or fill, "#ffffff"), "alpha": 1.0}
        fr["alpha"] = float(fill_alpha)
        m["border_width"] = float(stroke_width)
        m["border_color"] = "#949494"
        m["border_line_style"] = style
        m["endpoint_left_style"] = 1 if arrow_start else 0
        m["endpoint_right_style"] = 1 if arrow_end else 0
        flag |= F_STROKE
    else:
        m["shape_type"] = 4  # closed shape
        m["name"] = {"rect": "rect_item", "ellipse": "ellipse_item", "polygon": "polycon_item"}[kind]
        m["endpoint_left_style"] = m["endpoint_right_style"] = 0
        fr["color"]["solid"] = {"color": _hex(fill, "#949494"), "alpha": 1.0}
        fr["alpha"] = float(fill_alpha)
        if fill:
            flag |= F_FILL
        if stroke:
            m["border_color"] = _hex(stroke, "#ffffff")
            m["border_width"] = float(stroke_width)
            m["border_line_style"] = style
            flag |= F_STROKE
        else:
            m["border_color"], m["border_width"], m["border_line_style"] = "#CCCCCC", 4.0, 0
        if kind == "rect":
            m["roundness"] = [float(roundness)] * 4
            if roundness > 0:
                flag |= F_ROUND
        else:
            m["roundness"] = []
    m["line_style"] = 0
    _apply_fill(m, gradient)
    if gradient and kind not in ("line", "arrow"):
        flag |= F_FILL
    if shadow:
        m["shadow_color"] = _hex(shadow.get("color"), "#000000")
        m["shadow_alpha"] = float(shadow.get("alpha", 0.5))
        m["shadow_distance"] = float(shadow.get("distance", 10.0))
        m["shadow_angle"] = float(shadow.get("angle", -45.0))
        flag |= F_SHADOW
    m["shadow_ambiguity"] = 0.0  # see _check_shadow
    m["check_flag"] = flag
    return m


def _ellipse(w: float, h: float) -> tuple[list[tuple[float, float]], tuple[list[float], list[float]]]:
    """4-point Bezier ellipse as CapCut writes it: left, top, right, bottom, handles relative to each point."""
    k = 0.5523
    a, b = w / 2, h / 2
    pts = [(-a, 0.0), (0.0, b), (a, 0.0), (0.0, -b)]
    hin = [0.0, -b * k, -a * k, 0.0, 0.0, b * k, a * k, 0.0]
    hout = [0.0, b * k, a * k, 0.0, 0.0, -b * k, -a * k, 0.0]
    return pts, (hin, hout)


def add_shape(d: cw.Draft, kind: str, start_s: float, duration_s: float, *, x: float = 0.0, y: float = 0.0,
              width: float | None = None, height: float | None = None,
              points: list[list[float]] | None = None, from_xy: list[float] | None = None,
              to_xy: list[float] | None = None, fill: str | None = None, fill_alpha: float = 1.0,
              stroke: str | None = None, stroke_width: float = 6.0, stroke_style: str = "solid",
              roundness: float = 0.0, shadow: dict[str, Any] | None = None, arrow_start: bool = False,
              arrow_end: bool | None = None, rotation: float = 0.0, opacity: float = 1.0,
              track_index: int | None = None, draw_on_s: float = 0.0,
              gradient: dict[str, Any] | None = None, draw_from: str = "center") -> dict[str, Any]:
    """Add a shape. Positions (x, y, from_xy, to_xy, points) are canvas -1..1 with y UP; sizes in pixels."""
    kind = kind.lower().strip()
    if kind not in KINDS:
        raise ShapeError(f"kind is one of {', '.join(KINDS)}.")
    if duration_s <= 0:
        raise ShapeError("duration_s must be > 0.")
    for nm, v in (("width", width), ("height", height)):
        if v is not None and v <= 0:
            raise ShapeError(f"{nm} must be > 0 pixels.")
    if stroke_width < 0 or roundness < 0 or draw_on_s < 0:
        raise ShapeError("stroke_width, roundness and draw_on_s cannot be negative.")
    _unit_range("fill_alpha", fill_alpha)
    _unit_range("opacity", opacity)
    _check_shadow(shadow)
    if draw_from not in ("center", "start"):
        raise ShapeError('draw_from is "center" or "start".')
    start_xy = None
    handles = None
    u = unit(d)
    width = width / u if width else width
    height = height / u if height else height
    stroke_width = stroke_width / u
    roundness = roundness / u
    if kind in ("line", "arrow"):
        if from_xy and to_xy:
            ax, ay = _to_px(d, *from_xy)
            bx, by = _to_px(d, *to_xy)
            if ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5 * u < 2:
                raise ShapeError("from_xy and to_xy are the same point; a line needs a length.")
            cx, cy = (ax + bx) / 2, (ay + by) / 2
            pts = [(ax - cx, ay - cy), (bx - cx, by - cy)]
            x, y = cx * u / (_canvas(d)[0] / 2), cy * u / (_canvas(d)[1] / 2)
            start_xy = (float(from_xy[0]), float(from_xy[1]))
        elif width:
            pts = [(-width / 2, 0.0), (width / 2, 0.0)]
            start_xy = (x - width * u / _canvas(d)[0], y)
        else:
            raise ShapeError("A line / arrow needs from_xy + to_xy (canvas -1..1) or width (pixels).")
        if arrow_end is None:
            arrow_end = kind == "arrow"
    elif kind == "polygon":
        if not points or len(points) < 3:
            raise ShapeError("A polygon needs at least 3 points (canvas -1..1, y up).")
        px = [_to_px(d, p[0], p[1]) for p in points]
        x0, x1, y0, y1 = _bbox(px)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        pts = [(p[0] - cx, p[1] - cy) for p in px]
        x, y = cx * u / (_canvas(d)[0] / 2), cy * u / (_canvas(d)[1] / 2)
    else:
        if not width or not height:
            raise ShapeError("A rect / ellipse needs width and height (pixels).")
        if kind == "rect":
            pts = [(-width / 2, height / 2), (width / 2, height / 2), (width / 2, -height / 2), (-width / 2, -height / 2)]
            roundness = max(0.0, min(float(roundness), min(width, height) / 2))
        else:
            pts, handles = _ellipse(width, height)
    if not fill and not stroke and not gradient:
        fill = "#ffffff"
    m = build_material(kind, pts, fill=fill, fill_alpha=fill_alpha, stroke=stroke, stroke_width=stroke_width,
                       stroke_style=stroke_style, roundness=roundness, shadow=shadow,
                       arrow_start=bool(arrow_start), arrow_end=bool(arrow_end), handles=handles,
                       gradient=gradient)
    start, dur = int(round(start_s * cw.US)), int(round(duration_s * cw.US))
    d.materials.setdefault("shapes", []).append(m)
    track = d.pick_track("sticker", start, dur, track_index)
    tpl = cw._tpl("sticker")
    seg = d._segment(tpl, m["id"], start, dur, None, d._clone_refs(tpl, dur))
    seg["source_timerange"] = None
    seg["clip"]["transform"] = {"x": float(x), "y": float(y)}
    seg["clip"]["rotation"] = float(rotation)
    seg["clip"]["alpha"] = float(opacity)
    cw.set_scale(seg, 1.0, None, None)
    layer = d._render_layer(track)
    seg["track_render_index"] = layer
    seg["render_index"] = 14000 + layer
    track["segments"].append(seg)
    track["segments"].sort(key=lambda s: s["target_timerange"]["start"])
    out = {"shape": kind, "track": d.tracks.index(track), "start_s": start / cw.US, "duration_s": dur / cw.US,
           "segment_id": seg["id"], "size_px": [round(v * u, 1) for v in m["shape_size"]],
           "x": round(float(x), 4), "y": round(float(y), 4)}
    if draw_on_s > 0:
        if kind not in ("line", "arrow"):
            raise ShapeError("draw_on_s works on lines and arrows.")
        if rotation and draw_from == "start":
            raise ShapeError('draw_from="start" needs rotation 0; give the direction with from_xy / to_xy.')
        out["draw_on"] = draw_on(d, seg, m, min(draw_on_s, duration_s),
                                 start_xy if draw_from == "start" else None)
    return out


def _kf(prop: str, pts: list[tuple[int, float]]) -> dict[str, Any]:
    return {"id": cw.new_id(), "material_id": "", "property_type": prop,
            "keyframe_list": [{"id": cw.new_id(), "curveType": "Line", "time_offset": t,
                               "left_control": {"x": 0.0, "y": 0.0}, "right_control": {"x": 0.0, "y": 0.0},
                               "values": [v], "string_value": "", "graphID": ""} for t, v in pts]}


def draw_on(d: cw.Draft, seg: dict[str, Any], m: dict[str, Any], secs: float,
            start_xy: tuple[float, float] | None = None) -> dict[str, Any]:
    """Grow a line / arrow from nothing to full length (KFTypeShapeSizeX/Y keyframes, as CapCut writes them).
    CapCut scales a shape about its centre, so on its own the line grows from the middle outward. With start_xy
    (the line's start, canvas -1..1) the position is keyframed too, from the start point to the centre, so the
    start stays put and the line grows towards its end, like drawing it."""
    w, h = m["shape_size"]
    t1 = int(round(secs * cw.US))
    t0 = 0
    drop = {"KFTypeShapeSizeX", "KFTypeShapeSizeY"} | ({"KFTypePositionX", "KFTypePositionY"} if start_xy else set())
    seg["common_keyframes"] = [c for c in seg.get("common_keyframes") or [] if c["property_type"] not in drop]
    seg["common_keyframes"] += [_kf("KFTypeShapeSizeX", [(t0, max(w * 0.002, 1e-5)), (t1, w)]),
                                _kf("KFTypeShapeSizeY", [(t0, max(h * 0.002, 1e-5)), (t1, h)])]
    if start_xy:
        cx, cy = seg["clip"]["transform"]["x"], seg["clip"]["transform"]["y"]
        sx = cx + (start_xy[0] - cx) * 0.998  # size starts at 0.2 % of full, so the centre starts 0.2 % in
        sy = cy + (start_xy[1] - cy) * 0.998
        seg["common_keyframes"] += [_kf("KFTypePositionX", [(t0, sx), (t1, cx)]),
                                    _kf("KFTypePositionY", [(t0, sy), (t1, cy)])]
    return {"from_s": 0.0, "to_s": secs, "grows_from": "start" if start_xy else "centre"}


def find_shape(d: cw.Draft, segment_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    track, seg, _ = d.find_segment(segment_id)
    m = next((x for x in d.materials.get("shapes", []) if x["id"] == seg["material_id"]), None)
    if m is None:
        raise ShapeError("That segment is not a shape.")
    return seg, m


def update_shape(d: cw.Draft, segment_id: str, *, fill: str | None = None, fill_alpha: float | None = None,
                 stroke: str | None = None, stroke_width: float | None = None, stroke_style: str | None = None,
                 no_stroke: bool = False, roundness: float | None = None, width: float | None = None,
                 height: float | None = None, shadow: dict[str, Any] | None = None, no_shadow: bool = False,
                 arrow_start: bool | None = None, arrow_end: bool | None = None,
                 no_fill: bool = False, gradient: dict[str, Any] | None = None) -> dict[str, Any]:
    seg, m = find_shape(d, segment_id)
    line = _line_like(m)
    u = unit(d)
    for nm, v in (("width", width), ("height", height), ("stroke_width", stroke_width), ("roundness", roundness)):
        if v is not None and (v < 0 or (v == 0 and nm in ("width", "height"))):
            raise ShapeError(f"{nm} must be > 0." if nm in ("width", "height") else f"{nm} cannot be negative.")
    _unit_range("fill_alpha", fill_alpha)
    _check_shadow(shadow)
    if stroke_style is not None:
        _style(stroke_style)
    stroke_width = stroke_width / u if stroke_width is not None else None
    roundness = roundness / u if roundness is not None else None
    width = width / u if width else width
    height = height / u if height else height
    fr = m["fill_render_style"]
    changed = []
    if no_fill and not line:
        m["check_flag"] &= ~F_FILL
        changed.append("fill off")
    if gradient:
        _apply_fill(m, gradient)
        if not line:
            m["check_flag"] |= F_FILL
        changed.append("gradient")
    if fill is not None:
        fr["color"]["solid"]["color"] = _hex(fill, "#ffffff")
        fr["color"]["render_type"] = "solid"
        if not line:
            m["check_flag"] |= F_FILL
        changed.append("fill")
    if fill_alpha is not None:
        fr["alpha"] = float(fill_alpha)
        changed.append("fill_alpha")
    if line:
        if stroke is not None:
            fr["color"]["solid"]["color"] = _hex(stroke, "#ffffff")
            changed.append("color")
        if stroke_width is not None:
            m["border_width"] = float(stroke_width)
            changed.append("width")
        if stroke_style is not None:
            m["border_line_style"] = _style(stroke_style)
            changed.append("style")
        if arrow_start is not None:
            m["endpoint_left_style"] = int(bool(arrow_start))
            changed.append("arrow_start")
        if arrow_end is not None:
            m["endpoint_right_style"] = int(bool(arrow_end))
            changed.append("arrow_end")
    else:
        if no_stroke:
            m["check_flag"] &= ~F_STROKE
            changed.append("stroke off")
        elif stroke is not None or stroke_width is not None or stroke_style is not None:
            if stroke is not None:
                m["border_color"] = _hex(stroke, "#ffffff")
            if stroke_width is not None:
                m["border_width"] = float(stroke_width)
            if stroke_style is not None:
                m["border_line_style"] = _style(stroke_style)
            m["check_flag"] |= F_STROKE
            changed.append("stroke")
    if roundness is not None and m["name"] == "rect_item":
        w, h = m["shape_size"]
        r = max(0.0, min(float(roundness), min(w, h) / 2))
        m["roundness"] = [r] * 4
        m["check_flag"] = (m["check_flag"] | F_ROUND) if r > 0 else (m["check_flag"] & ~F_ROUND)
        changed.append("roundness")
    if width is not None or height is not None:
        w0, h0 = m["shape_size"]
        sx = (float(width) / w0) if width and w0 > 1e-4 else 1.0
        sy = (float(height) / h0) if height and h0 > 1e-4 else 1.0
        pts = m["custom_points"]
        m["custom_points"] = [round(v * (sx if i % 2 == 0 else sy), 4) for i, v in enumerate(pts)]
        for k in ("custom_points_in", "custom_points_out"):
            m[k] = [round(v * (sx if i % 2 == 0 else sy), 4) for i, v in enumerate(m[k])]
        m["shape_size"] = [w0 * sx, h0 * sy]
        # keep keyframed sizes (draw-on) in proportion, or the shape snaps back to its old size
        for c in seg.get("common_keyframes") or []:
            f = {"KFTypeShapeSizeX": sx, "KFTypeShapeSizeY": sy}.get(c["property_type"])
            if f and f != 1.0:
                for k in c["keyframe_list"]:
                    k["values"] = [max(v * f, 1e-5) for v in k["values"]]
        if m["name"] == "rect_item" and m.get("roundness"):  # corners cannot exceed half the shorter side
            lim = min(m["shape_size"]) / 2
            m["roundness"] = [min(r, lim) for r in m["roundness"]]
        changed.append("size")
    if no_shadow:
        m["check_flag"] &= ~F_SHADOW
        changed.append("shadow off")
    elif shadow:
        m["shadow_color"] = _hex(shadow.get("color"), m.get("shadow_color") or "#000000")
        for k, f in (("alpha", "shadow_alpha"), ("distance", "shadow_distance"), ("angle", "shadow_angle")):
            if k in shadow:
                m[f] = float(shadow[k])
        m["check_flag"] |= F_SHADOW
        changed.append("shadow")
    if m.get("shadow_ambiguity"):  # repair shapes written by older versions of this tool
        m["shadow_ambiguity"] = 0.0
        changed.append("shadow blur removed (made CapCut quit)")
    if not changed:
        raise ShapeError("Nothing to change.")
    return {"segment_id": segment_id, "shape": m["name"], "changed": changed, "check_flag": m["check_flag"],
            "size_px": [round(v * u, 1) for v in m["shape_size"]]}


def describe(d: cw.Draft) -> list[dict[str, Any]]:
    mats = {m["id"]: m for m in d.materials.get("shapes", [])}
    u = unit(d)
    out = []
    for ti, t in enumerate(d.tracks):
        for s in t["segments"]:
            m = mats.get(s["material_id"])
            if not m:
                continue
            fr = m.get("fill_render_style", {})
            line = _line_like(m)
            out.append({"segment_id": s["id"], "track": ti, "shape": m["name"].replace("_item", ""),
                        "start_s": s["target_timerange"]["start"] / cw.US,
                        "duration_s": s["target_timerange"]["duration"] / cw.US,
                        "x": s["clip"]["transform"]["x"], "y": s["clip"]["transform"]["y"],
                        "rotation": s["clip"].get("rotation", 0.0),
                        "size_px": [round(v * u, 1) for v in m["shape_size"]],
                        "fill": (fr.get("color", {}).get("gradient", {}).get("color")
                                 if fr.get("color", {}).get("render_type") == "gradient"
                                 else fr.get("color", {}).get("solid", {}).get("color")),
                        "fill_alpha": fr.get("alpha"),
                        "stroke": (fr.get("color", {}).get("solid", {}).get("color") if line
                                   else (m.get("border_color") if m.get("check_flag", 0) & F_STROKE else None)),
                        "stroke_width": round(float(m.get("border_width") or 0) * u, 1),
                        "check_flag": m.get("check_flag"),
                        "keyframes": [c["property_type"] for c in s.get("common_keyframes") or []]})
    return out
