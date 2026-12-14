"""capcut_ui_selfcheck: does the screen-driving part still fit this CapCut build?

The UI tools rely on things CapCut can change in any update: window classes, the default shortcuts, the player
timecode's look, the Export window's layout and its registry key. This check runs the real tools end to end on a
throwaway project (zz_mcp_selfcheck) and reports which step broke, so an update is caught before real work.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
import winreg
from pathlib import Path
from typing import Any

import capcut_paths as cpaths
import capcut_ui_win as cui

NAME = "zz_mcp_selfcheck"
WORK = cpaths.LOCAL / "CapCutMCP" / "selfcheck"


def _ffmpeg() -> str | None:
    exe = cpaths.app_dir() / "ffmpeg.exe"
    return str(exe) if exe.is_file() else shutil.which("ffmpeg")


def _clip() -> Path:
    clip = WORK / "selfcheck_clip.mp4"
    if not clip.is_file():
        ff = _ffmpeg()
        if not ff:
            raise RuntimeError("No ffmpeg found (CapCut ships one next to CapCut.exe).")
        WORK.mkdir(parents=True, exist_ok=True)
        subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1080x1920:r=30:d=3",
                        "-f", "lavfi", "-i", "sine=f=440:d=3", "-c:v", "mpeg4", "-q:v", "4", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-shortest", str(clip)], check=True, capture_output=True,
                       creationflags=0x08000000)
    return clip


def _export_values() -> dict[str, tuple[Any, int]]:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, cui._EXPORT_KEY) as k:
            out, i = {}, 0
            while True:
                try:
                    n, v, t = winreg.EnumValue(k, i)
                except OSError:
                    return out
                out[n] = (v, t)
                i += 1
    except OSError:
        return {}


def _restore_export(saved: dict[str, tuple[Any, int]]) -> None:
    if not saved:
        return
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, cui._EXPORT_KEY, 0, winreg.KEY_SET_VALUE) as k:
        for n, (v, t) in saved.items():
            winreg.SetValueEx(k, n, 0, t, v)


def _json(res: Any) -> dict[str, Any]:
    if isinstance(res, dict):
        return res
    if isinstance(res, (list, tuple)) and res and isinstance(res[0], str):
        return json.loads(res[0])
    return {"error": f"unexpected result {type(res).__name__}"}


def run(core: Any) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    t_all = time.monotonic()

    def check(name: str, ok: bool, detail: Any = None, seconds: float | None = None) -> bool:
        row: dict[str, Any] = {"check": name, "ok": bool(ok)}
        if detail not in (None, "", {}):
            row["detail"] = detail
        if seconds is not None:
            row["seconds"] = round(seconds, 1)
        checks.append(row)
        return bool(ok)

    version = cui.capcut_version()
    tested = version in cui.TESTED_CAPCUT
    check("capcut_version", tested, {"installed": version, "tested": sorted(cui.TESTED_CAPCUT)}
          if not tested else version)

    if cui.capcut_pids():
        cur = cui.open_project_folder()
        if cur and not Path(cur).name.startswith("zz_"):
            return {"ok": False, "error": f"Project '{Path(cur).name}' is open in CapCut. Save and close it (or "
                                          "quit CapCut) before the self-check, which quits and reopens CapCut."}
    saved = _export_values()
    check("export_settings_key", bool(saved) and {"Resolution", "Format", "codec"} <= set(saved),
          sorted(saved) if saved else f"HKCU\\{cui._EXPORT_KEY} not found")
    folder = core.DRAFT_ROOT / NAME
    out_file = WORK / f"{NAME}.mp4"
    try:
        t = time.monotonic()
        r = core.capcut_quit()
        if not check("quit", not r.get("error"), r.get("error"), time.monotonic() - t):
            raise StopIteration
        if folder.exists():
            core.capcut_trash_draft(draft=NAME)
        clip = _clip()
        r = core.capcut_create_draft(name=NAME, width=1080, height=1920, fps=30)
        if not check("create_draft", not r.get("error"), r.get("error")):
            raise StopIteration
        r = core.capcut_batch(draft=NAME, ops=[
            {"tool": "add_video", "args": {"path": str(clip)}},
            {"tool": "add_text", "args": {"text": "Self-check", "start_s": 0.5, "duration_s": 2, "font": "Arial"}}])
        if not check("write_draft", r.get("written"), r.get("error")):
            raise StopIteration

        t = time.monotonic()
        r = core.capcut_open_project(draft=NAME)
        if not check("open_project", r.get("opened"), r.get("error") or r.get("dismissed_popups"),
                     time.monotonic() - t):
            raise StopIteration
        kinds = [w["kind"] for w in cui.windows()]
        check("window_classes", "editor" in kinds,
              None if "editor" in kinds else {c: w for c, w in ((w["cls"], w["kind"]) for w in cui.windows())})

        t = time.monotonic()
        r = _json(core.capcut_preview_grid(times_s=[0.5, 1.5, 2.5]))
        frames = r.get("frames") or []
        check("timecode_and_seek", r.get("all_exact"),
              r.get("error") or [f"{f.get('time_s')}s -> {f.get('timecode')}" for f in frames
                                 if not f.get("exact")] or None, time.monotonic() - t)

        out_file.unlink(missing_ok=True)
        t = time.monotonic()
        prefs = cui.export_prefs()
        r = core.capcut_export(draft=NAME, output_path=str(out_file), resolution=prefs.get("Resolution") or "1080P",
                               format=str(prefs.get("Format") or "mp4"), overwrite=True, timeout_s=180)
        dur = r.get("duration_s")
        check("export", r.get("ok") and dur and abs(dur - 3.0) < 0.3,
              r.get("error") or {"duration_s": dur, "video": r.get("video")}, time.monotonic() - t)
    except StopIteration:
        pass
    except Exception as exc:  # noqa: BLE001 - report the step that broke instead of failing the tool
        check("unexpected_error", False, repr(exc)[:300])
    finally:
        try:
            _restore_export(saved)  # the export above may have changed the dialog's saved choices
        except OSError as exc:
            check("restore_export_settings", False, str(exc))
        try:
            core.capcut_quit()
            if folder.exists():
                core.capcut_trash_draft(draft=NAME)
        except Exception as exc:  # noqa: BLE001
            check("cleanup", False, repr(exc)[:200])
        out_file.unlink(missing_ok=True)

    failed = [c["check"] for c in checks if not c["ok"]]
    res: dict[str, Any] = {"ok": not failed, "capcut_version": version, "checks": checks,
                           "seconds": round(time.monotonic() - t_all, 1)}
    if failed:
        res["failed"] = failed
        res["next_action"] = ("Do not rely on the UI tools (open, preview, export) until this is fixed. Report the "
                              "failed checks and CapCut's version to the MCP maintainer; editing drafts on disk "
                              "still works.")
        if failed == ["capcut_version"]:
            res["next_action"] = ("Every step worked on this CapCut build, which was not tested before: add it to "
                                  "TESTED_CAPCUT in windows/capcut_ui_win.py.")
    return res
