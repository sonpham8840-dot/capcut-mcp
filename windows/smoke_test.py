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
        env = {**os.environ, "CAPCUT_DRAFT_ROOT": str(root), "PYTHONDONTWRITEBYTECODE": "1"}
        async with stdio_client(StdioServerParameters(command=sys.argv[1] if len(sys.argv)>1 else sys.executable, args=[] if len(sys.argv)>1 else [str(SERVER)], env=env)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                assert len(tools) == 12
                assert all(t.annotations and t.annotations.read_only_hint for t in tools)

                async def call(name, arguments):
                    answer = await session.call_tool(name, arguments)
                    assert not answer.is_error, answer
                    data = json.loads(answer.content[0].text)
                    assert "error" not in data, data
                    return data

                assert (await call("capcut_list_drafts", {}))["total"] == 1
                assert (await call("capcut_get_draft", {"draft": "Demo"}))["duration_s"] == 2
                assert (await call("capcut_list_segments", {"draft": "Demo", "timeline": "V2"}))["total"] == 2
                assert (await call("capcut_list_markers", {"draft": "Demo"}))["markers"][0]["title"] == "Kiểm tra"
                assert (await call("capcut_find_source", {"query": "Clip.mp4"}))["total"] == 2
                diff = await call("capcut_compare_timelines", {"draft": "Demo", "before": "Main", "after": "V2"})
                assert diff["changes"][0]["fields"]["volume"]["after"] == 0.5
                assert (await call("capcut_list_media", {"draft": "Demo"}))["items"][0]["missing"] is False
                assert (await call("capcut_windows_status", {}))["draft_access"] == "read_only"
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
                print("PASS: MCP stdio, 12 read-only tools, draft formats, media paths, markers and comparison")


if __name__ == "__main__":
    asyncio.run(main())
