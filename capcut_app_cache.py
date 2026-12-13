"""Retire only verified, disposable CapCut waveform and timeline thumbnail caches."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path

import capcut_lock as lock
from capcut_timelines import _write_json_atomic
import capcut_paths as cpaths

MIN_AGE_S = 30 * 86400
INTERVAL_S = 86400
STATUS = "app_cache_maintenance.json"
GROUPS = ("frameThumbnail", "audioWave")
_HASH = re.compile(r"[0-9a-f]{32}")
_REFERENCES = re.compile(rb"(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])", re.IGNORECASE)
_DIMS = re.compile(r"[1-9][0-9]*x[1-9][0-9]*")
_IMAGE = re.compile(r"[0-9]+\.(jpg|png)")


def status(mcp_cache: Path) -> dict:
    try:
        last = json.loads((mcp_cache / STATUS).read_bytes())
        if not isinstance(last, dict):
            last = {}
    except (OSError, ValueError):
        last = {}
    return {"enabled": os.environ.get("CAPCUT_APP_CACHE_AUTO", "1") != "0", "groups": list(GROUPS),
            "minimum_age_days": 30, "last_run": last or None}


def _closed() -> bool:
    if os.name == "nt":
        import capcut_paths as cpaths
        return not cpaths.capcut_pids()
    # pgrep treats exit 1 as no matching processes. Other errors must block cleanup.
    return subprocess.run(["/usr/bin/pgrep", "-x", "CapCut"], capture_output=True,
                          timeout=5).returncode == 1


def _references(drafts: Path, keys: set[bytes]) -> tuple[set[bytes], int]:
    protected: set[bytes] = set()
    unreadable = 0
    for path in drafts.rglob("*.json"):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            blob = path.read_bytes()
        except FileNotFoundError:
            continue
        if path.name in ("draft_info.json", "draft_content.json", "draft_meta_info.json") and not blob.lstrip().startswith(b"{"):
            unreadable += 1
        for match in _REFERENCES.finditer(blob):
            value = match[0].lower()
            if value in keys:
                protected.add(value)
    return protected, unreadable


def _thumb_files(entry: Path) -> list[Path] | None:
    if entry.is_symlink() or not entry.is_dir() or not _HASH.fullmatch(entry.name):
        return None
    files = []
    for child in entry.iterdir():
        if child.is_symlink():
            return None
        if child.name == "info" and child.is_file():
            with child.open("rb") as stream:
                if not re.match(rb"\[[0-9]+x[0-9]+\]\r?\n", stream.read(48)):
                    return None
            files.append(child)
        elif child.is_dir() and _DIMS.fullmatch(child.name):
            for image in child.iterdir():
                if image.is_symlink() or not image.is_file() or not _IMAGE.fullmatch(image.name):
                    return None
                files.append(image)
        else:
            return None
    if len(files) < 2 or not any(p.name == "info" for p in files):
        return None
    return files


def _entry_files(group: str, path: Path) -> tuple[str, list[Path]] | None:
    if group == "frameThumbnail":
        files = _thumb_files(path)
        return (path.name, files) if files else None
    if path.is_symlink() or not path.is_file() or path.suffix != ".waveDataV2" or not _HASH.fullmatch(path.stem):
        return None
    with path.open("rb") as stream:
        if stream.read(36) != b"\x20\x00\x00\x00" + path.stem.encode("ascii"):
            return None
    return path.stem, [path]


def _stamp(st: os.stat_result) -> tuple:
    return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size


def sweep(cache_root: Path, drafts: Path, *, dry_run: bool = True) -> dict:
    """Verify file layouts, retain cache keys found in draft metadata, then retire old entries."""
    if not drafts.is_dir() or not cache_root.is_dir():
        return {"skipped": "CapCut cache or draft directory unavailable."}
    if not dry_run and not _closed():
        return {"skipped": "CapCut is running."}
    cutoff = time.time() - MIN_AGE_S
    entries = []
    for group in GROUPS:
        folder = cache_root / group
        if not folder.is_dir() or folder.is_symlink():
            continue
        for path in folder.iterdir():
            try:
                root_stat = path.lstat()
                if root_stat.st_mtime >= cutoff:
                    continue
                parsed = _entry_files(group, path)
                if not parsed:
                    continue
                key, files = parsed
                stats = [file.lstat() for file in files]
                if any(s.st_mtime >= cutoff or s.st_nlink != 1 or not stat.S_ISREG(s.st_mode) for s in stats):
                    continue
                entries.append((group, path, key.encode("ascii"), _stamp(root_stat),
                                list(zip(files, map(_stamp, stats))), sum(cpaths.disk_bytes(s) for s in stats)))
            except FileNotFoundError:
                continue
    keys = {entry[2] for entry in entries}
    if keys:
        referenced, opaque = _references(drafts, keys)
    else:
        referenced, opaque = set(), 0
    groups = {group: {"planned": 0, "planned_bytes": 0, "protected": 0, "removed": 0,
                      "removed_bytes": 0} for group in GROUPS}
    stopped = False
    for group, path, key, old, files, size in entries:
        row = groups[group]
        if key in referenced:
            row["protected"] += 1
            continue
        row["planned"] += 1
        row["planned_bytes"] += size
        if dry_run or stopped:
            continue
        if not _closed():
            stopped = True
            continue
        try:
            if _stamp(path.lstat()) != old or any(_stamp(file.lstat()) != st for file, st in files):
                continue
            if group == "frameThumbnail":
                current = _thumb_files(path)
                if current is None or set(current) != {file for file, _ in files}:
                    continue
                shutil.rmtree(path)
            else:
                path.unlink()
            row["removed"] += 1
            row["removed_bytes"] += size
        except FileNotFoundError:
            continue
    return {"dry_run": dry_run, "groups": groups, "opaque_draft_files": opaque, "stopped": stopped}


def maintain(mcp_cache: Path, app_cache: Path, drafts: Path) -> None:
    state = status(mcp_cache)
    if not state["enabled"]:
        return
    try:
        with lock.UI.hold("CapCut app cache maintenance", 0):
            state = status(mcp_cache)
            if time.time() - (state["last_run"] or {}).get("at", 0) < INTERVAL_S or not _closed():
                return
            result = sweep(app_cache, drafts, dry_run=False)
            if not result.get("skipped"):
                _write_json_atomic(mcp_cache / STATUS, {"at": time.time(), **result})
    except lock.LockBusy:
        pass
