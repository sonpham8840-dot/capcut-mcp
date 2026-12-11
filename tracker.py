"""Object-tracking brush mask for CapCut drafts, using SAM 2.1 (transformers Sam2VideoModel).

Run with a Python that has torch + transformers (the OmniVoice venv):
  python tracker.py --video V --start-us S --end-us E --fps F --width W --height H \
      --out DIR --prompt-json '{...}'

Prompt JSON (coordinates in clip space: x -1..1 left->right, y -1..1 bottom->top):
  {"frame_s": 0.0, "points": [[x, y], ...], "negative_points": [[x, y]], "box": [x1, y1, x2, y2],
   "mask_image": "/path/to/bw.png"}
Writes one raw 8-bit frame (W*H bytes, 255 = keep) per source frame, named by its pts in microseconds,
and prints a JSON summary with per-frame bounding boxes.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

import numpy as np  # noqa: E402
import torch  # noqa: E402

MODEL = "facebook/sam2.1-hiera-small"
US = 1_000_000


def extract_frames(video: str, start_us: int, end_us: int, fps: float, w: int, h: int) -> np.ndarray:
    dur = (end_us - start_us) / US + 1 / fps
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start_us / US:.6f}", "-i", video, "-t", f"{dur:.6f}",
           "-vf", f"fps={fps},scale={w}:{h}", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    n = len(raw) // (w * h * 3)
    return np.frombuffer(raw[: n * w * h * 3], dtype=np.uint8).reshape(n, h, w, 3)


def to_px(x: float, y: float, w: int, h: int) -> list[float]:
    return [(x + 1) / 2 * (w - 1), (1 - y) / 2 * (h - 1)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--start-us", type=int, required=True)
    ap.add_argument("--end-us", type=int, required=True)
    ap.add_argument("--fps", type=float, required=True)
    ap.add_argument("--width", type=int, required=True)
    ap.add_argument("--height", type=int, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prompt-json", required=True)
    a = ap.parse_args()
    prompt = json.loads(a.prompt_json)
    w, h = a.width, a.height

    step = US / a.fps
    pts_list = []
    k = 0
    while a.start_us + round(k * step) <= a.end_us:
        pts_list.append(a.start_us + round(k * step))
        k += 1
    frames = extract_frames(a.video, a.start_us, a.end_us, a.fps, w, h)
    if len(frames) == 0:
        sys.exit("ffmpeg returned no frames for that range")
    if len(frames) < len(pts_list):  # pad with the last frame
        frames = np.concatenate([frames, np.repeat(frames[-1:], len(pts_list) - len(frames), axis=0)])
    frames = frames[: len(pts_list)]

    from transformers import Sam2VideoModel, Sam2VideoProcessor

    device = "mps" if torch.backends.mps.is_available() else "cpu"
    dtype = torch.float16 if (device == "mps" and os.environ.get("CAPCUT_TRACK_FP32") != "1") else torch.float32
    model = Sam2VideoModel.from_pretrained(MODEL, dtype=dtype).to(device).eval()
    proc = Sam2VideoProcessor.from_pretrained(MODEL)
    # keep frames and tracking state in RAM; only the network runs on the GPU (16 GB shared memory)
    session = proc.init_video_session(video=list(frames), inference_device=device, inference_state_device="cpu",
                                      processing_device="cpu", video_storage_device="cpu", dtype=dtype)

    f0 = min(len(frames) - 1, max(0, round(float(prompt.get("frame_s", 0.0)) * a.fps)))
    kw: dict = {"inference_session": session, "frame_idx": f0, "obj_ids": 1}
    if prompt.get("mask_image"):
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", prompt["mask_image"], "-vf", f"scale={w}:{h},format=gray",
                            "-frames:v", "1", "-f", "rawvideo", "-"], capture_output=True, check=True)
        m = np.frombuffer(r.stdout, dtype=np.uint8).reshape(h, w) > 127
        if not m.any():
            sys.exit("mask_image is all black")
        kw["input_masks"] = m.astype(np.float32)
    else:
        pts, labels = [], []
        for x, y in prompt.get("points") or []:
            pts.append(to_px(x, y, w, h)); labels.append(1)
        for x, y in prompt.get("negative_points") or []:
            pts.append(to_px(x, y, w, h)); labels.append(0)
        if pts:
            kw["input_points"] = [[pts]]
            kw["input_labels"] = [[labels]]
        if prompt.get("box"):
            x1, y1, x2, y2 = prompt["box"]
            p1, p2 = to_px(x1, y1, w, h), to_px(x2, y2, w, h)
            kw["input_boxes"] = [[[min(p1[0], p2[0]), min(p1[1], p2[1]), max(p1[0], p2[0]), max(p1[1], p2[1])]]]
        if "input_points" not in kw and "input_boxes" not in kw:
            sys.exit("prompt needs points, box or mask_image")
    proc.add_inputs_to_inference_session(**kw)

    masks: dict[int, np.ndarray] = {}
    with torch.inference_mode():
        for reverse in (False, True):
            if reverse and f0 == 0:
                continue
            for out in model.propagate_in_video_iterator(session, start_frame_idx=f0, reverse=reverse):
                m = proc.post_process_masks([out.pred_masks], original_sizes=[[h, w]], binarize=True)[0]
                masks[out.frame_idx] = m[0, 0].float().cpu().numpy().astype(np.uint8) * 255

    outdir = Path(a.out)
    outdir.mkdir(parents=True, exist_ok=True)
    data, empty = [], 0
    for i, pts in enumerate(pts_list):
        m = masks.get(i, np.zeros((h, w), np.uint8))
        (outdir / str(pts)).write_bytes(m.tobytes())
        ys, xs = np.nonzero(m)
        if len(xs):
            box = {"top": ys.min() / h, "bottom": (ys.max() + 1) / h, "left": xs.min() / w, "right": (xs.max() + 1) / w}
        else:
            empty += 1
            box = {"top": 0.0, "bottom": 0.0, "left": 0.0, "right": 0.0}
        data.append({**box, "contourInfo": [], "height": h, "path": str(pts), "pts": pts, "width": w})
    (outdir / "interactiveFrame").write_bytes(masks.get(f0, np.zeros((h, w), np.uint8)).tobytes())
    print(json.dumps({"frames": len(pts_list), "empty_frames": empty, "prompt_frame": f0, "device": device,
                      "data": data}))


if __name__ == "__main__":
    main()
