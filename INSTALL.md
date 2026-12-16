# Cài CapCut MCP trên máy khác

MCP này cho Claude Code đọc và sửa trực tiếp project CapCut desktop (152 tool: tạo draft, nhiều timeline trong một project, tạo/ẩn/mute track, thêm clip / chữ / sticker / shape / audio, freeze frame, keyframe, transition, hiệu ứng, màu, mask, crop tỉ lệ & xoay góc, tốc độ, phụ đề, text template, style dựng, tìm take, tìm chỗ đọc vấp, cắt dồn timeline, chèn B-roll, tự động tìm & relink source thiếu, tự tắt popup `'Link media'`, kiểm tra âm thanh, xuất phụ đề SRT / VTT và stem âm thanh, preview, xuất video…). Chi tiết từng tính năng ở `USAGE.md`. Ghi chú cho người (hoặc Claude) phát triển tiếp ở `HANDOFF.md`.

> **Windows:** xem `windows/README-WINDOWS.md` (bản EXE trong ZIP, hoặc chạy từ mã nguồn bằng `windows\setup.ps1`; cùng repo, cùng nhánh `main`; bản Windows chưa tự cập nhật, chạy `git pull` rồi mở phiên mới). Phần dưới đây là cho macOS.

## Yêu cầu
- macOS, nên dùng chip Apple Silicon (phụ đề tự động và tracking chạy bằng GPU Apple).
- CapCut desktop, đã thử với bản 9.9.0. Bản khác có thể lệch định dạng.
- Claude Code (app Claude desktop hoặc CLI).
- Homebrew. Script tự cài `uv` và `ffmpeg` nếu thiếu.

## Cài đặt
1. Giải nén vào `~/tools/capcut-mcp` (có thể đặt chỗ khác; script tự lấy đường dẫn).
2. Chạy:
   ```bash
   zsh ~/tools/capcut-mcp/install.sh
   ```
   Nếu cần Mask Brush bám vật thể (SAM 2.1, tải khoảng 1 GB), chạy thêm:
   ```bash
   zsh ~/tools/capcut-mcp/install.sh --tracker
   ```
3. Mở phiên Claude Code mới. Hỏi thử: "liệt kê project CapCut của tôi".

## Lưu ý khi dùng
- **Draft đang mở trong CapCut thì không sửa được** (server tự chặn). Draft khác vẫn sửa được khi CapCut đang bật. Tạo / đổi tên / nhân bản / xoá draft cần đóng hẳn CapCut.
- Mỗi lần sửa đều tự backup vào `backups/<tên draft>/` (mặc định giữ 30 bản mới nhất mỗi draft, chỉnh qua biến môi trường `CAPCUT_MCP_MAX_BACKUPS`). Khôi phục bằng tool `capcut_restore_backup`.
- `install.sh` tự biên dịch thêm `bin/capcut-faces` từ `faces/main.swift` (binary Apple Vision dò mặt cho `capcut_safe_zone_check`, không cần cấp quyền).
- Mở CapCut lại để xem kết quả. Các tính năng AI (xoá nền, enhance, stabilize, giảm nhiễu, optical flow) chỉ bật công tắc; CapCut tự xử lý khi mở project.
- Các danh sách transition / hiệu ứng / filter / sticker lấy từ tài nguyên CapCut trên máy. Lần đầu trên máy mới, gọi tool liệt kê với `refresh=true` để quét lại. Tải tài nguyên chưa dùng bằng `capcut_search_resources` và `capcut_download_resources`.
- Mẫu mask, HSL / curves / color wheel, filter và sticker trỏ tới gói tài nguyên trong cache CapCut. Script cài đã đổi đường dẫn sang máy mới, nhưng nếu máy mới chưa từng dùng các tính năng đó thì gói có thể chưa có. Cách chắc ăn: trong CapCut, áp thử mỗi loại một lần (một mask, HSL, curves, color wheel) để CapCut tự tải. Phần này chưa thử trên máy thứ hai.
- Các tool dùng giao diện CapCut (cuộn, chụp, mở project, preview, export) dùng một app trợ giúp `CapCutHelper.app` (mã ở `helper/main.swift`). Cấp cho nó quyền **Accessibility** và **Screen Recording** (System Settings → Privacy & Security; Screen Recording phải thêm tay bằng nút +). Gọi `capcut_ui_status(request_permissions=true)` để nó hiện trong danh sách. Màn hình phải mở khoá khi các tool này bấm.
- Phụ đề tự động dùng mlx-whisper. Lần đầu sẽ tải mô hình (small khoảng 0,5 GB, large-v3-turbo khoảng 1,6 GB).
- Style dựng `TikTok Vietmap` (`templates/styles/`) dùng font **Gilmer Heavy**. Cài font này vào máy mới (Font Book) trước khi dùng `capcut_apply_style`, nếu không CapCut sẽ thay font khác.
- Gói có kèm preset chữ đã lưu (`templates/user_text_presets.json`, ví dụ preset `Vietmap`); các preset này cũng cần đúng font đã dùng.
- `capcut_validate` dùng hồ sơ giá trị lấy từ các project của máy cũ (`cache/field_profile.json`). Muốn dựng lại theo project của máy mới thì gọi với `refresh_profile=true`.

## Gói này không kèm
- `backups/` (backup project của máy cũ), `.venv-tracker/` (tạo lại bằng `--tracker`), các file `*.bak-*` (bản sao mã cũ), `locks/` (khoá giữa các phiên), `cache/transcripts/` (bản chép lời source video của máy cũ).


## Cài từ GitHub và tự cập nhật
1. Có quyền vào repo `sonpham8840-dot/capcut-mcp` (chủ repo mời tài khoản GitHub của máy này), cài `gh` (`brew install gh`) và chạy `gh auth login` một lần.
2. `gh repo clone sonpham8840-dot/capcut-mcp ~/tools/capcut-mcp` rồi `zsh ~/tools/capcut-mcp/install.sh`.
3. Từ đó MCP tự `git pull` lúc khởi động và mỗi ngày một lần, rồi tự khởi động lại khi rảnh: bản mới dùng được ngay trong phiên đang mở (gọi `capcut_mcp_update` để kiểm tra ngay). Xem trạng thái bằng `capcut_ui_status` (mục `mcp_update`). Tắt: đặt biến môi trường `CAPCUT_MCP_AUTO_UPDATE=0` cho MCP.
4. Nếu bản mới báo `helper_changed`: chạy lại `install.sh` và cấp lại quyền Accessibility + Screen Recording cho "CapCut MCP Helper".

## Sau khi CapCut cập nhật
Gọi `capcut_ui_selfcheck` (khoảng 40 s, đóng project thật trước). `capcut_ui_status` báo `version_warning` khi bản CapCut chưa được kiểm. Nếu chỉ còn bước `capcut_version` lỗi, thêm bản đó vào `TESTED_CAPCUT` trong `capcut_ui.py`, commit và push.
