"""capcut_ui_selfcheck (macOS): does the screen-driving part still fit this CapCut build?

The UI tools rely on things CapCut can change in any update: the accessibility ids of its buttons (Export, the
player, the project tiles), the player timecode, the Export dialog, and how the "Link media" popup looks. This
check runs the real tools end to end on throwaway projects (zz_mcp_selfcheck, zz_mcp_selfcheck_popup) and reports
which step broke, so an update is caught before real work. Same idea and report as windows/selfcheck_windows.py.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import capcut_ui as cui

NAME = "zz_mcp_selfcheck"
POPUP_NAME = "zz_mcp_selfcheck_popup"
WORK = Path(__file__).resolve().parent / "cache" / "selfcheck"
CLIP_S = 3.0


def _clip(path: Path) -> Path:
    if not path.is_file():
        ff = shutil.which("ffmpeg")
        if not ff:
            raise RuntimeError("ffmpeg not found (brew install ffmpeg).")
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=1080x1920:r=30:d={CLIP_S:g}",
                        "-f", "lavfi", "-i", f"sine=f=440:d={CLIP_S:g}", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-shortest", str(path)], check=True, capture_output=True, timeout=120)
    return path


def _json(res: Any) -> dict[str, Any]:
    if isinstance(res, dict):
        return res
    if isinstance(res, (list, tuple)) and res and isinstance(res[0], str):
        return json.loads(res[0])
    return {"error": f"unexpected result {type(res).__name__}"}


def run(core: Any, popup_check: bool = True) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    t_all = time.monotonic()

    def check(name: str, ok: Any, detail: Any = None, seconds: float | None = None) -> bool:
        row: dict[str, Any] = {"check": name, "ok": bool(ok)}
        if detail not in (None, "", {}, []):
            row["detail"] = detail
        if seconds is not None:
            row["seconds"] = round(seconds, 1)
        checks.append(row)
        return bool(ok)

    version = cui.capcut_version()
    tested = version in cui.TESTED_CAPCUT
    check("capcut_version", tested, version if tested else {"installed": version,
                                                             "tested": sorted(cui.TESTED_CAPCUT)})
    try:
        st = cui.status()
        ck = cui.click_status()
        p = st.get("permissions") or st
        perms = {"accessibility": bool(p.get("accessibility")), "screen_recording": bool(p.get("screen_recording")),
                 "click_helper_accessibility": bool(ck.get("accessibility"))}
    except cui.UIError as exc:
        perms = {"error": str(exc)}
    if not check("helper_permissions", perms.get("accessibility") and perms.get("screen_recording")
                 and perms.get("click_helper_accessibility"), None if all(perms.values()) else perms):
        return _report(checks, version, t_all, perms_missing=True)

    if cui.capcut_pids():
        cur = cui.open_project_folder()
        if cur and not Path(cur).name.startswith("zz_"):
            return {"ok": False, "error": f"Project '{Path(cur).name}' is open in CapCut. Save and close it (or "
                                          "quit CapCut) before the self-check, which quits and reopens CapCut."}
    folder = core.DRAFT_ROOT / NAME
    pfolder = core.DRAFT_ROOT / POPUP_NAME
    out_file = WORK / f"{NAME}.mp4"
    lost = WORK / "popup_clip_moved.mp4"
    try:
        t = time.monotonic()
        r = core.capcut_quit()
        if not check("quit", not r.get("error"), r.get("error"), time.monotonic() - t):
            raise StopIteration
        for n, f in ((NAME, folder), (POPUP_NAME, pfolder)):
            if f.exists():
                core.capcut_trash_draft(draft=n)
        clip = _clip(WORK / "selfcheck_clip.mp4")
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
        ids = {"export_button": "mainwindowtitlebarexportbtn", "timeline": "maintimelineroot"}
        found = {k: bool(cui._one(v)) for k, v in ids.items()}
        check("editor_controls", all(found.values()), None if all(found.values()) else found)

        t = time.monotonic()
        r = _json(core.capcut_preview_grid(times_s=[0.5, 1.5, 2.5]))
        frames = r.get("frames") or []
        check("timecode_and_seek", r.get("all_exact"),
              r.get("error") or [f"{f.get('time_s')}s -> {f.get('timecode')}" for f in frames
                                 if not f.get("exact")] or None, time.monotonic() - t)

        out_file.unlink(missing_ok=True)
        t = time.monotonic()
        r = core.capcut_export(draft=NAME, output_path=str(out_file), resolution="1080P", format="mp4",
                               overwrite=True, timeout_s=180)
        dur = r.get("duration_s")
        check("export", r.get("ok") and dur and abs(dur - CLIP_S) < 0.3,
              r.get("error") or {"duration_s": dur, "video": r.get("video")}, time.monotonic() - t)

        if popup_check:
            # "Link media" (a source file is missing): blocked report when dismissing is off, closed when on.
            t = time.monotonic()
            pclip = _clip(WORK / "popup_clip.mp4")
            core.capcut_quit()
            r = core.capcut_create_draft(name=POPUP_NAME, width=1080, height=1920, fps=30)
            r = r if r.get("error") else core.capcut_add_video(draft=POPUP_NAME, path=str(pclip))
            if check("popup_draft", not r.get("error"), r.get("error")):
                pclip.rename(lost)
                r = core.capcut_open_project(draft=POPUP_NAME, auto_relink=False, dismiss_popups=False)
                titles = [p.get("title") for p in r.get("popups") or []]
                check("popup_reported", r.get("error_code") == "CAPCUT_POPUP_BLOCKED",
                      {"error_code": r.get("error_code"), "popups": titles} if titles or r.get("error")
                      else "opened without a popup")
                r = core.capcut_dismiss_popups()
                still = r.get("still_open") or []
                check("popup_dismissed", r.get("count", 0) >= 1 and not still,
                      {"dismissed": [d.get("title") for d in r.get("dismissed") or []],
                       "still_open": [p.get("title") for p in still]} if still or not r.get("count") else None,
                      time.monotonic() - t)
    except StopIteration:
        pass
    except Exception as exc:  # noqa: BLE001 - report the step that broke instead of failing the tool
        check("unexpected_error", False, repr(exc)[:300])
    finally:
        try:
            if cui.capcut_pids():
                cui.dismiss_popups(max_rounds=2)
            core.capcut_quit()
            for n, f in ((NAME, folder), (POPUP_NAME, pfolder)):
                if f.exists():
                    core.capcut_trash_draft(draft=n)
        except Exception as exc:  # noqa: BLE001
            check("cleanup", False, repr(exc)[:200])
        out_file.unlink(missing_ok=True)
        lost.unlink(missing_ok=True)
    return _report(checks, version, t_all)


def _report(checks: list[dict[str, Any]], version: str | None, t_all: float,
            perms_missing: bool = False) -> dict[str, Any]:
    failed = [c["check"] for c in checks if not c["ok"]]
    res: dict[str, Any] = {"ok": not failed, "capcut_version": version, "checks": checks,
                           "seconds": round(time.monotonic() - t_all, 1)}
    if failed:
        res["failed"] = failed
        res["next_action"] = ("Do not rely on the UI tools (open, preview, export) until this is fixed. Report the "
                              "failed checks and CapCut's version to the MCP maintainer; editing drafts on disk "
                              "still works.")
        if perms_missing:
            res["next_action"] = ("Give 'CapCut MCP Helper' (~/tools/capcut-mcp/CapCutHelper.app) Accessibility and "
                                  "Screen Recording in System Settings > Privacy & Security (capcut_ui_status with "
                                  "request_permissions=true adds it there), then run the self-check again.")
        elif failed == ["capcut_version"]:
            res["next_action"] = ("Every step worked on this CapCut build, which was not tested before: add it to "
                                  "TESTED_CAPCUT in capcut_ui.py.")
    return res
