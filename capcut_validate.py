"""Draft lint: compare a draft's values with what CapCut itself writes, learned from the drafts on this Mac.

Why: CapCut does not reject odd values; some make it quit tens of seconds after the project opens with no
crash report (e.g. a shape shadow_ambiguity of 4.0, a field CapCut always leaves at 0). The profile records,
for every scalar field (by path, ids and free text skipped), the values / range seen in real drafts; a value
far outside that is reported. Structural checks (dangling material refs, overlapping clips, keyframes outside
their clip) run too.

Profile: cache/field_profile.json, built from every readable draft except zz_* tests (about a minute)."""

from __future__ import annotations

import json
import math
import os
import re
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator

HERE = Path(__file__).resolve().parent
PROFILE = HERE / "cache" / "field_profile.json"
ALLOW = HERE / "templates" / "validate_allow.json"
ROOT = Path.home() / "Movies/CapCut/User Data/Projects/com.lveditor.draft"

SKIP_KEY = re.compile(
    r"(^id$|_id$|^ids?$|path|^name$|_name$|^text$|content|^md5|url|^start$|^duration$|time_offset|timestamp|"
    r"_time$|^create_time|^update_time|^version|platform|^resource_id|^effect_id|^category|^source$|^desc|"
    r"^title|^value_list|^words|^recognize|^formula|^cover|^local_|^team_id|^third_resource|^music_id|"
    r"^font_|^request_id|^unique_id|^product|^item_|^panel|^track_render_index$|^render_index$|^lyric)",
    re.I)
MAX_DISTINCT = 40
COLOR = re.compile(r"#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?")


@lru_cache(maxsize=None)
def _skip(key: str) -> bool:  # keys repeat thousands of times per draft; the regex runs once per distinct key
    return SKIP_KEY.search(key) is not None


def _flat(obj: Any, prefix: str, depth: int = 0) -> Iterator[tuple[str, Any]]:
    if depth > 6:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if _skip(k):
                continue
            yield from _flat(v, f"{prefix}.{k}", depth + 1)
    elif isinstance(obj, list):
        if obj and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in obj) and len(obj) <= 16:
            for x in obj:
                yield f"{prefix}[]", x
        else:
            for x in obj[:200]:
                if isinstance(x, (dict, list)):
                    yield from _flat(x, f"{prefix}[]", depth + 1)
    elif isinstance(obj, bool) or isinstance(obj, str):
        yield prefix, obj
    elif isinstance(obj, (int, float)):
        yield prefix, obj


def iter_fields(d: dict[str, Any]) -> Iterator[tuple[str, Any, str]]:
    """(path, value, where) for every checked scalar of a draft_info dict."""
    mats = d.get("materials") or {}
    for kind, items in mats.items():
        if not isinstance(items, list):
            continue
        for m in items:
            if not isinstance(m, dict):
                continue
            sub = m.get("type") or ""
            pre = f"materials.{kind}" + (f"<{sub}>" if kind in ("shapes", "videos", "audios", "effects") else "")
            for p, v in _flat(m, pre):
                yield p, v, f"{kind}:{m.get('id', '')}"
    for t in d.get("tracks") or []:
        for s in t.get("segments") or []:
            for p, v in _flat({k: s[k] for k in s if k != "common_keyframes"}, f"segment.{t.get('type')}"):
                yield p, v, f"segment:{s.get('id', '')}"
            for c in s.get("common_keyframes") or []:
                prop = c.get("property_type", "?")
                for k in c.get("keyframe_list") or []:
                    for v in k.get("values") or []:
                        if isinstance(v, (int, float)) and not isinstance(v, bool):
                            yield f"keyframe.{t.get('type')}.{prop}", v, f"segment:{s.get('id', '')}"


def _draft_fields(path: str) -> tuple[str, list[tuple[str, Any]] | None]:
    f = Path(path)
    try:
        d = json.loads(f.read_bytes())
    except (ValueError, OSError, UnicodeDecodeError):
        return f.parent.name, None
    return f.parent.name, [(p, v) for p, v, _ in iter_fields(d)]


def build_profile(root: Path = ROOT) -> dict[str, Any]:
    num: dict[str, list[float]] = defaultdict(list)
    cat: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    ndraft: dict[str, set[str]] = defaultdict(set)
    used = 0
    files = [str(f) for f in sorted(root.glob("*/draft_info.json")) if not f.parent.name.startswith("zz_")]
    # one draft per task on every core; each worker returns its draft's fields already split by kind
    with ProcessPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
        for name, fields in pool.map(_draft_fields, files, chunksize=8):
            if fields is None:
                continue  # encrypted / broken
            used += 1
            for p, v in fields:
                ndraft[p].add(name)
                if isinstance(v, bool) or isinstance(v, str):
                    c = cat[p]
                    if len(c) <= MAX_DISTINCT or str(v) in c:
                        c[str(v)] += 1
                elif isinstance(v, (int, float)) and math.isfinite(v):
                    num[p].append(float(v))
    prof: dict[str, Any] = {"built": time.strftime("%Y-%m-%d %H:%M"), "drafts": used, "num": {}, "cat": {}}
    for p, vals in num.items():
        vals.sort()
        n = len(vals)
        distinct = sorted(set(vals))
        prof["num"][p] = {"n": n, "drafts": len(ndraft[p]), "min": vals[0], "max": vals[-1],
                          "p01": vals[int(n * 0.01)], "p99": vals[min(n - 1, int(n * 0.99))],
                          "values": distinct if len(distinct) <= 12 else None}
    for p, c in cat.items():
        prof["cat"][p] = {"n": sum(c.values()), "drafts": len(ndraft[p]),
                          "values": dict(c) if len(c) <= MAX_DISTINCT else None}
    PROFILE.parent.mkdir(exist_ok=True)
    PROFILE.write_text(json.dumps(prof, ensure_ascii=False), encoding="utf-8")
    return prof


_CACHE: dict[str, Any] = {}


def load_profile(build: bool = False) -> dict[str, Any] | None:
    if build or not PROFILE.exists():
        if not build:
            return None
        _CACHE["p"] = build_profile()
        return _CACHE["p"]
    mt = PROFILE.stat().st_mtime
    if _CACHE.get("mt") != mt:
        _CACHE["p"] = json.loads(PROFILE.read_text(encoding="utf-8"))
        _CACHE["mt"] = mt
    return _CACHE["p"]


_ALLOW: dict[str, Any] = {"mt": None, "rules": [], "by_path": {}}


def _allow() -> dict[str, Any]:
    """Allow-list rules, compiled once and re-read only when the file changes."""
    try:
        mt = ALLOW.stat().st_mtime_ns
    except OSError:
        mt = 0
    if _ALLOW["mt"] != mt:
        try:
            raw = json.loads(ALLOW.read_text(encoding="utf-8")) if mt else {}
        except (OSError, ValueError):
            raw = {}
        _ALLOW.update(mt=mt, by_path={},
                      rules=[(re.compile(pat), rule) for pat, rule in raw.items() if not pat.startswith("_")])
    return _ALLOW


def _allowed(allow: dict[str, Any], path: str, v: Any) -> bool:
    rules = allow["by_path"].get(path)
    if rules is None:  # which patterns match this path, worked out once per distinct path
        rules = allow["by_path"][path] = [rule for pat, rule in allow["rules"] if pat.fullmatch(path)]
    for rule in rules:
        if rule == "any":
            return True
        if isinstance(rule, dict) and isinstance(v, (int, float)) and not isinstance(v, bool):
            if rule.get("min", -math.inf) <= v <= rule.get("max", math.inf):
                return True
        if isinstance(rule, list) and v in rule:
            return True
    return False


def field_issues(d: dict[str, Any], prof: dict[str, Any]) -> list[dict[str, Any]]:
    allow = _allow()
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for p, v, where in iter_fields(d):
        if _allowed(allow, p, v):
            continue
        issue = None
        if isinstance(v, str) and (COLOR.fullmatch(v) or not v):
            continue  # any colour is fine; empty strings are CapCut's "unset"
        if isinstance(v, bool) or isinstance(v, str):
            st = prof["cat"].get(p)
            if st and st["values"] is not None and st["n"] >= 30 and str(v) not in st["values"]:
                issue = f"'{v}' never seen here (CapCut wrote: {', '.join(list(st['values'])[:6])})"
        elif isinstance(v, (int, float)):
            if not math.isfinite(v):
                issue = f"{v} is not a finite number"
            else:
                st = prof["num"].get(p)
                if st and st["n"] >= 20:
                    if st["values"] is not None and len(st["values"]) <= 3:
                        if not any(abs(v - x) <= 1e-6 + 1e-6 * abs(x) for x in st["values"]):
                            issue = (f"{v:g}; CapCut only ever wrote {', '.join(f'{x:g}' for x in st['values'])} "
                                     f"({st['n']} times)")
                    else:
                        # sizes / positions legitimately vary; only flag values several times beyond anything seen
                        hi = st["max"] + 3 * max(st["max"] - st["min"], abs(st["max"]), 1e-6)
                        lo = st["min"] - 3 * max(st["max"] - st["min"], abs(st["min"]), 1e-6)
                        if v < lo or v > hi or (v < 0 <= st["min"] and v < -1e-6):
                            issue = f"{v:g} is far outside {st['min']:g}..{st['max']:g} seen in {st['drafts']} drafts"
        if issue:
            key = (p, issue.split(";")[0][:40])
            if key not in out:
                out[key] = {"field": p, "where": where, "issue": issue, "count": 1}
            else:
                out[key]["count"] += 1
    return list(out.values())


def structure_issues(d: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    ids = {m["id"] for items in (d.get("materials") or {}).values() if isinstance(items, list)
           for m in items if isinstance(m, dict) and "id" in m}
    for m in (d.get("materials") or {}).get("videos", []) or []:
        if m.get("has_sound_separated") and not (int(m.get("extra_type_option") or 0) & 1):
            out.append({"field": "materials.videos.extra_type_option", "where": f"videos:{m.get('id')}",
                        "issue": "sound marked separated but extra_type_option bit 1 is missing: CapCut keeps "
                                 "playing the video's sound under the separated copy (voice doubled)"})
    seg_ids: set[str] = set()
    for ti, t in enumerate(d.get("tracks") or []):
        segs = sorted(t.get("segments") or [], key=lambda s: s["target_timerange"]["start"])
        prev_end, prev_id = None, None
        for s in segs:
            sid = s.get("id", "")
            if sid in seg_ids:
                out.append({"field": "segment.id", "where": f"segment:{sid}", "issue": "duplicate segment id"})
            seg_ids.add(sid)
            if s.get("material_id") not in ids:
                out.append({"field": "segment.material_id", "where": f"segment:{sid}",
                            "issue": f"material {s.get('material_id')} does not exist (track {ti})"})
            for r in s.get("extra_material_refs") or []:
                if r not in ids:
                    out.append({"field": "segment.extra_material_refs", "where": f"segment:{sid}",
                                "issue": f"ref {r} does not exist (track {ti})"})
            tr = s["target_timerange"]
            if tr["duration"] <= 0:
                out.append({"field": "segment.target_timerange", "where": f"segment:{sid}",
                            "issue": "zero or negative duration"})
            if prev_end is not None and tr["start"] < prev_end - 1000:
                out.append({"field": "segment.target_timerange", "where": f"segment:{sid}",
                            "issue": f"overlaps {prev_id} on track {ti} by {(prev_end - tr['start']) / 1e6:.3f}s"})
            prev_end, prev_id = tr["start"] + tr["duration"], sid
            src = s.get("source_timerange")
            base = int(src["start"]) if src else 0
            speed = float(s.get("speed") or 1.0)
            for c in s.get("common_keyframes") or []:
                for k in c.get("keyframe_list") or []:
                    rel = (int(k["time_offset"]) - base) / speed
                    tol = max(100_000, tr["duration"] * 0.03)  # CapCut itself leaves keyframes up to ~70 ms out
                    if rel < -tol or rel > tr["duration"] + tol:
                        out.append({"field": f"keyframe.{c.get('property_type')}", "where": f"segment:{sid}",
                                    "issue": f"keyframe at {rel / 1e6:.3f}s is outside its clip "
                                             f"(0..{tr['duration'] / 1e6:.3f}s)"})
                        break
    return out


def validate(d: dict[str, Any], build: bool = False) -> dict[str, Any]:
    prof = load_profile(build)
    res: dict[str, Any] = {"structure": structure_issues(d)}
    if prof is None:
        res["fields"] = []
        res["note"] = "No field profile yet; run capcut_validate(refresh_profile=true) once (about a minute)."
    else:
        res["fields"] = field_issues(d, prof)
        res["profile"] = {"built": prof["built"], "drafts": prof["drafts"]}
    res["ok"] = not res["structure"] and not res["fields"]
    return res


def new_issues(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Issues present after an edit but not before (by field + issue text)."""
    def keys(r: dict[str, Any]) -> set[tuple[str, str]]:
        return {(i["field"], i["issue"]) for i in r.get("structure", []) + r.get("fields", [])}
    old = keys(before)
    return [i for i in after.get("structure", []) + after.get("fields", []) if (i["field"], i["issue"]) not in old]
