<p align="center">
  <img src="docs/images/hero-banner.png" alt="CapCut MCP Banner" width="100%">
</p>

<h1 align="center">CapCut MCP</h1>

<p align="center"><b>English</b> · <a href="README.vi.md">Tiếng Việt</a></p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPL--3.0-blue.svg" alt="License: GPL-3.0"></a>
  <img src="https://img.shields.io/badge/macOS-Apple%20Silicon-000000?logo=apple&logoColor=white" alt="macOS Apple Silicon">
  <img src="https://img.shields.io/badge/Windows-10%2F11%20x64-0078D6?logo=windows&logoColor=white" alt="Windows 10/11 x64">
  <img src="https://img.shields.io/badge/MCP%20Tools-152-22D3EE" alt="152 MCP Tools">
  <img src="https://img.shields.io/badge/CapCut-9.9.0%20%E2%80%93%2010.0.7-818CF8" alt="CapCut 9.9.0 - 10.0.7">
</p>

**CapCut MCP** is a Model Context Protocol (MCP) server that lets **Claude Code** and **OpenAI Codex** read, edit and
drive **CapCut desktop** projects on **macOS and Windows**. It is AI video editing automation for CapCut: the AI builds
the timeline, adds text, captions and effects, checks the result frame by frame and exports the video through CapCut
itself.

Main features:

- build timelines, including several timelines in one project;
- text, online font search & download, stickers, shapes, effects, color, masks, aspect-ratio crop & rotation, freeze
  frame, keyframes;
- audio, automatic captions (subtitles), loudness / audio check, per-timeline In / Out range;
- find the best take, find stumbles in speech, find drafts by media, object tracking, safe-zone check with face
  detection;
- find & relink missing source media, dismiss the "Link media" popup automatically, package / move projects;
- frame-exact preview and video export with CapCut itself.

<p align="center">
  <img src="docs/images/workflow-showcase.png" alt="CapCut MCP Workflow Showcase" width="100%">
  <br>
  <em>Multi-track timeline &amp; captions · Tracking &amp; safe zones · Frame-exact preview &amp; export</em>
</p>

## What you can ask

Once the MCP is connected, you talk to Claude or Codex in plain language, for example:

- "Make a new project from these three clips, cut the stumbles and add auto captions."
- "Put a title in the first 3 seconds and keep it inside the TikTok safe zone."
- "Find the best take of each line and drop the rest."
- "Show me frames at 1 s, 5 s and 10 s, then export 1080p."

## Platforms

| Platform | CapCut tested | Tools | Install |
|---|---|---|---|
| **macOS** (Apple Silicon) | 9.9.0, 9.9.7-beta1, 10.0.7-beta1 | 152 | [INSTALL.md](INSTALL.md) |
| **Windows 10/11 x64** | 10.0.0.4298 | shared set + 7 Windows-only tools (Windows versions of the UI-driving tools) | [windows/README-WINDOWS.md](windows/README-WINDOWS.md) |

Both builds share `server.py` and the `capcut_*` modules. The layer that drives the CapCut window is specific to each
platform:
- **macOS:** `capcut_ui.py` + `CapCutHelper.app` (Accessibility).
- **Windows:** `windows/capcut_ui_win.py` (UI Automation + SendInput).

## Architecture

![CapCut MCP architecture](docs/images/architecture.svg)

## Install on macOS

1. Clone the repo and run the install script:

   ```bash
   git clone https://github.com/sonpham8840-dot/capcut-mcp.git ~/tools/capcut-mcp
   zsh ~/tools/capcut-mcp/install.sh
   ```

   `install.sh`:
   - sets the home-path git filter for `templates/`;
   - registers the `capcut` MCP;
   - builds and signs `CapCutHelper.app` from `helper/`;
   - builds `bin/capcut-faces` from `faces/`.

2. Grant **Accessibility** and **Screen & System Audio Recording** to "CapCut MCP Helper" in System Settings → Privacy
   & Security.
3. Start a new Claude session. Call `capcut_ui_status`, then `capcut_ui_selfcheck`.

Details: [INSTALL.md](INSTALL.md). Windows: [windows/README-WINDOWS.md](windows/README-WINDOWS.md).

## Use with Codex

`install.sh` registers the MCP for Claude Code (on Windows, `windows\setup.ps1` writes `mcp.windows.json` for Claude).
For OpenAI Codex, add it once with the Codex CLI (it writes `~/.codex/config.toml`), then start a new Codex session:

- **macOS:**

  ```bash
  codex mcp add capcut -- uv run --quiet --script ~/tools/capcut-mcp/server.py
  ```

- **Windows** (after `windows\setup.ps1`; use the full path of your clone):

  ```powershell
  codex mcp add capcut -- C:\path\to\capcut-mcp\windows\.venv\Scripts\python.exe C:\path\to\capcut-mcp\windows\server_windows.py
  ```

Check it with `codex mcp list`; remove it with `codex mcp remove capcut`. Codex asks for your approval before tools
marked destructive, such as `capcut_trash_draft`.

## Self-update

The MCP runs behind a thin **supervisor** (`capcut_supervisor.py`). The AI client talks to the supervisor, which runs the
real `server.py` as a child process:

- **Update check:** at start and **once a day** (`CAPCUT_MCP_UPDATE_HOURS`, default 24, minimum 0.1) the supervisor runs
  `git fetch` + `merge --ff-only` from GitHub.
- **Check now:** call the `capcut_mcp_update` tool.
- **New code in the same session:** when the commit in the MCP folder changes (self-update, `capcut_mcp_update` or a
  manual `git pull`), the supervisor waits until no request is running (3 s idle). It then restarts the server, replays
  the MCP handshake and tells the client to reload the tool list (`notifications/tools/list_changed`). Long sessions do
  not need to be reopened.
- **Self-healing:** a child server that dies is started again at once; the request in progress gets a "retry" error.
- **No re-registration:** `server.py` run directly switches to the supervisor by itself, so an old
  `uv run --script server.py` registration keeps working. Turn the supervisor off with `CAPCUT_MCP_SUPERVISOR=0`; the
  server then pulls only at start and new code is used from the next session.

**Updates are skipped when:**
- the machine is offline;
- the machine has its own unpushed commits;
- a code file edited locally is also changed by the update.

**Status:** `capcut_mcp_update(check=false)` or `capcut_ui_status` → `mcp_update`: running commit, last restart, next
check. **Turn off auto-pull:** `CAPCUT_MCP_AUTO_UPDATE=0` (a manual pull still restarts the server).

The supervisor itself is not reloaded mid-session: changes to `capcut_supervisor.py` apply from the next session. On a
development machine, switching branches or committing in the MCP folder also restarts the open session's server with
that code.

If an update changes `helper/`, the MCP only reports `helper_changed`. Run `install.sh` again and grant the permissions
again.

The supervisor currently runs on macOS; the Windows build picks up new code from the next session.

## When CapCut updates: `capcut_ui_selfcheck`

Driving the CapCut window (open project, seek, preview, export, dismiss popups) depends on things CapCut may change in
any release:
- button names in the accessibility tree;
- the player timecode;
- the Export dialog;
- the "Link media" popup.

So:
- **Unknown-build warning:** `capcut_ui_status` reports `version_warning` when the installed CapCut build is not in
  `TESTED_CAPCUT`:
  - macOS: in `capcut_ui.py`;
  - Windows: in `windows/capcut_ui_win.py`.
- **Self-check:** `capcut_ui_selfcheck` runs end to end on a throwaway project `zz_mcp_selfcheck`, about 40 s on a Mac,
  and reports pass / fail for each step.
- **Precondition:** close every real project first; the tool refuses to run while a project not named `zz_*` is open.

Mac steps:

| Step | Checks |
|---|---|
| `capcut_version` | The CapCut build (CFBundleVersion) is in `TESTED_CAPCUT` |
| `helper_permissions` | CapCutHelper has Accessibility + Screen Recording |
| `quit`, `create_draft`, `write_draft` | Quit CapCut, create the throwaway project (3 s test clip + text) |
| `open_project` | Open the project from the Home screen |
| `editor_controls` | The Export button and the timeline are in the accessibility tree |
| `timecode_and_seek` | Seek to 3 points and read a frame-exact timecode |
| `export` | Export 1080P mp4, exactly 3 s |
| `popup_reported`, `popup_dismissed` | A project with missing files: reports `CAPCUT_POPUP_BLOCKED` with auto-dismiss off, dismisses "Link media" with it on (skip with `popup_check=false`) |

Afterwards CapCut is quit and the throwaway project goes to the Trash.

If only `capcut_version` fails, every step works on the new CapCut build: add it to `TESTED_CAPCUT` and commit. If
another step fails, do not use the UI-driving tools until it is fixed. Reading and editing drafts on disk still works.

The Windows build has similar steps (no permission or popup steps). It also restores the Export dialog's saved settings
in the registry after exporting, and moves the throwaway project to the Recycle Bin.

## Testing

- **Smoke test** (no CapCut needed; draft-writing parts are skipped while CapCut is open):

  ```bash
  cd ~/tools/capcut-mcp && uv run --quiet --no-project --python 3.12 --with 'mcp>=2.3,<3' --with pillow --with fonttools --with numpy --with pyobjc-framework-Vision python tests/smoke_test.py
  ```

  Windows (use the venv made by `windows\setup.ps1`; a bare `python` may hit the Microsoft Store stub):
  `windows\.venv\Scripts\python.exe tests\smoke_test.py` and `windows\.venv\Scripts\python.exe windows\smoke_test.py`.
- **GitHub CI** (`.github/workflows/test.yml`): pyflakes, smoke tests on macOS and Windows runners. The runners have no
  CapCut.
- **With real CapCut:**
  - `capcut_ui_selfcheck`;
  - the full checklist (captions, face detection, tracking, packaging…): [TESTING-MAC.md](TESTING-MAC.md).

## Documentation

- [USAGE.md](USAGE.md): every feature, its parameters and limits.
- [HANDOFF.md](HANDOFF.md): notes for whoever (or whichever Claude) develops it next: architecture, rules, known
  issues.
- [INSTALL.md](INSTALL.md): install and update on macOS.
- [windows/README-WINDOWS.md](windows/README-WINDOWS.md): install, build and differences of the Windows build.

Most of these documents are in Vietnamese.

**Contributing:** fork the repo (or make a new branch if you have write access) and run the smoke tests before opening
a Pull Request. Other machines pull the change in their next session.

Not in the repo, recreated on each machine: `backups/`, `locks/`, `cache/`, `.venv-tracker/`, built binaries.

## License

Copyright (c) 2026 Son Pham (sonpham8840-dot)

Released under the **GNU General Public License v3.0 (GPL-3.0)**; full text in [LICENSE](LICENSE).

- You may use, modify and redistribute the source code.
- Any modified version or derivative work you distribute **must publish its source under the same GPL-3.0 license**
  and keep the copyright notice.
- The software is provided "AS IS", without warranty of any kind.

**Disclaimer & trademarks:** CapCut MCP is an independent project, not affiliated with, sponsored or endorsed by CapCut
or ByteDance. "CapCut" and related marks belong to their respective owners.
