"""Style profiles: read the look of a finished draft (text looks + animations + their sound effects, clip LUT and
Adjust, music bed, full-length overlays such as a logo frame, cut whooshes, transitions, end card) and apply it
to another draft, so a new video can be built "like H50_Tinhnang" without re-reading the reference by hand.

Profiles are JSON files in templates/styles/<name>.json (one per style; readable and editable).
"""
from __future__ import annotations

import copy
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

import capcut_audio as caud
import capcut_presets as cpre
import capcut_writer as cw

STYLE_DIR = Path(__file__).resolve().parent / "templates" / "styles"
US = cw.US
PARTS = ("texts", "color", "music", "overlays", "cut_sfx", "transitions", "end_card")
DEFAULT_PARTS = ("texts", "color", "music", "overlays")


class StyleError(cw.WriteError):
    pass


def _slug(name: str) -> str:
    s = re.sub(r"[^\w\- ]+", "", name, flags=re.UNICODE).strip()
    if not s:
        raise StyleError("Give the style a name (letters / digits).")
    return s


def _mats(d: cw.Draft) -> dict[str, tuple[str, dict[str, Any]]]:
    out = {}
    for k, v in d.materials.items():
        if isinstance(v, list):
            for m in v:
                if isinstance(m, dict) and "id" in m:
                    out[m["id"]] = (k, m)
    return out


def _sec(us: int | float) -> float:
    return round(float(us) / US, 3)


def _hexc(rgb: Any) -> str | None:
    try:
        return "#" + "".join(f"{max(0, min(255, round(float(c) * 255))):02X}" for c in rgb[:3])
    except (TypeError, ValueError, IndexError):
        return None


def _is_photo(mat: dict[str, Any]) -> bool:
    return mat.get("type") == "photo" or Path(str(mat.get("path", ""))).suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")


def _text_key(look: dict[str, Any]) -> tuple:
    st = look["style"]
    font = Path(((st.get("font") or {}).get("path")) or "").stem
    fill = _hexc((((st.get("fill") or {}).get("content") or {}).get("solid") or {}).get("color"))
    strokes = st.get("strokes") or []
    stroke = None
    if strokes:
        s0 = strokes[0]
        stroke = (_hexc((((s0.get("content") or {}).get("solid") or {}).get("color"))), round(float(s0.get("width") or 0), 3))
    bg = look["material"].get("background_color") if (look["material"].get("background_alpha") or 0) > 0 else None
    return (font, fill, stroke, bg, bool(st.get("shadows")))


def _anims(d: cw.Draft, seg: dict[str, Any], M: dict) -> list[dict[str, Any]]:
    for r in seg.get("extra_material_refs", []):
        k, m = M.get(r, (None, None))
        if k == "material_animations":
            return [copy.deepcopy(a) for a in m.get("animations", []) if a.get("name")]
    return []


# ------------------------------------------------------------------ extract

def extract(d: cw.Draft, name: str) -> dict[str, Any]:
    M = _mats(d)
    dur = float(d.data.get("duration") or 0)
    cv = d.data.get("canvas_config") or {}
    tracks = d.tracks
    main = next((t for t in tracks if t["type"] == "video"), None)
    cuts = sorted({s["target_timerange"]["start"] for s in (main or {}).get("segments", [])[1:]})

    # audio segments with their names
    audio = []
    for t in tracks:
        if t["type"] != "audio":
            continue
        for s in t["segments"]:
            k, m = M.get(s["material_id"], (None, {}))
            audio.append({"seg": s, "name": m.get("name") or Path(m.get("path", "")).stem, "path": m.get("path"),
                          "start": s["target_timerange"]["start"], "dur": s["target_timerange"]["duration"],
                          "volume": float(s.get("volume") if s.get("volume") is not None else 1.0), "mat": m})
    used_audio: set[int] = set()

    # ---- music bed: longest audio covering >= 40 % of the video
    music = None
    if audio and dur:
        a = max(audio, key=lambda x: x["dur"])
        if a["dur"] >= 0.4 * dur:
            fade = next((M[r][1] for r in a["seg"].get("extra_material_refs", [])
                         if r in M and M[r][0] == "audio_fades"), None)
            music = {"name": a["name"], "path": a["path"], "volume": round(a["volume"], 4),
                     "fade_in_s": _sec(fade["fade_in_duration"]) if fade else 0.0,
                     "fade_out_s": _sec(fade["fade_out_duration"]) if fade else 0.0,
                     "covers": round(a["dur"] / dur, 2)}
            used_audio.add(id(a["seg"]))

    # ---- texts, grouped by look (font, fill, stroke, background, shadow); size / position kept per group
    groups: dict[tuple, dict[str, Any]] = {}
    for t in tracks:
        if t["type"] != "text":
            continue
        for s in t["segments"]:
            try:
                look = cpre.look_of(d, s)
            except cw.WriteError:
                continue
            key = _text_key(look)
            g = groups.setdefault(key, {"looks": [], "anims": Counter(), "anim_dicts": {}, "sizes": [], "ys": [],
                                        "xs": [], "sfx": Counter(), "sfx_vol": [], "examples": []})
            g["looks"].append(look)
            g["sizes"].append(float(look["style"].get("size") or 0))
            g["xs"].append(look["transform"]["x"])
            g["ys"].append(look["transform"]["y"])
            g["examples"].append(look["sample_text"])
            an = _anims(d, s, M)
            sig = tuple(sorted((a["type"], a["name"]) for a in an))
            g["anims"][sig] += 1
            g["anim_dicts"].setdefault(sig, an)
            st = s["target_timerange"]["start"]
            for a in audio:
                if id(a["seg"]) in used_audio or a["dur"] > 6 * US:
                    continue
                if abs(a["start"] - st) <= 0.15 * US:
                    g["sfx"][a["name"]] += 1
                    g["sfx_vol"].append(a["volume"])
                    used_audio.add(id(a["seg"]))
    text_styles = []
    for i, (key, g) in enumerate(sorted(groups.items(), key=lambda kv: -len(kv[1]["looks"]))):
        look = copy.deepcopy(g["looks"][0])
        sizes = sorted(g["sizes"])
        ys = sorted(g["ys"])
        anim_list = [{"type": a["type"], "name": a["name"], "duration_s": _sec(a.get("duration") or 0)}
                     for sig, n in g["anims"].most_common() for a in g["anim_dicts"][sig]]
        text_styles.append({
            "id": f"t{i + 1}", "count": len(g["looks"]),
            "font": key[0], "fill": key[1], "stroke": {"color": key[2][0], "width": key[2][1]} if key[2] else None,
            "background": key[3], "shadow": key[4],
            "size": {"min": sizes[0], "median": sizes[len(sizes) // 2], "max": sizes[-1]},
            "y_median": round(ys[len(ys) // 2], 4), "x_median": round(sorted(g["xs"])[len(g["xs"]) // 2], 4),
            "in_animations": sorted({a["name"] for a in anim_list if a["type"] == "in"}),
            "out_animations": sorted({a["name"] for a in anim_list if a["type"] == "out"}),
            "sfx": [n for n, _ in g["sfx"].most_common()],
            "sfx_volume": round(sum(g["sfx_vol"]) / len(g["sfx_vol"]), 3) if g["sfx_vol"] else None,
            "examples": g["examples"][:5],
            "look": look,
            "animations": [{"sig": list(map(list, sig)), "count": n, "dicts": g["anim_dicts"][sig]}
                           for sig, n in g["anims"].most_common()],
        })

    # ---- cut sound effects: short sounds starting 0..0.5 s before a main-track cut
    cut_sfx = Counter()
    offs, vols = [], []
    for a in audio:
        if id(a["seg"]) in used_audio or a["dur"] > 2 * US:
            continue
        near = [c for c in cuts if -0.5 * US <= a["start"] - c <= 0.1 * US]
        if near:
            cut_sfx[a["name"]] += 1
            offs.append(a["start"] - near[0])
            vols.append(a["volume"])
            used_audio.add(id(a["seg"]))
    other_sfx = Counter(a["name"] for a in audio if id(a["seg"]) not in used_audio and a["dur"] <= 6 * US)

    # ---- clip colour (LUT + Adjust): most common setup on real video clips
    looks = Counter()
    look_val: dict[tuple, dict[str, Any]] = {}
    n_video = 0
    overlays, end_card = [], None
    for ti, t in enumerate(tracks):
        if t["type"] != "video":
            continue
        for si, s in enumerate(t["segments"]):
            k, mat = M.get(s["material_id"], (None, {}))
            if k != "videos":
                continue
            if _is_photo(mat):
                if dur and s["target_timerange"]["duration"] >= 0.9 * dur:
                    clip = s.get("clip") or {}
                    overlays.append({"path": mat.get("path"), "x": clip.get("transform", {}).get("x", 0.0),
                                     "y": clip.get("transform", {}).get("y", 0.0),
                                     "scale": (clip.get("scale") or {}).get("x", 1.0),
                                     "alpha": clip.get("alpha", 1.0)})
                elif t is main and si == len(t["segments"]) - 1:
                    clip = s.get("clip") or {}
                    canvas = next((M[r][1] for r in s.get("extra_material_refs", [])
                                   if r in M and M[r][0] == "canvases"), {})
                    end_card = {"path": mat.get("path"), "duration_s": _sec(s["target_timerange"]["duration"]),
                                "scale": (clip.get("scale") or {}).get("x", 1.0),
                                "canvas_color": canvas.get("color") if canvas.get("type") == "canvas_color" else None}
                continue
            n_video += 1
            lut, adj = None, {}
            for r in s.get("extra_material_refs", []):
                kk, m = M.get(r, (None, {}))
                if kk != "effects":
                    continue
                if m.get("type") == "lut":
                    lut = (Path(str(m.get("path", "")).split(";")[0]).stem or m.get("name"), round(float(m.get("value") or 1), 3),
                           str(m.get("path", "")).split(";")[0])
                elif m.get("type") in cw.COLOR_NAMES or m.get("type") in cw.COLOR_ALIASES.values():
                    adj[cw.COLOR_NAMES.get(m["type"], m["type"])] = round(float(m.get("value") or 0) * cw.COLOR_SCALE, 2)
            sig = (lut[0] if lut else None, lut[1] if lut else None, tuple(sorted(adj.items())))
            looks[sig] += 1
            look_val[sig] = {"lut": {"name": lut[0], "intensity": lut[1], "path": lut[2]} if lut else None,
                             "adjust": adj}
    color = None
    if looks:
        sig, n = looks.most_common(1)[0]
        color = {**look_val[sig], "clips": n, "of_video_clips": n_video}

    trans = Counter()
    tdur = []
    for s in (main or {}).get("segments", []):
        for r in s.get("extra_material_refs", []):
            k, m = M.get(r, (None, {}))
            if k == "transitions":
                trans[m.get("name")] += 1
                tdur.append(_sec(m.get("duration") or 0))

    return {
        "name": name, "source_draft": d.folder.name,
        "canvas": {"width": cv.get("width"), "height": cv.get("height"), "fps": d.data.get("fps")},
        "duration_s": _sec(dur),
        "text_styles": text_styles,
        "color": color,
        "music": music,
        "overlays": overlays,
        "end_card": end_card,
        "cut_sfx": {"names": [n for n, _ in cut_sfx.most_common()], "count": sum(cut_sfx.values()),
                    "offset_s": round(sorted(offs)[len(offs) // 2] / US, 3) if offs else -0.24,
                    "volume": round(sum(vols) / len(vols), 3) if vols else 1.0} if cut_sfx else None,
        "transitions": {"names": [n for n, _ in trans.most_common()], "count": sum(trans.values()),
                        "duration_s": round(sorted(tdur)[len(tdur) // 2], 3) if tdur else None} if trans else None,
        "other_sfx": [n for n, _ in other_sfx.most_common(15)],
    }


def summary(p: dict[str, Any]) -> dict[str, Any]:
    """The profile without the bulky raw looks / animation dicts."""
    out = {k: v for k, v in p.items() if k != "text_styles"}
    out["text_styles"] = [{k: v for k, v in t.items() if k not in ("look", "animations")} for t in p["text_styles"]]
    return out


def save(p: dict[str, Any], overwrite: bool) -> Path:
    STYLE_DIR.mkdir(parents=True, exist_ok=True)
    f = STYLE_DIR / f"{_slug(p['name'])}.json"
    if f.exists() and not overwrite:
        raise StyleError(f"Style '{p['name']}' exists; pass overwrite=true to replace it.")
    f.write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
    return f


def list_styles() -> list[dict[str, Any]]:
    out = []
    for f in sorted(STYLE_DIR.glob("*.json")) if STYLE_DIR.is_dir() else []:
        try:
            p = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({"name": p.get("name"), "source_draft": p.get("source_draft"), "canvas": p.get("canvas"),
                    "text_styles": len(p.get("text_styles", [])), "file": str(f)})
    return out


def load(name: str) -> dict[str, Any]:
    f = STYLE_DIR / f"{_slug(name)}.json"
    if not f.exists():
        hits = [s for s in list_styles() if (s["name"] or "").lower() == name.strip().lower()]
        if not hits:
            raise StyleError(f"No style '{name}'. Saved styles: {', '.join(s['name'] for s in list_styles()) or 'none'} "
                             "(make one with capcut_extract_style).")
        f = Path(hits[0]["file"])
    return json.loads(f.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ apply

def _pick_style(p: dict[str, Any], ref: str | int | None) -> dict[str, Any]:
    ts = p.get("text_styles") or []
    if not ts:
        raise StyleError("This style has no text looks.")
    if ref is None:
        return ts[0]
    for t in ts:
        if str(ref).lower() in (t["id"].lower(), str(ts.index(t))):
            return t
    raise StyleError(f"No text style '{ref}' (have {', '.join(t['id'] for t in ts)}).")


def _add_sfx(d: cw.Draft, name: str, path: str | None, start_s: float, volume: float) -> dict[str, Any]:
    try:
        return caud.add_library_audio(d, name, None, start_s, None, None, volume)
    except cw.WriteError:
        if path and Path(path).is_file():
            return d.add_audio(path, start_s, None, 0.0, None, volume)
        raise


def apply(d: cw.Draft, p: dict[str, Any], parts: list[str], segment_ids: list[str] | None, text_style: str | None,
          keep_size: bool, sfx: str, overwrite_color: bool) -> dict[str, Any]:
    bad = [x for x in parts if x not in PARTS]
    if bad:
        raise StyleError(f"Unknown part(s) {bad}; use {', '.join(PARTS)}.")
    if sfx not in ("cycle", "same", "none"):
        raise StyleError("sfx must be cycle, same or none.")
    M = _mats(d)
    done: dict[str, Any] = {}
    main = next((t for t in d.tracks if t["type"] == "video"), None)
    end_us = int(d.recompute_duration())

    if "texts" in parts:
        ts = _pick_style(p, text_style)
        ids = segment_ids or [s["id"] for t in d.tracks if t["type"] == "text" for s in t["segments"]]
        texts = []
        for t in d.tracks:
            for s in t["segments"]:
                if s["id"] in ids and t["type"] == "text":
                    texts.append(s)
        texts.sort(key=lambda s: s["target_timerange"]["start"])
        anim_sets = [a["dicts"] for a in ts.get("animations", []) if a["dicts"]]
        in_names = [a for a in (ts.get("in_animations") or [])]
        n_sfx = 0
        for i, s in enumerate(texts):
            m = next(x for x in d.materials["texts"] if x["id"] == s["material_id"])
            old_size = float(m.get("font_size") or 0)
            content = json.loads(m["content"])
            old_sizes = [float(x.get("size") or old_size) for x in content.get("styles", []) if isinstance(x, dict)]
            look = copy.deepcopy(ts["look"])
            cpre.apply(d, s["id"], look, False)
            if keep_size and old_size:
                m = next(x for x in d.materials["texts"] if x["id"] == s["material_id"])
                c2 = json.loads(m["content"])
                for st, sz in zip(c2.get("styles", []), old_sizes or [old_size]):
                    st["size"] = sz
                m["font_size"] = old_size
                m["content"] = json.dumps(c2, ensure_ascii=False)
            # entrance / exit animations: cycle through the reference's sets so texts do not all move the same
            if anim_sets:
                chosen = anim_sets[i % len(anim_sets)] if len(in_names) > 1 else anim_sets[0]
                holder = next((M2 for M2 in d.materials.setdefault("material_animations", [])
                               if M2["id"] in s["extra_material_refs"]), None)
                if holder is None:
                    holder = {"id": cw.new_id(), "type": "sticker_animation", "animations": [],
                              "multi_language_current": "none"}
                    d.materials["material_animations"].append(holder)
                    s["extra_material_refs"].append(holder["id"])
                seg_dur = s["target_timerange"]["duration"]
                new = []
                for a in chosen:
                    a = copy.deepcopy(a)
                    a["start"] = 0
                    a["duration"] = min(int(a.get("duration") or 500000), max(1, seg_dur // 2))
                    new.append(a)
                holder["animations"] = new
            names = ts.get("sfx") or []
            if sfx != "none" and names:
                nm = names[i % len(names)] if sfx == "cycle" else names[0]
                _add_sfx(d, nm, None, s["target_timerange"]["start"] / US, float(ts.get("sfx_volume") or 1.0))
                n_sfx += 1
        done["texts"] = {"style": ts["id"], "texts": len(texts), "sfx_added": n_sfx, "kept_size": keep_size}

    if "color" in parts and p.get("color"):
        c = p["color"]
        n = 0
        skipped = 0
        for t in d.tracks:
            if t["type"] != "video":
                continue
            for s in t["segments"]:
                k, mat = M.get(s["material_id"], (None, {}))
                if k != "videos" or _is_photo(mat):
                    continue
                refs = {M.get(r, (None, {}))[1].get("type") for r in s.get("extra_material_refs", [])
                        if M.get(r, (None, {}))[0] == "effects"}
                if not overwrite_color and (refs & ({"lut"} | set(cw.COLOR_NAMES) | set(cw.COLOR_ALIASES.values()))):
                    skipped += 1
                    continue
                if c.get("lut"):
                    lut = c["lut"]
                    src = lut["path"] if lut.get("path") and Path(lut["path"]).is_file() else lut["name"]
                    d.set_clip_filter(s["id"], src, float(lut.get("intensity") or 1.0))
                if c.get("adjust"):
                    d.set_clip_color(s["id"], c["adjust"], reset=overwrite_color)
                n += 1
        done["color"] = {"clips": n, "skipped_already_graded": skipped,
                         "lut": (c.get("lut") or {}).get("name"), "adjust": c.get("adjust")}

    if "end_card" in parts and p.get("end_card") and main is not None:
        ec = p["end_card"]
        if not Path(ec["path"]).is_file():
            raise StyleError(f"End card image is missing: {ec['path']}")
        r = d.add_media(ec["path"], end_us / US, float(ec["duration_s"]), 0.0, d.tracks.index(main), 1.0,
                        float(ec.get("scale") or 1.0), 0.0, 0.0)
        if ec.get("canvas_color"):
            d.set_clip_canvas(r["segment_id"], "color", ec["canvas_color"], None, None, False)
        done["end_card"] = {"segment_id": r["segment_id"], "start_s": end_us / US}
        end_us = int(d.recompute_duration())

    if "music" in parts and p.get("music"):
        mu = p["music"]
        have = [s for t in d.tracks if t["type"] == "audio" for s in t["segments"]
                if s["target_timerange"]["duration"] >= 0.4 * end_us]
        if have:
            done["music"] = {"skipped": "the draft already has a long audio bed"}
        else:
            try:
                r = caud.add_library_audio(d, mu["name"], "music", 0.0, end_us / US, None, float(mu["volume"]))
            except cw.WriteError:
                if not (mu.get("path") and Path(mu["path"]).is_file()):
                    raise
                r = d.add_audio(mu["path"], 0.0, end_us / US, 0.0, None, float(mu["volume"]))
            if mu.get("fade_in_s") or mu.get("fade_out_s"):
                d.set_audio_fade(r["segment_id"], float(mu.get("fade_in_s") or 0), float(mu.get("fade_out_s") or 0))
            done["music"] = {"name": mu["name"], "volume": mu["volume"], "segment_id": r["segment_id"]}

    if "overlays" in parts and p.get("overlays"):
        added = []
        for ov in p["overlays"]:
            if not Path(ov["path"]).is_file():
                raise StyleError(f"Overlay image is missing: {ov['path']}")
            present = any(M.get(s["material_id"], (None, {}))[1].get("path") == ov["path"]
                          for t in d.tracks for s in t["segments"])
            if present:
                continue
            stop = end_us
            ec = p.get("end_card") or {}
            if main is not None and main["segments"]:
                last = main["segments"][-1]
                lk, lm = _mats(d).get(last["material_id"], (None, {}))
                if ec.get("path") and lm.get("path") == ec.get("path"):
                    stop = last["target_timerange"]["start"]  # like the reference: the frame stops at the end card
            r = d.add_media(ov["path"], 0.0, stop / US, 0.0, None, 1.0, float(ov.get("scale") or 1.0),
                            float(ov.get("x") or 0.0), float(ov.get("y") or 0.0))
            added.append(r["segment_id"])
        done["overlays"] = {"added": len(added)}

    if "transitions" in parts and p.get("transitions") and main is not None:
        names = p["transitions"]["names"]
        segs = main["segments"][:-1]
        n = 0
        for i, s in enumerate(segs):
            if any(M.get(r, (None, {}))[0] == "transitions" for r in s.get("extra_material_refs", [])):
                continue
            d.add_transition(s["id"], names[i % len(names)], p["transitions"].get("duration_s"))
            n += 1
        done["transitions"] = {"added": n}

    if "cut_sfx" in parts and p.get("cut_sfx") and main is not None:
        cs = p["cut_sfx"]
        cuts = [s["target_timerange"]["start"] for s in main["segments"][1:]]
        n = 0
        for c in cuts:
            t = max(0.0, c / US + float(cs.get("offset_s") or -0.24))
            _add_sfx(d, cs["names"][0], None, t, float(cs.get("volume") or 1.0))
            n += 1
        done["cut_sfx"] = {"added": n, "name": cs["names"][0]}
    return done
