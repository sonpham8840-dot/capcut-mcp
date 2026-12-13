"""Offline renderer for basic Windows timelines, independent of CapCut's UI."""
import json
import math
import os
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg
import capcut_writer as cw


def destination(output_path, overwrite):
    target = Path(output_path).expanduser().resolve()
    if target.suffix.lower() not in {".mp4", ".mov"}:
        raise ValueError("Choose an MP4 or MOV output path.")
    if target.exists() and not overwrite:
        raise FileExistsError(str(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def title_image(material, path, w, h):
    payload = json.loads(material["content"])
    style = (payload.get("styles") or [{}])[0]
    font_path = (style.get("font") or {}).get("path")
    size = max(8, int(float(style.get("size", 12)) * min(w, h) / 100))
    font = ImageFont.truetype(font_path if font_path and Path(font_path).is_file()
                              else cw.resolve_font(None), size)
    rgb = style.get("fill", {}).get("content", {}).get("solid", {}).get("color", [1, 1, 1])
    image = Image.new("RGBA", (w, h))
    ImageDraw.Draw(image).multiline_text((w / 2, h / 2), payload["text"], font=font,
                                        fill=tuple(round(x * 255) for x in rgb[:3]), anchor="mm", align="center")
    image.save(path)


def render(folder, info, output_path, overwrite=False, fps=None, resolution=None, timeout_s=1800):
    target = destination(output_path, overwrite)
    cfg = info["canvas_config"]
    w, h = int(cfg["width"]), int(cfg["height"])
    rate = float(fps or info.get("fps") or 30)
    duration = info["duration"] / cw.US
    if not (0 < rate <= 120 and 0 < duration and 0 < min(w, h) <= max(w, h) <= 8192 and timeout_s > 0):
        raise ValueError("Invalid canvas, duration, fps or timeout.")
    if resolution:
        short = {"480P": 480, "720P": 720, "1080P": 1080, "2K": 1440, "4K": 2160}[resolution.upper()]
        factor = short / min(w, h)
        w, h = round(w * factor), round(h * factor)
    w, h = w + w % 2, h + h % 2
    if max(w, h) > 8192:
        raise ValueError("Requested dimensions exceed 8192 px.")
    materials = {m["id"]: m for group in info["materials"].values() if isinstance(group, list)
                 for m in group if isinstance(m, dict) and m.get("id")}
    start, end = cw.export_range_of(info) or (0, info["duration"])
    start, length = start / cw.US, (end - start) / cw.US
    args = [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-xerror"]
    graph = [f"color=black:s={w}x{h}:r={rate}:d={duration}[base]",
             f"anullsrc=r=48000:cl=stereo:d={duration}[silence]"]
    base, audio, index = "base", ["[silence]"], 0
    warnings = {"Basic render approximates typography and excludes CapCut effects, transitions, masks and keyframes."}
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        for track in info["tracks"]:
            kind, flags = track["type"], track.get("attribute", 0)
            for seg in track.get("segments", []):
                if not seg.get("visible", True):
                    continue
                if kind not in ("video", "audio", "text"):
                    warnings.add("Skipped track type: " + kind)
                    continue
                m = materials[seg["material_id"]]
                tr = seg["target_timerange"]
                t, dur = tr["start"] / cw.US, tr["duration"] / cw.US
                if dur <= 0 or t >= start + length or t + dur <= start:
                    continue
                speed = float(seg.get("speed") or 1)
                if not 0.01 <= speed <= 100:
                    raise ValueError("Unsupported speed.")
                still = kind == "text" or m.get("type") == "photo"
                if kind == "text":
                    src = Path(tmp) / f"title{index}.png"
                    title_image(m, src, w, h)
                else:
                    src = folder / cw._resolve_draft_path(folder, m["path"])
                    if not src.is_file() or src.resolve() == target:
                        raise ValueError(f"Missing source or output would replace input: {src}")
                if still:
                    args += ["-loop", "1", "-framerate", str(rate), "-t", str(dur)]
                else:
                    offset = (seg.get("source_timerange") or {}).get("start", 0) / cw.US
                    args += ["-ss", str(offset), "-t", str(dur * speed)]
                args += ["-i", str(src)]
                if kind != "audio" and not flags & 2:
                    clip = seg.get("clip") or {}
                    pos = clip.get("transform") or {}
                    scale = clip.get("scale") or {}
                    sx, sy = float(scale.get("x", 1)), float(scale.get("y", 1))
                    x, y = float(pos.get("x", 0)) * w / 2, -float(pos.get("y", 0)) * h / 2
                    alpha = float(clip.get("alpha", 1))
                    angle = math.radians(float(clip.get("rotation", 0)))
                    if not 0 < max(sx, sy) <= 10:
                        raise ValueError("Unsupported scale.")
                    graph.append(f"[{index}:v]setpts=(PTS-STARTPTS)/{speed},fps={rate},"
                                 f"scale={w}:{h}:force_original_aspect_ratio=decrease,setsar=1,"
                                 f"scale=iw*{sx}:ih*{sy},format=rgba,colorchannelmixer=aa={alpha},"
                                 f"rotate={angle}:ow=rotw({angle}):oh=roth({angle}):c=none,"
                                 f"setpts=PTS+{t}/TB[v{index}]")
                    graph.append(f"[{base}][v{index}]overlay=x=(W-w)/2+{x}:y=(H-h)/2+{y}:"
                                 f"eof_action=pass:enable='gte(t,{t})*lt(t,{t+dur})'[b{index}]")
                    base = f"b{index}"
                if not still and not flags & 1 and cw.probe(str(src))["has_audio"]:
                    tempo = []
                    while speed < .5:
                        tempo.append("atempo=0.5")
                        speed *= 2
                    tempo.append(f"atempo={speed}")
                    graph.append(f"[{index}:a]asetpts=PTS-STARTPTS,{','.join(tempo)},"
                                 f"volume={float(seg.get('volume',1))},atrim=duration={dur},"
                                 f"adelay={round(t*1000)}:all=1[a{index}]")
                    audio.append(f"[a{index}]")
                index += 1
        graph.append(f"[{base}]trim=start={start}:duration={length},setpts=PTS-STARTPTS[out]")
        graph.append(f"{''.join(audio)}amix=inputs={len(audio)}:normalize=0:duration=first,"
                     f"atrim=start={start}:duration={length},asetpts=PTS-STARTPTS[sound]")
        script = Path(tmp) / "filters.txt"
        script.write_text(";\n".join(graph), encoding="utf-8")
        output = Path(tmp) / ("render" + target.suffix)
        args += ["-/filter_complex", str(script), "-map", "[out]", "-map", "[sound]",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast",
                 "-crf", "18", "-c:a", "aac", "-movflags", "+faststart", str(output)]
        result = subprocess.run(args, capture_output=True, timeout=timeout_s)
        if result.returncode:
            raise ValueError(result.stderr.decode("utf-8", "replace")[-1200:])
        probe = cw.probe(str(output))
        if abs(probe["duration_us"] / cw.US - length) > max(.15, 2/rate):
            raise ValueError("Unexpected output duration.")
        (os.replace if overwrite else os.rename)(output, target)
    return {"engine": "ffmpeg", "output_path": str(target), "width": w, "height": h,
            "duration_s": length, "fps": rate, "warnings": sorted(warnings)}
