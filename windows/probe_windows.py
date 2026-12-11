# /// script
# requires-python = ">=3.11"
# dependencies = ["psutil", "uiautomation; sys_platform == 'win32'", "mss", "pillow"]
# ///
"""CapCut MCP - Windows probe (step 1 of the Windows port). READ-ONLY: changes nothing in CapCut or its projects.

Collects what the port needs to know, into a folder `capcut_probe_<time>` next to this script, then zips it:
  1. System: Windows version, NVIDIA GPU (nvidia-smi), ffmpeg.
  2. CapCut: install folder + version, where projects are stored, whether project files are plain JSON or
     encrypted, the structure of a few projects, cache folders (effects, stickers, LUT, fonts, online lists).
  3. UI: CapCut's window tree through Windows UI Automation on the home screen, in the editor and in the Export
     dialog (the Mac version finds buttons by internal names such as ExportOkBtn / currentProgress), plus a
     screenshot of each, to see whether the same approach works on Windows.
Copies of 2-3 small plain project JSON files (no media) go into the zip so the format can be compared.

Run: double-click run_probe.bat (or: uv run probe_windows.py) and follow the prompts.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import traceback
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / f"capcut_probe_{time.strftime('%Y%m%d_%H%M%S')}"
OUT.mkdir(parents=True, exist_ok=True)
REPORT: dict = {"probe_version": 1, "time": time.strftime("%Y-%m-%d %H:%M:%S")}
LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
ROAMING = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))

# Names the macOS version clicks / reads (accessibility description, lower case). Looked up in the UIA tree.
MAC_NAMES = ["maintimelineroot", "currentprogress", "totalprogress", "quicklyadjustzoomfit",
             "mainwindowtitlebarexportbtn", "exportdialog", "exportokbtn", "automationcancel", "automationclosebtn",
             "publish_pc_btn", "exportfilenameinput", "exportpathinput", "exportsharpnessinput", "exportbitrateinput",
             "exportencoderinput", "exportformatinput", "framerateinput", "homepagedrafttitle"]


def say(msg: str) -> None:
    print(msg, flush=True)


def save() -> None:
    (OUT / "report.json").write_text(json.dumps(REPORT, ensure_ascii=False, indent=1, default=str), encoding="utf-8")


def step(name: str):
    def deco(fn):
        def run(*a, **k):
            say(f"\n== {name}")
            try:
                REPORT[name] = fn(*a, **k)
            except Exception as e:  # noqa: BLE001 - a failed step must not stop the others
                REPORT[name] = {"error": repr(e), "trace": traceback.format_exc()[-2000:]}
                say(f"   (loi: {e!r})")
            save()
            return REPORT[name]
        return run
    return deco


def run_cmd(cmd: list[str], timeout: int = 20) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace")
        return (r.stdout or r.stderr or "").strip()
    except (OSError, subprocess.SubprocessError) as e:
        return f"unavailable: {e}"


# ------------------------------------------------------------------ 1. system

@step("system")
def system() -> dict:
    gpu = run_cmd(["nvidia-smi", "--query-gpu=name,driver_version,memory.total,compute_cap", "--format=csv,noheader"])
    ff = run_cmd(["ffmpeg", "-hide_banner", "-version"]).splitlines()[:1]
    res = {"windows": platform.platform(), "release": platform.release(), "version": platform.version(),
           "machine": platform.machine(), "python": sys.version.split()[0], "cpu_count": os.cpu_count(),
           "nvidia_smi": gpu, "ffmpeg": ff, "home": str(Path.home()), "localappdata": str(LOCAL)}
    try:
        import psutil
        res["ram_gb"] = round(psutil.virtual_memory().total / 2**30, 1)
    except Exception:  # noqa: BLE001
        pass
    say(f"   {res['windows']} | GPU: {gpu or 'khong thay'} | ffmpeg: {ff[0] if ff else 'khong thay'}")
    return res


# ------------------------------------------------------------------ 2. CapCut install + data

def capcut_processes() -> list[dict]:
    import psutil
    out = []
    for p in psutil.process_iter(["pid", "name", "exe", "cmdline"]):
        if "capcut" in (p.info.get("name") or "").lower():
            out.append({"pid": p.info["pid"], "name": p.info["name"], "exe": p.info.get("exe")})
    return out


@step("capcut_install")
def capcut_install() -> dict:
    cands = []
    for base in (LOCAL / "CapCut", Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "CapCut",
                 Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "CapCut"):
        if base.exists():
            exes = [str(p) for p in base.rglob("CapCut.exe")][:10]
            apps = sorted(p.name for p in (base / "Apps").iterdir()) if (base / "Apps").exists() else []
            cands.append({"base": str(base), "exes": exes, "app_versions": apps})
    procs = capcut_processes()
    version = None
    for exe in [p["exe"] for p in procs if p.get("exe")] + [e for c in cands for e in c["exes"]]:
        m = re.search(r"(\d+\.\d+\.\d+(?:\.\d+)?)", exe or "")
        if m:
            version = m.group(1)
            break
    say(f"   CapCut: {version or '?'} | dang chay: {len(procs)} tien trinh")
    return {"candidates": cands, "running": procs, "version_guess": version}


def find_draft_roots() -> list[Path]:
    roots: list[Path] = []
    # 1) custom draft folder from CapCut's settings files (any text file mentioning a draft path)
    for cfg_dir in (LOCAL / "CapCut" / "User Data" / "Config", LOCAL / "CapCut" / "User Data"):
        if not cfg_dir.exists():
            continue
        for f in list(cfg_dir.glob("*"))[:200]:
            if f.is_file() and f.stat().st_size < 2_000_000:
                try:
                    txt = f.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for m in re.finditer(r"([A-Za-z]:[\\/][^\"'\n\r]*?com\.lveditor\.draft)", txt):
                    roots.append(Path(m.group(1).replace("\\\\", "\\")))
    # 2) default places
    roots += [LOCAL / "CapCut" / "User Data" / "Projects" / "com.lveditor.draft",
              LOCAL / "CapCut Drafts", Path.home() / "Documents" / "CapCut" / "Projects" / "com.lveditor.draft"]
    # 3) any root_meta_info.json under LocalAppData\CapCut (depth-limited)
    base = LOCAL / "CapCut"
    if base.exists():
        for p in base.glob("*/*/*/root_meta_info.json"):
            roots.append(p.parent)
        for p in base.glob("*/*/*/*/root_meta_info.json"):
            roots.append(p.parent)
    seen, out = set(), []
    for r in roots:
        k = str(r).lower()
        if k not in seen and r.exists():
            seen.add(k)
            out.append(r)
    return out


def classify(path: Path) -> dict:
    raw = path.read_bytes()
    info = {"file": path.name, "size": len(raw), "first_bytes": raw[:24].hex()}
    try:
        d = json.loads(raw.decode("utf-8"))
        info["plain_json"] = True
        info["top_keys"] = sorted(d.keys())[:80] if isinstance(d, dict) else type(d).__name__
        if isinstance(d, dict):
            info["version"] = {k: d.get(k) for k in ("version", "new_version", "platform", "last_modified_platform",
                                                     "fps", "duration", "canvas_config") if k in d}
            mats = d.get("materials") or {}
            info["material_kinds"] = sorted(k for k, v in mats.items() if v)[:60] if isinstance(mats, dict) else None
            info["tracks"] = [t.get("type") for t in d.get("tracks") or []][:40]
    except (UnicodeDecodeError, ValueError):
        info["plain_json"] = False
    return info


@step("projects")
def projects() -> dict:
    roots = find_draft_roots()
    say(f"   thu muc project tim thay: {[str(r) for r in roots] or 'KHONG THAY'}")
    res: dict = {"roots": [str(r) for r in roots], "per_root": []}
    copied = 0
    for root in roots:
        folders = sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime, reverse=True)
        entry: dict = {"root": str(root), "project_count": len(folders), "files_in_root": sorted(
            p.name for p in root.iterdir() if p.is_file())[:30]}
        meta = root / "root_meta_info.json"
        if meta.exists():
            try:
                m = json.loads(meta.read_text(encoding="utf-8"))
                store = m.get("all_draft_store") or []
                entry["root_meta"] = {"keys": sorted(m.keys()), "entries": len(store),
                                      "entry_keys": sorted(store[0].keys()) if store else []}
            except (ValueError, OSError) as e:
                entry["root_meta"] = {"error": repr(e)}
        samples, plain, enc = [], 0, 0
        for f in folders[:40]:
            files = sorted(p.name for p in f.iterdir())[:40]
            cand = [f / n for n in ("draft_info.json", "draft_content.json") if (f / n).exists()]
            row = {"name": f.name, "files": files, "json_files": [classify(c) for c in cand]}
            if any(j.get("plain_json") for j in row["json_files"]):
                plain += 1
            elif row["json_files"]:
                enc += 1
            if len(samples) < 12:
                samples.append(row)
            # keep the JSON of up to 3 small plain projects (no media) to compare the format with the Mac
            if copied < 3 and cand and any(j.get("plain_json") for j in row["json_files"]) \
                    and sum(c.stat().st_size for c in cand) < 3_000_000:
                dst = OUT / "sample_projects" / f.name
                dst.mkdir(parents=True, exist_ok=True)
                for n in ("draft_info.json", "draft_content.json", "draft_meta_info.json", "draft_settings",
                          "draft_agency_config.json"):
                    if (f / n).exists():
                        shutil.copy2(f / n, dst / n)
                tl = f / "Timelines"
                if tl.exists():
                    (dst / "Timelines_listing.txt").write_text(
                        "\n".join(str(p.relative_to(f)) for p in tl.rglob("*")), encoding="utf-8")
                copied += 1
        entry.update(plain_projects=plain, encrypted_projects=enc, samples=samples)
        res["per_root"].append(entry)
        say(f"   {root}: {len(folders)} project, doc duoc {plain}, ma hoa / khong doc duoc {enc}")
    return res


@step("caches")
def caches() -> dict:
    ud = LOCAL / "CapCut" / "User Data"
    out = {}
    for rel in ("Cache/effect", "Cache/artistEffect", "Cache/music", "Cache/onlineMaterial", "Cache/ressdk_db",
                "Resources/Lut", "Resources", "Config", "Log"):
        p = ud / rel
        if p.exists():
            kids = list(p.iterdir())
            out[rel] = {"exists": True, "children": len(kids), "sample": sorted(k.name for k in kids)[:15]}
        else:
            out[rel] = {"exists": False}
    fonts = [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts", LOCAL / "Microsoft" / "Windows" / "Fonts"]
    out["fonts"] = {str(f): (len(list(f.glob("*.*"))) if f.exists() else None) for f in fonts}
    gil = [str(p) for f in fonts if f.exists() for p in f.glob("*Gilmer*")][:10]
    out["gilmer_fonts"] = gil
    # where CapCut keeps fonts it downloaded
    out["capcut_font_dirs"] = [str(p) for p in ud.rglob("*") if p.is_dir() and p.name.lower() in ("font", "fonts")][:10] \
        if ud.exists() else []
    say(f"   cache effect: {out['Cache/effect']} | Gilmer: {len(gil)} file")
    return out


# ------------------------------------------------------------------ 3. UI Automation

def uia_dump(tag: str) -> dict:
    import uiautomation as auto
    import psutil
    pids = {p.pid for p in psutil.process_iter(["name"]) if "capcut" in (p.info.get("name") or "").lower()}
    if not pids:
        return {"error": "CapCut is not running"}
    root = auto.GetRootControl()
    wins = [w for w in root.GetChildren() if w.ProcessId in pids]
    rows: list[dict] = []
    t0 = time.time()

    def walk(c, depth: int) -> None:
        if len(rows) >= 8000 or depth > 45 or time.time() - t0 > 120:
            return
        try:
            r = c.BoundingRectangle
            rows.append({"d": depth, "type": c.ControlTypeName, "name": (c.Name or "")[:200],
                         "aid": (c.AutomationId or "")[:200], "cls": (c.ClassName or "")[:80],
                         "rect": [r.left, r.top, r.right, r.bottom]})
            for k in c.GetChildren():
                walk(k, depth + 1)
        except Exception:  # noqa: BLE001
            return

    for w in wins:
        walk(w, 0)
    found = {}
    for n in MAC_NAMES:
        hits = [r for r in rows if n in (r["name"] + " " + r["aid"]).lower().replace(" ", "")]
        found[n] = hits[:3]
    named = sum(1 for r in rows if r["name"] or r["aid"])
    (OUT / f"uia_{tag}.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    # screenshot of the CapCut windows (does capture work, and what is on screen)
    shots = []
    try:
        import mss
        from PIL import Image
        with mss.mss() as s:
            for i, w in enumerate(wins):
                r = w.BoundingRectangle
                if r.right - r.left < 200 or r.bottom - r.top < 200:
                    continue
                g = s.grab({"left": r.left, "top": r.top, "width": r.right - r.left, "height": r.bottom - r.top})
                img = Image.frombytes("RGB", g.size, g.rgb)
                img.thumbnail((1600, 1600))
                p = OUT / f"screen_{tag}_{i}.jpg"
                img.save(p, quality=80)
                shots.append(p.name)
    except Exception as e:  # noqa: BLE001
        shots.append(f"capture error: {e!r}")
    res = {"windows": [{"name": w.Name, "class": w.ClassName, "rect": str(w.BoundingRectangle)} for w in wins],
           "elements": len(rows), "with_name_or_id": named, "seconds": round(time.time() - t0, 1),
           "mac_names_found": {k: len(v) for k, v in found.items()}, "mac_name_hits": found, "screenshots": shots}
    say(f"   {len(rows)} phan tu, {named} co ten | khop ten ban Mac: "
        f"{sum(1 for v in found.values() if v)}/{len(MAC_NAMES)} | {res['seconds']} s")
    return res


def ask(msg: str) -> bool:
    say("")
    a = input(f">>> {msg}\n    (Enter = xong, s = bo qua) ").strip().lower()
    return a != "s"


@step("ui_home")
def ui_home() -> dict:
    return uia_dump("home")


@step("ui_editor")
def ui_editor() -> dict:
    return uia_dump("editor")


@step("ui_export")
def ui_export() -> dict:
    return uia_dump("export")


# ------------------------------------------------------------------ main

def main() -> None:
    if os.name != "nt":
        say("Script nay de chay tren Windows.")
    say("CapCut MCP - do thong tin may Windows (chi doc, khong sua gi).")
    system()
    capcut_install()
    projects()
    caches()
    if os.name == "nt":
        if ask("Mo CapCut, de o MAN HINH CHINH (danh sach project), roi nhan Enter."):
            ui_home()
        if ask("Mo 1 project bat ky trong CapCut (vao man hinh dung), roi nhan Enter."):
            ui_editor()
        if ask("Bam nut Export (goc tren ben phai) cho hop thoai Export hien ra, KHONG bam Export trong hop, roi nhan Enter."):
            ui_export()
        say("\nCo the bam Cancel de dong hop Export.")
    save()
    zpath = OUT.with_suffix(".zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in OUT.rglob("*"):
            z.write(p, p.relative_to(OUT.parent))
    say(f"\nXONG. Gui file nay cho Claude:\n  {zpath}")
    if os.name == "nt":
        subprocess.run(["explorer", "/select,", str(zpath)])
        input("\nNhan Enter de dong.")


if __name__ == "__main__":
    main()
