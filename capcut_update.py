"""Keep this MCP up to date from its GitHub repo: fetch origin and fast-forward to it.

Called by capcut_supervisor at start and once a day (it then restarts the server when idle, so the new code is used
in the same session), by the capcut_mcp_update tool, or, without the supervisor, once in a background thread when
the server starts (new code from the next session). Skips
quietly when offline, not a git clone, CAPCUT_MCP_AUTO_UPDATE=0, or this copy has its own commits (the machine
the MCP is developed on). Local edits to the data catalogs in templates/ (rescans on this machine) give way to the
repo's version when both changed, after a copy goes to backups/update/; local edits to code that the update also
changes stop the update (nothing is touched). Afterwards bin/capcut-faces is rebuilt if faces/ changed;
CapCutHelper.app is NOT rebuilt (that would drop its macOS permissions): the status says to run install.sh.

Status in cache/update_status.json (shown by capcut_ui_status)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
STATUS = HERE / "cache" / "update_status.json"
FILTER = {
    "filter.homepath.clean": "sed -e \"s#$HOME/#__HOME__/#g\" -e 's#/Users/[^/\"]*/#__HOME__/#g'",
    "filter.homepath.smudge": 'sed -e "s#__HOME__/#$HOME/#g"',
    "filter.homepath.required": "true",
}


def _git(*args: str, timeout: float = 20) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(HERE), *args], capture_output=True, text=True, timeout=timeout)


def ensure_filter() -> bool:
    """The homepath filter (templates store __HOME__/, each machine sees its own home). True if it was added."""
    added = False
    for k, v in FILTER.items():
        if _git("config", "--get", k).stdout.strip() != v:
            _git("config", k, v)
            added = True
    return added


def resmudge_templates() -> None:
    """Rewrite templates/ from the repo through the filter (after the filter was first set up on a clone)."""
    files = [f for f in _git("ls-files", "templates").stdout.splitlines() if f.endswith(".json")]
    for f in files:
        (HERE / f).unlink(missing_ok=True)
    if files:
        _git("checkout", "HEAD", "--", *files)


def _write(st: dict[str, Any]) -> dict[str, Any]:
    st["checked"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        STATUS.parent.mkdir(parents=True, exist_ok=True)
        STATUS.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
    return st


def _write_raw(st: dict[str, Any]) -> None:
    try:
        STATUS.parent.mkdir(parents=True, exist_ok=True)
        STATUS.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def note_schedule(hours: float) -> None:
    """Record (for capcut_ui_status) that the supervisor checks again in `hours`."""
    st = status() or {}
    st["supervised"] = True
    st["next_check"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() + hours * 3600))
    _write_raw(st)


def status() -> dict[str, Any] | None:
    try:
        return json.loads(STATUS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def update(supervised: bool = False) -> dict[str, Any]:
    if os.environ.get("CAPCUT_MCP_AUTO_UPDATE", "1").strip().lower() in ("0", "false", "no", "off"):
        return {"state": "off"}
    if not (HERE / ".git").exists() or not shutil.which("git"):
        return {"state": "not_a_clone"}
    try:
        if ensure_filter():
            resmudge_templates()
        branch = _git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip() or "main"
        f = _git("fetch", "--quiet", "origin", branch, timeout=25)
        if f.returncode != 0:
            if "couldn't find remote ref" in f.stderr:
                return _write({"state": "skipped", "why": f"branch '{branch}' is not on GitHub (nothing to pull)"})
            return _write({"state": "offline", "detail": f.stderr.strip()[-200:]})
        up = f"origin/{branch}"
        counts = _git("rev-list", "--left-right", "--count", f"HEAD...{up}").stdout.split()
        ahead, behind = (int(counts[0]), int(counts[1])) if len(counts) == 2 else (0, 0)
        if behind == 0:
            return _write({"state": "up_to_date", "commit": _git("rev-parse", "--short", "HEAD").stdout.strip(),
                           **({"ahead": ahead} if ahead else {})})
        if ahead:
            return _write({"state": "skipped", "why": f"this copy has {ahead} commit(s) of its own and is {behind} "
                                                      "behind; merge by hand (git pull)"})
        changed = set(_git("diff", "--name-only", "HEAD", up).stdout.split("\n")) - {""}
        dirty = {ln[3:].strip().strip('"') for ln in _git("status", "--porcelain").stdout.splitlines()
                 if ln[:2] != "??"}
        both = changed & dirty
        code = sorted(x for x in both if not x.startswith("templates/"))
        if code:
            return _write({"state": "skipped", "behind": behind,
                           "why": "files edited here are also changed in the update: " + ", ".join(code[:6])})
        kept = []
        if both:
            bdir = HERE / "backups" / "update" / time.strftime("%Y%m%d-%H%M%S")
            for x in sorted(both):
                (bdir / x).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(HERE / x, bdir / x)
                _git("checkout", "--", x)
                kept.append(x)
        old = _git("rev-parse", "--short", "HEAD").stdout.strip()
        m = _git("merge", "--ff-only", "--quiet", up)
        if m.returncode != 0:
            return _write({"state": "failed", "detail": m.stderr.strip()[-300:]})
        new = _git("rev-parse", "--short", "HEAD").stdout.strip()
        st: dict[str, Any] = {"state": "updated", "from": old, "to": new, "commits": behind,
                              "log": _git("log", "--oneline", f"{old}..{new}").stdout.splitlines()[:15],
                              "note": ("The server restarts itself when idle and uses the new code in this session."
                                       if supervised else
                                       "New code is used from the next Claude session (or reconnect the capcut MCP).")}
        if kept:
            st["templates_replaced"] = {"files": kept, "local_copies": str(bdir)}
        if any(x.startswith("faces/") for x in changed) and shutil.which("swiftc"):
            (HERE / "bin").mkdir(exist_ok=True)
            r = subprocess.run(["swiftc", "-O", str(HERE / "faces" / "main.swift"), "-o",
                                str(HERE / "bin" / "capcut-faces")], capture_output=True, text=True, timeout=600)
            st["faces_rebuilt"] = r.returncode == 0
        if any(x.startswith("helper/") for x in changed):
            st["helper_changed"] = ("CapCutHelper changed: run ./install.sh to rebuild it, then grant Accessibility "
                                    "and Screen Recording to 'CapCut MCP Helper' again (System Settings).")
        if "install.sh" in changed:
            st["install_changed"] = "install.sh changed: running ./install.sh again may be needed (see the log)."
        return _write(st)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return _write({"state": "failed", "detail": str(e)[:300]})


def start_background() -> None:
    threading.Thread(target=update, name="capcut-mcp-update", daemon=True).start()
