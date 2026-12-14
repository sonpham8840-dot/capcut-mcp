"""CapCut's UI on Windows, with the same functions as capcut_ui.py (macOS), so server.py's UI tools
(open project, preview frame / grid, export, quit, popups ...) run unchanged.

CapCut's Windows build exposes no accessibility tree (tested 13/12/2026 on CapCut 10.0: UI Automation sees only
top-level windows, even with the screen-reader flag on), and this port uses no OCR. Instead:
- windows are told apart by their Qt QML class through UI Automation (HomeWindow, MainWindow, ExportWindow ...)
- the open project comes from <draft>/.locked, which CapCut holds open (capcut_paths.open_draft_folders)
- navigation uses CapCut's own keyboard shortcuts, read from its keymap, and real input (input_windows)
- the home screen's project tiles, the timeline playhead and the player's video canvas are found from pixels
- the player timecode is read with glyph templates learned from CapCut itself (Home shows 00:00:00:00, then
  Right x1..9 shows every digit), so a seek lands on the exact frame without a text recogniser.
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

import numpy as np

import capcut_paths as cpaths
import input_windows as iw

SHOTS = iw.SHOTS
AREAS = iw.AREAS
UIError = iw.UIError
FocusError = iw.FocusError


class PopupBlocked(UIError):
    """A CapCut dialog that could not be closed blocks the step (same as capcut_ui.PopupBlocked on macOS)."""

    def __init__(self, stage: str, popups: list[dict[str, Any]]):
        self.stage = stage
        self.popups = popups
        title = (popups[0].get("title") or popups[0].get("role") or "untitled popup") if popups else "popup"
        super().__init__(f"CapCut is blocked during {stage}: {title}. Resolve the popup before retrying.")


def error_result(exc: Exception) -> dict[str, Any]:
    out: dict[str, Any] = {"error": str(exc)}
    if isinstance(exc, PopupBlocked):
        out.update(error_code="CAPCUT_POPUP_BLOCKED", stage=exc.stage, popups=exc.popups,
                   next_action="Inspect with capcut_dismiss_popups(dry_run=true) or resolve it in CapCut, then retry.")
        if exc.stage == "render export":
            out["next_action"] = ("Resolve the popup in CapCut and check whether the current render completes "
                                  "before retrying.")
    return out
CAPCUT_BUNDLE = "CapCut.exe"
DRAFT_ROOT = cpaths.DRAFT_ROOT
# CapCut builds the UI tools were checked on end to end (capcut_ui_selfcheck). Window classes, shortcuts, the
# timecode's look and the Export window can change in any update: run the self-check, then add the build here.
TESTED_CAPCUT = {"10.0.0.4298"}


def capcut_version() -> str | None:
    """Installed CapCut build (the newest folder under %LOCALAPPDATA%\\CapCut\\Apps)."""
    d = cpaths.app_dir()
    return d.name if (d / "CapCut.exe").is_file() else None
area_box = iw.area_box

_RECT_CACHE = SHOTS / "canvas_rects.json"


# copied from capcut_ui.py (macOS) so the packaged EXE needs no macOS module: same canvas finder
def _canvas_rect(img: Any, aspect: float) -> tuple[int, int, int, int] | None:
    """Find the video canvas inside a full-resolution player capture: the band that differs from the panel grey,
    checked against the project's aspect ratio. Falls back to the last good rect for this capture size."""
    import numpy as np
    a = np.asarray(img.convert("RGB")).astype(np.int16)
    h, w, _ = a.shape
    y0, y1, x0, x1 = int(h * 0.035), int(h * 0.985), int(w * 0.02), int(w * 0.985)
    ring = np.concatenate([a[y0 + 4, x0:x1:5], a[y1 - 4, x0:x1:5], a[y0:y1:5, x0 + 4], a[y0:y1:5, x1 - 4]])
    vals, counts = np.unique(ring.reshape(-1, 3), axis=0, return_counts=True)
    bg = vals[counts.argmax()]
    mask = np.abs(a - bg).max(2) > 6
    mask[:y0] = False
    mask[y1:] = False
    mask[:, :x0] = False
    mask[:, x1:] = False

    def band(prof: Any, thresh: float = 0.5) -> tuple[int, int] | None:
        idx = np.where(prof > thresh)[0]
        if not len(idx):
            return None
        runs = np.split(idx, np.where(np.diff(idx) > 3)[0] + 1)
        r = max(runs, key=len)
        return int(r[0]), int(r[-1]) + 1

    key_ = f"{w}x{h}@{aspect:.4f}"
    rows = band(mask[:, x0:x1].mean(1), 0.08)
    rect = None
    if rows:
        cols = band(mask[rows[0]:rows[1]].mean(0), 0.5)
        if cols:
            rows = band(mask[:, cols[0]:cols[1]].mean(1), 0.5) or rows
            rw, rh = cols[1] - cols[0], rows[1] - rows[0]
            if rw > w * 0.08 and rh > h * 0.1 and abs(rw / rh / aspect - 1) < 0.03:
                rect = (cols[0] + 2, rows[0] + 2, cols[1] - 2, rows[1] - 2)  # drop the 1 px panel border line
    try:
        cache = json.loads(_RECT_CACHE.read_text()) if _RECT_CACHE.exists() else {}
    except (OSError, ValueError):
        cache = {}
    if rect:
        cache[key_] = rect
        try:
            _RECT_CACHE.write_text(json.dumps(cache))
        except OSError:
            pass
        return rect
    old = cache.get(key_)
    return tuple(old) if old else None


# ------------------------------------------------------------------ status / helper parity
def capcut_pids() -> list[int]:
    return cpaths.capcut_pids()


def status() -> dict[str, Any]:
    out: dict[str, Any] = {"ok": True, "platform": "windows", "capcut_running": bool(capcut_pids()),
                           "permissions": {"accessibility": True, "screen_recording": True},
                           "accessibility": True, "input": "SendInput (no permission needed)"}
    kinds = windows()
    main = next((w for w in kinds if w["kind"] in ("editor", "home")), None)
    if main:
        out["main_window"] = {k: main[k] for k in ("title", "x", "y", "width", "height")}
        out["screen"] = main["kind"]
    return out


def request_permissions() -> dict[str, Any]:
    return {**status(), "note": "Windows needs no permission for input or screenshots."}


def click_status() -> dict[str, Any]:
    return {"ok": True, "accessibility": True}


click_request = click_status


def front_app() -> str:
    fg = iw._foreground_info()
    return fg.get("process", "")


def ensure_front(wait: float = 3.0) -> None:
    iw.ensure_front(wait)


def ax(filter_text: str = "", depth: int = 30) -> list[dict[str, Any]]:
    """CapCut on Windows exposes no accessibility elements."""
    return []


# ------------------------------------------------------------------ keymap (CapCut's own shortcuts)
_KEY_DEFAULTS = {
    "locateFirstFrame": "home", "locateLastFrame": "end", "nextFrame": "right", "prevFrame": "left",
    "largeNextFrame": "shift+right", "largePreFrame": "shift+left", "quicklyAdjustZoomFit": "shift+z",
    "exportVideo": "ctrl+e", "closeDialog": "escape", "returnDraftPage": "ctrl+alt+q", "quit": "ctrl+q",
    "togglePlay": "space", "nextCutPoint": "down", "prevCutPoint": "up",
}


def keymap() -> dict[str, str]:
    """CapCut's default shortcuts (Settings > Shortcuts, "CapCut" scheme). The custom schemes in
    Config/Shortcut/combined.json are not the active one when keymapSettings says index 0 (13/12/2026: Ctrl+M from
    Custom1 did nothing, the default Ctrl+E opened Export), so only the defaults are used."""
    return _KEY_DEFAULTS


def _act(action: str, repeat: int = 1, target: int | None = None) -> None:
    iw.key(keymap().get(action) or _KEY_DEFAULTS[action], repeat=repeat, target=target, interval=0.03)


# ------------------------------------------------------------------ windows by kind
_CLS_CACHE: dict[int, tuple[str, str]] = {}


def _uia_class(hwnd: int) -> tuple[str, str]:
    if hwnd in _CLS_CACHE:
        return _CLS_CACHE[hwnd]
    try:
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            c = auto.ControlFromHandle(hwnd)
            res = (c.ClassName or "", c.AutomationId or "")
    except Exception:  # noqa: BLE001 - UIA can fail on a closing window
        res = ("", "")
    if res[0]:
        _CLS_CACHE[hwnd] = res
    return res


_PASSIVE = ("EditPanel", "AgentChatView", "QQuickWindow", "ToolTip", "Toast", "Tips", "Bubble", "Guide")


def windows() -> list[dict[str, Any]]:
    """CapCut's visible top-level windows, each with kind: home, editor, export, passive (overlays, toasts that
    block nothing) or popup (anything else, e.g. a dialog centred on the editor)."""
    wins = [w for w in iw.capcut_windows() if not w["minimized"]]
    main = None
    for w in wins:
        cls, aid = _uia_class(w["handle"])
        w["cls"], w["aid"] = cls, aid
        if aid == "HomeWindow" or cls.startswith("HomePage"):
            w["kind"] = "home"
        elif aid == "MainWindow" or cls.startswith("MainWindow"):
            w["kind"] = "editor"
        elif w["title"].startswith("Export-") or cls.startswith("ExportWindow"):
            w["kind"] = "export"
        else:
            w["kind"] = "other"
        if w["kind"] in ("home", "editor") and (main is None or w["width"] * w["height"] > main["width"] * main["height"]):
            main = w
    for w in wins:
        if w["kind"] != "other":
            continue
        passive = w["cls"].startswith(_PASSIVE) or w["aid"].startswith("editPanelLoader")
        if not passive and main is not None:  # a toast sits in a corner; a blocking dialog is centred
            cx, cy = w["x"] + w["width"] / 2, w["y"] + w["height"] / 2
            mx, my = main["x"] + main["width"] / 2, main["y"] + main["height"] / 2
            centred = abs(cx - mx) < main["width"] * 0.25 and abs(cy - my) < main["height"] * 0.3
            passive = not centred and w["cls"].startswith("MessageWindow")
        w["kind"] = "passive" if passive else "popup"
    return wins


def _one_kind(kind: str) -> dict[str, Any] | None:
    hits = [w for w in windows() if w["kind"] == kind]
    return max(hits, key=lambda w: w["width"] * w["height"]) if hits else None


def in_editor() -> bool:
    return _one_kind("editor") is not None


def _window_titles() -> list[str]:
    return [w["title"] for w in windows() if w["title"]]


# ------------------------------------------------------------------ input wrappers (macOS names)
def scroll(direction: str, amount: float, area: str, x: float | None, y: float | None, style: str = "wheel",
           activate: bool = True, restore_focus: bool = True, dismiss_popups: bool = True) -> dict[str, Any]:
    dismissed: list[str] = []
    if dismiss_popups and inspect_popups(allow_export=False):
        dismissed = _dismissed_labels(dismiss_popups_detailed(max_rounds=2, allow_export=False))
    res = iw.scroll(direction, amount, area, x, y, "", None, activate, restore_focus)
    if dismissed:
        res["dismissed_popups"] = dismissed
    return res


def click(fx: float, fy: float, button: str = "left", count: int = 1, restore_focus: bool = False) -> dict[str, Any]:
    return iw.click(fx, fy, button, count, restore_focus=restore_focus)


def click_abs(x: float, y: float, button: str = "left", count: int = 1, restore_focus: bool = False,
              target: int | None = None) -> dict[str, Any]:
    return iw.click(0, 0, button, count, restore_focus=restore_focus, screen=(round(x), round(y)), target=target)


def key(combo: str, restore_focus: bool = False, target: int | None = None) -> dict[str, Any]:
    return iw.key(combo, restore_focus=restore_focus, target=target)


def type_text(text: str, restore_focus: bool = False, target: int | None = None) -> dict[str, Any]:
    return iw.type_text(text, restore_focus=restore_focus, target=target)


def capture(area: str | None = None, max_size: int = 1600) -> tuple[Path, dict[str, Any]]:
    if area and area.strip().lower() == "player":
        img, info = _player_image()
        return _save_jpg(img, max_size, {**info, "area": "player"})
    return iw.capture(area, max_size)


def _save_jpg(img, max_size: int, info: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    if max(img.size) > max_size:
        img.thumbnail((max_size, max_size))
    SHOTS.mkdir(parents=True, exist_ok=True)
    path = SHOTS / f"capcut-{time.strftime('%H%M%S')}-{time.time_ns() // 1000 % 1000000:06d}.jpg"
    img.convert("RGB").save(path, "JPEG", quality=85)
    info.update(path=str(path), size={"width": img.width, "height": img.height})
    return path, info


# ------------------------------------------------------------------ popups (no labels on Windows: Escape / close)
def inspect_popups(allow_export: bool = False) -> list[dict[str, Any]]:
    if not capcut_pids():
        return []
    out = []
    for w in windows():
        if w["kind"] == "popup" or (allow_export and w["kind"] == "export"):
            out.append({"role": "AXWindow", "title": w["title"], "cls": w["cls"], "handle": w["handle"],
                        "x": float(w["x"]), "y": float(w["y"]), "w": float(w["width"]), "h": float(w["height"]),
                        "texts": [w["cls"].split("_QMLTYPE")[0]] if w["cls"] else [], "buttons": [],
                        "is_main": False, "is_export": w["kind"] == "export",
                        "sig": f"{w['handle']}|{w['cls']}"})
    return out


def _public_popups(popups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"role": "window", "title": p["title"], "kind": p.get("texts", [""])[0] if p.get("texts") else "",
             "box": {"x": p["x"], "y": p["y"], "w": p["w"], "h": p["h"]}, "texts": [], "buttons": []}
            for p in popups]


def _dismissed_labels(res: dict[str, Any]) -> list[str]:
    labels: list[str] = []
    for d in res.get("dismissed") or []:
        lbl = d.get("title") or (d["texts"][0] if d.get("texts") else "popup")
        if lbl not in labels:
            labels.append(lbl)
    return labels


def _popup_hint(allow_export: bool = False) -> str:
    try:
        pops = inspect_popups(allow_export)
    except UIError:
        return ""
    if not pops:
        return ""
    return " Blocking window(s): " + "; ".join(f"'{p['title']}' ({p['texts'][0] if p['texts'] else '?'})"
                                               for p in pops[:3]) + "."


def _gone(hwnd: int, wait: float = 1.5) -> bool:
    t0 = time.time()
    while time.time() - t0 < wait:
        if not iw.user32.IsWindow(hwnd) or not iw.user32.IsWindowVisible(hwnd):
            return True
        time.sleep(0.1)
    return False


def dismiss_popups_detailed(max_rounds: int = 4, allow_export: bool = False, click_button: str | None = None,
                            dry_run: bool = False) -> dict[str, Any]:
    """Close unexpected CapCut dialogs the safe way: CapCut's Close-dialog key (Escape) on that window, then the
    window's own close message. Never presses a button inside it (it could confirm, delete or buy something)."""
    popups = inspect_popups(allow_export)
    if dry_run or not popups:
        return {"dismissed": [], "still_open": _public_popups(popups), "count": 0}
    dismissed: list[dict[str, Any]] = []
    note = None
    if click_button:
        note = "click_button is not available on Windows (CapCut exposes no button labels); used Escape/close."
    for _ in range(max(1, min(int(max_rounds), 10))):
        popups = inspect_popups(allow_export)
        if not popups:
            break
        p = popups[0]
        method = None
        try:
            _act("closeDialog", target=p["handle"])
            if _gone(p["handle"]):
                method = "escape"
        except UIError:
            pass
        if method is None and iw.user32.IsWindow(p["handle"]):
            iw.user32.PostMessageW(p["handle"], 0x0010, 0, 0)  # WM_CLOSE = the window's own X button
            if _gone(p["handle"], 2.5):
                method = "close"
        if method is None:
            break
        dismissed.append({"title": p["title"], "role": "window", "method": method, "texts": p["texts"]})
    out = {"dismissed": dismissed, "still_open": _public_popups(inspect_popups(allow_export)), "count": len(dismissed)}
    if note:
        out["note"] = note
    return out


def dismiss_popups(max_rounds: int = 3, allow_export: bool = False) -> list[str]:
    return _dismissed_labels(dismiss_popups_detailed(max_rounds=max_rounds, allow_export=allow_export))


def recover_popups(stage: str, automatic: bool = True, max_rounds: int = 2) -> list[str]:
    """Close blocking dialogs (automatic) or only look (automatic=False); raise PopupBlocked if one stays open."""
    report = dismiss_popups_detailed(max_rounds=max_rounds, dry_run=not automatic)
    if report["still_open"]:
        raise PopupBlocked(stage, report["still_open"])
    return _dismissed_labels(report)


def _popup_watch(stage: str, automatic: bool, seen: dict[str, Any], max_rounds: int = 2) -> list[str]:
    """For polling loops: a window that is only passing through (CapCut draws loaders and toasts for a moment)
    is not a popup yet. Act (close it, or raise PopupBlocked) once the same window is there on two looks."""
    sigs = {p["sig"] for p in inspect_popups()}
    stay = sigs & seen.get("sigs", set())
    seen["sigs"] = sigs
    return recover_popups(stage, automatic, max_rounds) if stay else []


# ------------------------------------------------------------------ launch / quit / projects
def open_project_folder() -> str | None:
    opened = cpaths.open_draft_folders(DRAFT_ROOT)
    return opened[0] if opened else None


def _close(hwnd: int) -> None:
    iw.user32.PostMessageW(hwnd, 0x0010, 0, 0)


def close_export_dialog() -> bool:
    exp = _one_kind("export")
    if not exp:
        return True
    try:
        _act("closeDialog", target=exp["handle"])
    except UIError:
        pass
    if not _gone(exp["handle"], 2):
        _close(exp["handle"])
        _gone(exp["handle"], 3)
    return _one_kind("export") is None


def close_project(timeout: float = 30) -> dict[str, Any]:
    """Leave the editor for the home screen (CapCut saves the project), like the editor window's close button."""
    ed = _one_kind("editor")
    if not ed:
        return {"ok": True, "was_open": False}
    cur = open_project_folder()
    close_export_dialog()
    dismiss_popups_detailed(max_rounds=2)
    _close(ed["handle"])
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.3)
        if not open_project_folder() and not in_editor():
            return {"ok": True, "was_open": True, "closed_project": Path(cur).name if cur else None,
                    "seconds": round(time.time() - t0, 1)}
    raise UIError("CapCut did not leave the editor in time." + _popup_hint(True))


def quit_capcut(timeout: float = 40) -> dict[str, Any]:
    """Close CapCut the normal way (editor window, then home window: CapCut saves the open project) and wait until
    every CapCut process has exited. Never kills a process."""
    if not capcut_pids():
        return {"ok": True, "was_running": False}
    t0 = time.time()
    if in_editor():
        close_project(timeout=min(30.0, timeout))
    dismiss_popups_detailed(max_rounds=2)
    closed: set[int] = set()
    while capcut_pids() and time.time() - t0 < timeout:
        # the home window comes up a moment after the editor closes; close it (again) whenever it is there
        home = _one_kind("home")
        if home and (home["handle"] not in closed or time.time() - t0 > timeout / 2):
            _close(home["handle"])
            closed.add(home["handle"])
        time.sleep(0.3)
    if capcut_pids():
        raise UIError("CapCut did not quit in time (a dialog may be asking something; check CapCut). "
                      f"Visible windows: {', '.join(_window_titles()) or 'none'}.{_popup_hint(True)}")
    time.sleep(0.5)
    return {"ok": True, "was_running": True, "seconds": round(time.time() - t0, 1)}


def launch_capcut(timeout: float = 60, dismiss_popups_on_launch: bool = True,
                  project_name: str | None = None) -> dict[str, Any]:
    """Start CapCut and wait for its home screen with the project tiles drawn."""
    def start() -> None:
        exe = cpaths.app_exe()
        if not exe.is_file():
            raise UIError(f"CapCut.exe not found under {cpaths.APPS}.")
        subprocess.Popen([str(exe)], cwd=str(exe.parent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=0x00000008 | 0x00000200)  # detached, new group
    if not capcut_pids():
        start()
    t0, sent, last = time.time(), 1, time.time()
    seen = None
    dismissed: list[str] = []
    while time.time() - t0 < timeout:
        if not capcut_pids() and time.time() - last > 8 and sent < 3:
            start()
            sent, last, seen = sent + 1, time.time(), None
        home = _one_kind("home")
        if home:
            seen = seen or time.time()
            grid = _grid(home)
            if grid or time.time() - seen > 6:
                if dismiss_popups_on_launch:
                    dismissed = dismiss_popups(max_rounds=3)
                out: dict[str, Any] = {"ok": True, "seconds": round(time.time() - t0, 1),
                                       "window": {k: home[k] for k in ("title", "x", "y", "width", "height")}}
                if project_name:
                    out["project_tile"] = _tile(project_name)
                if dismissed:
                    out["dismissed_popups"] = dismissed
                return out
        elif in_editor():
            return {"ok": True, "seconds": round(time.time() - t0, 1), "note": "CapCut opened in the editor."}
        time.sleep(0.3)
    if not capcut_pids():
        raise UIError(f"CapCut did not start ({sent} launch requests); start it by hand and retry.")
    raise UIError("CapCut started but its home screen did not appear." + _popup_hint())


# home screen grid of project tiles (pixels: thumbnails are squares on the (9,9,9) page background)
def _runs(row: np.ndarray, minlen: int) -> list[tuple[int, int]]:
    idx = np.where(row)[0]
    if not len(idx):
        return []
    parts = np.split(idx, np.where(np.diff(idx) > 1)[0] + 1)
    return [(int(p[0]), int(p[-1]) + 1) for p in parts if len(p) >= minlen]


def _grid(home: dict[str, Any]) -> dict[str, Any] | None:
    img = iw.grab(home["handle"])
    a = np.asarray(img).astype(np.int16)
    H, W, _ = a.shape
    bg = np.median(a[int(H * 0.6):, int(W * 0.15):int(W * 0.98)].reshape(-1, 3), axis=0)
    mask = np.abs(a - bg).max(2) > 3
    x_lo = int(W * 0.1)
    for y in range(int(H * 0.15), H - 40, 2):
        rs = [(s + x_lo, e + x_lo) for s, e in _runs(mask[y, x_lo:], 40)]
        sq = [r for r in rs if 60 <= r[1] - r[0] <= 400]
        if len(sq) < 2:
            continue
        L = sq[0][1] - sq[0][0]
        same = [r for r in sq if abs((r[1] - r[0]) - L) <= 3]
        if len(same) < 2 or same[0] != sq[0]:
            continue
        cx = (same[0][0] + same[0][1]) // 2
        col = mask[y:, cx]
        h = int(np.argmin(col)) if not col.all() else len(col)
        if abs(h - L) > 8:
            continue
        # full width from a row a few px down (rounded corners make the top row shorter)
        rs2 = [(s + x_lo, e + x_lo) for s, e in _runs(mask[y + 8, x_lo:], 40)]
        first = next((r for r in rs2 if r[0] <= cx <= r[1]), same[0])
        size = first[1] - first[0]
        pitch = same[1][0] - same[0][0]
        cols = 1 + sum(1 for r in same[1:] if abs((r[0] - same[0][0]) % pitch) <= 3)
        row_pitch = None
        for y2 in range(y + h + 10, H - 20, 2):
            r3 = _runs(mask[y2, first[0] - 2:first[1] + 2], 40)
            if r3 and abs(r3[0][1] - r3[0][0] - L) <= 6:
                row_pitch = y2 - y
                break
        rows_visible = 1 if not row_pitch else 1 + max(0, (H - (y + size)) // row_pitch)
        return {"x0": first[0], "y0": y, "size": size, "pitch": pitch, "cols": cols, "row_pitch": row_pitch,
                "rows_visible": int(rows_visible), "win": (home["x"], home["y"], W, H)}
    return None


def _project_rows() -> list[dict[str, Any]]:
    """CapCut's project list in home-screen order (most recently modified first)."""
    f = DRAFT_ROOT / "root_meta_info.json"
    try:
        rows = json.loads(f.read_text(encoding="utf-8")).get("all_draft_store", [])
    except (OSError, ValueError):
        return []
    rows = [r for r in rows if not r.get("tm_draft_removed") and not r.get("draft_is_invisible")
            and Path(str(r.get("draft_fold_path") or "").replace("/", "\\")).is_dir()]
    return sorted(rows, key=lambda r: r.get("tm_draft_modified") or 0, reverse=True)


def _tile(name: str) -> dict[str, Any] | None:
    """Screen box of the project's tile on the home screen, if it is drawn there."""
    home = _one_kind("home")
    if not home:
        return None
    rows = _project_rows()
    idx = next((i for i, r in enumerate(rows) if (r.get("draft_name") or "") == name), None)
    if idx is None:
        return None
    g = _grid(home)
    if not g:
        return None
    row, col = divmod(idx, max(1, g["cols"]))
    if row >= g["rows_visible"] or (row and not g["row_pitch"]):
        return None
    x = home["x"] + g["x0"] + col * g["pitch"]
    y = home["y"] + g["y0"] + row * (g["row_pitch"] or 0)
    if y + g["size"] > home["y"] + home["height"] - 4:
        return None
    return {"x": float(x), "y": float(y), "w": float(g["size"]), "h": float(g["size"]), "index": idx,
            "folder": str(Path(rows[idx]["draft_fold_path"].replace("/", "\\"))), "name": name}


def _tile_count() -> int:
    home = _one_kind("home")
    g = _grid(home) if home else None
    return g["cols"] * g["rows_visible"] if g else 0


def click_project_tile(name: str, timeout: float = 90, tile: dict[str, Any] | None = None,
                       dismiss_popups_on_open: bool = True) -> dict[str, Any]:
    """Click the project's tile on the home screen and wait until CapCut holds that project open and the
    player is drawn. If another project opened (the list was re-sorted), it is closed again and an error says so."""
    t = tile or _tile(name)
    dismissed: list[str] = []
    if not t:
        dismissed.extend(recover_popups("find project", automatic=dismiss_popups_on_open, max_rounds=3))
        if dismissed:
            t = _tile(name)
    if not t:
        raise UIError(f"Project '{name}' is not among the tiles drawn on CapCut's home screen.{_popup_hint()}")
    home = _one_kind("home")
    click_abs(t["x"] + t["w"] / 2, t["y"] + t["h"] / 2, target=home["handle"] if home else None)
    t0 = time.monotonic()
    want = Path(t["folder"]) if t.get("folder") else None
    seen: dict[str, Any] = {}
    next_popup_check = t0 + 1.5
    while time.monotonic() - t0 < timeout:
        time.sleep(0.3)
        cur = open_project_folder()
        if cur:
            if want is not None and Path(cur) != want:
                close_project()
                raise UIError(f"CapCut opened '{Path(cur).name}' instead of '{name}' (its project list changed); "
                              "closed it again. Retry.")
            _wait_player(max(5.0, timeout - (time.monotonic() - t0)))
            time.sleep(0.8)  # a late 'Link media' dialog comes up just after the editor
            dismissed.extend(recover_popups("open project", automatic=dismiss_popups_on_open))
            out: dict[str, Any] = {"ok": True, "seconds": round(time.monotonic() - t0, 1), "clicks": 1}
            if dismissed:
                out["dismissed_popups"] = list(dict.fromkeys(dismissed))
            return out
        if time.monotonic() >= next_popup_check:
            dismissed.extend(_popup_watch("open project", dismiss_popups_on_open, seen))
            next_popup_check = time.monotonic() + 1.5
    raise UIError("The editor did not open in time." + _popup_hint())


def _wait_player(timeout: float) -> None:
    """Until the editor shows the player's timecode (the project has loaded). An empty project draws no
    timecode: then up to 10 s after the editor window appeared is enough."""
    t0 = time.time()
    seen = None
    while time.time() - t0 < timeout:
        ed = _one_kind("editor")
        if ed:
            seen = seen or time.time()
            if _tc_box(iw.grab(ed["handle"])) is not None:
                time.sleep(0.4)
                return
            if time.time() - seen > 10:
                return
        time.sleep(0.3)


# ------------------------------------------------------------------ player timecode (learned glyph templates)
_TC_CACHE = SHOTS / "tc_glyphs.json"
_GLYPHS: dict[str, Any] = {}


def _cyan(a: np.ndarray) -> np.ndarray:
    return (np.minimum(a[..., 1], a[..., 2]) - a[..., 0]) > 40


def _player_frac() -> tuple[float, float, float, float]:
    return AREAS["player"]


def _tc_box(img) -> tuple[int, int, int, int] | None:
    """Box of the cyan playhead timecode in the player's control bar (bottom-left of the player panel)."""
    a = np.asarray(img).astype(np.int16)
    H, W, _ = a.shape
    x0, y0, x1, y1 = _player_frac()
    px0, px1 = int(W * x0), int(W * (x0 + (x1 - x0) * 0.35))
    py0, py1 = int(H * (y0 + (y1 - y0) * 0.6)), min(H, int(H * y1) + 40)
    m = _cyan(a[py0:py1, px0:px1])
    rows = np.where(m.sum(1) >= 2)[0]
    if not len(rows):
        return None
    # lowest band of cyan rows (the control bar), not cyan picture content above it
    bands = np.split(rows, np.where(np.diff(rows) > 2)[0] + 1)
    band = bands[-1]
    if not 5 <= len(band) <= 30:
        return None
    sub = m[band[0]:band[-1] + 1]
    cols = np.where(sub.any(0))[0]
    if len(cols) < 20:
        return None
    # the first run of glyphs only (gaps of <= 4 px between glyphs)
    parts = np.split(cols, np.where(np.diff(cols) > 6)[0] + 1)
    run = parts[0]
    return (px0 + int(run[0]), py0 + int(band[0]), px0 + int(run[-1]) + 1, py0 + int(band[-1]) + 1)


def _ink(img, box, width: int = 160) -> np.ndarray:
    """Cyan ink 0..1 of the timecode row (grey levels keep the thin strokes that a threshold would lose)."""
    a = np.asarray(img).astype(np.float32)
    x0, y0, _, y1 = box
    sub = a[y0:y1, x0:min(a.shape[1], x0 + width)]
    return np.clip((np.minimum(sub[..., 1], sub[..., 2]) - sub[..., 0]) / 150.0, 0, 1)


def _spans(ink: np.ndarray) -> list[tuple[int, int]]:
    """Column spans of separate glyphs (split on the strong strokes; faint edges are added back)."""
    strong = (ink > 0.53).any(0)
    weak = (ink > 0.27).any(0)
    cols = np.where(strong)[0]
    if not len(cols):
        return []
    parts = np.split(cols, np.where(np.diff(cols) > 1)[0] + 1)
    out = []
    for i, p in enumerate(parts):
        lo, hi = int(p[0]), int(p[-1]) + 1
        prev_hi = out[-1][1] if out else 0
        if lo - 1 >= prev_hi and lo > 0 and weak[lo - 1]:
            lo -= 1
        nxt = int(parts[i + 1][0]) if i + 1 < len(parts) else len(weak)
        if hi < nxt - 1 and hi < len(weak) and weak[hi]:
            hi += 1
        out.append((lo, hi))
    return out


def _blur(m: np.ndarray) -> np.ndarray:
    p = np.pad(m, ((0, 0), (1, 1)))
    return 0.25 * p[:, :-2] + 0.5 * p[:, 1:-1] + 0.25 * p[:, 2:]


def _diff(g: np.ndarray, s: np.ndarray) -> float:
    if g.shape != s.shape:
        return 1e9
    A, B = _blur(g), _blur(s)
    return float(np.abs(A - B).sum() / max(1e-6, np.maximum(A, B).sum()))


def _enc(m: np.ndarray) -> list[list[int]]:
    return np.round(m * 99).astype(int).tolist()


def _dec(s) -> np.ndarray:
    return np.array(s, np.float32) / 99.0


def _load_glyphs(height: int) -> dict[str, list[np.ndarray]] | None:
    if height in _GLYPHS:
        return _GLYPHS[height]
    try:
        raw = json.loads(_TC_CACHE.read_text()).get(str(height))
    except (OSError, ValueError):
        return None
    if not raw or raw.get("v") != 2:
        return None
    tpl = {ch: [_dec(s) for s in v] for ch, v in raw["tpl"].items()}
    _GLYPHS[height] = tpl
    return tpl


def _save_glyphs(height: int, tpl: dict[str, list[np.ndarray]]) -> None:
    try:
        data = json.loads(_TC_CACHE.read_text())
    except (OSError, ValueError):
        data = {}
    data[str(height)] = {"v": 2, "tpl": {ch: [_enc(s) for s in v] for ch, v in tpl.items()}}
    SHOTS.mkdir(parents=True, exist_ok=True)
    _TC_CACHE.write_text(json.dumps(data))
    _GLYPHS[height] = tpl


def _decode(img, box, tpl: dict[str, list[np.ndarray]], expect: str | None = None):
    """Read HH:MM:SS:FF left to right: at each glyph the learned shape (they differ in width: '1' is narrow) that
    fits best from the first inked column on. With expect, only that text is tried and the crops come back too.
    Returns (text, crops, worst score) or None."""
    ink = _ink(img, box)
    lit = (ink > 0.27).any(0)
    x, out, crops, worst = 0, "", [], 0.0
    pattern = expect or "dd:dd:dd:dd"
    for i, kind in enumerate(pattern):
        while x < ink.shape[1] and not lit[x]:
            x += 1
        if x >= ink.shape[1]:
            return None
        if expect:
            keys = [kind]
        else:
            keys = [":"] if kind == ":" else [k for k in tpl if k != ":"]
        best, score, end, crop = None, 1e9, 0, None
        for k in keys:
            for t in tpl.get(k, []):
                w = t.shape[1]
                for dx in (0, -1, 1):
                    xs = x + dx
                    if xs < 0 or xs + w > ink.shape[1]:
                        continue
                    sc = _diff(ink[:, xs:xs + w], t)
                    if sc < score:
                        best, score, end, crop = k, sc, xs + w, ink[:, xs:xs + w]
        if best is None:
            return None
        out += best
        crops.append(crop)
        worst = max(worst, score)
        x = end
    return f"{out[0:2]}:{out[3:5]}:{out[6:8]}:{out[9:11]}", crops, worst


def _editor_img():
    ed = _one_kind("editor")
    if not ed:
        raise UIError("No project is open in CapCut's editor." + _popup_hint())
    return ed, iw.grab(ed["handle"])


def _tc_now():
    _, img = _editor_img()
    return img, _tc_box(img)


def _project_fps() -> int:
    cur = open_project_folder()
    try:
        import capcut_writer as cw
        d = json.loads(cw.draft_file(Path(cur)).read_text(encoding="utf-8-sig"))
        return max(1, int(round(float(d.get("fps") or 30))))
    except Exception:  # noqa: BLE001 - any unreadable draft: CapCut's default
        return 30


def _tc_text(frame: int, fps: int) -> str:
    s, f = divmod(frame, fps)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}:{f:02d}"


def learn_timecode(fps: int | None = None) -> dict[str, Any]:
    """Learn the timecode digit shapes from CapCut itself: the first frame shows 00:00:00:00, stepping right one
    frame at a time shows 1..9 as the last glyph; further frames (10, 11 ... 1 s +) add the shapes digits take at
    other sub-pixel positions. Ends back on the first frame."""
    _act("locateFirstFrame")
    time.sleep(0.3)
    img, box = _tc_now()
    if box is None:
        raise UIError("Cannot find the player timecode (is the player panel visible?)." + _popup_hint())
    ink = _ink(img, box)
    sp = _spans(ink)
    if len(sp) != 11 or not all(sp[i][1] - sp[i][0] <= 3 for i in (2, 5, 8)):
        raise UIError(f"The player timecode does not look like HH:MM:SS:FF ({len(sp)} glyphs); "
                      "open a project and retry.")
    height = box[3] - box[1]
    tpl: dict[str, list[np.ndarray]] = {"0": [ink[:, sp[-1][0]:sp[-1][1]]], ":": [ink[:, sp[2][0]:sp[2][1]]]}
    for i in (0, 1, 3):
        tpl["0"].append(ink[:, sp[i][0]:sp[i][1]])
    fps = fps or _project_fps()
    n_done = 0
    for f in range(1, fps + 13):
        _act("nextFrame")
        time.sleep(0.12)
        img, box2 = _tc_now()
        if box2 is None or box2[3] - box2[1] != height:
            raise UIError("The timecode changed shape while learning its digits.")
        ink = _ink(img, box2)
        if f <= 9:
            sp = _spans(ink)
            if len(sp) != 11:
                raise UIError("The timecode changed shape while learning its digits.")
            tpl[str(f)] = [ink[:, sp[-1][0]:sp[-1][1]]]
            continue
        exp = _tc_text(f, fps)
        res = _decode(img, box2, tpl, expect=exp)
        if res and res[2] < 0.35:
            n_done = f
            for ch, crop in zip(exp, res[1]):
                if min(_diff(crop, t) for t in tpl[ch]) > 0.06 and len(tpl[ch]) < 8:
                    tpl[ch].append(crop)
    _act("locateFirstFrame")
    _save_glyphs(height, tpl)
    return {"ok": True, "height": height, "samples": {k: len(v) for k, v in tpl.items()}, "frames": n_done}


def progress_raw(img, box, tpl) -> tuple[str, float] | None:
    res = _decode(img, box, tpl)
    if not res:
        return None
    return res[0], res[2]


def progress() -> tuple[str, int] | None:
    """Player timecode 'HH:MM:SS:FF' (None when no editor / timecode is visible)."""
    try:
        img, box = _tc_now()
    except UIError:
        return None
    if box is None:
        return None
    tpl = _load_glyphs(box[3] - box[1])
    if tpl is None:
        learn_timecode()
        img, box = _tc_now()
        if box is None:
            return None
        tpl = _load_glyphs(box[3] - box[1])
        if tpl is None:
            return None
    res = progress_raw(img, box, tpl)
    if not res or res[1] > 0.5:
        return None
    return res[0], 0


def _frames(tc: str, fps: int) -> int:
    h, m, s, f = (int(x) for x in tc.split(":"))
    return ((h * 60 + m) * 60 + s) * fps + f


# ------------------------------------------------------------------ timeline ruler / playhead (pixels)
def _playhead(img) -> tuple[int, int] | None:
    """(x, ruler_y) of the timeline playhead: the longest vertical light-grey line in the timeline area; its top
    (the handle) sits on the time ruler."""
    a = np.asarray(img).astype(np.int16)
    H, W, _ = a.shape
    top = int(H * AREAS["timeline"][1])
    sub = a[top:]
    grey = (sub.max(2) - sub.min(2) < 12) & (sub.min(2) > 110)
    counts = grey.sum(0)
    best_x, best_len, best_top = None, 0, 0
    for x in np.argsort(counts)[::-1][:12]:
        col = grey[:, x]
        idx = np.where(col)[0]
        if not len(idx):
            continue
        parts = np.split(idx, np.where(np.diff(idx) > 3)[0] + 1)
        p = max(parts, key=len)
        if len(p) > best_len:
            best_x, best_len, best_top = int(x), len(p), int(p[0])
    if best_x is None or best_len < H * 0.12:
        return None
    return best_x, top + best_top + 5


_CAL: dict[str, Any] = {}


def seek(time_s: float, fps: float, fit: bool = True, dismiss_popups_on_stuck: bool = True) -> dict[str, Any]:
    """Move the playhead to time_s (exact frame): zoom the timeline to fit (CapCut's shortcut), click the ruler at
    the x worked out from the first / last frame's playhead positions, then step frames with the arrow keys
    (Shift+arrow for big steps) until the player timecode shows the target."""
    ifps = int(round(fps))
    target = int(round(time_s * fps))
    recover_popups("seek", automatic=dismiss_popups_on_stuck)
    ed, _ = _editor_img()
    if fit:
        _act("quicklyAdjustZoomFit")
        time.sleep(0.4)

    def now() -> int:
        p = progress()
        if p is None and recover_popups("seek", automatic=dismiss_popups_on_stuck):
            p = progress()
        if p is None:
            raise UIError("Cannot read the player timecode." + _popup_hint())
        return _frames(p[0], ifps)

    def settle(prev: int | None, wait: float = 1.0) -> int:
        t0 = time.time()
        time.sleep(0.06)
        f = now()
        while prev is not None and f == prev and time.time() - t0 < wait:
            time.sleep(0.06)
            f = now()
        return f

    key_ = f"{ed['x']},{ed['y']},{ed['width']},{ed['height']}|{open_project_folder()}|{ifps}"
    cal = _CAL.get(key_)
    if cal is None or fit:
        _act("locateFirstFrame")
        f0 = settle(None)
        ph0 = _playhead(iw.grab(ed["handle"]))
        _act("locateLastFrame")
        last = settle(f0)
        ph1 = _playhead(iw.grab(ed["handle"]))
        cal = {"last": last, "x0": ph0[0] if ph0 else None, "x1": ph1[0] if ph1 else None,
               "ruler_y": (ph0 or ph1 or (None, None))[1], "big": _CAL.get("big")}
        _CAL[key_] = cal
        cur = last
    else:
        cur = now()
    last = cal["last"]
    target = max(0, min(target, last))
    if target == 0:
        _act("locateFirstFrame")
        cur = settle(cur)
    elif target == last:
        _act("locateLastFrame")
        cur = settle(cur)
    elif cal["x0"] is not None and cal["x1"] is not None and cal["x1"] > cal["x0"] and cal["ruler_y"]:
        x = cal["x0"] + (cal["x1"] - cal["x0"]) * target / max(1, last)
        click_abs(ed["x"] + x, ed["y"] + cal["ruler_y"], target=ed["handle"])
        cur = settle(cur)
    deadline = time.time() + 60
    stuck = 0
    while cur != target and time.time() < deadline:
        d = target - cur
        big = cal.get("big") or 0
        if big > 1 and abs(d) >= big:
            n = min(abs(d) // big, 100)
            _act("largeNextFrame" if d > 0 else "largePreFrame", repeat=n)
        elif big == 0 and abs(d) >= 20:  # measure the big step once
            _act("largeNextFrame" if d > 0 else "largePreFrame")
            new = settle(cur)
            cal["big"] = _CAL["big"] = abs(new - cur) or 1
            stuck = 0 if new != cur else stuck + 1
            cur = new
            continue
        else:
            _act("nextFrame" if d > 0 else "prevFrame", repeat=min(abs(d), 100))
        new = settle(cur)
        stuck = stuck + 1 if new == cur else 0
        if stuck >= 2:
            break
        cur = new
    p = progress()
    return {"timecode": p[0] if p else None, "frame": cur, "target_frame": target, "exact": cur == target}


# ------------------------------------------------------------------ player frame
def _player_image():
    ed, img = _editor_img()
    W, H = img.size
    x0, y0, x1, y1 = AREAS["player"]
    box = (int(W * x0), int(H * y0), int(W * x1), int(H * y1))
    tc = _tc_box(img)
    if tc:  # the panel ends just under the control bar
        box = (box[0], box[1], box[2], min(H, tc[3] + 14))
    return img.crop(box), {"window": {k: ed[k] for k in ("title", "x", "y", "width", "height")}}


def player_frame(aspect: float):
    """The player's video canvas at full resolution (rulers / panel removed). info['cropped'] False when the
    canvas could not be found."""
    img, info = _player_image()
    tc = _tc_box(iw.grab(_one_kind("editor")["handle"]))
    if tc:  # leave the control bar out of the canvas search
        img = img.crop((0, 0, img.width, max(1, img.height - 40)))
    rect = _canvas_rect(img, aspect)
    info["cropped"] = bool(rect)
    if rect:
        img = img.crop(rect)
    return img.convert("RGB"), info


# ------------------------------------------------------------------ export
# CapCut keeps the Export dialog's choices in the registry and fills the dialog from there when it opens:
# HKCU\Software\Bytedance\CapCut\Modules\Export (Resolution 1080P, CodeRate Custom, CustomBitRate 25000,
# codec H.264, Format mov, FrameRate, ExportPath C:/Users/.../Downloads). The output folder is read from there,
# and settings that differ are written there before the dialog opens (the same values the dialog would save).
_EXPORT_KEY = r"Software\Bytedance\CapCut\Modules\Export"
# FrameRate is left alone: the dialog shows the project's frame rate whatever the registry says (13/12/2026,
# registry 24, dialog 30fps on a 30 fps project).
_PREF_NAMES = {"resolution": "Resolution", "bitrate": "CodeRate", "codec": "codec", "format": "Format",
               "kbps": "CustomBitRate"}
# dialog layout (fractions of the Export window's client area, CapCut 10.0, 720 x 663 at 100 %)
_NAME_FIELD = (0.81, 0.151)
_EXPORT_BTN = (0.817, 0.958)


def export_prefs() -> dict[str, Any]:
    import winreg
    out: dict[str, Any] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _EXPORT_KEY) as k:
            i = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(k, i)
                except OSError:
                    break
                out[name] = val
                i += 1
    except OSError:
        pass
    return out


def export_folder() -> Path:
    p = str(export_prefs().get("ExportPath") or "").strip()
    return Path(p) if p else Path.home() / "Videos"


def _pref_value(key_: str, v: Any) -> str:
    v = str(v)
    if key_ == "fps":
        v = v.lower().removesuffix("fps")
    return v


def _prefs_to_set(settings: dict[str, Any]) -> dict[str, str]:
    cur = export_prefs()
    want: dict[str, str] = {}
    for k, reg in _PREF_NAMES.items():
        if settings.get(k) in (None, ""):
            continue
        v = _pref_value(k, settings[k])
        if str(cur.get(reg, "")).lower() != v.lower():
            want[reg] = v
    return want


def _write_prefs(values: dict[str, str]) -> None:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _EXPORT_KEY, 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as k:
            for name, v in values.items():
                try:
                    kind = winreg.QueryValueEx(k, name)[1]
                except OSError:
                    kind = winreg.REG_SZ
                winreg.SetValueEx(k, name, 0, kind, int(v) if kind == winreg.REG_DWORD else v)
    except OSError as e:
        raise UIError(f"Could not save the export settings for CapCut ({e}).") from e


def _type_ascii(text: str, target: int) -> None:
    """Type the temp name with real key presses: only letters that Vietnamese Telex / VNI input methods leave
    alone ('mcp') and digits."""
    for ch in text:
        if not (ch.isdigit() or ch in "mcp"):
            raise UIError("internal: export temp names must be 'mcp' + digits")
        iw.key(ch, target=target, interval=0.02)


def _held(path: Path) -> bool:
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    h = k32.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)  # GENERIC_READ, no sharing
    if h in (None, ctypes.c_void_p(-1).value):
        return True
    k32.CloseHandle(ctypes.c_void_p(h))
    return False


def _open_export_window(dismiss_popups_on_stuck: bool) -> dict[str, Any]:
    exp = _one_kind("export")
    if exp:
        return exp
    seen: dict[str, Any] = {}
    for attempt in range(2):
        recover_popups("open export dialog", automatic=dismiss_popups_on_stuck, max_rounds=3)
        if not in_editor():
            raise UIError("No project is open in CapCut's editor." + _popup_hint())
        _act("exportVideo")
        t0 = next_popup_check = time.time()
        while time.time() - t0 < 12:
            exp = _one_kind("export")
            if exp:
                time.sleep(1.2)  # the dialog fills in its fields a moment after it appears
                return _one_kind("export") or exp
            if time.time() >= next_popup_check:
                # e.g. CapCut's alert for a project with nothing to export: report it instead of a timeout
                _popup_watch("open export dialog", dismiss_popups_on_stuck, seen)
                next_popup_check = time.time() + 1.0
            time.sleep(0.2)
    raise UIError(f"The export dialog did not open. Visible windows: {', '.join(_window_titles()) or 'none'}."
                  + _popup_hint())


def export_open_project(settings: dict[str, Any], temp_name: str, timeout: float,
                        dismiss_popups_on_stuck: bool = True) -> dict[str, Any]:
    """Run CapCut's Export on the open project: settings go into CapCut's saved export choices, the name field
    gets a temp name, Export is clicked, and the file in CapCut's export folder is watched until it is written
    and released. Returns {file, seconds, unchanged_settings}."""
    project = Path(open_project_folder() or "").name
    want = _prefs_to_set(settings)
    if want:
        close_export_dialog()  # the dialog reads the saved choices when it opens
        _write_prefs(want)
    unchanged = [k for k, reg in _PREF_NAMES.items() if settings.get(k) not in (None, "") and reg not in want]
    if settings.get("fps"):
        unchanged.append("fps")  # CapCut exports at the project's frame rate (QC compares the result)
    exp = _open_export_window(dismiss_popups_on_stuck)
    if project and exp["title"] not in (f"Export-{project}", "Export"):
        close_export_dialog()
        raise UIError(f"The export window is for '{exp['title'].removeprefix('Export-')}', not '{project}'.")
    folder = export_folder()
    fmt = str(settings.get("format") or export_prefs().get("Format") or "mp4").lower()
    target = folder / f"{temp_name}.{fmt}"
    h = exp["handle"]
    try:
        x, y, w, hh = iw._client_rect(h)
        nx, ny = x + w * _NAME_FIELD[0], y + hh * _NAME_FIELD[1]
        field = (int(w * 0.64), int(hh * 0.13), int(w * 0.98), int(hh * 0.172))
        for attempt in range(2):
            before_img = np.asarray(iw.grab(h).crop(field)).astype(np.int16)
            click_abs(nx, ny, target=h)
            time.sleep(0.3)
            iw.key("ctrl+a", target=h)
            _type_ascii(temp_name, h)
            time.sleep(0.5)
            after_img = np.asarray(iw.grab(h).crop(field)).astype(np.int16)
            if np.abs(after_img - before_img).max() > 60:
                break
        else:
            raise UIError("Could not type the export name into CapCut's Export window." + _popup_hint())
        before = set(folder.glob(f"{temp_name}*")) if folder.is_dir() else set()
        rect0 = iw._client_rect(h)
        recover_popups("start export", automatic=dismiss_popups_on_stuck)
        click_abs(x + w * _EXPORT_BTN[0], y + hh * _EXPORT_BTN[1], target=h)
    except PopupBlocked:
        raise  # leave the dialog and the popup as they are for the user to resolve
    except UIError:
        close_export_dialog()
        raise
    # When the render is done CapCut swaps the form for its share page (another size, same window) and keeps the
    # file open while that page shows. Done = the file has data and the page changed (or the window is gone).
    t0 = time.time()
    last_popup_check, missing, started = t0, 0, False
    while time.time() - t0 < timeout:
        time.sleep(0.4 if time.time() - t0 < 30 else 1.5)
        made = target if target.exists() else next((p for p in folder.glob(f"{temp_name}*.{fmt}")
                                                     if p not in before), None)
        alive = bool(iw.user32.IsWindow(h)) and bool(iw.user32.IsWindowVisible(h))
        size = made.stat().st_size if made is not None else 0
        started = started or made is not None
        if size > 0 and (not alive or iw._client_rect(h) != rect0):
            seconds = round(time.time() - t0, 1)
            if alive:
                close_export_dialog()
            t1 = time.time()
            while _held(made) and time.time() - t1 < 10:
                time.sleep(0.3)
            return {"file": str(made), "seconds": seconds, "unchanged_settings": unchanged}
        if not alive:
            missing += 1
            if missing >= 6:
                other = [p.name for p in folder.glob(f"*.{fmt}") if p.stat().st_mtime > t0 - 1]
                raise UIError("The export window closed before the export finished (cancelled or an error)."
                              + (f" CapCut wrote {', '.join(other)} instead." if other else "") + _popup_hint())
        else:
            missing = 0
        if time.time() - last_popup_check >= 4.0:
            last_popup_check = time.time()
            recover_popups("render export", automatic=dismiss_popups_on_stuck)
        if not started and alive and time.time() - t0 > 30 and iw._client_rect(h) == rect0:
            close_export_dialog()
            raise UIError(f"CapCut did not start exporting (no file appeared in {folder}).{_popup_hint()}")
    raise UIError(f"Export did not finish within {timeout:.0f} s (it may still be running in CapCut)." + _popup_hint())
