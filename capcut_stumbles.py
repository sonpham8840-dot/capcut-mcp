"""Word timings and stumble finding for voice / presenter clips.

Whisper over a whole file smooths over a restart ("Thao tác… Thao tác đơn giản" came out once, with one
syllable stretched to 1.5 s). So stumbles are found in two passes:
1. scan the cached whole-file words for repeats, fillers, stretched syllables, unsure words and long pauses;
2. re-transcribe a short window around every suspect (the model then hears the restart) and look for the
   repeat there. Cut points are moved to the quietest 20 ms inside the pause before each attempt, so the
   splice lands in silence.
"""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np

import capcut_takes as ctake

SR = 16000
FILLER_PLAIN = {"a", "o", "u", "um", "uh", "hm", "hmm", "um", "uhm", "ah", "eh", "ơ", "ờ", "ừ", "ừm", "ưm"}
# common Vietnamese reduplications that are not stumbles when one word repeats once
REDUP = {"tu", "dan", "luon", "cang", "hay", "vua", "thuong", "nhanh", "cham", "lan", "nhe", "deu", "ngay",
         "rat", "that", "moi", "di", "nhieu", "it", "xa", "gan", "to", "nho", "cao", "thap", "nguoi", "cung"}
STRETCH_S = 0.7      # one syllable held longer than this is suspicious (a restart Whisper merged)
LOW_P = 0.4          # word probability below this
PAUSE_S = 0.8        # pause inside speech longer than this


# ------------------------------------------------------------------ audio helpers

def _pcm(path: str, start: float, dur: float) -> np.ndarray:
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, start):.3f}", "-t", f"{dur:.3f}", "-i", path,
                        "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"], capture_output=True, check=True)
    return np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def _quietest(path: str, lo: float, hi: float) -> float:
    """Time (s) of the quietest 20 ms frame between lo and hi in the source."""
    if hi - lo < 0.04:
        return round((lo + hi) / 2, 3)
    y = _pcm(path, lo, hi - lo)
    h = int(SR * 0.02)
    n = len(y) // h
    if n < 2:
        return round((lo + hi) / 2, 3)
    rms = np.sqrt((y[:n * h].reshape(n, h) ** 2).mean(axis=1) + 1e-12)
    # prefer the middle of the quietest stretch: smooth over 3 frames
    k = np.convolve(rms, np.ones(3) / 3, mode="same")
    i = int(np.argmin(k))
    return round(lo + (i + 0.5) * h / SR, 3)


def _inner_pause(path: str, w: dict[str, Any]) -> tuple[float, float] | None:
    """A silence of 150 ms or more inside a stretched word, with speech after it."""
    y = _pcm(path, w["s"], w["e"] - w["s"])
    h = int(SR * 0.02)
    n = len(y) // h
    if n < 10:
        return None
    db = 20 * np.log10(np.sqrt((y[:n * h].reshape(n, h) ** 2).mean(axis=1)) + 1e-9)
    loud = np.percentile(db, 90)
    quiet = db < loud - 25
    run, best = 0, None
    for k in range(n):
        run = run + 1 if quiet[k] else 0
        if run >= 8 and (~quiet[k + 1:]).sum() >= 5:
            best = (w["s"] + (k - run + 1) * 0.02, w["s"] + (k + 1) * 0.02)
    return best


def _window_words(path: str, a: float, b: float, repo: str, lang: str) -> list[dict[str, Any]]:
    """Re-transcribe source [a, b] on its own; words come back in source time."""
    import capcut_whisper as cwh
    work = Path(tempfile.mkdtemp(prefix="capcut-stumble-"))
    wav, out = work / "w.wav", work / "w.json"
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", path,
                        "-vn", "-ac", "1", "-ar", str(SR), str(wav)], check=True, capture_output=True)
        res = cwh.transcribe(wav, out, repo, lang, "words", {"condition_on_previous_text": False})
    finally:
        for f in (wav, out):
            f.unlink(missing_ok=True)
        work.rmdir()
    return [{**w, "s": round(w["s"] + a, 3), "e": round(w["e"] + a, 3)} for w in res.get("words", [])]


# ------------------------------------------------------------------ detection on a word list

def _repeats(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    toks = [ctake.plain(w["w"]) for w in words]
    found, used = [], set()
    for n in (4, 3, 2, 1):
        for i in range(len(words) - n):
            if any(x in used for x in range(i, i + n)):
                continue
            if any(not t for t in toks[i:i + n]):
                continue
            for j in range(i + n, min(len(words) - n + 1, i + n + 4)):
                if toks[i:i + n] != toks[j:j + n]:
                    continue
                if words[j]["s"] - words[i]["s"] > 6:
                    break
                if n == 1 and (j != i + 1 or toks[i] in REDUP or len(toks[i]) < 2):
                    break
                found.append({"kind": "repeat", "i": i, "j": j, "n": n,
                              "confidence": "high" if n >= 2 else "medium"})
                used.update(range(i, j))
                break
    return found


def _fillers(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for i, w in enumerate(words):
        if ctake.plain(w["w"]) not in FILLER_PLAIN and w["w"].strip(" ,.").lower() not in FILLER_PLAIN:
            continue
        gap_b = w["s"] - words[i - 1]["e"] if i else 1.0
        gap_a = words[i + 1]["s"] - w["e"] if i + 1 < len(words) else 1.0
        if max(gap_b, gap_a) >= 0.2 or w["e"] - w["s"] >= 0.35:
            out.append({"kind": "filler", "i": i, "j": i + 1, "n": 1, "confidence": "medium"})
    return out


def _suspects(words: list[dict[str, Any]]) -> list[tuple[int, str]]:
    out = []
    for i, w in enumerate(words):
        if w["e"] - w["s"] > STRETCH_S and len(ctake.plain(w["w"])) <= 6:
            out.append((i, f"syllable held {w['e'] - w['s']:.2f}s"))
        elif w.get("p", 1.0) < LOW_P:
            out.append((i, f"unsure word (p={w.get('p'):.2f})"))
        elif i and w["s"] - words[i - 1]["e"] > PAUSE_S and not words[i - 1]["w"].rstrip().endswith((".", "!", "?", ",")):
            out.append((i, f"pause {w['s'] - words[i - 1]['e']:.2f}s"))
    return out


def _levels(path: str, lo: float, hi: float) -> tuple[np.ndarray, float]:
    y = _pcm(path, lo, hi - lo)
    h = int(SR * 0.02)
    n = len(y) // h
    db = 20 * np.log10(np.sqrt((y[:n * h].reshape(n, h) ** 2).mean(axis=1)) + 1e-9) if n else np.zeros(0)
    return db, lo


def _onset(path: str, lo: float, hi: float) -> float | None:
    """Start of the last word onset (silence of 60 ms or more, then speech) between lo and hi."""
    db, t0 = _levels(path, lo - 0.6, hi)
    if len(db) < 6:
        return None
    ref = np.percentile(db, 95)
    quiet = db < ref - 22
    best, run = None, 0
    for k in range(len(db)):
        if quiet[k]:
            run += 1
        else:
            if run >= 3 and t0 + k * 0.02 >= lo - 0.05:
                best = t0 + k * 0.02
            run = 0
    return best


def _offset(path: str, lo: float, hi: float) -> float | None:
    """End of speech (speech, then 60 ms or more of silence) between lo and hi: the first such point."""
    db, t0 = _levels(path, lo, hi + 0.4)
    if len(db) < 6:
        return None
    ref = np.percentile(np.concatenate([db, _levels(path, max(0.0, lo - 1.0), lo)[0]]), 95)
    quiet = db < ref - 22
    for k in range(1, len(db) - 3):
        if not quiet[k - 1] and quiet[k:k + 3].all() and t0 + k * 0.02 <= hi + 0.1:
            return t0 + k * 0.02
    return None


def _cut_for(path: str, words: list[dict[str, Any]], hit: dict[str, Any], lo: float, hi: float) -> list[float]:
    """Source range to remove for a hit: from just before the first attempt to just before the kept one, so the
    natural pause before the first attempt stays and the pause before the restart goes."""
    i, j = hit["i"], hit["j"]
    prev_e = words[i - 1]["e"] if i else max(lo, words[i]["s"] - 0.4)
    on_a = _onset(path, max(lo, prev_e - 0.05), min(words[i]["e"], words[i]["s"] + 0.3))
    a = (on_a - 0.04) if on_a else _quietest(path, max(lo, prev_e - 0.05), words[i]["s"] + 0.03)
    if j < len(words):
        on_b = _onset(path, max(words[j - 1]["e"] - 0.05, words[j]["s"] - 0.8), min(hi, words[j]["s"] + 0.2))
        # no clean silence (room / car noise): the re-listened word start is the best estimate of the restart
        b = (on_b - 0.04) if on_b else words[j]["s"] - 0.03
    else:
        off = _offset(path, words[j - 1]["e"] - 0.2, min(hi, words[j - 1]["e"] + 0.3))
        b = (off + 0.04) if off else min(hi, words[j - 1]["e"] + 0.05)
    return [round(a, 3), round(max(b, a + 0.04), 3)]


def scan(path: str, words: list[dict[str, Any]], lo: float, hi: float, repo: str, lang: str,
         deep: bool = True) -> list[dict[str, Any]]:
    """Stumbles in source range [lo, hi] of one file. Returns hits with source cut ranges."""
    ws = [w for w in words if lo - 0.05 <= w["s"] and w["e"] <= hi + 0.05]
    hits = []
    for h in _repeats(ws) + _fillers(ws):
        cut = _cut_for(path, ws, h, lo, hi)
        hits.append({"kind": h["kind"], "confidence": h["confidence"],
                     "said": " ".join(w["w"] for w in ws[h["i"]:min(len(ws), h["j"] + h["n"] + 2)]),
                     "removed_words": " ".join(w["w"] for w in ws[h["i"]:h["j"]]), "source_cut_s": cut})
    covered = [(h["source_cut_s"][0] - 0.3, h["source_cut_s"][1] + 0.3) for h in hits]
    sus = [(i, why) for i, why in _suspects(ws) if not any(a <= ws[i]["s"] <= b for a, b in covered)]
    for i, why in sus[:12]:
        w = ws[i]
        found = False
        if deep:
            # the model hears a restart only in some windows: slide the start back until one shows the repeat
            for back in ((1.0, 2.0, 3.0) if not why.startswith("pause") else (2.0,)):
                wa, wb = max(lo, w["s"] - back), min(hi, w["e"] + 0.5)
                try:
                    ww = _window_words(path, wa, wb, repo, lang)
                except Exception:  # noqa: BLE001 - a failed re-check only loses this suspect's detail
                    break
                rr = [h for h in _repeats(ww) + _fillers(ww)
                      if ww[h["i"]]["s"] <= w["e"] and ww[min(h["j"], len(ww) - 1)]["s"] >= w["s"] - 0.6]
                if rr:
                    h = rr[0]
                    cut = _cut_for(path, ww, h, wa, wb)
                    hits.append({"kind": h["kind"], "confidence": h["confidence"], "found_by": "re-listen",
                                 "said": " ".join(x["w"] for x in ww[h["i"]:min(len(ww), h["j"] + h["n"] + 2)]),
                                 "removed_words": " ".join(x["w"] for x in ww[h["i"]:h["j"]]),
                                 "source_cut_s": cut, "why": why})
                    found = True
                    break
        if not found:
            gap = _inner_pause(path, w) if w["e"] - w["s"] > STRETCH_S else None
            hits.append({"kind": "hesitation", "confidence": "medium" if gap else "low", "why": why
                         + (f"; silence {gap[0]:.2f}-{gap[1]:.2f}s inside it, then speech again (likely a restart)"
                            if gap else ""),
                         "said": " ".join(x["w"] for x in ws[max(0, i - 3):i + 4]),
                         "at_source_s": [round(w["s"], 3), round(w["e"], 3)]})
    hits.sort(key=lambda h: (h.get("source_cut_s") or h.get("at_source_s"))[0])
    return hits
