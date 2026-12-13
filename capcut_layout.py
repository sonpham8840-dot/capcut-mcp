"""Layout check: does every text / shape / overlay graphic stay inside the platform's safe zone and off the
speaker's face, all the time it is on screen?

Boxes come from the draft (text: measured box like capcut_measure_text; shapes: their size; image / video
overlays: the visible (non-transparent) part of the frame at that moment, read with ffmpeg), at a few moments
per item (start, middle, end, keyframes). Faces: Apple Vision (bin/capcut-faces) on the background clip's frame
at the same moment, mapped onto the canvas."""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np

import capcut_shapes as cshape
import capcut_tracking as ctrack
import capcut_writer as cw

HERE = Path(__file__).resolve().parent
FACES = HERE / "bin" / "capcut-faces"
US = cw.US


def default_safe(W: int, H: int) -> tuple[float, float, float, float]:
    """TikTok / Reels / Shorts safe zone the Vietmap reviewers use on 1080x1920: x 60-940, y 220-1500 (right column
    and bottom keep clear of the app's buttons and caption). Other shapes: 5 % margin all round."""
    if H > W:
        k = W / 1080.0
        return 60 * k, 220 * H / 1920.0, 940 * k, 1500 * H / 1920.0
    return W * 0.05, H * 0.05, W * 0.95, H * 0.95


def _kf(seg: dict[str, Any], prop: str, rel_us: float, base: float, d: cw.Draft) -> float:
    for c in seg.get("common_keyframes") or []:
        if c.get("property_type") == prop and c.get("keyframe_list"):
            b, rate = d._kf_base_rate(seg)
            return float(d._kf_value_at(c["keyframe_list"], int(b + rel_us * rate)))
    return base


def _transform_at(d: cw.Draft, seg: dict[str, Any], t_us: float) -> tuple[float, float, float]:
    clip = seg.get("clip") or {}
    rel = t_us - seg["target_timerange"]["start"]
    x = _kf(seg, "KFTypePositionX", rel, float((clip.get("transform") or {}).get("x", 0.0)), d)
    y = _kf(seg, "KFTypePositionY", rel, float((clip.get("transform") or {}).get("y", 0.0)), d)
    s = _kf(seg, "KFTypeScaleX", rel, float((clip.get("scale") or {}).get("x", 1.0)), d)
    return x, y, abs(s)


def _times(seg: dict[str, Any]) -> list[float]:
    tr = seg["target_timerange"]
    st, du = tr["start"], tr["duration"]
    pad = min(0.15 * US, du / 4)
    ts = {st + pad, st + du / 2, st + du - pad}
    base, rate = 0, 1.0
    for c in seg.get("common_keyframes") or []:
        if c.get("property_type") in ("KFTypePositionX", "KFTypePositionY", "KFTypeScaleX"):
            src = seg.get("source_timerange")
            b = int(src["start"]) if src else 0
            r = float(seg.get("speed") or 1.0)
            for k in c.get("keyframe_list") or []:
                t = st + (int(k["time_offset"]) - b) / r
                if st <= t <= st + du:
                    ts.add(min(max(t, st + pad), st + du - pad))
    return sorted(ts)


_DIMS: dict[str, tuple[int, int]] = {}


def _dims(path: str) -> tuple[int, int]:
    if path not in _DIMS:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height:stream_side_data=rotation", "-of", "json", path],
                           capture_output=True, text=True)
        try:
            st = json.loads(r.stdout)["streams"][0]
            w, h = int(st["width"]), int(st["height"])
            rot = 0
            for sd in st.get("side_data_list") or []:
                rot = int(float(sd.get("rotation", 0) or 0))
            _DIMS[path] = (h, w) if rot % 180 else (w, h)
        except (ValueError, KeyError, IndexError):
            _DIMS[path] = (0, 0)
    return _DIMS[path]


def _alpha_bbox(path: str, t: float) -> tuple[float, float, float, float] | None:
    """Visible part of a frame (alpha > 16) as fractions (x0, y0, x1, y1), top-left origin; None = empty frame."""
    w0, h0 = _dims(path)
    if not w0:
        return (0.0, 0.0, 1.0, 1.0)
    w = 240
    h = max(2, int(round(w * h0 / w0 / 2)) * 2)
    r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{max(0.0, t):.3f}", "-i", path, "-frames:v", "1",
                        "-vf", f"scale={w}:{h},format=rgba", "-f", "rawvideo", "-"], capture_output=True)
    if len(r.stdout) < w * h * 4:
        return (0.0, 0.0, 1.0, 1.0)
    a = np.frombuffer(r.stdout[: w * h * 4], dtype=np.uint8).reshape(h, w, 4)[:, :, 3]
    if a.min() > 240:
        return (0.0, 0.0, 1.0, 1.0)
    ys, xs = np.nonzero(a > 16)
    if not len(xs):
        return None
    return xs.min() / w, ys.min() / h, (xs.max() + 1) / w, (ys.max() + 1) / h


def _has_alpha(path: str) -> bool:
    if Path(path).suffix.lower() in (".png", ".webp", ".gif", ".tif", ".tiff"):
        return True
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=pix_fmt,codec_name",
                        "-of", "csv=p=0", path], capture_output=True, text=True)
    s = r.stdout.lower()
    return any(k in s for k in ("yuva", "rgba", "argb", "bgra", "ya8", "4444", "gbrap"))


BRAND_WORDS = ("logo", "frame", "khung", "vm_xanh", "watermark", "border")


def _items(d: cw.Draft, W: int, H: int, ignore: list[str] | None = None,
           include_brand: bool = False, include_footage: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(measurable items, skipped items). Brand frames / logos (by name, or a picture shown for most of the video)
    are left out unless include_brand; so are cut-out copies of the speaker (background removal on)."""
    items, skipped = [], []
    ign = [x.lower() for x in (ignore or [])]
    total = float(d.data.get("duration") or 1)
    shapes = {m["id"]: m for m in d.materials.get("shapes", [])}
    texts = {m["id"]: m for m in d.materials.get("texts", [])}
    tts = {m["id"]: m for m in d.materials.get("text_templates", [])}
    stickers = {m["id"]: m for m in d.materials.get("stickers", [])}
    u = cshape.unit(d)
    main = next((i for i, t in enumerate(d.tracks) if t["type"] == "video"), None)
    for ti, t in enumerate(d.tracks):
        if t.get("attribute", 0) & 2:  # hidden track
            continue
        for s in t["segments"]:
            if s.get("visible") is False:
                continue
            mid = s["material_id"]
            base = {"segment_id": s["id"], "track": ti, "seg": s,
                    "start_s": s["target_timerange"]["start"] / US,
                    "end_s": (s["target_timerange"]["start"] + s["target_timerange"]["duration"]) / US}
            if t["type"] == "text" and mid in texts:
                try:
                    mt = d.text_metrics(texts[mid])
                    raw = texts[mid].get("content") or ""
                    txt = json.loads(raw).get("text", "") if raw.startswith("{") else raw
                except Exception:  # noqa: BLE001
                    skipped.append({**{k: v for k, v in base.items() if k != "seg"}, "kind": "text", "why": "could not measure"})
                    continue
                items.append({**base, "kind": "text", "label": str(txt)[:40], "w": mt["ink_w"], "h": mt["box_h"]})
            elif t["type"] == "text" and mid in tts:
                skipped.append({**{k: v for k, v in base.items() if k != "seg"}, "kind": "text_template",
                                "label": tts[mid].get("name"), "why": "template layout is computed by CapCut"})
            elif t["type"] == "sticker" and mid in shapes:
                m = shapes[mid]
                items.append({**base, "kind": "shape", "label": m["name"].replace("_item", ""),
                              "w": m["shape_size"][0] * u, "h": max(m["shape_size"][1] * u, m.get("border_width", 4) * u)})
            elif t["type"] == "sticker" and mid in stickers:
                skipped.append({**{k: v for k, v in base.items() if k != "seg"}, "kind": "sticker",
                                "label": stickers[mid].get("name"), "why": "sticker size not known from the draft"})
            elif t["type"] == "video" and ti != main:
                m = d._material_of(s)
                if not m.get("path"):
                    continue
                name = Path(m["path"]).name
                lite = {k: v for k, v in base.items() if k != "seg"}
                if (m.get("matting") or {}).get("flag"):
                    skipped.append({**lite, "kind": "cutout", "label": name[:40], "why": "cut-out of the speaker"})
                    continue
                brand = any(w in name.lower() for w in BRAND_WORDS) or \
                    (m.get("type") == "photo" and s["target_timerange"]["duration"] >= 0.8 * total)
                if brand and not include_brand:
                    skipped.append({**lite, "kind": "brand", "label": name[:40],
                                    "why": "brand frame / logo (include_brand=true to check it)"})
                    continue
                if m.get("type") == "video" and not include_footage and not _has_alpha(m["path"]):
                    skipped.append({**lite, "kind": "footage", "label": name[:40],
                                    "why": "video without transparency (B-roll / picture-in-picture); include_footage=true to check it"})
                    continue
                items.append({**base, "kind": "photo" if m.get("type") == "photo" else "video",
                              "label": name[:40], "mat": m})
    # effects placed under a cut-out of the speaker (fireworks, confetti) are background by design
    cut = [(ti, s["target_timerange"]) for ti, t in enumerate(d.tracks) if t["type"] == "video"
           for s in t["segments"] if (d._material_of(s).get("matting") or {}).get("flag")]
    if cut:
        keep = []
        for it in items:
            tr = it["seg"]["target_timerange"]
            under = it["kind"] in ("video", "photo") and any(
                ci > it["track"] and c["start"] < tr["start"] + tr["duration"] and tr["start"] < c["start"] + c["duration"]
                for ci, c in cut)
            if under:
                skipped.append({**{k: v for k, v in it.items() if k not in ("seg", "mat")}, "kind": "background",
                                "why": "under the speaker cut-out (background effect)"})
            else:
                keep.append(it)
        items = keep
    if ign:
        keep = []
        for it in items:
            key = f"{it['segment_id']} {it.get('label') or ''}".lower()
            if any(x in key for x in ign):
                skipped.append({**{k: v for k, v in it.items() if k not in ("seg", "mat")}, "why": "ignored"})
            else:
                keep.append(it)
        items = keep
    return items, skipped


def _rect_of(d: cw.Draft, it: dict[str, Any], t_us: float, W: int, H: int) -> tuple[float, float, float, float] | None:
    s = it["seg"]
    if it["kind"] in ("text", "shape"):
        x, y, sc = _transform_at(d, s, t_us)
        cx, cy = W / 2 + x * W / 2, H / 2 - y * H / 2
        w, h = it["w"] * sc, it["h"] * sc
        return cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2
    m = it["mat"]
    seg2 = dict(s)
    x, y, sc = _transform_at(d, s, t_us)
    seg2["clip"] = {**(s.get("clip") or {}), "transform": {"x": x, "y": y},
                    "scale": {"x": sc, "y": sc * float(((s.get("clip") or {}).get("scale") or {}).get("y", 1.0)) /
                              max(1e-6, float(((s.get("clip") or {}).get("scale") or {}).get("x", 1.0)))}}
    cx, cy, dw, dh = ctrack._display_rect(d, seg2, m)
    left, top = W / 2 + cx - dw / 2, H / 2 - cy - dh / 2
    if it.get("_alpha") is None:
        it["_alpha"] = _has_alpha(m["path"])
    if it["_alpha"]:
        src = s.get("source_timerange") or {"start": 0}
        st = (int(src.get("start") or 0) + (t_us - s["target_timerange"]["start"]) * float(s.get("speed") or 1.0)) / US
        bb = _alpha_bbox(m["path"], st if m.get("type") != "photo" else 0.0)
        if bb is None:
            return None
        r = (left + bb[0] * dw, top + bb[1] * dh, left + bb[2] * dw, top + bb[3] * dh)
        vis_w = min(r[2], W) - max(r[0], 0)
        vis_h = min(r[3], H) - max(r[1], 0)
        if vis_w * vis_h > 0.7 * W * H:
            it["_background_moments"] = it.get("_background_moments", 0) + 1
            return None  # full-screen effect (fireworks, light leaks): background, not a graphic
        return r
    if dw >= W * 0.98 and dh >= H * 0.98:
        return None  # full-frame picture (B-roll): background, not a graphic
    return left, top, left + dw, top + dh


def _background(d: cw.Draft, t_us: float, W: int, H: int) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Topmost opaque video clip covering most of the canvas at t (what the viewer sees behind the graphics)."""
    best = None
    for t in d.tracks:
        if t["type"] != "video" or t.get("attribute", 0) & 2:
            continue
        for s in t["segments"]:
            tr = s["target_timerange"]
            if not tr["start"] <= t_us < tr["start"] + tr["duration"] or s.get("visible") is False:
                continue
            m = d._material_of(s)
            if m.get("type") != "video" or not m.get("path"):
                continue
            cx, cy, dw, dh = ctrack._display_rect(d, s, m)
            if dw * dh >= 0.5 * W * H:
                best = (s, m)
    return best


def _faces(d: cw.Draft, times: list[float], W: int, H: int) -> dict[float, list[tuple[float, float, float, float]]]:
    reqs, keys = [], []
    for t in times:
        bg = _background(d, t, W, H)
        if not bg:
            continue
        s, m = bg
        src = s.get("source_timerange") or {"start": 0}
        st = (int(src.get("start") or 0) + (t - s["target_timerange"]["start"]) * float(s.get("speed") or 1.0)) / US
        reqs.append({"path": m["path"], "t": st})
        keys.append((t, s, m))
    out: dict[float, list[tuple[float, float, float, float]]] = {}
    if not reqs:
        return out
    if cpaths.WINDOWS:  # Windows' own face detector (Windows.Media.FaceAnalysis)
        try:
            import faces_windows
            res = faces_windows.detect(reqs)
        except Exception:  # noqa: BLE001 - no detector: the check runs without faces, as on a Mac without the tool
            return out
    else:
        if not FACES.exists():
            return out
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(reqs, f)
        r = subprocess.run([str(FACES), f.name], capture_output=True, text=True, timeout=600)
        Path(f.name).unlink(missing_ok=True)
        try:
            res = json.loads(r.stdout or "[]")
        except ValueError:
            return out
    for (t, s, m), row in zip(keys, res):
        cx, cy, dw, dh = ctrack._display_rect(d, s, m)
        left, top = W / 2 + cx - dw / 2, H / 2 - cy - dh / 2
        boxes = []
        for fc in row.get("faces") or []:
            if fc.get("conf", 1) < 0.5:
                continue
            # grow upward a little: the box stops at the eyebrows, hair / forehead are still "face" to a viewer
            x0, y0 = fc["x"], fc["y"] - fc["h"] * 0.25
            x1, y1 = fc["x"] + fc["w"], fc["y"] + fc["h"] * 1.05
            boxes.append((left + x0 * dw, top + y0 * dh, left + x1 * dw, top + y1 * dh))
        out[t] = boxes
    return out


def check(d: cw.Draft, safe: list[float] | None = None, faces: bool = True, face_margin_px: float = 10.0,
          start_s: float | None = None, end_s: float | None = None, ignore: list[str] | None = None,
          include_brand: bool = False, include_footage: bool = False) -> dict[str, Any]:
    cv = d.data.get("canvas_config") or {}
    W, H = int(cv.get("width") or 1080), int(cv.get("height") or 1920)
    sx0, sy0, sx1, sy1 = safe if safe else default_safe(W, H)
    items, skipped = _items(d, W, H, ignore, include_brand, include_footage)
    if start_s is not None or end_s is not None:
        a, b = (start_s or 0.0), (end_s if end_s is not None else 1e9)
        items = [i for i in items if i["end_s"] > a and i["start_s"] < b]
    samples = [(it, t) for it in items for t in _times(it["seg"])]
    face_at = _faces(d, sorted({t for _, t in samples}), W, H) if faces else {}
    issues: dict[str, dict[str, Any]] = {}
    checked = 0
    for it, t in samples:
        r = _rect_of(d, it, t, W, H)
        if r is None:
            continue
        checked += 1
        x0, y0, x1, y1 = r
        out = {"left": round(sx0 - x0), "top": round(sy0 - y0), "right": round(x1 - sx1), "bottom": round(y1 - sy1)}
        out = {k: v for k, v in out.items() if v > 2}
        hit = []
        for fx0, fy0, fx1, fy1 in face_at.get(t, []):
            ix = min(x1, fx1 + face_margin_px) - max(x0, fx0 - face_margin_px)
            iy = min(y1, fy1 + face_margin_px) - max(y0, fy0 - face_margin_px)
            if ix > 0 and iy > 0:
                hit.append({"face_px": [round(fx0), round(fy0), round(fx1), round(fy1)],
                            "overlap_pct_of_face": round(100 * ix * iy / max(1.0, (fx1 - fx0) * (fy1 - fy0)))})
        if not out and not hit:
            continue
        row = issues.setdefault(it["segment_id"], {
            "segment_id": it["segment_id"], "kind": it["kind"], "label": it.get("label"), "track": it["track"],
            "on_screen_s": [round(it["start_s"], 2), round(it["end_s"], 2)], "moments": []})
        mo: dict[str, Any] = {"t_s": round(t / US, 2), "box_px": [round(x0), round(y0), round(x1), round(y1)]}
        if out:
            mo["outside_safe_px"] = out
        if hit:
            mo["covers_face"] = hit
        row["moments"].append(mo)
    for row in issues.values():
        fix = {}
        worst = {}
        for mo in row["moments"]:
            for k, v in (mo.get("outside_safe_px") or {}).items():
                worst[k] = max(worst.get(k, 0), v)
        dx = (worst.get("left", 0) - worst.get("right", 0))
        dy = (worst.get("top", 0) - worst.get("bottom", 0))
        if dx:
            fix["move_x_px"] = dx
            fix["move_x"] = round(dx / (W / 2), 4)
        if dy:
            fix["move_y_px"] = dy
            fix["move_y"] = round(-dy / (H / 2), 4)  # canvas y is up
        if any(mo.get("covers_face") for mo in row["moments"]):
            lows = [max(f["face_px"][3] for f in mo["covers_face"]) for mo in row["moments"] if mo.get("covers_face")]
            tops = [mo["box_px"][1] for mo in row["moments"] if mo.get("covers_face")]
            down = max(lows) + face_margin_px + 1 - min(tops)
            fix["clear_face_by_moving_down_px"] = round(down)
        if worst.get("left") and worst.get("right"):
            fix["note"] = "wider than the safe zone: make it smaller (fit_width / scale) instead of moving it"
        row["suggest"] = fix
    rows = sorted(issues.values(), key=lambda r: r["on_screen_s"][0])
    return {"canvas": [W, H], "safe_zone_px": [round(sx0), round(sy0), round(sx1), round(sy1)],
            "items_checked": len(items), "moments_checked": checked, "face_frames": len(face_at),
            "faces_found": sum(len(v) for v in face_at.values()),
            "ok": not rows, "issues": rows,
            "not_checked": [{k: v for k, v in s.items() if k != "seg"} for s in skipped][:40]}


def _font():
    import capcut_paths as cpaths
    return cpaths.ui_font(13)


def annotate(d: cw.Draft, res: dict[str, Any], out_path: str, limit: int = 12) -> str | None:
    """Contact sheet of the problem moments: background frame (from the source file, not CapCut's render), safe
    zone in green, the item's box in red, faces in yellow."""
    from PIL import Image, ImageDraw
    W, H = res["canvas"]
    moments = [(r, mo) for r in res["issues"] for mo in r["moments"]][:limit]
    if not moments:
        return None
    tiles = []
    tw = 270
    th = int(tw * H / W)
    for r, mo in moments:
        t = mo["t_s"] * US
        canvas = Image.new("RGB", (W, H), (30, 30, 30))
        bg = _background(d, t, W, H)
        if bg:
            s, m = bg
            src = s.get("source_timerange") or {"start": 0}
            st = (int(src.get("start") or 0) + (t - s["target_timerange"]["start"]) * float(s.get("speed") or 1.0)) / US
            cx, cy, dw, dh = ctrack._display_rect(d, s, m)
            p = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{st:.3f}", "-i", m["path"], "-frames:v", "1",
                                "-vf", f"scale={max(2, int(dw))}:{max(2, int(dh))}", "-f", "image2pipe", "-vcodec", "png", "-"],
                               capture_output=True)
            if p.stdout:
                import io
                im = Image.open(io.BytesIO(p.stdout)).convert("RGB")
                canvas.paste(im, (int(W / 2 + cx - dw / 2), int(H / 2 - cy - dh / 2)))
        g = ImageDraw.Draw(canvas)
        sz = res["safe_zone_px"]
        g.rectangle(sz, outline=(0, 230, 0), width=6)
        for f in mo.get("covers_face") or []:
            g.rectangle(f["face_px"], outline=(255, 220, 0), width=8)
        g.rectangle(mo["box_px"], outline=(255, 40, 40), width=8)
        tile = canvas.resize((tw, th))
        gd = ImageDraw.Draw(tile)
        gd.rectangle([0, 0, tw, 22], fill=(0, 0, 0))
        label = str(r.get("label") or "").replace("\n", " ")[:28]
        gd.text((4, 3), f"{mo['t_s']}s {r['kind']}: {label}", fill=(255, 255, 0), font=_font())
        tiles.append(tile)
    cols = min(4, len(tiles))
    rows = (len(tiles) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tw + (cols - 1) * 6, rows * th + (rows - 1) * 6), (15, 15, 15))
    for i, tile in enumerate(tiles):
        sheet.paste(tile, ((i % cols) * (tw + 6), (i // cols) * (th + 6)))
    sheet.save(out_path, quality=88)
    return out_path
