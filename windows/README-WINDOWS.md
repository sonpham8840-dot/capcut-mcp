# CapCut MCP cho Windows x64

Server chạy qua stdio. MCP client sẽ mở tiến trình khi kết nối. Bản Windows có đủ bộ công cụ của bản macOS (156 tool): đọc và sửa draft, mở project, xem frame, xuất video bằng chính CapCut, phụ đề tự động bằng Whisper, theo dõi vật thể bằng SAM 2.1, kiểm tra vùng an toàn có nhận diện khuôn mặt, đóng gói và chuyển project. Ngoài ra có các tool riêng điều khiển giao diện CapCut bằng phím, lăn chuột và click thật.

## Chạy bản ZIP

1. Giải nén vào thư mục cố định. Bản EXE đã kèm Python, chưa ký số.
2. Mở PowerShell tại thư mục vừa giải nén và chạy lệnh sau.

   ~~~powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\configure.ps1
   ~~~

3. Ghép mục `capcut-windows` trong `mcp.windows.json` vào `mcpServers` của client. Nếu client nhận đường dẫn lệnh trực tiếp, chọn `CapCut-MCP-Windows.exe` và để trống đối số. Chạy lại script nếu di chuyển thư mục.
4. Kết nối lại và gọi `capcut_windows_status`, sau đó gọi `capcut_list_drafts`.

Mặc định server tìm trong `%LOCALAPPDATA%\CapCut\User Data\Projects\com.lveditor.draft`, sau đó thử Documents. Có thể truyền thêm `-DraftRoot 'D:\CapCut\Projects\com.lveditor.draft'` cho script. Server tự dùng ffmpeg/ffprobe đi kèm CapCut nếu PATH chưa có. File cấu hình chứa đường dẫn riêng của máy, không chia sẻ công khai.

### Thành phần tuỳ chọn

- **Phụ đề, tìm câu, tìm lỗi nói** (`capcut_auto_captions`, `capcut_find_takes`, `capcut_find_words`, `capcut_find_stumbles`, `capcut_transcribe_folder`, `capcut_transcript_words`): cần [uv](https://docs.astral.sh/uv/) (`winget install astral-sh.uv`). Lần gọi đầu uv tự tải faster-whisper và thư viện CUDA (khoảng 1 GB), model tải khi dùng lần đầu. Có card NVIDIA thì chạy GPU, không thì chạy CPU. Không gửi âm thanh lên mạng.
- **Theo dõi vật thể** (`capcut_track_object`, brush mask có tracking): chạy một lần `powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-tracker.ps1` (torch CUDA + transformers, khoảng 3 GB, vào `%LOCALAPPDATA%\CapCutMCP\venv-tracker`).
- **Nhận diện khuôn mặt** cho kiểm tra bố cục dùng bộ nhận diện có sẵn của Windows (`Windows.Media.FaceAnalysis`), không cần cài thêm.

## Chạy từ mã nguồn và build

Giữ nguyên cấu trúc repo vì server dùng chung mã ở thư mục gốc (server.py và các module capcut_*). Cần Python 3.11+ x64 (đã thử 3.12) **hoặc** chỉ cần uv (`winget install astral-sh.uv`): khi máy không có Python thật (python.exe trong WindowsApps chỉ mở Microsoft Store), `setup.ps1` dùng uv tạo `.venv` với Python 3.12 do uv tự tải. Đã thử cài sạch từ `main` theo cách này ngày 14/12/2026: khoảng 40 giây, smoke test đạt. Từ thư mục windows chạy các lệnh sau.

~~~powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1
~~~

Setup tạo .venv, kiểm thử bằng project giả và sinh cấu hình chạy Python. Build đóng gói EXE, kiểm thử qua MCP stdio rồi tạo `dist\CapCut-MCP-Windows-x64.zip`. Phần kiểm thử ghi draft chỉ chạy khi CapCut đang đóng.

## Khác biệt so với macOS

CapCut cho Windows (10.0, Qt) không mở cây accessibility cho phần mềm khác, nên lớp giao diện `capcut_ui_win.py` thay cho CapCutHelper.app theo cách sau, không dùng OCR:

- **Nhận cửa sổ**: tên lớp QML qua UI Automation (`HomeWindow`, `MainWindow`, `ExportWindow`...). Hộp thoại lạ được đóng bằng Escape hoặc nút đóng cửa sổ, không bao giờ bấm nút bên trong. `click_button` của `capcut_dismiss_popups` không dùng được.
- **Project đang mở**: CapCut giữ khoá file `<draft>\.locked`; server kiểm tra khoá này (khoảng 2 ms). Project đang mở trong CapCut thì chỉ đọc; các project khác sửa được khi CapCut vẫn chạy. Tạo, đổi tên, nhân bản, xoá project vẫn cần đóng CapCut.
- **Mở project**: tìm ô project trên màn hình Home bằng điểm ảnh theo thứ tự trong `root_meta_info.json`, click, rồi xác nhận qua `.locked`. Nếu ô không hiện, server đóng CapCut, đẩy project lên đầu danh sách rồi mở lại (giống macOS).
- **Đóng/thoát**: gửi lệnh đóng cửa sổ như nút X (CapCut tự lưu). Không bao giờ kill tiến trình.
- **Timecode và tua chính xác**: server tự học hình các chữ số của timecode ngay trong CapCut (lần đầu khoảng 13 s, lưu ở `%TEMP%\capcut-mcp-ui\tc_glyphs.json`), sau đó đọc timecode từ điểm ảnh. `capcut_preview_frame` / `capcut_preview_grid` tua đúng từng frame bằng phím tắt và click thước thời gian.
- **Xuất video**: CapCut lưu lựa chọn trong hộp Export tại registry `HKCU\Software\Bytedance\CapCut\Modules\Export` và đọc lại khi mở hộp thoại. Server đọc thư mục xuất từ đó; nếu bạn yêu cầu độ phân giải, bitrate, codec hoặc định dạng khác với lần xuất trước, server ghi giá trị mới vào đúng các khoá này (như khi bạn chọn trong hộp thoại) trước khi mở Export. FPS luôn theo project. Sau đó server gõ tên tạm, bấm Export, chờ file ghi xong, đóng màn hình chia sẻ (không bấm Share) và chuyển file đến nơi yêu cầu.
- **Phím tắt**: dùng bộ phím mặc định của CapCut (Ctrl+E xuất, Shift+Z vừa khung timeline, Home/End, mũi tên). Nếu bạn đổi phím tắt trong CapCut, các tool giao diện có thể không chạy đúng.
- `capcut_export_basic`: bản render nhanh bằng FFmpeg không cần CapCut (chỉ cắt ghép, âm thanh, chữ đơn giản) để xem nháp.

## Sau khi CapCut cập nhật

Các tool mở project, xem frame và xuất video điều khiển giao diện CapCut, nên có thể hỏng khi CapCut đổi phiên bản. `capcut_ui_status` hiện `capcut_version` và cảnh báo `version_warning` nếu bản CapCut chưa được kiểm tra với MCP này. Khi đó gọi `capcut_ui_selfcheck`: nó thoát CapCut, tạo project tạm `zz_mcp_selfcheck`, mở, tua 3 điểm, xuất thử, trả lại cài đặt Export như cũ, rồi xoá project tạm vào Thùng rác (khoảng 30 giây). Tool từ chối chạy khi đang mở một project thật. Kết quả liệt kê từng bước đạt / lỗi; bước nào lỗi thì đừng dùng các tool giao diện cho tới khi được sửa (sửa draft trên đĩa vẫn dùng bình thường).

## Điều khiển giao diện CapCut bằng phím và chuột

Tương đương CapCutHelper.app trên macOS, nằm trong `input_windows.py` (SendInput, không cần quyền riêng):

- `capcut_ui_status`: các cửa sổ CapCut, màn hình hiện tại (home/editor), project đang mở, hộp thoại, app đang ở trước, và các vùng `window`, `toolbar`, `media`, `library_categories`, `player`, `properties`, `timeline` (tỉ lệ 0..1 của cửa sổ chính).
- `capcut_ui_screenshot`: chụp cửa sổ chính, kể cả khi bị che, có thể cắt theo vùng.
- `capcut_ui_scroll`: lăn chuột thật tại một vùng hoặc điểm. 100 point = 1 nấc. `modifiers:"ctrl"` để zoom timeline, `"shift"` để cuộn ngang.
- `capcut_ui_key`: phím tắt như `space`, `left`/`right` (1 frame), `ctrl+b`, `ctrl+z`, `delete`, có `repeat`. `cmd` của macOS được gửi thành `ctrl`. Phím Windows bị chặn.
- `capcut_ui_type`: gõ Unicode (cả tiếng Việt) vào ô đang focus.
- `capcut_ui_click`: click/double-click/chuột phải thật tại điểm (tỉ lệ cửa sổ).

Mỗi lệnh đưa CapCut lên trước, kiểm tra CapCut vẫn ở foreground trước từng nhóm sự kiện (nếu app khác chiếm focus thì dừng, không gửi tiếp), luôn nhả phím bổ trợ, trả con trỏ chuột về chỗ cũ và mặc định trả focus về app trước đó. Không di chuột trong lúc lệnh chạy. Nếu CapCut chạy bằng quyền admin thì server cũng phải chạy bằng quyền admin, nếu không Windows chặn input.

Hỗ trợ draft_content.json (Windows) hoặc draft_info.json (macOS) dạng JSON; không sửa được draft mã hoá. Script probe_windows.py có thể thu ảnh màn hình và dữ liệu project riêng tư, không cần chạy khi cài server.
