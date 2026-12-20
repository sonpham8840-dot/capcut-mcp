<p align="center">
  <img src="docs/images/hero-banner.png" alt="CapCut MCP Banner" width="100%">
</p>

<h1 align="center">CapCut MCP</h1>

<p align="center"><a href="README.md">English</a> · <b>Tiếng Việt</b></p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPL--3.0-blue.svg" alt="License: GPL-3.0"></a>
  <img src="https://img.shields.io/badge/macOS-Apple%20Silicon-000000?logo=apple&logoColor=white" alt="macOS Apple Silicon">
  <img src="https://img.shields.io/badge/Windows-10%2F11%20x64-0078D6?logo=windows&logoColor=white" alt="Windows 10/11 x64">
  <img src="https://img.shields.io/badge/MCP%20Tools-152-22D3EE" alt="152 MCP Tools">
  <img src="https://img.shields.io/badge/CapCut-9.9.0%20%E2%80%93%2010.0.7-818CF8" alt="CapCut 9.9.0 - 10.0.7">
</p>

MCP server cho **Claude Code** và **OpenAI Codex** đọc, sửa và điều khiển trực tiếp project CapCut desktop. Các tính năng chính:

- dựng timeline, nhiều timeline trong một project;
- chữ, tìm & tải font online, sticker, shape, hiệu ứng, màu, mask, crop theo tỉ lệ & xoay góc, freeze frame, keyframe;
- âm thanh, phụ đề tự động, kiểm tra âm thanh, vùng In / Out theo từng timeline;
- tìm take, tìm chỗ đọc vấp, tìm draft theo media, tracking vật thể, kiểm tra vùng an toàn có dò mặt;
- tự tìm & relink source thiếu, tự đóng popup "Link media", đóng gói / chuyển project;
- preview đúng từng frame và xuất video bằng chính CapCut.

<p align="center">
  <img src="docs/images/workflow-showcase.png" alt="CapCut MCP Workflow Showcase" width="100%">
  <br>
  <em>Timeline đa track &amp; phụ đề · Tracking &amp; vùng an toàn · Preview từng frame &amp; xuất video</em>
</p>

| Nền tảng | CapCut đã kiểm | Số tool | Cài đặt |
|---|---|---|---|
| **macOS** (Apple Silicon) | 9.9.0, 9.9.7-beta1, 10.0.7-beta1 | 152 | [INSTALL.md](INSTALL.md) |
| **Windows 10/11 x64** | 10.0.0.4298 | bộ chung + 7 tool riêng Windows (bản Windows của các tool điều khiển giao diện) | [windows/README-WINDOWS.md](windows/README-WINDOWS.md) |

Hai bản dùng chung `server.py` và các module `capcut_*`. Lớp điều khiển giao diện CapCut là phần riêng của từng bản:
- **macOS:** `capcut_ui.py` + `CapCutHelper.app` (Accessibility).
- **Windows:** `windows/capcut_ui_win.py` (UI Automation + SendInput).

## Kiến trúc

![Kiến trúc CapCut MCP](docs/images/architecture.svg)

## Cài trên máy Mac

1. Clone repo và chạy script cài đặt:

   ```bash
   git clone https://github.com/sonpham8840-dot/capcut-mcp.git ~/tools/capcut-mcp
   zsh ~/tools/capcut-mcp/install.sh
   ```

   `install.sh` làm các việc sau:
   - đặt git filter đường dẫn home cho `templates/`;
   - đăng ký MCP `capcut`;
   - build và ký `CapCutHelper.app` từ `helper/`;
   - build `bin/capcut-faces` từ `faces/`.

2. Cấp quyền **Accessibility** và **Screen & System Audio Recording** cho "CapCut MCP Helper" trong System Settings → Privacy & Security.
3. Mở phiên Claude mới. Gọi `capcut_ui_status`, rồi `capcut_ui_selfcheck`.

Chi tiết: [INSTALL.md](INSTALL.md). Bản Windows: [windows/README-WINDOWS.md](windows/README-WINDOWS.md).

## Dùng với Codex

`install.sh` đăng ký MCP cho Claude Code (trên Windows, `windows\setup.ps1` tạo `mcp.windows.json` cho Claude). Với OpenAI Codex, thêm một lần bằng Codex CLI (lệnh này ghi vào `~/.codex/config.toml`), rồi mở phiên Codex mới:

- **macOS:**

  ```bash
  codex mcp add capcut -- uv run --quiet --script ~/tools/capcut-mcp/server.py
  ```

- **Windows** (sau khi chạy `windows\setup.ps1`; thay bằng đường dẫn thật của thư mục clone):

  ```powershell
  codex mcp add capcut -- C:\path\to\capcut-mcp\windows\.venv\Scripts\python.exe C:\path\to\capcut-mcp\windows\server_windows.py
  ```

Kiểm tra bằng `codex mcp list`; gỡ bằng `codex mcp remove capcut`. Codex hỏi người dùng duyệt trước khi chạy các tool được đánh dấu nguy hiểm, ví dụ `capcut_trash_draft`.

## Tự cập nhật

MCP chạy sau một lớp **supervisor** mỏng (`capcut_supervisor.py`). AI (Claude Code hoặc Codex) nói chuyện với supervisor, supervisor chạy `server.py` thật như tiến trình con:

- **Kiểm tra bản mới:** lúc khởi động và **mỗi ngày một lần** (`CAPCUT_MCP_UPDATE_HOURS`, mặc định 24, tối thiểu 0,1), supervisor chạy `git fetch` + `merge --ff-only` từ GitHub.
- **Kiểm tra ngay:** gọi tool `capcut_mcp_update`.
- **Dùng code mới ngay trong phiên:** khi commit trong thư mục MCP đổi (do tự cập nhật, `capcut_mcp_update` hay `git pull` tay), supervisor chờ tới lúc không còn lệnh nào đang chạy (rảnh 3 giây). Sau đó nó khởi động lại server, phát lại bước bắt tay MCP, và báo AI nạp lại danh sách tool (`notifications/tools/list_changed`). Phiên dài không cần mở lại.
- **Tự phục hồi:** server con chết giữa chừng thì được chạy lại ngay; lệnh đang dở nhận lỗi "thử lại".
- **Không phải đăng ký lại:** `server.py` chạy trực tiếp tự chuyển sang supervisor, nên đăng ký `uv run --script server.py` cũ vẫn dùng được. Tắt supervisor bằng `CAPCUT_MCP_SUPERVISOR=0`; khi đó server chỉ pull lúc khởi động, code mới dùng từ phiên sau.

**Bỏ qua cập nhật khi:**
- máy offline;
- máy có commit riêng chưa push;
- file code sửa trên máy cũng bị bản mới sửa.

**Xem trạng thái:** `capcut_mcp_update(check=false)` hoặc `capcut_ui_status` → `mcp_update`: commit đang chạy, lần khởi động lại gần nhất, giờ kiểm tra kế tiếp. **Tắt tự pull:** `CAPCUT_MCP_AUTO_UPDATE=0` (vẫn tự khởi động lại sau khi pull tay).

Supervisor tự nó không được nạp lại giữa phiên: sửa `capcut_supervisor.py` có hiệu lực từ phiên sau. Trên máy dev, đổi nhánh hay commit trong thư mục MCP cũng làm server của phiên đang mở khởi động lại với code đó.

Nếu bản mới đổi `helper/`, MCP chỉ báo `helper_changed`. Khi đó chạy lại `install.sh` và cấp lại quyền.

## Khi CapCut cập nhật: `capcut_ui_selfcheck`

Phần điều khiển cửa sổ CapCut (mở project, tua, preview, xuất, đóng popup) dựa vào những thứ CapCut có thể đổi ở bất kỳ bản nào:
- tên các nút trong cây accessibility;
- timecode của player;
- hộp thoại Export;
- popup "Link media".

Vì vậy:
- **Cảnh báo bản lạ:** `capcut_ui_status` báo `version_warning` khi bản CapCut đang cài chưa có trong `TESTED_CAPCUT`:
  - macOS: trong `capcut_ui.py`;
  - Windows: trong `windows/capcut_ui_win.py`.
- **Chạy selfcheck:** `capcut_ui_selfcheck` chạy thật từ đầu đến cuối trên project tạm `zz_mcp_selfcheck`, mất khoảng 40 s trên Mac. Kết quả báo đạt / lỗi cho từng bước.
- **Điều kiện chạy:** cần đóng mọi project thật trước; tool từ chối chạy khi một project không phải `zz_*` đang mở.

Các bước của bản Mac:

| Bước | Kiểm gì |
|---|---|
| `capcut_version` | Bản CapCut (CFBundleVersion) có trong `TESTED_CAPCUT` |
| `helper_permissions` | CapCutHelper có quyền Accessibility + Screen Recording |
| `quit`, `create_draft`, `write_draft` | Thoát CapCut, tạo project tạm (clip test 3 s + chữ) |
| `open_project` | Mở project từ màn hình Home |
| `editor_controls` | Thấy nút Export và timeline trong cây accessibility |
| `timecode_and_seek` | Tua 3 điểm, đọc timecode đúng từng frame |
| `export` | Xuất 1080P mp4, đúng 3 s |
| `popup_reported`, `popup_dismissed` | Project có file thiếu: báo `CAPCUT_POPUP_BLOCKED` khi tắt tự đóng, tự đóng "Link media" khi bật (tắt bằng `popup_check=false`) |

Xong thì CapCut được thoát, project tạm chuyển vào Thùng rác.

Nếu chỉ còn bước `capcut_version` lỗi, tức là mọi bước đều chạy được trên bản CapCut mới. Khi đó thêm bản đó vào `TESTED_CAPCUT` rồi commit. Nếu bước khác lỗi, đừng dùng các tool điều khiển giao diện cho tới khi sửa xong. Đọc và sửa draft trên đĩa vẫn dùng được bình thường.

Bản Windows có các bước tương tự (không có bước kiểm quyền và popup). Bản đó còn trả lại cài đặt hộp Export trong registry sau khi xuất.

## Kiểm thử

- **Smoke test** (không cần CapCut; phần ghi draft tự bỏ qua khi CapCut đang mở):

  ```bash
  cd ~/tools/capcut-mcp && uv run --quiet --no-project --python 3.12 --with 'mcp>=2.3,<3' --with pillow --with fonttools --with numpy --with pyobjc-framework-Vision python tests/smoke_test.py
  ```

  Bản Windows (dùng Python trong venv do `windows\setup.ps1` tạo, không gõ `python` trần vì có thể gọi nhầm bản Microsoft Store): `windows\.venv\Scripts\python.exe tests\smoke_test.py` và `windows\.venv\Scripts\python.exe windows\smoke_test.py`.
- **CI GitHub** (`.github/workflows/test.yml`): pyflakes, smoke test trên runner macOS và Windows. Runner không có CapCut.
- **Với CapCut thật:**
  - `capcut_ui_selfcheck`;
  - checklist đầy đủ (phụ đề, dò mặt, tracking, đóng gói…): [TESTING-MAC.md](TESTING-MAC.md).

## Tài liệu

- [USAGE.md](USAGE.md): từng tính năng, tham số, giới hạn.
- [HANDOFF.md](HANDOFF.md): ghi chú cho người (hoặc Claude) phát triển tiếp: kiến trúc, quy tắc, lỗi đã gặp.
- [INSTALL.md](INSTALL.md): cài và cập nhật trên macOS.
- [windows/README-WINDOWS.md](windows/README-WINDOWS.md): cài, build và khác biệt của bản Windows.

**Quy trình đóng góp / sửa:** fork repo (hoặc tạo nhánh mới nếu có quyền ghi trực tiếp), chạy smoke test trước khi tạo Pull Request hoặc push lên `main`. Máy khác tự kéo về ở phiên sau.

Không có trong repo, mỗi máy tự tạo lại: `backups/`, `locks/`, `cache/`, `.venv-tracker/`, các file binary đã build.

## Bản quyền

Copyright (c) 2026 Son Pham (sonpham8840-dot)

Dự án được phát hành theo giấy phép **GNU General Public License v3.0 (GPL-3.0)** — xem toàn văn trong [LICENSE](LICENSE).

- Bạn được phép sử dụng, chỉnh sửa và phân phối lại mã nguồn.
- Mọi bản chỉnh sửa hoặc sản phẩm phái sinh khi phân phối lại **bắt buộc phải công khai mã nguồn theo cùng giấy phép GPL-3.0** và giữ nguyên thông báo bản quyền.
- Phần mềm được cung cấp nguyên trạng ("AS IS"), không kèm bảo hành dưới bất kỳ hình thức nào.

**Miễn trừ trách nhiệm & nhãn hiệu:** CapCut MCP là dự án độc lập, không liên kết, không được tài trợ hay xác nhận bởi CapCut hoặc ByteDance. "CapCut" và các nhãn hiệu liên quan thuộc quyền sở hữu của chủ sở hữu tương ứng.
