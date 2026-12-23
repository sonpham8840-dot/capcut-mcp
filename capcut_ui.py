"""Drive CapCut's UI (scroll, capture, clicks, keys, accessibility) through CapCutHelper.app.

CapCut ignores ordinary synthetic mouse-wheel events (tested 19/11/2026: background and foreground,
computer-use and Quartz, line and pixel units, plus Page Down / arrow keys). The helper posts
trackpad-style (continuous, phased) scroll events, which needs macOS permissions granted to the helper app.
"""

from __future__ import annotations

import json
import re
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
LEGACY = HERE / "CapCutHelper-legacy.app"  # the v1 one-shot helper (25/11/2026), kept while v2 lacks permissions
HELPER = LEGACY
CAPCUT_BUNDLE = "com.lemon.lvoverseas"
SHOTS = Path(tempfile.gettempdir()) / "capcut-mcp-ui"

# Default CapCut 9.9 editor layout, as fractions of the main window (x0, y0, x1, y1).
# Measured on the default layout; if the user dragged the dividers, pass x/y explicitly.
AREAS: dict[str, tuple[float, float, float, float]] = {
    "window": (0.0, 0.0, 1.0, 1.0),
    "toolbar": (0.0, 0.02, 0.24, 0.055),         # Media / Audio / Text / Stickers / Effects ... tabs
    "media": (0.05, 0.055, 0.235, 0.54),        # library: media, stickers, effects, transitions, filters...
    "library_categories": (0.0, 0.055, 0.05, 0.54),
    "player": (0.235, 0.025, 0.84, 0.54),       # center player (preview canvas + controls)
    "properties": (0.84, 0.025, 1.0, 0.54),     # right-hand inspector (Video / Audio / Text / Speed ...)
    "timeline": (0.0, 0.545, 1.0, 0.99),        # full-width bottom timeline
}


class UIError(Exception):
    pass


# CapCut builds the UI tools were checked on end to end (capcut_ui_selfcheck). Accessibility ids, the player
# timecode, the Export dialog and the popups can change in any update; add a build here after the self-check passes.
TESTED_CAPCUT = {"9.9.0", "9.9.7-beta1", "10.0.7-beta1"}
CAPCUT_APP = Path("/Applications/CapCut.app")


def capcut_version() -> str | None:
    """CapCut's build (CFBundleVersion, e.g. 9.9.7-beta1; the short version string lags behind on betas)."""
    import plistlib
    try:
        with open(CAPCUT_APP / "Contents" / "Info.plist", "rb") as f:
            info = plistlib.load(f)
    except (OSError, ValueError):
        return None
    return str(info.get("CFBundleVersion") or info.get("CFBundleShortVersionString") or "") or None


class PopupBlocked(UIError):
    def __init__(self, stage: str, popups: list[dict[str, Any]]):
        self.stage = stage
        self.popups = popups
        title = popups[0].get("title") or popups[0].get("role") or "untitled popup"
        super().__init__(f"CapCut is blocked during {stage}: {title}. Resolve the popup before retrying.")


def error_result(exc: Exception) -> dict[str, Any]:
    out = {"error": str(exc)}
    if isinstance(exc, PopupBlocked):
        out.update(error_code="CAPCUT_POPUP_BLOCKED", stage=exc.stage, popups=exc.popups,
                   next_action="Inspect with capcut_dismiss_popups(dry_run=true) or resolve it in CapCut, then retry.")
        if exc.stage == "render export":
            out["next_action"] = "Resolve the popup in CapCut and check whether the current render completes before retrying."
    return out


HELPER_ONE = HERE / "CapCutHelper.app"   # merged helper (22/11/2026): every command, one set of permissions
_NO_PERM = ("has no Accessibility permission", "has no Screen Recording permission")


def _launch(app: Path, cmd: tuple[str, ...], timeout: float, tag: str) -> dict[str, Any]:
    name = app.stem
    SHOTS.mkdir(parents=True, exist_ok=True)
    out = SHOTS / f"{tag}-{time.time_ns()}.json"
    try:
        for attempt in range(3):  # `open -W` sometimes fails with "Unable to block" when the helper exits fast
            r = subprocess.run(["/usr/bin/open", "-W", "-n", "-g", "-a", str(app), "--args", str(out), *cmd],
                               timeout=timeout, capture_output=True)
            if r.returncode == 0 or out.exists():
                break
            if b"Unable to block" not in r.stderr or attempt == 2:
                raise subprocess.CalledProcessError(r.returncode, r.args, r.stdout, r.stderr)
            time.sleep(0.3)
    except subprocess.TimeoutExpired as e:
        raise UIError(f"{name} timed out after {timeout}s") from e
    except subprocess.CalledProcessError as e:
        raise UIError(f"Could not launch {name}: {e.stderr.decode(errors='replace')[:300]}") from e
    if not out.exists():
        raise UIError(f"{name} returned no result.")
    res = json.loads(out.read_text())
    out.unlink(missing_ok=True)
    return res


SOCK = SHOTS / "helper.sock"
DAEMON_IDLE_S = 600


def _sock_request(cmd: tuple[str, ...], timeout: float) -> dict[str, Any]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
        c.settimeout(timeout)
        c.connect(str(SOCK))
        c.sendall((json.dumps(list(cmd)) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            part = c.recv(1 << 20)
            if not part:
                break
            buf += part
    if not buf:
        raise OSError("helper closed the connection")
    return json.loads(buf)


def _start_daemon() -> None:
    """Start CapCutHelper in resident mode (through `open`, so macOS sees the helper app itself as responsible
    for the events and screenshots and applies its own permissions)."""
    SHOTS.mkdir(parents=True, exist_ok=True)
    SOCK.unlink(missing_ok=True)
    subprocess.run(["/usr/bin/open", "-n", "-g", "-a", str(HELPER_ONE), "--args", "serve", str(SOCK),
                    str(DAEMON_IDLE_S)], capture_output=True, timeout=20)
    t0 = time.time()
    while time.time() - t0 < 8:
        if SOCK.exists():
            try:
                if _sock_request(("ping",), 3).get("ok"):
                    return
            except OSError:
                pass
        time.sleep(0.05)
    raise UIError("CapCutHelper did not start in resident mode.")


def _daemon(cmd: tuple[str, ...], timeout: float) -> dict[str, Any]:
    """One command on the resident helper (started on first use, exits after DAEMON_IDLE_S idle)."""
    try:
        return _sock_request(cmd, timeout)
    except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError, BrokenPipeError):
        _start_daemon()  # not running (first use, idle exit, crash): start it and send again
        return _sock_request(cmd, timeout)


def _helper(cmd: tuple[str, ...], timeout: float, old: Path, tag: str) -> dict[str, Any]:
    """Run a command on CapCutHelper.app in resident mode (no app launch per command; one launch per command if
    that fails). While v2 still lacks a permission, the v1 copy that has it (CapCutHelper-legacy.app) runs the
    command, so nothing breaks during the switch."""
    apps = [a for a in (HELPER_ONE, old) if a.exists()]
    if not apps:
        raise UIError(f"Helper app missing: {HELPER_ONE}. Build it from helper/ (see INSTALL.md).")
    res: dict[str, Any] = {}
    for app in apps:
        if app == HELPER_ONE:
            try:
                res = _daemon(cmd, timeout)
            except (OSError, UIError, ValueError):
                res = _launch(app, cmd, timeout, tag)
        else:
            res = _launch(app, cmd, timeout, tag)
        if res.get("ok") or not any(p in str(res.get("error", "")) for p in _NO_PERM):
            break
    if not res.get("ok"):
        raise UIError(res.get("error", "CapCut helper failed."))
    return res


def _run(*cmd: str, timeout: float = 30) -> dict[str, Any]:
    return _helper(cmd, timeout, HELPER, "res")


def status() -> dict[str, Any]:
    return _run("status")


def request_permissions() -> dict[str, Any]:
    return _run("request")


def area_box(area: str) -> tuple[float, float, float, float]:
    key = area.strip().lower()
    if key not in AREAS:
        raise UIError(f"Unknown area '{area}'. Use: {', '.join(AREAS)}.")
    return AREAS[key]


def front_app() -> str:
    """Bundle id of the app in front (no permission needed)."""
    try:
        asn = subprocess.run(["/usr/bin/lsappinfo", "front"], capture_output=True, text=True, timeout=5).stdout.strip()
        info = subprocess.run(["/usr/bin/lsappinfo", "info", "-only", "bundleid", asn],
                              capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    m = re.search(r'bundleID="([^"]+)"', info)
    return m.group(1) if m else ""


def scroll(direction: str, amount: float, area: str, x: float | None, y: float | None,
           style: str, activate: bool, restore_focus: bool = True,
           dismiss_popups: bool = True) -> dict[str, Any]:
    d = direction.strip().lower()
    vec = {"down": (0, 1), "up": (0, -1), "right": (1, 0), "left": (-1, 0)}.get(d)
    if vec is None:
        raise UIError("direction must be up, down, left or right.")
    if amount <= 0:
        raise UIError("amount must be > 0 (points).")
    if style not in ("trackpad", "wheel", "both"):
        raise UIError("style must be trackpad, wheel or both.")
    x0, y0, x1, y1 = area_box(area)
    fx = x if x is not None else (x0 + x1) / 2
    fy = y if y is not None else (y0 + y1) / 2
    if not (0 <= fx <= 1 and 0 <= fy <= 1):
        raise UIError("x and y are fractions of the CapCut window, 0..1 from the top-left.")
    dismissed = recover_popups("scroll", automatic=dismiss_popups)
    previous = front_app() if (activate and restore_focus) else ""
    res = _run("scroll", f"{fx:.4f}", f"{fy:.4f}", str(vec[0] * amount), str(vec[1] * amount), style,
               "1" if activate else "0")
    res.pop("frontmost", None)
    if previous and previous != CAPCUT_BUNDLE:
        time.sleep(0.15)  # let CapCut finish the scroll before it loses focus
        subprocess.run(["/usr/bin/open", "-b", previous], capture_output=True, timeout=10)
        res["focus_returned_to"] = previous
    if dismissed:
        res["dismissed_popups"] = dismissed
    res.update(direction=d, amount=amount, area=area if x is None and y is None else "point", at={"x": round(fx, 3), "y": round(fy, 3)})
    return res


def capture(area: str | None = None, max_size: int = 1600) -> tuple[Path, dict[str, Any]]:
    SHOTS.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - 3600  # keep only the last hour of screenshots
    for old in SHOTS.glob("capcut-*.jpg"):
        if old.stat().st_mtime < cutoff:
            old.unlink(missing_ok=True)
    png = SHOTS / f"capcut-{time.strftime('%H%M%S')}-{time.time_ns() // 1000 % 1000000:06d}.png"
    res = _run("capture", str(png))
    info: dict[str, Any] = {"window": res.get("window")}
    if area and area != "window":
        x0, y0, x1, y1 = _player_box(res.get("window")) if area.strip().lower() == "player" else area_box(area)
        w, h = _png_size(png)
        cw, ch = max(1, int((x1 - x0) * w)), max(1, int((y1 - y0) * h))
        subprocess.run(["/usr/bin/sips", "-c", str(ch), str(cw), "--cropOffset", str(int(y0 * h)), str(int(x0 * w)),
                        str(png)], check=True, capture_output=True)
        info["area"] = area
        info["area_box"] = {"x0": x0, "y0": y0, "x1": x1, "y1": y1}
    if max(_png_size(png)) > max_size:  # only shrink; sips -Z would also enlarge small crops
        subprocess.run(["/usr/bin/sips", "-Z", str(max_size), str(png)], check=True, capture_output=True)
    info["size"] = dict(zip(("width", "height"), _png_size(png)))
    jpg = png.with_suffix(".jpg")
    subprocess.run(["/usr/bin/sips", "-s", "format", "jpeg", "-s", "formatOptions", "80", str(png), "--out", str(jpg)],
                   check=True, capture_output=True)
    png.unlink(missing_ok=True)
    info["path"] = str(jpg)
    return jpg, info


def _png_size(p: Path) -> tuple[int, int]:
    out = subprocess.run(["/usr/bin/sips", "-g", "pixelWidth", "-g", "pixelHeight", str(p)],
                         check=True, capture_output=True, text=True).stdout
    vals = [int(line.split(":")[1]) for line in out.splitlines() if "pixel" in line]
    return vals[0], vals[1]


# ------------------------------------------------------------------ clicks / keys (CapCutClickHelper.app)
# Old second helper, only used as a fallback if it still exists (merged into CapCutHelper.app on 22/11/2026).
CLICK_HELPER = LEGACY


def _click_run(*cmd: str, timeout: float = 30) -> dict[str, Any]:
    return _helper(cmd, timeout, CLICK_HELPER, "click")


def click_status() -> dict[str, Any]:
    return _click_run("status")


def click_request() -> dict[str, Any]:
    return _click_run("request")


class FocusError(UIError):
    pass


def ensure_front(wait: float = 3.0) -> None:
    """Make sure CapCut is the app in front before a click or key press goes out. The helper's own activation can
    be refused or undone by another app that takes focus back (Antigravity did, between the steps of an export,
    27/11/2026); synthetic clicks and keys then land in that app (a cmd+a + typing into an editor!). So check,
    bring CapCut forward through LaunchServices if needed, and refuse to send anything if it does not come."""
    if front_app() == CAPCUT_BUNDLE:
        return
    if not capcut_pids():
        raise FocusError("CapCut is not running.")
    t0 = time.time()
    tries = 0
    while time.time() - t0 < wait:
        if tries < 3 and (tries == 0 or time.time() - t0 > tries * 1.0):
            subprocess.run(["/usr/bin/open", "-b", CAPCUT_BUNDLE], capture_output=True, timeout=10)
            tries += 1
        time.sleep(0.1)
        if front_app() == CAPCUT_BUNDLE:
            time.sleep(0.15)  # let its windows come up over the other app's
            return
    raise FocusError(f"CapCut could not be brought to the front ('{front_app() or '?'}' keeps focus), so nothing "
                     "was clicked or typed. Leave CapCut in front (do not use another app) while the tool runs, "
                     "then retry.")


def _with_focus(fn, restore: bool):
    previous = front_app() if restore else ""
    ensure_front()
    try:
        return fn()
    finally:
        if previous and previous != CAPCUT_BUNDLE:
            time.sleep(0.15)
            subprocess.run(["/usr/bin/open", "-b", previous], capture_output=True, timeout=10)


def click(fx: float, fy: float, button: str = "left", count: int = 1, restore_focus: bool = False) -> dict[str, Any]:
    if not (0 <= fx <= 1 and 0 <= fy <= 1):
        raise UIError("x and y are fractions of the CapCut window, 0..1 from the top-left.")
    return _with_focus(lambda: _click_run("click", f"{fx:.5f}", f"{fy:.5f}", button, str(count), "1"), restore_focus)


def click_abs(x: float, y: float, button: str = "left", count: int = 1, restore_focus: bool = False) -> dict[str, Any]:
    return _with_focus(lambda: _click_run("click_abs", f"{x:.1f}", f"{y:.1f}", button, str(count), "1"), restore_focus)


def key(combo: str, restore_focus: bool = False) -> dict[str, Any]:
    return _with_focus(lambda: _click_run("key", combo, "1"), restore_focus)


def type_text(text: str, restore_focus: bool = False) -> dict[str, Any]:
    return _with_focus(lambda: _click_run("type", text, "1", timeout=60), restore_focus)


def ax(filter_text: str = "", depth: int = 30) -> list[dict[str, Any]]:
    return _click_run("ax", str(depth), filter_text, timeout=60)["elements"]


def capcut_pids() -> list[int]:
    out = subprocess.run(["/usr/bin/pgrep", "-x", "CapCut"], capture_output=True, text=True).stdout.split()
    return [int(p) for p in out]


def _capcut_windows() -> list[dict[str, Any]]:
    try:
        return _click_run("windows").get("windows", [])
    except UIError:
        return []


def _window_titles() -> list[str]:
    return [str(w.get("title") or "").strip() for w in _capcut_windows()
            if w.get("on_screen") and str(w.get("title") or "").strip()]


_POPUP_TITLES = ("link media", "version update", "media lost", "relink")

_BLOCKED_BUTTON_RE = re.compile(
    r"(?<!\w)(?:"
    r"delete|remove|discard|overwrite|replace|update\s+now|install|upgrade|"
    r"subscribe|purchase|buy|pay|sign\s+in|log\s+in|login|log\s+out|logout|"
    r"reset|clear\s+all|relink|locate|"
    r"xoá|xóa|cập\s+nhật|nâng\s+cấp|mua|đăng\s+nhập|đăng\s+xuất|ghi\s+đè|thay\s+thế|liên\s+kết"
    r")(?!\w)",
    re.IGNORECASE,
)
_SAFE_P0_TOKENS = (
    "automationclosebtn", "automationcancel", "closebtn", "close_btn",
    "btn_close", "cancelbtn", "cancel_btn", "dialog_close", "modal_close",
)
_SAFE_P1_RE = re.compile(
    r"^(?:cancel|close|not\s+now|later|remind\s+me\s+later|skip|skip\s+this\s+version|"
    r"no[\s,]+thanks|dismiss|ignore|don['’]t\s+remind(?:\s+me)?|do\s+not\s+remind|"
    r"maybe\s+later|hủy|huỷ|đóng|để\s+sau|bỏ\s+qua|không|lúc\s+khác)$",
    re.IGNORECASE,
)
_LOADING_RE = re.compile(r"loadingtext|being\s+loaded|wait\s+a\s+minute|^loading|đang\s+tải", re.IGNORECASE)


def _is_loading_overlay(c: dict[str, Any]) -> bool:
    """A CapCut loading screen (texts only, no real buttons), not a popup to dismiss."""
    texts = [t for t in (c.get("texts") or []) if t and t != "PlayerPlayBtn"]
    labelled = [b for b in (c.get("buttons") or []) if b.get("label")]
    return bool(texts) and any(_LOADING_RE.search(t) for t in texts) and not labelled


def _is_player_overlay(candidate: dict[str, Any]) -> bool:
    """CapCut briefly exposes the player control as its own untitled window during editor load."""
    if candidate["role"] != "AXWindow" or candidate["title"]:
        return False
    labels = [*candidate["texts"], *(b["label"] for b in candidate["buttons"] if b["label"])]
    return bool(labels) and all(label.casefold() == "playerplaybtn" for label in labels)


def _is_export_settings(candidate: dict[str, Any]) -> bool:
    # Qt can expose the native Export controls as an untitled AXSheet. Judge by its own OK button: the listed texts
    # are capped, and on a text-heavy project the timeline's labels behind the dialog fill them (22/12/2026: the
    # dialog was taken for a popup and its Cancel pressed).
    labels = _all_labels(candidate)
    return "exportokbtn" in labels and bool({"exportfilenameinput", "exportfilenameinputbtn"} & labels)


def _is_export_sheet(candidate: dict[str, Any], boxes: list[dict[str, float]]) -> bool:
    """The Export dialog itself, on any page (settings, progress, finished): CapCut puts an "ExportDialog" element
    over the whole sheet. Its box lags a little when the page changes; a popup on top of it has another size."""
    return candidate["role"] in ("AXSheet", "AXDialog") and any(
        all(abs(candidate[k] - b[k]) <= 40 for k in ("x", "y", "w", "h")) for b in boxes)


def _is_export_finished(candidate: dict[str, Any]) -> bool:
    return "publish_pc_btn" in _all_labels(candidate)


def _all_labels(candidate: dict[str, Any]) -> set[str]:
    values = [*(candidate.get("all_texts") or candidate["texts"]), *(b["label"] for b in candidate["buttons"])]
    return {str(v).strip().casefold() for v in values if v}


def _may_pass(popup: dict[str, Any]) -> bool:
    """An untitled window with nothing of its own to answer (empty, or only the editor's controls behind it):
    CapCut draws such panels for a few seconds while a project loads."""
    return (popup["role"] == "AXWindow" and not popup["title"]
            and all(_BEHIND_POPUP_RE.match(b["label"]) for b in popup.get("buttons") or [] if b["label"])
            and not any(b.get("safe_priority") is not None for b in popup.get("buttons") or [])
            and all(_BEHIND_POPUP_RE.match(t) for t in popup.get("texts") or []))


def _blocking_render(popups: list[dict[str, Any]]) -> bool:
    """Whether one of these windows can stop a render. The finished page is closed by the render loop, and a panel
    CapCut draws for a few seconds needs no answer; the two can be up together (23/12/2026)."""
    return any(not (_is_export_finished(p) or _may_pass(p)) for p in popups)


def _is_export_title(title: str) -> bool:
    return title.startswith("Export-")


def _is_known_popup_title(title: str) -> bool:
    tl = title.lower()
    return tl in _POPUP_TITLES or ("link" in tl and "media" in tl) or "update" in tl


def _popup_sig(role: str, title: str, x: float, y: float, w: float, h: float) -> str:
    return f"{role}|{title.lower()}|{round(x / 20)}|{round(y / 20)}|{round(w / 20)}|{round(h / 20)}"


def _public_popups(popups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in popups:
        out.append({
            "role": p["role"],
            "title": p["title"],
            "box": {"x": round(p["x"], 1), "y": round(p["y"], 1), "w": round(p["w"], 1), "h": round(p["h"], 1)},
            "texts": list(p.get("texts") or []),
            "buttons": [b["label"] for b in (p.get("buttons") or []) if b.get("label")],
        })
    return out


def _popup_hint(allow_export: bool = False) -> str:
    try:
        popups = inspect_popups(allow_export=allow_export)
    except UIError:
        return ""
    if not popups:
        return ""
    parts: list[str] = []
    for p in popups[:3]:
        name = p["title"] or p["role"]
        snippets = [t[:80] for t in (p.get("texts") or [])[:2]]
        btns = [b["label"] for b in (p.get("buttons") or []) if b.get("label")][:6]
        seg = f"'{name}'"
        if snippets:
            seg += f" ({'; '.join(snippets)})"
        if btns:
            seg += f" [buttons: {', '.join(btns)}]"
        parts.append(seg)
    return " Blocking popup(s): " + "; ".join(parts) + "."


def inspect_popups(allow_export: bool = False) -> list[dict[str, Any]]:
    """Inspect visible blocking CapCut popups (secondary AXWindows, AXSheets, AXDialogs).

    Uses targeted AX queries so large main-window trees do not hit the helper's 4000-element cap.
    Skips the main CapCut window and skips Export dialogs when allow_export is False.
    """
    if not capcut_pids():
        return []

    win_cands: list[dict[str, Any]] = []
    sub_cands: list[dict[str, Any]] = []

    def _collect(filt: str, want_role: str, target: list[dict[str, Any]]) -> None:
        try:
            elems = ax(filt, 3 if want_role == "AXWindow" else 8)
        except UIError:
            return
        for e in elems:
            if e.get("role") != want_role:
                continue
            w, h = float(e.get("w") or 0), float(e.get("h") or 0)
            title = str(e.get("title") or "").strip()
            if w < 120 or h < 80:
                continue
            if want_role == "AXWindow" and not title and (w < 200 or h < 110):
                continue
            target.append({
                "role": want_role,
                "title": title,
                "x": float(e.get("x") or 0),
                "y": float(e.get("y") or 0),
                "w": w,
                "h": h,
                "desc": str(e.get("desc") or "").strip(),
                "id": str(e.get("id") or "").strip(),
            })

    _collect("axwindow", "AXWindow", win_cands)
    _collect("axsheet", "AXSheet", sub_cands)
    _collect("axdialog", "AXDialog", sub_cands)

    for w in _capcut_windows():
        if not w.get("on_screen"):
            continue
        ww, wh = float(w.get("width") or 0), float(w.get("height") or 0)
        if ww < 120 or wh < 80:
            continue
        wx, wy = float(w.get("x") or 0), float(w.get("y") or 0)
        wtitle = str(w.get("title") or "").strip()
        matched = False
        for c in win_cands:
            if (abs(c["x"] - wx) <= 12 and abs(c["y"] - wy) <= 12
                    and abs(c["w"] - ww) <= 12 and abs(c["h"] - wh) <= 12):
                matched = True
                if not c["title"] and wtitle:
                    c["title"] = wtitle
                break
        if not matched:
            win_cands.append({
                "role": "AXWindow",
                "title": wtitle,
                "x": wx,
                "y": wy,
                "w": ww,
                "h": wh,
                "desc": "",
                "id": "",
            })

    # Dedup any duplicate AXSheets / AXDialogs within 12 pt.
    dedup_sub: list[dict[str, Any]] = []
    for s in sub_cands:
        if any(
            d["role"] == s["role"]
            and abs(d["x"] - s["x"]) <= 12 and abs(d["y"] - s["y"]) <= 12
            and abs(d["w"] - s["w"]) <= 12 and abs(d["h"] - s["h"]) <= 12
            for d in dedup_sub
        ):
            continue
        dedup_sub.append(s)

    # Identify the main CapCut window: largest visible AXWindow >= 900x550 that is not an export/known popup.
    def _eligible_main(c: dict[str, Any], min_w: float, min_h: float) -> bool:
        t = c["title"]
        if c["w"] < min_w or c["h"] < min_h:
            return False
        if _is_export_title(t) or (t and _is_known_popup_title(t)):
            return False
        return True

    main_pool = [c for c in win_cands if _eligible_main(c, 900, 550) and c["title"] in ("", "CapCut")]
    if not main_pool:
        main_pool = [c for c in win_cands if _eligible_main(c, 900, 550)]
    if not main_pool and len(win_cands) == 1:
        only = win_cands[0]
        if _eligible_main(only, 700, 450) and only["title"] in ("", "CapCut"):
            main_pool = [only]
    main_win = max(main_pool, key=lambda c: c["w"] * c["h"]) if main_pool else None

    candidates: list[dict[str, Any]] = []
    for c in win_cands:
        if c is main_win:
            continue
        if not allow_export and _is_export_title(c["title"]):
            continue
        c["is_main"] = False
        candidates.append(c)

    for s in dedup_sub:
        dl = s["desc"].lower()
        il = s["id"].lower()
        if not allow_export and ("exportdialog" in dl or "exportdialog" in il or _is_export_title(s["title"])):
            continue
        s["is_main"] = False
        candidates.append(s)

    if allow_export:
        try:
            exp = _one("exportdialog")
        except UIError:
            exp = None
        if exp:
            ex, ey, ew, eh = float(exp["x"]), float(exp["y"]), float(exp["w"]), float(exp["h"])
            already = any(
                (_is_export_title(c["title"]) or "exportdialog" in (c.get("desc") or "").lower())
                or (abs(c["x"] - ex) <= 16 and abs(c["y"] - ey) <= 16 and abs(c["w"] - ew) <= 16 and abs(c["h"] - eh) <= 16)
                for c in candidates
            )
            if not already:
                candidates.append({
                    "role": str(exp.get("role") or "AXDialog"),
                    "title": str(exp.get("title") or "Export").strip() or "Export",
                    "x": ex, "y": ey, "w": ew, "h": eh,
                    "desc": str(exp.get("desc") or "").strip(),
                    "id": str(exp.get("id") or "").strip(),
                    "is_main": False,
                    "is_export": True,
                })

    if not candidates:
        return []

    # Enrich candidates with child buttons & static texts (one filtered query per role).
    raw_buttons: list[dict[str, Any]] = []
    seen_btn_keys: set[tuple[Any, ...]] = set()
    for filt, want in (("axbutton", "AXButton"), ("axclosebutton", "AXCloseButton")):
        try:
            items = ax(filt, 25)
        except UIError:
            items = []
        for e in items:
            if e.get("role") != want:
                continue
            bw, bh = float(e.get("w") or 0), float(e.get("h") or 0)
            if bw <= 0 or bh <= 0:
                continue
            bx, by = float(e.get("x") or 0), float(e.get("y") or 0)
            label = str(e.get("title") or e.get("desc") or e.get("value") or e.get("id") or "").strip()
            k = (want, round(bx), round(by), round(bw), round(bh), label)
            if k in seen_btn_keys:
                continue
            seen_btn_keys.add(k)
            raw_buttons.append({
                "label": label,
                "role": want,
                "id": str(e.get("id") or "").strip(),
                "desc": str(e.get("desc") or "").strip(),
                "title": str(e.get("title") or "").strip(),
                "x": bx, "y": by, "w": bw, "h": bh,
                "cx": bx + bw / 2, "cy": by + bh / 2,
            })

    raw_texts: list[dict[str, Any]] = []
    export_boxes: list[dict[str, float]] = []
    try:
        t_items = ax("axstatictext", 20)
    except UIError:
        t_items = []
    for e in t_items:
        if e.get("role") != "AXStaticText":
            continue
        tw, th = float(e.get("w") or 0), float(e.get("h") or 0)
        if tw <= 0 or th <= 0:
            continue
        tx, ty = float(e.get("x") or 0), float(e.get("y") or 0)
        txt = str(e.get("value") or e.get("title") or e.get("desc") or "").strip()
        if txt:
            if txt == "ExportDialog":
                export_boxes.append({"x": tx, "y": ty, "w": tw, "h": th})
            raw_texts.append({"text": txt[:120], "cx": tx + tw / 2, "cy": ty + th / 2})

    def _owner_index(cx: float, cy: float) -> int | None:
        hits = [
            (i, c["w"] * c["h"])
            for i, c in enumerate(candidates)
            if (c["x"] - 4 <= cx <= c["x"] + c["w"] + 4
                and c["y"] - 4 <= cy <= c["y"] + c["h"] + 4)
        ]
        if not hits:
            return None
        return min(hits, key=lambda item: item[1])[0]

    for c in candidates:
        c["texts"] = []
        c["all_texts"] = []
        c["buttons"] = []
        c["sig"] = _popup_sig(c["role"], c["title"], c["x"], c["y"], c["w"], c["h"])

    seen_texts_per_cand: dict[int, set[str]] = {i: set() for i in range(len(candidates))}
    for t in raw_texts:
        idx = _owner_index(t["cx"], t["cy"])
        if idx is None:
            continue
        candidates[idx]["all_texts"].append(t["text"])
        if len(candidates[idx]["texts"]) >= 12:
            continue
        if t["text"] not in seen_texts_per_cand[idx]:
            seen_texts_per_cand[idx].add(t["text"])
            candidates[idx]["texts"].append(t["text"])

    for b in raw_buttons:
        idx = _owner_index(b["cx"], b["cy"])
        if idx is not None:
            candidates[idx]["buttons"].append(b)

    # Drop tiny chromeless/empty overlay windows (no title, no texts, no buttons) that cannot be blocking modals,
    # and CapCut's own loading screens ("Interface is being loaded. Wait a minute."): they go away by themselves,
    # and pressing Escape at them can interrupt the project load.
    candidates = [
        c for c in candidates
        if (c["title"] or c["texts"] or c["buttons"] or (c["w"] >= 240 and c["h"] >= 120))
        and not (not _is_known_popup_title(c["title"]) and _is_loading_overlay(c))
        and not _is_player_overlay(c)
        # A finished Export dialog left open does block the editor, so it stays listed (its Close button is safe).
        and (allow_export or _is_export_finished(c)
             or not (_is_export_settings(c) or _is_export_sheet(c, export_boxes)))
    ]
    if not candidates:
        return []

    for c in candidates:
        for b in c["buttons"]:
            probe = " ".join(str(b.get(k) or "") for k in ("label", "title", "desc", "id"))
            b["blocked"] = bool(_BLOCKED_BUTTON_RE.search(probe))
            identifier = (b["id"] + " " + b["desc"]).lower()
            label = b["label"]
            if b["blocked"]:
                b["safe_priority"] = None
            elif _SAFE_P1_RE.fullmatch(label) or label.casefold() in _SAFE_P0_TOKENS or (
                    not label and (b["role"] == "AXCloseButton" or any(tok in identifier for tok in _SAFE_P0_TOKENS))):
                b["safe_priority"] = 0 if re.fullmatch(r"cancel|hủy|huỷ", label, re.I) else 1
            else:
                b["safe_priority"] = None

    return candidates


def _find_popup_titles() -> list[str]:
    return [p["title"] or (p["texts"][0] if p.get("texts") else p["role"]) for p in inspect_popups(allow_export=False)]


def _popup_identity(popup: dict[str, Any]) -> tuple:
    return (popup["sig"], tuple(popup.get("texts") or ()),
            tuple(b.get("label", "") for b in popup.get("buttons") or ()))


def _popup_top(popups: list[dict[str, Any]]) -> dict[str, Any]:
    # A sheet/dialog can be nested in a listed window. Prefer the most specific candidate.
    return min(popups, key=lambda p: (p["role"] not in ("AXSheet", "AXDialog"), p["w"] * p["h"]))


_BEHIND_POPUP_RE = re.compile(r"^(player|automation|project_config_)", re.IGNORECASE)
_PASSING_WAIT_S = 12.0  # how long recover_popups lets a panel of _may_pass go away by itself


def _escape_supported(popup: dict[str, Any]) -> bool:
    # Native Link media sometimes exposes no buttons. Its Cancel action is Escape.
    known = {"link media", "version update"}
    labels = {str(text).strip().casefold() for text in [popup["title"], *popup.get("texts", [])]}
    # CapCut 10.0.7 lists the editor's own player button (PlayerPlayBtn) under the Link media window; such
    # controls behind the popup are not choices in it.
    real = [b["label"] for b in popup["buttons"] if b["label"] and not _BEHIND_POPUP_RE.match(str(b["label"]))]
    return bool(known & labels) and not real


def dismiss_popups_detailed(
    max_rounds: int = 4,
    allow_export: bool = False,
    click_button: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Inspect popups and attempt one verified action per fresh snapshot."""
    popups = inspect_popups(allow_export=allow_export) if capcut_pids() else []
    if dry_run:
        return {"dismissed": [], "still_open": _public_popups(popups), "count": 0}
    dismissed = []
    if allow_export and click_button is None and capcut_pids() and _one("exportdialog") and close_export_dialog():
        dismissed.append({"title": "Export", "role": "AXDialog", "method": "close_export_dialog", "texts": []})
        popups = inspect_popups(allow_export=True)

    reason = None
    for _ in range(max(1, min(int(max_rounds), 10))):
        if not popups:
            break
        popup = _popup_top(popups)
        buttons = popup.get("buttons") or []
        if click_button is not None:
            matches = [b for b in buttons if (b.get("label") or "").strip().casefold()
                       == click_button.strip().casefold() and b.get("label")]
            if len(matches) != 1:
                reason = "The exact button label is missing or ambiguous."
                break
            button, method = matches[0], "click_button"
        else:
            safe = [b for b in buttons if b.get("safe_priority") is not None and not b.get("blocked")]
            button = min(safe, key=lambda b: b["safe_priority"]) if safe else None
            method = "button" if button else "escape"
            if button is None and not _escape_supported(popup):
                reason = "No verified dismiss action for this popup."
                break
        try:
            if button:
                click_abs(button["cx"], button["cy"])
            else:
                key("escape")
        except UIError as exc:
            reason = str(exc)
            break
        time.sleep(0.35)
        after = inspect_popups(allow_export=allow_export)
        old_identity = _popup_identity(popup)
        if any(_popup_identity(p) == old_identity for p in after):
            popups = after
            reason = "Popup stayed open after the dismiss action."
            break
        record = {"title": popup["title"], "role": popup["role"], "method": method,
                  "texts": list(popup.get("texts") or [])[:4]}
        if button:
            record["button"] = button["label"] or button["role"]
        dismissed.append(record)
        popups = after
        if click_button is not None:
            break
    return {"dismissed": dismissed, "still_open": _public_popups(popups), "count": len(dismissed),
            **({"reason": reason} if reason else {})}


def recover_popups(stage: str, automatic: bool = True, max_rounds: int = 2) -> list[str]:
    deadline = time.monotonic() + _PASSING_WAIT_S
    labels: list[str] = []
    while True:
        report = dismiss_popups_detailed(max_rounds=max_rounds, dry_run=not automatic)
        labels.extend(_dismissed_labels(report))
        if not report["still_open"]:
            return list(dict.fromkeys(labels))
        if time.monotonic() >= deadline or not all(_may_pass(p) for p in inspect_popups()):
            raise PopupBlocked(stage, report["still_open"])
        time.sleep(0.5)


def dismiss_popups(max_rounds: int = 3, allow_export: bool = False) -> list[str]:
    """Detect and dismiss blocking CapCut modal popups (e.g. 'Link media', 'Version update').
    Returns a list of dismissed popup titles/descriptions."""
    res = dismiss_popups_detailed(max_rounds=max_rounds, allow_export=allow_export)
    return _dismissed_labels(res)


def _dismissed_labels(res: dict[str, Any]) -> list[str]:
    labels: list[str] = []
    for d in res["dismissed"]:
        lbl = d.get("title") or (d["texts"][0] if d.get("texts") else d.get("role") or "popup")
        if lbl not in labels:
            labels.append(lbl)
    return labels


def quit_capcut(timeout: float = 40) -> dict[str, Any]:
    """Quit like CapCut > Quit (an Apple Event; CapCut saves the open project), then wait until it is gone.
    CapCut answers the event with 'User canceled (-128)' while it closes normally, so that error is ignored."""
    if not capcut_pids():
        return {"ok": True, "was_running": False}
    try:
        close_export_dialog()  # an open Export dialog makes CapCut ignore Quit
    except UIError:
        pass
    recover_popups("quit")
    subprocess.run(["/usr/bin/osascript", "-e", f'tell application id "{CAPCUT_BUNDLE}" to quit'],
                   capture_output=True, timeout=30)
    t0 = time.time()
    retry_stage = 0
    while capcut_pids() and time.time() - t0 < timeout:
        elapsed = time.time() - t0
        if (retry_stage == 0 and elapsed > min(4.0, timeout * 0.25)) or (
                retry_stage == 1 and elapsed > min(12.0, timeout * 0.55)):
            retry_stage += 1
            try:
                close_export_dialog()
            except UIError:
                pass
            recover_popups("quit", max_rounds=3)
            subprocess.run(["/usr/bin/osascript", "-e", f'tell application id "{CAPCUT_BUNDLE}" to quit'],
                           capture_output=True, timeout=30)
        time.sleep(0.2)
    if capcut_pids():
        wins = ", ".join(_window_titles()) or "none"
        hint = _popup_hint(allow_export=True)
        raise UIError(f"CapCut did not quit in time (a dialog may be asking something; check CapCut). "
                      f"Visible windows: {wins}.{hint}")
    # the process is gone, but LaunchServices still lists the app for a moment; an `open` sent then is dropped
    # (27/11/2026: relaunch right after Quit started nothing for 60 s). Wait until it has let go.
    t1 = time.time()
    while _ls_listed() and time.time() - t1 < 8:
        time.sleep(0.2)
    time.sleep(0.3)
    return {"ok": True, "was_running": True, "seconds": round(time.time() - t0, 1)}


def _ls_listed() -> bool:
    """LaunchServices still has a CapCut entry (running or quitting)."""
    try:
        out = subprocess.run(["/usr/bin/lsappinfo", "find", f"bundleid={CAPCUT_BUNDLE}"], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "ASN:" in out


def launch_capcut(timeout: float = 60, dismiss_popups_on_launch: bool = True,
                  project_name: str | None = None) -> dict[str, Any]:
    """Start CapCut in the background and wait for its home window."""
    def start() -> None:
        subprocess.run(["/usr/bin/open", "-g", "-b", CAPCUT_BUNDLE], capture_output=True, timeout=30)

    if not capcut_pids():
        start()
    t0 = time.time()
    seen = None
    sent, last_open = 1, time.time()
    dismissed: list[str] = []
    while time.time() - t0 < timeout:
        pids = capcut_pids()
        # `open` can be dropped (sent while the previous CapCut was still being torn down) and CapCut can exit
        # during start-up: with no process 6 s after the last open, send it again (at most 3 times in all)
        if not pids and time.time() - last_open > 6 and sent < 3:
            start()
            sent += 1
            last_open = time.time()
            seen = None
            continue
        try:
            st = status()
            if st.get("main_window"):
                seen = seen or time.time()
                # home screen drawn (project tiles clickable); give CapCut 9.9.7+ a short settle if tiles appear at once
                tiles = ax("homepagedrafttitle:", 40)
                if tiles or time.time() - seen >= 1.5:
                    time.sleep(max(0.0, 0.8 - (time.time() - seen)))
                    if dismiss_popups_on_launch:
                        dismissed = recover_popups("startup", max_rounds=3)
                        if dismissed and project_name:
                            tiles = ax("homepagedrafttitle:", 40)
                    out: dict[str, Any] = {"ok": True, "window": st["main_window"], "seconds": round(time.time() - t0, 1)}
                    if project_name:
                        out["project_tile"] = _find_tile(tiles, project_name)
                    if dismissed:
                        out["dismissed_popups"] = dismissed
                    return out
        except PopupBlocked:
            raise
        except UIError:
            pass
        time.sleep(0.3)
    if not capcut_pids():
        raise UIError(f"CapCut did not start ({sent} launch requests, {timeout:.0f} s); start it by hand and retry.")
    raise UIError("CapCut started but no window appeared." + _popup_hint(allow_export=False))


# ------------------------------------------------------------------ projects, playhead, preview

DRAFT_ROOT = Path.home() / "Movies/CapCut/User Data/Projects/com.lveditor.draft"


def open_project_folder() -> str | None:
    """Folder of the project open in CapCut's editor: CapCut keeps <draft>/.locked open while editing
    (a stale .locked can stay after a crash, so ask lsof which one is really held open)."""
    locks = [str(f) for f in DRAFT_ROOT.glob("*/.locked")]
    if not locks:
        return None
    out = subprocess.run(["/usr/sbin/lsof", "-Fn", "--", *locks], capture_output=True, text=True, timeout=20).stdout
    for line in out.splitlines():
        if line.startswith("n") and line.endswith("/.locked"):
            return line[1:-len("/.locked")]
    return None


def in_editor() -> bool:
    return bool(ax("maintimelineroot", 40))


def _tile(name: str) -> dict[str, Any] | None:
    return _find_tile(ax("homepagedrafttitle:", 40), name)


def _find_tile(elements: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    want = f"homepagedrafttitle:{name}".lower()
    for e in elements:
        if (e.get("desc") or e.get("value") or "").lower() == want:
            return e
    return None


def _tile_count() -> int:
    try:
        return len(ax("homepagedrafttitle:", 40))
    except UIError:
        return 0


def click_project_tile(name: str, timeout: float = 90, tile: dict[str, Any] | None = None,
                       dismiss_popups_on_open: bool = True) -> dict[str, Any]:
    """On CapCut's home screen, click the project's tile and wait for the editor. tile: the tile already found
    by _tile(name) (reading the home screen's AX tree takes ~0.8 s with 500 projects)."""
    dismissed: list[str] = []
    t = tile or _tile(name)
    if not t:
        dismissed.extend(recover_popups("find project", automatic=dismiss_popups_on_open, max_rounds=3))
        if dismissed:
            t = _tile(name)
    if not t:
        wins = ", ".join(_window_titles()) or "none"
        hint = ("" if _tile_count() else " No project tiles are visible at all: a CapCut dialog (e.g. 'Version update') "
                "may be covering the home screen, or the screen is locked; close the dialog / unlock and retry.")
        raise UIError(f"Project '{name}' is not among the tiles on CapCut's home screen.{hint} Visible windows: {wins}.{_popup_hint()}")
    click_abs(t["x"] + t["w"] / 2, t["y"] - 80)
    t0 = last_click = time.monotonic()
    next_popup_check = t0 + 1.5
    clicks = 1
    while time.monotonic() - t0 < timeout:
        time.sleep(0.3)
        try:
            if in_editor() and progress() is not None:
                time.sleep(0.8)  # let the first frame render and allow late "Link media" modal to appear
                dismissed.extend(recover_popups("open project", automatic=dismiss_popups_on_open))
                out: dict[str, Any] = {"ok": True, "seconds": round(time.monotonic() - t0, 1), "clicks": clicks}
                if dismissed:
                    out["dismissed_popups"] = list(dict.fromkeys(dismissed))
                return out
            if time.monotonic() >= next_popup_check:
                dismissed.extend(recover_popups("open project", automatic=dismiss_popups_on_open))
                next_popup_check = time.monotonic() + 1.5
        except PopupBlocked:
            raise
        except UIError:
            pass
        # Still on the home screen: CapCut re-sorts the tiles a moment after launch (a draft just written by
        # this server moves to the front), so the first click can land on empty space. Find the tile again.
        if clicks < 6 and time.monotonic() - last_click > 4 and not _editor_loading():
            t2 = _tile(name)
            if t2:
                click_abs(t2["x"] + t2["w"] / 2, t2["y"] - 80)
                clicks += 1
                last_click = time.monotonic()
    raise UIError("The editor did not open in time." + _popup_hint(allow_export=False))


def _editor_loading() -> bool:
    """True once CapCut has left the home screen (editor window building), so no second click is sent."""
    try:
        return in_editor() or not ax("homepagedrafttitle:", 40)
    except UIError:
        return True


def progress() -> tuple[str, int] | None:
    """Playhead timecode 'HH:MM:SS:FF' and frames-in-second from the player."""
    for e in ax("currentprogress|", 40):
        tc = (e.get("desc") or "").split("|", 1)[-1]
        if re.fullmatch(r"\d\d:\d\d:\d\d:\d\d", tc):
            return tc, 0
    return None


def _frames(tc: str, fps: int) -> int:
    h, m, s, f = (int(x) for x in tc.split(":"))
    return ((h * 60 + m) * 60 + s) * fps + f


_CAL: dict[str, Any] = {}  # timeline ruler scale learned by the last seek: frame = a * x + b, valid after "fit"


def _wait_frame(prev: int | None, read, settle: float = 0.05, timeout: float = 1.0) -> int:
    """Read the player timecode until it differs from prev (CapCut has handled the click) or timeout."""
    t0 = time.time()
    time.sleep(settle)
    f = read()
    while prev is not None and f == prev and time.time() - t0 < timeout:
        time.sleep(0.05)
        f = read()
    return f


def seek(time_s: float, fps: float, fit: bool = True, dismiss_popups_on_stuck: bool = True) -> dict[str, Any]:
    """Move the playhead to time_s (exact frame).

    1. Click CapCut's "zoom to fit" button so the whole project is on the timeline (any length works).
    2. Click the time ruler and read the player timecode. The ruler scale (frames per pixel) learned by an
       earlier seek on the same timeline (same position, size, project length) is reused, so a seek is usually
       one click; otherwise two clicks measure it first.
    3. Refine by interpolation (up to 3 clicks), then step with the arrow keys (Shift+arrow = 10 frames)
       until the player shows the exact frame.
    (19-20/11/2026: the old version took the playhead marker 'TimeLineRulerAdsorb' for the ruler and stepped
    at most 60 keys, so targets past the visible part of the timeline ended frames-to-minutes off.
    25/11/2026: ruler scale reused between seeks; fixed waits replaced by waiting for the timecode to change.)"""
    ifps = int(round(fps))
    target = int(round(time_s * fps))
    root = _one("maintimelineroot", 2)
    if not root:
        if recover_popups("seek", automatic=dismiss_popups_on_stuck):
            root = _one("maintimelineroot", 2)
    if not root:
        raise UIError("No timeline on screen (open a project first)." + _popup_hint(allow_export=False))
    if fit:
        z = _one("quicklyadjustzoomfit")
        if z:
            click_abs(*_center(z))
            time.sleep(0.35)  # the zoom animates; clicks before it settles land on the wrong frame
    y = root["y"] + 40  # ruler row, just under the timeline toolbar
    x_lo, x_hi = root["x"] + 100, root["x"] + root["w"] - 30

    def now() -> int:
        p = progress()
        if not p:
            if recover_popups("seek", automatic=dismiss_popups_on_stuck):
                p = progress()
        if not p:
            raise UIError("Cannot read the player timecode." + _popup_hint(allow_export=False))
        return _frames(p[0], ifps)

    # one AX read gives both the playhead ("currentprogress|") and the project length ("totalprogress|")
    both = {(e.get("desc") or "").split("|", 1)[0].lower(): (e.get("desc") or "").split("|", 1)[-1]
            for e in ax("progress|", 40)}
    tc_ok = lambda v: bool(v and re.fullmatch(r"\d\d:\d\d:\d\d:\d\d", v))  # noqa: E731
    total = _frames(both["totalprogress"], ifps) if tc_ok(both.get("totalprogress")) else None
    if total is not None:
        target = max(0, min(target, total))
    cal_key = f"{root['x']:.0f},{root['y']:.0f},{root['w']:.0f}|{total}|{ifps}"

    pts: list[tuple[float, int]] = []
    last: list[int | None] = [_frames(both["currentprogress"], ifps) if tc_ok(both.get("currentprogress"))
                              else now()]  # where the playhead is: each click waits until the timecode moves
    ruler_stuck = [0]
    ruler_dismissed = [False]

    def at(x: float) -> int:
        x = max(x_lo, min(x_hi, x))
        click_abs(x, y)
        f = _wait_frame(last[0], now)
        if last[0] is not None and f == last[0] and f != target:
            ruler_stuck[0] += 1
            if ruler_stuck[0] >= 2 and not ruler_dismissed[0]:
                ruler_dismissed[0] = True
                if recover_popups("seek", automatic=dismiss_popups_on_stuck):
                    ruler_stuck[0] = 0
                    click_abs(x, y)
                    f = _wait_frame(last[0], now)
        else:
            ruler_stuck[0] = 0
        last[0] = f
        if total is None or 0 < f < total:  # clamped points (before start / after end) say nothing about scale
            pts.append((x, f))
        return f

    cal = _CAL.get(cal_key)
    cur = None
    if cal:  # known scale: go straight to the target
        cur = at((target - cal[1]) / cal[0])
        if abs(cur - target) > 12:  # the scale no longer holds (timeline moved / zoomed): measure again
            _CAL.pop(cal_key, None)
            cal = None
        elif len(pts) == 1:
            pts.append((-cal[1] / cal[0], 0))  # the calibrated line's x for frame 0, to interpolate against
    if not cal:
        cur = at(x_lo + (x_hi - x_lo) * 0.15)
        xb = x_lo + (x_hi - x_lo) * 0.5
        for _ in range(4):  # short project: the right point lands past the end; move it left
            f = at(xb)
            if total is None or f < total:
                break
            xb = x_lo + (xb - x_lo) * 0.5
        cur = f
    for _ in range(5):
        if abs(target - cur) <= 3 or len(pts) < 2:
            break
        pts.sort(key=lambda p: abs(p[1] - target))
        xa, fa = pts[0]
        other = [p for p in pts[1:] if p[1] != fa]
        if not other:
            break
        xb2, fb = other[0]
        cur = at(xa + (target - fa) * (xb2 - xa) / (fb - fa))
    real = sorted({p for p in pts if p[0] >= x_lo - 1})  # measured clicks only
    if len(real) >= 2 and real[-1][1] != real[0][1]:
        (x1, f1), (x2, f2) = real[0], real[-1]
        a = (f2 - f1) / (x2 - x1)
        _CAL[cal_key] = (a, f1 - a * x1)
    if target == 0 and cur != 0:
        key("home"); cur = now()
    if total is not None and target == total and cur != total:
        key("end"); cur = now()
    deadline = time.time() + 60
    arrow_stuck = 0
    arrow_dismissed = False
    while cur != target and time.time() < deadline:
        d = target - cur
        if abs(d) >= 10:
            for _ in range(min(abs(d) // 10, 20)):  # blind run, then read once
                key("shift+right" if d > 0 else "shift+left")
        else:
            key("right" if d > 0 else "left")
        new = now()
        if new == cur:  # clamped at start / end, or blocked by an unexpected popup
            arrow_stuck += 1
            if not arrow_dismissed:
                arrow_dismissed = True
                if recover_popups("seek", automatic=dismiss_popups_on_stuck):
                    arrow_stuck = 0
                    continue
            if arrow_stuck >= 2:
                break
        else:
            arrow_stuck = 0
        cur = new
    p = progress()
    return {"timecode": p[0] if p else None, "frame": cur, "target_frame": target, "exact": cur == target}


_RECT_CACHE = SHOTS / "canvas_rect.json"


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


def _player_box(win: dict[str, Any] | None) -> tuple[float, float, float, float]:
    """Locate the Player panel dynamically from its AX controls (currentprogress| .. mirrored across playerplaybtn),
    falling back to AREAS['player'] when unavailable."""
    if win and float(win.get("width") or 0) > 0 and float(win.get("height") or 0) > 0:
        try:
            cur_list = [
                e for e in ax("currentprogress|", 40)
                if (e.get("desc") or "").lower().startswith("currentprogress|")
            ]
            play_list = [
                e for e in ax("playerplaybtn", 40)
                if (e.get("desc") or "").lower() == "playerplaybtn"
                or (e.get("value") or "").lower() == "playerplaybtn"
            ]
            if cur_list and play_list:
                cur_prog = cur_list[0]
                play_btn = play_list[0]
                px0 = float(cur_prog["x"]) - 10.0
                play_cx = float(play_btn["x"]) + float(play_btn["w"]) / 2.0
                half_w = play_cx - px0
                if abs(float(cur_prog["y"]) - float(play_btn["y"])) <= 40.0 and half_w >= 120.0:
                    wx, wy = float(win["x"]), float(win["y"])
                    ww, wh = float(win["width"]), float(win["height"])
                    fx0 = max(0.0, (px0 - wx) / ww)
                    fx1 = min(1.0, (play_cx + half_w - wx) / ww)
                    fy0 = 0.05
                    fy1 = min(1.0, (min(float(cur_prog["y"]), float(play_btn["y"])) - 6.0 - wy) / wh)
                    if fx1 - fx0 >= 0.20 and fy1 - fy0 >= 0.25:
                        return (fx0, fy0, fx1, fy1)
        except (UIError, KeyError, TypeError, ValueError, ZeroDivisionError):
            pass
    return area_box("player")


def player_frame(aspect: float) -> tuple[Any, dict[str, Any]]:
    """Capture the player at full resolution and crop it to the video canvas (rulers and panel removed).
    Returns (PIL image, info). info['cropped'] is False when the canvas could not be found."""
    from PIL import Image as PILImage
    SHOTS.mkdir(parents=True, exist_ok=True)
    png = SHOTS / f"frame-{time.time_ns()}.png"
    res = _run("capture", str(png))
    x0, y0, x1, y1 = _player_box(res.get("window"))
    img = PILImage.open(png)
    img.load()
    png.unlink(missing_ok=True)
    w, h = img.size
    img = img.crop((int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)))
    rect = _canvas_rect(img, aspect)
    info: dict[str, Any] = {"window": res.get("window"), "cropped": bool(rect)}
    if rect:
        img = img.crop(rect)
    return img.convert("RGB"), info


# ------------------------------------------------------------------ export (dialog inside CapCut's main window)

EXPORT_DROPDOWNS = {  # AX description of each dropdown in CapCut 9.8's export dialog
    "resolution": "exportsharpnessinput", "bitrate": "exportbitrateinput", "codec": "exportencoderinput",
    "format": "exportformatinput", "fps": "framerateinput",
}


def _center(e: dict[str, Any]) -> tuple[float, float]:
    return e["x"] + e["w"] / 2, e["y"] + e["h"] / 2


def _one(desc: str, wait: float = 0.0) -> dict[str, Any] | None:
    t0 = time.time()
    while True:
        hit = [e for e in ax(desc, 40) if (e.get("desc") or "").lower() == desc.lower()]
        if hit or time.time() - t0 >= wait:
            return hit[0] if hit else None
        time.sleep(0.4)


def _dialog_options(dialog: dict[str, Any]) -> list[dict[str, Any]]:
    """Items of an open dropdown list: plain text elements (desc == value) inside the export dialog's columns."""
    x0, x1 = dialog["x"] + dialog["w"] * 0.5, dialog["x"] + dialog["w"]
    return [e for e in ax("", 40) if e["role"] == "AXStaticText" and e.get("desc") and e["desc"] == e.get("value")
            and x0 <= e["x"] <= x1 and not e["desc"].startswith("/")]


def _choose(dialog: dict[str, Any], key_name: str, option: str, dismiss_popups_on_stuck: bool = True) -> None:
    dd = _one(EXPORT_DROPDOWNS[key_name])
    if not dd:
        if recover_popups("configure export", automatic=dismiss_popups_on_stuck):
            dd = _one(EXPORT_DROPDOWNS[key_name])
    if not dd:
        raise UIError(f"Export dialog has no '{key_name}' setting.{_popup_hint(allow_export=False)}")
    click_abs(*_center(dd))
    time.sleep(0.7)
    opts = _dialog_options(dialog)
    if not opts:
        if recover_popups("configure export", automatic=dismiss_popups_on_stuck):
            click_abs(*_center(dd))
            time.sleep(0.7)
            opts = _dialog_options(dialog)
    pick = [o for o in opts if o["desc"].lower() == option.lower()]
    if not pick:
        click_abs(*_center(dd))  # close the list again
        raise UIError(f"'{option}' is not a {key_name} option. CapCut offers: {', '.join(o['desc'] for o in opts)}{_popup_hint(allow_export=False)}")
    click_abs(*_center(pick[0]))
    time.sleep(0.5)


def _ocr(png: Path) -> list[tuple[str, float]]:
    """Text lines in an image with macOS Vision (fast mode; the accurate mode fails on this Mac's Neural Engine),
    as (text, vertical centre 0..1 from the top). Empty when Vision is not available."""
    try:
        import Vision
        from Foundation import NSURL
    except ImportError:
        return []
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(1)
    req.setUsesLanguageCorrection_(False)
    h = Vision.VNImageRequestHandler.alloc().initWithURL_options_(NSURL.fileURLWithPath_(str(png)), None)
    ok, _err = h.performRequests_error_([req], None)
    out = []
    for o in (req.results() or []) if ok else []:
        bb = o.boundingBox()
        out.append((str(o.topCandidates_(1)[0].string()), 1 - bb.origin.y - bb.size.height / 2))
    return out


def _norm(v: str) -> str:
    return re.sub(r"[\s（）()]", "", (v or "").lower())


def dialog_values() -> dict[str, str]:
    """Current values of the export dialog's dropdowns, read from a screenshot with OCR (CapCut does not expose
    them to accessibility). Keys from EXPORT_DROPDOWNS; a value that could not be read is left out."""
    from PIL import Image as PILImage
    found = {(e.get("desc") or "").lower(): e for e in ax("input", 40)}  # one AX read for every dropdown
    dds = {k: found[v] for k, v in EXPORT_DROPDOWNS.items() if k != "format" and v in found}
    if not dds:
        return {}
    SHOTS.mkdir(parents=True, exist_ok=True)
    png = SHOTS / f"dlg-{time.time_ns()}.png"
    crop = SHOTS / f"dlg-{time.time_ns()}-c.png"
    try:
        win = _run("capture", str(png))["window"]
        img = PILImage.open(png)
        sx, sy = img.width / win["width"], img.height / win["height"]
        x0 = min(d["x"] for d in dds.values()); x1 = max(d["x"] + d["w"] for d in dds.values())
        y0 = min(d["y"] for d in dds.values()) - 4; y1 = max(d["y"] + d["h"] for d in dds.values()) + 4
        img.crop((int((x0 - win["x"]) * sx), int((y0 - win["y"]) * sy),
                  int((x1 - win["x"]) * sx), int((y1 - win["y"]) * sy))).save(crop)
        lines = _ocr(crop)
    finally:
        png.unlink(missing_ok=True)
        crop.unlink(missing_ok=True)
    vals: dict[str, str] = {}
    for text, yc in lines:
        y = y0 + yc * (y1 - y0)
        k, d = min(dds.items(), key=lambda kd: abs(kd[1]["y"] + kd[1]["h"] / 2 - y))
        if abs(d["y"] + d["h"] / 2 - y) <= d["h"]:
            vals[k] = text.strip()
    return vals


def _type_ascii(text: str) -> None:
    """Type a temp name with real key presses (CapCut's Qt fields ignore unicode-only key events). Only letters
    that Vietnamese Telex / VNI input methods leave alone (no s f r x j w, no doubled vowels) and digits."""
    for ch in text:
        if not (ch.isdigit() or ch in "mcp"):
            raise UIError("internal: export temp names must be 'mcp' + digits")
        key(ch)


def _set_kbps(kbps: int) -> None:
    """Type the Custom bit rate. CapCut 9.8 shows the Kbps box right under the Bit rate dropdown (left-aligned,
    ~30 pt lower) and does not expose it to accessibility, so it is clicked by position."""
    dd = _one(EXPORT_DROPDOWNS["bitrate"])
    if not dd:
        raise UIError("Export dialog has no bit rate setting.")
    click_abs(dd["x"] + dd["w"] * 0.275, dd["y"] + dd["h"] / 2 + 30)
    time.sleep(0.4)
    key("cmd+a")
    for ch in str(int(kbps)):
        key(ch)
    key("tab")
    time.sleep(0.4)


def close_export_dialog() -> bool:
    """Cancel the export dialog if it is open, and make sure it is gone (Cancel, then Escape)."""
    try:
        return _close_export_dialog()
    except FocusError:
        return False  # CapCut could not be brought forward: leave the dialog rather than click into another app


def _close_export_dialog() -> bool:
    for attempt in range(3):
        if not _one("exportdialog"):
            return True
        cancel = _one("automationcancel")
        if cancel and attempt < 2:
            click_abs(*_center(cancel))
        else:
            key("escape")
        t0 = time.time()
        while time.time() - t0 < 2 and _one("exportdialog"):
            time.sleep(0.2)
    return not _one("exportdialog")


def _export_window_open() -> bool:
    wins = _capcut_windows()
    if not wins:
        return True  # cannot tell: do not call the export finished
    return any(w.get("on_screen") and str(w.get("title") or "").startswith("Export-") for w in wins)


def export_open_project(settings: dict[str, str], temp_name: str, timeout: float,
                        dismiss_popups_on_stuck: bool = True) -> dict[str, Any]:
    """Run CapCut's Export on the open project. Returns the file CapCut wrote (path as the dialog shows it)."""
    recover_popups("open export dialog", automatic=dismiss_popups_on_stuck)
    dialog = _one("exportdialog")
    ok_btn = _one("exportokbtn") if dialog else None
    if not (dialog and ok_btn):
        for attempt in range(2):
            if not dialog:
                btn = _one("mainwindowtitlebarexportbtn")
                if not btn:
                    recover_popups("open export dialog", automatic=dismiss_popups_on_stuck)
                    raise UIError("No Export button: is a project open in the editor?")
                if attempt == 0:
                    click_abs(*_center(btn))
                else:
                    # A macOS notification banner over the top-right corner swallows the click (13/12/2026);
                    # CapCut's Export shortcut goes to the app itself.
                    key("cmd+e")
            deadline = time.monotonic() + 12
            next_popup_check = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                dialog = _one("exportdialog")
                ok_btn = _one("exportokbtn") if dialog else None
                if dialog and ok_btn:
                    break
                if time.monotonic() >= next_popup_check:
                    recover_popups("open export dialog", automatic=dismiss_popups_on_stuck)
                    next_popup_check = time.monotonic() + 1.5
                time.sleep(0.4)
            if dialog and ok_btn:
                break
    if not dialog or not ok_btn:
        wins = ", ".join(_window_titles()) or "none"
        raise UIError(f"The export dialog did not open. Visible windows: {wins}.{_popup_hint(allow_export=False)}")
    # a heavy project fills the dialog in over a second or two: wait until every dropdown and the path are there
    need = {v for k, v in EXPORT_DROPDOWNS.items() if settings.get(k)} | {"exportfilenameinput"}
    deadline = time.monotonic() + 15
    next_popup_check = time.monotonic() + 1.5
    while True:
        have = {(e.get("desc") or "").lower() for e in ax("input", 40)}
        if need <= have:
            break
        if time.monotonic() >= deadline:
            recover_popups("prepare export", automatic=dismiss_popups_on_stuck)
            raise UIError(f"Export controls did not become ready: {', '.join(sorted(need - have))}.")
        if time.monotonic() >= next_popup_check:
            recover_popups("prepare export", automatic=dismiss_popups_on_stuck)
            next_popup_check = time.monotonic() + 1.5
        time.sleep(0.25)
    try:
        try:  # read what the dialog already shows (CapCut keeps the last export's settings) and skip those
            shown = dialog_values()
        except (UIError, OSError, ValueError, KeyError):
            shown = {}
        path_now = [e for e in ax("/", 40) if (e.get("desc") or "").startswith("/") and e.get("desc") == e.get("value")]
        if path_now:
            shown["format"] = Path(path_now[0]["desc"]).suffix.lstrip(".")
        skipped = []
        for k in ("resolution", "bitrate", "codec", "format", "fps"):
            if settings.get(k):
                if shown.get(k) and _norm(shown[k]) == _norm(settings[k]):
                    skipped.append(k)
                    continue
                _choose(dialog, k, settings[k], dismiss_popups_on_stuck=dismiss_popups_on_stuck)
        if settings.get("kbps"):
            _set_kbps(int(settings["kbps"]))
        name_box = _one("exportfilenameinput")
        if not name_box:
            raise UIError("No name field in the export dialog." + _popup_hint(allow_export=False))
        click_abs(*_center(name_box))
        time.sleep(0.3)
        key("cmd+a")
        _type_ascii(temp_name)
        target, t0 = "", time.time()
        while time.time() - t0 < 8:  # CapCut rewrites the shown path a moment after the name changes
            path_el = [e for e in ax("/", 40)
                       if (e.get("desc") or "").startswith("/") and e.get("desc") == e.get("value")]
            target = path_el[0]["desc"] if path_el else ""
            if temp_name in Path(target).name:
                break
            time.sleep(0.25)
        if temp_name not in Path(target).name:
            raise UIError(f"Could not set the export name (dialog shows '{target}').{_popup_hint(allow_export=False)}")
    except PopupBlocked:
        raise
    except UIError:
        recover_popups("prepare export", automatic=False)
        close_export_dialog()  # leave CapCut as it was (an open dialog also blocks Quit)
        raise
    recover_popups("start export", automatic=dismiss_popups_on_stuck)
    ok = _one("exportokbtn")
    if not ok:
        raise UIError("Export confirmation button disappeared.")
    click_abs(*_center(ok))
    t0 = time.time()
    last_popup_check = t0
    misses = 0
    while time.time() - t0 < timeout:
        time.sleep(0.5 if time.time() - t0 < 30 else 1.5)  # short renders finish fast: look often at first
        try:
            done = _one("automationclosebtn") and _one("publish_pc_btn")
            gone = not _one("exportdialog")
        except UIError:  # accessibility read failed (CapCut busy): no answer is not "closed"
            done, gone = False, False
        if done:
            close = _one("automationclosebtn")
            try:
                click_abs(*_center(close))
            except FocusError:
                pass  # the file is written; the finished dialog can stay open
            time.sleep(0.6)
            return {"file": target, "seconds": round(time.time() - t0, 1), "unchanged_settings": skipped}
        if gone or time.time() - last_popup_check >= 4.0:
            last_popup_check = time.time()
            if _blocking_render(inspect_popups()):
                try:
                    recover_popups("render export", automatic=dismiss_popups_on_stuck)
                except PopupBlocked:
                    # the render can finish while the popup is being handled
                    if _blocking_render(inspect_popups()):
                        raise
        # A busy CapCut (heavy 4K render, muxing near the end) can answer the accessibility read with a partial
        # tree, so the dialog seems to vanish for a moment (27/11/2026, at 94 %). Only call it closed when it is
        # missing several reads in a row AND no "Export-<name>" window is on screen (the window list does not
        # depend on CapCut answering).
        if gone and not _export_window_open():
            misses += 1
            if misses >= 4:
                raise UIError("The export dialog closed before the export finished (cancelled or an error)."
                              + _popup_hint(allow_export=False))
        else:
            misses = 0
    raise UIError(f"Export did not finish within {timeout:.0f} s (it may still be running in CapCut)."
                  + _popup_hint(allow_export=False))
