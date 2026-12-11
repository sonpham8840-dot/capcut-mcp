"""Find takes: transcribe a folder of source clips once (cached, on this Mac), then match each line of a script
against what was actually said, to pick the best take of each line with cut points on word boundaries.
Also finds when a word / phrase is spoken on a draft's timeline (to time on-screen text to the voice).

The presenter rarely reads the script word for word, so matching is fuzzy: accents removed, character-level
similarity of the best word window (difflib), seeded by word overlap.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import capcut_captions as ccap
import capcut_writer as cw

CACHE = Path(__file__).resolve().parent / "cache" / "transcripts"
MEDIA_EXT = {".mp4", ".mov", ".m4v", ".mxf", ".mkv", ".avi", ".wav", ".mp3", ".m4a", ".aac", ".flac"}
FILLERS = {"a", "a", "o", "u", "um", "uh", "hm", "hmm", "o", "ơ", "ờ", "à", "ừ", "ừm", "ừ", "ạ"}
US = cw.US



class TakeError(cw.WriteError):
    pass


# ------------------------------------------------------------------ text helpers

def plain(t: str) -> str:
    """lower case, no accents, đ -> d, only letters / digits / spaces."""
    t = unicodedata.normalize("NFD", t.lower().replace("đ", "d").replace("Đ", "d"))
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return " ".join(re.findall(r"\w+", t))


def tokens(t: str) -> list[str]:
    return plain(t).split()


def split_script(script: str | list[str]) -> list[str]:
    """A list is used as given (one line each). A string is split into sentences (newlines, . ! ? …)."""
    if isinstance(script, list):
        return [s.strip() for s in script if s and s.strip()]
    parts = re.split(r"(?<=[.!?…])\s+|\n+", script)
    return [p.strip(" -–•\t") for p in parts if len(tokens(p)) >= 2]


# ------------------------------------------------------------------ transcripts (cached)

def _key(path: Path, model: str, lang: str) -> str:
    st = path.stat()
    raw = f"{path.resolve()}|{st.st_size}|{int(st.st_mtime)}|{model}|{lang}"
    return hashlib.sha1(raw.encode()).hexdigest()[:20]


def _has_audio(path: Path) -> bool:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return bool(r.stdout.strip())


def media_files(folder: str, recursive: bool) -> list[Path]:
    p = Path(folder).expanduser()
    if p.is_file():
        return [p]
    if not p.is_dir():
        raise TakeError(f"Folder not found: {folder}")
    it = p.rglob("*") if recursive else p.iterdir()
    return sorted(f for f in it if f.is_file() and f.suffix.lower() in MEDIA_EXT and not f.name.startswith("."))


# Whisper's stock phrases on clips with no speech (seen on this Mac's B-roll: "Cảm ơn các bạn đã theo dõi",
# "Hãy subscribe cho kênh Ghiền Mì Gõ ...").
HALLUCINATIONS = ["cam on cac ban da theo doi", "hay subscribe cho kenh ghien mi go", "de khong bo lo nhung video hap dan",
                  "hay dang ky kenh", "thanks for watching", "subtitles by", "ghien mi go"]


def clean(tr: dict[str, Any]) -> dict[str, Any]:
    """Drop Whisper's no-speech hallucinations; a transcript made only of them becomes 'no speech'."""
    words = tr.get("words") or []
    if not words:
        return tr
    pt = plain(tr.get("text") or "")
    hit = [h for h in HALLUCINATIONS if h in pt]
    if not hit:
        return tr
    rest = pt
    for h in hit:
        rest = rest.replace(h, " ")
    if len(rest.split()) <= 2:
        return {**tr, "words": [], "text": "", "no_speech": True, "whisper_said": tr.get("text")}
    # remove the hallucinated run of words, keep real speech
    keep, i = [], 0
    toks = [plain(w["w"]) for w in words]
    while i < len(words):
        cut = 0
        for h in hit:
            ht = h.split()
            if toks[i:i + len(ht)] == ht:
                cut = len(ht)
                break
        if cut:
            i += cut
        else:
            keep.append(words[i])
            i += 1
    return {**tr, "words": keep, "text": " ".join(w["w"] for w in keep)}


def cached(path: Path, model: str, lang: str) -> dict[str, Any] | None:
    f = CACHE / f"{_key(path, model, lang)}.json"
    if f.exists():
        try:
            return clean(json.loads(f.read_text(encoding="utf-8")))
        except ValueError:
            return None
    return None


def transcribe(files: list[Path], model: str, lang: str, budget_s: float) -> dict[str, Any]:
    """Transcribe the files that are not cached yet (whole file, word timestamps), within a time budget.
    Returns {path: transcript or None} plus counts; call again to continue after the budget."""
    repo = ccap.MODELS.get(model, model)
    CACHE.mkdir(parents=True, exist_ok=True)
    out: dict[str, Any] = {}
    todo = []
    for f in files:
        c = cached(f, repo, lang)
        if c is not None:
            out[str(f)] = c
        elif _has_audio(f):
            todo.append(f)
        else:
            out[str(f)] = {"words": [], "text": "", "no_audio": True}
    import capcut_whisper as cwh

    t0 = time.time()
    done_now, left = 0, []
    work = Path(tempfile.mkdtemp(prefix="capcut-takes-"))

    def cut(f: Path) -> Path:
        wav = work / f"{_key(f, repo, lang)}.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(f), "-vn", "-ac", "1", "-ar", "16000", str(wav)],
                       check=True, capture_output=True)
        return wav

    # audio for the next files is cut on the CPU while Whisper works on the GPU; the model loads once
    ex = ThreadPoolExecutor(max_workers=4)
    futs = [ex.submit(cut, f) for f in todo]
    try:
        for i, f in enumerate(todo):
            if time.time() - t0 > budget_s:
                left = todo[i:]
                break
            wav = futs[i].result()
            try:
                cwh.transcribe(wav, CACHE / f"{_key(f, repo, lang)}.json", repo, lang, "words",
                               {"condition_on_previous_text": False})
            except cwh.WhisperError as e:
                raise TakeError(f"Whisper failed on {f.name}: {e}") from None
            finally:
                wav.unlink(missing_ok=True)
            out[str(f)] = cached(f, repo, lang)
            done_now += 1
    finally:
        for fu in futs:
            fu.cancel()
        ex.shutdown(wait=True)
        shutil.rmtree(work, ignore_errors=True)
    return {"transcripts": out, "transcribed_now": done_now, "remaining": [str(x) for x in left],
            "seconds": round(time.time() - t0, 1), "model": repo}


# ------------------------------------------------------------------ matching

def _score(line_plain: str, words: list[dict[str, Any]], i: int, j: int) -> float:
    cand = " ".join(plain(w["w"]) for w in words[i:j])
    return difflib.SequenceMatcher(None, line_plain, cand, autojunk=False).ratio()


def _best_windows(line: str, words: list[dict[str, Any]], min_score: float) -> list[dict[str, Any]]:
    lt = tokens(line)
    n = len(lt)
    if not n or not words:
        return []
    lp = " ".join(lt)
    want = Counter(lt)
    wt = [plain(w["w"]) for w in words]
    N = len(wt)
    # seed: windows of length n with the most shared words
    seeds = []
    for i in range(max(1, N - max(1, n // 2) + 1)):
        win = Counter(" ".join(wt[i:i + n]).split())
        ov = sum(min(c, win[k]) for k, c in want.items())
        if ov >= max(1, 0.35 * n):
            seeds.append((ov, i))
    if not seeds and n <= 6:  # short phrase written differently ("Limo Green" / "Limogreen"): try every place
        seeds = [(0, i) for i in range(min(N, 3000))]
    seeds.sort(reverse=True)
    found: list[dict[str, Any]] = []
    taken: list[tuple[int, int]] = []
    for _, i0 in (seeds[:40] if seeds and seeds[0][0] > 0 else seeds):
        if any(a <= i0 < b for a, b in taken):
            continue
        best = (0.0, i0, i0 + n)
        for i in range(max(0, i0 - 3), min(N, i0 + 4)):
            for L in range(max(1, int(n * 0.6)), int(n * 1.5) + 2):
                j = min(N, i + L)
                if any(not (j <= a or i >= b) for a, b in taken):
                    continue
                sc = _score(lp, words, i, j)
                if sc > best[0]:
                    best = (sc, i, j)
        sc, i, j = best
        if sc < min_score:
            continue
        # trim filler / stray words at both ends if that does not lower the score
        while j - i > 1 and _score(lp, words, i + 1, j) >= sc:
            i += 1
            sc = _score(lp, words, i, j)
        while j - i > 1 and _score(lp, words, i, j - 1) >= sc:
            j -= 1
            sc = _score(lp, words, i, j)
        taken.append((i, j))
        found.append({"i": i, "j": j, "score": round(sc, 3)})
    return found


def _describe(words: list[dict[str, Any]], i: int, j: int, file_dur: float | None) -> dict[str, Any]:
    seg = words[i:j]
    toks = [plain(w["w"]) for w in seg]
    repeats = sum(1 for a, b in zip(toks, toks[1:]) if a and a == b)
    fillers = sum(1 for t in toks if t in FILLERS)
    gaps = [round(b["s"] - a["e"], 2) for a, b in zip(seg, seg[1:]) if b["s"] - a["e"] > 0.7]
    before = words[i - 1]["e"] if i > 0 else None
    after = words[j]["s"] if j < len(words) else None
    s, e = seg[0]["s"], seg[-1]["e"]
    # cut points: a little air around the words, never into the neighbouring word
    cut_in = max(0.0, s - 0.12 if before is None else max(before + 0.02, s - 0.12))
    cut_out = e + 0.15 if after is None else min(after - 0.02, e + 0.15)
    if file_dur:
        cut_out = min(cut_out, file_dur)
    low = [w["w"] for w in seg if w.get("p", 1) < 0.4]
    notes = []
    if repeats:
        notes.append(f"{repeats} repeated word(s)")
    if fillers:
        notes.append(f"{fillers} filler(s)")
    if gaps:
        notes.append(f"pause(s) {gaps} s inside")
    if before is not None and s - before < 0.15:
        notes.append("starts right after another word (tight cut in)")
    if after is not None and after - e < 0.15:
        notes.append("next word follows at once (tight cut out)")
    return {"start_s": round(cut_in, 2), "end_s": round(cut_out, 2), "duration_s": round(cut_out - cut_in, 2),
            "words_start_s": s, "words_end_s": e, "said": " ".join(w["w"] for w in seg),
            "unclear_words": low[:6], "notes": notes,
            "fluency": round(max(0.0, 1 - 0.15 * repeats - 0.1 * fillers - 0.1 * len(gaps)), 2)}


def find_takes(lines: list[str], transcripts: dict[str, dict[str, Any]], min_score: float, top: int) -> dict[str, Any]:
    durs = {}
    out_lines = []
    used_files: Counter = Counter()
    for k, line in enumerate(lines):
        takes = []
        for path, tr in transcripts.items():
            words = (tr or {}).get("words") or []
            if path not in durs:
                durs[path] = words[-1]["e"] if words else None
            for wdw in _best_windows(line, words, min_score):
                d = _describe(words, wdw["i"], wdw["j"], None)
                takes.append({"file": path, "name": Path(path).name, "match": wdw["score"], **d})
        for t in takes:  # rank: how close to the script, then how clean, then later takes (usually the keeper)
            t["rank_score"] = round(t["match"] * 0.75 + t["fluency"] * 0.25, 3)
        takes.sort(key=lambda t: (-t["rank_score"], -int(re.sub(r"\D", "", t["name"]) or 0), -t["start_s"]))
        for t in takes[:top]:
            used_files[t["file"]] += 1
        entry = {"line": k, "script": line, "found": bool(takes),
                 "best": takes[0] if takes else None, "other_takes": takes[1:top]}
        clauses = [c.strip() for c in re.split(r"[,;:–—]|\.\.\.|…", line) if len(tokens(c)) >= 3]
        if (not takes or takes[0]["match"] < 0.75) and len(clauses) >= 2:
            # the presenter often says the idea in other words: match the parts of the line one by one
            parts = []
            for c in clauses:
                ct_ = []
                for path, tr in transcripts.items():
                    words = (tr or {}).get("words") or []
                    for wdw in _best_windows(c, words, max(0.5, min_score)):
                        d = _describe(words, wdw["i"], wdw["j"], None)
                        ct_.append({"file": path, "name": Path(path).name, "match": wdw["score"], **d})
                for t in ct_:
                    t["rank_score"] = round(t["match"] * 0.75 + t["fluency"] * 0.25, 3)
                ct_.sort(key=lambda t: (-t["rank_score"], -int(re.sub(r"\D", "", t["name"]) or 0), -t["start_s"]))
                parts.append({"part": c, "best": ct_[0] if ct_ else None, "other_takes": ct_[1:3]})
                for t in ct_[:2]:
                    used_files[t["file"]] += 1
            entry["parts"] = parts
            entry["found"] = entry["found"] or any(x["best"] for x in parts)
        out_lines.append(entry)
    unused = []
    for path, tr in transcripts.items():
        if used_files[path] or not (tr or {}).get("words"):
            continue
        unused.append({"name": Path(path).name, "said": (tr.get("text") or "")[:120]})
    return {"lines": out_lines, "missing_lines": [l["line"] for l in out_lines if not l["found"]],
            "unmatched_files": unused}


# ------------------------------------------------------------------ words on a draft's timeline

def timeline_clips(d: cw.Draft) -> list[dict[str, Any]]:
    out = []
    mats = {m["id"]: m for k in ("videos", "audios") for m in d.materials.get(k, [])}
    for t in d.tracks:
        if t["type"] not in ("video", "audio"):
            continue
        for s in t["segments"]:
            m = mats.get(s["material_id"])
            if not m or not m.get("path") or m.get("type") == "photo":
                continue
            if float(s.get("volume") if s.get("volume") is not None else 1.0) <= 0:
                continue
            out.append({"segment_id": s["id"], "path": m["path"], "track": d.tracks.index(t),
                        "start": s["target_timerange"]["start"] / US, "dur": s["target_timerange"]["duration"] / US,
                        "src": (s.get("source_timerange") or {}).get("start", 0) / US, "speed": float(s.get("speed") or 1.0)})
    return out


def find_words(phrase: str, clips: list[dict[str, Any]], transcripts: dict[str, Any], min_score: float) -> list[dict[str, Any]]:
    hits = []
    for c in clips:
        tr = transcripts.get(c["path"]) or {}
        words = [w for w in tr.get("words") or [] if c["src"] - 0.05 <= w["s"] and w["e"] <= c["src"] + c["dur"] * c["speed"] + 0.05]
        for wdw in _best_windows(phrase, words, min_score):
            seg = words[wdw["i"]:wdw["j"]]
            tl = lambda x: round(c["start"] + (x - c["src"]) / c["speed"], 3)
            hits.append({"start_s": tl(seg[0]["s"]), "end_s": tl(seg[-1]["e"]), "said": " ".join(w["w"] for w in seg),
                         "match": wdw["score"], "segment_id": c["segment_id"], "track": c["track"],
                         "words": [{"w": w["w"], "start_s": tl(w["s"]), "end_s": tl(w["e"])} for w in seg]})
    hits.sort(key=lambda h: (-h["match"], h["start_s"]))
    return hits
