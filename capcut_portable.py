"""Source settings and portable CapCut draft packages."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import capcut_collect as collect
import capcut_timelines as timelines
import capcut_writer as cw

SETTINGS = "capcut_mcp_source.json"
MANIFEST = "capcut_mcp_package.json"
DRAFT_TOKEN = "/__capcut_mcp_portable__/draft"
SOURCE_TOKEN = "/__capcut_mcp_portable__/source"


def source_settings(folder: Path) -> dict | None:
    path = folder / SETTINGS
    return collect._read(path) if path.exists() else None


def set_source(folder: Path, root: str | None, auto_collect: bool, clear: bool) -> dict:
    settings = folder / SETTINGS
    if clear:
        settings.unlink(missing_ok=True)
        return {"source_settings": None}
    if root is None:
        return {"source_settings": source_settings(folder)}
    dest = Path(root).expanduser()
    if not dest.is_absolute():
        raise cw.WriteError("root_folder must be an absolute path.")
    dest = dest.resolve()
    if dest.is_relative_to(folder.resolve()) or (dest.exists() and not dest.is_dir()):
        raise cw.WriteError("Choose a source directory outside the CapCut draft folder.")
    data = {"root_folder": str(dest), "auto_collect": auto_collect}
    timelines._write_json_atomic(settings, data)
    return {"source_settings": data}


def preflight(folder: Path, dry_run: bool) -> dict | None:
    settings = source_settings(folder)
    if not settings:
        return None
    root = Path(settings["root_folder"])
    plan = collect.collect_source(folder, root, True, False)
    if not dry_run and settings.get("auto_collect") and plan["files"] and not plan["missing"]:
        if cw.draft_open_in_capcut(folder):
            plan["note"] = "Close this project to collect sources before export."
        else:
            plan = collect.collect_source(folder, root, False, False)
    return {"auto_collect": bool(settings.get("auto_collect")), **plan}


def _rewrite_json(folder: Path, mapping: dict[str, str], *, inspect_external=False) -> list[str]:
    external = set()

    def rewrite(value):
        if isinstance(value, dict):
            return {k: rewrite(v) for k, v in value.items()}
        if isinstance(value, list):
            return [rewrite(v) for v in value]
        if isinstance(value, str):
            for old, new in mapping.items():
                if value == old or value.startswith(old + "/"):
                    return new + value[len(old):]
        return value

    def assets(value, key=""):
        if isinstance(value, dict):
            for field, item in value.items():
                assets(item, field)
        elif isinstance(value, list):
            for item in value:
                assets(item, key)
        elif (isinstance(value, str) and value.startswith("/") and key.casefold().endswith("path")
              and key not in ("draft_fold_path", "draft_root_path")
              and not value.startswith((DRAFT_TOKEN + "/", SOURCE_TOKEN + "/"))
              and value not in (DRAFT_TOKEN, SOURCE_TOKEN)):
            external.add(value)

    for file in sorted(folder.rglob("*.json")):
        try:
            before = json.loads(file.read_bytes())
        except (OSError, ValueError):
            continue
        after = rewrite(before)
        if inspect_external:
            assets(after)
        if after != before:
            timelines._write_json_atomic(file, after)
    return sorted(external)


def make_package(folder: Path, destination: Path, allow_missing: bool) -> dict:
    if destination.exists() or destination.is_relative_to(folder):
        raise cw.WriteError("Choose a new package folder outside the CapCut draft.")
    cw.ensure_closed(folder)
    collect._draft_files(folder)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".capcut-package-", dir=destination.parent) as temp:
        stage = Path(temp) / "package"
        draft, source = stage / "draft", stage / "source"
        shutil.copytree(folder, draft, symlinks=True,
                        ignore=shutil.ignore_patterns(".locked", "*.mcp-tmp", SETTINGS))
        if any(p.is_symlink() for p in draft.rglob("*")):
            raise cw.WriteError("The draft contains symbolic links. Replace them with local files before packaging.")
        source.mkdir()
        _rewrite_json(draft, {str(folder): str(draft)})
        result = collect.collect_source(draft, source, False, allow_missing, disposable=True)
        if result.get("error"):
            return {"error": result["error"], "missing_sources": result["missing"]}
        portable_links = {entry["source"]: SOURCE_TOKEN + "/" + Path(entry["destination"]).name
                          for entry in result["files"]}
        portable_links.update({str(source): SOURCE_TOKEN, str(draft): DRAFT_TOKEN})
        external = _rewrite_json(draft, portable_links, inspect_external=True)
        assets = [{"path": file.relative_to(source).as_posix(), "bytes": file.stat().st_size}
                  for file in sorted(source.iterdir()) if file.is_file()]
        missing = [path.replace(str(draft) + "/", DRAFT_TOKEN + "/", 1) for path in result["missing"]]
        manifest = {"version": 1, "name": folder.name, "sources": assets,
                    "missing_sources": missing, "external_dependencies": external}
        timelines._write_json_atomic(stage / MANIFEST, manifest)
        if destination.exists():
            raise cw.WriteError("Package destination already exists.")
        stage.rename(destination)
    return {"package": str(destination), **manifest}


def import_package(package: Path, root: Path, name: str | None, allow_missing: bool) -> dict:
    cw.ensure_closed()
    manifest = collect._read(package / MANIFEST)
    if manifest.get("version") != 1:
        raise cw.WriteError("Unsupported CapCut package version.")
    name = (name if name is not None else manifest.get("name") or "").strip()
    if not name or "/" in name or name.startswith("."):
        raise cw.WriteError("Pass a new project name without slashes or a leading dot.")
    dest = root / name
    if dest.exists():
        raise cw.WriteError(f"Project folder already exists: {dest}")
    if any(file.is_symlink() for file in package.rglob("*")):
        raise cw.WriteError("Packages with symbolic links are not supported.")
    source = package / "source"
    draft = package / "draft"
    if not source.is_dir() or not draft.is_dir():
        raise cw.WriteError("Package must contain draft/ and source/.")
    missing = list(manifest.get("missing_sources") or [])
    for item in manifest["sources"]:
        entry = Path(item["path"])
        if entry.name != str(entry) or entry.name in ("", ".", ".."):
            raise cw.WriteError("Invalid source filename in manifest.")
        file = source / entry
        if not file.is_file() or file.stat().st_size != item["bytes"]:
            missing.append(str(entry))
    if missing and not allow_missing:
        return {"error": "Package sources are missing or incomplete.", "missing_sources": missing}
    with tempfile.TemporaryDirectory(prefix=".capcut-import-", dir=root) as temp:
        stage = Path(temp) / "draft"
        shutil.copytree(draft, stage)
        source_name = "source"
        if (stage / source_name).exists():
            source_name = f"source-{cw.new_id()}"
        shutil.copytree(source, stage / source_name)
        (stage / SETTINGS).unlink(missing_ok=True)
        imported_source = dest / source_name
        _rewrite_json(stage, {DRAFT_TOKEN: cw._fold(dest), SOURCE_TOKEN: cw._fold(imported_source)})
        info = collect._read(cw.draft_file(stage))
        meta_path = stage / "draft_meta_info.json"
        meta = collect._read(meta_path) if meta_path.exists() else cw._tpl("skeleton_meta")
        stamp, draft_id = cw.now_us(), cw.new_id()
        common = {"draft_id": draft_id, "draft_name": name, "draft_fold_path": cw._fold(dest),
                  "draft_root_path": cw._fold(root), "tm_duration": info.get("duration") or 0,
                  "tm_draft_create": stamp, "tm_draft_modified": stamp, "tm_draft_removed": 0}
        cover = (stage / "draft_cover.jpg").is_file()
        meta.update(common, draft_cover="draft_cover.jpg" if cover else "")
        timelines._write_json_atomic(meta_path, meta)
        root_file = root / "root_meta_info.json"
        if root_file.exists():
            root_file, registry = cw._root_rows(root)
        else:
            registry = {"all_draft_store": []}
        row = {**common, "draft_json_file": cw._fold(dest) + ("\\" if cw.WINDOWS else "/") + cw.draft_file(stage).name,
               "draft_cover": cw._fold(dest / "draft_cover.jpg") if cover else "",
               "draft_is_invisible": False}
        registry["all_draft_store"] = [row] + [r for r in registry.get("all_draft_store", [])
                                               if not cw._same_fold(r.get("draft_fold_path"), dest)]
        if isinstance(registry.get("draft_ids"), int):
            registry["draft_ids"] += 1
        cw.ensure_closed()
        stage.rename(dest)
        try:
            timelines._write_json_atomic(root_file, registry)
        except OSError:
            dest.rename(stage)
            raise
    dependencies = manifest.get("external_dependencies") or []
    return {"draft": name, "draft_id": draft_id, "folder": str(dest), "source_root": str(imported_source),
            "missing_sources": missing, "external_dependencies": dependencies,
            "missing_dependencies": [path for path in dependencies if not Path(path).exists()]}
