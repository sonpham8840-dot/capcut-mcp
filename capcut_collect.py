"""Copy external source files and update draft references using the verified copies."""

from __future__ import annotations

import errno
import filecmp
import hashlib
import json
import os
import shutil
import tempfile
from collections import defaultdict
from copy import deepcopy
from pathlib import Path

import capcut_timelines as ctim
import capcut_writer as cw
from capcut_timing import Timings


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_bytes())
        if isinstance(data, dict):
            return data
    except (OSError, ValueError) as exc:
        raise cw.WriteError(f"Cannot read {path.name} at {path.parent}: {exc}") from exc
    raise cw.WriteError(f"Expected a JSON object in {path}.")


def _draft_files(folder: Path) -> dict[Path, dict]:
    top = folder / "draft_info.json"
    files = {top: _read(top)}
    project = folder / "Timelines" / "project.json"
    if project.exists():
        info = _read(project)
        active = info.get("main_timeline_id") or files[top].get("id")
        for tab in ctim._active_entries(info):
            path = ctim._tl_info_path(folder, tab["id"])
            # The top-level draft is authoritative for the active tab.
            if tab["id"] == active:
                if path.exists():
                    files[path] = deepcopy(files[top])
            else:
                files[path] = _read(path)
    else:
        tid = files[top].get("id")
        if tid:
            path = ctim._tl_info_path(folder, tid)
            if path.exists():
                files[path] = deepcopy(files[top])
    meta = folder / "draft_meta_info.json"
    if meta.exists():
        files[meta] = _read(meta)
    for subdraft in folder.glob("subdraft/*/draft_content.json"):
        files[subdraft] = _read(subdraft)
    return files


def _material_paths(info):
    materials = info.get("materials") or {}
    for kind in ("videos", "audios"):
        for item in materials.get(kind) or []:
            yield item, "path"
    for nested in materials.get("drafts") or []:
        yield from _material_paths(nested.get("draft") or {})


def _references(info):
    yield from _material_paths(info)
    for group in info.get("draft_materials") or []:
        if group.get("type") == 0:
            for item in group.get("value") or []:
                yield item, "file_Path"


def _destination(root, source, reserved):
    stem, suffix = source.stem, source.suffix
    digest = hashlib.sha256(os.fsencode(source)).hexdigest()[:12]
    attempt = 0
    while True:
        if not attempt:
            name = source.name
        else:
            tail = f"-{digest}" if attempt == 1 else f"-{digest}-{attempt}"
            name = f"{stem[:45]}{tail}{suffix}"
        target = root / name
        if name.casefold() not in reserved and not target.is_symlink():
            if not target.exists():
                return target, False
            if target.is_file() and filecmp.cmp(source, target, shallow=False):
                return target, True
        attempt += 1


def _copy(source: Path, target: Path):
    # Publish only a complete copy and never replace an existing file.
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".capcut-copy-") as temp:
        staging = Path(temp.name)
        shutil.copy2(source, staging)
        if not filecmp.cmp(source, staging, shallow=False):
            raise cw.WriteError(f"Source changed while copying: {source}")
        try:
            os.link(staging, target)
        except OSError as exc:
            if exc.errno not in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM, errno.ENOSYS}:
                raise
            # Some external volumes (e.g. exFAT) cannot create hard links.
            with target.open("xb") as output:
                try:
                    with staging.open("rb") as source_file:
                        shutil.copyfileobj(source_file, output)
                    output.flush()
                    os.fsync(output.fileno())
                except BaseException:
                    target.unlink(missing_ok=True)
                    raise


def _save(folder: Path, changes: dict[Path, dict]) -> str:
    backup = cw.BACKUPS / folder.name / "collect_source" / cw.new_id()
    staged = {}
    written = []
    for file in changes:
        target = backup / file.relative_to(folder)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file, target)
    try:
        for file, data in changes.items():
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=file.parent,
                                             prefix=".capcut-collect-", delete=False) as temp:
                staged[file] = Path(temp.name)
                json.dump(data, temp, ensure_ascii=False, separators=(",", ":"))
            shutil.copymode(file, staged[file])
        cw.ensure_closed(folder)
        for file, temp in staged.items():
            temp.replace(file)
            written.append(file)
    except BaseException:
        for file in reversed(written):
            ctim._write_json_atomic(file, _read(backup / file.relative_to(folder)))
        raise
    finally:
        for temp in staged.values():
            temp.unlink(missing_ok=True)
    return str(backup)


def collect_source(folder: Path, root: Path, dry_run: bool, allow_missing: bool, *, disposable: bool = False) -> dict:
    timer = Timings()
    if (root.exists() and not root.is_dir()) or root.is_relative_to(folder.resolve()):
        raise cw.WriteError("Choose a source directory outside the CapCut draft folder.")
    draft_root = folder.resolve()
    files = _draft_files(folder)
    refs = defaultdict(list)
    missing = set()
    already_collected = set()
    for file, data in files.items():
        for item, key in _references(data):
            raw = item.get(key)
            if not isinstance(raw, str) or not raw:
                continue
            named = Path(cw._resolve_draft_path(folder, raw)).expanduser()
            if not named.is_absolute() or cw._is_internal_capcut_path(raw):
                continue
            source = named.resolve()
            if not source.is_file():
                missing.add(str(named))
            elif named.is_relative_to(root) and source.is_relative_to(root):
                already_collected.add(str(named))
            elif not source.is_relative_to(draft_root):
                refs[source].append((file, item, key))

    reserved = set()
    plan = []
    for source in sorted(refs):
        target, reuse = _destination(root, source, reserved)
        reserved.add(target.name.casefold())
        plan.append((source, target, reuse))
    result = {"root": str(root), "dry_run": dry_run, "written": False,
              "files": [{"source": str(s), "destination": str(t), "reuse": reuse} for s, t, reuse in plan],
              "bytes_to_copy": sum(source.stat().st_size for source, _, reuse in plan if not reuse),
              "already_collected": sorted(already_collected), "missing": sorted(missing)}
    timer.lap("plan_s")
    result["timings"] = timer.report()
    if dry_run:
        return result
    if missing and not allow_missing:
        return {**result, "error": "Some sources are missing. Relink them first or pass allow_missing=true."}
    if not plan:
        return result
    root.mkdir(parents=True, exist_ok=True)
    for source, target, reuse in plan:
        if not reuse:
            _copy(source, target)
        elif target.is_symlink() or not filecmp.cmp(source, target, shallow=False):
            raise cw.WriteError(f"Destination changed during collection: {target}")

    timer.lap("copy_and_verify_s")
    changes = {}
    for source, target, _ in plan:
        for file, item, key in refs[source]:
            item[key] = str(target)
            changes[file] = files[file]
    backup = None
    if disposable:
        for file, data in changes.items():
            ctim._write_json_atomic(file, data)
    else:
        backup = _save(folder, changes)
    timer.lap("relink_s")
    return {**result, "written": True, "backup": backup, "timings": timer.report(),
            "updated_files": [str(f.relative_to(folder)) for f in changes]}
