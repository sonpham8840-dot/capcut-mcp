"""Exercise the Windows MCP entry point over real stdio with disposable drafts."""

import asyncio
import json
import os
import sys
import subprocess
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = Path(__file__).with_name("server_windows.py")


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = root / "Demo Edit"
        tab_folder = folder / "Timelines" / "alt"
        tab_folder.mkdir(parents=True)
        clip = folder / "Clip.mp4"
        clip.touch()
        info = {
            "fps": 30, "duration": 2_000_000, "canvas_config": {"width": 1920, "height": 1080},
            "materials": {"videos": [{"id": "media-1", "path": "##_draftpath_placeholder_abc-123_##/Clip.mp4", "type": "video"}]},
            "tracks": [{"type": "video", "segments": [
                {"id": "clip-1", "material_id": "media-1", "target_timerange": {"start": 0, "duration": 2_000_000}}
            ]}],
            "time_marks": {"mark_items": [{"id": "mark", "title": "Kiểm tra", "color": "#00C1CD",
                                           "time_range": {"start": 1_000_000, "duration": 0}}]},
        }
        info["materials"]["texts"] = [{"id": "sub", "content": json.dumps({"text": "Xin chào"})}]
        info["tracks"].append({"type": "text", "segments": [
            {"id": "title", "material_id": "sub", "target_timerange": {"start": 123000, "duration": 1000000}}
        ]})
        (folder / "draft_content.json").write_text(json.dumps(info), encoding="utf-8-sig")
        info["tracks"][0]["segments"][0]["volume"] = 0.5
        (tab_folder / "draft_info.json").write_text(json.dumps(info), encoding="utf-8")
        (folder / "Timelines" / "project.json").write_text(json.dumps({
            "main_timeline_id": "main", "timelines": [{"id": "main", "name": "Main"}, {"id": "alt", "name": "V2"}]
        }), encoding="utf-8")
        (folder / "draft_meta_info.json").write_text(json.dumps({
            "draft_name": "Demo Edit", "draft_materials": [{"type": 0, "value": [{"file_Path": str(clip)}]}]
        }), encoding="utf-8")
        env = {**os.environ, "CAPCUT_DRAFT_ROOT": str(root), "LOCALAPPDATA": str(root), "PYTHONDONTWRITEBYTECODE": "1"}
        # LOCALAPPDATA points at the fixture, so put CapCut's bundled ffmpeg on PATH from the real one
        apps = Path(os.environ.get("LOCALAPPDATA", "")) / "CapCut" / "Apps"
        ff = sorted((p for p in apps.glob("*") if (p / "ffmpeg.exe").is_file()),
                    key=lambda p: tuple(int(x) for x in p.name.split(".") if x.isdigit()))
        if ff:
            env["PATH"] = str(ff[-1]) + os.pathsep + env.get("PATH", "")
        async with stdio_client(StdioServerParameters(command=sys.argv[1] if len(sys.argv)>1 else sys.executable, args=[] if len(sys.argv)>1 else [str(SERVER)], env=env)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                registry = {t.name: t for t in tools}
                assert registry["capcut_list_drafts"].annotations.read_only_hint
                assert not registry["capcut_batch"].annotations.read_only_hint
                assert "capcut_export" in registry and "capcut_restore_backup" in registry
                for name in ("capcut_ui_status", "capcut_ui_screenshot", "capcut_ui_scroll", "capcut_ui_key",
                             "capcut_ui_type", "capcut_ui_click", "capcut_open_project", "capcut_preview_frame",
                             "capcut_preview_grid", "capcut_quit", "capcut_dismiss_popups", "capcut_open_and_watch",
                             "capcut_export_parts", "capcut_auto_captions", "capcut_find_takes", "capcut_track_object",
                             "capcut_rename_draft", "capcut_duplicate_draft", "capcut_trash_draft",
                             "capcut_package_project", "capcut_import_package", "capcut_export_basic",
                             "capcut_ui_selfcheck"):
                    assert name in registry, name
                assert registry["capcut_ui_screenshot"].annotations.read_only_hint
                assert not registry["capcut_ui_key"].annotations.read_only_hint
                # Rejected before any input is sent, so this is safe while CapCut runs.
                refused = await session.call_tool("capcut_ui_key", {"combo": "win+d"})
                assert "not allowed" in refused.content[0].text, refused

                async def call(name, arguments):
                    answer = await session.call_tool(name, arguments)
                    assert not answer.is_error, answer
                    data = json.loads(answer.content[0].text)
                    assert "error" not in data, data
                    return data

                assert (await call("capcut_list_drafts", {}))["total"] == 1
                assert (await call("capcut_get_draft", {"draft": "Demo"}))["duration_s"] == 2
                assert (await call("capcut_list_segments", {"draft": "Demo"}))["total"] == 2
                assert (await call("capcut_list_markers", {"draft": "Demo"}))["markers"][0]["title"] == "Kiểm tra"
                found = (await call("capcut_find_source", {"query": "Clip.mp4"}))["matches"]
                assert {m.get("timeline") for m in found if m["usage"] == "timeline"} == {"Main", "V2"}, found
                diff = await call("capcut_compare_timelines", {"draft": "Demo", "before": "Main", "after": "V2"})
                assert diff["changes"][0]["fields"]["volume"]["after"] == 0.5
                media = await call("capcut_list_media", {"draft": "Demo"})
                assert media["missing"] == 0 and media["files"][0]["exists"], media
                assert (await call("capcut_windows_status", {}))["draft_access"] in ("read_only", "read_write")
                assert len((await call("capcut_list_timelines", {"draft": "Demo"}))["timelines"]) == 2
                assert not (await call("capcut_list_media_bin", {"draft": "Demo"}))["items"][0]["missing"]
                srt = await call("capcut_get_srt", {"draft": "Demo", "track": 1})
                assert srt["srt"] == "1\n00:00:00,123 --> 00:00:01,123\nXin chào\n\n"
                assert not (await call("capcut_get_srt", {"draft": "Demo", "track": 0}))["total"]
                status = await call("capcut_windows_status", {})
                if status["ffmpeg"] and status["ffprobe"]:
                    video = root / "Kiểm tra.mp4"
                    subprocess.run([status["ffmpeg"], "-v", "error", "-f", "lavfi", "-i",
                                    "color=black:s=320x240:d=2", "-c:v", "mpeg4", str(video)], check=True)
                    qc = await call("capcut_check_render", {"path": str(video), "width": 320})
                    assert {"black", "no_audio_stream"} <= {x["type"] for x in qc["issues"]}, qc
                    print("PASS: FFmpeg render QC")
                    if not (await call("capcut_ui_status", {})).get("capcut_running"):
                        name = "Test dựng"
                        await call("capcut_create_draft", {"name": name, "width": 320, "height": 240, "fps": 25})
                        project = root / name / "draft_content.json"
                        initial = project.read_bytes()
                        ops = [{"tool": "add_video", "args": {"path": str(video)}},
                               {"tool": "split_segment", "args": {"segment_id": "$0.segment_id", "at_s": 1}},
                               {"tool": "add_text", "args": {"text": "Xin chào", "start_s": .25, "duration_s": 1}}]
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
                        target = root / "Kết quả.mp4"
                        output = await call("capcut_export_basic", {"draft": name, "output_path": str(target)})
                        assert target.stat().st_size and abs(output["duration_s"] - 1.2) < .05
                        await call("capcut_restore_backup", {"draft": name, "backup_name": Path(result["backup"]).name})
                        assert not json.loads(project.read_bytes())["tracks"]
                        print("PASS: batch rollback, split, text, update, In/Out, MP4 export and restore")
                    else:
                        print("SKIP: close CapCut to run write tests")
                print(f"PASS: MCP stdio, {len(tools)} tools, drafts, media, markers and comparison")


if __name__ == "__main__":
    asyncio.run(main())
