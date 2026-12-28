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
SHARED_MIN = 157
MUST_HAVE = [
    "capcut_list_drafts", "capcut_get_draft", "capcut_list_segments", "capcut_batch", "capcut_create_draft",
    "capcut_restore_backup", "capcut_open_project", "capcut_preview_frame", "capcut_preview_grid", "capcut_export",
    "capcut_export_parts", "capcut_review_edits", "capcut_quit", "capcut_dismiss_popups", "capcut_open_and_watch", "capcut_ui_status",
    "capcut_ui_selfcheck", "capcut_mcp_update", "capcut_ui_screenshot", "capcut_ui_scroll", "capcut_auto_captions",
    "capcut_find_takes",
    "capcut_track_object", "capcut_freeze_frame", "capcut_j_cut", "capcut_hook_check",
    "capcut_keyword_card", "capcut_light_sweep",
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


def make_draft(tracks: list, materials: dict | None = None):
    """A Draft in memory, 25 fps."""
    sys.path.insert(0, str(REPO))
    import capcut_writer as cw
    d = cw.Draft.__new__(cw.Draft)
    d.folder = REPO
    d.data = {"id": "x", "fps": 25, "canvas_config": {"width": 1080, "height": 1920}, "tracks": tracks,
              "materials": materials or {}}
    return d


def make_clip(cid: str, start: float, dur: float, src: float = 0.0, **more) -> dict:
    return {"id": cid, "material_id": "M", "target_timerange": {"start": int(start * 1e6), "duration": int(dur * 1e6)},
            "source_timerange": {"start": int(src * 1e6), "duration": int(dur * 1e6)}, "extra_material_refs": [],
            "clip": {"scale": {"x": 1.0, "y": 1.0}, "transform": {"x": 0.0, "y": 0.0}, "alpha": 1.0, "rotation": 0.0},
            "uniform_scale": {"on": True, "value": 1.0}, "common_keyframes": [], "volume": 1.0, **more}


def check_easing() -> None:
    seg = make_clip("s", 0, 5, src=2)
    d = make_draft([{"type": "video", "segments": [seg]}])
    import capcut_writer as cw

    def keys(prop: str) -> list:
        kl = next(c for c in seg["common_keyframes"] if c["property_type"] == prop)["keyframe_list"]
        return [(k["time_offset"] - 2_000_000, round(k["values"][0], 3), k["curveType"], round(k["left_control"]["x"]),
                 round(k["right_control"]["x"])) for k in kl]

    # in fast, hold, out fast; times count in the source, which starts at 2 s here
    d.add_keyframes("s", [{"time_s": 0, "x": -2}, {"time_s": 1, "x": 0, "easing": "ease_out"}, {"time_s": 3, "x": 0},
                          {"time_s": 4, "x": 2, "easing": "ease_in"}], "linear", False)
    curved = [(0, -2, "FreeCurveInOut", 0, 0), (1_000_000, 0, "FreeCurveInOut", -800_000, 0),
              (3_000_000, 0, "FreeCurveInOut", 0, 800_000), (4_000_000, 2, "FreeCurveInOut", 0, 0)]
    assert keys("KFTypePositionX") == curved, keys("KFTypePositionX")
    # a later call leaves the uneven curves it does not touch as they are
    d.add_keyframes("s", [{"time_s": 5, "x": 3}], "linear", False)
    assert keys("KFTypePositionX")[:4] == curved and keys("KFTypePositionX")[4][2] == "Line"
    # past the target and back; doing it again adds nothing; opacity cannot go past 1
    for _ in range(2):
        d.add_keyframes("s", [{"time_s": 0, "scale": 0, "alpha": 0}, {"time_s": 1, "scale": 1, "alpha": 1}], "pop", False)
    assert [k[:2] for k in keys("KFTypeScaleX")] == [(0, 0), (600_000, 1.06), (1_000_000, 1)], keys("KFTypeScaleX")
    assert [k[:2] for k in keys("KFTypeAlpha")] == [(0, 0), (1_000_000, 1)] and keys("KFTypeAlpha")[1][3] == -800_000
    d.add_keyframes("s", [{"time_s": 1, "rotation": 10}], "bounce", False)  # starts from the clip's own value
    assert [k[1] for k in keys("KFTypeRotation")] == [0, 11, 9.6, 10], keys("KFTypeRotation")
    d.add_keyframes("s", [{"time_s": 0, "y": 0}, {"time_s": 1, "y": 1}], "ease", False)
    assert [k[2:] for k in keys("KFTypePositionY")] == [("FreeCurveInOut", 0, 400_000), ("FreeCurveInOut", -400_000, 0)]
    for bad in ({"easing": "nope"}, {"easing": "pop", "points": [{"time_s": 0, "y": 0}, {"time_s": .1, "y": 1}]}):
        try:
            d.add_keyframes("s", bad.get("points") or [{"time_s": 1, "y": 0}], bad["easing"], False)
        except cw.WriteError:
            continue
        raise AssertionError(bad)
    print("PASS: keyframe easing: ease_out, ease_in, pop, bounce, per keyframe")

    # a clip that only moves along X gets a flat Y curve too (CapCut flips it up and down without one)
    seg = make_clip("m", 0, 5, src=2)
    seg["clip"]["transform"] = {"x": 0.0, "y": -0.46}
    d = make_draft([{"type": "video", "segments": [seg]}])
    d.add_keyframes("m", [{"time_s": 0, "x": -1}, {"time_s": 1, "x": 0}], "ease_out", False)
    assert [k[:2] for k in keys("KFTypePositionY")] == [(0, -0.46), (1_000_000, -0.46)]
    d.add_keyframes("m", [{"time_s": 3, "x": 1}], "linear", False)
    assert [k[:2] for k in keys("KFTypePositionY")] == [(0, -0.46), (1_000_000, -0.46), (3_000_000, -0.46)]
    r = d.update_segment("m", y=0.2)
    assert {k[1] for k in keys("KFTypePositionY")} == {0.2} and "keyframes win" not in str(r), r
    d.add_keyframes("m", [{"time_s": 1, "y": 0}, {"time_s": 2, "y": 1}], "linear", False)  # a real move replaces it
    assert [k[:2] for k in keys("KFTypePositionY")] == [(1_000_000, 0), (2_000_000, 1)], keys("KFTypePositionY")
    print("PASS: a move along X keeps its height")


def check_light_sweep(tmp: Path, ffmpeg: str | None) -> None:
    """The parts without the tracker: outlines that jump are repaired, the light stays inside the object."""
    import numpy as np
    import capcut_sweep as csweep
    masks = np.zeros((20, 120, 90), bool)
    for i in range(20):
        masks[i, 30 + i:80 + i, 20:70] = True
    want = masks.copy()
    masks[8, :60] = False      # half of the object lost for one frame
    masks[13] = True           # everything taken for the object
    out, fixed = csweep.steady(masks)
    assert fixed == [8, 13] and all((out[i] ^ want[i]).mean() < 0.03 for i in fixed), fixed
    if ffmpeg:
        mov = tmp / "light.mov"
        seen = csweep.draw(mov, out, 180, 240, 25, 0.5, 24, "#E6F5FF")
        i, rgba = seen[1]
        far = np.ones((240, 180), bool)
        far[2 * (30 + i) - 20:2 * (80 + i) + 20, 20:160] = False
        assert rgba[..., 3].max() > 80 and rgba[far].max() == 0, (rgba[..., 3].max(), rgba[far].max())
        assert mov.stat().st_size > 0
    print("PASS: light sweep: steady outline, light only on the object")


def check_glossary(tmp_path: Path) -> None:
    sys.path.insert(0, str(REPO))
    import capcut_writer as cw
    from capcut_glossary import Glossary
    terms = {"cấp kết": "CapCut", "sột": "source", "mắt kết": "match cut", "lút": "LUT"}
    g = Glossary(terms)
    assert g.text(" Sột mở bằng Cấp\nkết, bỏ lụt  thêm lút! cấp, kết") == " Source mở bằng CapCut, bỏ lụt  thêm LUT! cấp, kết"
    assert g.report()["glossary"]["not_heard"] == ["mắt kết"], g.report()
    words = [{"word": w, "start": i, "end": i + 1} for i, w in enumerate(["mở", "Cấp", "kết,", "mắt", "kết"])]
    assert g.words(words) == [{"word": "mở", "start": 0, "end": 1}, {"word": "CapCut,", "start": 1, "end": 3},
                              {"word": "match", "start": 3, "end": 4}, {"word": "cut", "start": 4, "end": 5}]
    assert [(w["word"], w["start"], w["end"]) for w in Glossary({"mở": "a bcd"}).words(words[:1])] == \
        [("a", 0, .25), ("bcd", .25, 1)]
    for bad in ({"": "x"}, {"a": " "}):
        try:
            Glossary(bad)
        except cw.WriteError:
            continue
        raise AssertionError(bad)
    print("PASS: glossary keeps case, punctuation, line breaks and word times")


def check_hook() -> None:
    mats = {"videos": [{"id": "M", "type": "video", "path": "a.mp4", "has_audio": True}]}
    zoom = [{"property_type": "KFTypeScaleX", "keyframe_list": [
        {"time_offset": int(t * 1e6), "values": [v]} for t, v in ((3.0, 1.0), (3.2, 1.3))]}]
    segs = [make_clip("a", 0, 1.5), make_clip("b", 1.5, 1, src=1.5),  # b goes on where a stops: a split
            make_clip("c", 2.5, 2.5, src=2.5, common_keyframes=zoom)]
    d = make_draft([{"type": "video", "segments": segs}], mats)
    import capcut_hook as chook
    assert chook._changes(d, 5_000_000)[0] == [(0, 0, "cut")]
    segs[2]["source_timerange"]["start"] = 0  # now a real cut at 2.5 s, and the zoom (source 3 s) is after it
    zoom[0]["keyframe_list"][0]["time_offset"], zoom[0]["keyframe_list"][1]["time_offset"] = 1_000_000, 1_200_000
    d.tracks.append({"type": "text", "segments": [make_clip("t", 4.2, .4)]})
    r = chook.check(d)
    assert [s["changes"] for s in r["seconds"]] == [[], [], ["cut"], ["zoom"], ["text"]], r["seconds"]
    kinds = [i["type"] for i in r["issues"]]
    assert kinds == ["nothing_changes", "nothing_changes", "text_only", "no_effect_sound"], r["issues"]
    d.materials["audios"] = [{"id": "S", "type": "sound", "name": "Pop", "path": "pop.mp3"}]
    d.tracks.append({"type": "audio", "segments": [make_clip(f"s{t}", t, .1, material_id="S") for t in (.5, .7, 3.0)]})
    r = chook.check(d)
    assert [(i["at_s"], i["again_after_s"]) for i in r["issues"] if i["type"] == "effect_repeated"] == [(3.0, 2.3)], r
    assert "no_effect_sound" not in [i["type"] for i in r["issues"]]
    print("PASS: hook check: cuts, splits, zooms, text, effect sounds")


def check_broll_sounds() -> None:
    """The whooshes of capcut_insert_broll in turn. Transitions and library sounds come from CapCut's cache, which CI
    does not have: they are recorded instead of written."""
    sys.path.insert(0, str(REPO))
    import capcut_broll as cbroll
    assert cbroll._sounds("Woosh") == [("Woosh", .24)] and cbroll._sounds(None) == []
    clip = {"id": "M", "type": "video", "path": "mc.mp4", "has_audio": True, "has_sound_separated": True,
            "duration": 60_000_000}
    d = make_draft([{"type": "video", "segments": [make_clip("mc", 0, 20)]}], {"videos": [clip]})
    played = []
    real = cbroll.cw.probe, d.add_media, cbroll.caud.add_library_audio
    cbroll.cw.probe = lambda path: {"kind": "video", "path": path, "duration_us": 10_000_000, "width": 1080, "height": 1920}
    d.add_transition = lambda *a: {}

    def add_media(path, start, dur, src, track, volume, *rest):
        d.materials["videos"].append({"id": f"B{start}", "type": "video", "path": path})
        seg = make_clip(f"broll{start}", start, dur, material_id=f"B{start}", volume=volume)
        d.tracks[0]["segments"].append(seg)
        return {"segment_id": seg["id"]}

    d.add_media = add_media
    cbroll.caud.add_library_audio = lambda d, name, kind, start, *a: played.append((name, round(start, 2)))
    try:
        cbroll.insert(d, [{"path": "b.mp4", "at_s": 2}, {"path": "b.mp4", "at_s": 8}], {},
                      woosh=["Woosh", {"name": "Swish", "before_s": .1}, "Deep"], fill=False)
    finally:
        cbroll.cw.probe, _, cbroll.caud.add_library_audio = real
    assert played == [("Woosh", 1.76), ("Swish", 3.9), ("Deep", 7.76), ("Woosh", 9.76)], played
    print("PASS: B-roll whooshes in turn")


async def check_keyword_card(call, root: Path, video: Path) -> None:
    name = "Test thẻ chữ"
    await call("capcut_create_draft", {"name": name, "width": 1080, "height": 1920, "fps": 25})
    await call("capcut_add_video", {"draft": name, "path": str(video)})
    base = {"draft": name, "text": "Chỉ 4.490.000đ", "highlight": "4.490.000Đ", "font": "Arial"}
    bar = await call("capcut_keyword_card", {**base, "hit_s": 0.6, "end_s": 2.4})
    roll = await call("capcut_keyword_card", {**base, "style": "roll", "start_s": 3, "end_s": 5, "exit": "cut"})
    assert (bar["start_s"], bar["end_s"], bar["highlight"]) == (0.2, 2.4, "4.490.000Đ"), bar
    data = json.loads((root / name / MAIN_JSON).read_bytes())
    at = {s["id"]: (i, t["type"], s) for i, t in enumerate(data["tracks"]) for s in t["segments"]}
    card, strip, word = (at[bar["segments"][k]] for k in ("card", "bar", "highlight"))
    assert card[0] < strip[0] < word[0], "card, then the bar, then the light letters"
    assert at[roll["segments"]["card"]][0] == card[0] and at[roll["segments"]["roll"]][0] == strip[0], "tracks are reused"
    files = [Path(m["path"].replace("\\", "/")) for m in data["materials"]["videos"]]
    files = files[1:]  # after the clip itself
    assert len(files) == 2 and all("draftpath_placeholder" in str(f) and (root / name / f.name).is_file() for f in files), files
    texts = [json.loads(m["content"]) for m in data["materials"]["texts"]]
    assert [t["text"] for t in texts] == ["Chỉ  4.490.000đ", "4.490.000đ", "Chỉ 4.490.000đ"], texts
    assert len(texts[2]["styles"]) == 2, "the figure under the rolling digits has the card's colour"
    for bad, why in (({"highlight": "5"}, "not in the text"), ({"text": "Có WDR", "highlight": "WDR", "style": "roll"}, "digits"),
                     ({"end_s": 1.0}, "to be read")):
        r = await call("capcut_keyword_card", {**base, "hit_s": 6.6, "end_s": 9, **bad}, True)
        assert why in r["error"] or "moment" in r["error"], r
    print("PASS: keyword card: bar, rolling digits, layers, files in the project")


async def check_j_cut(call, root: Path, tmp_path: Path, ffmpeg: str) -> None:
    talk = tmp_path / "talk.mp4"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=black:s=320x240:r=25:d=6", "-f", "lavfi", "-i",
                    "sine=d=6", "-c:v", "mpeg4", "-c:a", "aac", str(talk)], check=True)
    name = "Test J-cut"
    await call("capcut_create_draft", {"name": name, "width": 320, "height": 240, "fps": 25})
    made = await call("capcut_batch", {"draft": name, "ops": [
        {"tool": "add_video", "args": {"path": str(talk), "start_s": at, "duration_s": 1, "source_start_s": src}}
        for at, src in ((0, 0), (1, 2), (2, 4), (3, .04))]})
    ids = [r["segment_id"] for r in made["results"]]
    r = await call("capcut_j_cut", {"draft": name, "segment_ids": ids})
    assert [x["segment_id"] for x in r["j_cuts"]] == ids[1:3], r
    assert [x["segment_id"] for x in r["skipped"]] == [ids[0], ids[3]] and "1 frame" in r["skipped"][1]["why"], r
    data = json.loads((root / name / MAIN_JSON).read_bytes())
    sound = {s["id"]: (i, s) for i, t in enumerate(data["tracks"]) for s in t["segments"]}
    first, second = (sound[x["audio_segment_id"]] for x in r["j_cuts"])
    assert first[0] != second[0], "the two voices overlap: they need two tracks"
    assert first[1]["target_timerange"] == {"start": 920_000, "duration": 1_080_000}, first
    assert first[1]["source_timerange"] == {"start": 1_920_000, "duration": 1_080_000}, first
    assert sound[ids[1]][1]["target_timerange"] == {"start": 1_000_000, "duration": 1_000_000}, "the picture stays"
    again = await call("capcut_j_cut", {"draft": name, "segment_ids": [ids[1]]}, True)
    assert "already" in again["error"], again
    hook = await call("capcut_hook_check", {"draft": name})
    assert [s["changes"] for s in hook["seconds"]] == [[], ["cut"], ["cut"], ["cut"]], hook
    srt = tmp_path / "a.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nMở cấp kết.\n", encoding="utf-8")
    subs = await call("capcut_import_subtitles", {"draft": name, "path": str(srt), "font": "Arial",
                                                  "glossary": {"cấp kết": "CapCut"}})
    assert subs["first"][0]["text"] == "Mở CapCut." and subs["glossary"]["replaced"][0]["times"] == 1, subs
    print("PASS: J-cut, hook check, subtitles with a glossary")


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
        check_easing()
        check_light_sweep(tmp_path, shutil.which("ffmpeg"))
        check_glossary(tmp_path)
        check_hook()
        check_broll_sounds()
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
                    await check_j_cut(call, root, tmp_path, ffmpeg)
                    await check_keyword_card(call, root, video)
        print("PASS: smoke test")


if __name__ == "__main__":
    asyncio.run(main())
