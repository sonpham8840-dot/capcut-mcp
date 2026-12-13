"""Faces in video frames / images with Windows' own face detector (Windows.Media.FaceAnalysis), the Windows
counterpart of bin/capcut-faces (Apple Vision). Same request / result shape:
requests [{"path", "t"}] -> [{"path", "t", "w", "h", "faces": [{"x", "y", "w", "h", "conf"}]}], boxes 0..1 from
the top-left of the picture as displayed (ffmpeg applies the rotation)."""

from __future__ import annotations

import asyncio
import subprocess
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".heic", ".tif", ".tiff", ".webp", ".bmp", ".gif"}
MAX_SIDE = 1280


def _frame(path: str, t: float) -> Image.Image | None:
    p = Path(path)
    if p.suffix.lower() in IMAGE_EXT:
        try:
            img = Image.open(p)
            img.load()
            return img.convert("RGB")
        except OSError:
            return None
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(p), "-frames:v", "1",
                        "-vf", f"scale='min({MAX_SIDE},iw)':'min({MAX_SIDE},ih)':force_original_aspect_ratio=decrease",
                        "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True, timeout=120,
                       creationflags=0x08000000)
    if r.returncode or not r.stdout:
        return None
    return Image.open(BytesIO(r.stdout)).convert("RGB")


async def _detect(images: list[Image.Image | None]) -> list[list[dict[str, float]] | None]:
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.faceanalysis import FaceDetector
    from winrt.windows.storage.streams import DataWriter

    det = await FaceDetector.create_async()
    out: list[list[dict[str, float]] | None] = []
    for img in images:
        if img is None:
            out.append(None)
            continue
        g = img.convert("L")
        w = DataWriter()
        w.write_bytes(g.tobytes())
        bmp = SoftwareBitmap.create_copy_from_buffer(w.detach_buffer(), BitmapPixelFormat.GRAY8, g.width, g.height)
        found = await det.detect_faces_async(bmp)
        out.append([{"x": f.face_box.x / g.width, "y": f.face_box.y / g.height, "w": f.face_box.width / g.width,
                     "h": f.face_box.height / g.height, "conf": 1.0} for f in found])
    return out


def detect(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from concurrent.futures import ThreadPoolExecutor
    imgs = [_frame(q["path"], float(q.get("t") or 0)) for q in requests]
    with ThreadPoolExecutor(1) as pool:  # own thread: the MCP server's event loop runs in this one
        found = pool.submit(asyncio.run, _detect(imgs)).result()
    rows = []
    for q, img, faces in zip(requests, imgs, found):
        row: dict[str, Any] = {"path": q["path"], "t": q.get("t") or 0}
        if img is None or faces is None:
            row["error"] = "could not read a frame"
        else:
            row.update(w=img.width, h=img.height, faces=faces)
        rows.append(row)
    return rows
