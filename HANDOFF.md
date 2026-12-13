# Bàn giao CapCut MCP (cập nhật 11/12/2026)

File này để phiên Claude mới (kể cả sau khi đổi tài khoản) làm tiếp đúng chỗ. **Đọc file này rồi đến `USAGE.md`** (USAGE là tài liệu chi tiết từng tính năng, kèm kết quả đã thử trong CapCut).

## Trạng thái hiện tại
- MCP đăng ký ở `~/.claude.json` → `mcpServers.capcut` (`uv run --quiet --script ~/tools/capcut-mcp/server.py`). Cấu hình này nằm trên máy, không theo tài khoản.
- **138 tool**, đã kiểm thử với CapCut 9.9.0 / 9.9.7-beta1 trên macOS. Mọi tính năng ghi trong USAGE.md đều đã mở trong CapCut xem, trừ các mục ghi "chưa đối chiếu / chưa thử".
- Không có việc nào đang làm dở. CapCut đang đóng; không còn draft test `zz_*` nào (đã chuyển vào Thùng rác).

## Đa nền tảng: một nhánh `main` cho cả macOS và Windows
- **Một code chung, không tách nhánh theo nền tảng.** `server.py` + các `capcut_*.py` là phần chung. Chỗ khác nhau giữa hai hệ điều hành chỉ nằm ở: `capcut_paths.py` (đường dẫn, tiến trình, thùng rác, `uv`), lớp giao diện (`capcut_ui.py` + CapCutHelper.app trên Mac / `windows/capcut_ui_win.py` + `windows/input_windows.py` trên Windows, cùng tên hàm), Whisper (`capcut_whisper.py`: mlx-whisper / faster-whisper), dò mặt (`bin/capcut-faces` / `windows/faces_windows.py`), entry (`server.py` / `windows/server_windows.py`).
- **Quy tắc khi thêm tool mới:**
  1. Viết tool trong `server.py`, chỉ gọi hàm chung (`cw.*`, `cpaths.*`, `cui.*`). Không gọi lệnh riêng của một hệ điều hành ngay trong tool (`/usr/bin/...`, `osascript`, `lsof`, `pgrep`, `sysctl`, `ps`, `select` trên pipe, `st_blocks`, `winreg`, `ctypes.windll`...): đặt vào `capcut_paths.py` hoặc module riêng với nhánh `if WINDOWS` / `os.name == "nt"`.
  2. Cần thao tác mới trên giao diện CapCut: thêm hàm cùng tên vào **cả** `capcut_ui.py` và `windows/capcut_ui_win.py` (bên nào chưa làm được thì báo `UIError` rõ ràng, không để thiếu hàm).
  3. File draft chính: dùng `cw.draft_file(folder)` (Mac `draft_info.json`, Windows `draft_content.json`), không viết cứng tên file. Đường dẫn ghi vào draft: `cw._fold()` / `cpaths.draft_path()`.
  4. Tool chỉ chạy được trên một nền tảng: vẫn đăng ký, trả lỗi rõ ràng ở nền tảng kia; hoặc ẩn bằng `UNAVAILABLE` trong `windows/server_windows.py` và ghi lý do. Tool chỉ có trên Windows nằm trong `WINDOWS_OWN`.
  5. Thêm tên tool vào `MUST_HAVE` trong `tests/smoke_test.py` nếu nó phải có trên cả hai nền tảng.
- **Kiểm tra:** `.github/workflows/test.yml` chạy mỗi lần push / pull request: pyflakes toàn repo (phải sạch), `tests/smoke_test.py` trên máy macOS và Windows của GitHub (đọc/ghi draft giả, đủ tool, các đường code theo nền tảng như export_check / cache_report / safe_zone_check), cộng `windows/smoke_test.py`. Máy GitHub không có CapCut: phần điều khiển giao diện vẫn thử tay trên Mac và PC thật.
- **Quy trình:** làm trên nhánh phụ → CI xanh trên cả hai → thử tay phần giao diện trên máy liên quan → gộp vào `main` (Mac tự kéo `main` khi mở phiên mới; Windows chưa bật tự cập nhật vì filter `homepath` dùng sed / $HOME kiểu Mac và chưa thử trên Windows: cập nhật bằng `git pull`). Chạy test tại máy: `python tests/smoke_test.py` (Mac: `uv run --with 'mcp>=2.3,<3' --with pillow --with fonttools --with numpy --with pyobjc-framework-Vision python tests/smoke_test.py`; Windows: `windows\.venv\Scripts\python.exe tests\smoke_test.py`). Phần ghi tự bỏ qua khi CapCut đang chạy.
- Biến môi trường cho test: `CAPCUT_DRAFT_ROOT`, `CAPCUT_MCP_BACKUPS`, `CAPCUT_MCP_LOCKS`, `CAPCUT_MCP_AUTO_UPDATE=0`.

## Bản Windows (13/12/2026)
- Thư mục `windows/`: `server_windows.py` (entry), `input_windows.py` (SendInput, chụp cửa sổ bằng PrintWindow), `capcut_ui_win.py` (cùng API với `capcut_ui.py`; `server_windows` đặt `sys.modules["capcut_ui"]` trước khi import `server`), `faces_windows.py` (Windows.Media.FaceAnalysis thay `bin/capcut-faces`), `setup-tracker.ps1` (venv SAM ở `%LOCALAPPDATA%\CapCutMCP\venv-tracker`), `render_windows.py` (render FFmpeg cơ bản = `capcut_export_basic`).
- Đăng ký **mọi tool của `server.py`** (155 = 149 chung + 6 riêng Windows: `capcut_windows_status`, `capcut_get_srt`, `capcut_ui_key/type/click`, `capcut_export_basic`). `CAPCUT_MCP_SKIP_TOOLS` ẩn tool theo tên.
- Đường dẫn chung nằm ở `capcut_paths.py` (draft root, Apps, cache, `draft_content.json` trên Windows, `.locked` kiểm tra bằng CreateFileW share=0 → lỗi 32 = đang mở, Recycle Bin, `uv`, `disk_bytes`).
- CapCut Windows 10.0 (Qt 6.2) **không có cây accessibility** (thử cả cờ screen reader). Không dùng OCR. Nhận cửa sổ bằng lớp QML qua UIA (`HomeWindow`, `MainWindow`, `ExportWindow_QMLTYPE_*`, `EditPanel` = overlay player bỏ qua, `MessageWindow` ở góc = toast bỏ qua).
- Home: ô project 124 px trên nền (9,9,9), thứ tự = `root_meta_info.json` theo `tm_draft_modified` giảm dần; `_grid` dò bằng điểm ảnh. Đóng editor = WM_CLOSE cửa sổ MainWindow (về Home, lưu); WM_CLOSE Home = thoát.
- Timecode player (chữ xanh ngọc, font không đều: "1" hẹp): `learn_timecode` học mẫu cường độ từ CapCut (Home = 00:00:00:00, Right ×1..9, rồi thêm các frame đến fps+12 để có mẫu ở pha lệch pixel), cache `%TEMP%\capcut-mcp-ui\tc_glyphs.json`; `_decode` đọc tuần tự. Đã đọc đúng 91/91 frame; seek trúng frame.
- Export: phím mặc định **Ctrl+E** (keymap `Custom1` trong `Config/Shortcut/combined.json` KHÔNG phải bộ đang dùng khi `currentKeymapIndex=0`). Cài đặt hộp Export ở registry `HKCU\Software\Bytedance\CapCut\Modules\Export` (`Resolution`, `CodeRate`, `CustomBitRate`, `codec`, `Format`, `FrameRate`, `ExportPath`). Hộp thoại hiện fps của project bất kể `FrameRate`. Ô tên ở (0.81, 0.151), nút Export (0.817, 0.958) của cửa sổ 720×663. Xong = cửa sổ đổi sang trang chia sẻ (720×633, có nút Share: không bấm); CapCut giữ file mở tới khi đóng trang đó. Đã thử 13/12/2026: ghi Format=mp4, Resolution=720P rồi mở Export thì hộp thoại hiện đúng 720P / mp4 (sau đó trả lại giá trị cũ); xuất với cài đặt trùng chạy trọn 4,6 s.
- Whisper: worker faster-whisper (`_WORKER_WIN` trong `capcut_whisper.py`, `uv run --with faster-whisper nvidia-cublas-cu12 nvidia-cudnn-cu12`), CUDA rồi lùi CPU int8; dùng DLL CUDA/cuDNN trong torch của venv-tracker (khỏi tải nvidia-*), đọc wav trực tiếp bằng wave (PyAV 15+ làm hỏng decode_audio của faster-whisper). Đã thử: small, GPU, 4,2 s lần đầu / 0,3 s khi nóng. SAM (đã thử: cuda, 31 frame 320x180, 14,8 s lần đầu / 3,8 s; venv cần torchvision): `tracker.py`/`capcut_sam.py` dùng thread thay `select` trên Windows, device cuda.
- Test: `windows/smoke_test.py` (stdio, 155 tool; phần ghi chỉ chạy khi CapCut đóng). Draft test trên máy Windows: `MCP-Win-Test-1312`, `zz_win_test`.

## Git / GitHub
- Repo private `sonpham8840-dot/capcut-mcp` (nhánh `main`, push bằng `gh` HTTPS). Commit dùng email noreply của GitHub (cấu hình riêng trong repo). `.gitignore` bỏ backups / cache / locks / venv / binary đã build. Sửa xong thì commit + push.
- **Tự cập nhật (`capcut_update.py`, 11/12/2026):** mỗi lần server khởi động, một thread nền `git fetch` + `merge --ff-only` từ `origin/main`; code mới dùng từ phiên sau. Bỏ qua khi: offline, không phải clone, `CAPCUT_MCP_AUTO_UPDATE=0`, máy có commit riêng (máy dev này: luôn "ahead" cho tới khi push), hoặc file code sửa ở máy cũng bị bản mới sửa. Template (catalog quét lại trên máy) trùng với bản mới thì lấy bản mới, bản máy cất ở `backups/update/<giờ>/`. `faces/` đổi → tự build `bin/capcut-faces`; `helper/` đổi → chỉ báo chạy `install.sh` (build lại helper mất quyền). Trạng thái: `cache/update_status.json`, hiện ở `capcut_ui_status.mcp_update`.
- **Filter `homepath`** (`.gitattributes`, cấu hình trong `.git/config` do `install.sh` / `capcut_update.ensure_filter` đặt): repo lưu `__HOME__/` trong `templates/*.json`, checkout đổi thành home của máy, nên `git status` không thấy khác biệt do tên user. Clone mới phải chạy `install.sh` (đặt filter + viết lại templates).
- **Quy trình:** sửa trên máy này → commit + push; máy khác tự kéo khi mở phiên Claude mới.
- **Thử trên máy Mac thứ hai (11/12/2026):** cài từ GitHub theo INSTALL.md, kiểm tra a–d (git status sạch, đường dẫn home đúng, `mcp_update` up_to_date, thấy draft) đạt; mục e: push `4e62134` → máy kia mở phiên mới, `mcp_update` = updated lên `4e62134`. Tự cập nhật đã chạy thật giữa 2 máy.

## Các file
| File | Vai trò |
|---|---|
| `server.py` | Khai báo toàn bộ tool MCP (docstring = mô tả cho Claude) |
| `capcut_writer.py` | Lõi đọc / ghi `draft_info.json` + `draft_meta_info.json` (kho media), backup trước mỗi lần ghi |
| `capcut_timelines.py` | Quản lý nhiều timeline trong cùng project (`Timelines/project.json`, `Timelines/<id>/draft_info.json`, `timeline_layout.json`, `draft_biz_config.json`) |
| `capcut_presets.py` | Preset chữ (saved / capcut / project) |
| `capcut_captions.py` | Phụ đề tự động bằng mlx-whisper trên máy |
| `capcut_audio.py` | Thư viện SFX / nhạc, tách âm, voice changer, beat |
| `capcut_ui.py` + `CapCutHelper.app` (`helper/main.swift`, `helper/Info.plist`, `helper/AppIcon.icns`, `helper/make_icon.py`) | App trợ giúp "CapCut MCP Helper" (bundle id `local.capcut-mcp.helper2`, bản 2 từ 25/11/2026): chạy sẵn qua socket `$TMPDIR/capcut-mcp-ui/helper.sock`, tự tắt sau 10 phút rảnh; cuộn, chụp cửa sổ, bấm chuột / phím / gõ, đọc accessibility. Bản 1 (`local.capcut-mcp.helper`) đã vào Thùng rác |
| `capcut_shapes.py` | Shapes: khung, elip, đường kẻ, mũi tên, đa giác (track sticker) |
| `capcut_tracking.py` | Overlay bám vật thể: SAM 2.1 dò box → keyframe vị trí / cỡ |
| `capcut_validate.py` | Lint draft theo giá trị CapCut từng ghi (hồ sơ từ mọi draft) + lỗi cấu trúc |
| `capcut_broll.py` | Chèn B-roll theo lời thoại: tách tiếng MC, cắt + đặt B-roll trên track chính, chuyển cảnh + Woosh |
| `capcut_texttemplate.py` | Text template (nhân bản từ draft) + Bubble (effect text_shape) |
| `capcut_layout.py` | Vùng an toàn + che mặt (Vision qua `bin/capcut-faces`) |
| `capcut_clipfx.py` | Hiệu ứng gắn clip, làm mờ vùng (bản sao + Blur + mask, có bám) |
| `capcut_layers.py` | Thứ tự track, MC tách nền trên hiệu ứng |
| `capcut_exportplan.py` | Kiểm tra trước khi xuất, chia phần + nối |
| `capcut_update.py` | Tự cập nhật từ GitHub khi server khởi động + filter đường dẫn home cho templates |
| `capcut_lock.py` | Khoá giữa các phiên Claude (giao diện CapCut, từng draft) + ai vừa ghi draft nào |
| `capcut_audiocheck.py` | Dựng lại tiếng timeline bằng ffmpeg, đo LUFS / peak / nhạc so với giọng / SFX / im lặng |
| `capcut_pool.py` | Bộ worker song song dùng chung (spawn, mọi nhân, giữ suốt phiên; `CAPCUT_MCP_WORKERS` để giới hạn). Hàm gửi vào pool phải nằm ở module (không trong server.py) |
| `capcut_whisper.py` | Tiến trình mlx-whisper chạy sẵn (giữ model, tự tắt sau 10 phút rảnh) cho phụ đề và chép lời take |
| `capcut_library.py` | Tìm / tải tài nguyên mới từ danh sách online CapCut đã cache (`Cache/ressdk_db/*/rp.db`) |
| `INSTALL.md` + `install.sh` | Cài sang máy khác: đổi đường dẫn home trong templates, đăng ký MCP, ký lại helper, biên dịch `bin/capcut-faces`, tạo `.venv-tracker` (`--tracker`) |
| `tracker.py` + `.venv-tracker/` | Mask Brush bám vật thể (SAM 2.1) |
| `templates/*.json` | Mẫu JSON lấy từ draft thật + các catalog (quét lại bằng `refresh=true`) |
| `templates/user_text_presets.json` | Preset chữ người dùng tự lưu (hiện trống) |
| `backups/<draft>/` | Backup tự động trước mỗi lần sửa (~191 MB, tự xoay vòng giữ 30 bản mới nhất/draft qua `CAPCUT_MCP_MAX_BACKUPS`) |

## Nhóm tính năng đã có (chi tiết trong USAGE.md)
- **App trợ giúp chạy sẵn (25/11/2026):** mỗi lệnh giao diện ~0,1 ms thay vì mở app (~0,1–0,4 s); preview 1,7 s, lưới 6 khung 6,8 s, export 10,8 s. Có icon. Quyền đã cấp lại cho bản 2.
- **Hiệu năng giao diện (25/11/2026):** preview 4,6 → 2,8 s, lưới 6 khung 28 → 12 s, export ~27 → ~15 s (OCR hộp Export bằng Vision, bỏ qua menu đã đúng), mở / đóng CapCut dò nhanh hơn. Bản trước: `*.bak-uiperf`.
- **Hiệu năng (25/11/2026):** mỗi lệnh sửa nhanh 14–30 lần (lint có cache, bớt pgrep / lsof), quét draft và index tài nguyên song song, Whisper chạy sẵn, đo âm thanh song song. Số đo trong USAGE.md mục "Hiệu năng và kiểm tra lỗi". Bản mã trước đợt này: `*.bak-perf`.
- **Vùng an toàn / hiệu ứng clip / lớp / xuất an toàn (02/12/2026):** `capcut_safe_zone_check` (`capcut_layout.py`, dò mặt `bin/capcut-faces` từ `faces/main.swift`), `capcut_add_clip_effect` / `capcut_blur_region` (`capcut_clipfx.py`), `capcut_list_tracks` / `capcut_move_track` / `capcut_reorder_tracks` / `capcut_cutout_layer` (`capcut_layers.py`), `capcut_export_check` / `capcut_export_parts` (`capcut_exportplan.py`).
- **Text template + Bubble (22/11/2026):** `capcut_list_text_templates` / `capcut_add_text_template` (nhân bản mẫu đã dùng trong draft), `capcut_list_bubbles` / `capcut_set_text_bubble` (`capcut_texttemplate.py`).
- **Âm thanh + B-roll (22/11/2026):** `capcut_audio_fix` (cân giọng, hạ SFX, về LUFS mục tiêu; không ducking), `capcut_insert_broll` (`capcut_broll.py`).
- **Kiểm tra + callout (21/11/2026):** `capcut_validate` (`capcut_validate.py`, hồ sơ `cache/field_profile.json`, ngoại lệ `templates/validate_allow.json`; mọi lệnh ghi tự cảnh báo ở mục `check`), `capcut_open_and_watch`, `capcut_callout`, `capcut_punch_in`. `pick_track` giờ đặt chữ / sticker trên mọi lớp hình đang hiện.
- **Shapes (21/11/2026):** `capcut_add_shape` / `capcut_update_shape` / `capcut_list_shapes` (`capcut_shapes.py`, mẫu `templates/shape.json`), có nền chuyển màu. `capcut_track_object` (`capcut_tracking.py`): overlay bám vật thể bằng keyframe (SAM 2.1), thay cho Tracking Pro của CapCut.
- **Song song + âm thanh (21/11/2026):** ghi draft khác khi CapCut bật, `capcut_wait_closed`, `capcut_sessions`, khoá draft / giao diện giữa các phiên (`capcut_lock.py`, file khoá ở `locks/`), `capcut_audio_check` (`capcut_audiocheck.py`).
- **Style + take:** `capcut_extract_style` / `capcut_list_styles` / `capcut_apply_style` (`capcut_style.py`, hồ sơ ở `templates/styles/`); `capcut_transcribe_folder` / `capcut_find_takes` / `capcut_find_words` (`capcut_takes.py`, cache ở `cache/transcripts/`).
- **Track / sửa hàng loạt:** `capcut_name_track`, mọi `track_index` nhận tên / id track, track có tên không bị bỏ khi rỗng; `capcut_batch` (nhiều op, một lần ghi, lỗi thì không ghi, tham chiếu `$N.key`).
- **Project / timeline:** tỉ lệ X/Y riêng (Uniform scale tắt, cả keyframe), tạo draft, thêm video / ảnh / audio / chữ / sticker / hiệu ứng / filter / adjustment layer, tách, dời / cắt, xoá, keyframe, transition, tốc độ + speed curve, backup / khôi phục.
- **Màu & hình:** LUT, adjust, HSL, curves, color wheel, filter có sẵn, mask (kể cả Brush bám vật thể, keyframe mask cho clip và lớp Adjustment), blend mode, canvas, crop (tỉ lệ Free), chroma key, xoá nền / enhance / stabilize / denoise video / optical flow (bật công tắc, CapCut tự xử lý).
- **Chữ:** đo kích thước thật (`capcut_measure_text`, hệ số rộng canvas ÷ 1080), chỉnh cỡ theo độ rộng (`fit_width`), sửa mọi thuộc tính, rich text theo từng đoạn, Case, Glow, nền 2 kiểu, chữ dọc, bóng, animation in / out / loop / caption karaoke (+ mode / direction, áp hàng loạt), preset chữ, nhập phụ đề SRT / VTT / Whisper JSON, phụ đề tự động trên máy.
- **Media:** kho media (import / xem / gỡ), relink file mất, thay media của clip.
- **Audio:** fade, khử ồn, thư viện SFX / nhạc đã tải, tách âm khỏi video, voice changer, beat marker (tay / tự dò).
- **Tải tài nguyên mới:** tìm và tải transition / filter / hiệu ứng / animation / sticker chưa từng dùng (`capcut_search_resources`, `capcut_download_resources`).
- **Giao diện CapCut:** `capcut_ui_scroll` (4 hướng), `capcut_ui_screenshot`, `capcut_ui_status`, `capcut_open_project`, `capcut_preview_frame` (tua đúng khung ở mọi độ dài project, trả riêng khung video), `capcut_preview_grid` (nhiều mốc → một ảnh lưới), `capcut_quit`, `capcut_export` (xuất bằng chính CapCut rồi chuyển file, kiểm tra bằng ffprobe; bỏ trống output_path → `<thư mục dự án>/edit/<project>_vN.mp4`, có `subfolder`, tự tạo thư mục, `dry_run`; `bitrate=<Kbps>` cho Custom).
- **Quản lý project:** `capcut_set_project` (tỉ lệ / fps), `capcut_rename_draft` (đổi cả thư mục), `capcut_duplicate_draft`, `capcut_trash_draft`.

## Quy ước làm việc đã dùng (nên giữ)
1. **Draft đang mở trong CapCut thì không ghi được** (server tự chặn; draft khác ghi được khi CapCut vẫn bật; tạo / đổi tên / nhân bản / xoá draft vẫn cần CapCut đóng hẳn). Nếu người dùng đang mở project của họ thì **không tự đóng**; hỏi trước, hoặc dùng `capcut_wait_closed`. Khi họ đồng ý, đóng bằng menu CapCut → Quit (CapCut tự lưu project). Nhiều phiên Claude dùng chung có khoá (`capcut_lock.py`, `capcut_sessions`).
2. **Làm theo dữ liệu thật**: tìm mẫu trong 514 draft trên máy (`~/Movies/CapCut/User Data/Projects/com.lveditor.draft`). Không có mẫu thì tạo mẫu trong CapCut (bấm thao tác trên giao diện) rồi so file trước / sau.
3. **Luôn kiểm tra trong CapCut** trên một draft test tên `zz_<tính năng>_test`, so số trên giao diện với số đã ghi. Xong thì: đóng CapCut, gỡ dòng của draft khỏi `root_meta_info.json` (backup vào `backups/`), chuyển thư mục draft vào Thùng rác (Finder), không xoá hẳn.
4. Ghi kết quả thử (ngày, số đã đối chiếu, chỗ chưa đối chiếu) vào USAGE.md.
5. Tool mới chỉ hiện với Claude sau khi **mở phiên mới hoặc kết nối lại MCP capcut**. Trong phiên đang build, gọi thẳng hàm Python (`uv run --with "mcp>=2.3,<3" python -c "import server; ..."`).

## Những điểm dễ vấp (đã gặp, đã xử lý)
- Hàm chạy trong `capcut_pool` phải ở cấp module và import được; worker là spawn nên import lại server.py (~0,7 s mỗi worker, một lần mỗi phiên). Đừng đổi sang fork (server có thread).
- `capcut_ui.seek` nhớ thang thước timeline trong `_CAL` (theo vị trí / độ rộng timeline, độ dài project, fps); lệch > 12 khung thì tự bỏ và đo lại. Vision OCR chỉ dùng chế độ nhanh (accurate lỗi ANE trên máy này).
- `cache/rp_index/` nhớ kết quả quét từng `rp.db`; xoá đi nếu nghi index sai. `templates/validate_allow.json` giờ có crop, `SmartComplementFrame`, primary wheels.
- Tách tiếng khỏi video phải ghi **cả** `has_sound_separated = true` lẫn `extra_type_option |= 1`, thiếu cờ sau thì CapCut phát tiếng hai lần.
- Thời gian trong draft là **µs**. Keyframe của clip theo **thời gian nguồn** (`source_start + t × speed`). Beat cũng theo thời gian nguồn. Caption `words` theo **ms** tính từ đầu đoạn chữ. Style range của chữ tính theo **UTF-16**.
- `check_flag` của chữ: bit 8 viền, 16 nền, 32 bóng, 64 glow. Thiếu bit thì CapCut bỏ qua tính năng.
- Căn lề chữ dọc: trên = 3, giữa = 1, dưới = 4.
- Audio lấy từ thư viện phải có `local_material_id` trống, không thì CapCut hiện mp3 tên băm trong bảng Media.
- CapCut **bỏ qua cuộn chuột giả lập**; chỉ nhận cuộn kiểu trackpad, phải đưa CapCut lên trước. Việc này đã gói trong `capcut_ui_scroll`.
- **Đừng build lại `CapCutHelper.app`** trừ khi thật cần (chữ ký ad-hoc theo cdhash: build lại là mất quyền; cách cấp lại và đọc nhật ký tccd ở USAGE.md mục "App trợ giúp chạy sẵn"). Sửa `helper/main.swift` xong phải dựng cả bundle như `install.sh` (Info.plist, icon, ký, lsregister). app ký ad-hoc, build lại có thể mất quyền Accessibility / Screen Recording (người dùng phải bật lại; Screen Recording phải thêm tay bằng nút +). Logic mới nên viết trong `capcut_ui.py`. Nếu buộc phải build lại: `capcut_ui._helper` tự quay về app cũ khi app mới thiếu quyền, nếu app cũ còn (cách đã dùng khi gộp).
- Bảng thuộc tính CapCut không cuộn bằng app_scroll của computer-use; dùng `capcut_ui_scroll` (gọi `capcut_ui.scroll(...)` từ Python nếu tool chưa hiện).

## Việc còn mở / gợi ý làm tiếp
- **Đề xuất sau khi dựng 2 video (20/11/2026), nhóm 1–4 đã xong, sau video TikTok thêm style + tìm take (xong):** 3b và 4b xong 21/11/2026 (đã thử cả trong CapCut). Còn (5) punch-in + callout xong 21/11/2026; còn chèn B-roll, tự hạ nhạc khi có lời, (6) xuất audio lời thoại theo timeline + phụ đề theo timeline đã cắt.
- **Text:** Text effects, Text template (chỉ mẫu đã dùng trong draft; tự dựng từ gói tải về chưa làm), Bubble đã xong. Opacity, Curve, nút căn theo khung đã xong (20/11/2026). Glow X / Y-offset chưa đối chiếu số.
- **Audio:** Normalize loudness (CapCut tự đo; `file_id` chưa suy ra được), Enhance voice / Isolate voice (AI của CapCut), thông số Echo chưa đối chiếu trên giao diện.
- **Media:** relink mới kiểm tra qua dữ liệu, chưa xem trong CapCut. Subprojects chưa làm.
- **Crop:** đã có `capcut_set_clip_crop` (Free). Chưa làm tỉ lệ cố định, xoay trong hộp Crop, keyframe crop.
- **Khác chưa làm:** marker (`time_marks`, mốc thời gian chưa rõ), Velocity effects, Custom removal, AI remove, giọng đọc AI. (Export đã xong: `capcut_export`.)
- Tải tài nguyên: `effect_type 1` là Text effect (trước đây xếp nhầm vào sticker). Chưa hỗ trợ font (mã 10), text template (6; 48 là mẫu khác), giọng đọc AI, AI avatar. Danh sách chỉ gồm bảng CapCut đã từng hiện; có thể dùng `capcut_ui_scroll` để cuộn qua các bảng cho CapCut cache thêm.

## Môi trường
- CapCut 9.8.0 (đã tự cập nhật lên **9.9.0** ngày 27/11/2026), Mac M4 16 GB, `uv` ở `/opt/homebrew/bin/uv`, `ffmpeg` / `ffprobe` trong PATH.
- Whisper: `mlx-community/whisper-small-mlx` đã có sẵn trong cache Hugging Face; `large-v3-turbo` sẽ tải khoảng 1,6 GB khi dùng lần đầu.
- Quyền macOS đã bật cho `CapCutHelper.app`: Accessibility + Screen Recording (22/11/2026). Mục cũ CapCutUIHelper / CapCutClickHelper trong System Settings có thể xoá.

## Sửa sau project SpeedMapM2_3buoc (26/11/2026)
- `add_effect` (và mẫu hiệu ứng trong `templates/effects.json`, `capcut_library`) ghi `enable_mask=False`; CapCut 9.8 luôn ghi `True` (đếm trên 516 draft: 241 True, 0 False). Đã đổi thành `True`, lint không còn báo.
- `add_audio` / `update_segment(volume=…)` trên audio ghi `last_nonzero_volume = volume`; CapCut luôn giữ 1.0 cho segment audio (chỉ segment video mới mang giá trị volume). Đã sửa. Phiên dựng trước phải vá tay 4 lần.
- `split_segment` trả thêm `left_id` / `right_id` (dùng được `$N.right_id` trong `capcut_batch`), vẫn giữ `first` / `second`.
- Bản cũ: `capcut_writer.py.bak-sm`, `capcut_library.py.bak-sm`.
- Tool mới (26/11): `capcut_ripple_cut` (Draft.ripple_cut trong writer), `capcut_transcript_words`, `capcut_find_stumbles` (`capcut_stumbles.py`), `capcut_vary_text_animations`, `capcut_analyze_music` (`capcut_music.py`). `capcut_search_resources` nhận nhiều từ khoá. Chi tiết ở USAGE.md mục "Sau project SpeedMap M2". Đã ghi thật và mở thử trong CapCut (xem dòng dưới).
- Thử ghi thật 26/11 trên bản sao `zz_ripple_test` (đã xoá): `ripple_cut` 2 khoảng + `vary_text_animations` + `add_effect` + đổi volume audio → lint sạch, CapCut mở ổn 61 s, khung ở chỗ cắt đúng.
- Lỗi giao diện tìm ra khi thử: mở project từ màn hình chính ngay sau khi server vừa ghi draft đó thì hay báo "The editor did not open in time" (CapCut xếp lại ô project sau khi khởi động, cú bấm rơi vào chỗ trống). `click_project_tile` giờ tìm lại ô và bấm lại (tối đa 4 lần, cách 4 s). Bản cũ `capcut_ui.py.bak-tileretry`.

## Lỗi ghi nhận khi xuất 3 video Ford 4K trên CapCut 9.9.0 (27/11/2026)
*(Ghi nhận trong phiên xuất `Ford_DK-MF139`, `TS-3K_TS-5K_Sosanh`, `TS-5K_Daily` ở 4K / 50000 Kbps. **Đã sửa 27/11/2026, xem "Nguyên nhân thật và bản sửa" bên dưới**; giả thuyết trong các gạch đầu dòng này một phần chưa đúng.)*

- **Không giành lại focus cửa sổ trên macOS khi app khác đang che (`helper/main.swift`, `capcut_ui.py`):** `CapCutHelper.app` dùng `app.activate(options: [.activateAllWindows])`, trên macOS hiện tại không kéo CapCut lên trước được khi app khác (vd. cửa sổ Antigravity 2560×1410) đang ở tiền cảnh. Hậu quả: `click_abs` vào `ExportSharpnessInput` / `automationcancel` và `key("escape")` rơi vào app phía trên → `capcut_export` báo `'4K' is not a resolution option. CapCut offers: ` và `close_export_dialog()` cũng không đóng được hộp thoại.
  - *Hướng sửa (ở `capcut_ui.py`, không cần build lại `CapCutHelper.app`):* trước `click_abs` / `key`, nếu `front_app() != CAPCUT_BUNDLE` thì chạy `/usr/bin/open -b com.lemon.lvoverseas` và đợi CapCut lên tiền cảnh.
- **CapCut 9.9.0 tạm ẩn phần tử AX `ExportDialog` khi đang ở màn hình tiến trình Exporting (`capcut_ui.py`):** trong lúc render (đã tới 94,1%), `_one("exportdialog")` trả về `None` dù cửa sổ `Export-<tên>` vẫn `on_screen: true`, làm `export_open_project` báo lỗi giả `"The export dialog closed before the export finished (cancelled or an error)."` trong khi CapCut vẫn render tiếp đến xong (lúc xong thì `ExportDialog`, `automationcloseBtn`, `publish_pc_btn` hiện lại bình thường).
  - *Hướng sửa:* trong vòng chờ render của `export_open_project`, chỉ coi hộp thoại đã đóng khi cả `_one("exportdialog")` là `None` **và** không còn cửa sổ `on_screen` nào có `title` bắt đầu bằng `"Export-"` (đọc qua `_run("windows")`).
- **Khởi động lại CapCut bị hụt khi chuyển project (`launch_capcut`, `switch=True`):** khi chuyển từ `TS-3K_TS-5K_Sosanh` sang `TS-5K_Daily`, lần gọi đầu chờ hết 60 s rồi báo `"CapCut started but no window appeared."` (kiểm tra ngay sau đó thấy CapCut không còn chạy; gọi lại lần 2 thì mở và xuất ổn).
  - *Hướng sửa:* trong `launch_capcut` / `_open_in_editor`, nếu tiến trình CapCut thoát giữa chừng hoặc quá thời gian chờ không có cửa sổ, thử `open -g -b` lại 1 lần trước khi báo lỗi.
- **`ffprobe` trong `capcut_export` chưa báo `bit_rate` (`server.py`):** `_set_kbps` bấm vào ô Custom Kbps theo toạ độ cố định, nên bổ sung `bit_rate` vào lệnh `ffprobe` cuối hàm `capcut_export` để tự kiểm chứng bitrate thực tế (tránh trường hợp bấm trượt vẫn giữ mức cũ mà không phát hiện).
- **Tìm draft theo tên có thể sót project chung thư mục nguồn:** chỉ 1 trong 3 video Ford có chữ `Ford` trong tên draft (`Ford_DK-MF139`); 2 video còn lại (`TS-3K_TS-5K_Sosanh`, `TS-5K_Daily`) chỉ nhận diện được qua đường dẫn media trong `draft_info.json` (`.../source/Ford/...`).

### Nguyên nhân thật và bản sửa (27/11/2026, kiểm bằng log hệ thống macOS + thử lại)
- **Focus:** helper vẫn kéo được CapCut lên (thử 2/2 với Finder). Log `SETFRONT` 08:35–08:43 cho thấy **Antigravity giành lại focus giữa các bước** của lần xuất; helper không kiểm lại trước khi gửi phím/click (và sau 1,5 s chưa lên vẫn gửi) → phím rơi vào Antigravity (cả `cmd+a` + gõ tên file!). Sửa: `capcut_ui.ensure_front()` chạy trước mọi `click` / `click_abs` / `key` / `type_text`: nếu CapCut không ở trên thì `open -b` (tối đa 3 lần trong 3 s), không lên được thì `FocusError` và **không gửi gì**. `close_export_dialog` bỏ qua khi không giành được focus. Thử: app khác liên tục giành focus → FocusError sau 3,1 s, không phím nào đi.
- **Mở lại hụt:** log: CapCut thoát 08:43:31, sau đó **không có yêu cầu khởi động nào** tới 08:45:37 → `open -g -b` gửi khi LaunchServices còn đang dọn app vừa thoát nên bị bỏ qua; `launch_capcut` chỉ gửi một lần. (Mọi lần CapCut 9.9 thoát đều là tự SIGKILL sau khi lưu, kể cả Quit bình thường, không phải crash.) Sửa: `quit_capcut` chờ `lsappinfo` hết thấy CapCut (≤ 8 s) + 0,3 s; `launch_capcut` gửi lại `open` nếu 6 s chưa có tiến trình (tối đa 3 lần), báo rõ khi không khởi động được. Thử: 3 vòng đóng/mở 2–3 s; giả lập `open` đầu bị rơi → vẫn mở được sau 8,7 s.
- **"Hộp thoại đóng trước khi xong":** không tái hiện (xuất 4K TS-5K_Daily, đọc 46 lần trong 31 s, hộp thoại luôn thấy, kể cả khi app khác ở trên). Có lẽ CapCut bận (cuối render 4K dài) trả cây AX thiếu. Sửa: chỉ coi là đóng khi thiếu 4 lần đọc liên tiếp **và** không còn cửa sổ `Export-…` on_screen (`_export_window_open`, danh sách cửa sổ không phụ thuộc CapCut trả lời); lỗi đọc AX không tính là đóng.
- **Bitrate:** `capcut_export` trả `video.kbps` (ffprobe `bit_rate`) và `bitrate_warning` khi lệch ngoài 0,6–1,4 lần mức Kbps đã đặt. Thử 20000 Kbps → ra 18454 Kbps, không cảnh báo.

## Sửa và bổ sung sau loạt edit cuối T11 – đầu T12 (10/12/2026)
- **Âm thanh (`capcut_audiocheck.py`):** `collect()` bỏ qua các clip bị ẩn/tắt (`visible: false`) và track audio có cờ ẩn (`attribute & 2`), tránh `capcut_audio_check` / `capcut_audio_fix` đo nhầm track nháp đã tắt (như trong `Teyes_CC4`).
- **Phân tích nhạc (`capcut_music.py`, `capcut_audio.py`):** ghim `--python 3.11 --with librosa<1.0` (tránh segfault `rc=139` của Python 3.13 + `librosa 1.0.1` trên macOS arm64), chạy tuần tự khi chỉ có 1 bài, giới hạn pool `min(3, len(jobs))` worker và tự fallback tuần tự nếu `ProcessPoolExecutor` lỗi.
- **Batch (`server.py`):** thay `inspect.getsource()` bằng danh sách tĩnh `BATCH_TOOLS` (71 tool ghi, gồm cả `capcut_vary_text_animations` đọc `_BATCH["d"]`); hỗ trợ alias `$N.track_index` ↔ `$N.track` trong `deref`.
- **Quản lý track & hiển thị segment (`capcut_writer.py`, `capcut_layers.py`, `server.py`):**
  - Thêm `capcut_create_track`, `capcut_set_track_state` (`muted` / `hidden`), `capcut_get_segment` (soi chi tiết transform, crop, material, hiệu ứng/LUT/HSL/curves/wheels/mask/fade, keyframe).
  - Hỗ trợ `track_index="new"` khi thêm/chuyển segment, sửa lỗi `track_index=0` trên draft mới chưa có track, thêm `visible: bool` cho `capcut_update_segment`, và hiện `visible`/`muted`/`hidden`/`hidden_segments` trong `capcut_list_tracks` và `capcut_list_segments`.
- **Giao diện (`capcut_ui.py`, không chạm `CapCutHelper.app`):** thêm `_dismiss_popup()` và thử lại khi bị popup CapCut 9.9 chắn lúc mở project (`click_project_tile`), mở hộp Export (`export_open_project`), hoặc thoát (`quit_capcut`); lỗi trả về kèm danh sách cửa sổ đang mở.
- **Bảo trì & cài đặt:** dựng lại `cache/field_profile.json` theo CapCut 9.9 (532 draft, `S770_TVC` hết báo `'GenAiVideoExpand'`), thêm xoay vòng backup tự động (30/draft, 20 `root_meta_info`), cập nhật `install.sh` để build `bin/capcut-faces`, dọn `backups/` (`1,3 GB → 191 MB`) và xoá 54 file/thư mục `*.bak-*` cũ.
- **Nhiều timeline trong cùng project (`capcut_timelines.py`, `capcut_writer.py`, `server.py`):** thêm 5 tool (`capcut_list_timelines`, `capcut_create_timeline`, `capcut_switch_timeline`, `capcut_rename_timeline`, `capcut_delete_timeline`) và cập nhật `capcut_get_draft` (`active_timeline` / `timelines`). Đã kiểm thử trực tiếp trong CapCut 9.9 trên `zz_multitimeline_test` (3 tab `Timeline 01`, `Version 2`, `Copy of TL1`): mở ổn định 32 s, player hiển thị đúng tab đang active, CapCut lưu/đóng giữ nguyên cả 3 timeline; thử chuyển/đổi tên/xoá/khôi phục backup sạch sẽ.
- **Tự động link source thiếu & chốt chặn popup bất ngờ (`capcut_writer.py`, `capcut_ui.py`, `server.py`):**
  - Relink media: nâng cấp `capcut_relink_media` hỗ trợ `auto=True` tìm source 4 tầng (thư mục chỉ định `search_dirs`, đổi home/volume, quét thư mục lân cận/cha, và Spotlight `mdfind`) kèm đối chiếu nhiều ứng viên (tối đa 8 file theo loại, thời lượng ±0,25 s, kích thước ảnh); tích hợp `auto_relink=True` vào `capcut_open_project` / `capcut_export`.
  - Universal popup guard: thay cơ chế dò tiêu đề hẹp bằng `inspect_popups()` dùng truy vấn AX lọc theo role (`axwindow`, `axsheet`, `axdialog`) + `_capcut_windows()` (tránh chạm giới hạn 4.000 phần tử và tự bỏ qua overlay không tiêu đề/không nội dung nhỏ ở góc như `183×88` của CapCut 9.9), trích xuất chữ/nút trong hộp thoại, và `dismiss_popups_detailed()` đóng nhiều tầng có xác minh sau mỗi bước (nút an toàn P0/P1/P2 → `Escape` → nút góc cửa sổ phụ; tuyệt đối không bấm nút xoá/nâng cấp/trả tiền/đăng nhập, bỏ qua cửa sổ `Export-...` khi `allow_export=False`). Tích hợp tự phục hồi vào `launch_capcut`, `click_project_tile`, `_open_in_editor`, `seek`, `export_open_project`, `scroll`, `quit_capcut`, `capcut_ui_status`, `capcut_open_and_watch`, và nâng cấp `capcut_dismiss_popups(max_rounds=4, allow_export=False, click_button=None, dry_run=False)`. Đã pass 6 unit test offline và kiểm thử trực tiếp trên CapCut 9.9 (`zz_missing_link_test`, `zz_popup_guard_test`).
- **Kiểm tra & vá tương thích CapCut `9.9.7-beta1` (11/12/2026, `capcut_ui.py`):** thêm chờ ổn định 0,8 s trong `launch_capcut` khi tile vừa hiện và tăng số lần thử bấm tile trong `click_project_tile` lên 6 lần để tránh kẹt cold-start khi mở từ Home; cập nhật `AREAS` theo bố cục 3 cột mới (Player ở giữa), bổ sung `_player_box(win)` định vị khung Player động theo AX (`currentprogress|` + `playerplaybtn`), và sửa `_canvas_rect` 2 bước (ngưỡng hàng 0,08 + tinh lọc theo cột) để `capcut_preview_frame` cắt chuẩn khung dọc 9:16 trong Player rộng. Đã kiểm thử toàn quy trình trên `zz_update_smoke_test`: tạo draft/video/text/2 timeline, `capcut_validate` sạch (0 lỗi/0 cảnh báo), `capcut_audio_check`, `capcut_open_project` (3,1–3,6 s), toàn bộ AX selector, `capcut_preview_frame` (`cropped=True`, `673×1200`), `capcut_export` MP4 1080×1920 30 fps (2,0 s), và `capcut_quit`.

## Xuất phụ đề / stem, ducking, timeline đích (11/12/2026)
*(Antigravity viết code + thử thật trên CapCut 9.9.7-beta1, hết quota lúc đang ghi tài liệu; Claude rà lại, sửa 2 điểm, thử lại và ghi tài liệu.)*
- **`capcut_export_subtitles`** (server.py): xuất chữ trên timeline ra `srt` / `vtt` / `txt` (bỏ `output_path` thì trả nội dung). Lọc `track_index`, `only_captions` (chỉ phụ đề tự động / có `words`), bỏ track / clip ẩn trừ khi `include_hidden`, chọn `timeline`. Chỉ đọc, chạy được khi CapCut đang mở.
- **`capcut_export_audio`** (`capcut_audiocheck.export_audio`): dựng lại tiếng timeline đã cắt rồi xuất `voice` / `music` / `sfx` / `other` / `mix` hoặc `all` (mỗi stem một file) ra wav (24-bit) / mp3 320k / m4a / aac / flac, kèm LUFS / true peak. Đây là bản dựng lại bằng ffmpeg (không qua limiter của CapCut; file CapCut xuất thường nhỏ hơn ~0,3–1 LU).
- **Ducking trong `capcut_audio_fix`:** `duck_music` (**mặc định tắt**, người dùng đã dặn không tự hạ nhạc; chỉ bật khi được yêu cầu), `duck_db` 10, `duck_fade_s` 0,35, `duck_hold_s` 0,7: dò đoạn nói từ stem voice (momentary > I−12 LU), ghi keyframe `KFTypeVolume` ease trên clip nhạc, rồi bước gain chung nhân cả keyframe. Clip nhạc **đã có keyframe volume** (fade tay, lần duck trước) bị bỏ qua, ghi vào `notes`; `duck_overwrite=true` để thay.
- **Timeline đích:** `timeline="…"` (tên hoặc id) cho `capcut_open_project`, `capcut_export`, `capcut_preview_frame`, `capcut_preview_grid`, `capcut_export_subtitles`, `capcut_export_audio`. Mở / xuất tab khác tab đang active thì phải đóng CapCut (`switch=true`), server tự `switch_timeline` rồi mở. Helper mới trong `capcut_timelines.py`: `active_timeline_id`, `resolve_timeline_info`, `secondary_timeline_paths`.
- **Relink mọi timeline:** `capcut_relink_media(all_timelines=True)` (mặc định) sửa cả `Timelines/<id>/draft_info.json` của tab phụ (backup `<stamp>_tl_<id8>_draft_info.json`), trả `timelines_checked` / `timelines_updated`; `count_missing_media` đếm cả tab phụ.
- **Đã thử:** (AGY, `zz_feat3_test`, CapCut 9.9.7-beta1) duck đúng −10,0 dB ở 2 đoạn nói, 9 keyframe, mix −14,0 LUFS; SRT 2 dòng đúng giờ; stem voice / mix; relink file ở tab `TL2_16x9`; xuất MP4 1920×1080 từ `timeline="TL2_16x9"`; mở lại `Timeline 01`; validate sạch cả 2 tab. (Claude, `zz_duckfix_test`) ducking mặc định không chạy; nhạc có keyframe tay bị bỏ qua kèm note; `duck_overwrite` thì duck; SRT / stem `all` (voice −14,0, mix −14,0); validate sạch. Hai draft test đã vào Thùng rác.

## Popup "Link media" treo ở Teyes_CC4 (11/12/2026)
- **Nguyên nhân:** `C7856.MP4` chỉ nằm trong kho Media (không trên timeline) và đã bị chuyển sang `T12/VML_Camdo/source`. `count_missing_media` chỉ đếm file trên timeline → trả 0 → `auto_relink` không chạy → popup hiện mỗi lần mở. Popup này **không đưa nút ra accessibility** (0 nút), chỉ đóng được bằng Escape, mà Escape cần CapCut ở trên cùng; app khác giữ focus là kẹt.
- **Sửa:** `count_missing_media` đếm cả `draft_meta_info.json` (`draft_materials` type 0, `file_Path`). Đã relink C7856 (backup trong `backups/Teyes_CC4/`); mở lại: không còn popup, 5,2 s.
- `inspect_popups` bỏ qua màn hình chờ của CapCut ("loadingText: Interface is being loaded…", `_is_loading_overlay`). Trước đó bộ đóng popup bấm Escape vào màn hình này lúc đang nạp project.
- `_open_in_editor` trả `popups_still_open` + `warning` khi vẫn còn popup sau lúc mở, thay vì im lặng để các lệnh sau kẹt.
- Nút nổi "Cancel" (icon khung nét đứt) giữa timeline = vùng **In / Out** đang được mark (xem mục dưới); không chặn tua / preview.

## Vùng In / Out để xuất một đoạn (11/12/2026)
- CapCut 9.9.7: phím **I / O** trên timeline mark vùng xuất; hiện dải sáng + nút nổi "Cancel". Lưu ở `draft_info.json → config.export_range = {start, duration}` (µs; `null` khi không có), cả bản sao `Timelines/<id>/draft_info.json`. **Export của CapCut chỉ render vùng này** (đã thử: vùng 5–12 s → file 7,012 s).
- 109 draft trên máy có vùng này, nhiều cái lệch xa độ dài project (vd. `Teyes_CC4` 0–150,5 s / 527 s, `H50 EV - Long vid` 0–197,2 s / 306,7 s). Trước đây `capcut_export` bỏ qua → xuất thiếu mà không báo.
- **Đã build:** `cw.export_range_of` / `export_range_info`, `Draft.set_export_range`; tool `capcut_set_export_range(draft, start_s, end_s, clear)`; `capcut_get_draft` trả `export_range`; `capcut_export(export_range=None | "full" | [a, b])` (None giữ vùng đang mark và báo `note`; đổi vùng cần đóng project, `switch=true`; vùng mới giữ lại trong draft), so độ dài file với vùng (`duration_warning`); `capcut_export_check` tính theo vùng (cả cảnh báo đuôi đen) và báo vùng; `capcut_export_parts` chỉ chia trong vùng, bản sao từng phần xoá `export_range`. Chưa hỗ trợ `export_range` cùng `timeline=` (báo lỗi rõ).
- **Đã thử thật (`zz_inout_test`, đã vào Thùng rác):** giữ vùng 5–12 → 7,01 s + note; `[2, 6]` → 4,02 s, khung đầu khớp mốc 2,0 s (PSNR cao nhất so với 1,5 / 2,5 s); `"full"` → 20,0 s; ghi vùng 3–14 bằng code → CapCut hiện đúng dải 3–14 s; `export_check` báo vùng; `export_parts` 2 phần 3–10 + 10–14 → nối 11,02 s.
