"""Real keyboard, mouse-wheel and click input for CapCut on Windows.

Windows port of CapCutHelper.app's key / type / scroll / click / capture commands (helper/main.swift).
Input goes through SendInput, like the macOS helper's CGEvent HID tap: CapCut's custom Qt widgets ignore
PostMessage'd wheel events and many key messages, but they react to real input on the foreground window.

Safety rules, the same as on macOS (capcut_ui.ensure_front):
- Nothing is sent unless a CapCut window is the foreground window, checked right before every event group.
  If another app takes focus mid-way, the rest is dropped and FocusError is raised, so keys never land elsewhere.
- Modifier keys are always released, the mouse pointer goes back where it was, and (optionally) focus goes
  back to the app that was in front.
No OCR is used here.
"""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from pathlib import Path
import tempfile

import psutil

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)


def _dpi_aware() -> None:
    """Work in physical pixels so window rects, cursor positions and screenshots agree on scaled displays."""
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    except (AttributeError, OSError):
        try:
            ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            user32.SetProcessDPIAware()


_dpi_aware()

# Default CapCut editor layout as fractions of the main window's client area (x0, y0, x1, y1).
# Same keys as capcut_ui.AREAS on macOS; pass x / y explicitly if the panels were resized.
AREAS: dict[str, tuple[float, float, float, float]] = {
    "window": (0.0, 0.0, 1.0, 1.0),
    "toolbar": (0.0, 0.05, 0.32, 0.11),            # Media / Audio / Text / Stickers / Effects ... tabs
    "media": (0.1, 0.11, 0.32, 0.51),              # library list
    "library_categories": (0.0, 0.11, 0.1, 0.51),
    "player": (0.32, 0.04, 0.705, 0.51),
    "properties": (0.705, 0.04, 1.0, 0.51),        # right-hand inspector
    "timeline": (0.0, 0.52, 1.0, 1.0),
}

SHOTS = Path(tempfile.gettempdir()) / "capcut-mcp-ui"


class UIError(Exception):
    pass


class FocusError(UIError):
    pass


# ------------------------------------------------------------------ SendInput structures
ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x1, 0x2, 0x4
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x2, 0x4
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x8, 0x10
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x20, 0x40
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x800, 0x1000
WHEEL_DELTA = 120

user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.GetForegroundWindow.restype = wintypes.HWND
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.VkKeyScanW.restype = ctypes.c_short
user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
user32.GetAncestor.restype = wintypes.HWND
user32.PrintWindow.argtypes = (wintypes.HWND, wintypes.HDC, wintypes.UINT)
user32.GetDC.argtypes = (wintypes.HWND,)
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
gdi32.CreateCompatibleDC.argtypes = (wintypes.HDC,)
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = (wintypes.HDC, ctypes.c_int, ctypes.c_int)
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.GetDIBits.argtypes = (wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                            ctypes.c_void_p, wintypes.UINT)
gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
gdi32.DeleteDC.argtypes = (wintypes.HDC,)


def _send(*events: INPUT) -> None:
    arr = (INPUT * len(events))(*events)
    sent = user32.SendInput(len(events), arr, ctypes.sizeof(INPUT))
    if sent != len(events):
        raise UIError("Windows blocked the input (SendInput sent "
                      f"{sent}/{len(events)}). If CapCut runs as administrator, run the MCP server the same way.")


def _key_event(vk: int = 0, up: bool = False, unicode: int | None = None) -> INPUT:
    if unicode is not None:
        flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0)
        return INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(0, unicode, flags, 0, 0))
    flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED else 0)
    return INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(vk, user32.MapVirtualKeyW(vk, 0), flags, 0, 0))


def _mouse_event(flags: int, data: int = 0) -> INPUT:
    return INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(0, 0, ctypes.c_uint32(data).value, flags, 0, 0))


# ------------------------------------------------------------------ key names
VK: dict[str, int] = {
    "backspace": 0x08, "tab": 0x09, "return": 0x0D, "enter": 0x0D, "escape": 0x1B, "esc": 0x1B, "space": 0x20,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22, "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "insert": 0x2D, "ins": 0x2D,
    "delete": 0x2E, "del": 0x2E, "forwarddelete": 0x2E,
    "plus": 0xBB, "minus": 0xBD, "comma": 0xBC, "period": 0xBE,
}
VK.update({chr(c): c for c in range(ord("0"), ord("9") + 1)})
VK.update({chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)})
VK.update({f"f{i}": 0x6F + i for i in range(1, 25)})
_EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E}
MODIFIERS = {"ctrl": 0x11, "control": 0x11, "cmd": 0x11, "command": 0x11,  # macOS cmd+x maps to ctrl+x
             "shift": 0x10, "alt": 0x12, "option": 0x12, "opt": 0x12}


def parse_combo(combo: str) -> tuple[list[int], int]:
    """'ctrl+shift+z' -> ([VK_CONTROL, VK_SHIFT], VK_Z). cmd is treated as ctrl so macOS combos carry over.
    Single printable characters not in the table use the current keyboard layout (VkKeyScan)."""
    text = combo.strip()
    if not text:
        raise UIError("Empty key combo.")
    parts = [p.strip() for p in (text.split("+") if text != "+" else ["+"])]
    if parts[-1] == "" and text.endswith("++"):
        parts = parts[:-2] + ["+"]
    mods: list[int] = []
    key: int | None = None
    for part in parts:
        low = part.lower()
        if low in ("win", "windows", "meta", "super"):
            raise UIError("The Windows key is not allowed (it controls the OS, not CapCut).")
        if low in MODIFIERS:
            vk = MODIFIERS[low]
            if vk not in mods:
                mods.append(vk)
            continue
        if key is not None:
            raise UIError(f"Only one non-modifier key per combo: '{combo}'.")
        if low in VK:
            key = VK[low]
        elif len(part) == 1:
            scan = user32.VkKeyScanW(ord(part))
            if scan == -1:
                raise UIError(f"Key '{part}' is not on the current keyboard layout.")
            key = scan & 0xFF
            for bit, vk in ((1, 0x10), (2, 0x11), (4, 0x12)):
                if scan >> 8 & bit and vk not in mods:
                    mods.append(vk)
        else:
            raise UIError(f"Unknown key '{part}' in '{combo}'. Use names like ctrl+z, space, left, delete, f2.")
    if key is None:
        raise UIError(f"'{combo}' has only modifiers; add a key.")
    return mods, key


# ------------------------------------------------------------------ windows / focus
def _pid(hwnd) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _is_capcut_pid(pid: int) -> bool:
    try:
        return psutil.Process(pid).name().casefold() == "capcut.exe"
    except psutil.Error:
        return False


def _title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _client_rect(hwnd) -> tuple[int, int, int, int]:
    """Client area in screen pixels: (left, top, width, height)."""
    r = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(r))
    pt = wintypes.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return pt.x, pt.y, r.right - r.left, r.bottom - r.top


def capcut_windows() -> list[dict]:
    """Top-level CapCut windows, largest first. Minimized windows are listed too (minimized=True)."""
    out = []
    cache: dict[int, bool] = {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def add(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = _pid(hwnd)
        if pid not in cache:
            cache[pid] = _is_capcut_pid(pid)
        if not cache[pid]:
            return True
        minimized = bool(user32.IsIconic(hwnd))
        x, y, w, h = _client_rect(hwnd)
        if minimized or (w > 250 and h > 150):
            out.append({"handle": int(hwnd), "title": _title(hwnd), "minimized": minimized,
                        "x": x, "y": y, "width": w, "height": h})
        return True

    user32.EnumWindows(add, 0)
    out.sort(key=lambda w: (not w["minimized"], w["width"] * w["height"]), reverse=True)
    return out


def main_window() -> dict:
    wins = capcut_windows()
    if not wins:
        raise UIError("CapCut is not running or has no window.")
    return wins[0]


def foreground_is_capcut() -> bool:
    fg = user32.GetForegroundWindow()
    return bool(fg) and _is_capcut_pid(_pid(fg))


def _foreground_info() -> dict:
    fg = user32.GetForegroundWindow()
    if not fg:
        return {"handle": 0, "title": "", "process": ""}
    try:
        name = psutil.Process(_pid(fg)).name()
    except psutil.Error:
        name = "?"
    return {"handle": int(fg), "title": _title(fg), "process": name}


def _bring_to_front(hwnd: int) -> bool:
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    # Windows only lets the process that got the last input event change the foreground window; an
    # unassigned virtual key (0xE8) counts as input and has no effect in any app.
    _send(_key_event(0xE8), _key_event(0xE8, up=True))
    user32.SetForegroundWindow(hwnd)
    user32.BringWindowToTop(hwnd)
    for _ in range(30):
        if user32.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.05)
    return False


def ensure_front(wait: float = 3.0, target: int | None = None) -> dict:
    """Make a CapCut window (target: that exact window) the foreground window, or raise FocusError and send
    nothing."""
    win = main_window()
    if target is not None:
        if not user32.IsWindow(target) or not _is_capcut_pid(_pid(target)):
            raise UIError("That CapCut window is gone.")
        if user32.GetForegroundWindow() == target:
            return win
    elif foreground_is_capcut():
        return win
    t0 = time.time()
    while time.time() - t0 < wait:
        if _bring_to_front(target or win["handle"]) or (target is None and foreground_is_capcut()):
            time.sleep(0.12)  # let CapCut repaint and take keyboard focus
            return main_window()
        time.sleep(0.2)
    fg = _foreground_info()
    raise FocusError(f"CapCut could not be brought to the front ('{fg['process'] or '?'}' keeps focus), so nothing "
                     "was clicked, typed or scrolled. Leave CapCut in front while the tool runs, then retry.")


def _guard() -> None:
    if not foreground_is_capcut():
        fg = _foreground_info()
        raise FocusError(f"Focus moved to '{fg['process'] or '?'}' during the action; the rest was not sent.")


class _Session:
    """Bring CapCut forward, remember the pointer and the previous foreground window, put both back after."""

    def __init__(self, activate: bool = True, restore_focus: bool = False, target: int | None = None):
        self.activate, self.restore, self.target = activate, restore_focus, target

    def __enter__(self) -> dict:
        self.previous = user32.GetForegroundWindow()
        self.cursor = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(self.cursor))
        if self.activate:
            self.win = ensure_front(target=self.target)
        else:
            self.win = main_window()
            _guard()
        return self.win

    def __exit__(self, *exc) -> None:
        user32.SetCursorPos(self.cursor.x, self.cursor.y)
        prev = self.previous
        if self.restore and prev and not _is_capcut_pid(_pid(prev)) and user32.IsWindow(prev):
            time.sleep(0.15)  # let CapCut finish handling the input before it loses focus
            _bring_to_front(prev)
            self.returned_to = _title(prev)


# ------------------------------------------------------------------ geometry
def area_box(area: str) -> tuple[float, float, float, float]:
    key = area.strip().lower()
    if key not in AREAS:
        raise UIError(f"Unknown area '{area}'. Use: {', '.join(AREAS)}.")
    return AREAS[key]


def _point(win: dict, fx: float, fy: float) -> tuple[int, int]:
    if not (0 <= fx <= 1 and 0 <= fy <= 1):
        raise UIError("x and y are fractions of the CapCut window, 0..1 from the top-left.")
    return (win["x"] + min(win["width"] - 1, round(win["width"] * fx)),
            win["y"] + min(win["height"] - 1, round(win["height"] * fy)))


def _target(area: str, x: float | None, y: float | None) -> tuple[float, float]:
    x0, y0, x1, y1 = area_box(area)
    return (x if x is not None else (x0 + x1) / 2, y if y is not None else (y0 + y1) / 2)


def _move(px: int, py: int) -> None:
    user32.SetCursorPos(px, py)
    time.sleep(0.06)


# ------------------------------------------------------------------ actions
def key(combo: str, repeat: int = 1, activate: bool = True, restore_focus: bool = False,
        interval: float = 0.05, target: int | None = None) -> dict:
    """Press a key combo, e.g. ctrl+z, space, left, shift+right, delete, ctrl+b. repeat: 1..100."""
    mods, vk = parse_combo(combo)
    if not 1 <= repeat <= 400:
        raise UIError("repeat must be 1..400.")
    s = _Session(activate, restore_focus, target)
    with s:
        sent = 0
        try:
            for _ in range(repeat):
                _guard()
                _send(*[_key_event(m) for m in mods], _key_event(vk))
                time.sleep(0.03)
                _send(_key_event(vk, up=True))
                sent += 1
                time.sleep(interval)
        finally:
            if mods:
                _send(*[_key_event(m, up=True) for m in reversed(mods)])
    out = {"ok": True, "key": combo, "pressed": sent}
    if getattr(s, "returned_to", None) is not None:
        out["focus_returned_to"] = s.returned_to
    return out


def type_text(text: str, activate: bool = True, restore_focus: bool = False, target: int | None = None) -> dict:
    """Type Unicode text (Vietnamese included) into the focused CapCut field. \\n presses Enter, \\t Tab."""
    if not text:
        raise UIError("Nothing to type.")
    if len(text) > 5000:
        raise UIError("Text is longer than 5000 characters.")
    s = _Session(activate, restore_focus, target)
    with s:
        for i, ch in enumerate(text):
            if i % 20 == 0:
                _guard()
            if ch in "\r\n\t":
                if ch == "\r":
                    continue
                vk = VK["return"] if ch == "\n" else VK["tab"]
                _send(_key_event(vk), _key_event(vk, up=True))
            else:
                units = ch.encode("utf-16-le")
                codes = [int.from_bytes(units[j:j + 2], "little") for j in range(0, len(units), 2)]
                _send(*[_key_event(unicode=c) for c in codes], *[_key_event(unicode=c, up=True) for c in codes])
            time.sleep(0.012)
    out = {"ok": True, "typed": len(text)}
    if getattr(s, "returned_to", None) is not None:
        out["focus_returned_to"] = s.returned_to
    return out


def scroll(direction: str, amount: float = 300, area: str = "properties", x: float | None = None,
           y: float | None = None, modifiers: str = "", notches: int | None = None, activate: bool = True,
           restore_focus: bool = True) -> dict:
    """Scroll with the mouse wheel over a point of CapCut's window.

    amount is in points like on macOS; one wheel notch is counted as 100 points (300 = 3 notches), or pass
    notches directly. left / right use the horizontal wheel; modifiers 'shift' (horizontal in many panels) or
    'ctrl' (zoom, e.g. the timeline) are held during the scroll."""
    d = direction.strip().lower()
    vec = {"down": (0, 1), "up": (0, -1), "right": (1, 0), "left": (-1, 0)}.get(d)
    if vec is None:
        raise UIError("direction must be up, down, left or right.")
    if notches is None:
        if amount <= 0:
            raise UIError("amount must be > 0 (points).")
        notches = max(1, round(amount / 100))
    if not 1 <= notches <= 100:
        raise UIError("notches must be 1..100.")
    mods = []
    for m in filter(None, (p.strip().lower() for p in modifiers.split("+"))):
        if m not in MODIFIERS:
            raise UIError(f"Unknown modifier '{m}'. Use ctrl, shift or alt.")
        mods.append(MODIFIERS[m])
    fx, fy = _target(area, x, y)
    s = _Session(activate, restore_focus)
    with s as win:
        px, py = _point(win, fx, fy)
        _move(px, py)
        sent = 0
        try:
            if mods:
                _send(*[_key_event(m) for m in mods])
            for _ in range(notches):
                _guard()
                if vec[1]:  # wheel: positive = away from the user = content moves down = "up"
                    _send(_mouse_event(MOUSEEVENTF_WHEEL, -WHEEL_DELTA * vec[1]))
                else:       # hwheel: positive = tilt right
                    _send(_mouse_event(MOUSEEVENTF_HWHEEL, WHEEL_DELTA * vec[0]))
                sent += 1
                time.sleep(0.03)
            time.sleep(0.08)
        finally:
            if mods:
                _send(*[_key_event(m, up=True) for m in reversed(mods)])
    out = {"ok": True, "direction": d, "notches": sent, "modifiers": modifiers or None,
           "area": area if x is None and y is None else "point", "at": {"x": round(fx, 3), "y": round(fy, 3)},
           "point": {"x": px, "y": py}}
    if getattr(s, "returned_to", None) is not None:
        out["focus_returned_to"] = s.returned_to
    return out


def click(fx: float, fy: float, button: str = "left", count: int = 1, modifiers: str = "",
          activate: bool = True, restore_focus: bool = False, screen: tuple[int, int] | None = None,
          target: int | None = None) -> dict:
    """Real mouse click at a fraction of CapCut's main window (0..1 from the top-left), or at a screen point
    (screen=(x, y), physical pixels) that must lie inside one of CapCut's windows."""
    flags = {"left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
             "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
             "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP)}.get(button.lower())
    if flags is None:
        raise UIError("button must be left, right or middle.")
    if not 1 <= count <= 3:
        raise UIError("count must be 1, 2 or 3.")
    mods = []
    for m in filter(None, (p.strip().lower() for p in modifiers.split("+"))):
        if m not in MODIFIERS:
            raise UIError(f"Unknown modifier '{m}'. Use ctrl, shift or alt.")
        mods.append(MODIFIERS[m])
    s = _Session(activate, restore_focus, target)
    with s as win:
        if screen is not None:
            px, py = int(screen[0]), int(screen[1])
            if not any(w["x"] <= px < w["x"] + w["width"] and w["y"] <= py < w["y"] + w["height"]
                       for w in capcut_windows() if not w["minimized"]):
                raise UIError(f"Point ({px}, {py}) is not inside a CapCut window; nothing was clicked.")
            fx = (px - win["x"]) / max(1, win["width"])
            fy = (py - win["y"]) / max(1, win["height"])
        else:
            px, py = _point(win, fx, fy)
        _move(px, py)
        _guard()
        try:
            if mods:
                _send(*[_key_event(m) for m in mods])
            for _ in range(count):
                _send(_mouse_event(flags[0]))
                time.sleep(0.03)
                _send(_mouse_event(flags[1]))
                time.sleep(0.06)
        finally:
            if mods:
                _send(*[_key_event(m, up=True) for m in reversed(mods)])
        time.sleep(0.1)
    out = {"ok": True, "button": button, "count": count, "at": {"x": round(fx, 3), "y": round(fy, 3)},
           "point": {"x": px, "y": py}}
    if getattr(s, "returned_to", None) is not None:
        out["focus_returned_to"] = s.returned_to
    return out


# ------------------------------------------------------------------ capture
def _print_window(hwnd: int, w: int, h: int):
    """Window content even when covered, through PrintWindow(PW_RENDERFULLCONTENT) for GPU-drawn Qt windows."""
    from PIL import Image
    hdc = user32.GetDC(hwnd)
    mem = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    old = gdi32.SelectObject(mem, bmp)
    try:
        ok = user32.PrintWindow(hwnd, mem, 1 | 2)  # PW_CLIENTONLY | PW_RENDERFULLCONTENT
        if not ok:
            gdi32.SelectObject(mem, old)
            return None

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                        ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                        ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                        ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

        bih = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.SelectObject(mem, old)
        if not gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bih), 0):
            return None
        return Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1)
    finally:
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(hwnd, hdc)


def grab(hwnd: int):
    """Full-resolution image of one CapCut window's client area (PIL, RGB), even when it is covered."""
    from PIL import ImageGrab, ImageStat
    x, y, w, h = _client_rect(hwnd)
    img = _print_window(hwnd, w, h)
    if img is None or max(ImageStat.Stat(img.convert("L")).extrema[0]) < 8:
        img = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True).convert("RGB")
    return img


def capture(area: str | None = None, max_size: int = 1600) -> tuple[Path, dict]:
    """Screenshot of CapCut's main window client area (optionally one area), saved as JPEG."""
    from PIL import ImageGrab, ImageStat
    win = main_window()
    if win["minimized"]:
        raise UIError("CapCut is minimized. Restore it (or call a tool with activate=true) first.")
    img = _print_window(win["handle"], win["width"], win["height"])
    if img is None or max(ImageStat.Stat(img.convert("L")).extrema[0]) < 8:  # blank: fall back to the screen
        x, y = win["x"], win["y"]
        img = ImageGrab.grab(bbox=(x, y, x + win["width"], y + win["height"]), all_screens=True).convert("RGB")
    info: dict = {"window": {k: win[k] for k in ("title", "x", "y", "width", "height")}}
    if area and area.strip().lower() != "window":
        x0, y0, x1, y1 = area_box(area)
        img = img.crop((int(x0 * img.width), int(y0 * img.height), int(x1 * img.width), int(y1 * img.height)))
        info["area"] = area
        info["area_box"] = {"x0": x0, "y0": y0, "x1": x1, "y1": y1}
    if max(img.size) > max_size:
        img.thumbnail((max_size, max_size))
    SHOTS.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - 3600
    for old in SHOTS.glob("capcut-*.jpg"):
        if old.stat().st_mtime < cutoff:
            old.unlink(missing_ok=True)
    path = SHOTS / f"capcut-{time.strftime('%H%M%S')}-{time.time_ns() // 1000 % 1000000:06d}.jpg"
    img.save(path, "JPEG", quality=80)
    info["size"] = {"width": img.width, "height": img.height}
    info["path"] = str(path)
    return path, info


def status() -> dict:
    wins = capcut_windows()
    return {"capcut_running": bool(wins) or any(_is_capcut_pid(p.pid) for p in psutil.process_iter()),
            "windows": wins, "foreground": _foreground_info(), "capcut_in_front": foreground_is_capcut(),
            "areas": {k: dict(zip(("x0", "y0", "x1", "y1"), v)) for k, v in AREAS.items()}}
