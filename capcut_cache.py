"""Disk usage and automatic maintenance of regenerable MCP caches."""

from __future__ import annotations

import json
import os
import re
import stat
import threading
import time
from pathlib import Path
from typing import Any
import capcut_paths as cpaths


def _size(path: Path, seen: set[tuple[int, int]]) -> tuple[int, int]:
    """Allocated bytes and regular-file count, without following symbolic links."""
    pending = [path]
    total = count = 0
    while pending:
        current = pending.pop()
        for entry in os.scandir(current):
            try:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    info = entry.stat(follow_symlinks=False)
                    inode = (info.st_dev, info.st_ino)
                    if inode not in seen:
                        seen.add(inode)
                        count += 1
                        total += cpaths.disk_bytes(info)
            except FileNotFoundError:
                continue
    return total, count


def report(roots: dict[str, Path], limit: int) -> dict[str, Any]:
    results = {}
    for name, root in roots.items():
        groups, errors = [], []
        seen: set[tuple[int, int]] = set()
        if root.is_dir():
            for child in sorted(root.iterdir()):
                try:
                    if child.is_symlink():
                        continue
                    if child.is_dir():
                        size, count = _size(child, seen)
                    elif child.is_file():
                        st = child.stat()
                        key = (st.st_dev, st.st_ino)
                        if key in seen:
                            continue
                        seen.add(key)
                        size, count = cpaths.disk_bytes(st), 1
                    else:
                        continue
                    groups.append({"name": child.name, "allocated_bytes": size, "files": count})
                except OSError as exc:
                    errors.append({"name": child.name, "error": str(exc)})
        groups.sort(key=lambda g: (-g["allocated_bytes"], g["name"]))
        results[name] = {"root": str(root.resolve()), "exists": root.is_dir(),
                         "allocated_bytes": sum(g["allocated_bytes"] for g in groups),
                         "files": sum(g["files"] for g in groups), "largest": groups[:limit],
                         "errors": errors}
    return results


MIB = 1024 ** 2
HOUR = 3600
INTERVAL_S = HOUR
MIN_AGE_S = 24 * HOUR
POLICIES = {
    "rp_index": (r"[0-9]+\.json\.gz", 64 * MIB, None),
    "transcripts": (r"[0-9a-f]{20}\.json", 128 * MIB, None),
    "previews": (
        r"(?:(?:capcut|grid|frame)-[0-9]{6}-[0-9]{6}\.jpg|(?:frame|dlg)-[0-9]{16,22}(?:-c)?\.png"
        r"|capcut-[0-9]{6}-[0-9]{6}\.png)",
        256 * MIB,
        30 * 24 * HOUR,
    ),
}


def _prune(root: Path, pattern: str, budget: int, max_age: int | None, now: float) -> dict:
    candidates = []
    if root.is_dir() and not root.is_symlink():
        for path in root.iterdir():
            if not re.fullmatch(pattern, path.name):
                continue
            try:
                st = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
                candidates.append((st.st_mtime, path, st))
    total = sum(cpaths.disk_bytes(st) for _, _, st in candidates)
    before = total
    removed = 0
    errors = []
    for modified, path, old in sorted(candidates, key=lambda item: (item[0], item[1].name)):
        age = now - modified
        if age < MIN_AGE_S or (total <= budget and (max_age is None or age < max_age)):
            continue
        try:
            current = path.lstat()
            if (current.st_ino, current.st_mtime_ns, current.st_size, current.st_nlink) != (
                    old.st_ino, old.st_mtime_ns, old.st_size, old.st_nlink):
                continue
            path.unlink()
            total -= cpaths.disk_bytes(old)
            removed += 1
        except OSError as exc:
            errors.append(str(exc))
    return {"budget_bytes": budget, "before_bytes": before, "after_bytes": total,
            "removed": removed, "errors": errors[:10]}


def maintenance_status(cache_root: Path) -> dict:
    path = cache_root / "maintenance_status.json"
    try:
        status = json.loads(path.read_bytes())
        if not isinstance(status, dict):
            status = {}
    except (OSError, ValueError):
        status = {}
    return {"enabled": os.environ.get("CAPCUT_MCP_CACHE_AUTO", "1") != "0",
            "interval_s": INTERVAL_S,
            "policies": {name: {"budget_bytes": rule[1], "max_age_s": rule[2]}
                         for name, rule in POLICIES.items()},
            "last_run": status or None}


def maintain(cache_root: Path, previews: Path) -> None:
    import capcut_library as lib
    import capcut_lock as lock
    from capcut_timelines import _write_json_atomic

    gate = lock.XLock(lock.LOCK_DIR / "cache_maintenance.lock")
    try:
        with gate.hold("MCP cache maintenance", 0):
            state = maintenance_status(cache_root)
            now = time.time()
            if not state["enabled"] or now - (state["last_run"] or {}).get("at", 0) < INTERVAL_S:
                return
            index = cache_root / "rp_index"
            migrated, skipped = 0, []
            for path in sorted(index.glob("*.json")) if not index.is_symlink() else []:
                if (not re.fullmatch(r"[0-9]+\.json", path.name) or path.is_symlink()
                        or path.with_suffix(".json.gz").exists()):
                    continue
                try:
                    raw = path.read_bytes()
                    original = json.loads(raw)
                    if not isinstance(original, dict) or not {"key", "found", "cats"} <= original.keys():
                        continue
                    lib._migrate_db_cache(path, raw)
                    migrated += 1
                except (OSError, ValueError) as exc:
                    skipped.append(str(exc))
            locations = {"rp_index": index, "transcripts": cache_root / "transcripts", "previews": previews}
            reports = {}
            for name, rule in POLICIES.items():
                try:
                    reports[name] = _prune(locations[name], *rule, now)
                except OSError as exc:
                    reports[name] = {"error": str(exc)}
            _write_json_atomic(cache_root / "maintenance_status.json",
                               {"at": now, "indexes_compressed": migrated,
                                "index_errors": skipped[:10], "groups": reports})
    except lock.LockBusy:
        pass


def start_background(cache_root: Path, previews: Path, app_cache: Path, drafts: Path) -> None:
    """Run a bounded pass when the server starts and hourly while it is alive."""
    import logging
    import capcut_app_cache as app

    def loop():
        while True:
            try:
                maintain(cache_root, previews)
            except (OSError, ValueError, TypeError):
                logging.getLogger(__name__).exception("MCP cache maintenance failed")
            try:
                app.maintain(cache_root, app_cache, drafts)
            except (OSError, ValueError, TypeError):
                logging.getLogger(__name__).exception("CapCut app cache maintenance failed")
            time.sleep(INTERVAL_S)

    if any(os.environ.get(name, "1") != "0" for name in ("CAPCUT_MCP_CACHE_AUTO", "CAPCUT_APP_CACHE_AUTO")):
        threading.Thread(target=loop, daemon=True, name="capcut-cache-maintenance").start()
