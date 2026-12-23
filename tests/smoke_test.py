"""Cross-platform smoke test: start the MCP server of this platform over real stdio (server.py on macOS,
windows/server_windows.py on Windows) against a throwaway draft folder, and exercise the shared tools.

No CapCut needed. Tools that drive CapCut's window are only checked to be registered. Write tests run when
CapCut is not running (always on CI).

    python tests/smoke_test.py                 # this platform's server from source
    python tests/smoke_test.py path\\to\\exe   # a packaged server (Windows EXE)
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

REPO = Path(__file__).resolve().parents[1]
WINDOWS = os.name == "nt"
MAIN_JSON = "draft_content.json" if WINDOWS else "draft_info.json"  # the file CapCut writes on each platform

# Tools every platform must offer (the shared set from server.py). A tool added to server.py that cannot run on
# one platform must be listed in that platform's skip list on purpose, not go missing by accident.
SHARED_MIN = 153
MUST_HAVE = [
    "capcut_list_drafts", "capcut_get_draft", "capcut_list_segments", "capcut_batch", "capcut_create_draft",
    "capcut_restore_backup", "capcut_open_project", "capcut_preview_frame", "capcut_preview_grid", "capcut_export",
    "capcut_export_parts", "capcut_review_edits", "capcut_quit", "capcut_dismiss_popups", "capcut_open_and_watch", "capcut_ui_status",
    "capcut_ui_selfcheck", "capcut_mcp_update", "capcut_ui_screenshot", "capcut_ui_scroll", "capcut_auto_captions",
    "capcut_find_takes",
    "capcut_track_object", "capcut_freeze_frame",
    "capcut_safe_zone_check", "capcut_export_check", "capcut_cache_report", "capcut_validate",
    "capcut_rename_draft", "capcut_duplicate_draft", "capcut_trash_draft", "capcut_package_project",
    "capcut_import_package",
]


def capcut_running() -> bool:
    if WINDOWS:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq CapCut.exe", "/NH"], capture_output=True, text=True)
        return "capcut.exe" in out.stdout.lower()
    return subprocess.run(["pgrep", "-x", "CapCut"], capture_output=True).returncode == 0


def make_fixture(root: Path) -> None:
    folder = root / "Demo Edit"
    tab_folder = folder / "Timelines" / "alt"
    tab_folder.mkdir(parents=True)
    (folder / "Timelines" / "main").mkdir()
    clip = folder / "Clip.mp4"
    clip.touch()
    info = {
        "id": "main", "fps": 30, "duration": 2_000_000, "canvas_config": {"width": 1920, "height": 1080},
        "materials": {"videos": [{"id": "media-1", "path": "##_draftpath_placeholder_abc-123_##/Clip.mp4",
                                  "type": "video"}],
                      "texts": [{"id": "sub", "content": json.dumps({"text": "Xin chào"})}]},
        "tracks": [{"type": "video", "segments": [
            {"id": "clip-1", "material_id": "media-1", "target_timerange": {"start": 0, "duration": 2_000_000}}]},
                   {"type": "text", "segments": [
            {"id": "title", "material_id": "sub", "target_timerange": {"start": 123000, "duration": 1000000}}]}],
        "time_marks": {"mark_items": [{"id": "mark", "title": "Kiểm tra", "color": "#00C1CD",
                                       "time_range": {"start": 1_000_000, "duration": 0}}]},
    }
    blob = json.dumps(info, ensure_ascii=False)
    (folder / MAIN_JSON).write_text(blob, encoding="utf-8")
    (folder / "Timelines" / "main" / MAIN_JSON).write_text(blob, encoding="utf-8")
    info["id"] = "alt"
    info["tracks"][0]["segments"][0]["volume"] = 0.5
    (tab_folder / MAIN_JSON).write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    (folder / "Timelines" / "project.json").write_text(json.dumps({
        "main_timeline_id": "main", "timelines": [{"id": "main", "name": "Main"}, {"id": "alt", "name": "V2"}]
    }), encoding="utf-8")
    (folder / "draft_meta_info.json").write_text(json.dumps({
        "draft_name": "Demo Edit", "draft_materials": [{"type": 0, "value": [{"file_Path": str(clip)}]}]
    }), encoding="utf-8")


def check_mask_interpolation() -> None:
    """capcut_maskinterp (Brush tracking fills the frames between SAM's key frames): a square that moves and
    grows between two key masks lands in between, and a hidden object (empty key) is held, not invented."""
    import numpy as np
    sys.path.insert(0, str(REPO))
    import capcut_maskinterp as mi

    def square(x: int, y: int, size: int) -> np.ndarray:
        m = np.zeros((120, 200), bool)
        m[y:y + size, x:x + size] = True
        return m

    def iou(a: np.ndarray, b: np.ndarray) -> float:
        return float((a & b).sum() / max(1, (a | b).sum()))

    out = mi.fill({0: square(10, 20, 30), 3: square(70, 50, 42)}, 6)
    assert len(out) == 6 and iou(out[5], out[3]) == 1.0
    assert iou(out[1], square(30, 30, 34)) > 0.85, iou(out[1], square(30, 30, 34))
    assert iou(out[2], square(50, 40, 38)) > 0.85, iou(out[2], square(50, 40, 38))
    gone = mi.fill({0: square(10, 20, 30), 4: np.zeros((120, 200), bool)}, 5)
    assert iou(gone[1], square(10, 20, 30)) == 1.0 and not gone[3].any()
    print("PASS: Brush mask interpolation between tracked frames")


def check_popup_rules() -> None:
    """CapCut windows recorded on 22/12/2026 that are not popups: the Export dialog on a text-heavy project (the
    timeline's labels fill the listed texts), the render progress, and the panel drawn while a project loads."""
    if WINDOWS:
        return
    sys.path.insert(0, str(REPO))
    import capcut_ui as cui

    def win(role: str, texts: list[str], buttons: list[str], title: str = "") -> dict:
        return {"role": role, "title": title, "texts": texts[:12], "all_texts": texts,
                "buttons": [{"label": b, "safe_priority": 0 if b.lower() == "cancel" else None} for b in buttons]}

    clips = [f"MTLSText:Chữ {i}" for i in range(20)]
    settings = win("AXSheet", clips, ["ExportFileNameInputBtn", "automationcancel", "ExportOkBtn"])
    sheet = {"role": "AXSheet", "x": 920, "y": 413, "w": 720, "h": 643}
    boxes = [{"x": 920, "y": 404, "w": 720, "h": 663}]  # "ExportDialog", as read while the page was changing
    finished = win("AXSheet", clips, ["automationopenFolderBtn", "publish_pc_btn", "automationcloseBtn"])
    panel = win("AXWindow", ["automation", "automationmaterial_order_btn", "project_config_default"],
                ["automation", "automationmaterial_filter_btn"])
    link = win("AXWindow", ["Link media", "PlayerPlayBtn"], ["PlayerPlayBtn"], "Link media")
    question = win("AXWindow", ["Save changes?"], ["Cancel", "Save"])
    assert cui._is_export_settings(settings) and cui._is_export_finished(finished)
    assert cui._is_export_sheet(sheet, boxes) and not cui._is_export_sheet({**sheet, "y": 600, "h": 200}, boxes)
    assert cui._may_pass(panel) and cui._may_pass(win("AXWindow", [], []))
    for real in (link, question):
        assert not (cui._is_export_settings(real) or cui._is_export_finished(real) or cui._may_pass(real)), real
    done_page = win("AXSheet", clips, ["automationopenFolderBtn", "publish_pc_btn", "automationcloseBtn"])
    assert not cui._blocking_render([panel, done_page]) and not cui._blocking_render([])
    assert cui._blocking_render([panel, link]) and cui._blocking_render([question])
    print("PASS: Export dialog, render progress and loading panel are not popups")


async def check_row_of_clips(call, root: Path, tmp_path: Path, video: Path) -> None:
    """Moving a row of clips in one batch keeps the transitions; after hand edits, capcut_review_edits finds what
    they left behind."""
    name = "Test soát"
    await call("capcut_create_draft", {"name": name, "width": 320, "height": 240, "fps": 25})
    project = root / name / MAIN_JSON

    def load() -> dict:
        return json.loads(project.read_bytes())

    def clips(data: dict) -> list:
        return next(t for t in data["tracks"] if t["type"] == "video")["segments"]

    await call("capcut_batch", {"draft": name, "ops": [
        {"tool": "add_video", "args": {"path": str(video), "start_s": s, "duration_s": 1}} for s in (0, 1, 2)]
        + [{"tool": "add_text", "args": {"text": "Xin chào", "start_s": 1.2, "duration_s": .6, "font": "Arial"}}]})
    untouched = await call("capcut_review_edits", {"draft": name}, True)
    assert "No hand edits" in untouched["error"], untouched
    # transitions and library sounds come from CapCut's own cache, which CI does not have: write them as CapCut does
    data = load()
    data["materials"].setdefault("transitions", []).append(
        {"id": "T1", "name": "Glare", "duration": 200000, "type": "transition"})
    clips(data)[0]["extra_material_refs"].append("T1")
    text = next(t for t in data["tracks"] if t["type"] == "text")["segments"][0]
    data["materials"].setdefault("audios", []).append(
        {"id": "S1", "name": "Pop", "type": "sound", "duration": 400000, "path": str(video)})
    sound = {"id": "POP", "material_id": "S1", "visible": True, "volume": 1.0, "speed": 1.0, "clip": None,
             "extra_material_refs": [], "common_keyframes": [],
             "target_timerange": {"start": text["target_timerange"]["start"], "duration": 400000},
             "source_timerange": {"start": 0, "duration": 400000}}
    data["tracks"].append({"id": "A1", "type": "audio", "attribute": 0, "flag": 0, "name": "", "segments": [sound]})
    for path in (project, project.parent / "Timelines" / data["id"] / project.name):
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    ids = [s["id"] for s in clips(data)]
    moved = await call("capcut_batch", {"draft": name, "ops": [
        {"tool": "update_segment", "args": {"segment_id": i, "start_s": s}} for i, s in ((ids[2], 3), (ids[1], 2), (ids[0], 1))]})
    assert "transitions_dropped_on" not in moved and "T1" in clips(load())[0]["extra_material_refs"], moved
    broken = await call("capcut_batch", {"draft": name, "dry_run": True, "ops": [
        {"tool": "update_segment", "args": {"segment_id": ids[0], "start_s": 0}}]})
    assert broken["transitions_dropped_on"] == [ids[0]], broken
    await call("capcut_batch", {"draft": name, "ops": [
        {"tool": "update_segment", "args": {"segment_id": i, "start_s": s}} for i, s in zip(ids, (0, 1, 2))]})

    # by hand: middle clip trimmed by 0.4 s, the text deleted, the transition gone, something hidden at the end
    data = load()
    row = clips(data)
    row[1]["target_timerange"]["duration"] -= 400000
    row[0]["extra_material_refs"].remove("T1")
    row[2]["visible"] = False
    data["tracks"] = [t for t in data["tracks"] if t["type"] != "text"]
    project.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    review = await call("capcut_review_edits", {"draft": name})
    assert review["compared_with"].startswith("last version written"), review
    found = {i["type"]: i for i in review["issues"]}
    assert set(found) == {"black_tail", "transition_lost", "leftover_sound"}, review
    assert found["transition_lost"]["why"] == "cut_still_there" and found["black_tail"]["start_s"] == 1.6, review
    # the next write must not lose the version from before the hand edit
    await call("capcut_update_segment", {"draft": name, "segment_id": "POP", "volume": .5})
    again = await call("capcut_review_edits", {"draft": name})
    assert again["compared_with"].startswith("version before the last hand"), again
    assert {i["type"] for i in again["issues"]} == set(found), again
    print("PASS: clips moved in a batch keep transitions, review of hand edits")


def check_parts_state(tmp_path: Path) -> None:
    """An export in parts goes on from the finished parts, unless the project or a file changed."""
    sys.path.insert(0, str(REPO))
    import capcut_exportplan as cxp

    class Project:
        materials = {"videos": [{"id": "m", "path": str(tmp_path / "media.mp4")}]}
        data = {"tracks": [], "materials": materials, "canvas_config": {}, "fps": 25, "update_time": 1}

    (tmp_path / "media.mp4").write_bytes(b"a")
    (tmp_path / "part1.mp4").write_bytes(b"12345")
    part = {"part": 1, "start_s": 0.0, "end_s": 2.5}
    key = cxp.parts_key(Project, ["4K", 25])
    cxp.save_parts(tmp_path, {"key": key, "done": {"1": {**part, "file": str(tmp_path / "part1.mp4"), "size": 5}}})
    state = cxp.load_parts(tmp_path)
    assert cxp.finished_part(state, key, part)
    assert not cxp.finished_part(state, key, {**part, "end_s": 3.0}) and not cxp.finished_part(state, key, {**part, "part": 2})
    Project.data["update_time"] = 2  # CapCut saved it again without a change
    assert cxp.parts_key(Project, ["4K", 25]) == key != cxp.parts_key(Project, ["1080P", 25])
    (tmp_path / "media.mp4").write_bytes(b"ab")  # re-rendered in place
    assert cxp.parts_key(Project, ["4K", 25]) != key
    (tmp_path / "part1.mp4").write_bytes(b"123")  # cut short
    assert not cxp.finished_part(state, key, part) and cxp.load_parts(tmp_path / "none") == {}
    print("PASS: finished parts of an interrupted export are reused")


def server_command() -> tuple[str, list[str]]:
    if len(sys.argv) > 1:
        return sys.argv[1], []
    entry = REPO / "windows" / "server_windows.py" if WINDOWS else REPO / "server.py"
    return sys.executable, [str(entry)]


async def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        check_mask_interpolation()
        check_popup_rules()
        check_parts_state(tmp_path)
        root = tmp_path / "drafts"
        root.mkdir()
        make_fixture(root)
        env = {**os.environ, "CAPCUT_DRAFT_ROOT": str(root), "CAPCUT_MCP_AUTO_UPDATE": "0",
               "CAPCUT_MCP_BACKUPS": str(tmp_path / "backups"), "CAPCUT_MCP_LOCKS": str(tmp_path / "locks"),
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
        command, args = server_command()
        async with stdio_client(StdioServerParameters(command=command, args=args, env=env, cwd=str(REPO))) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()
                tools = {t.name: t for t in (await session.list_tools()).tools}
                missing = [n for n in MUST_HAVE if n not in tools]
                assert not missing, f"missing tools: {missing}"
                assert len(tools) >= SHARED_MIN, f"only {len(tools)} tools"
                assert tools["capcut_list_drafts"].annotations.read_only_hint
                assert not tools["capcut_batch"].annotations.read_only_hint
                print(f"PASS: {sys.platform}: {len(tools)} tools registered")

                async def call(name: str, arguments: dict, fails: bool = False) -> dict:
                    answer = await session.call_tool(name, arguments)
                    assert not answer.is_error, (name, answer)
                    data = json.loads(answer.content[0].text)
                    assert ("error" in data) == fails, (name, data)
                    return data

                # reading drafts (the same code on both platforms)
                assert (await call("capcut_list_drafts", {}))["total"] == 1
                assert (await call("capcut_get_draft", {"draft": "Demo"}))["duration_s"] == 2
                assert (await call("capcut_list_segments", {"draft": "Demo"}))["total"] == 2
                assert (await call("capcut_list_markers", {"draft": "Demo"}))["markers"][0]["title"] == "Kiểm tra"
                assert len((await call("capcut_list_timelines", {"draft": "Demo"}))["timelines"]) == 2
                diff = await call("capcut_compare_timelines", {"draft": "Demo", "before": "Main", "after": "V2"})
                assert diff["changes"][0]["fields"]["volume"]["after"] == 0.5
                found = (await call("capcut_find_source", {"query": "Clip.mp4"}))["matches"]
                assert {m.get("timeline") for m in found if m["usage"] == "timeline"} == {"Main", "V2"}, found
                assert not (await call("capcut_list_media_bin", {"draft": "Demo"}))["items"][0]["missing"]
                assert (await call("capcut_validate", {"draft": "Demo"}))["ok"] in (True, False)
                print("PASS: drafts, timelines, markers, comparison, media, validate")

                # platform-specific code behind shared tools (disk / memory / process / face detection paths)
                plan = await call("capcut_export_check", {"draft": "Demo"})
                assert "risk" in plan, plan
                await call("capcut_cache_report", {})
                zone = await call("capcut_safe_zone_check", {"draft": "Demo"})
                assert "ok" in zone, zone
                print("PASS: export_check, cache_report, safe_zone_check")

                ffmpeg = shutil.which("ffmpeg")
                if capcut_running():
                    print("SKIP: write tests (CapCut is running)")
                elif not ffmpeg:
                    print("SKIP: write tests (no ffmpeg on PATH)")
                else:
                    video = tmp_path / "Kiểm tra.mp4"
                    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=black:s=320x240:d=2",
                                    "-c:v", "mpeg4", str(video)], check=True)
                    name = "Test dựng"
                    await call("capcut_create_draft", {"name": name, "width": 320, "height": 240, "fps": 25})
                    project = root / name / MAIN_JSON
                    initial = project.read_bytes()
                    ops = [{"tool": "add_video", "args": {"path": str(video)}},
                           {"tool": "split_segment", "args": {"segment_id": "$0.segment_id", "at_s": 1}},
                           # Arial: on every Mac and PC (the macOS default, Gilmer Heavy, is a user-installed font)
                           {"tool": "add_text", "args": {"text": "Xin chào", "start_s": .25, "duration_s": 1,
                                                         "font": "Arial"}}]
                    dry = await call("capcut_batch", {"draft": name, "ops": ops, "dry_run": True})
                    assert not dry["written"] and project.read_bytes() == initial
                    failed = await session.call_tool("capcut_batch", {"draft": name, "ops": ops + [
                        {"tool": "delete_segment", "args": {"segment_id": "absent"}}]})
                    assert "error" in json.loads(failed.content[0].text) and project.read_bytes() == initial
                    result = await call("capcut_batch", {"draft": name, "ops": ops})
                    assert result["written"] and Path(result["backup"]).read_bytes() == initial
                    mirror = project.parent / "Timelines" / json.loads(initial)["id"] / project.name
                    assert project.read_bytes() == mirror.read_bytes()
                    assert (await call("capcut_list_segments", {"draft": name}))["total"] == 3
                    await call("capcut_update_segment", {"draft": name,
                               "segment_id": result["results"][1]["right_id"], "volume": .25})
                    await call("capcut_set_export_range", {"draft": name, "start_s": .4, "end_s": 1.6})
                    await call("capcut_restore_backup", {"draft": name, "backup_name": Path(result["backup"]).name})
                    assert not json.loads(project.read_bytes())["tracks"]
                    print("PASS: create, batch rollback, split, text, update, In/Out and restore")

                    # filmed upright, stored sideways: the size as shown, and a 9:16 crop that keeps the whole frame
                    turned = tmp_path / "turned.mp4"
                    subprocess.run([ffmpeg, "-v", "error", "-display_rotation", "90", "-i", str(video), "-c", "copy",
                                    str(turned)], check=True)
                    seg = (await call("capcut_add_video", {"draft": name, "path": str(turned)}))["segment_id"]
                    mat = json.loads(project.read_bytes())["materials"]["videos"][-1]
                    assert (mat["width"], mat["height"]) == (240, 320), (mat["width"], mat["height"])
                    crop = await call("capcut_set_clip_crop", {"draft": name, "segment_id": seg, "aspect_ratio": "3:4"})
                    assert crop["reset"], crop
                    # Uniform scale's value stays 1.0 whatever the scale; anything else squashes keyframed clips
                    await call("capcut_update_segment", {"draft": name, "segment_id": seg, "scale": 2.0})
                    await call("capcut_add_keyframes", {"draft": name, "segment_id": seg, "keyframes": [
                        {"time_s": 0, "scale": 2.0}, {"time_s": 1, "scale": 2.5}]})
                    clip = next(s for t in json.loads(project.read_bytes())["tracks"] for s in t["segments"]
                                if s["id"] == seg)
                    assert clip["clip"]["scale"] == {"x": 2.0, "y": 2.0}, clip["clip"]
                    assert clip["uniform_scale"] == {"on": True, "value": 1.0}, clip["uniform_scale"]
                    print("PASS: rotated clip size and crop, scale keyframes")

                    await check_row_of_clips(call, root, tmp_path, video)
        print("PASS: smoke test")


if __name__ == "__main__":
    asyncio.run(main())
