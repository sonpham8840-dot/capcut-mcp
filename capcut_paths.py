"""Where CapCut keeps its data and app resources, on macOS and on Windows.

macOS:   ~/Movies/CapCut/User Data, app in /Applications/CapCut.app
Windows: %LOCALAPPDATA%\\CapCut\\User Data, app in %LOCALAPPDATA%\\CapCut\\Apps\\<version>\\CapCut.exe
Paths written into drafts use the form CapCut itself writes (Windows: forward slashes, C:/Users/...).
"""
from __future__ import annotations

import os
import re
from pathlib import Path

WINDOWS = os.name == "nt"

if WINDOWS:
    LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    USER_DATA = LOCAL / "CapCut" / "User Data"
    APPS = LOCAL / "CapCut" / "Apps"
else:
    USER_DATA = Path.home() / "Movies/CapCut/User Data"
    APPS = Path("/Applications")

CACHE = USER_DATA / "Cache"
DRAFT_JSON = "draft_content.json" if WINDOWS else "draft_info.json"  # main timeline file CapCut writes
DRAFT_ROOT = Path(os.environ["CAPCUT_DRAFT_ROOT"]).expanduser() if os.environ.get("CAPCUT_DRAFT_ROOT") else (
    USER_DATA / "Projects" / "com.lveditor.draft")


def _version_key(p: Path) -> tuple[int, ...]:
    return tuple(int(n) for n in p.name.split("."))


def disk_bytes(st) -> int:
    """Bytes a file takes on disk (st_blocks on macOS; Windows has no st_blocks: the file size)."""
    blocks = getattr(st, "st_blocks", None)
    return blocks * 512 if blocks is not None else st.st_size


def _find_uv() -> str:
    import shutil
    hit = shutil.which("uv")
    if hit:
        return hit
    if WINDOWS:
        local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        for pat in ("Microsoft/WinGet/Packages/astral-sh.uv*/uv.exe", "Programs/uv/uv.exe"):
            hits = sorted(local.glob(pat))
            if hits:
                return str(hits[-1])
        for p in (Path.home() / ".local/bin/uv.exe", Path.home() / ".cargo/bin/uv.exe"):
            if p.is_file():
                return str(p)
        return "uv"
    return "/opt/homebrew/bin/uv"


UV = _find_uv()


def app_dir() -> Path:
    """Folder holding CapCut.exe (newest installed version) / CapCut.app/Contents."""
    if not WINDOWS:
        return Path("/Applications/CapCut.app/Contents")
    versions = [p for p in APPS.glob("*") if p.is_dir() and re.fullmatch(r"\d+(\.\d+)+", p.name)
                and (p / "CapCut.exe").is_file()]
    if not versions:
        return APPS
    return max(versions, key=_version_key)


def app_exe() -> Path:
    return app_dir() / "CapCut.exe" if WINDOWS else Path("/Applications/CapCut.app")


def resources() -> Path:
    return app_dir() / "Resources"


def draft_path(p: Path | str) -> str:
    """A path as CapCut writes it into a draft."""
    return str(p).replace("\\", "/") if WINDOWS else str(p)


if WINDOWS:
    MIXMODE_DIR = resources() / "MixMode"
    MIXMODE_PREFIX = draft_path(MIXMODE_DIR)
    DENOISE_MODEL = resources() / "audiosami" / "unet_denoise_44k_music_model_v1.0.model"
    DENOISE_PATH = draft_path(DENOISE_MODEL)
    LUT_DIR = USER_DATA / "Resources" / "Lut"
    FONT_FILES = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / n
                  for n in ("arialbd.ttf", "arial.ttf", "segoeuib.ttf", "segoeui.ttf")]
else:
    MIXMODE_PREFIX = "/Applications/CapCut.app/Contents/MacOS/../Resources/MixMode"
    MIXMODE_DIR = Path("/Applications/CapCut.app/Contents/Resources/MixMode")
    DENOISE_PATH = ("/Applications/CapCut.app/Contents/MacOS/../Resources/audiosami/"
                    "unet_denoise_44k_music_model_v1.0.model")
    DENOISE_MODEL = Path("/Applications/CapCut.app/Contents/Resources/audiosami/unet_denoise_44k_music_model_v1.0.model")
    LUT_DIR = Path.home() / "Library/Containers/com.lemon.lvoverseas/Data/Movies/CapCut/User Data/Resources/Lut"
    FONT_FILES = [Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
                  Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
                  Path("/System/Library/Fonts/Supplemental/Arial.ttf"), Path("/Library/Fonts/Arial Unicode.ttf")]


def ui_font(size: int):
    """A bold UI font for labels drawn on preview images."""
    from PIL import ImageFont
    for f in FONT_FILES:
        try:
            return ImageFont.truetype(str(f), size)
        except OSError:
            continue
    return ImageFont.load_default()


def capcut_pids() -> list[int]:
    """Process ids of CapCut (the main executable only)."""
    import psutil
    name = "capcut.exe" if WINDOWS else "capcut"
    out = []
    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").casefold() == name:
            out.append(p.pid)
    return out


def open_draft_folders(root: Path | None = None) -> list[str]:
    """Draft folders open in CapCut's editor: CapCut keeps <draft>/.locked open while a project is open
    (a stale .locked can stay after a crash, so ask which ones are really held)."""
    root = root or DRAFT_ROOT
    locks = {str(f).casefold(): f for f in root.glob("*/.locked")}
    if not locks:
        return []
    if not WINDOWS:
        import subprocess
        out = subprocess.run(["/usr/sbin/lsof", "-Fn", "--", *map(str, locks.values())], capture_output=True,
                             text=True, timeout=20).stdout
        return sorted({line[1:-len("/.locked")] for line in out.splitlines()
                       if line.startswith("n") and line.endswith("/.locked")})
    if not capcut_pids():
        return []
    return sorted(str(f.parent) for f in locks.values() if _held_open(f))


def _held_open(path: Path) -> bool:
    """Windows: CapCut opens <draft>/.locked without sharing, so an exclusive open fails with a sharing
    violation (error 32) while the project is open. ~1 ms, versus ~2 s for listing every process's handles."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                              wintypes.DWORD, wintypes.HANDLE)
    h = k.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)  # GENERIC_READ, no sharing, OPEN_EXISTING
    if h == wintypes.HANDLE(-1).value:
        return ctypes.get_last_error() == 32
    k.CloseHandle(h)
    return False


def move_to_trash(path: Path) -> None:
    """Move a file or folder to the Recycle Bin (Windows) / Trash (macOS), restorable by the user."""
    path = Path(path)
    if not WINDOWS:
        import subprocess
        res = subprocess.run(["/usr/bin/osascript", "-e", f'tell application "Finder" to delete POSIX file "{path}"'],
                             capture_output=True, text=True)
        if res.returncode != 0:
            raise OSError(f"Finder could not move {path.name} to the Trash: {res.stderr.strip()[:200]}")
        return
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW(None, FO_DELETE, str(path.resolve()) + "\0", None,
                         FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI, False, None, None)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc or op.fAnyOperationsAborted or path.exists():
        raise OSError(f"Could not move {path.name} to the Recycle Bin (code {rc}).")
