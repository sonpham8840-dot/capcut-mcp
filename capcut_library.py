"""Download CapCut resources the user has not used yet (transitions, filters, effects, animations, stickers).

CapCut caches the API answers of every resource panel it has shown in
Cache/ressdk_db/<profile>/rp.db (table http_cache). Each item there has its id, title, md5 and a signed
download URL. Downloading = fetch the zip, check md5, store it the way CapCut does
(Cache/effect/<id>/<md5>_tmp + unzipped <md5>/ + effect_required_files.tag; stickers under
Cache/artistEffect), then add an entry to the matching templates/*.json catalog so the existing tools
(capcut_add_transition, capcut_add_filter, …) can use it right away.
"""

from __future__ import annotations

import copy
import gzip
import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import urllib.request
import zipfile

import capcut_pool as cpool
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
TEMPLATES = HERE / "templates"
INDEX = TEMPLATES / "online_index.json"
DB_CACHE = HERE / "cache" / "rp_index"
import capcut_paths as cpaths
CACHE = cpaths.CACHE
US = 1_000_000

# CapCut effect_type -> kind (checked against resources already used in drafts, 19/11/2026)
KIND_TYPES = {
    "transition": {19},
    "filter": {12},
    "effect": {7, 47},
    "text_animation": {18},
    "clip_animation": {13},
    "sticker_animation": {35, 54},
    "sticker": {2},
    "text_effect": {1},  # Text > Effects (word art); was mis-filed as sticker before 20/11/2026
    "bubble": {49},      # Text > Bubble (material type text_shape, category "bubble"), 22/11/2026
    "font": {10},        # Fonts (Text > Fonts)
}
CATALOG_FILE = {
    "transition": "transitions", "filter": "filters", "effect": "effects", "text_animation": "text_animations",
    "clip_animation": "clip_animations", "sticker_animation": "sticker_animations", "sticker": "stickers",
    "text_effect": "text_effects", "bubble": "bubbles", "font": "fonts",
}
# Effect categories that need CapCut's cloud AI instead of a local effect file
AI_EFFECT_CATEGORIES = {"AI Photo", "Face swap", "AI painting", "Scene swap", "Hair Salon", "自定义头发"}
ANIM_SUB = {"In": "in", "Out": "out", "Loop": "loop", "Caption ": "caption", "Caption": "caption", "Combo": "group"}


class LibraryError(Exception):
    pass


# ------------------------------------------------------------------ index

def _rp_dbs() -> list[Path]:
    root = CACHE / "ressdk_db"
    return sorted(root.glob("*/rp.db"), key=lambda p: p.stat().st_mtime, reverse=True) if root.is_dir() else []


def _read_cache_rows(db: Path) -> list[tuple[str, str]]:
    """Copy the db (+WAL) to a temp dir so we never touch CapCut's live file."""
    with tempfile.TemporaryDirectory() as tmp:
        for f in db.parent.glob("rp.db*"):
            shutil.copy2(f, Path(tmp) / f.name)
        con = sqlite3.connect(Path(tmp) / "rp.db")
        try:
            return con.execute("select url, response_body from http_cache").fetchall()
        finally:
            con.close()


def _slim(o: dict[str, Any]) -> dict[str, Any]:
    """The fields of a cached resource item the index uses (keeps worker -> parent transfers small)."""
    return {"effect_id": o["effect_id"], "effect_type": o.get("effect_type"), "md5": o["md5"],
            "item_urls": o["item_urls"][:1], "title": o.get("title", ""), "category_ids": o.get("category_ids"),
            "business_info": {"json_str": (o.get("business_info") or {}).get("json_str")},
            "cover_url": {"small": (o.get("cover_url") or {}).get("small")}}


def _index_chunk(job: tuple[str, int, int]) -> tuple[list[tuple[str, dict[str, Any]]], dict[int, str]]:
    """Worker: parse and walk the http_cache rows lo..hi (rowid) of one copied rp.db."""
    db, lo, hi = job
    found: list[tuple[str, dict[str, Any]]] = []
    seen: set[str] = set()
    cats: dict[int, str] = {}

    def walk(o: Any) -> None:
        if isinstance(o, dict):
            if "effect_id" in o and "md5" in o and o.get("item_urls"):
                k = str(o["effect_id"])
                if k not in seen:
                    seen.add(k)
                    found.append((k, _slim(o)))
            for c in o.get("categories") or []:
                if isinstance(c, dict) and "category_id" in c:
                    cats[c["category_id"]] = c.get("category_name", "")
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        for (body,) in con.execute("select response_body from http_cache where rowid between ? and ? order by rowid",
                                   (lo, hi)):
            try:
                walk(json.loads(body))
            except (ValueError, TypeError):
                continue
    finally:
        con.close()
    return found, cats


def _clone(src: Path, dst: Path) -> None:
    """APFS clone (copy-on-write, near instant even for 250 MB); plain copy where cloning is not possible."""
    r = subprocess.run(["/bin/cp", "-c", str(src), str(dst)], capture_output=True)
    if r.returncode != 0:
        shutil.copy2(src, dst)


def _db_key(db: Path) -> list[Any]:
    return [[f.name, f.stat().st_size, f.stat().st_mtime_ns] for f in sorted(db.parent.glob("rp.db*"))
            if not f.name.endswith("-shm")]


def _write_db_cache(path: Path, data: bytes, *, verify: bool = False) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".rp-index-", delete=False) as f:
        tmp = Path(f.name)
    try:
        with gzip.open(tmp, "wb", compresslevel=5) as stream:
            stream.write(data)
        if verify and gzip.decompress(tmp.read_bytes()) != data:
            raise OSError("Compressed index does not match the original.")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _migrate_db_cache(legacy: Path, raw: bytes) -> None:
    path = legacy.with_suffix(".json.gz")
    _write_db_cache(path, raw, verify=True)
    if legacy.read_bytes() == raw:
        legacy.unlink()


def _cached_db(db: Path, key: list[Any]) -> dict[str, Any] | None:
    legacy = DB_CACHE / f"{db.parent.name}.json"
    try:
        with gzip.open(legacy.with_suffix(".json.gz"), "rt", encoding="utf-8") as stream:
            cached = json.load(stream)
        if cached.get("key") == key:
            return cached
    except (OSError, EOFError, ValueError, AttributeError):
        pass
    try:
        raw = legacy.read_bytes()
        cached = json.loads(raw)
        if cached.get("key") == key:
            try:
                _migrate_db_cache(legacy, raw)
            except OSError:
                pass
            return cached
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _scan_db(db: Path, tmp: Path) -> tuple[list[tuple[str, dict[str, Any]]], dict[int, str]]:
    """Items + category names of one rp.db, from a per-db cache while the db files are unchanged."""
    cache = DB_CACHE / f"{db.parent.name}.json.gz"
    key = _db_key(db)
    cached = _cached_db(db, key)
    if cached is not None:
        try:
            return [tuple(x) for x in cached["found"]], {int(k): v for k, v in cached["cats"].items()}
        except (TypeError, ValueError, KeyError):
            pass
    d = tmp / db.parent.name
    d.mkdir()
    for f in db.parent.glob("rp.db*"):  # copy (+WAL): never touch CapCut's live file
        _clone(f, d / f.name)
    con = sqlite3.connect(d / "rp.db")
    try:
        con.execute("pragma wal_checkpoint(TRUNCATE)")  # fold the WAL in so read-only workers see it
        ids = [r[0] for r in con.execute("select rowid from http_cache order by rowid")]
    finally:
        con.close()
    step = max(1, len(ids) // (cpool.WORKERS * 3) + 1)  # ~3 jobs per core: rows differ a lot in size
    jobs = [(str(d / "rp.db"), ids[k], ids[min(k + step, len(ids)) - 1]) for k in range(0, len(ids), step)]
    found: list[tuple[str, dict[str, Any]]] = []
    seen: set[str] = set()
    cats: dict[int, str] = {}
    for f_, c_ in cpool.pmap(_index_chunk, jobs):
        for k, it in f_:
            if k not in seen:
                seen.add(k)
                found.append((k, it))
        cats.update(c_)
    try:
        DB_CACHE.mkdir(parents=True, exist_ok=True)
        raw = json.dumps({"key": key, "found": found, "cats": cats}, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
        _write_db_cache(cache, raw)
    except OSError:
        pass
    return found, cats


def build_index() -> dict[str, Any]:
    items: dict[str, dict[str, Any]] = {}
    cats: dict[int, str] = {}
    with tempfile.TemporaryDirectory() as tmp:
        per_db = [_scan_db(db, Path(tmp)) for db in _rp_dbs()]  # newest db first: its copy of an item wins
    for found, _c in per_db:
        for k, it in found:
            items.setdefault(k, it)
    for _found, c in per_db:  # same order as the old single walk (a later db's category name wins)
        cats.update(c)
    type_kind = {t: k for k, ts in KIND_TYPES.items() for t in ts}
    out = []
    for it in items.values():
        kind = type_kind.get(it.get("effect_type"))
        if not kind:
            continue
        cnames = [cats[c] for c in it.get("category_ids") or [] if c in cats]
        if kind == "effect" and cnames and set(cnames) <= AI_EFFECT_CATEGORIES:
            continue
        subs = sorted({ANIM_SUB[c] for c in cnames if c in ANIM_SUB}) if "animation" in kind else []
        try:
            vip = json.loads((it.get("business_info") or {}).get("json_str") or "{}").get("is_vip", False)
        except ValueError:
            vip = False
        first_cat = next((c for c in it.get("category_ids") or [] if c in cats), "")
        out.append({"kind": kind, "id": str(it["effect_id"]), "title": it.get("title", ""), "md5": it["md5"],
                    "url": it["item_urls"][0], "categories": cnames[:6], "category_id": str(first_cat),
                    "anim_types": subs, "pro": bool(vip),
                    "cover": ((it.get("cover_url") or {}).get("small") or "")})
    idx = {"built": time.strftime("%Y-%m-%d %H:%M"), "items": out}
    INDEX.write_text(json.dumps(idx, ensure_ascii=False), encoding="utf-8")
    return idx


_LOADED: dict[str, Any] = {"mt": None, "items": []}


def load_index(refresh: bool = False) -> list[dict[str, Any]]:
    stale = not INDEX.exists() or any(db.stat().st_mtime > INDEX.stat().st_mtime for db in _rp_dbs())
    if refresh or stale:
        build_index()
    mt = INDEX.stat().st_mtime_ns
    if _LOADED["mt"] != mt:  # parse the 8 MB index once per change, not once per call
        _LOADED.update(mt=mt, items=json.loads(INDEX.read_text(encoding="utf-8"))["items"])
    return _LOADED["items"]


def _base_dir(kind: str) -> Path:
    return CACHE / ("artistEffect" if kind == "sticker" else "effect")


def is_downloaded(item: dict[str, Any]) -> bool:
    return (_base_dir(item["kind"]) / item["id"] / item["md5"]).is_dir()


def search(kind: str | None, query: str, category: str, anim_type: str | None, only_new: bool, limit: int,
           offset: int, refresh: bool) -> dict[str, Any]:
    if kind and kind not in KIND_TYPES:
        raise LibraryError(f"kind must be one of {', '.join(KIND_TYPES)}.")
    rows = load_index(refresh)
    terms = [t.strip() for t in re.split(r"[,|]", query.lower()) if t.strip()]
    cq = category.strip().lower()
    res = []
    for it in rows:
        if kind and it["kind"] != kind:
            continue
        score = 0
        if terms:  # any term, in the title (2 points) or a category (1 point); best matches first
            title, cats = it["title"].lower(), " ".join(it["categories"]).lower()
            score = sum(2 if t in title else (1 if t in cats else 0) for t in terms)
            if not score:
                continue
        if cq and not any(cq in c.lower() for c in it["categories"]):
            continue
        if anim_type and anim_type not in it["anim_types"]:
            continue
        dl = is_downloaded(it)
        if only_new and dl:
            continue
        res.append({"id": it["id"], "kind": it["kind"], "title": it["title"], "categories": it["categories"],
                    **({"anim_types": it["anim_types"]} if it["anim_types"] else {}),
                    "pro": it["pro"], "downloaded": dl, "_score": score})
    res.sort(key=lambda r: -r["_score"])  # stable: CapCut's own order within a score
    for r in res:
        r.pop("_score")
    page = res[offset: offset + limit]
    return {"total": len(res), "count": len(page), "has_more": offset + len(page) < len(res),
            "next_offset": offset + len(page) if offset + len(page) < len(res) else None, "resources": page}


# ------------------------------------------------------------------ download

def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def _zip_name(info: zipfile.ZipInfo) -> str:
    """Member name as the packer meant it. Without the UTF-8 flag Python decodes names as cp437, which turns
    CapCut's Chinese file names (e.g. 会话37.png) into mojibake the package's script then cannot find."""
    if info.flag_bits & 0x800:
        return info.filename
    try:
        return info.filename.encode("cp437").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return info.filename


def repair_names(root: Path | None = None) -> list[str]:
    """Rename files an older version extracted with cp437-garbled names (only in packages this tool installed,
    marked by effect_required_files.tag)."""
    fixed = []
    for base in ([root] if root else [CACHE / "effect", CACHE / "artistEffect"]):
        for tag in base.glob("*/*/effect_required_files.tag"):
            for f in sorted(tag.parent.rglob("*"), key=lambda p: -len(p.parts)):
                try:
                    good = f.name.encode("cp437").decode("utf-8")
                except (UnicodeEncodeError, UnicodeDecodeError):
                    continue
                if good != f.name and not (f.parent / good).exists():
                    f.rename(f.parent / good)
                    fixed.append(str(f.parent / good))
            txt = tag.read_text(encoding="utf-8")
            try:
                new = txt.encode("cp437").decode("utf-8")
                if new != txt:
                    tag.write_text(new, encoding="utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
    return fixed


def _install(item: dict[str, Any]) -> Path:
    base = _base_dir(item["kind"]) / item["id"]
    dest = base / item["md5"]
    if dest.is_dir():
        return dest
    data = _fetch(item["url"])
    if hashlib.md5(data).hexdigest() != item["md5"]:
        raise LibraryError(f"Download of '{item['title']}' failed the md5 check (link may have expired; "
                           "open that panel in CapCut once so it refreshes its list, then try again).")
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / f"{item['md5']}_tmp"
    tmp.write_bytes(data)
    work = base / f".{item['md5']}_unpack"
    shutil.rmtree(work, ignore_errors=True)
    with zipfile.ZipFile(tmp) as z:
        files = []
        for info in z.infolist():
            name = _zip_name(info)
            if name.startswith("/") or ".." in Path(name).parts:  # refuse path traversal
                raise LibraryError(f"Unsafe path in archive: {name}")
            target = work / name
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            files.append(name)
    (work / "effect_required_files.tag").write_text(",".join("/" + f for f in files), encoding="utf-8")
    work.rename(dest)
    return dest


def _extra(dest: Path) -> dict[str, Any]:
    f = dest / "extra.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except ValueError:
        return {}


def _catalog_entry(item: dict[str, Any], dest: Path, anim_type: str | None) -> list[dict[str, Any]]:
    kind = item["kind"]
    cat_file = TEMPLATES / f"{CATALOG_FILE[kind]}.json"
    existing = json.loads(cat_file.read_text(encoding="utf-8")) if cat_file.exists() else []
    tpl = next((e for e in existing if e.get("type") == anim_type), None) if "animation" in kind else None
    tpl = copy.deepcopy(tpl or (existing[0] if existing else {}))
    if not tpl and kind not in ("text_effect", "bubble", "font"):
        raise LibraryError(f"No {kind} template yet; use one {kind} in CapCut once, then retry.")
    ex = _extra(dest)
    rid, name, path = item["id"], item["title"], str(dest)
    cat_name = item["categories"][0] if item["categories"] else ""
    entries = []
    if kind == "transition":
        tr = ex.get("transition") or {}
        tpl.update(effect_id=rid, resource_id=rid, third_resource_id=rid, name=name, path=path, request_id="",
                   category_id=item["category_id"], category_name=cat_name,
                   duration=int(round(float(tr.get("defaultDura", 0.5)) * US)),
                   is_overlap=bool(tr.get("isOverlap", tpl.get("is_overlap", True))))
        entries.append(tpl)
    elif kind in ("filter", "effect"):
        params = ((ex.get("setting") or {}).get("effect_adjust_params")) or []
        tpl.update(effect_id=rid, resource_id=rid, third_resource_id=rid if kind == "filter" else tpl.get("third_resource_id", ""),
                   name=name, path=path, request_id="", value=1.0, category_id=item["category_id"],
                   category_name=cat_name,
                   adjust_params=[{"name": p["effect_key"], "value": p.get("default", 0.5),
                                   "default_value": p.get("default", 0.5)} for p in params if "effect_key" in p])
        if kind == "effect":
            tpl.update(enable_mask=True, effect_mask=[], common_keyframes=[], bind_segment_id="")
        entries.append(tpl)
    elif "animation" in kind:
        sec = float(((ex.get("setting") or {}).get("animation_duration")) or 0.5)
        for t in ([anim_type] if anim_type else (item["anim_types"] or ["in"])):
            e = copy.deepcopy(tpl)
            e.update(id=rid if kind != "sticker_animation" else "", type=t, start=0, duration=int(round(sec * US)),
                     path=path, resource_id=rid, third_resource_id=rid if kind != "sticker_animation" else "0",
                     name=name, category_id=item["category_id"], category_name=cat_name, request_id="",
                     anim_adjust_params=None)
            entries.append(e)
    elif kind in ("text_effect", "bubble"):
        tpl = {"resource_id": rid, "name": name, "path": path, "category_id": item["category_id"],
               "category_name": cat_name, "pro": item["pro"]}
        if kind == "bubble":
            tpl["extra"] = ex
        entries.append(tpl)
    elif kind == "font":
        fonts = sorted(
            [p for p in dest.rglob("*") if p.is_file() and p.suffix.lower() in (".ttf", ".otf", ".ttc")],
            key=lambda p: -p.stat().st_size,
        )
        if not fonts:
            raise LibraryError(f"No .ttf/.otf/.ttc font file found inside '{name}'.")
        entries.append({
            "resource_id": rid, "name": name, "path": path, "font_file": str(fonts[0]),
            "category_id": item["category_id"], "category_name": cat_name, "pro": item["pro"],
        })
    elif kind == "sticker":
        tpl.update(path=path, sticker_id=rid, resource_id=rid, name=name, request_id="", unique_id="",
                   icon_url=item["cover"], preview_cover_url=item["cover"], category_id=item["category_id"],
                   category_name=cat_name)
        entries.append(tpl)
    # replace older copies of the same resource (+ animation type), then save
    keys = {(e.get("resource_id") or e.get("effect_id"), e.get("type") if "animation" in kind else None) for e in entries}
    kept = [e for e in existing
            if ((e.get("resource_id") or e.get("effect_id")), e.get("type") if "animation" in kind else None) not in keys]
    cat_file.write_text(json.dumps(entries + kept, ensure_ascii=False, indent=1), encoding="utf-8")
    return entries


def download(ids_or_titles: list[str], kind: str | None, anim_type: str | None) -> dict[str, Any]:
    rows = load_index()
    done, errors = [], []
    for want in ids_or_titles:
        w = want.strip().lower()
        cands = [it for it in rows if (it["id"] == want.strip() or it["title"].lower() == w)
                 and (not kind or it["kind"] == kind)]
        if anim_type:
            cands = [it for it in cands if anim_type in it["anim_types"]] or cands
        if not cands:
            errors.append(f"'{want}': not found in CapCut's cached lists (search first; to see more resources "
                          "open that panel in CapCut so it caches the list).")
            continue
        if len({c["kind"] for c in cands}) > 1:
            errors.append(f"'{want}' exists as {', '.join(sorted({c['kind'] for c in cands}))}; pass kind.")
            continue
        it = cands[0]
        try:
            was = is_downloaded(it)
            dest = _install(it)
            ents = _catalog_entry(it, dest, anim_type if "animation" in it["kind"] else None)
            done.append({"id": it["id"], "kind": it["kind"], "title": it["title"],
                         "was_downloaded": was, "pro": it["pro"],
                         **({"anim_types": [e["type"] for e in ents]} if "animation" in it["kind"] else {})})
        except (LibraryError, OSError, zipfile.BadZipFile) as e:
            errors.append(f"'{want}': {e}")
    return {"downloaded": done, "errors": errors}
