"""A text card with one stressed word or figure: a colour bar wipes in behind it, or its digits roll into place, on
the moment it is spoken. The card itself is a normal CapCut text with a background box; the bar and the rolling digits
are pictures made here and kept in the draft's own folder."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import capcut_writer as cw

US = cw.US
STYLES = ("bar", "roll")
EXITS = ("auto", "slide", "fade", "cut")
IN_S, WIPE_S, OUT_S = 0.24, 0.28, 0.24
MAX_WIDTH = 0.82   # of the canvas: inside the 60..940 px safe zone of a 1080 px wide video
SOUNDS = {"bar": ("Swoosh(1094921)", 0.5, -0.08), "roll": ("Money payment sound (payment sound)", 0.45, 0.1)}


class CardError(cw.WriteError):
    pass


def _rgb(color: str) -> tuple[int, int, int]:
    return tuple(int(round(c * 255)) for c in cw.hex_to_rgb(color))  # type: ignore[return-value]


def split_text(text: str, highlight: str, gap: bool) -> tuple[str, int, int]:
    """(text to show, first and last+1 character of the highlight in it). gap: a second space where the highlight
    touches a word on its line, so that the bar around it does not touch that word."""
    at = text.lower().find(highlight.lower())
    if at < 0 or not highlight.strip():
        raise CardError(f"'{highlight}' is not in the text.")
    if "\n" in highlight:
        raise CardError("The highlight must be on one line.")
    before, word, after = text[:at], text[at:at + len(highlight)], text[at + len(highlight):]
    if gap:
        before += " " if before.endswith(" ") else ""
        after = (" " if after.startswith(" ") else "") + after
    return before + word + after, len(before), len(before) + len(word)


def layout(text: str, a: int, b: int, font: str, size: float, line_spacing: float, W: int) -> dict[str, float]:
    """Where characters a..b are, in canvas px from the text's centre (y down); the model of Draft.text_metrics."""
    f = W / 1080
    typo = cw._glyph_metrics(font, "0")[1]
    em = 6.242 * size / typo * f

    def width(s: str) -> float:
        return sum(cw._glyph_metrics(font, c)[0] for c in s) * em

    lines = text.split("\n")
    row = text[:a].count("\n")
    start = text.rfind("\n", 0, a) + 1
    pitch = 6.27 * size * (1 + line_spacing) * f
    box_h = 8.75 * size * f + pitch * (len(lines) - 1)
    left = -width(lines[row]) / 2 + width(text[start:a])
    w = width(text[a:b])
    return {"x": left + w / 2, "y": -box_h / 2 + 4.375 * size * f + row * pitch, "w": w, "em": em,
            "box_w": max(width(ln) for ln in lines) + 2.551 * size * f, "box_h": box_h}


def _media(d: cw.Draft, name: str) -> Path:
    return d.folder / f"{name}_{cw.new_id()[:8].lower()}"


def bar_png(out: Path, W: int, H: int, w: float, h: float, color: str) -> None:
    from PIL import Image, ImageDraw
    k = 3  # drawn larger, then reduced, for smooth corners
    bw, bh = int(round(w)), int(round(h))
    im = Image.new("L", (bw * k, bh * k), 0)
    ImageDraw.Draw(im).rounded_rectangle((0, 0, bw * k - 1, bh * k - 1), h * k * 0.21, 255)
    full = Image.new("RGBA", (W, H), (*_rgb(color), 0))
    full.putalpha(Image.new("L", (W, H), 0))
    alpha = Image.new("L", (W, H), 0)
    alpha.paste(im.resize((bw, bh), Image.LANCZOS), ((W - bw) // 2, (H - bh) // 2))
    full.putalpha(alpha)
    full.save(out)


def roll_mov(out: Path, text: str, font: str, em: float, color: str, fps: float, dur_s: float) -> tuple[int, int, float]:
    """The figure with its digits rolling in, on a transparent clip. Returns its size and when the last digit stops."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    from fontTools.ttLib import TTFont
    k = 2
    fnt = ImageFont.truetype(font, max(8, int(round(em * k))))
    tt = TTFont(font, fontNumber=0, lazy=True)
    try:
        asc, desc = tt["OS/2"].sTypoAscender, tt["OS/2"].sTypoDescender
    except KeyError:
        asc, desc = tt["hhea"].ascent, tt["hhea"].descent
    base = (asc + desc) / 2 / tt["head"].unitsPerEm * em * k  # CapCut centres the ascender..descender box
    ink = -fnt.getbbox("0", anchor="ls")[1]
    pad, step = int(em * k * 0.5), int(ink + em * k * 0.5)
    adv = [fnt.getlength(c) for c in text]
    w4 = int(np.ceil((sum(adv) + 2 * pad) / 4) * 4)
    h4 = int(np.ceil((ink + 2 * pad) / 4) * 4)
    x0, mid = (w4 - sum(adv)) / 2, h4 / 2 + base
    edge = max(2, int(h4 / 2 - ink / 2) * 3 // 4)
    fade = np.ones(h4, np.float32)
    fade[:edge] = np.linspace(0, 1, edge) ** 2
    fade[-edge:] = fade[:edge][::-1]
    dw = int(np.ceil(max(fnt.getlength(c) for c in "0123456789"))) + 4
    still = Image.new("L", (w4, h4), 0)
    digits, x, n = [], x0, 0
    for c, a in zip(text, adv):
        if c in "0123456789":
            seq = [*range(10), *range(int(c) + 1)]  # one full turn, then on to the digit
            im = Image.new("L", (dw, step * (len(seq) - 1) + h4), 0)
            for i, s in enumerate(seq):
                ImageDraw.Draw(im).text(((a - fnt.getlength(str(s))) / 2 + 2, mid + i * step), str(s), 255, fnt, anchor="ls")
            digits.append((x - 2, np.asarray(im, np.float32) / 255, (len(seq) - 1) * step, n * 0.02, 0.42 + n * 0.05))
            n += 1
        else:
            ImageDraw.Draw(still).text((x, mid), c, 255, fnt, anchor="ls")
        x += a
    if not digits:
        raise CardError(f"style 'roll' needs digits in the highlight; '{text}' has none.")
    rest = np.asarray(still, np.float32) / 255
    done = max(t0 + t for *_, t0, t in digits)
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{w4 // k}x{h4 // k}",
           "-r", f"{fps:g}", "-i", "-", "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-c:v", "prores_ks", "-profile:v",
           "4444", "-pix_fmt", "yuva444p10le", "-vendor", "apl0", "-colorspace", "bt709", "-color_primaries", "bt709",
           "-color_trc", "bt709", str(out)]
    rgb = _rgb(color)
    frames = []
    for i in range(max(1, int(round(dur_s * fps)))):
        if i / fps > done + 1 / fps and frames:
            frames.append(frames[-1])
            continue
        a4 = rest.copy()
        for dx, strip, travel, t0, t in digits:
            acc = np.zeros((h4, dw), np.float32)
            for sub in range(6):  # motion blur: half a frame, six samples
                u = min(1.0, max(0.0, ((i + sub / 12) / fps - t0) / t))
                pos = (1 - (1 - u) ** 3) * travel
                p, r = int(pos), pos - int(pos)
                acc += strip[p:p + h4] * (1 - r)
                if r:
                    acc += strip[p + 1:p + 1 + h4] * r
            acc /= 6
            if (i / fps - t0) / t < 1:
                acc *= fade[:, None]
            ix = int(round(dx))
            lo, hi = max(0, -ix), min(dw, w4 - ix)
            a4[:, ix + lo:ix + hi] = np.maximum(a4[:, ix + lo:ix + hi], acc[:, lo:hi])
        a1 = a4.reshape(h4 // k, k, w4 // k, k).mean((1, 3))
        frames.append(np.dstack([a1 * c for c in rgb] + [a1 * 255]).round().astype(np.uint8).tobytes())  # premultiplied
    r = subprocess.run(cmd, input=b"".join(frames), capture_output=True)
    if r.returncode or not out.is_file():
        raise CardError(f"ffmpeg could not write the rolling figure: {r.stderr.decode(errors='replace')[-250:]}")
    return w4 // k, h4 // k, done


def stack(d: cw.Draft, start: int, dur: int, top_text: bool) -> tuple[int, int, int | None]:
    """Tracks for text < picture (< text), all free in that time and above every picture and text showing then."""
    floor = max((i for i, t in enumerate(d.tracks) if t["type"] in ("video", "sticker", "text")
                 and not d._free(t, start, dur)), default=-1)
    main = next((i for i, t in enumerate(d.tracks) if t["type"] == "video"), None)
    if main is None:
        raise CardError("Put the video on the timeline first: the bar must not end up on the main track.")

    def pick(kind: str, above: int) -> int:
        for i, t in enumerate(d.tracks):
            if i > above and i != main and t["type"] == kind and d._free(t, start, dur):
                return i
        d.tracks.append(d._new_track(kind))
        return len(d.tracks) - 1

    card = pick("text", floor)
    pic = pick("video", card)
    return card, pic, pick("text", pic) if top_text else None


def _adopt(d: cw.Draft, segment_id: str, path: Path) -> None:
    """Point a clip at a file in the draft's folder the way CapCut does, so that copies of the project keep it."""
    m = d._material_of(d.find_segment(segment_id)[1])
    m["path"] = f"{cw.DRAFT_PLACEHOLDER}/{path.name}"


def add_card(d: cw.Draft, text: str, highlight: str, start_s: float, hit_s: float, end_s: float, *, style: str = "bar",
             x: float | None = None, y: float = -0.46, font: str | None = None, font_size: float = 19.0,
             color: str = "#0550A9", card_color: str = "#FFFFFF", bar_color: str | None = None,
             highlight_color: str | None = None, exit: str = "auto", sound: str | None = "auto") -> dict[str, Any]:
    if style not in STYLES:
        raise CardError(f"style must be one of {', '.join(STYLES)}.")
    if exit not in EXITS:
        raise CardError(f"exit must be one of {', '.join(EXITS)}.")
    exit = {"bar": "slide", "roll": "fade"}[style] if exit == "auto" else exit
    f = d._frame()
    a, h, b = (int(round(round(t * US / f) * f)) for t in (start_s, hit_s, end_s))
    out = 0.0 if exit == "cut" else OUT_S
    if a < 0 or h < a:
        raise CardError("The highlight's moment must be at or after the card's start.")
    if (b - h) / US < WIPE_S + out + 0.3:
        raise CardError(f"The card must stay at least {WIPE_S + out + 0.3:.2f} s after the highlight's moment to be read.")
    cv = d.data.get("canvas_config") or {}
    W, H = int(cv.get("width") or 1080), int(cv.get("height") or 1920)
    x = (-0.07 if H > W else 0.0) if x is None else x
    path = cw.resolve_font(font)
    shown, i0, i1 = split_text(text, highlight, style == "bar")
    if style == "roll" and not any(c in "0123456789" for c in shown[i0:i1]):
        raise CardError(f"style 'roll' needs digits in the highlight; '{highlight}' has none.")
    spacing = 0.02
    asked, notes = font_size, []
    g = layout(shown, i0, i1, path, font_size, spacing, W)
    if g["box_w"] > MAX_WIDTH * W:
        font_size = int(font_size * MAX_WIDTH * W / g["box_w"] * 10) / 10
        g = layout(shown, i0, i1, path, font_size, spacing, W)
        notes.append(f"font_size {asked:g} -> {font_size:g} so that the card fits the frame")
    k = W / 1080
    cx, cy = x * W / 2, -y * H / 2                      # card centre, px from the canvas centre, y down
    hx, hy = cx + g["x"], cy + g["y"]                   # highlight centre

    def X(px: float) -> float:
        return round(px / (W / 2), 5)

    def Y(px: float) -> float:
        return round(-px / (H / 2), 5)

    i_card, i_pic, i_top = stack(d, a, b - a, style == "bar")
    card = d.add_text(shown, a / US, (b - a) / US, i_card, path, font_size, color, None, 0.08, X(cx), Y(cy), 1.0,
                      "center")["segment_id"]
    d.update_text(card, line_spacing=spacing, background={"color": card_color, "style": 1, "round_corner": 50, "width": 0,
                                                          "height": 0})
    slide = -160 * k if exit == "slide" else 0.0

    def leave(px: float, py: float, seg_start: int) -> list[dict[str, Any]]:
        if exit == "cut":
            return []
        t1 = (b - seg_start) / US - f / US              # the last frame is already empty
        return [{"time_s": round(t1 - OUT_S, 4), "alpha": 1, "x": X(px), "y": Y(py)},
                {"time_s": round(t1, 4), "alpha": 0, "x": X(px + slide), "y": Y(py), "easing": "ease_in"}]

    d.add_keyframes(card, [{"time_s": 0, "scale": 0.86}, {"time_s": IN_S, "scale": 1.0, "easing": "ease_out"},
                           *leave(cx, cy, a)], "linear", False)
    ids, lands = {"card": card}, h / US + WIPE_S
    if style == "bar":
        bar_color = bar_color or color
        bw, bh = g["w"] + 1.9 * font_size * k, 6.42 * font_size * k
        png = _media(d, "bar").with_suffix(".png")
        bar_png(png, W, H, bw, bh, bar_color)
        pic = d.add_media(str(png), h / US, (b - h) / US, 0.0, i_pic, 0.0, 1.0, X(hx), Y(hy))["segment_id"]
        _adopt(d, pic, png)
        d.add_keyframes(pic, [{"time_s": 0, "scale_x": 0.03, "scale_y": 1, "x": X(hx - bw * 0.485), "y": Y(hy)},
                              {"time_s": WIPE_S, "scale_x": 1, "scale_y": 1, "x": X(hx), "y": Y(hy), "easing": "ease_out"},
                              *leave(hx, hy, h)], "linear", False)
        t0 = h + int(round(f))
        top = d.add_text(shown[i0:i1], t0 / US, (b - t0) / US, i_top, path, font_size, highlight_color or card_color, None,
                         0.08, X(hx), Y(hy), 1.0, "center")["segment_id"]
        try:
            d.set_text_animation(top, {"in": ("Wipe In LR", 0.24, None)}, False)
        except cw.WriteError:  # not downloaded on this computer
            d.add_keyframes(top, [{"time_s": 0, "alpha": 0}, {"time_s": 0.16, "alpha": 1}], "linear", False)
        if exit != "cut":
            d.add_keyframes(top, leave(hx, hy, t0), "linear", False)
        ids.update(bar=pic, highlight=top)
    else:
        # the real figure is in the card, in the card's own colour: it keeps the place of the rolling one
        d.style_text_ranges(card, [{"start": i0, "end": i1, "color": card_color}])
        mov = _media(d, "roll").with_suffix(".mov")
        vw, vh, done = roll_mov(mov, shown[i0:i1], path, g["em"], highlight_color or color, US / f, (b - a) / US)
        if done > (b - a) / US - out - 0.2:
            mov.unlink(missing_ok=True)
            raise CardError(f"The figure needs {done:.2f} s to roll and then a moment to be read: keep the card longer.")
        size = 1 / min(W / vw, H / vh)
        pic = d.add_media(str(mov), a / US, (b - a) / US, 0.0, i_pic, 0.0, size, X(hx), Y(hy))["segment_id"]
        _adopt(d, pic, mov)
        d.add_keyframes(pic, [{"time_s": 0, "scale": 0.86 * size, "x": X(cx + 0.86 * g["x"]), "y": Y(cy + 0.86 * g["y"])},
                              {"time_s": IN_S, "scale": size, "x": X(hx), "y": Y(hy), "easing": "ease_out"},
                              *leave(hx, hy, a)], "linear", False)
        ids["roll"] = pic
        lands = a / US + done
    res = {"style": style, "text": text, "highlight": highlight, "segments": ids, "start_s": a / US, "hit_s": h / US,
           "lands_s": round(lands, 3), "end_s": b / US, "exit": exit, "font_size": font_size,
           "box_px": [round(W / 2 + cx - g["box_w"] / 2), round(H / 2 + cy - g["box_h"] / 2),
                      round(W / 2 + cx + g["box_w"] / 2), round(H / 2 + cy + g["box_h"] / 2)]}
    if sound:
        name, vol, shift = SOUNDS[style] if sound == "auto" else (sound, 0.5, 0.0)
        at = max(0.0, (h / US if style == "bar" else lands - 0.2) + shift)
        try:
            import capcut_audio as caud
            res["sound"] = {"name": name, "at_s": round(at, 3),
                            "segment_id": caud.add_library_audio(d, name, "sound", at, None, None, vol)["segment_id"]}
        except (cw.WriteError, OSError) as e:
            notes.append(f"no sound added: {str(e)[:140]}")
    if notes:
        res["notes"] = notes
    return res
