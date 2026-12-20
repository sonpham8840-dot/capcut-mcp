"""Object-tracking brush mask for CapCut drafts, using SAM 2.1 (transformers Sam2VideoModel).

Run with a Python that has torch + transformers (the OmniVoice venv):
  python tracker.py --video V --start-us S --end-us E --fps F --width W --height H \
      --out DIR --prompt-json '{...}'

With track_fps (worker jobs only), SAM runs on about that many frames a second and the frames in between are
filled by capcut_maskinterp (moved and scaled along the tracked masks).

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
import select
import subprocess
import sys
from pathlib import Path
from functools import lru_cache
from time import perf_counter

from capcut_maskinterp import fill as fill_masks
from capcut_timing import Timings

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

import numpy as np  # noqa: E402
import torch  # noqa: E402

MODEL = "facebook/sam2.1-hiera-small"
US = 1_000_000


def extract_frames(video: str, start_us: int, end_us: int, fps: float, w: int, h: int) -> np.ndarray:
    dur = (end_us - start_us) / US + 1 / fps
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{start_us / US:.6f}", "-i", video, "-t", f"{dur:.6f}",
           "-vf", f"fps={fps},scale={w}:{h}", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
    # The worker's stdin carries jobs. On Windows a reader thread keeps a read pending on that pipe, and an
    # ffmpeg that inherits it blocks on it forever (seen on a 30 s clip), so ffmpeg gets no stdin at all.
    raw = subprocess.run(cmd, capture_output=True, check=True, stdin=subprocess.DEVNULL).stdout
    n = len(raw) // (w * h * 3)
    return np.frombuffer(raw[: n * w * h * 3], dtype=np.uint8).reshape(n, h, w, 3)


def to_px(x: float, y: float, w: int, h: int) -> list[float]:
    return [(x + 1) / 2 * (w - 1), (1 - y) / 2 * (h - 1)]


@lru_cache(maxsize=1)
def _load_model():
    from transformers import Sam2VideoModel, Sam2VideoProcessor

    device = ("cuda" if torch.cuda.is_available() else
              "mps" if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available() else "cpu")
    dtype = (torch.float16 if (device in ("mps", "cuda") and os.environ.get("CAPCUT_TRACK_FP32") != "1")
             else torch.float32)
    model = Sam2VideoModel.from_pretrained(MODEL, dtype=dtype).to(device).eval()
    return model, Sam2VideoProcessor.from_pretrained(MODEL), device, dtype


def track(video: str, start_us: int, end_us: int, fps: float, width: int, height: int,
          out: str | None, prompt: dict, track_fps: float | None = None) -> dict:
    """Masks for every frame at `fps`. With track_fps below fps, SAM runs only on every round(fps / track_fps)-th
    frame (counted from the prompt frame) and the rest are interpolated."""
    timer = Timings()
    w, h = width, height
    step = US / fps
    pts_list = []
    k = 0
    while start_us + round(k * step) <= end_us:
        pts_list.append(start_us + round(k * step))
        k += 1
    frames = extract_frames(video, start_us, end_us, fps, w, h)
    if len(frames) == 0:
        raise ValueError("ffmpeg returned no frames for that range")
    if len(frames) < len(pts_list):  # pad with the last frame
        frames = np.concatenate([frames, np.repeat(frames[-1:], len(pts_list) - len(frames), axis=0)])
    frames = frames[: len(pts_list)]

    timer.lap("decode_s")
    model, proc, device, dtype = _load_model()
    timer.lap("model_ready_s")
    f0 = min(len(frames) - 1, max(0, round(float(prompt.get("frame_s", 0.0)) * fps)))
    every = max(1, round(fps / track_fps)) if track_fps else 1
    keys = sorted(set(range(f0, -1, -every)) | set(range(f0, len(frames), every)))
    # keep frames and tracking state in RAM; only the network runs on the GPU (16 GB shared memory)
    session = proc.init_video_session(video=[frames[i] for i in keys], inference_device=device,
                                      inference_state_device="cpu", processing_device="cpu",
                                      video_storage_device="cpu", dtype=dtype)
    k0 = keys.index(f0)
    kw: dict = {"inference_session": session, "frame_idx": k0, "obj_ids": 1}
    if prompt.get("mask_image"):
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", prompt["mask_image"], "-vf",
                            f"scale={w}:{h},format=gray", "-frames:v", "1", "-f", "rawvideo", "-"],
                           capture_output=True, check=True, stdin=subprocess.DEVNULL)
        m = np.frombuffer(r.stdout, dtype=np.uint8).reshape(h, w) > 127
        if not m.any():
            raise ValueError("mask_image is all black")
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
            raise ValueError("prompt needs points, box or mask_image")
    proc.add_inputs_to_inference_session(**kw)

    timer.lap("prepare_s")
    masks: dict[int, np.ndarray] = {}
    with torch.inference_mode():
        for reverse in (False, True):
            if reverse and k0 == 0:
                continue
            for prediction in model.propagate_in_video_iterator(session, start_frame_idx=k0, reverse=reverse):
                m = proc.post_process_masks([prediction.pred_masks], original_sizes=[[h, w]], binarize=True)[0]
                masks[keys[prediction.frame_idx]] = m[0, 0].float().cpu().numpy().astype(np.uint8) * 255

    timer.lap("inference_s")
    if every > 1 and masks:
        filled = fill_masks({i: m > 127 for i, m in masks.items()}, len(frames))
        masks = {i: m.astype(np.uint8) * 255 for i, m in filled.items()}
    timer.lap("interpolate_s")
    outdir = Path(out) if out is not None else None
    mask_write_s = 0.0
    empty_mask = np.zeros((h, w), np.uint8)
    if outdir is not None:
        started = perf_counter()
        outdir.mkdir(parents=True, exist_ok=True)
        mask_write_s += perf_counter() - started
    data, empty = [], 0
    for i, pts in enumerate(pts_list):
        m = masks.get(i, empty_mask)
        if outdir is not None:
            started = perf_counter()
            (outdir / str(pts)).write_bytes(m.tobytes())
            mask_write_s += perf_counter() - started
        ys, xs = np.nonzero(m)
        if len(xs):
            box = {"top": ys.min() / h, "bottom": (ys.max() + 1) / h, "left": xs.min() / w, "right": (xs.max() + 1) / w}
        else:
            empty += 1
            box = {"top": 0.0, "bottom": 0.0, "left": 0.0, "right": 0.0}
        data.append({**box, "contourInfo": [], "height": h, "path": str(pts), "pts": pts, "width": w})
    if outdir is not None:
        started = perf_counter()
        (outdir / "interactiveFrame").write_bytes(masks.get(f0, empty_mask).tobytes())
        mask_write_s += perf_counter() - started
    timer.lap("boxes_and_output_s")
    return {"frames": len(pts_list), "tracked_frames": len(keys), "empty_frames": empty, "prompt_frame": f0,
            "device": device,
            "data": data, "timings": {**timer.report(), "mask_write_s": round(mask_write_s, 4)}}


def _jobs(idle_s: float):
    """Lines from stdin until it closes or nothing comes for idle_s (select on macOS; a reader thread on
    Windows, where select() does not take pipes)."""
    if os.name != "nt":
        while select.select([sys.stdin], [], [], idle_s)[0]:
            line = sys.stdin.readline()
            if not line:
                return
            yield line
        return
    import queue
    import threading
    q: queue.Queue = queue.Queue()

    def read() -> None:
        for ln in sys.stdin:
            q.put(ln)
        q.put(None)

    threading.Thread(target=read, daemon=True).start()
    while True:
        try:
            line = q.get(timeout=idle_s)
        except queue.Empty:
            return
        if line is None:
            return
        yield line


def worker(idle_s: float) -> None:
    # Reserve stdout for one JSON reply per job, independently of model/library logging.
    from contextlib import redirect_stdout

    reply = sys.stdout
    for line in _jobs(idle_s):
        with redirect_stdout(sys.stderr):
            try:
                result = {"result": track(**json.loads(line))}
            except subprocess.CalledProcessError as exc:
                stderr = exc.stderr or b""
                result = {"error": stderr.decode(errors="replace").strip()[-600:] or str(exc)}
            except Exception as exc:
                result = {"error": f"{type(exc).__name__}: {exc}"}
        print(json.dumps(result), file=reply, flush=True)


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
    print(json.dumps(track(a.video, a.start_us, a.end_us, a.fps, a.width, a.height, a.out,
                           json.loads(a.prompt_json))))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        worker(float(sys.argv[2]))
    else:
        main()
