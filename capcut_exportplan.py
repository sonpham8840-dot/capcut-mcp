"""Before exporting: will this export fit the Mac? And splitting a long / heavy export into parts.

Why: on 29/11/2026 a 4K export of "H50 EV - Long vid" (5 min, 61 4K clips, up to 12 video layers, Enhance +
stabilise, 1080p canvas) hung the Mac until the hardware watchdog reset it: the internal SSD had 9.8 GB free, so
swap could not grow. The check reads the same signals; the parts export makes each CapCut render smaller."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import capcut_writer as cw

US = cw.US
PARTS_STATE = "parts.json"  # in the part files' folder while an export in parts is unfinished
RES_H = {"480P": 480, "720P": 720, "1080P": 1080, "2K": 1440, "4K": 2160, "8K": 4320}
KBPS_GUESS = {"480P": 4000, "720P": 8000, "1080P": 20000, "2K": 35000, "4K": 60000, "8K": 120000}
HEAVY_APPS = ("Microsoft Teams", "Microsoft Edge", "Google Chrome", "Creative Cloud", "Adobe Premiere", "After Effects",
              "Photoshop", "DaVinci Resolve", "Blender", "ChatGPT", "Codex", "Antigravity", "Safari", "Zalo",
              "Lightroom", "Illustrator", "Cinema 4D", "OBS")


def _free_gb(path: str) -> float | None:
    try:
        return shutil.disk_usage(path).free / 1e9
    except OSError:
        return None


def _swap() -> dict[str, float]:
    if os.name == "nt":  # Windows: the page file plays the part of macOS swap
        import psutil
        sw = psutil.swap_memory()
        return {"total": round(sw.total / 2**30, 2), "used": round(sw.used / 2**30, 2), "free": round(sw.free / 2**30, 2)}
    r = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True)
    m = re.findall(r"(total|used|free) = ([\d.]+)M", r.stdout)
    return {k: round(float(v) / 1024, 2) for k, v in m}


def _ram_gb() -> float:
    if os.name == "nt":
        import psutil
        return psutil.virtual_memory().total / 1e9
    r = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True)
    try:
        return int(r.stdout.strip()) / 1e9
    except ValueError:
        return 0.0


def _apps() -> list[dict[str, Any]]:
    """Running apps that use a lot of memory (resident MB, all their processes together)."""
    if os.name == "nt":
        try:
            import psutil
            tot_w: dict[str, float] = {}
            for p in psutil.process_iter(["name", "memory_info"]):
                try:
                    name = (p.info["name"] or "").removesuffix(".exe")
                    tot_w[name] = tot_w.get(name, 0.0) + p.info["memory_info"].rss / 2**20
                except (psutil.Error, AttributeError, TypeError):
                    continue
            rows_w = [{"app": k, "mb": round(v)} for k, v in tot_w.items()
                      if v > 300 and k not in ("CapCut", "System", "Memory Compression", "MemCompression", "Registry",
                                                     "svchost", "dwm", "MsMpEng", "explorer")]
            return sorted(rows_w, key=lambda r: -r["mb"])[:12]
        except (ImportError, OSError):
            return []
    try:
        r = subprocess.run(["ps", "-axo", "rss=,comm="], capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError):
        return []
    tot: dict[str, float] = {}
    for line in r.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        rss, comm = parts
        app = re.search(r"/([^/]+)\.app/", comm)
        name = app.group(1) if app else Path(comm).name
        tot[name] = tot.get(name, 0.0) + int(rss) / 1024
    rows = [{"app": k, "mb": round(v)} for k, v in tot.items() if v > 300 and k not in ("CapCut", "kernel_task", "WindowServer")]
    return sorted(rows, key=lambda r: -r["mb"])[:12]


def project_load(d: cw.Draft) -> dict[str, Any]:
    """What makes the render heavy: duration, the most video layers at once, 4K sources, AI / analysis features."""
    W = int((d.data.get("canvas_config") or {}).get("width") or 1080)
    H = int((d.data.get("canvas_config") or {}).get("height") or 1920)
    vids = {m["id"]: m for m in d.materials.get("videos", [])}
    events = []
    big = 0
    heavy = {"enhance": 0, "stabilize": 0, "remove_bg": 0, "optical_flow": 0, "denoise_video": 0}
    for t in d.tracks:
        if t["type"] != "video" or t.get("attribute", 0) & 2:
            continue
        for s in t["segments"]:
            m = vids.get(s["material_id"]) or {}
            if m.get("type") != "video":
                continue
            tr = s["target_timerange"]
            events += [(tr["start"], 1), (tr["start"] + tr["duration"], -1)]
            if max(int(m.get("width") or 0), int(m.get("height") or 0)) >= 3000:
                big += 1
            if (m.get("matting") or {}).get("flag"):
                heavy["remove_bg"] += 1
            if (m.get("stable") or {}).get("stable_level"):
                heavy["stabilize"] += 1
            va = m.get("video_algorithm") or {}
            if va.get("algorithms"):
                heavy["enhance"] += 1
            if (va.get("noise_reduction") or s.get("enable_video_noise_reduction")):
                heavy["denoise_video"] += 1
            if s.get("is_ai_interpolation") or (s.get("frame_interpolation") or {}).get("enable"):
                heavy["optical_flow"] += 1
    cur = mx = 0
    for _, dv in sorted(events, key=lambda e: (e[0], e[1])):
        cur += dv
        mx = max(mx, cur)
    return {"canvas": [W, H], "duration_s": round(int(d.data.get("duration") or 0) / US, 1),
            "max_video_layers": mx, "clips_4k_or_more": big, "ai_and_analysis": {k: v for k, v in heavy.items() if v},
            "effects": sum(len(t["segments"]) for t in d.tracks if t["type"] == "effect"),
            "adjustment_layers": sum(len(t["segments"]) for t in d.tracks if t["type"] == "adjust")}


def check(d: cw.Draft, resolution: str = "1080P", kbps: int | None = None, output_dir: str | None = None) -> dict[str, Any]:
    res = resolution.upper()
    if res not in RES_H:
        raise cw.WriteError(f"resolution is one of {', '.join(RES_H)}.")
    load = project_load(d)
    W, H = load["canvas"]
    short = min(W, H)
    out_h = RES_H[res]
    dur = load["duration_s"]
    rng = cw.export_range_info(d.data)
    if rng and not rng["whole_timeline"]:
        dur = rng["duration_s"]
    size_gb = (kbps or KBPS_GUESS[res]) * 1000 / 8 * dur / 1e9
    internal = _free_gb("/System/Volumes/Data") or _free_gb("/")
    dest = _free_gb(output_dir) if output_dir else None
    ram = _ram_gb()
    swap = _swap()
    apps = _apps()
    risks, todo = [], []
    if out_h > short + 1:
        risks.append(f"Exporting {res} from a {W}x{H} project scales it up {out_h / short:.1f}x: "
                     f"{(out_h / short) ** 2:.1f}x the pixels to render, no extra detail.")
        todo.append(f"Export at the project's size ({'1080P' if short <= 1080 else str(short) + 'p'}) unless the "
                    "platform needs more; for real 4K set the project canvas to 4K before editing.")
    # internal SSD: swap lives there; a 4K render of a layered project can want 10-25 GB of swap on 16 GB RAM
    need_internal = 12 + (15 if out_h >= 2160 else 5 if out_h >= 1440 else 0) + (5 if load["max_video_layers"] >= 6 else 0)
    if internal is not None and internal < need_internal:
        risks.append(f"Only {internal:.1f} GB free on the internal disk (swap lives there); this export may need "
                     f"~{need_internal} GB of room. When swap cannot grow the Mac freezes and resets (what happened "
                     "on 29/11/2026).")
        todo.append(f"Free at least {need_internal - internal:.0f} GB on the internal disk (Downloads, CapCut cache in "
                    "Settings > Cache, old drafts) before exporting.")
    if dest is not None and dest < size_gb * 2 + 2:
        risks.append(f"Only {dest:.1f} GB free where the file goes; the export needs about {size_gb:.1f} GB "
                     "(twice that while it is being written).")
        todo.append("Pick a destination with more room or free space there.")
    if swap.get("used", 0) > 2:
        risks.append(f"{swap['used']:.1f} GB of swap already in use before the export starts.")
        todo.append("Quit other apps (and restart CapCut) so the export starts with free memory.")
    hogs = [a for a in apps if any(h.lower() in a["app"].lower() for h in HEAVY_APPS) and a["mb"] > 300]
    if hogs and (out_h >= 1440 or load["max_video_layers"] >= 6):
        todo.append("Quit before exporting: " + ", ".join(f"{a['app']} ({a['mb'] / 1024:.1f} GB)" for a in hogs[:6]))
    heavy = load["ai_and_analysis"]
    if load["max_video_layers"] >= 8:
        risks.append(f"Up to {load['max_video_layers']} video layers play at once; each 4K layer is decoded in memory.")
    if heavy.get("enhance"):
        risks.append(f"{heavy['enhance']} clip(s) use Enhance (AI): heavy on GPU memory during export.")
        todo.append("Turn off Enhance where it is not needed (capcut_set_clip_enhance enable=false) or export in parts.")
    if dur > 120 and (out_h >= 1440 or load["max_video_layers"] >= 8 or heavy):
        todo.append("Export in parts (capcut_export_parts): each part is a short render, joined without re-encoding.")
    # hidden clips still count towards the length: a blank tail after the last visible content
    vis_end = 0
    for t in d.tracks:
        if t.get("attribute", 0) & 2 or t["type"] not in ("video", "text", "sticker", "effect", "audio"):
            continue
        for sg in t["segments"]:
            if sg.get("visible") is False:
                continue
            vis_end = max(vis_end, sg["target_timerange"]["start"] + sg["target_timerange"]["duration"])
    rr = cw.export_range_of(d.data)
    tail = (rr[1] if rr else int(d.data.get("duration") or 0)) - vis_end
    if tail > US:
        culprits = [{"track": i, "start_s": round(sg["target_timerange"]["start"] / US, 2),
                     "end_s": round((sg["target_timerange"]["start"] + sg["target_timerange"]["duration"]) / US, 2)}
                    for i, t in enumerate(d.tracks) for sg in t["segments"]
                    if sg["target_timerange"]["start"] + sg["target_timerange"]["duration"] > vis_end]
        risks.append(f"The project runs {tail / US:.1f}s past its last visible / audible content (a hidden clip "
                     f"still sets the length): the export would end with {tail / US:.1f}s of black.")
        todo.append("Trim or delete the hidden clip(s) that run past the end: " +
                    ", ".join(f"track {c['track']} {c['start_s']}-{c['end_s']}s" for c in culprits[:4]))
    if rng and not rng["whole_timeline"]:
        risks.append(f"In / Out is marked on the timeline: CapCut exports only {rng['start_s']}-{rng['end_s']}s "
                     f"({rng['duration_s']}s of {load['duration_s']}s).")
        todo.append("If the whole video is wanted: capcut_export(export_range=\"full\") or "
                    "capcut_set_export_range(clear=true).")
    level = "high" if any("internal disk" in r for r in risks) and out_h >= 1440 else \
            "medium" if risks else "low"
    return {"risk": level, "resolution": res, "estimated_file_gb": round(size_gb, 2), "project": load,
            **({"export_range": rng} if rng else {}),
            "mac": {"ram_gb": round(ram), "internal_free_gb": round(internal, 1) if internal is not None else None,
                    "destination_free_gb": round(dest, 1) if dest is not None else None, "swap_gb": swap,
                    "big_apps": apps[:8]},
            "risks": risks, "do_first": todo}


# ---------------------------------------------------------------- split points + trimming a copy to a range

def cut_points(d: cw.Draft, parts: int, span: tuple[int, int] | None = None) -> list[float]:
    """Times (s) to split at: main-track cuts without a transition, near equal parts, crossing as few other
    clips / texts / effects as possible (a split restarts an effect's own animation). span = (start_us, end_us)
    limits it to the In / Out range."""
    lo, hi = span if span else (0, int(d.data.get("duration") or 0))
    total = hi - lo
    main = next((t for t in d.tracks if t["type"] == "video"), None)
    if not main or parts < 2:
        return []
    trans = {m["id"] for m in d.materials.get("transitions", [])}
    cands = []
    segs = sorted(main["segments"], key=lambda s: s["target_timerange"]["start"])
    for a, b in zip(segs, segs[1:]):
        end = a["target_timerange"]["start"] + a["target_timerange"]["duration"]
        if b["target_timerange"]["start"] != end or any(r in trans for r in a.get("extra_material_refs") or []):
            continue
        crossing = sum(1 for t in d.tracks if t is not main for s in t["segments"]
                       if s["target_timerange"]["start"] < end < s["target_timerange"]["start"] + s["target_timerange"]["duration"]
                       and t["type"] in ("effect", "sticker", "text", "video", "filter", "adjust"))
        if lo < end < hi:
            cands.append((end - lo, crossing))
    if not cands:
        return []
    picks = []
    for k in range(1, parts):
        target = total * k / parts
        best = min(cands, key=lambda c: (abs(c[0] - target) / max(1, total) * 20 + c[1], abs(c[0] - target)))
        if best[0] not in picks:
            picks.append(best[0])
    return [(p + lo) / US for p in sorted(picks)]


def trim_to(d: cw.Draft, a_s: float, b_s: float) -> dict[str, Any]:
    """Keep only [a, b) of the timeline (split what crosses the edges, drop the rest) and move it to start at 0."""
    a, b = int(round(a_s * US)), int(round(b_s * US))
    for t in list(d.tracks):
        for s in list(t["segments"]):
            tr = s["target_timerange"]
            st, en = tr["start"], tr["start"] + tr["duration"]
            if st < a < en:
                r = d.split_segment(s["id"], a / US)
                d.delete_segment(r["first"]["segment_id"])
    for t in list(d.tracks):
        for s in list(t["segments"]):
            tr = s["target_timerange"]
            st, en = tr["start"], tr["start"] + tr["duration"]
            if st < b < en:
                d.split_segment(s["id"], b / US)
    for t in list(d.tracks):
        for s in list(t["segments"]):
            tr = s["target_timerange"]
            if tr["start"] >= b or tr["start"] + tr["duration"] <= a:
                d.delete_segment(s["id"])
    for t in d.tracks:
        for s in t["segments"]:
            s["target_timerange"]["start"] -= a
    d.recompute_duration()
    d.data.setdefault("config", {})["export_range"] = None  # the copy is the part: export all of it
    return {"kept_s": [a_s, b_s], "duration_s": round(int(d.data["duration"]) / US, 3)}


def parts_key(d: cw.Draft, settings: list[Any]) -> str:
    """Identity of a parts export: the timeline, its media files on disk and the export settings. The same key
    means a part rendered earlier is still the right one."""
    data = {k: d.data.get(k) for k in ("tracks", "materials", "canvas_config", "fps")}
    h = hashlib.sha256(json.dumps([data, settings], sort_keys=True, ensure_ascii=False).encode())
    paths = {m["path"] for items in d.materials.values() if isinstance(items, list)
             for m in items if isinstance(m, dict) and isinstance(m.get("path"), str) and m["path"]}
    for p in sorted(paths):
        try:
            st = os.stat(p)
            h.update(f"{p}|{st.st_size}|{st.st_mtime_ns}".encode())
        except OSError:
            h.update(f"{p}|missing".encode())
    return h.hexdigest()


def load_parts(tmpdir: Path) -> dict[str, Any]:
    """What an unfinished parts export left behind ({} when nothing)."""
    try:
        state = json.loads((tmpdir / PARTS_STATE).read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save_parts(tmpdir: Path, state: dict[str, Any]) -> None:
    (tmpdir / PARTS_STATE).write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def finished_part(state: dict[str, Any], key: str, part: dict[str, Any]) -> dict[str, Any] | None:
    """The part's record from the unfinished export, when its file is intact and nothing changed since."""
    row = (state.get("done") or {}).get(str(part["part"]))
    if state.get("key") != key or not row or [row["start_s"], row["end_s"]] != [part["start_s"], part["end_s"]]:
        return None
    try:
        return row if Path(row["file"]).stat().st_size == row["size"] else None
    except OSError:
        return None


def join(parts: list[str], out: str) -> dict[str, Any]:
    """Join parts exported with the same settings: video copied as is, sound decoded and re-encoded once so the
    joins have no AAC gaps."""
    lst = Path(out).with_suffix(".parts.txt")
    lst.write_text("".join(f"file '{p}'\n" for p in parts), encoding="utf-8")
    r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy", "-c:a", "aac", "-b:a", "320k",
                        "-movflags", "+faststart", out], capture_output=True, text=True)
    lst.unlink(missing_ok=True)
    if r.returncode != 0:
        raise cw.WriteError("ffmpeg could not join the parts: " + r.stderr.strip()[-400:])
    return {"file": out}
