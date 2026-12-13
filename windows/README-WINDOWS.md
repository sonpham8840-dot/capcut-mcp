# CapCut MCP cho Windows x64

Server chạy qua stdio. MCP client sẽ mở tiến trình khi kết nối. Bản này chỉ đọc, không thay đổi project hoặc điều khiển giao diện CapCut.

## Chạy bản ZIP

1. Giải nén vào thư mục cố định. Bản EXE đã kèm Python, chưa ký số.
2. Mở PowerShell tại thư mục vừa giải nén và chạy lệnh sau.

   ~~~powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\configure.ps1
   ~~~

3. Ghép mục `capcut-windows` trong `mcp.windows.json` vào `mcpServers` của client. Nếu client nhận đường dẫn lệnh trực tiếp, chọn `CapCut-MCP-Windows.exe` và để trống đối số. Chạy lại script nếu di chuyển thư mục.
4. Kết nối lại và gọi `capcut_windows_status`, sau đó gọi `capcut_list_drafts`.

Mặc định server tìm trong `%LOCALAPPDATA%\CapCut\User Data\Projects\com.lveditor.draft`, sau đó thử Documents. Có thể truyền thêm `-DraftRoot 'D:\CapCut\Projects\com.lveditor.draft'` cho script. Để kiểm tra video, thêm ffmpeg và ffprobe vào PATH hoặc truyền `-FFmpegDir 'D:\ffmpeg\bin'` cho configure.ps1. File cấu hình chứa đường dẫn riêng của máy, không chia sẻ công khai.

## Chạy từ mã nguồn và build

Giữ nguyên cấu trúc repo vì server dùng chung capcut_writer.py và capcut_review.py ở thư mục gốc. Cài Python 3.11+ x64 (đã thử Python 3.12 trên Windows 11). Từ thư mục windows chạy các lệnh sau.

~~~powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1
~~~

Setup tạo .venv, kiểm thử bằng project giả và sinh cấu hình chạy Python. Build đóng gói EXE, kiểm thử qua MCP stdio rồi tạo `dist\CapCut-MCP-Windows-x64.zip`. Test video chạy khi có cả FFmpeg và ffprobe trong PATH.

## 12 công cụ

- Kiểm tra máy và project bằng `capcut_windows_status`, `capcut_list_drafts`, `capcut_get_draft`.
- Đọc và so sánh timeline bằng `capcut_list_timelines`, `capcut_list_segments`, `capcut_list_markers`, `capcut_compare_timelines`.
- Tìm nguồn và kiểm tra media bằng `capcut_list_media`, `capcut_list_media_bin`, `capcut_find_source`.
- Dùng `capcut_get_srt` với `{"draft":"Demo","track":1}` để lấy chuỗi SRT từ track số 1 (đếm từ 0). Bỏ track để lấy mọi đoạn chữ hiện, kể cả tiêu đề. Khi has_more là true, tăng offset theo limit (mặc định 200) rồi nối các chuỗi srt. Công cụ không ghi file.
- Dùng `capcut_check_render` với đường dẫn video để kiểm tra kích thước, FPS, thời lượng, đoạn đen và âm thanh.

Hỗ trợ draft_info.json hoặc draft_content.json có tracks và materials dạng JSON tương thích. Không hỗ trợ draft mã hóa, ghi timeline, preview hoặc bấm Export. Script probe_windows.py có thể thu ảnh màn hình và dữ liệu project riêng tư, không cần chạy khi cài server.
