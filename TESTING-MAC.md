# Thử nhánh `windows-port` trên Mac trước khi gộp vào `main`

Nhánh này thêm bản Windows và sửa nhiều file dùng chung (`server.py`, `capcut_writer.py`, `capcut_whisper.py`, `tracker.py`, `capcut_lock.py`...). Phần macOS được giữ nguyên ý. CI đã chạy `server.py` trên máy Mac của GitHub (đọc/ghi draft, đủ 149 tool) nhưng máy đó không có CapCut. File này để thử phần **điều khiển CapCut thật** trên Mac: helper, mở project, preview, export, Whisper, tracker.

Thời gian: khoảng 20–30 phút. Chỉ dùng project test tên `zz_*`, không đụng project thật.

---

## 0. Chuẩn bị

- Lưu và đóng mọi project đang làm trong CapCut, rồi thoát CapCut (Cmd+Q).
- Chuẩn bị sẵn trên máy:
  - **Một video ngắn có tiếng nói** (10–30 giây, tiếng Việt hoặc tiếng Anh). Dùng để thử phụ đề.
  - **Một video có mặt người** (vài giây). Dùng để thử kiểm tra vùng an toàn có dò mặt và tracking. Có thể dùng chung video ở trên nếu trong đó có mặt người.
- Đặt hai file vào một thư mục dễ tìm, ví dụ `~/Movies/mcp-test/`.

## 1. Chuyển sang nhánh `windows-port`

Mở Terminal:

```bash
cd ~/tools/capcut-mcp
git status            # phải sạch (không có file code sửa dở)
git fetch origin
git checkout windows-port
git log --oneline -1  # f3e3e74 hoặc mới hơn
```

Không cần chạy lại `install.sh`: helper (`helper/`), `install.sh` và dò mặt (`faces/`) không đổi.

> Khi Mac đang đứng ở nhánh `windows-port`, tự cập nhật sẽ kéo theo nhánh này. Thử xong nhớ quay về `main` (bước 6).

## 2. Test tự động (2 phút, không cần CapCut)

CapCut phải đang **đóng** (phần ghi draft tự bỏ qua khi CapCut mở).

```bash
cd ~/tools/capcut-mcp
uv run --quiet --no-project --python 3.12 \
  --with 'mcp>=2.3,<3' --with pillow --with fonttools --with numpy --with pyobjc-framework-Vision \
  python tests/smoke_test.py
```

Phải thấy 5 dòng `PASS` và cuối cùng là `PASS: smoke test`. Test dùng thư mục tạm, không đụng draft thật.

## 3. Nạp code mới vào Claude

Mở **phiên Claude Code mới** (MCP `capcut` khởi động lại với code của nhánh). Hỏi:

> Gọi capcut_ui_status

Kiểm tra:
- `accessibility` / `screen_recording` vẫn là `true` (quyền của CapCut MCP Helper không đổi).
- `mcp_update.state` là `up_to_date` hoặc `skipped`, không phải `failed`.

## 4. Thử tay với CapCut (dán từng đoạn vào Claude)

Mỗi đoạn dưới đây là một câu nhờ Claude. Ghi lại kết quả vào bảng ở bước 5.

**4.1 Tạo project test và mở trong CapCut**
> Tạo draft `zz_mac_test` 1080x1920 30fps. Thêm video `~/Movies/mcp-test/<video có tiếng nói>` và chữ "Xin chào" từ giây 0.5 dài 2 giây. Sau đó mở project này trong CapCut bằng capcut_open_project.

Mong đợi: CapCut tự mở, vào đúng project `zz_mac_test`; kết quả có `opened` và `seconds`.

**4.2 Xem frame chính xác**
> capcut_preview_frame lúc 1.0 giây, rồi capcut_preview_grid tại 0.5, 1.5, 3 giây.

Mong đợi: ảnh đúng nội dung, `exact: true` cho mọi frame.

**4.3 Kiểm tra trước khi xuất và xuất video**
> capcut_export_check cho zz_mac_test, rồi capcut_export ra `~/Movies/mcp-test/zz_mac_test.mp4`, 1080P, mp4.

Mong đợi: `export_check` có phần thông tin máy (RAM, swap, ổ đĩa). Export tạo đúng file, có `video` (h264, 1080x1920) và `duration_s` khớp project.

**4.4 Đóng / mở lại / popup**
> capcut_dismiss_popups với dry_run=true, rồi capcut_quit, rồi capcut_open_and_watch zz_mac_test trong 20 giây.

Mong đợi: `quit` đóng CapCut bình thường (không bị kill); `open_and_watch` trả `stable: true`.

**4.5 Phụ đề bằng mlx-whisper**
> capcut_quit, rồi capcut_auto_captions cho zz_mac_test, model small, ngôn ngữ vi (hoặc en).

Mong đợi: thêm được track phụ đề khớp lời nói. Lần đầu có thể chậm (tải model).

**4.6 Dò mặt và vùng an toàn**
> Thêm video có mặt người `~/Movies/mcp-test/<video có mặt>` vào zz_mac_test làm nền, rồi capcut_safe_zone_check.

Mong đợi: `face_frames` > 0 và `faces_found` > 0 (dò mặt bằng `bin/capcut-faces`, phần sửa có lỗi import đã được fix).

**4.7 Theo dõi vật thể (nếu máy có `.venv-tracker`)**
> capcut_track_object cho clip video có mặt người trong zz_mac_test, point ở giữa khuôn mặt.

Mong đợi: tạo keyframe theo vật thể, `device` là `mps`. Nếu báo "Tracker environment missing" thì máy chưa cài tracker: bỏ qua mục này.

**4.8 Quản lý project (CapCut phải đóng)**
> capcut_duplicate_draft zz_mac_test thành zz_mac_test_copy, capcut_rename_draft zz_mac_test_copy thành zz_mac_test_2, rồi capcut_package_project zz_mac_test_2 vào `~/Movies/mcp-test/pkg`, capcut_import_package gói đó với tên zz_mac_test_3.

Mong đợi: mở CapCut thấy đủ `zz_mac_test`, `zz_mac_test_2`, `zz_mac_test_3` trên màn hình Home, mở được từng cái.

**4.9 Xoá project test**
> capcut_trash_draft zz_mac_test_2 và zz_mac_test_3.

Mong đợi: hai project biến khỏi CapCut, thư mục nằm trong Thùng rác (Finder).

## 5. Bảng kết quả

| # | Mục | Đạt / Lỗi | Ghi chú (dán lỗi nếu có) |
|---|---|---|---|
| 2 | Test tự động `tests/smoke_test.py` | | |
| 3 | `capcut_ui_status` (quyền, mcp_update) | | |
| 4.1 | Tạo draft + `capcut_open_project` | | |
| 4.2 | `preview_frame` / `preview_grid` exact | | |
| 4.3 | `export_check` + `capcut_export` | | |
| 4.4 | `dismiss_popups` / `quit` / `open_and_watch` | | |
| 4.5 | `auto_captions` (mlx-whisper) | | |
| 4.6 | `safe_zone_check` có dò mặt | | |
| 4.7 | `track_object` (nếu có tracker) | | |
| 4.8 | duplicate / rename / package / import | | |
| 4.9 | `trash_draft` | | |

## 6. Sau khi thử

**Tất cả đạt** → gộp vào `main` và đưa lên GitHub (máy Mac khác sẽ tự cập nhật ở phiên sau):

```bash
cd ~/tools/capcut-mcp
git checkout main
git pull --ff-only
git merge --ff-only windows-port
git push
```

**Có mục lỗi** → quay về `main` để dùng tiếp bản cũ, rồi gửi bảng kết quả (kèm nguyên văn lỗi) cho Claude trên máy Windows để sửa trên nhánh `windows-port`:

```bash
cd ~/tools/capcut-mcp
git checkout main
```

Mở phiên Claude mới sau khi đổi nhánh để MCP chạy lại đúng code.

**Dọn dẹp:** xoá `zz_mac_test` bằng `capcut_trash_draft` (hoặc trong CapCut) và thư mục `~/Movies/mcp-test/` nếu không cần nữa.

---

**Cách nhanh (14/12/2026):** `capcut_ui_selfcheck` tự chạy phần lõi của bước 4 (mở, tua, xuất, popup) trong khoảng 40 s. Checklist trên vẫn dùng khi cần thử phụ đề, dò mặt, tracking, đóng gói.
