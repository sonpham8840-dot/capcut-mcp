# CapCut MCP

MCP server đọc và sửa draft CapCut desktop trên macOS, làm việc thẳng với file trên ổ đĩa.

- Code: `server.py` chứa các tool, `capcut_writer.py` là phần ghi. Chạy bằng `uv run --script`, dùng thư viện `mcp` 2.x.
- Thư mục draft: `~/Movies/CapCut/User Data/Projects/com.lveditor.draft`. Đổi được bằng biến `CAPCUT_DRAFT_ROOT`.
- Đã đăng ký trong `~/.claude.json` → `mcpServers.capcut`. Bản backup cấu hình cũ: `~/.claude.json.bak-capcut`.
- `templates/`: mẫu JSON lấy từ draft CapCut 9.x thật (clip, ảnh, chữ, nhạc nội bộ, khung project). Mọi object mới đều được nhân bản từ đây.
- `backups/<tên draft>/`: bản sao `draft_info.json` được lưu trước **mỗi** lần sửa.

## Tool đọc
| Tool | Dùng để |
|---|---|
| `capcut_list_drafts` | Liệt kê và tìm project, mới nhất trước, có cờ `encrypted` |
| `capcut_get_draft` | Xem canvas, fps, thời lượng, track |
| `capcut_list_segments` | Xem timeline, mỗi segment kèm `id` |
| `capcut_list_texts` | Xem chữ: nội dung, font, cỡ chữ, màu, vị trí |
| `capcut_list_styles` | Xem các style đã lưu (từ `capcut_extract_style`) |
| `capcut_transcribe_folder` | Transcribe cả thư mục source (có cache) |
| `capcut_find_takes` | Câu kịch bản → take tốt nhất + điểm cắt |
| `capcut_find_words` | Thời điểm một cụm từ được nói trên timeline |
| `capcut_measure_text` | Kích thước thật của chữ trên canvas (px): khung chữ + rect, độ rộng phần chữ nhìn thấy; không cần mở CapCut |
| `capcut_preview_grid` | Tua tới nhiều mốc (đúng khung) và ghép ảnh lưới có ghi giờ, để xem cả loạt chỉnh sửa trong một ảnh |
| `capcut_list_media` | Xem file media đang dùng và file nào bị mất |

## Tool ghi (draft đó không được đang mở trong CapCut; CapCut có thể vẫn bật với project khác)
| Tool | Dùng để |
|---|---|
| `capcut_create_draft` | Tạo project trống, mặc định 1080×1920 30fps |
| `capcut_add_video` | Thêm video hoặc ảnh: thời điểm, độ dài, trim, track, volume, scale, x/y |
| `capcut_add_audio` | Thêm nhạc, giọng đọc, SFX |
| `capcut_add_text` | Thêm chữ: font theo tên (vd. Gilmer Heavy), cỡ chữ, màu, viền, vị trí, căn lề |
| `capcut_add_keyframes` | Tạo chuyển động bằng keyframe: x, y, scale, rotation, alpha, volume; kiểu `linear`, `ease`, `ease_out`, `ease_in`, `pop`, `bounce` |
| `capcut_list_transitions` | Liệt kê transition CapCut đã tải về máy (`refresh=true` để quét lại) |
| `capcut_add_transition` | Đặt transition vào điểm cắt ngay sau một clip |
| `capcut_remove_transition` | Gỡ transition sau một clip |
| `capcut_list_effects` | Liệt kê hiệu ứng video đã tải, kèm thông số chỉnh được và giá trị mặc định |
| `capcut_add_effect` | Thêm hiệu ứng (Camera Shake, Blur, Flash…) lên track effect, tuỳ chọn chỉnh thông số |
| `capcut_list_text_animations` | Liệt kê animation chữ đã tải, theo loại in / out / loop / caption, kèm lựa chọn chỉnh được (mode, direction) |
| `capcut_set_text_animation` | Gắn animation vào / ra / lặp / caption (chạy theo từng từ) cho một hay nhiều đoạn chữ (`segment_ids`, hoặc cả track `track_index`); chỉnh mode / direction |
| `capcut_list_luts` | Liệt kê LUT (.cube) đã có trong thư viện LUT của CapCut |
| `capcut_set_clip_filter` | Gắn hoặc gỡ LUT cho một clip; nhận tên LUT hoặc đường dẫn .cube bất kỳ (tự import), có cường độ 0..1 |
| `capcut_list_stickers` | Liệt kê sticker đã tải |
| `capcut_add_sticker` | Thêm sticker: thời điểm, vị trí, kích thước, góc xoay |
| `capcut_list_clip_animations` | Liệt kê animation clip theo loại in / out / group (combo) |
| `capcut_set_clip_animation` | Gắn animation vào / ra / combo cho clip video hoặc ảnh |
| `capcut_set_clip_color` | Chỉnh màu cơ bản cho clip: exposure, contrast, saturation, vibrance, highlights, shadows, whites, blacks, temperature, tint, brilliance, clarity, sharpen, vignette, fade |
| `capcut_list_sticker_animations` | Liệt kê animation sticker theo loại in / out / loop |
| `capcut_set_sticker_animation` | Gắn animation vào / ra / lặp cho sticker |
| `capcut_list_filters` | Liệt kê filter có sẵn của CapCut đã tải và từng dùng |
| `capcut_add_filter` | Thêm filter có sẵn lên track filter, có cường độ 0..1 |
| `capcut_set_clip_builtin_filter` | Gắn filter có sẵn thẳng vào một clip (như kéo filter thả lên clip), có cường độ 0..1; `name=None` để gỡ |
| `capcut_set_clip_remove_bg` | Bật/tắt xoá nền tự động (Remove BG > Auto removal) cho clip |
| `capcut_set_clip_chroma_key` | Chroma key (phông xanh): màu cần khử, Intensity, Shadow, Feather edge, Clean up edge (0..100); `color=None` để gỡ |
| `capcut_set_clip_crop` | Crop clip (như hộp Crop, tỉ lệ Free): `left` / `top` / `right` / `bottom` là tỉ lệ 0..1 của khung **nguồn**, tính từ mép trái / trên; mặc định (0, 0, 1, 1) để gỡ crop |
| `capcut_set_text_effect` | Text effect (Text > Effects, chữ nghệ thuật "ART"): `name` = id hoặc tên từ `capcut_search_resources(kind="text_effect")`, tự tải nếu chưa có; `segment_id` / `segment_ids` / `track_index`; `name=None` để gỡ |
| `capcut_align_text` | Nút căn trong Text > Transform: `horizontal` left / center / right, `vertical` top / center / bottom, `margin` (px); `segment_id` / `segment_ids` / `track_index` |
| `capcut_set_clip_enhance` | Bật/tắt nâng chất lượng (Enhance quality) cho clip video: `HD`, `UHD` hoặc `AI HD` |
| `capcut_add_adjustment_layer` | Thêm lớp Adjustment (track adjust) trong một khoảng thời gian; trả về `segment_id` để chỉnh màu |
| `capcut_set_clip_stabilize` | Bật/tắt Stabilize (chống rung) cho clip video: `Recommended`, `Minimum cut`, `Most stable` |
| `capcut_set_clip_noise_reduction` | Bật/tắt Reduce image noise (khử nhiễu) cho clip video: `Weak`, `Strong` |
| `capcut_set_clip_optical_flow` | Bật/tắt Optical flow (nội suy khung hình AI) cho clip video, chọn frame rate (mặc định 30) |
| `capcut_set_clip_speed` | Đổi tốc độ clip video/audio (0.1–100x hoặc Curve preset/tự vẽ), slow-motion mượt (`optical_flow` / `frame_blending`), đổi cao độ, tự đẩy các clip phía sau |
| `capcut_set_clip_hsl` | HSL cho clip: hue / saturation / lightness của 8 màu (red, orange, yellow, green, cyan, blue, purple, magenta) |
| `capcut_set_clip_curves` | Curves cho clip: kênh luma / red / green / blue, nhập các điểm [x, y] trong 0..1 |
| `capcut_set_clip_color_wheels` | Color wheel, `mode` = `log` (shadow / midtone / highlight / offset) hoặc `primary` (lift / gamma / gain / offset); mỗi bánh có red, green, blue, luma, saturation; kèm intensity |
| `capcut_add_mask_keyframes` | Keyframe cho mask của clip hoặc lớp Adjustment: x, y, width, height, rotation, feather, round_corner |
| `capcut_set_clip_mask` | Mask cho clip: Rectangle, Circle, Stars, Heart, Split, Filmstrip, Text, Pen, Brush; chỉnh vị trí, kích thước, góc xoay, feather, bo góc, đảo ngược; `shape=None` để gỡ |
| `capcut_split_segment` | Tách một segment làm hai tại một thời điểm trên timeline (như Cmd+B) |
| `capcut_update_segment` | Sửa segment đã có: dời (`start_s`), cắt đuôi/kéo dài (`duration_s`), cắt đầu (`source_start_s`), chuyển track, volume, x/y, scale, xoay, độ mờ, lật |
| `capcut_set_audio_fade` | Fade in / fade out âm thanh cho clip nhạc hoặc clip video có tiếng; 0/0 để gỡ |
| `capcut_set_clip_blend` | Blend mode cho clip chèn (không dùng cho track chính), kèm Opacity 0..100 |
| `capcut_update_text` | Sửa chữ đã có: nội dung, font, cỡ, màu, viền, căn lề, đậm/nghiêng/gạch chân, giãn chữ/dòng, khung nền (kiểu 1/2), bóng đổ, glow, Case (TT/tt/Tt), chữ dọc |
| `capcut_style_text_range` | Rich text: cho một phần chữ màu / cỡ / font / đậm / nghiêng / gạch chân / viền riêng, chọn theo chữ (`match`, `nth`, `all`) hoặc vị trí |
| `capcut_set_clip_canvas` | Nền phía sau clip track chính (Background): mờ 4 mức, màu, hoặc ảnh; `all_clips=true` áp cho cả track |
| `capcut_import_subtitles` | Nhập phụ đề từ `.srt` / `.vtt` / Whisper `.json` (có thời gian từng từ) thành các đoạn chữ cùng kiểu trên một track; tuỳ chọn animation in/out hoặc caption karaoke theo đúng giọng |
| `capcut_set_audio_denoise` | Bật/tắt khử ồn âm thanh (Audio > Reduce noise) cho một clip hoặc cả track |
| `capcut_list_text_presets` | Liệt kê preset chữ: của bạn (đã lưu), của CapCut (đã lưu đệm từ space), và preset đã dùng trong các project |
| `capcut_save_text_preset` / `capcut_delete_text_preset` | Lưu kiểu của một chữ thành preset có tên / xoá preset đã lưu |
| `capcut_apply_text_preset` | Áp preset cho một / nhiều chữ hoặc cả track (cũng có tham số `preset` ở `capcut_add_text`, `capcut_import_subtitles`, `capcut_auto_captions`) |
| `capcut_auto_captions` | Phụ đề tự động chạy trên máy bằng Whisper: nghe clip trong project, thêm phụ đề đúng giờ, có karaoke theo từ |
| `capcut_list_media_bin` | Xem kho media của project (bảng Media): file nào đang dùng trên timeline, file nào bị mất |
| `capcut_import_media` | Import file / thư mục vào kho media mà không đưa lên timeline (nút Import) |
| `capcut_remove_from_media_bin` | Gỡ file khỏi kho (không xoá file trên ổ); file đang dùng được giữ lại trừ khi `force=true` |
| `capcut_relink_media` | Nối lại media bị mất sau khi dời file / đổi ổ: tìm cùng tên trong thư mục, hoặc theo bảng cũ → mới |
| `capcut_replace_media` | Thay file của một clip, giữ nguyên thời gian, vị trí, màu, mask, keyframe, animation (Replace) |
| `capcut_list_library_audio` | Liệt kê nhạc / SFX thư viện CapCut đã tải về máy (lấy từ các draft), xếp theo số lần dùng |
| `capcut_add_library_audio` | Thêm SFX / nhạc thư viện vào timeline, giữ tên + danh mục như kéo từ bảng Audio |
| `capcut_separate_audio` | Tách âm thanh khỏi video (Extract audio) thành clip audio khớp hình, video thành câm |
| `capcut_j_cut` | J-cut: cho tiếng của clip sau vào sớm vài khung so với hình (mặc định 2) |
| `capcut_list_voice_effects` / `capcut_set_voice_effect` | Đổi giọng (Voice changer) kèm thông số; `name=None` để gỡ |
| `capcut_set_beats` | Đặt beat marker (chấm vàng dưới nhạc) theo thời điểm, hoặc `auto=true` tự dò nhịp trên máy |
| `capcut_delete_segment` | Xoá một segment theo id (xoá được cả hiệu ứng, sticker, filter; track phụ rỗng tự bị bỏ) |
| `capcut_restore_backup` | Liệt kê backup hoặc khôi phục (mặc định là hoàn tác lần sửa gần nhất) |

Toạ độ: `x` chạy từ -1 (trái) đến 1 (phải), `y` chạy từ -1 (dưới) đến 1 (trên), 0 là giữa khung. `scale` 1.0 = vừa khung.
Khi không truyền `track_index`, server tự chọn track còn trống. Nếu các track đều bận ở khoảng thời gian đó thì server tạo track mới (lớp chèn đè).

## Style theo draft mẫu, tìm take theo kịch bản (20/11/2026)

### `capcut_extract_style` / `capcut_list_styles` / `capcut_apply_style`
- `capcut_extract_style(draft="H50_Tinhnang", name="TikTok Vietmap")` đọc draft mẫu (không sửa) và lưu `templates/styles/<tên>.json`:
  - **Kiểu chữ** gom theo font + màu chữ + viền + nền + bóng (id `t1`, `t2`… theo số lần dùng), kèm khoảng cỡ chữ, vị trí hay dùng, các animation vào / ra đã dùng (lưu nguyên dữ liệu animation của CapCut) và SFX bắt đầu cùng lúc với chữ (lệch ≤ 0,15 s).
  - **Màu clip:** LUT + Adjust phổ biến nhất trên clip video thật (bỏ ảnh). Adjust đổi về số trên thanh trượt (× 50).
  - **Nhạc nền:** audio dài nhất phủ ≥ 40% video: tên, âm lượng, fade.
  - **Overlay:** ảnh phủ ≥ 90% thời lượng (khung logo). **End card:** ảnh cuối track chính (scale, màu canvas).
  - **Whoosh ở cú cắt:** âm ngắn bắt đầu 0–0,5 s trước cú cắt (tên, độ lệch trung vị, âm lượng). **Transition** đã dùng.
  - Thử trên H50_Tinhnang: ra đúng các số đã ghi tay ở phiên dựng H50EV_TikTok: LUT C1_AFANDREW, exposure 5,83 / contrast 13,23 / highlights -13,64 / shadows 9,53, The New Funk 0,178 (fade 1,04 / 0,96 s), khung `VM_Xanh_Size 9 16.png`, end card `VM_Xanh_LogoSlogan.png` scale 0,65 nền trắng 1,8 s, Woosh -0,24 s trước cú cắt; t1 = Gilmer Heavy #0550A9 viền trắng 0,08 (7 chữ), t2 = trắng viền navy (3 chữ).
- `capcut_apply_style(draft, style, parts=[...], segment_ids, text_style, keep_size=True, sfx="cycle", overwrite_color=False)`: một lần ghi.
  - parts mặc định `texts, color, music, overlays`; thêm được `end_card`, `transitions`, `cut_sfx`. Thứ tự xử lý: end card trước, rồi nhạc / overlay (nhạc phủ cả end card; khung logo dừng ở end card như mẫu).
  - Chữ: giữ nội dung, cỡ (trừ `keep_size=false`) và vị trí; animation vào lấy lần lượt các bộ của mẫu để mỗi chữ chuyển động khác nhau (thời lượng không quá nửa đoạn chữ); SFX lần lượt theo danh sách của mẫu. Gọi lại với `text_style="t2"` cho chữ kiểu khác.
  - Màu: bỏ qua clip đã có LUT / Adjust trừ khi `overwrite_color=true`. Nhạc: bỏ qua nếu draft đã có audio dài.
  - Thử (draft `zz_style_test`, 3 clip + 3 chữ trơn): ra LUT + Adjust trên 3 clip, 2 chữ t1 + 1 chữ t2 có animation và SFX, nhạc 0–12,8 s, khung logo 0–11 s, end card 11–12,8 s, 3 transition, 3 Woosh ở -0,24 s. Đã xem trong CapCut 9.8 bằng `capcut_preview_grid` (1,6 / 5 / 9 / 11,9 s): chữ t1 navy viền trắng, t2 trắng viền navy, khung logo VIETMAP trên cùng, end card nền trắng, khung dừng trước end card như mẫu. Âm thanh chưa nghe.

### `capcut_transcribe_folder` / `capcut_find_takes` / `capcut_find_words`
- Transcribe cả thư mục source bằng mlx-whisper trên máy (mặc định `large-v3-turbo`, đã có trong cache), có thời gian từng từ, lưu ở `cache/transcripts/` theo đường dẫn + kích thước + ngày sửa + model. Thử: source 4 (37 clip 4K) mất 98 giây, lần sau đọc cache. Có giới hạn thời gian mỗi lần gọi (`max_minutes`), gọi lại để làm tiếp.
- **Lọc câu "ảo" của Whisper** trên clip không có lời: "Cảm ơn các bạn đã theo dõi", "Hãy subscribe cho kênh Ghiền Mì Gõ…" → clip đánh dấu `no_speech` (B-roll C7396, C7403 trong source 4).
- `capcut_find_takes(folder, script)`: mỗi câu kịch bản → take tốt nhất + take khác, kèm điểm cắt trong file nguồn (`start_s` / `end_s`, cách chữ 0,12–0,15 s, không cắt vào từ bên cạnh), điểm khớp (bỏ dấu, so ký tự), độ trôi chảy (lặp từ, từ đệm, ngắt > 0,7 s), ghi chú cắt sát. Câu MC nói khác kịch bản được so từng vế (tách ở dấu phẩy / hai chấm). Báo câu không tìm thấy và clip không khớp câu nào (kịch bản khác, slate, B-roll).
  - Thử với kịch bản H50 EV + source 4 (2 kịch bản lẫn nhau): chọn trùng với bản dựng tay: C7402 (câu VO, khớp 0,98), C7404 (CTA, 0,90), C7384 (danh sách xe, 0,65). Hai câu đầu MC nói khác hẳn kịch bản: vế "Các anh em thấy không" → C7393 / C7395 / C7392; vế "…thì đây" → C7395 7,82–9,79 s. Các clip của kịch bản ngoài trời (C7368–C7383) nằm trong danh sách không khớp. Khớp chạy 0,2–0,4 giây.
- `capcut_find_words(draft, phrase)`: thời điểm trên timeline một cụm từ được nói (từng từ), dùng để đặt chữ đúng lúc. Thử trên H50EV_TikTok: "hơn 10 lần" → 5,52 s (bản dựng tay đặt chữ đúng 5,52), "Trang bị ngay" → 22,96 s, "VF3" → 31,86 s, "Limo Green" → 35,5 s (Whisper viết liền "Limogreen", vẫn khớp 0,95). Từ Whisper nghe sai ("phanh tay" → "fan tay") khớp thấp hơn (0,75).

## Làm song song với CapCut, khoá giữa các phiên Claude, đo âm thanh (21/11/2026)

### Ghi khi CapCut đang bật
- Trước đây server chặn mọi lệnh ghi khi CapCut đang chạy. Giờ chỉ chặn **draft đang mở trong CapCut** (dò bằng `lsof` trên `<draft>/.locked`). Bạn dựng project A trong CapCut, Claude sửa project B cùng lúc được.
- Vẫn bắt đóng hẳn CapCut với các việc đổi danh sách project: tạo / đổi tên / nhân bản / chuyển draft vào Thùng rác (CapCut giữ `root_meta_info.json` khi đang chạy).
- Khi CapCut đang chạy, lệnh ghi không sửa `root_meta_info.json` (ô project ở màn hình chính có thể hiện thời lượng cũ), chỉ sửa `draft_info.json`, `Timelines/<id>/draft_info.json`, `draft_meta_info.json`.
- `capcut_wait_closed(draft=..., timeout_s=300)`: chờ tới khi draft không còn mở trong CapCut (hoặc không truyền draft: chờ CapCut thoát), và không còn phiên Claude khác đang dùng cửa sổ CapCut / đang ghi draft đó. Không bấm gì vào CapCut.
- Các tool xem bằng giao diện (preview, grid, export, open_project) vẫn phải mở project trong CapCut, nên không chạy song song với việc bạn đang dựng; khi CapCut đang mở project khác thì tool từ chối (trừ `switch=true`).
- **Đã thử 21/11/2026 (CapCut đang mở H50EV_DuTrend của bạn):** ghi vào H50EV_DuTrend bị chặn, ghi draft khác được, tạo draft bị chặn. **Đã thử trong CapCut 21/11/2026 (2 draft thử):** mở zz_par_a trong CapCut → ghi chữ vàng vào zz_par_b (ghi vào zz_par_a bị chặn) → đóng cửa sổ editor bằng nút đỏ (CapCut về màn hình chính, không thoát) → ghi chữ xanh vào zz_par_b → mở zz_par_b: timeline và preview hiện đủ 3 chữ, không cần khởi động lại CapCut. Thoát CapCut xong file vẫn giữ đủ 3 chữ, zz_par_a không bị đổi.
- Đưa CapCut về màn hình chính mà không thoát: bấm nút đóng (đỏ) của cửa sổ editor. Menu File của CapCut 9.8 không có lệnh Close project.

### Khoá giữa các phiên Claude (`capcut_lock.py`)
- Mỗi phiên Claude chạy một tiến trình server riêng. Khoá là `flock` trên file trong `locks/`; tiến trình chết thì hệ điều hành tự nhả, không bị kẹt khoá.
- **Khoá draft:** mỗi lần ghi (đọc → sửa → lưu, kể cả `capcut_batch`) giữ khoá của draft đó, nên hai phiên ghi cùng draft không làm mất thay đổi của nhau. Phiên sau chờ tối đa 60 giây.
- **Khoá giao diện:** `capcut_open_project`, `capcut_preview_frame`, `capcut_preview_grid`, `capcut_export`, `capcut_quit`, `capcut_ui_scroll` chỉ một phiên dùng một lúc; phiên sau chờ tối đa 3 phút (vd. phiên A đang export thì phiên B không quit CapCut giữa chừng).
- **Cảnh báo:** nếu phiên khác (còn chạy) đã ghi cùng draft trong 15 phút qua, kết quả có `warning`.
- `capcut_sessions`: ai đang dùng cửa sổ CapCut, draft nào đang được ghi, draft nào phiên khác vừa sửa, project nào đang mở. `capcut_ui_status` cũng có mục `sessions`.
- **Đã thử:** 2 tiến trình cùng thêm 20 chữ vào một draft xen kẽ nhau → đủ 40 chữ, có cảnh báo. Tắt khoá đi thì chỉ còn 12 chữ và một tiến trình lỗi khi lưu. Khoá giao diện: phiên thứ hai báo bận sau thời gian chờ, lấy được khoá ngay khi phiên đầu nhả; khoá lồng nhau trong cùng phiên không tự chặn.

### `capcut_audio_check` (`capcut_audiocheck.py`)
- Dựng lại tiếng của timeline bằng ffmpeg: âm lượng clip, fade, tốc độ, keyframe âm lượng, track tắt tiếng (`attribute` bit 1), clip đã tách âm, Channel mapping, file giọng đã tách của CapCut (Isolate voice), Normalize loudness (ước lượng). Không dựng lại: voice effect, khử ồn (ghi trong `notes`).
- Chia 4 nhóm: voice (tiếng clip video, âm tách từ file máy quay, thu âm), music (nhạc / audio dài), sfx (âm ngắn), other. Sửa nhóm bằng `kinds={segment_id: "music"}`.
- Đo: LUFS tích hợp, LRA, true peak, đỉnh vượt 0 dBFS, méo do thu âm bị kịch (dạng sóng bằng đầu, 4+ mẫu bằng nhau), nhạc so với giọng khi đang nói (mặc định nên thấp hơn 15 LU), SFX to hơn giọng 6 LU, đoạn im lặng > 0,7 giây. Trả `issues` kèm mốc thời gian, `fixes` kèm âm lượng đề xuất (áp bằng `capcut_update_segment` / `capcut_batch`).
- `file=...` đo một file đã xuất (chỉ mix). `save_mix=...wav` lưu bản mix dựng lại để nghe.
- **Đối chiếu với file CapCut xuất thật (21/11/2026):** H50_Tinhnang (-12.6 so với -12.9 LUFS, tương quan độ lớn từng 0,1 giây 0,99, lệch thời gian 0), H50_Lapdat (-12.2 so với -13.2, tương quan 0,97; chênh do khử ồn và limiter). CapCut có limiter khi xuất: mix dựng lại lên +6 dBFS thì file xuất chỉ 0,1 dBTP, không bị cắt phẳng; vì vậy tool báo "vượt 0 dBFS" là mức nén mạnh, không phải rè.
- Ví dụ H50EV_TikTok: -13.4 LUFS, nhạc thấp hơn giọng 11.3 LU (đề xuất The New Funk 0.178 → 0.116), giọng bị kịch ở 2,2 s / 11,9 s / 28,8–29,6 s (đã kiểm tra file gốc C7395 có mẫu -32768). Chạy ~1 giây.

## Shapes: khung, elip, đường kẻ, mũi tên, đa giác (21/11/2026)
- CapCut 9.8: bảng Stickers > **Shapes** (vuông, tròn, tam giác, hình bình hành, hình thang, đường kẻ, mũi tên, bút vẽ). Hình nằm trên track sticker, material ở `materials.shapes`.
- `capcut_add_shape(kind=rect|ellipse|line|arrow|polygon, ...)`:
  - Vị trí `x` / `y` theo khung (-1..1, y hướng lên), kích thước và độ dày viền tính bằng pixel của khung.
  - Đường kẻ / mũi tên: `from_xy` + `to_xy`; mũi tên chĩa vào `to_xy`, thêm `arrow_start` cho mũi tên hai đầu.
  - Đa giác: `points` (≥ 3 đỉnh).
  - Màu nền + `fill_alpha`, viền (`stroke`, `stroke_width`, `stroke_style` solid / dashed / dotted), `roundness` (bo góc chữ nhật), `shadow` (màu, alpha, distance, angle; không có blur).
  - `draw_on_s`: đường kẻ / mũi tên mọc dần từ giữa ra (keyframe `KFTypeShapeSizeX/Y`, giống draft "Ho tro ky thuat").
- `capcut_update_shape` đổi màu, viền (`no_stroke`), nền (`no_fill`), bo góc, kích thước, bóng, đầu mũi tên. Vị trí / xoay / độ mờ / thời gian dùng `capcut_update_segment`; animation dùng `capcut_set_sticker_animation`; keyframe x / y / scale / rotation dùng `capcut_add_keyframes`.
- `capcut_list_shapes`: liệt kê hình trong draft.
- **Dữ liệu (đối chiếu với hình CapCut tự tạo):**
  - Đơn vị của `custom_points` / `shape_size` / `border_width` / `roundness` = rộng khung ÷ 720 pixel (×1,5 trên 1080×1920, ×2,667 trên 1920×1080). Bảng thuộc tính CapCut hiện Size = shape_size × 1,5 với khung 9:16.
  - `shape_type` 4 = hình kín (rect_item, ellipse_item, polycon_item = tam giác, diamond_item = hình bình hành, trapezoid_item), 5 = đường mở (line_item, arrow_item, custom_polygon_item = bút vẽ).
  - `check_flag`: 1 luôn có, 8 bóng, 16 nền, 32 viền / nét, 64 bo góc.
  - Đường kẻ vẽ bằng màu **nền** (`fill_render_style.color.solid`), độ dày = `border_width`; `border_line_style` 0 liền, 1 đứt, 2 chấm; `endpoint_left/right_style` 1 = đầu mũi tên.
  - Elip: 4 điểm trái / trên / phải / dưới với tay nắm Bezier (hệ số 0,5523).
- **Đã thử trong CapCut 21/11/2026:** khung 9:16: chữ nhật bo góc nền xanh mờ viền trắng, elip nền vàng viền đỏ, mũi tên chéo, nét đứt, ngũ giác nền xanh lá viền trắng, khung chỉ có viền, chữ nhật có bóng đỏ, mũi tên hai đầu mọc dần (0,5 s ngắn, 3 s đủ dài) → hiện đúng. Khung 16:9: tròn 300 px đo được 298 px, chữ nhật 600 px đúng, mũi tên đúng điểm đầu / cuối. CapCut lưu lại không đổi dữ liệu.
- **Nền chuyển màu:** `gradient={"colors": [...], "angle": 0, "stops": [...], "alphas": [...]}` ở `capcut_add_shape` / `capcut_update_shape` (truyền `fill` để quay về màu đơn). Dữ liệu: `fill_render_style.color.render_type = "gradient"`, `gradient = {color[], alpha[], percent[], angle, mode: "all", style: "linear"}` (lấy từ hình chỉnh trong CapCut). Góc 0 = trái → phải, 90 = trên → dưới. Đã thử 21/11/2026: đỏ → xanh dương góc 0 và đỏ → vàng → xanh dương góc 90 hiện đúng.
- Chưa làm: nền vân (`texture`, tài nguyên online), keyframe màu / độ dày (`KFTypeShapeColor`, `KFTypeShapeLineWidth`...).

- **Rà lỗi 21/11/2026 (đã sửa, test trên bản sao draft):**
  - `stroke_style` sai ở `capcut_update_shape` làm tool crash: giờ báo lỗi rõ ràng.
  - Đổi kích thước đường kẻ / mũi tên có `draw_on_s`: keyframe cỡ giữ số cũ nên cuối hiệu ứng hình co về cỡ cũ. Giờ keyframe được nhân theo cỡ mới.
  - Thu nhỏ chữ nhật bo góc: độ bo vượt nửa cạnh ngắn. Giờ tự giới hạn.
  - Kiểm tra đầu vào: màu phải đủ 6 ký tự hex; width / height > 0; stroke_width / roundness không âm; fill_alpha / opacity trong 0..1; đường kẻ có điểm đầu trùng điểm cuối thì báo lỗi.
  - `capcut_list_shapes` trước báo màu viền #949494 cho đường kẻ (giá trị thừa); giờ báo màu thật của nét, còn hình không có viền thì `stroke` = null.
  - Đường bút vẽ của CapCut (`custom_polygon_item`, shape_type 5) giờ được sửa như đường kẻ (màu nét = màu nền).
- Đã xem trong CapCut sau khi sửa: `rotation=30` xoay theo chiều kim đồng hồ; mũi tên `gradient` đỏ → xanh dương hiện đúng; mũi tên `draw_on_s=1` đổi cỡ 300 → 800 px dài 400 px ở 0,5 s và đủ 800 px ở 2 s.

### Bám vật thể: `capcut_track_object` (`capcut_tracking.py`)
- Thẻ Tracking của sticker trong CapCut 9.8 có nhãn **Pro**. Tool này làm thay mà không cần Pro: SAM 2.1 (`tracker.py`, `.venv-tracker`, giống mask Brush bám vật thể) dò vật thể trong clip video bên dưới, rồi ghi keyframe vị trí (và cỡ với `follow_scale=true`) cho sticker / hình / chữ / ảnh chèn.
- Cho vị trí vật thể bằng `point` hoặc `box` theo toạ độ khung (-1..1, y hướng lên) tại `at_s`. Overlay giữ khoảng lệch so với vật thể như lúc đặt (đặt mũi tên cạnh sản phẩm trước, rồi track).
- Tính đến: vị trí / cỡ / crop của clip video, tốc độ clip, video quay dọc lưu nằm ngang (rotation 90 trong file; CapCut lưu width/height chưa xoay). Chưa tính: clip bị xoay, speed curve (báo lỗi).
- `fps` keyframe mỗi giây (mặc định 10), `smooth` làm mượt (trung bình trượt 3 khung).
- **Đã thử 21/11/2026:** clip C7395 (4K quay dọc), vòng elip quanh mặt, 6 giây → 61 keyframe vị trí + cỡ, ~50 giây (MPS). Xem trong CapCut tại 0,2 / 1,5 / 3 / 4 / 5 / 5,8 s: vòng bám theo mặt khi người nghiêng và dịch sang phải. CapCut lưu lại giữ nguyên keyframe.


## Vùng an toàn, hiệu ứng theo clip, MC nổi trên hiệu ứng, kiểm tra trước khi xuất (02/12/2026)

### `capcut_safe_zone_check` (`capcut_layout.py`, dò mặt `bin/capcut-faces` = `faces/main.swift`)
- Đo khung **thật** của chữ (như `capcut_measure_text`, có keyframe vị trí / cỡ), shape (cỡ × scale) và đồ hoạ PNG / video có alpha (**phần không trong suốt** của khung hình lúc đó, đọc bằng ffmpeg) ở đầu / giữa / cuối / mốc keyframe; so với vùng an toàn (9:16 mặc định x 60–940, y 220–1500 px của người duyệt Vietmap; khung khác lề 5 %) và với **mặt** (Apple Vision trên khung nguồn của clip phía sau, nới lên 25 % để tính cả trán / tóc). Trả số px lòi ra mỗi cạnh, % mặt bị che, gợi ý dời (`move_x` / `move_y` theo toạ độ -1..1), và ảnh đánh dấu (vùng an toàn xanh, khung đỏ, mặt vàng; vẽ từ file nguồn, không phải CapCut).
- Bỏ qua mặc định: khung logo / frame thương hiệu (tên có logo / frame / VM_Xanh…, hoặc ảnh hiện ≥ 80 % video; `include_brand`), bản MC tách nền, đồ hoạ nằm dưới bản tách nền (pháo hoa nền), video footage không có alpha (B-roll dạng dải / PIP; `include_footage`), phần đồ hoạ phủ > 70 % khung (hiệu ứng toàn màn hình). Text template và sticker chưa đo được (ghi trong `not_checked`). `ignore=["FW_"]` để bỏ thêm.
- Dò mặt: binary Swift nhỏ (AVAssetImageGenerator + VNDetectFaceRectanglesRequest), không cần quyền; ~1,4 s cho vài khung.
- Đã thử trên TradeQ4 (bắt đúng popup g3 / g4 / g5 chạm cằm MC, đúng lời chê cũ; thẻ chữ dư 14 px đáy), VML_Trend_1 (thẻ chữ dư 34–63 px đáy, popup giá dư 37 px), MobilityShow_CTA (popup lòi phải 18–50 px). Ảnh đánh dấu: mặt và đồ hoạ khớp vị trí.

### `capcut_add_clip_effect` / `capcut_blur_region` (`capcut_clipfx.py`)
- Hiệu ứng gắn riêng một clip = vật liệu trong `materials.video_effects` + id trong `extra_material_refs` của clip (68 lần Blur như vậy trong draft thật). `remove=true` để gỡ.
- `capcut_blur_region`: theo quy tắc người dùng: bản sao clip cho đúng start..end (giữ LUT / màu / keyframe, volume 0) trên track **ngay trên clip gốc** (dưới mọi overlay / chữ / logo), Blur trên bản sao, mask Rectangle theo `box_px` (toạ độ khung, px từ góc trên trái). `track=true`: SAM 2.1 bám vùng, ghi keyframe mask.
- Đã thử trong CapCut: làm mờ mặt MC 7,7–10,5 s có bám (29 keyframe) → vùng mờ đi theo đầu; Light Sweep gắn riêng một clip → chỉ clip đó có.

### Thứ tự lớp + MC nổi trên hiệu ứng (`capcut_layers.py`)
- `capcut_list_tracks` (thứ tự xếp lớp, 0 = dưới cùng, tên thật của clip / chữ), `capcut_move_track` (to / above / below), `capcut_reorder_tracks` (cả danh sách); đánh lại `render_index` như CapCut (video 0 / 11000+, chữ / sticker 14000+, effect 11000+, filter / adjust 10000+). Track chính luôn ở dưới.
- `capcut_cutout_layer`: bản sao clip (giữ màu / keyframe / hiệu ứng clip) + Auto removal, track riêng đặt **trên mọi track effect đang chạy lúc đó** (và `above_tracks`), dưới chữ / đồ hoạ. Lưu ý: bản tách nền cũng thoát khỏi mọi hiệu ứng nằm dưới nó, kể cả Blur dùng làm chuyển cảnh (thử trên bản sao H50EV_TikTok: MC nét còn nền mờ ở 29,5 s). Tránh hiệu ứng zoom khung (Snowy Flurry → MC đôi).
- Đã thử trong CapCut: Light Dots 28,5–33,5 s + bản tách nền C7404 → chấm sáng sau MC, MC ở trước.

### `capcut_export_check` / `capcut_export_parts` (`capcut_exportplan.py`)
- `capcut_export_check`: ổ trong còn trống (swap nằm ở đó; 29/11 máy treo + watchdog reset khi xuất 4K với 9,8 GB trống), ổ đích, swap đang dùng, app nặng đang chạy, xuất lớn hơn khung project (phóng to), số lớp video cùng lúc, clip 4K, Enhance / chống rung / tách nền, và **đuôi trống** (clip ẩn vẫn tính độ dài → cuối file đen). Trả `risk` low / medium / high + `do_first`.
- `capcut_export_parts`: chia ở cú cắt track chính không có chuyển cảnh, gần đều, ít thứ vắt qua nhất; mỗi phần = bản sao draft cắt gọn (`zz_part*`, chuyển vào Thùng rác sau), xuất cùng thiết lập, nối bằng ffmpeg (hình chép nguyên, tiếng mã hoá lại một lần cho khỏi hở chỗ nối), so độ dài. Đã thử: 2 phần 720P (0–19,28 / 19,28–35,6 s), 74 s cả quy trình, file 890 khung = đúng 35,6 s @ 25 fps, tiếng liền (không có đoạn im ở chỗ nối, -14,1 LUFS).
- **Lỗi kích thước video xoay đã sửa (`capcut_tracking._dims`):** CapCut 9.9 lưu width / height của clip quay dọc theo chiều hiển thị (2160×3840), bản cũ thấy cờ xoay 90° trong file lại đảo thêm lần nữa → khung video sai (ảnh hưởng `capcut_track_object`, `capcut_insert_broll` fill, vùng an toàn). Giờ chỉ đảo khi kích thước trong draft trùng kích thước mã hoá của file.

## Text template và Bubble (22/11/2026)

### Text template: `capcut_list_text_templates` / `capcut_add_text_template` (`capcut_texttemplate.py`)
- Một Text template trong draft = 1 segment trên track text, material ở `materials.text_templates`; các chữ con ở `text_info_resources` (→ `materials.texts`), phần hình / sticker ở `non_text_info_resources`; mỗi phần có animation riêng, segment tham chiếu hết các animation đó.
- Gói tải về (`Cache/artistEffect/<id>/<md5>`: `content.json` + `js/template` chạy layout) không tự dựng được, nên tool **nhân bản mẫu đã dùng trong draft trên máy** (17 mẫu, giữ font / màu đã chỉnh ở draft đó), đổi id, thay chữ từng ô (giữ style đầu của ô), đặt thời gian / vị trí / cỡ. `duration_s` khác bản gốc → thời gian bên trong được giãn theo tỉ lệ.
- **Phải giữ nguyên** id của các phần con (`text_info_resources[].id`, `non_text_info_resources[].name`): đó là tên lớp trong script của gói; đổi đi thì CapCut hiện chữ mẫu của gói ("AGUS SETIAWAN") hoặc không vẽ gì. Chỉ đổi id material / segment.
- Bản gốc bị ẩn trong draft của nó (`visible: false`) thì bản sao vẫn đặt `visible: true`; danh mục ưu tiên bản đang hiện.
- Gói không còn trong cache: CapCut tự tải lại khi mở project (cần mạng).
- Thứ tự ô theo mẫu (xem `texts` trong danh sách), không phải trên → dưới: vd. "Title Simple EN - AUTUMN" ô 1 là dòng nhỏ, ô 2 là dòng lớn.
- Mẫu mới chưa từng dùng: thêm một lần trong CapCut (Text > Text template) rồi `capcut_list_text_templates(refresh=true)`.
- Đã thử trong CapCut: "TITLE EN Lower Third" (2 ô, 4 hình), "Title Simple EN - AUTUMN AESTHETIC" (2 ô + sticker), "MAIN TITLE TEXT" kéo 3,08 → 4,5 s: hiện đúng chữ tiếng Việt, animation chạy; mở theo dõi ổn định.

### Bubble: `capcut_list_bubbles` / `capcut_set_text_bubble`
- Bubble = effect material `type: "text_shape"`, `category_id: "bubble"`, `sub_type: "manual_stretch"`, segment chữ tham chiếu **một** lần. Gói = ảnh PNG + `content.json {"textRect": [...]}` (vùng chữ); chữ tự xuống dòng trong vùng đó, nên chữ to sẽ bị ngắt giữa từ: giảm cỡ chữ.
- 241 bubble trong danh sách CapCut đã lưu (`effect_type` 49, tên nội bộ kiểu "会话37"), tự tải khi dùng; xem ảnh qua `cover`. `capcut_search_resources(kind="bubble")` cũng tìm được.
- Bubble thường nền trắng: đặt chữ màu tối (vd. navy `#0550A9`).
- **Lỗi tải tài nguyên đã sửa:** gói zip không bật cờ UTF-8 nên Python giải nén tên tiếng Trung thành chữ rác (`会话37.png` → `Σ╝ÜΦ»¥37.png`), script của gói không tìm thấy ảnh. `capcut_library._install` giờ giải mã đúng tên; `repair_names()` đã đổi lại 1 file bị hỏng trên máy (các tài nguyên tải trước đó đều tên ASCII).
- Đã thử trong CapCut: 会话37 (mây nói) và 会话104 (đám mây chấm) trên 2 chữ: hiện đúng hình và chữ.

## Sửa mức âm thanh, chèn B-roll theo lời thoại (22/11/2026)

### `capcut_audio_fix`
- Chỉ chỉnh âm lượng clip (và keyframe âm lượng), **không hạ nhạc theo giọng (ducking)**: 1) cân các clip giọng về cùng độ lớn (trung vị theo thời lượng, mỗi clip tối đa ±6 dB, bỏ clip < 1 s); 2) hạ SFX có đỉnh to hơn giọng quá 3 LU; 3) một mức chung cho mọi clip để cả video đạt `target_lufs` (mặc định -14), lặp 2 lần cho sát. Âm lượng tối đa của CapCut là 10 (+20 dB): chạm trần thì báo `warning`. `dry_run=true` để xem trước.
- Không đụng `last_nonzero_volume` (CapCut luôn để 1; `capcut_validate` đã bắt lỗi này khi thử).
- Đã thử trên bản sao H50EV_TikTok: -13,5 → -14,1 LUFS (dựng lại), 2 clip giọng -0,6 / -2 dB, 2 SFX -1,1 / -1,8 dB. **Xuất thật bằng CapCut: -14,7 LUFS** (file xuất nhỏ hơn bản dựng lại ~0,6 LU vì limiter / khử ồn của CapCut, khớp đối chiếu cũ). Muốn file ra đúng -14 thì đặt `target_lufs=-13.4`.

### `capcut_insert_broll`
- `items=[{"path", "phrase" hoặc "at_s", "source_start_s", "duration_s", "lead_s", "occurrence"}]`. Tìm cụm từ bằng Whisper (như `capcut_find_words`; "occurrence" đếm trong các kết quả khớp tốt, theo thứ tự thời gian).
- `mode="main"` (mặc định, đúng quy ước Vietmap TikTok): clip MC chứa khoảng đó được **tách tiếng** sang track audio trước (giọng không mất), cắt khoảng đó ra và đặt B-roll vào track chính, volume 0, phủ kín khung (`fill`). Cú cắt MC ↔ B-roll do lệnh tạo: chuyển cảnh (auto: Pull in, Swoosh Left, Left, Pull the screen left; không dùng Wave Left) 0,4 s + Woosh 0,24 s trước cú cắt. B-roll ↔ B-roll: cắt thẳng. MC = clip video có tiếng (volume > 0 hoặc đã tách tiếng).
- Không kéo dài qua cú cắt kế tiếp của track chính; cụm từ bắt đầu sát cú cắt (< 0,4 s) thì dời sang clip sau; đoạn < 0,4 s thì bỏ và ghi lý do; thay vào chỗ vốn là B-roll thì ghi chú.
- `mode="overlay"`: B-roll lên track trên, không cắt MC, Fade In / Out 0,2 s.
- Đã thử trong CapCut (bản sao H50EV_TikTok): "hơn 10 lần" 10,96–12,16 s (C7397, Pull in / Swoosh Left + 2 Woosh), "trang bị ngay" 28,48–30 s (cắt thẳng từ B-roll trước, Left + Woosh khi về MC). Xem lưới khung: B-roll phủ kín, MC quay lại đúng; xuất thật không có đoạn im lặng; mở theo dõi 49 s ổn định.

### Lỗi cũ tìm ra khi thử: `capcut_separate_audio` làm giọng to gấp đôi
- CapCut đánh dấu clip đã Extract audio bằng `has_sound_separated = true` **và** `extra_type_option` bit 1 (57/58 clip trong draft thật). Tool cũ chỉ ghi cờ đầu → CapCut vẫn phát tiếng gốc của video dưới bản tách → giọng to thêm 3–6 dB ở các đoạn đó (đo trên file xuất). Đã sửa trong `capcut_audio.separate_audio`; `capcut_validate` giờ báo lỗi này.
- Draft bị ảnh hưởng trên máy (quét 22/11/2026): **SpeedMapM1_Tinhhuong** (clip C4375.MP4).

## Kiểm tra draft, callout, punch-in (21/11/2026)

### `capcut_validate` + cảnh báo tự động (`capcut_validate.py`)
- CapCut không từ chối giá trị lạ; một số làm nó **tự thoát 10–70 s sau khi mở project** (vd. bóng nhoè của Shapes). Tool so mọi trường số / chữ của draft với **hồ sơ giá trị CapCut từng ghi** (`cache/field_profile.json`, dựng từ 516 draft trên máy, ~17 s; `refresh_profile=true` để dựng lại sau khi CapCut cập nhật). Báo:
  - trường CapCut chỉ từng ghi 1–3 giá trị mà draft có giá trị khác (vd. `shadow_ambiguity` = 4 trong khi CapCut chỉ ghi 0);
  - số vượt xa mọi giá trị từng thấy, chữ dạng lựa chọn chưa từng thấy (bỏ qua màu, id, đường dẫn, thời gian, nội dung chữ);
  - cấu trúc: material / ref không tồn tại, clip chồng nhau trên một track, keyframe ngoài clip (CapCut tự để lệch tới ~70 ms nên ngưỡng là max(0,1 s, 3 %)).
- Giá trị đã thử trong CapCut mà chưa có trong draft thật: thêm vào `templates/validate_allow.json` (regex đường dẫn trường → "any" / danh sách / {min, max}). Đã có: gradient, toạ độ / cỡ Shapes, keyframe cỡ Shapes.
- **Mọi lệnh ghi** (cả `capcut_batch`) tự kiểm tra trước / sau; lỗi mới do lệnh đó tạo ra hiện ở mục `check` của kết quả (không chặn ghi). Mất 0,03–0,12 s mỗi lần.
- Đã thử: 516 draft thật → 0 cảnh báo; draft có shape / gradient / mũi tên mọc dần / chữ + animation do tool tạo → 0 cảnh báo; chèn `shadow_ambiguity` 4.0 → báo đúng.

### `capcut_open_and_watch`
- Mở project, kéo playhead qua khắp timeline (mỗi ~4 s một mốc) và theo dõi tiến trình CapCut trong `seconds` (30–300). Trả `stable`, hoặc `quit_after_s` + kết quả lint. Thay cho ngồi canh 90 s bằng tay.
- Đã thử: draft thử có 3 callout + punch-in, 63 s, 6 lần tua → `stable: true`.

### `capcut_callout`
- Một lệnh (một lần ghi): vòng (Shapes elip) + đường mảnh mọc ra **từ vòng** + nhãn chữ + tiếng pop; tuỳ chọn bám vật thể. Mặc định đúng kiểu callout Vietmap TikTok (vòng 30 px viền trắng 4 px nền trắng 25 %, đường 3 px mọc 0,25 s, bóng đen nhẹ, nhãn Gilmer Heavy 8 trắng viền navy Fade In 0,3 s trễ 0,12 s, "Pop (lower) telop sound etc").
- Toạ độ `target_px` / `label_px` tính bằng pixel từ góc trên trái (đo trên `capcut_preview_frame(max_size=1920)`), hoặc `target` -1..1. Nhãn mặc định 200 px phía trên vòng (phía dưới nếu vòng sát mép trên).
- `track=true` (+ `track_box_px`): SAM 2.1 dò một lần, cả vòng, đường và nhãn cùng đi theo (`capcut_track_object(also=[...])`); chuyển động sẵn có của đường (mọc từ vòng) được giữ, cộng thêm chuyển động bám.
- `capcut_add_shape(draw_from="start")`: đường giữ đầu, mọc về cuối (thêm keyframe vị trí, vì CapCut co giãn hình quanh tâm).
- Đã thử trong CapCut trên bản sao H50EV_TikTok (bố cục 3 ô): callout bám mặt MC 4 s (41 keyframe, đường + nhãn đi cùng), callout tĩnh "Áo đồng phục", callout bám trong ô giữa (clip B-roll ngang) → vòng / đường / nhãn đúng chỗ, đường mọc từ vòng.

### `capcut_punch_in`
- Zoom nhanh trên clip track chính tại `at_s` hoặc tại `phrase` (Whisper, như `capcut_find_words`): lên `scale` (mặc định 1,15) trong `ramp_s` 0,15 s, giữ đến hết câu, rồi về khung cũ (hoặc giữ tới hết clip). `focus` / `focus_px` giữ điểm đó (mặt, sản phẩm) đứng yên trên màn hình, có chặn để không lộ mép khung.
- Đã thử: phrase "hơn 10 lần" → 5,52 s (khớp tay dựng), zoom 1,15 giữ mặt MC, 6,8 s trở lại bình thường.

### Sửa kèm
- **Thứ tự lớp:** CapCut xếp lớp theo thứ tự track (track sau đè lên). Trước đây chữ / sticker / shape có thể rơi vào track trống **nằm dưới** một track video B-roll và bị che (đã gặp: vòng callout biến mất trong ô giữa). Giờ tự chọn track nằm trên mọi lớp hình đang hiện ở khoảng thời gian đó (`pick_track`).
- **Bám vật thể chọn đúng clip:** clip video hiện trên cùng tại đúng điểm cần bám (B-roll dạng dải / bố cục chia ô), thay vì luôn lấy track chính.

## Track theo tên, sửa hàng loạt (20/11/2026)

- **Tên track:** CapCut lưu tên track sẵn trong draft (`tracks[].name`, `is_default_name`; ví dụ project H50 có "Lời dẫn", "Hình minh họa" do người dùng đặt). `capcut_name_track(draft, track_index, name)` đặt / đổi / xoá tên (tên không trùng, không phân biệt hoa thường). `capcut_get_draft` hiện `name` + `id` của từng track.
- **Mọi tham số `track_index` / `audio_track_index` (19 tool)** nhận số thứ tự, **tên track** hoặc **id track**. Lý do: xoá clip cuối của một track thì track đó biến mất và số thứ tự các track sau dời đi (đã gây sai khi dựng H50). Không tìm thấy tên thì báo lỗi kèm danh sách track có tên.
- **Track đã đặt tên được giữ lại khi rỗng** (xoá / dời hết clip) trong lúc sửa bằng tool; CapCut tự bỏ track rỗng khi mở project. Track không tên vẫn bị bỏ ngay như trước.
- **`capcut_batch(draft, ops, dry_run=False)`:** chạy nhiều thao tác ghi trên một draft trong một lần ghi, một bản backup. Lỗi ở bất kỳ bước nào thì **không ghi gì** và báo bước hỏng (`op N (tool): lỗi`, `done` = số bước đã chạy). Mỗi op: `{"tool": "update_segment", "args": {...}}` (bỏ `capcut_` cũng được, không cần `draft`). Dùng kết quả bước trước bằng chuỗi `"$N.key"` (vd. `"$0.segment_id"`, `"$0.track"`, lồng nhau `"$2.results.0.x"`). Dùng được 53 tool ghi (add_*, update_*, set_*, delete / split, align_text, name_track, import_media, auto_captions…); không dùng được tool đọc (dữ liệu sẽ cũ giữa lô), tool giao diện, export, tạo / đổi tên / nhân bản / xoá / khôi phục draft. Tối đa 500 op.
  - Đã thử (trên bản draft ngoài thư mục CapCut, vì lúc thử bạn đang mở H50EV_TikTok): 7 op (thêm chữ → fit_width → căn trái dưới → đặt tên track "titles" → thêm B-roll vào track "B-roll" → dời → thêm chữ vào track "titles") chạy 0,1 giây, đúng kết quả; `dry_run` không đổi file; op hỏng ở bước 2 → file giữ nguyên (so md5); tham chiếu sai `$5` → báo lỗi; xoá hết clip track "B-roll" → track còn, thêm lại theo tên được.
  - Đọc / ghi draft 1,1 MB (H50) mất ~0,01 giây, nên lợi ích chính là: một bản backup thay vì hàng chục bản, ít lượt gọi tool, và tất cả-hoặc-không có gì.
  - Đã thử trong CapCut 9.8 (draft `zz_track_test`, 20/11/2026): mở project bình thường; sau khi CapCut lưu, tên track tool đặt vẫn còn (kể cả có dấu: "Tiêu đề", `is_default_name` false). Ô đầu track trên timeline chỉ hiện biểu tượng, không hiện tên. **Track rỗng có tên bị CapCut bỏ** khi mở / lưu (không hiện trên timeline, mất khỏi file). Vậy "giữ track rỗng có tên" chỉ có tác dụng giữa các lần sửa bằng tool (vd. xoá rồi thêm lại trong cùng một lô); muốn giữ track qua CapCut thì để ít nhất một clip trên đó.

## Keyframe và transition
- `time_s` của keyframe tính từ **đầu segment**, không phải từ đầu timeline.
- Trong file draft, CapCut lưu `time_offset` của keyframe clip theo **thời gian nguồn**: `source_start + time_s × speed` (đã thử trên CapCut 9.8 với clip cắt giữa file, tốc độ 1x và 2x). Server tự quy đổi; chữ/sticker/effect không có source nên giữ nguyên. Vì keyframe gắn với khung nguồn, `capcut_set_clip_speed` không giãn keyframe nữa (CapCut tự dời). Với speed curve, server dùng tốc độ trung bình nên keyframe chỉ gần đúng.
- Không keyframe `scale` trên ảnh PNG (bị méo); dùng `alpha` cho ảnh.
- Mặc định keyframe mới được gộp với keyframe đã có; trùng thời điểm thì giá trị mới thay giá trị cũ. `replace=true` thì xoá hết keyframe cũ trước khi ghi.
- Nếu một thuộc tính chỉ có một keyframe và keyframe đó nằm sau giây 0, server tự thêm một điểm ở giây 0 lấy giá trị gốc của clip, để thuộc tính chuyển động từ trạng thái ban đầu.
- Theo loại track: video dùng được tất cả; chữ dùng x, y, scale, rotation, alpha (CapCut lưu là `KFTypeGlobalAlpha`); audio chỉ có volume.
- Transition chỉ dùng được loại CapCut đã tải về máy, lấy từ `templates/transitions.json`. Muốn dùng loại mới: áp nó một lần trong CapCut, rồi gọi `capcut_list_transitions` với `refresh=true`.
- Transition gắn vào clip **đứng trước** điểm cắt, và hai clip phải nằm sát nhau trên cùng track video.
- Một số transition, hiệu ứng và animation là loại Pro (huy hiệu kim cương trong CapCut); tài khoản Pro dùng được hết.

## Hiệu ứng và animation chữ
- Giống transition, chỉ dùng được hiệu ứng và animation mà CapCut đã tải về máy. Danh sách nằm ở `templates/effects.json` và `templates/text_animations.json`.
- Muốn dùng loại mới: áp nó một lần trong CapCut, rồi gọi `capcut_list_effects` hoặc `capcut_list_text_animations` với `refresh=true`. Lệnh này quét lại cả transition.
- Hiệu ứng nằm trên track effect và tác động lên mọi lớp bên dưới trong khoảng thời gian của nó. Thông số luôn bắt đầu từ mặc định của CapCut; muốn đổi thì truyền `params`, ví dụ `{"blur": 0.9}`.
- Animation chữ: dùng được cùng lúc in và out. Loop thì thay thế in/out, giống cách CapCut làm. Tổng độ dài in + out không được vượt độ dài đoạn chữ.
- Khi chọn đoạn chữ, tab Animation của CapCut có thể vẫn khoanh "None", nhưng animation vẫn chạy: trên timeline có mũi tên vào/ra, và khung hình hiển thị đúng hiệu ứng.

## Audio: thư viện, tách âm, voice changer, beat
- **Thư viện**: CapCut lưu SFX / nhạc đã tải ở `Cache/music/*.mp3`. Tên chỉ có trong draft (material `audios`, `type` = `sound` / `music`), nên catalog được dựng từ các draft: mỗi tên lấy file còn trong cache (đường dẫn sandbox cũ `Library/Containers/...` được thử lại ở cache mới), kèm số lần dùng và danh mục. Lưu ở `templates/library_audio.json`; `refresh=true` để quét lại. Ngày 19/11/2026 có **141 SFX + 46 nhạc** dùng được.
  - Khi thêm: chép các trường nguồn gốc (`name`, `type`, `category_name`, `effect_id` / `music_id`…), để **`local_material_id` trống** và dùng độ dài gốc của thư viện. Thêm cả mục nhóm 8 trong kho (`musictype_sound` + `effect_id`, hoặc `musictype_audio` + `music_id`). Nếu `local_material_id` có giá trị, CapCut coi đó là file Import và hiện mp3 tên băm trong bảng Media (đã gặp và sửa).
- **Tách âm** (`capcut_separate_audio`): tạo audio `type: video_original_sound`, `video_id` = material video, cùng nguồn / thời gian / tốc độ; video được đánh dấu `has_sound_separated: true` (cờ CapCut dùng để tắt tiếng video; volume giữ nguyên). Fade, khử ồn, voice effect và keyframe volume chuyển sang clip audio. Material video dùng chung thì tách bản riêng. Clip có speed curve bị từ chối.
- **Voice changer**: material `audio_effects` (`audio_adjust_params`, vd. `change_voice_param_quantity` / `_strength`, lưu 0..1, tool nhận 0..100). Chỉ dùng được hiệu ứng còn tài nguyên trong cache: hiện là **Echo, Mic Echo** (18 loại từng dùng; muốn thêm thì áp một lần trong CapCut rồi `refresh=true`).
- **Beat** (`capcut_set_beats`): lưu ở material `beats` → `user_beats`, đơn vị µs **theo thời gian nguồn** (đối chiếu draft thật: beat luôn nằm trong đoạn nguồn của clip). Tool nhận giây trên timeline và tự quy đổi theo điểm vào + tốc độ. `auto=true` dò nhịp bằng librosa (`uv run --with librosa`, lần đầu cài ~15 giây); `every=2` / `4` để lấy cách quãng. Material dùng chung thì tách bản riêng.
- Đã thử trong CapCut 9.8 (19/11/2026):
  - "Ding", "Woosh", "The New Funk" hiện đúng tên trên timeline; bảng Media chỉ còn video sau khi sửa `local_material_id`.
  - 11 beat (cách 1 nhịp) hiện thành chấm đều trên clip nhạc.
  - Tách âm C6966: clip "C6966 · Voice filters Echo", Basic hiện Fade in 0,5 / Fade out 1,0 / Reduce noise đã chuyển sang.
  - Chưa đối chiếu số thanh trượt của Echo trên giao diện.
- Chưa làm: Enhance voice / Isolate voice (AI của CapCut, cần file kết quả CapCut tự tạo), Normalize loudness (xem mục Nhập phụ đề, khử ồn), ghi âm.

## Kho media (bảng Media)
- Kho media nằm trong `draft_meta_info.json` → `draft_materials`, chia nhóm theo `type`: **0** = media đã Import (`metetype` video / photo / music / gif), 8 = nhạc / SFX lấy từ thư viện CapCut, 1 = âm thanh tách / thư mục, 18 = combination. Tool chỉ đọc / ghi nhóm 0.
  - Mỗi mục có `file_Path`, `extra_info` (tên file), `duration` (µs; ảnh ghi 5 giây), `width`, `height`, `import_time`, `roughcut_time_range`.
  - Khi file này bị đổi, server lưu backup `*_draft_meta_info.json` cạnh backup `draft_info` trong `backups/<draft>/`. `capcut_restore_backup` chỉ khôi phục `draft_info`; muốn khôi phục kho thì chép file meta từ backup.
- `capcut_import_media`: thư mục thì lấy mọi video / ảnh / audio bên trong (`recursive` để lấy cả thư mục con), bỏ file đã có và file không đọc được (có báo lý do).
- `capcut_relink_media`: gom mọi đường dẫn không còn tồn tại (clip trên timeline + kho), tìm file cùng tên trong `search_dir` (nhiều kết quả thì chọn đường dẫn giống đường dẫn cũ nhất) và / hoặc theo `mapping`. Chỉ nhận file **cùng loại và cùng độ dài** (lệch ≤ 0,2 giây) để tránh nối nhầm. `dry_run=true` để xem trước.
- `capcut_replace_media`: đổi `path` / kích thước / độ dài của material. Material dùng chung với clip khác thì tách bản riêng. Giữ điểm vào cũ; nếu file mới quá ngắn thì dùng từ đầu file, vẫn thiếu thì báo lỗi. Thay bằng ảnh được. Clip có speed curve bị từ chối.
- Đã thử trong CapCut 9.8 (draft `zz_media_test`, 19/11/2026):
  - Import thư mục BS10 (10 video) + mp3 + png → bảng Media hiện đủ 12 mục, có ảnh xem trước, thời lượng và sóng âm; nhãn "Added" đúng trên file đang dùng. Mục đã gỡ không còn.
  - Clip chính thay sang C6940 vẫn giữ keyframe zoom và chỉnh màu; clip thứ hai thay bằng ảnh PNG.
  - CapCut tự lưu lại vẫn giữ 12 mục trong kho.
  - Relink (clip trỏ tới `/Volumes/OldDrive/...` → tìm thấy trong thư mục con) mới kiểm tra qua dữ liệu, chưa xem trong CapCut.
- Chưa làm: Subprojects (project lồng nhau), Spaces / Library / Generate / Dreamina (tính năng online).

## Preset chữ và phụ đề tự động
- **Preset** = toàn bộ "look" của chữ: font, cỡ, màu, viền, bóng, khung nền, glow, giãn chữ / dòng, căn lề, chữ dọc, độ mờ, kèm vị trí / scale / xoay (chỉ áp khi `with_position=true`). Nội dung chữ giữ nguyên; màu theo từng từ của chữ đích bị thay.
- **3 nguồn**, đều đọc trên máy:
  - `saved`: preset bạn lưu bằng `capcut_save_text_preset`, ở `templates/user_text_presets.json`.
  - `capcut`: preset của space mà CapCut đã lưu đệm (`Cache/onlineMaterial/*.json`, khối `style`). Đọc theo tên, vd. "Text presets3". CapCut chỉ lưu đệm preset đã từng hiện / dùng trên máy này, nên các preset khác trong "Marketing's space" (Text presets2/4, Vietmap) **chưa có** cho tới khi được mở hoặc áp trong CapCut một lần; hoặc lưu lại từ một chữ đang dùng preset đó.
  - `project`: chữ trong draft có `text_preset_resource_id` (CapCut áp preset). Mỗi id lấy kiểu của lần dùng mới nhất, kèm số lần dùng và project gần nhất. `refresh=true` để quét lại (514 draft ~1 giây), lưu ở `templates/project_text_presets.json`. CapCut không lưu tên preset trong draft, nên tên là `project preset <id>`; muốn đặt tên dễ nhớ thì lưu lại bằng `capcut_save_text_preset`.
- Quy đổi preset CapCut: `color`, font (tìm lại theo tên nếu đường dẫn sandbox cũ không còn), `border_*` → viền, `shadow_*` → bóng, `frame_*` → khung nền, `light_*` → glow, `type_setting`, `alignment`, spacing, `has_bold_width` / `italic_degree` / `has_underline`, `transform_*` / `scale_*` / `rotation`.
- **`capcut_auto_captions`**: tách tiếng từng clip (main track, `segment_ids` hoặc `track_index`; bỏ ảnh, clip không tiếng, clip volume 0) theo đúng đoạn nguồn bằng ffmpeg, chạy **mlx-whisper** trên máy (`uv run --with mlx-whisper`, không gửi lên mạng), rồi đổi thời gian về timeline: `bắt đầu clip + t / tốc độ`.
  - Model: `small` (có sẵn, nhanh, tiếng Việt còn sai chữ), `large-v3-turbo` (tốt hơn, tải ~1,6 GB lần đầu), `medium`, `large-v3`, hoặc repo mlx-whisper bất kỳ. `language` mặc định `vi`.
  - `max_chars` (mặc định 28) tách câu dài theo ranh giới từ, dùng thời gian thật của từ; mẩu cuối ngắn hơn 0,4 giây được gộp vào dòng trước. Clip có speed curve bị từ chối.
  - Kết quả đi qua `capcut_import_subtitles`, nên dùng được `preset`, `style`, `caption_name` (karaoke theo đúng giọng), `in_name` / `out_name`.
- `capcut_import_subtitles` có thêm `preset` và `max_chars` (chỉ tách cue có thời gian từng từ, tức Whisper JSON).
- Thời gian từng từ lệch ≤ 50 ms do làm tròn khung hình được kẹp vào đoạn chữ thay vì báo lỗi.
- Đã thử ngày 19/11/2026 (trong thư mục draft tạm vì CapCut đang mở project của bạn):
  - Quét ra 10 preset từ project (nhiều nhất 1.787 lần: chữ trắng VNAmericanGrotesk-Bold, nền đen, có bóng) + "Text presets3".
  - Áp preset khi thêm chữ, lưu / áp preset tự đặt tên cho cả track.
  - Auto captions 2 clip (clip 1 cắt đầu 2 giây, đặt ở giây 1) mất 6,3 giây; phụ đề bắt đầu đúng ở giây 1,0 với câu sau đoạn bị cắt, tách thành 4 dòng ≤ 28 ký tự, có Karaoke Pop 2.
  - Mở trong CapCut 9.8 (draft `zz_presets_test`): "MUA NGAY HÔM NAY" với Text presets3 hiện chữ xanh `#0550a9` viền trắng Gilmer Heavy như ảnh bìa preset; "Bảo vệ xế yêu" với preset dự án hiện chữ trắng trên khung đen; phụ đề tự động ở giây 4,5 là "từ bỏ ý định thay" cùng kiểu, karaoke đang sáng chữ "định".

## Rich text, Case, Glow, kiểu nền 2, chữ dọc
- **Rich text** (`capcut_style_text_range`): CapCut lưu nhiều kiểu trong `content.styles`, mỗi kiểu có `range` [đầu, cuối) tính theo **đơn vị UTF-16**, kèm `is_rich_text=true`. Tool cắt / gộp các đoạn kiểu cho đúng ranh giới; phần không chọn giữ nguyên kiểu cũ.
  - Ví dụ: `[{"match": "4K", "color": "#FFD400", "font_size": 14, "bold": true}, {"match": "Camera", "color": "#1A73E8"}]`.
  - Đổi `text` thì chữ về một kiểu. Đổi `case` thì **giữ** các kiểu theo từ, vì độ dài không đổi.
- **Case** (`case` = upper / lower / title): nút TT / tt / Tt của CapCut **viết lại chính các chữ cái**, không có trường riêng (đã so file trước/sau khi bấm TT trong CapCut).
- **Glow** (`glow`): một material `effects` loại `bloom` ("glowing rays", `panel_id: text_glow`) gắn vào đoạn chữ, kèm bit `check_flag` 64. Mẫu ở `templates/text_glow.json`.
  - `bloom_params`: `color`, `strength` = Intensity / 100, `range` = Range / 100, `dir_x` / `dir_y` = 0,5 + offset / 100.
  - Máy mới tải kiểu glow thứ nhất (Pro); kiểu thứ hai chưa tải nên chưa dùng được.
- **Kiểu nền** `background.style` 1 hoặc 2 (2 ô trong mục Background). Lưu là `background_style` 1 / 2. Kiểu 2 là khung ôm sát chữ.
- **Chữ dọc** (`vertical=true`, `vertical_align` = top / center / bottom): `typesetting=1`. `alignment` lưu **0 trái, 1 giữa, 2 phải, 3 trên, 4 dưới**; chữ dọc canh giữa dùng chung số 1. Đã đọc lại sau khi bấm từng nút trong CapCut. Giá trị 0 / 2 không hợp lệ với chữ dọc: CapCut không sáng nút nào, nên tool tự đổi về 1.
- Đã thử trong CapCut 9.8 (19/11/2026):
  - "CAMERA" xanh / "HÀNH TRÌNH" trắng / "4K" vàng cỡ 14, sau khi đổi in hoa vẫn giữ.
  - Glow cyan, Intensity 60, Range 40.
  - "Dọc" xếp dọc.
  - Nền kiểu 2 màu xanh.
  - Bóng đỏ: Angle hiện **-135°** (đã kiểm tra góc), Distance 10, Opacity 80.
  - Tt cho ra "Xin Chào Việt Nam".
  - CapCut tự lưu lại vẫn giữ tất cả.
- Chưa đối chiếu: số X / Y-offset của glow trên giao diện.

## Mở project, xem preview, quản lý project (20/11/2026)

- (Đã gộp vào `CapCutHelper.app` ngày 22/11/2026.) **Helper thứ hai `CapCutClickHelper.app`** (`click_helper/main.swift`, bundle `local.capcut-mcp.click-helper`): bấm chuột, phím tắt, gõ chữ, đọc cây accessibility của CapCut. Chỉ cần quyền Accessibility. Tách riêng để không build lại `CapCutUIHelper.app`. Gọi qua `open -W -n -g -a` như helper cũ (macOS tính quyền cho chính helper). `open -W` đôi khi báo "Unable to block" khi helper chạy xong quá nhanh: `capcut_ui.py` tự thử lại.
- **Không mở thẳng được project bằng dòng lệnh:** `--draft_path=` (có trong binary, kể cả kèm `--process=tool`) bị CapCut bỏ qua, luôn về trang chủ. Vì vậy `capcut_open_project` bấm ô project trên trang chủ. Ô có nhãn accessibility `HomePageDraftTitle:<tên>` kèm toạ độ; ô ảnh nằm ngay trên nhãn. Nếu project không ở hàng đang hiện, tool đóng CapCut, đưa project lên đầu danh sách (`tm_draft_modified` + thứ tự trong `root_meta_info.json`), rồi mở lại (nhánh này chưa thử).
- **Biết project nào đang mở:** CapCut giữ file `<draft>/.locked` mở trong lúc sửa; tool hỏi `lsof` về các file `.locked` (0,3 giây; quét cả tiến trình mất 30 giây). Có project khác đang mở thì tool từ chối, trừ khi `switch=true` (đóng CapCut để nó lưu).
- **Tua chính xác (`capcut_preview_frame`, `capcut_preview_grid`), viết lại 20/11/2026:** timecode đọc từ nhãn `currentProgress|HH:MM:SS:FF`. Phím: `→` 1 khung, `Shift+→` 10 khung, `Home` / `End`. Cách tua: bấm nút "zoom to fit" của timeline (`quicklyAdjustZoomFit`) để cả project nằm trên màn hình, bấm thước thời gian (hàng ngay dưới thanh công cụ timeline, y = `MainTimeLineRoot`.y + 40) hai điểm để tính số khung / px, bấm tới đích (tinh chỉnh tối đa 3 lần), rồi bấm phím cho đúng khung.
  - Lỗi bản cũ (gặp khi dựng H50 EV, project 3:15): tool lấy nhầm `TimeLineRulerAdsorb` làm thước, nhưng đó là **dấu playhead** (ô 14 px), nên thước tính sai theo vị trí playhead; và chỉ bấm tối đa 60 phím. Mốc ngoài phần timeline đang hiện lệch cả phút (thử: đích 100 s ra 2:56).
  - Đã thử trên draft 200 s có mã nhị phân số khung trong từng khung hình: 0, 3,2, 5, 12,36, 47,52, 77, 100, 150, 150,04, 199,96, 200 s đều đúng khung, và **khung hiện trên player giải mã ra đúng số khung** (không chỉ timecode). Mỗi mốc 3–6 giây.
  - `crop=true` (mặc định) trả về đúng khung video: tool tìm vùng canvas trong player (khác màu nền panel, kiểm tra tỉ lệ khung), bỏ thước và viền; tìm không ra (vd. cảnh toàn màu xám như nền panel) thì dùng vùng tìm được lần trước. `crop=false` trả cả panel như cũ.
  - `capcut_preview_grid(times_s=[...], columns=3, tile_width=480)`: tối đa 24 mốc, mỗi ô ghi giây + timecode. 7 mốc mất 30 giây.
- **`capcut_quit`:** gửi lệnh quit (Apple Event) rồi chờ CapCut tắt hẳn. CapCut trả lời "User canceled (-128)" nhưng vẫn đóng bình thường và lưu project. Hộp thoại đang mở (vd. Project settings) sẽ chặn việc thoát.
- **Hộp thoại Project settings** (Details > Modify) là nội dung web của tiến trình con; computer-use không được phép bấm vào, nên không làm mẫu bằng nó. Các tool dưới đây dựa trên dữ liệu có sẵn và kiểm tra bằng kết quả trong CapCut:
  - `capcut_set_project` (tỉ lệ / kích thước / fps): sửa `canvas_config` + `fps`. Đã thử 1080×1920 30fps → 1920×1080 25fps: Details hiện 16:9, 25.00fps, khung preview 16:9, giây 1 = khung 25.
  - `capcut_rename_draft`: đổi `draft_name` **và tên thư mục**, cập nhật đường dẫn trong draft. Lý do: lần đầu chỉ đổi `draft_name` thì sau khi mở project, CapCut ghi lại tên cũ (editor lấy tên từ thư mục). Sau khi sửa: tên giữ sau khi mở + đóng, Details hiện tên và đường dẫn mới.
  - `capcut_duplicate_draft`: chép thư mục sang `<tên>-copy` (bỏ `.locked`), `draft_id` mới, giữ id timeline (giống 13 bản sao CapCut tạo trên máy này), đưa lên đầu danh sách. Đã mở bản sao trong CapCut, đúng nội dung.
  - `capcut_trash_draft`: gỡ khỏi danh sách (dòng cũ lưu ở `backups/removed_row.*.json`) và chuyển thư mục vào Thùng rác macOS. Không bắt chước Thùng rác riêng của CapCut (`tm_draft_removed`, giá trị kiểu 3779439741 chưa rõ ý nghĩa). Chỉ nhận tên hoặc id chính xác.

## Xuất video: `capcut_export` (20/11/2026)

- Hộp thoại Export của CapCut 9.8 nằm **trong cửa sổ chính** (giao diện Qt gốc, khác hộp thoại Project settings là web), có nhãn accessibility: `MainWindowTitleBarExportBtn`, `ExportDialog`, `ExportFileNameInput`, `ExportPathInput` (giá trị = đường dẫn file đầy đủ), `ExportSharpnessInput` (Resolution), `ExportbitRateInput`, `ExportEncoderInput` (Codec), `ExportFormatInput`, `FrameRateInput`, `ExportOkBtn`, `automationcancel`; khi xong có `automationclosebtn` + `publish_pc_btn`.
- Mở một danh sách thì các lựa chọn hiện thành nhãn chữ có toạ độ, nên tool chọn theo chữ: Resolution 480P / 720P / 1080P / 2K / 4K / 8K; Bit rate Lower / Recommended / Higher / Custom; Codec H.264, HEVC, HEVC（Alpha）, Apple ProRes 422 / LT / HQ / 4444 / Proxy / 4444XQ; Format mov / mp4; Frame rate 24 / 25 / 29.97 / 30 / 50 / 59.94 / 60 / 120 fps. Giá trị đang chọn thì không đọc được, nên tool luôn đặt đủ cả 5 mục.
- Không tìm thấy file lưu cài đặt Export (Export.ini, globalSetting, plist đều không có); CapCut nhớ lần xuất trước ở nơi khác (có thể bị mã hoá).
- **Tên file:** ô tên bỏ qua kiểu gõ unicode của helper, và phím Return trong ô tên bấm luôn Export. Tool gõ tên tạm `mcp<số>` bằng phím thật (những chữ Telex / VNI không đổi), bấm `ExportOkBtn`, rồi tự chuyển file tới `output_path` (file hoặc thư mục). Nhờ vậy không cần hộp thoại chọn thư mục của macOS, và không động tới clipboard.
- CapCut ghi file vào thư mục xuất nó đang nhớ, rồi tool chuyển đi. Sau khi tool chạy, CapCut nhớ cài đặt tool vừa dùng cho lần xuất tay tiếp theo.
- Lỗi (lựa chọn không có, không đặt được tên): tool bấm Cancel để hộp thoại không treo lại.
- Đã thử (project 1080×1920, 30 fps, 3 giây, 2 chữ): 720P / 25 fps / Higher → h264 720×1280 25 fps 2,995 s; mặc định → 1080×1920 30 fps 3,0 s (khung ở giây 2 đúng chữ thứ hai, đúng vị trí); mov khi CapCut đang tắt → tổng 29,5 s (render 2,8 s); "9K" → báo lỗi kèm danh sách lựa chọn, hộp thoại tự đóng.
- Chưa thử: project dài / nặng (thời gian chờ mặc định 30 phút), cài đặt Pro (Remove watermark, HEVC Alpha), Audio-only, Custom bitrate.

- **Bit rate tuỳ chỉnh (22/11/2026):** `bitrate=25000` (số Kbps, 1000–200000) → chọn Custom rồi gõ số vào ô Kbps. Ô này không có trong cây accessibility của CapCut 9.8, nên tool bấm theo vị trí: ngay dưới ô Bit rate, lệch trái (~27 % bề rộng ô, thấp hơn ~30 pt). `"Custom"` không kèm số giữ 25000 CapCut điền sẵn. Đã xuất thật clip 6 s 1080P: 8000 → video 7,96 Mbps; 30000 → 30,06 Mbps (ffprobe). Lần xuất này cũng là lần thử thật đầu tiên của thư mục con: tự tạo thư mục, file chuyển vào đúng chỗ.
- **Thư mục con + đánh số phiên bản (22/11/2026):**
  - Bỏ trống `output_path`: tool tự tìm thư mục dự án từ đường dẫn clip, ưu tiên thư mục có tên khớp tên project ("H50 EV - Long vid" → `T11/H50 EV - Long vid - Source da loc`), rồi tới thư mục chứa `source/` mà phần lớn clip nằm trong đó (`T11/H50EV_TikTok/source/C7395.MP4` → `T11/H50EV_TikTok`), rồi tới thư mục chung của các clip. Sau đó xuất vào thư mục con `edit/`.
  - `subfolder="edit/review"` (lồng được) đặt dưới `output_path` hoặc dưới thư mục dự án; `create_folders=true` (mặc định) tự tạo thư mục còn thiếu.
  - Khi đích là thư mục: file tên `<project>_vN.mp4|mov`, N = số `_vN` lớn nhất đang có trong thư mục + 1 (đếm cả .mp4 lẫn .mov, không phân biệt hoa thường). `version=false` → `<name>.mp4`; `name=` đổi tên gốc.
  - `dry_run=true` chỉ trả đường dẫn sẽ dùng, không xuất.
  - Đã thử bằng `dry_run` trên 8 draft thật: H50EV_TikTok → `T11/H50EV_TikTok/edit/H50EV_TikTok_v2.mp4`, H50_Lapdat → `…/edit/H50_Lapdat_v3.mp4` (đã có v2), H50_Tocdogioihan → v4 (đã có v3), BS10_Carnival_rebuild → `T11/BS10_Carnival/edit/`. Chưa xuất thật lần nào bằng phần mới (phần bấm Export trong CapCut không đổi).

## Opacity, Curve, căn chữ theo khung (20/11/2026)

- **Opacity** (`capcut_update_text(opacity=0..100)`): Blend > Opacity lưu ở `global_alpha` của chữ (so file sau khi kéo 70% trong CapCut: 0,698). Đã thử 40: chữ mờ xám, CapCut lưu lại giữ 0,4.
- **Lỗi hiển thị 50% của CapCut (không phải lỗi tool):** mở project rồi bấm chữ đầu tiên, Blend có thể hiện 50% dù dữ liệu là 100%. Đã thử: chữ do chính CapCut tạo cũng bị; bấm clip khác rồi bấm lại thì hiện đúng 100%; chữ trên preview vẫn đặc. Đã thử thêm `material_animations` như chữ của CapCut, không đổi gì nên không giữ thay đổi đó.
- **Curve** (`curve=độ`, `true` = 72, `false` / 0 = tắt): `text_curve: {enable, angle}`, kèm bit `check_flag` 128. Dương cong vòm lên, âm cong xuống. Đã thử 120 và -90 hiện đúng.
- **Căn theo khung** (`capcut_align_text`), **đo chữ** (`capcut_measure_text`), **chỉnh cỡ theo độ rộng** (`capcut_update_text(fit_width=px, fit_to="text"|"box")`): CapCut không lưu kích thước khung chữ, nên tool tự tính từ file font (`pillow` + `fonttools`). Công thức (CapCut 9.8, sửa 20/11/2026), với f = **rộng canvas ÷ 1080**:
  - Rộng khung = f × [Σ(6,242 × cỡ × advance_em ÷ typo_em) + 2,551 × cỡ + 6,19 × cỡ × `letter_spacing` × (số ký tự − 1)] (typo_em = (OS/2 sTypoAscender − sTypoDescender) / unitsPerEm). `letter_spacing` là số lưu trong file (= số trên thanh trượt ÷ 20).
  - Cao khung = f × [8,75 × cỡ cho dòng đầu + 6,27 × cỡ × (1 + `line_spacing`) mỗi dòng sau].
  - Phần chữ nhìn thấy = rộng khung − 2,551 × cỡ × f − khoảng trống trái của ký tự đầu − khoảng trống phải của ký tự cuối.
  - **Hệ số f là phát hiện mới:** cùng một cỡ chữ, CapCut vẽ to gấp 1,78 lần trên 1920×1080 và 3,56 lần trên 3840×2160 so với khung rộng 1080 (9:16, 1:1, 4:5 đều là 1). Công thức cũ không có f, nên trên project 16:9 (H50 EV) chữ ra to hơn dự tính khoảng 1,7 lần và `align_text` đặt lệch. Đo trên ảnh render (chữ trắng trên nền đen): 30 chữ, 5 khung (1080×1920, 1920×1080, 1080×1080, 1080×1350, 3840×2160), Gilmer Bold / Heavy, Arial, cỡ 4–12, chữ có dấu, giãn chữ, scale 1,5, 2 dòng: sai số độ rộng dưới 1%.
  - Thử `fit_width` trong CapCut: 800 / 900 / 700 (chữ scale 1,5) / 600 px khung → render ra 795 / 896 / 693 / 585 px chữ (đúng phần chữ dự tính, lệch ≤ 1%). Căn trái lề 120 px trên 16:9: chữ bắt đầu ở 138 px (dự tính 136).
  - Không tính: viền (preset Vietmap rộng hơn ~10–16 px do viền), bóng, nền. Vị trí: `transform.x` = tâm (px) ÷ (rộng canvas / 2), `transform.y` = tâm ÷ (cao canvas / 2), y dương là lên trên.
  - Chưa hỗ trợ: chữ dọc, chữ xoay, chữ cong (tính như chữ thẳng), font "System" của CapCut. Khoảng giãn chữ: giả định CapCut chỉ thêm giữa các ký tự (tâm chữ khớp, nhưng chưa đối chiếu bằng nút căn của CapCut).
- `capcut_measure_text` không cần mở CapCut: trả `box_px`, `box_rect` (gốc trên trái, y xuống), `text_width_px`, `text_left_right`, `center_px`. Bỏ trống id thì đo mọi chữ trong draft.
- Font trong `/System/Library/Fonts/Supplemental` (Arial, Times…) giờ tìm được theo tên.

## Text effects (chữ nghệ thuật)

- Trong CapCut: chọn chữ > bảng Text > thẻ **Effects** (hoặc tab Text > Text effects bên trái). Tài nguyên có `effect_type` **1**; trước 20/11/2026 thư viện xếp nhầm vào sticker, nay là `kind="text_effect"` (4.774 mẫu trong danh sách đã lưu đệm, theo nhóm Trending, Classic, Metal, Glow, Textured…). Hầu hết có nhãn Pro.
- Gói tải về nằm ở `Cache/effect/<id>/<md5>/`: `config.json` (`Link: TextStyle`), `effectStyle.json` (fill / strokes / shadows / inner_shadows, có thể dùng ảnh texture), các ảnh `.png`.
- Cách CapCut ghi (so file trước / sau khi bấm một effect trong CapCut 9.8, 20/11/2026):
  - Một material `type: "text_effect"` trong `materials.effects` (mẫu ở `templates/text_effect.json`), xuất hiện **2 lần** trong danh sách và **2 lần** trong `extra_material_refs` của đoạn chữ. Draft cũ cũng vậy; tool làm giống hệt.
  - Mỗi style trong `content.styles`: `fill` lấy từ `effectStyle.json` (texture gồm `range`, `scale`, `path` tuyệt đối, thêm `blend` / `alpha` khi khác mặc định; `solid.color`; `render_type`), kèm `effectStyle: {path, id}`. Viền và bóng do effect vẽ, nên style không giữ `strokes` / `shadows`.
  - Gỡ effect: bỏ material + ref, bỏ `effectStyle`, đưa fill về màu `text_color`. Viền / bóng cũ không tự khôi phục; đặt lại bằng `capcut_update_text` nếu cần.
- Đã đối chiếu trong CapCut (draft `zz_text_test`): "KIM LOẠI" với ART JP METAL M8 (kim loại vàng đỏ), "ARTISTIC" với ART EN ARTISTIC M12 (viền trắng, lấp lánh), "GLOW" với 亮眼黄发光字-1 (tự tải, phát sáng vàng), và gỡ effect CapCut đã áp trên "Vietmap test" (về chữ trắng). CapCut tự lưu lại vẫn giữ nguyên.
- Chưa đối chiếu: ô effect có sáng đúng trong thẻ Effects không; effect Pro khi xuất video với tài khoản không Pro.

## Animation chữ: caption, tuỳ chọn, áp hàng loạt
- **Caption animation** (`caption_name`, vd. "Karaoke Pop 2", "Sprout Up"): highlight/hiện từng từ theo thời gian. CapCut lưu thời gian từng từ trong `words` của chữ (mili giây tính từ đầu đoạn chữ; mỗi khoảng trắng là một mục dài 0 ở cuối từ trước). Animation kéo dài cả đoạn chữ.
  - Không truyền `word_timings` thì tool chia thời gian theo độ dài từ. Truyền `word_timings=[[bắt đầu, kết thúc], ...]` (giây, mỗi từ một cặp, theo thứ tự) để khớp giọng đọc, vd. lấy từ transcript.
  - Caption thay cho in/out/loop, đúng như các draft thật (61/61 caption đứng một mình).
  - Sửa nội dung chữ bằng `capcut_update_text` thì thời gian từng từ được chia lại theo từ mới.
- **Tuỳ chọn** (`in_params` / `out_params` / `loop_params`): chỉ một số animation có, đọc từ `extra.json` của tài nguyên. `capcut_list_text_animations` hiện ra, vd. Glitch `mode` word/all; Fade Out và Zoom Out 2 `mode` all/char/word; loại có `direction` up/down/left/right. Lưu ở `anim_adjust_params` (`anim_mode`, `direction`).
- **Áp hàng loạt:** `segment_ids=[...]` hoặc `track_index` (mọi chữ trên track đó), trong một lần sửa và một bản backup.
- **Độ dài mặc định** = độ dài được dùng nhiều nhất trong các draft (vd. Fade In / Fade Out 0,52 giây). `animation_duration` trong `extra.json` của tài nguyên **không** phải số CapCut áp (Fade Out ghi 1,6 giây nhưng 953 lần dùng thật đều ~0,52), nên không dùng.
- `capcut_list_texts` giờ trả `segment_id` và animation đang gắn trên mỗi chữ.
- Chỉ dùng được animation đã tải. Tên của animation đã tải mà chưa dùng thì không đọc được (cơ sở dữ liệu tài nguyên `Cache/ressdk_db` trống), nên muốn thêm loại mới: dùng thử một lần trong CapCut rồi `refresh=true`.
- Đã thử trong CapCut 9.8 (draft `zz_textanim_test`, 19/11/2026): Karaoke Pop 2 chia tự động highlight đúng từ ở giây 2,2 ("Vietmap"), 5 ("đường"), 8,5 ("minh"); Glitch `mode=word` ở giây 0,25 hiện "GLITCH" xong rồi mới nhiễu từ sau; Fade Out cuối "Dòng một"; áp Fade In/Out cho cả track. CapCut tự lưu lại vẫn giữ `words` và `anim_mode`.

## Nhập phụ đề, khử ồn âm thanh
- `capcut_import_subtitles` đọc:
  - `.srt` / `.vtt`: giữ xuống dòng, bỏ thẻ `<i>`, `{...}`.
  - Whisper `.json` (`{"segments": [{"start", "end", "text", "words": [{"word", "start", "end"}]}]}`), vd. từ `mlx_whisper.transcribe(..., word_timestamps=True)`. Mảnh từ không có khoảng trắng phía trước (Whisper hay tách "angrobots" + ".bf10") được dính vào từ trước, gộp luôn thời gian.
- Mỗi cue thành một đoạn chữ trên **track chữ mới** (hoặc `track_index`). Cue chồng lên cue sau thì bị cắt tại điểm bắt đầu của cue sau; cue ngắn hơn 1 khung bị bỏ (có báo). Thời gian làm tròn theo khung. `offset_s` dời toàn bộ.
- Kiểu chung: `font`, `font_size` (mặc định 8), `color`, `stroke_*`, `x`, `y` (mặc định -0.55, vùng dưới), `uppercase`, và `style` = các khoá của `capcut_update_text` (vd. `{"bold": true, "background": {...}, "shadow": true}`).
- Animation: `in_name` / `out_name` cho mọi cue; hoặc `caption_name` (vd. "Karaoke Pop 2"): với JSON thì highlight theo **đúng thời điểm từng từ được nói**, với SRT thì chia theo độ dài từ.
- `capcut_set_audio_denoise`: bật thì ghi `is_denoise=true`, `denoise_rate=0.85`; tắt thì `false` / `1.0`, giống 2.390 / 143 draft thật. Mô hình nằm sẵn trong app (`Resources/audiosami/unet_denoise_44k_music_model_v1.0.model`). Tính năng Pro; CapCut xử lý khi phát / xuất.
- Đã thử trong CapCut 9.8 (draft `zz_subs_test`, 19/11/2026):
  - Transcribe 10 giây clip bằng mlx-whisper small, nhập JSON với Karaoke Pop 2 + nền đen bo góc + chữ đậm: ở giây 1,7 highlight đúng chữ "tỉ" (0,98–1,24 giây trong câu).
  - SRT 3 cue với Fade In/Out, viết hoa: 2 dòng hiện đúng, cue chồng được cắt tại 3,1 giây, cue 10 ms bị bỏ.
  - Reduce noise hiện đã tích trong bảng Audio.
  - CapCut tự lưu lại vẫn giữ `words` và denoise.
- **Chưa làm, có lý do:**
  - **Normalize loudness** (`loudnesses`): cần `loudness_param` do CapCut tự đo và một `file_id` không suy ra được (không khớp md5 của đường dẫn, tên file hay 1 MB đầu).
  - **Marker** (`time_marks`): mốc thời gian trong draft thật không rõ tính theo đâu.
  - **Crop**: không có mẫu nào trong 11.804 clip của máy.

## Filter (LUT), sticker, animation clip
- "Filter" ở đây là **LUT .cube**, vì đó là cách bạn chỉnh màu trong các project. Filter có sẵn của CapCut chưa hỗ trợ: trên máy chưa có bản nào còn dùng được để lấy làm mẫu.
- Truyền đường dẫn .cube mới thì server làm giống nút Import của CapCut: chép file vào `Resources/Lut/<tên>/`, tạo ảnh preview bằng ffmpeg, rồi ghi thêm vào `LutImportCfg.json`. Trước khi ghi, file này được backup vào `backups/`. LUT đã import thì ở lại trong thư viện CapCut để dùng tiếp.
- Mỗi clip chỉ có một LUT; gắn LUT mới sẽ thay LUT cũ. `lut=None` để gỡ.
- Sticker và animation clip chỉ dùng được loại đã tải (`refresh=true` để quét lại sau khi dùng loại mới trong CapCut). Nhiều sticker trùng tên, ví dụ "Arrow", nên truyền `id` để chọn đúng cái.
- Sticker dùng được keyframe x, y, scale, rotation.
- Combo (group) thay thế in/out, giống CapCut. Hiện máy bạn chưa tải animation combo nào.

## Chỉnh màu cơ bản và animation sticker
- Giá trị nhập vào là đúng con số trên thanh trượt trong bảng Adjust của CapCut (đa số chạy -50..50). File draft lưu số đó ÷ 50; mình đã đối chiếu trong CapCut 9.8 (đặt 25 thì CapCut hiện 25).
- "brightness" trong file draft chính là thanh **Exposure** trên giao diện, nên dùng tên nào cũng được.
- Mặc định giá trị mới gộp với giá trị đang có; `reset=true` xoá hết chỉnh màu cũ trước khi ghi. Chỉnh màu dùng được chung với LUT.
- Animation sticker hoạt động giống animation chữ: in + out, hoặc loop thay cho cả hai. Hiện máy đã tải 19 loại.

## Filter có sẵn, HSL, Curves
- Filter có sẵn dùng được theo hai cách:
  - **Trên track filter** (`capcut_add_filter`): tác động lên mọi lớp bên dưới trong khoảng thời gian của nó, giống khi bấm "+".
  - **Gắn thẳng vào clip** (`capcut_set_clip_builtin_filter`): chỉ tác động lên clip đó và chạy theo clip, giống khi kéo filter thả lên clip. Mỗi clip một filter có sẵn; dùng chung được với LUT và các chỉnh màu khác.
- Chỉ dùng được filter đã tải về và đã áp ít nhất một lần trong một project. Hiện có: Island Duo, Nature, Warm Country, Blooming Sky, Golden Amber (mình tải và áp thử trong CapCut ngày 18/11/2026). Muốn thêm: áp filter đó một lần trong CapCut, rồi gọi `capcut_list_filters` với `refresh=true`. Lần quét lại vẫn giữ các mục cũ nếu file của chúng còn trong cache, kể cả khi project gốc đã bị xoá.
- HSL: giá trị nhập đúng bằng số trên thanh trượt của CapCut (-100..100), đã đối chiếu 1:1. Thanh "lightness" trên giao diện tên là "Brightness".
- Curves: mỗi kênh là danh sách điểm [x, y] trong 0..1. Server tự thêm (0,0) và (1,1), và tự tính tay nắm cong mượt. Kênh nào không truyền thì giữ nguyên; `reset=true` đưa mọi kênh về đường thẳng.

## Color wheel và mask
- Color wheel: số nhập đúng bằng số CapCut hiện dưới mỗi bánh, thường rất nhỏ (ví dụ 0.06); đã đối chiếu khớp tuyệt đối. Intensity 0..100.
- Hai chế độ:
  - **Log** (mặc định): shadow, midtone, highlight, offset.
  - **Primary**: lift (CapCut gọi là Shadows), gamma (Middle grey), gain (bánh thứ ba, CapCut ghi là "Tint"), offset. Ở chế độ này vẫn gõ được tên shadow / midtone / highlight.
- Mỗi clip chỉ dùng một chế độ, giống CapCut: đổi chế độ thì bánh xe của chế độ cũ tự bị gỡ.
- Mask: mỗi clip một mask, gắn mới thì thay mask cũ.
  - `x`, `y` là tâm mask: 0 là giữa clip, 1 là mép.
  - `width`, `height` tính theo tỉ lệ khung clip: 1.0 là bằng cả khung.
  - `feather`, `round_corner` dùng thang 0..100 như thanh trượt.
  - Đã đối chiếu: vị trí, kích thước và góc xoay khớp với số CapCut hiện.
- **Keyframe mask** (`capcut_add_mask_keyframes`), dùng cho cả clip và lớp Adjustment:
  - Giá trị cùng đơn vị với `capcut_set_clip_mask`: x / y là tâm (y hướng lên), width / height tính theo tỉ lệ clip (hoặc canvas trên lớp Adjustment), rotation tính bằng độ, feather và round_corner từ 0 đến 100.
  - CapCut lưu keyframe mask chung với keyframe khác của đoạn, với thuộc tính `KFTypeCommonMask*` (PositionX/Y, SizeWidth/Height, Rotation, Feather, RoundCorner). `material_id` của keyframe là `constant_material_id` của mask.
  - Thời gian: trên clip tính theo thời gian của video gốc (đầu đoạn gốc + t × tốc độ, giống keyframe thường); trên lớp Adjustment tính từ đầu đoạn.
  - Gắn mask mới (thay mask cũ) hoặc gỡ mask thì keyframe của mask cũ tự bị xoá. Mask Brush (vẽ theo từng khung) không keyframe được. `replace=true` chỉ xoá keyframe của mask, giữ keyframe khác của clip.
  - Chưa hỗ trợ keyframe cho Expansion (chưa có mẫu đối chiếu đơn vị).
  - Đã thử 19/11/2026: (1) clip cắt đầu 2 giây, mask Circle to dần 0.1 → 1.5 kèm feather 0 → 40: đầu clip là chấm tròn nhỏ, giây 1,8 gần như mở hết khung. (2) lớp Adjustment với saturation -50 và mask Rectangle trượt x -0.6 → 0.6, xoay 0 → 20°: ở giữa lớp CapCut hiện X = -7 px, Rotation = 10,0°, các ô có biểu tượng keyframe. Sau khi CapCut tự lưu, keyframe vẫn giữ nguyên.
- **Lỗi hiển thị của CapCut**: mở lại project thì ô Feather / Round corners trong bảng Mask hiện 0, nhưng khung hình vẫn có viền mờ và góc bo đúng. Mask do CapCut tự tạo cũng bị y như vậy, nên không phải lỗi của MCP.
- Hình mask hỗ trợ: Rectangle, Circle, Stars, Heart, Split, Filmstrip, Text, Pen, Brush.
- **Text**: truyền `text`, có thể kèm `font` (tên font hoặc file .ttf), `font_size` (mặc định 40), `bold`, `underline`. Chữ trong mask là khung nhìn xuyên xuống video.
- **Pen**: truyền `points` = đường viền khép kín `[[x, y], ...]`, ít nhất 3 điểm, toạ độ -1..1 theo khung clip với **y hướng lên**. `smooth=true` để bo cong các góc.
- **Brush**: truyền `brush_image` = ảnh đen trắng, phần trắng là phần hiện. Chỉ dùng cho clip video.
  - Server làm giống cách CapCut 9.8 lưu: ghi ảnh alpha 512 px cho từng khung hình gốc vào `adjust_mask/<id>/` trong project, kèm `data.json`, `desc.json` và `interactiveFrame`.
  - Không có `track_*` thì mask **đứng yên** theo đúng ảnh bạn đưa.
- **Brush bám theo vật thể (AI)**: truyền `track_points` (điểm nằm trên vật thể), hoặc `track_box` (khung bao quanh `[x1, y1, x2, y2]`), hoặc `brush_image` kèm `track_object=true`. Toạ độ theo khung clip, -1..1, y hướng lên.
  - `track_negative_points` để chỉ những chỗ **không** thuộc vật thể.
  - `track_at_s` là thời điểm (giây, tính từ đầu clip) mà điểm/khung áp vào; mô hình bám xuôi và ngược từ đó.
  - Dùng mô hình **SAM 2.1 Small** của Meta (cache Hugging Face, tải ngày 18/11/2026), chạy trên GPU Apple ở chế độ float16. Kết quả gần như trùng tuyệt đối với float32 nhưng nhanh gấp đôi.
  - Tốc độ (khi SAM chạy trên mọi khung): khoảng **0,8–1 giây cho mỗi khung** trên M4 16 GB, khoảng 0,12 giây trên RTX 3060. Clip 3 giây (76 khung) mất khoảng 60 giây trên M4.
  - **`track_fps` (mặc định 20):** SAM chỉ chạy khoảng 20 khung mỗi giây (cứ `round(fps gốc / 20)` khung lấy một, tính từ khung có điểm/khung). Các khung còn lại được lấp bằng cách dịch và co giãn mask của hai khung đã dò kề bên theo tâm và kích thước của chúng (`capcut_maskinterp.py`). Vẫn ghi đủ mask cho từng khung gốc. `track_fps=0` để SAM chạy trên mọi khung như trước. Clip gốc 25–30 khung/giây chỉ bớt khoảng một nửa số khung, clip 24 khung/giây thì không đổi.
  - Đo trên 25 clip iPhone 4K 60 khung/giây quay sản phẩm cầm tay (mỗi clip tối đa 8 giây, 8.547 khung, RTX 3060, 20/12/2026): so với SAM chạy trên mọi khung, IoU trung bình 0,992, 5% khung tệ nhất trung bình 0,979, chỉ 3 khung dưới 0,8; tổng thời gian 492 giây thay vì 1.305 giây. Các khung lệch nhiều nhất là do chính SAM chập chờn (lúc gộp thêm chi tiết bên cạnh, lúc không), không phải do nội suy đặt sai chỗ.
  - Môi trường chạy riêng: `~/tools/capcut-mcp/.venv-tracker` (torch 2.8.0, torchvision 0.23.0, transformers 5.21.0). Nếu mất, tạo lại bằng:
    `uv venv --python 3.11 .venv-tracker && uv pip install --python .venv-tracker/bin/python "torch==2.8.0" "torchvision==0.23.0" "transformers==5.21.0" numpy pillow`
  - Script bám vật thể: `tracker.py`. Đặt biến môi trường `CAPCUT_TRACK_FP32=1` nếu muốn chạy float32 (chậm hơn, tốn bộ nhớ hơn).
  - Nên đóng bớt ứng dụng nặng khi bám clip dài; nếu GPU hết bộ nhớ, tool sẽ báo lỗi và không ghi gì vào project.

## Xoá nền, chroma key, nâng chất lượng
- **Xoá nền** và **nâng chất lượng** là AI của CapCut (tính năng Pro), chạy ngay trong CapCut. MCP chỉ **bật công tắc** trong file project; lần sau mở project, CapCut tự xử lý:
  - Xoá nền: CapCut ghi kết quả vào `matting/<md5 đường dẫn video>/` trong project.
  - Nâng chất lượng: CapCut render một video mới vào `Resources/videoAlg/` (tên file do CapCut tự đặt). Khá chậm: clip 3 giây 4K mất vài phút. Timeline hiện "Enhancing image quality… x%" trong lúc chạy.
  - Đã thử: bật bằng MCP trên project mới, mở CapCut là nó tự chạy cả hai.
  - Mức nâng chất lượng: HD (lưu là 0), UHD (1, mặc định), AI HD (3); cả ba đã đối chiếu trong CapCut.
- **Stabilize** và **Reduce image noise** cũng là AI của CapCut (Pro), hoạt động giống nâng chất lượng: MCP bật công tắc, CapCut xử lý khi mở project.
  - Stabilize lưu ở `stable.stable_level`: Minimum cut = 1, Recommended = 2 (mặc định), Most stable = 3; cả ba đã đối chiếu.
  - Reduce image noise: Weak = 0 (mặc định), Strong = 1; cả hai đã đối chiếu.
  - **Optical flow** (mục Basic): thuật toán `SmartComplementFrame`, nội suy khung hình lên frame rate chọn (mặc định 30 fps). Khác với "Smooth slow-mo" trong tab Speed (dùng khi làm chậm), xem `capcut_set_clip_speed`. Đã thử bật 60 fps cùng khử nhiễu và Stabilize trên một clip: CapCut hiện "Applying 3 features…" và chạy cả ba. Chưa đọc được con số fps trên giao diện, nhưng sau khi CapCut tự lưu thì file vẫn giữ 60.
  - Khử nhiễu và nâng chất lượng dùng chung được trên một clip: server gộp các thuật toán như CapCut, bật/tắt cái này không làm mất cái kia. Đã thử: clip có cả HD + Strong, CapCut hiện "Applying 2 features…".
  - Hai thiết lập này nằm trong material video. Nếu nhiều clip dùng chung một material, server tách riêng một bản cho clip được chỉnh để không ảnh hưởng clip khác.
- **Chroma key** không cần AI: CapCut khử màu ngay khi hiển thị. Màu nhập dạng `#RRGGBB`; các thanh trượt dùng thang 0..100 như giao diện. Đã đối chiếu: Intensity 45, Feather edge 10, Clean up edge 20 hiện đúng.
- Chưa hỗ trợ Custom removal (xoá nền bằng cọ) và nét viền (Stroke) quanh vật thể đã tách.

## Crop

- Crop nằm trên **media của clip** (`materials.videos[].crop`): 4 góc `upper_left_x/y`, `upper_right_x/y`, `lower_left_x/y`, `lower_right_x/y` theo tỉ lệ 0..1 của khung nguồn, kèm `crop_ratio` ("free") và `crop_scale` (1.0). Clip dùng chung media với clip khác sẽ được tách bản sao trước khi sửa.
- CapCut tự giãn vùng giữ lại cho vừa khung (giống ảnh gốc, vừa theo chiều rộng hoặc cao); không cần đổi scale của clip.
- Không có draft nào trong 514 draft trên máy dùng crop (11.806 clip đều để mặc định), nên tool được làm theo cấu trúc rồi kiểm tra trực tiếp.
- Đã đối chiếu (20/11/2026, CapCut 9.8.0, video lưới testsrc2 1280×720 trong khung 9:16): (0.25, 0.1, 0.75, 0.9) và (0, 0, 0.5, 0.5) đều hiện đúng vùng, so khớp với `ffmpeg crop` cùng khung hình (lưới và cột màu trùng nhau).
- Chưa làm / chưa đối chiếu: tỉ lệ cố định (giá trị `crop_ratio` khác "free" chưa có mẫu), xoay trong hộp Crop (4 góc không còn là hình chữ nhật), keyframe crop, và số hiển thị trong hộp Crop của CapCut.
- `capcut_replace_media` giữ nguyên crop (tỉ lệ) khi thay file.

## Lớp Adjustment
- `capcut_add_adjustment_layer` tạo một đoạn trên track adjust, đặt tên Adjust1, Adjust2… như CapCut. Nếu chồng thời gian với lớp có sẵn thì lớp mới tự sang track adjust khác.
- Dùng `segment_id` trả về với các tool màu, giống như với clip: `capcut_set_clip_filter` (LUT), `capcut_set_clip_color`, `capcut_set_clip_hsl`, `capcut_set_clip_curves`, `capcut_set_clip_color_wheels`. Lớp tác động lên mọi clip bên dưới trong khoảng thời gian của nó.
- `capcut_set_clip_mask` cũng dùng được để giới hạn vùng chỉnh, với các hình Rectangle, Circle, Split, Filmstrip, Text, Pen. Stars, Heart và Brush không có trên lớp Adjustment trong CapCut. Trên lớp này, `width`/`height` tính theo **khung canvas**.
- Filter có sẵn, xoá nền, chroma key và nâng chất lượng chỉ dùng cho clip video, không dùng cho lớp Adjustment.
- Xoá lớp bằng `capcut_delete_segment`.

## Tốc độ clip
- `capcut_set_clip_speed` đổi tốc độ kiểu Speed > Standard của CapCut. Độ dài trên timeline = độ dài đoạn gốc ÷ tốc độ, ví dụ 0.5x thì dài gấp đôi.
- `ripple=true` (mặc định) đẩy các clip phía sau trên **cùng track** cho khít, giống track chính của CapCut. Chữ, nhạc, sticker trên track khác **không** tự dịch, nên cần chỉnh lại nếu chúng phải khớp với hình.
- Keyframe của clip gắn theo khung nguồn nên không cần giãn; CapCut tự dời chúng theo tốc độ mới (xem mục Keyframe).
- `smooth="optical_flow"` hoặc `"frame_blending"`: Smooth slow-mo (Pro), CapCut xử lý khi mở project. Chỉ dùng cho video.
- `change_pitch=true`: bật "Change audio pitch" (giọng/nhạc cao lên khi nhanh, trầm xuống khi chậm). Mặc định tắt, tức giữ nguyên cao độ.
- Đã thử: 0.5x + Optical flow (CapCut hiện 0.50x, 2.0s → 4.0s, "Applying Smooth slow-mo"), 2x, audio 1.5x, và Change audio pitch bật; tất cả hiện đúng.
- **Curve** (tốc độ thay đổi trong clip): truyền `curve` thay cho `speed`.
  - Dùng tên preset: `Montage`, `Hero`, `Bullet`, `Jump cut`, `Flash in`, `Flash out`.
  - Hoặc tự vẽ bằng điểm `[[x, tốc độ], ...]`: x từ 0 đến 1 dọc theo clip (phải bắt đầu ở 0 và kết thúc ở 1), tốc độ từ 0.1 đến 10. Ví dụ "nhanh vụt ở giữa": `[[0,1],[0.4,1],[0.5,4],[0.6,1],[1,1]]`.
  - MCP tính độ dài clip bằng cách nối thẳng các điểm. CapCut làm mềm đường cong (trên thang log) nên khi mở project nó **tự tính lại** độ dài và tự xếp lại các clip trên track chính. Chênh lệch thường dưới 1%: đã thử Flash in, Montage và một curve tự vẽ, không có chồng hay hở.
  - Đã thử: CapCut nhận đúng preset (tab Curve tô sáng Flash in và vẽ đúng đường cong).
- Chưa hỗ trợ: Velocity effects.

## Tách, sửa segment, fade âm thanh, blend
- **Tách** (`capcut_split_segment`): `at_s` tính từ đầu timeline, tự làm tròn về khung hình gần nhất, phải cách hai đầu ít nhất 1 khung.
  - Mỗi nửa có bản sao riêng của LUT, màu, mask, animation… (sửa nửa này không ảnh hưởng nửa kia). File media dùng chung, như CapCut.
  - Keyframe chia tại điểm cắt; server thêm một keyframe nội suy ở cả hai phía nên hình không bị giật.
  - Animation vào và fade-in ở lại nửa đầu; animation ra và fade-out sang nửa sau. Transition sau clip chuyển sang nửa sau (vẫn đúng điểm cắt cũ).
  - Từ chối: clip có speed curve, clip có mask Brush (ảnh theo từng khung) → tách trong CapCut.
- **Sửa** (`capcut_update_segment`): chỉ giá trị nào truyền vào mới đổi.
  - Không đẩy clip khác: nếu chỗ mới chồng lên segment khác, tool báo lỗi kèm id segment đó.
  - `duration_s` với clip = lượng media dùng × tốc độ; nếu vượt cuối file thì tự cắt ngắn và báo trong `notes`.
  - `source_start_s` cắt đầu clip (chọn đoạn trong file nguồn), vị trí trên timeline giữ nguyên. Keyframe theo khung nguồn nên đi theo hình.
  - Transition không còn nằm giữa hai clip sát nhau sẽ bị gỡ và báo trong `notes`. Animation dài quá độ dài mới thì báo lỗi; fade dài quá thì tự co.
  - Thuộc tính đã có keyframe thì keyframe thắng giá trị tĩnh (tool có cảnh báo).
  - Chuyển track phụ đi mà track đó rỗng thì track tự bị bỏ.
- **Fade âm thanh**: lưu ở `materials.audio_fades` (`fade_in_duration` / `fade_out_duration`, µs), dạng giống CapCut 7.x–9.8. Tổng in + out không được dài hơn clip.
- **Blend**: 10 mode có sẵn trong app (`/Applications/CapCut.app/Contents/Resources/MixMode`, không cần tải): Darken, Screen, Overlay, Multiply, Lighten, Hard light, Soft light, Linear burn, Color burn, Color dodge. `Normal`/`None` để gỡ.
  - Lưu là một material `effects` loại `mix_mode`; mẫu ở `templates/mix_modes.json`. Screen, Linear burn, Color dodge lấy từ draft thật; tên các mode còn lại suy ra từ `nameId` trong `MixMode.json` của CapCut (Multiply đã đối chiếu trong CapCut, các mode khác chưa).
  - CapCut không cho blend trên track chính, nên tool cũng từ chối; chuyển clip sang track chèn trước.
  - `opacity` chính là độ mờ của clip (giống `alpha` ở `capcut_update_segment`, nhưng thang 0..100).
- Đã thử trong CapCut 9.8 (draft `zz_segedit_test`, 19/11/2026): tách clip 6s ở giây 3 (2 đoạn 3s, transition Cross Fade vẫn ở giây 6), tách chữ có keyframe alpha, tách nhạc có fade 1s/2s (CapCut hiện nửa sau Fade in 0.0s / Fade out 2.0s, volume -1.9 dB = 0.8), ảnh chèn dời sang 2s với x 0.3, y -0.2, scale 0.6, xoay 10° (CapCut hiện Scale 60%, Position 324 / -384, Rotate 10°), blend Multiply + Opacity 90% hiện đúng; cắt đầu clip 2 (source 1s, dài 3s) hiện đúng trên timeline.

## Sửa chữ và nền clip
- `capcut_update_text` chỉ đổi giá trị nào được truyền vào. Vị trí/scale/xoay của chữ thì dùng `capcut_update_segment`.
  - Đổi `text` trên chữ nhiều màu (rich text) thì chữ còn một kiểu, lấy theo đoạn đầu.
  - Số nhập đúng bằng số trên giao diện CapCut 9.8 (đã đối chiếu): Font size; Character / Line (lưu ÷ 20); khung nền Opacity, Rounded rectangle, Height, Width (lưu ÷ 100); bóng Opacity (÷ 100), Bluriness (lưu × 0.03; mặc định 15), Distance (giữ nguyên).
  - `stroke_width` giữ đơn vị cũ của `capcut_add_text`; thanh Thickness của CapCut hiện số đó × 500 (0.08 = 40).
  - Đậm = `bold` trong style + `bold_width 0.008`; nghiêng = `italic` + `italic_degree 10`, giống chữ CapCut tạo.
  - **`check_flag`** của chữ là các bit bật tính năng: 8 = viền, 16 = khung nền, 32 = bóng (1|2|4 luôn bật). Thiếu bit 16 thì CapCut bỏ qua khung nền dù đã có màu; server tự tính lại bit sau mỗi lần thêm/sửa chữ.
  - Chưa đối chiếu: góc bóng `angle` (giao diện bị che), Glow, Bubble.
- `capcut_set_clip_canvas`: chỉ cho clip trên track chính, giống CapCut. Clip phải nhỏ hơn khung (vd. clip ngang trong khung dọc, hoặc đã thu nhỏ) mới thấy nền.
  - `blur` mức 1..4 lưu là 0.0625 / 0.375 / 0.75 / 1.0. Mức 1, 2, 4 có trong draft thật; mức 3 (0.75) là suy ra, đã thấy mờ đúng trong CapCut nhưng chưa đọc được ô đang chọn.
  - Màu lưu dạng `#rrggbbaa`. Ảnh: truyền đường dẫn ảnh trên máy; CapCut đọc thẳng file đó, nên đừng xoá/dời ảnh.
- Đã thử trong CapCut 9.8 (draft `zz_text_canvas_test`, 19/11/2026): nền mờ, nền xanh `#1a73e8`, nền ảnh PNG; chữ "VIETMAP LIVE" vàng, đậm, nghiêng, cỡ 15, khung xanh 80% / bo 30% / cao 10% / rộng 20%; chữ "Bóng đổ" bỏ viền, gạch chân, Character 5, Line 10, bóng đỏ 60% / Distance 8. Tất cả hiện đúng số.
- `capcut_create_draft` giờ bỏ dòng cũ cùng đường dẫn trong danh sách project nếu thư mục từng bị xoá ngoài CapCut (trước đây sẽ hiện 2 dòng trùng tên).

## Cuộn giao diện CapCut (tìm tool trong app)
Các tool này điều khiển **giao diện** CapCut (không sửa project): cuộn bảng thuộc tính, thư viện sticker/hiệu ứng, timeline lên/xuống/trái/phải, và chụp cửa sổ để xem.

| Tool | Dùng để |
|---|---|
| `capcut_ui_status` | Xem quyền của app trợ giúp và vị trí cửa sổ CapCut; `request_permissions=true` để macOS hiện hộp thoại xin quyền |
| `capcut_ui_screenshot` | Chụp cửa sổ CapCut (kể cả khi bị che), cắt theo vùng: `properties`, `media`, `library_categories`, `timeline`, `player`, `toolbar`, `window` |
| `capcut_ui_scroll` | Cuộn `up` / `down` / `left` / `right` tại một vùng hoặc một điểm `x`, `y` (tỉ lệ 0..1 của cửa sổ); mặc định trả kèm ảnh sau khi cuộn |

- **Vì sao cần app trợ giúp:** CapCut bỏ qua sự kiện cuộn kiểu con lăn do phần mềm gửi. Đã thử ngày 19/11/2026: chạy nền và chạy trên cùng, bằng computer-use và Quartz, đơn vị dòng và pixel, cả Page Down / phím mũi tên; danh sách sticker và lưới project đều đứng yên. Cách còn lại là giả lập **cuộn trackpad** (cuộn liên tục, có pha bắt đầu/kết thúc), mà muốn gửi được thì cần quyền Accessibility.
> **Từ 22/11/2026 hai app trợ giúp đã gộp thành `CapCutHelper.app`** (bundle `local.capcut-mcp.helper`, mã `helper/main.swift`, quyền Accessibility + Screen Recording đã bật). Các đoạn dưới nói về CapCutUIHelper / CapCutClickHelper là lịch sử; lệnh và cách gọi giữ nguyên. Build lại: `cd ~/tools/capcut-mcp/helper && swiftc -O main.swift -o ../CapCutHelper.app/Contents/MacOS/CapCutHelper && codesign --force --deep -s - ../CapCutHelper.app` (sau đó phải bật lại quyền).

- **App trợ giúp:** `CapCutUIHelper.app` (bundle id `local.capcut-mcp.ui-helper`, mã nguồn `ui_helper/main.swift`). Đường dẫn cố định, nên chỉ cần cấp quyền một lần:
  - System Settings > Privacy & Security > **Accessibility** → bật CapCutUIHelper (để cuộn).
  - System Settings > Privacy & Security > **Screen & System Audio Recording** → bật CapCutUIHelper (để chụp). App **không tự hiện** trong danh sách này: bấm **+** rồi chọn `~/tools/capcut-mcp/CapCutUIHelper.app`.
  - App ký ad-hoc: **build lại thì macOS có thể coi là app mới** và cần bật lại quyền. Build lại bằng:
    `cd ~/tools/capcut-mcp/ui_helper && swiftc -O main.swift -o ../CapCutUIHelper.app/Contents/MacOS/CapCutUIHelper && codesign --force --deep -s - ../CapCutUIHelper.app`
- CapCut chỉ nhận cuộn khi nó ở trên cùng. Tool đưa CapCut lên (`activate=true`, bắt buộc: thiếu nó thì CapCut bỏ qua), đặt chuột vào vùng cần cuộn, cuộn (~0,5 giây), **trả chuột về chỗ cũ** và **trả focus cho app đang dùng trước đó** (`restore_focus=true`, dùng `lsappinfo` + `open -b`, không cần quyền thêm). Trong lúc cuộn đừng di chuột.
- `amount` tính bằng point: 400 ≈ 2–2,5 hàng sticker. CapCut không cuộn đều từng pixel nên kết quả xấp xỉ; nên chụp lại sau mỗi lần cuộn (mặc định tool trả ảnh kèm).
- Vùng (`area`) đo theo bố cục mặc định của CapCut 9.8. Nếu đã kéo các đường chia, hãy chụp trước rồi truyền `x`, `y`.
- Muốn cuộn ngang timeline thì timeline phải dài hơn khung (phóng to timeline trước).
- Ảnh chụp lưu tạm ở `$TMPDIR/capcut-mcp-ui/`.
- **Đã thử trong CapCut 9.8 (19/11/2026):** thư viện Stickers cuộn xuống và lên; bảng thuộc tính chữ cuộn xuống (lộ Transform / Blend / Stroke, đúng bảng mà trước đây không cuộn được) và lên lại; timeline (sau khi phóng to) cuộn phải tới cuối project và cuộn trái lại. Focus trả về Claude đúng.
- **Chụp màn hình** đã thử sau khi bật Screen Recording: chụp cả cửa sổ (kể cả khi CapCut nằm dưới app khác), cắt theo vùng `library_categories` / `properties`, và ảnh kèm sau khi cuộn (trang chủ cuộn xuống ~2,5 hàng project rồi lên lại). Ảnh vùng nhỏ giữ nguyên cỡ, không bị phóng to; ảnh cũ hơn 1 giờ tự bị xoá.

## Tải tài nguyên mới (chưa từng dùng)
- `capcut_search_resources`: tìm trong danh sách online mà CapCut đã lưu trên máy. Lọc được theo `kind` (transition, filter, effect, text_animation, clip_animation, sticker_animation, sticker), theo tên (`query`), danh mục (`category`, ví dụ "Light", "Retro", "Mask"), loại animation (`anim_type`: in / out / loop / caption / group), và chỉ hiện cái chưa tải (`only_new`). Mỗi kết quả cho biết đã tải chưa và có phải Pro không.
- `capcut_download_resources`: tải theo id (an toàn nhất) hoặc tên. Server làm giống CapCut:
  - tải file zip qua link có sẵn chữ ký, kiểm tra md5;
  - lưu `Cache/effect/<id>/<md5>_tmp`, giải nén vào `<md5>/` và ghi `effect_required_files.tag` (sticker lưu ở `Cache/artistEffect`);
  - thêm vào catalog tương ứng trong `templates/` với thông số mặc định đọc từ `extra.json` của gói: độ dài transition, độ dài animation, các thanh chỉnh của hiệu ứng.

  Dùng được ngay với `capcut_add_transition`, `capcut_add_filter` / `capcut_set_clip_builtin_filter`, `capcut_add_effect`, `capcut_set_text_animation`, `capcut_set_clip_animation`, `capcut_set_sticker_animation`, `capcut_add_sticker`. CapCut có thể đang mở khi tải.
- **Nguồn danh sách**: CapCut lưu các phản hồi API của mọi bảng tài nguyên nó từng hiện vào `Cache/ressdk_db/<hồ sơ>/rp.db` (bảng `http_cache`). Server đọc bản sao của file này (không đụng file CapCut đang dùng) và dựng `templates/online_index.json`; tự dựng lại khi CapCut cập nhật cache, hoặc gọi `refresh=true`.
  - Ngày 19/11/2026 có **13.564 tài nguyên**: 5.039 sticker, 4.786 animation clip, 2.167 animation chữ, 817 transition, 505 hiệu ứng, 134 filter, 116 animation sticker.
  - Chỉ có những bảng (và trang) CapCut **đã từng hiện**. Muốn có thêm, ví dụ filter mới có 134 cái, mở bảng đó trong CapCut và cuộn qua các danh mục một lần, rồi tìm lại.
- Bảng `effect_type` → loại: 19 transition, 12 filter, 7 / 47 hiệu ứng video (bỏ các danh mục cần AI đám mây như AI Photo, Face swap), 18 animation chữ, 13 animation clip, 35 / 54 animation sticker, 2 sticker, 1 text effect. Mã khác (font 10, text template 48 / 6, giọng đọc 11 / 26, AI avatar 58…) chưa hỗ trợ tải.
- Link tải có hạn (khoảng năm 2027). Nếu tải báo sai md5 / hết hạn: mở bảng đó trong CapCut để nó làm mới danh sách.
- Đã thử 19/11/2026: tải mới 7 loại rồi dựng project bằng chúng: transition Glitch Streak, filter Newsprint (Pro), hiệu ứng Sinister Volt, animation chữ Stencil Popup, animation clip Diagonal Closing, sticker emoji, animation sticker. Mở trong CapCut: đủ cả 7 trên timeline, filter hiện "Newsprint 80", hiệu ứng và sticker hiển thị đúng trên khung hình.

## Tỉ lệ X / Y riêng (Uniform scale tắt)
- `capcut_add_video`, `capcut_add_text`, `capcut_add_sticker` và `capcut_update_segment` nhận thêm `scale_x` / `scale_y` để kéo giãn riêng chiều ngang hoặc chiều dọc. Có `scale_x` / `scale_y` thì server tắt Uniform scale, giống CapCut: `uniform_scale = {on: false, value: 1.0}`, còn `clip.scale` lưu X, Y riêng. Chỉ truyền `scale` thì vẫn là tỉ lệ đều (Uniform scale bật).
- Với `capcut_update_segment`, phần không truyền giữ giá trị cũ. Ví dụ chỉ truyền `scale_y` thì X giữ nguyên.
- Keyframe: `capcut_add_keyframes` nhận thêm `scale_x` / `scale_y` (CapCut lưu là `KFTypeScaleX` / `KFTypeScaleY`) và tự tắt Uniform scale. Trên clip đã tắt Uniform scale, keyframe `scale` ghi cả X lẫn Y.
- Đã thử 19/11/2026: clip X 1.3 / Y 0.7 → CapCut hiện Scale width 130%, Scale height 70%, Uniform scale tắt. Clip có keyframe X 1 → 1.5, Y 1 → 0.6 → ở giữa clip hiện 124% / 80%. Chữ giãn ngang (X 1.5) hiển thị đúng. Clip ghi `scale` bình thường vẫn bật Uniform scale. Sau khi CapCut tự lưu, các giá trị giữ nguyên.

## Lưu ý
- Server từ chối ghi vào draft đang mở trong CapCut, vì CapCut sẽ ghi đè thay đổi khi lưu. Draft khác thì ghi được khi CapCut vẫn bật.
- 8 draft cũ bị CapCut mã hoá thì không đọc và không sửa được.
- Hiện mới làm với timeline chính. Chưa hỗ trợ: Custom removal, AI remove, Velocity effects, giọng đọc AI và các chức năng AI khác.
- Đã kiểm thử với CapCut 9.8.0 trên Mac: tạo project, thêm clip, ảnh chèn, nhạc, chữ tiếng Việt, rồi mở trong CapCut thấy hiển thị đúng. Đã thử cả xoá segment và khôi phục backup. Keyframe (zoom, xoay, trượt ảnh, chữ mờ dần, nhạc to dần) transition Cross Fade, hiệu ứng (Camera Shake, Blur 0.9) và animation chữ (Typewriter Fade vào, Fade Out ra) cũng đã thử, CapCut nhận đúng và hiển thị đúng. LUT (C1_AFANDREW và Vlog Warm Tone 17 tự import), sticker Arrow có keyframe, animation clip Fade In/Fold cũng đã thử trong CapCut. Chỉnh màu (Exposure, Saturation, Temp, Vignette) và animation sticker (Anticlockwise Washer / Bounce Out) đã thử, CapCut hiện đúng. HSL (Blue hue -30 / sat 60), Curves (luma chữ S) và filter Warm Country 60% đã thử, CapCut hiện đúng số và màu. Color wheel (Shadow B 0.08, Highlight R 0.06/G 0.02, intensity 80) và mask (Circle, Rectangle xoay 10° bo góc) đã thử trong CapCut. Mask Heart (lệch phải, xoay 15°) và Stars, cùng Color wheel Primary (Shadows B 0.05, Tint R 0.04, intensity 70) đã thử, CapCut hiện đúng. Lớp Adjustment (LUT C1_AFANDREW + exposure/saturation + mask Circle feather 30; lớp thứ hai có Curves) đã thử: CapCut hiện Adjust1/Adjust2 trên track adjust, đúng LUT, đúng mask, và hình được chỉnh màu trong khoảng của lớp. Mask Text ("VIETMAP", Gilmer Heavy), Pen (tam giác nửa trên) và Brush (hình tròn bên trái, từ ảnh PNG) đã thử, CapCut hiện đúng vị trí và hình dạng. Brush bám vật thể (chấm 1 điểm vào thiết bị Vietmap, clip 3 giây) đã thử: 76/76 khung bám đúng, CapCut hiện đúng từ đầu đến cuối clip. Filter có sẵn gắn thẳng vào clip (Warm Country 70, Golden Amber 50 kèm LUT) đã thử: CapCut hiện đúng tên, cường độ và nhãn "Filters" trên clip.
- Nếu CapCut cập nhật mà draft mới tạo bị lỗi, lấy lại mẫu trong `templates/` từ một draft do bản CapCut mới tạo ra.

> **Bóng nhoè của Shapes (đã sửa 21/11/2026):** bảng Shadow của Shapes trong CapCut 9.8 chỉ có Color / Distance / Angle / Opacity, **không có Blur**, và mọi hình CapCut tạo lưu `shadow_ambiguity = 0`. Bản cũ của tool ghi `blur` vào `shadow_ambiguity` → CapCut tự thoát (tái hiện: 4.0 → thoát sau ~5 s, preview "Cannot read the player timecode", không có crash report). Giờ tool luôn ghi 0, từ chối `shadow.blur` khác 0, và `capcut_update_shape` (lệnh bất kỳ) tự xoá blur cũ. Thử lại: 2 elip có bóng, mở trong CapCut 110 s không thoát. Distance nhập đúng số trên bảng Shadow (lưu nguyên). Đã quét toàn bộ draft: không draft nào còn bóng nhoè trên hình.

### Mask trên layer Effect độc lập

Dùng `capcut_add_effect` để đặt Blur hoặc hiệu ứng khác trên track Effect, rồi truyền `segment_id` trả về vào `capcut_set_clip_mask`. Ví dụ dùng Rectangle với width=0.3, height=0.2 để giới hạn vùng Blur. Mask lưu trong video_effects[].effect_mask. Đặt mask mới thay toàn bộ mask của layer; shape=None gỡ mask và giữ effect. Brush cần clip nguồn.

## Hiệu năng và kiểm tra lỗi (25/11/2026)

Đo trên Mac M4 (10 nhân), CapCut đang mở một project khác. Mọi thay đổi đều so kết quả với bản cũ: giống hệt.

| Việc | Trước | Sau | Cách làm |
|---|---|---|---|
| Một lệnh sửa trên draft lớn (2,6 MB, vd. `capcut_add_text`) | ~800 ms | ~57 ms | Lint `capcut_validate` nhanh 7–8 lần (nhớ kết quả regex theo tên trường / đường dẫn, nạp allow-list một lần); lint "trước khi sửa" dùng lại kết quả của lần sửa trước khi file không đổi; chỉ hỏi `pgrep` một lần mỗi lệnh; chỉ chạy `lsof` khi draft có file `.locked`; `_caller_tool` không dùng `inspect.stack()` nữa |
| Một lệnh sửa trên draft vừa (650 KB) | ~500 ms | ~17 ms | như trên |
| Dựng hồ sơ validate (`refresh_profile=true`, 516 draft) | 17,5 s | 1,2 s | Chạy song song trên mọi nhân (`capcut_pool.py`) |
| Danh sách tài nguyên online (`capcut_search_resources`, `capcut_list_bubbles`; tự dựng lại mỗi khi CapCut cập nhật cache) | ~4 s mỗi lần | ~0,5 s khi db không đổi; 2–3,7 s khi đổi | Sao chép db bằng APFS clone (`cp -c`), đọc song song, nhớ kết quả từng `rp.db` ở `cache/rp_index/`, giữ index đã đọc trong bộ nhớ |
| Phụ đề tự động 8 clip (`capcut_auto_captions`) | 29,4 s | 7,4 s; lần sau 4,6 s | Một tiến trình Whisper chạy sẵn (`capcut_whisper.py`, giữ model, tự tắt sau 10 phút rảnh để trả RAM/GPU), cắt audio các clip song song |
| Chép lời thư mục (`capcut_transcribe_folder`, tìm take) | 6,7 s (4 file) | 5,2 s; lần sau 2,3 s | Cùng tiến trình Whisper; cắt audio file kế tiếp trong lúc Whisper chạy file hiện tại |
| `capcut_audio_fix` | 14,7 s | 8,3 s | Đo loudness các clip / stem song song (ffmpeg) |
| `capcut_audio_check` | 2,0 s | 1,6 s | như trên |

- Số worker: mặc định bằng số nhân; đặt biến môi trường `CAPCUT_MCP_WORKERS` để giới hạn. Bộ worker khởi động ở lần dùng đầu (mất khoảng 1 s) rồi giữ đến khi server tắt.
- Không đổi: các tool giao diện (`capcut_preview_frame`, `capcut_export`, `capcut_ui_*`) có khoảng chờ cố ý để CapCut vẽ lại, chưa chỉnh vì cần thử trực tiếp trong CapCut; quét draft khi làm mới catalog (khoảng 1 s, hiếm dùng); tracking SAM 2.1 (đã chạy GPU fp16).
- Kiểm tra lỗi: pyflakes / ruff không thấy lỗi thật (chỉ import thừa, đã xoá). Chạy thử 79 lệnh (tạo draft, clip, chữ, keyframe, transition, hiệu ứng + mask, animation, màu, HSL, curves, color wheel log / primary, mask + keyframe mask, chroma, crop, AI flags, adjustment, audio, voice effect, beat, tách tiếng, thư viện nhạc, shape, callout, tốc độ, tách clip, media bin, thay media, batch, relink, validate, audio check, xoá, khôi phục backup) trên draft trong thư mục tạm: 0 lỗi; gọi qua stdio như Claude: 112 tool, không lỗi.
- Lint từng báo nhầm 3 tính năng đã kiểm trong CapCut (vì chưa draft nào dùng): crop, optical flow (`SmartComplementFrame`), color wheel Primary. Đã thêm vào `templates/validate_allow.json`.

### Thao tác giao diện CapCut (25/11/2026)

Đo trên project 20 s (1080×1920, 30 fps); mỗi ảnh preview được so với khung gốc trích bằng ffmpeg (khớp ±1 khung, 0 ảnh sai trên 27 lần thử).

| Việc | Trước | Sau | Cách làm |
|---|---|---|---|
| `capcut_preview_frame` | ~4,6 s | ~2,8 s (lần đầu trên timeline ~3,9 s) | Nhớ thang thước timeline (khung / pixel) giữa các lần tua: tua là 1 click; thang sai (timeline đổi) thì tự đo lại; chờ timecode đổi thay vì chờ cố định; 1 lần đọc AX cho cả playhead và độ dài; chờ khung vẽ 0,5 → 0,25 s |
| `capcut_preview_grid` 6 khung | 28,3 s | 12,0 s | Như trên, và chỉ "zoom to fit" ở khung đầu |
| `capcut_export` (project đã mở) | ~27 s | ~15 s | Đọc giá trị đang chọn của hộp Export bằng OCR (macOS Vision, chế độ nhanh; CapCut không đưa giá trị ra accessibility), định dạng lấy từ đuôi file trong hộp; chỉ mở menu nào khác yêu cầu (kết quả trả về `unchanged_settings`); tên tạm 8 ký tự thay vì 13; dò xong render mỗi 0,5 s trong 30 s đầu |
| `capcut_open_project` (CapCut đang tắt) | 12,1 s | 9,9 s | Dò cửa sổ / màn hình chính mỗi 0,3 s thay vì 1 s + chờ 1,5 s; không đọc lại danh sách tile (mỗi lần đọc màn hình chính ~0,8 s với 500 project) |
| `capcut_quit` | 4,2 s | 3,2 s | Dò tiến trình mỗi 0,2 s |

- Export đã thử: thiết lập sẵn đúng (bỏ qua cả 5 menu) → 1080×1920 @ 30; đổi 720P + 25 fps → 720×1280 @ 25; đổi lại 1080P → đúng. Đều kiểm bằng ffprobe.
- OCR cần `pyobjc-framework-Vision` (đã thêm vào phụ thuộc của server.py, uv tự cài). Thiếu nó hoặc OCR đọc không ra thì tool chọn lại mọi menu như trước, không sai thiết lập.
- Không build lại `CapCutHelper.app` (giữ quyền Accessibility / Screen Recording). Mỗi lệnh gửi helper vẫn tốn ~0,1–0,4 s vì mở app mới mỗi lần; muốn nhanh hơn nữa phải đổi helper thành tiến trình chạy sẵn (cần build lại và cấp lại quyền).
- Chế độ OCR "accurate" của Vision lỗi trên máy này (Neural Engine, mất 32 s): luôn dùng chế độ nhanh.

### App trợ giúp chạy sẵn "CapCut MCP Helper" (25/11/2026)

- `CapCutHelper.app` bản 2 (bundle id `local.capcut-mcp.helper2`, tên hiển thị "CapCut MCP Helper", có icon riêng `helper/AppIcon.icns`, vẽ bằng `helper/make_icon.py`). Ngoài chế độ chạy một lần như cũ, app có chế độ `serve <socket> <idle_s>`: `capcut_ui` mở nó một lần qua `open -n -g -a` (để macOS tính quyền cho chính app), rồi gửi mỗi lệnh qua socket Unix `$TMPDIR/capcut-mcp-ui/helper.sock` (một dòng JSON vào, một dòng ra). App tự tắt sau 10 phút không có lệnh. Socket hỏng → tự khởi động lại; không khởi động được → chạy một lần như cũ.
- Mỗi lệnh: ~0,1–0,4 s → ~0,1 ms. Lệnh `activate` bỏ qua khi CapCut đã ở trước.
- Đo lại (project 20 s, CapCut 9.8): `capcut_preview_frame` 2,8 → 1,7 s (lúc đầu buổi 4,6 s); `capcut_preview_grid` 6 khung 12,0 → 6,8 s (ban đầu 28,3 s); `capcut_export` 15 → 10,8 s (ban đầu ~27 s); tua 6 mốc khác nhau đều đúng khung (so ảnh với khung gốc, ±1). Mở project / thoát CapCut không đổi (chủ yếu là thời gian CapCut tự khởi động / lưu).
- Quyền: app mới phải được cấp **Device Control and Data Access** (tên mới của Accessibility trên macOS này) và **Screen & System Audio Recording**. Bài học khi cấp lại: (1) đổi bundle id để không trùng bản ghi quyền của bản cũ; (2) nếu cấp rồi vẫn báo thiếu, xem nhật ký `/usr/bin/log show --last 2m --info --predicate 'process == "tccd"' | grep helper2` (dòng `ReqResult(Auth Right: ...)`); (3) sau `tccutil reset`, phải thoát hẳn System Settings rồi mở lại, không thì công tắc bật nằm trên dòng cũ đã xoá; (4) Screen Recording phải thêm bằng nút +.

### Thử trên project hoàn thiện (25/11/2026)

Bản sao của `H50EV_TikTok` (35,6 s, 22 track: LUT, adjustment, sticker, chữ, nhạc + SFX). Cùng một lượt: đọc, kiểm tra, 11 lệnh sửa, đo âm thanh, mở trong CapCut, lưới 6 khung, 2 preview, export 1080p, thoát.

| Bước | Mã đầu buổi | Mã mới |
|---|---|---|
| 11 lệnh sửa (thêm / dời chữ, fade, màu, tách clip) | 3,9 s | 0,35 s |
| `capcut_audio_check` | 4,7 s | 1,8 s |
| `capcut_open_project` (CapCut đang tắt) | 26,1 s | 12,5 s |
| `capcut_preview_grid` 6 khung | 30,1 s | 10,0 s |
| `capcut_preview_frame` | 4,2–5,1 s | 1,9–2,2 s |
| `capcut_export` 1080p | **lỗi** ("Export dialog has no 'bitrate' setting") | 21–23 s (CapCut render 17–18 s) |

- Lỗi export có từ trước, chỉ lộ ra trên project nặng: hộp Export điền dần trong 1–2 s, tool cũ chọn menu khi menu chưa có, và đọc đường dẫn sau 0,6 s cố định khi CapCut chưa cập nhật tên. Sửa: chờ đủ các menu + ô tên (tối đa 15 s), chờ đường dẫn có tên tạm (tối đa 8 s). Lỗi giữa chừng giờ đóng hộp Export chắc chắn (`close_export_dialog`: Cancel rồi Escape, kiểm tra đã đóng); `capcut_quit` cũng đóng hộp Export trước (hộp đang mở làm CapCut lờ lệnh Quit).
- Export 2 lần liên tiếp đều đúng (1080×1920, 25 fps, 35,6 s, đủ các lớp), cả 5 thiết lập được bỏ qua nhờ OCR.

## Sau project SpeedMap M2 (26/11/2026): cắt dồn timeline, chỗ vấp, chữ đa dạng, nhạc

### `capcut_ripple_cut`
Bỏ một hay nhiều khoảng thời gian trên **cả timeline** rồi dồn mọi thứ phía sau lên (Ripple Delete theo khoảng). `ranges=[[19.56, 21.28]]` (giây timeline trước khi cắt, bắt vào frame). Theo từng segment:
- nằm sau khoảng: dời lên; nằm trọn trong khoảng: xoá.
- clip video / giọng / SFX cắt ngang khoảng: cắt bỏ phần trong khoảng bằng Split (giữ màu, LUT, mask, khử ồn, chuẩn hoá âm lượng, voice effect, keyframe ở cả hai nửa), thêm fade audio `audio_fade_s` (mặc định 0,03 s) ở hai bên chỗ nối để không bị "tách".
- chữ, sticker, hiệu ứng, filter, adjustment, ảnh, nhạc nền (nhạc thư viện, hoặc audio phủ hơn 60 % video) chạy tiếp qua chỗ cắt: rút ngắn chứ không cắt nối, nên nhạc không bị giật. Thêm segment khác vào `keep_running`.
- transition mà hai clip không còn liền nhau thì bị gỡ (có báo). `dry_run=true` để xem trước.
Thử 26/11 trên SpeedMapM2_3buoc (bộ nhớ, không ghi): cắt 19–20 s cho VO và insert khớp src, chữ / nhạc / logo rút đúng 1 s, lint sạch.

### `capcut_transcript_words`
Từng chữ kèm mốc thời gian, trên timeline của draft (theo clip có tiếng, bỏ nhạc / SFX thư viện) hoặc trong một file nguồn. `text` đánh dấu chữ Whisper không chắc (`?`) và khoảng lặng ≥ 0,3 s (`| 0.45s |`). Thay cho việc gọi `capcut_takes.cached` bằng tay.

### `capcut_find_stumbles` (`capcut_stumbles.py`)
Tìm chỗ đọc vấp / đọc lại / lặp từ / tiếng đệm (ờ, ừm) trong giọng; trả lời câu đã nói, chữ bỏ đi và điểm cắt giữ lần đọc sau. Với draft có `ripple_ranges` đưa thẳng vào `capcut_ripple_cut`.
- Whisper cả file hay gộp câu đọc lại vào một âm tiết dài (C6654: "đơn" dài 1,54 s). Nên các chỗ nghi (âm tiết > 0,7 s, chữ không chắc p < 0,4, khoảng lặng > 0,8 s giữa câu) được nghe lại trong cửa sổ ngắn, lùi điểm đầu 1 / 2 / 3 s cho đến khi thấy lặp (`deep=true`).
- Điểm cắt: đầu = chỗ bắt đầu lần đọc đầu (giữ khoảng nghỉ tự nhiên trước đó), cuối = ngay trước lần đọc lại. Nền ồn (trong xe) không có lặng thật nên dùng mốc chữ của lần nghe lại.
- Thử trên C6654: ra [32,10; 33,81] so với cắt tay [32,12; 33,84]. Không thấy lặp thì ghi là `hesitation` (độ tin thấp) để kiểm lại bằng tai.

### `capcut_vary_text_animations`
Mỗi thẻ chữ một kiểu hiện khác nhau (bốc từ pool 16 kiểu đã soát không tràn mép, hai thẻ liền nhau không trùng, hết pool mới lặp), `overrides={"Mùa lễ hội": "Starlight"}`, `with_out=true` thêm kiểu ra, `seed` để dựng lại y hệt, `dry_run`. Kiểu chưa tải thì bỏ qua và báo. Thay cho script `text_anim_random.py`.

### `capcut_analyze_music` (`capcut_music.py`)
Đo nhạc ứng viên (tên thư viện, `query`, hoặc file): BPM, LUFS, độ dày (onset/s), độ sáng (Hz), năng lượng từng 4 s (dB dưới mức đầy), độ dài intro, có lời hát không (Whisper; bỏ qua câu "Thank you" Whisper tự bịa trên nhạc không lời) và `best_start_s` cho video dài `video_s` (vào beat, đủ năng lượng ngay giây đầu, không hết nhạc giữa chừng). Chọn theo ý nghĩa / chủ đề vẫn do Claude; tool cho số. Giải mã bằng ffmpeg (librosa không mở được mp3 cache của CapCut), chạy song song.

### Tìm tài nguyên
`capcut_search_resources(query="christmas, firework, confetti, snow")` nhận nhiều từ khoá, khớp tên (ưu tiên) hoặc danh mục, xếp theo độ khớp. Tài khoản có **Pro**: dùng hàng Pro bình thường, chọn theo độ phù hợp.

### Sửa kèm
- `add_effect` ghi `enable_mask=True` như CapCut (trước ghi False → lint báo).
- Audio luôn `last_nonzero_volume = 1.0` (trước ghi bằng volume → lint báo, phải vá tay).
- `split_segment` trả thêm `left_id` / `right_id`.

### Giữ CapCut ở trên khi tool giao diện chạy (27/11/2026)
Mọi click / phím của tool giao diện giờ kiểm tra CapCut có ở trên cùng không; nếu app khác (vd. Antigravity) giành focus và không kéo lại được trong 3 s thì tool dừng với lỗi "CapCut could not be brought to the front", không gửi phím sang app khác. Khi đang xuất / preview, đừng dùng app khác. `capcut_export` báo thêm `video.kbps` và `bitrate_warning`.

## Cập nhật sau loạt edit cuối T11 – đầu T12 (10/12/2026)

### Track, trạng thái ẩn/mute và soi chi tiết segment
- `capcut_create_track(draft, track_type, name="", above=None, below=None)`: tạo track mới (có thể đặt tên sẵn và chèn trên/dưới một track khác, tự đánh lại `render_index`). Lưu ý: CapCut tự bỏ track rỗng khi mở project, nên hãy thêm ít nhất 1 clip vào track mới trước khi mở CapCut (dùng chung trong `capcut_batch` rất tiện).
- `track_index="new"`: truyền `"new"` vào `capcut_add_video` / `add_audio` / `add_library_audio` / `add_text` / `add_text_template` / `add_sticker` / `add_shape` / `add_effect` / `add_filter` / `add_adjustment_layer` / `update_segment` để ép tạo track mới cùng loại; trên draft mới rỗng (0 track), `track_index=0` cũng tự tạo track 0 thay vì báo lỗi `0..-1`.
- `capcut_set_track_state(draft, track_index, muted=None, hidden=None)`: bật/tắt mute (`attribute` bit 1 cho video/audio) và ẩn/hiện (`attribute` bit 2 cho các track hình).
- `capcut_update_segment(..., visible=...)`: bật/tắt hiển thị từng segment (`visible`, tương ứng Disable clip trong CapCut). `capcut_list_tracks` báo thêm `muted`, `hidden`, `hidden_segments`; `capcut_list_segments` báo thêm `visible`, `track_muted`, `track_hidden`.
- `capcut_get_segment(draft, segment_id)`: xem đầy đủ một segment (timing, visibility, transform, crop, material, LUT/màu/HSL/curves/wheels/blend/hiệu ứng/animation/mask/fade, và từng điểm keyframe) mà không cần đọc thẳng `draft_info.json`.

### Sửa lỗi phát hiện khi edit thật
- `capcut_audio_check` / `capcut_audio_fix`: bỏ qua segment có `visible=false` và track audio có cờ ẩn (`attribute & 2`).
- `capcut_analyze_music` / `capcut_set_beats(auto=true)`: ghim `--python 3.11 --with librosa<1.0` để tránh segfault (`rc=139`) gặp trên Python 3.13 + `librosa 1.0.1`; khi 1 bài chạy thẳng không mở pool; nhiều bài giới hạn tối đa 3 worker và tự chạy tuần tự nếu pool gặp lỗi.
- `capcut_batch`: bỏ kiểm tra bằng `inspect.getsource()` (dễ báo lỗi giả khi file đổi hoặc tool gói batch như `capcut_vary_text_animations`), dùng `BATCH_TOOLS` tĩnh (71 tool); `deref` hiểu cả `$N.track_index` lẫn `$N.track`; `capcut_vary_text_animations` đọc `_BATCH["d"]` khi chạy trong batch.
- `capcut_ui.py`: thử đóng popup chắn (Escape) và retry khi `click_project_tile` / `export_open_project` / `quit_capcut` gặp modal CapCut 9.9, kèm tên các cửa sổ đang hiển thị trong thông báo lỗi (không đụng `CapCutHelper.app`).
- Backup tự xoay vòng trong `Draft.save()` (giữ 30 bản mới nhất mỗi draft, chỉnh bằng `CAPCUT_MCP_MAX_BACKUPS`; giữ 20 bản `root_meta_info`). Hồ sơ `capcut_validate` đã dựng lại theo CapCut 9.9 (532 draft).

### Nhiều timeline trong cùng project (`capcut_timelines.py`, 10/12/2026)
- CapCut lưu nhiều timeline trong một project tại `Timelines/project.json` (`main_timeline_id` + mảng `timelines[]`), từng timeline ở `Timelines/<timeline_id>/draft_info.json`, còn `<project>/draft_info.json` ở ngoài là bản sao khớp byte của timeline đang mở (`main_timeline_id`), kèm `timeline_layout.json` (thứ tự tab) và `draft_biz_config.json`.
- `capcut_list_timelines(draft)`: liệt kê mọi timeline trong project (tên, id, `is_main`, thời lượng, fps, kích thước, số track/segment). `capcut_get_draft` cũng trả thêm `active_timeline` (và `timelines` khi project có >1 timeline).
- `capcut_create_timeline(draft, name="", width=None, height=None, fps=None, copy_from=None, switch=True)`: tạo tab timeline mới (rỗng hoặc nhân bản từ `copy_from`), tuỳ chọn đổi khổ/fps, mặc định đặt làm timeline đang active (`switch=true`) để mọi lệnh edit kế tiếp ghi thẳng vào nó.
- `capcut_switch_timeline(draft, timeline)`: đồng bộ timeline hiện tại về `Timelines/<old_id>/draft_info.json` rồi nạp timeline đích lên `<project>/draft_info.json` và cập nhật `main_timeline_id`.
- `capcut_rename_timeline(draft, timeline, new_name)`: đổi tên tab trong `Timelines/project.json` và `timeline_layout.json`.
- `capcut_delete_timeline(draft, timeline)`: backup trước khi xoá một tab timeline (từ chối xoá nếu chỉ còn 1 timeline; nếu xoá tab đang active thì tự chuyển sang tab đầu còn lại).
- **Đã kiểm thử trong CapCut 9.9 (10/12/2026):** tạo `zz_multitimeline_test` với 3 timeline (`Timeline 01`, `Version 2` active, `Copy of TL1`), mở trong CapCut 9.9 qua `capcut_open_and_watch` (32,3 s, ổn định) và chụp màn hình: thanh tab hiện đủ 3 tab, player `Player-Version 2` hiển thị đúng `"Version 2 Content"`. Sau khi đóng CapCut giữ nguyên cả 3 timeline; đã kiểm thử `switch`, `rename`, `delete` và xoá bản test.

---

### Tự động link source thiếu & tắt popup 'Link media' (10/12/2026)

Khi mở project cũ có file source đã bị di chuyển hoặc xoá, CapCut 9.9 hiện modal `AXWindow` `'Link media'` chặn UI. Bộ tool mới xử lý tự động cả 2 tình huống:

- **`capcut_list_media(draft, only_missing=...)`:** phân giải cả đường dẫn `##_draftpath_placeholder_..._##` để báo chính xác file thiếu.
- **`capcut_relink_media(draft, search_dirs=None, auto=True, dry_run=False)`:** chạy được với 0 tham số phụ (`auto=True` mặc định), tự tìm qua 4 tầng: (1) `search_dirs` nếu truyền, (2) đổi prefix home/volume, (3) quét lân cận & thư mục cha, (4) Spotlight `mdfind`; xếp hạng ứng viên và đối chiếu tối đa 8 file theo loại media, thời lượng (±0,25 s) và kích thước ảnh trước khi ghi vào draft.
- **`capcut_open_project` / `capcut_export`:** bật mặc định `auto_relink=True` (tự relink trước khi mở/export) và `dismiss_popups=True` (tự tắt popup `'Link media'` / `'Version update'` sau khi mở). `capcut_preview_frame`, `capcut_preview_grid`, `capcut_open_and_watch` bật `dismiss_popups=True` (với `auto_relink=False`).
- **`capcut_dismiss_popups(max_rounds=4, allow_export=False, click_button=None, dry_run=False)`:** phát hiện mọi hộp thoại modal đang chắn trên CapCut (`AXWindow` phụ kể cả không có tiêu đề hoặc tiêu đề `"CapCut"`, `AXSheet`, `AXDialog`, bỏ qua cửa sổ `Export-...` trừ khi `allow_export=true` và tự lọc overlay rỗng nhỏ như badge góc `183×88`). Hỗ trợ `dry_run=true` để đọc tiêu đề/nội dung/danh sách nút trước; xử lý nhiều tầng qua nút đóng rõ nghĩa như `Cancel`, `Close`, `Not now` hoặc `Later`. Chỉ dùng Escape cho hộp thoại đã nhận diện có hành vi đóng được hỗ trợ. Sau mỗi thao tác, MCP đọc lại danh sách popup. Dùng `click_button="..."` khi đã xác định đúng tên nút duy nhất.
- **Tự phục hồi khi kẹt UI:** `launch_capcut`, `click_project_tile`, `_open_in_editor` (dọn popup trước khi tìm tile), `seek` (tự xử lý khi mất `maintimelineroot` / `progress()` hoặc playhead bị đứng), `export_open_project`, `capcut_ui_scroll` (`dismiss_popups=True`), `quit_capcut`, `capcut_open_and_watch`, và `capcut_ui_status` (trả thêm `popups` nếu có) đều tự kiểm tra/gỡ popup chắn hoặc báo rõ nội dung hộp thoại trong lỗi.
- **Đã kiểm thử (10/12/2026):**
  - 6 unit test offline (`PopupGuardTests`): kiểm tra hộp thoại không tiêu đề/tiêu đề `"CapCut"`, bỏ qua `Export-*` khi `allow_export=False`, bỏ qua overlay góc `183×88`, hộp thoại `[Cancel] [Delete]` chỉ bấm `Cancel`, hộp thoại chỉ có `[Upgrade Now]` không tự bấm và trả về `still_open`, popup bỏ qua `Escape` được đóng qua nút `Not Now`, popup kẹt hẳn trả `count=0` + `still_open`, và `click_button="Continue"`.
  - CapCut 9.9 (`zz_missing_link_test` & `zz_popup_guard_test`): mở thiếu source với `dismiss_popups=False` → `capcut_dismiss_popups(dry_run=True)` và `capcut_ui_status()` đọc đúng modal `'Link media'`; sau đó `capcut_preview_frame(dismiss_popups=True)` tự gỡ modal, trả khung `0` chính xác, `inspect_popups()` về `[]`, và `capcut_quit()` thoát sạch.

## Xuất phụ đề / stem âm thanh, ducking, chọn timeline (11/12/2026)
- `capcut_export_subtitles(draft, output_path=None, format="srt"|"vtt"|"txt", track_index=None, only_captions=False, include_hidden=False, timeline=None)`: chữ trên timeline → file phụ đề (thời gian theo timeline đã cắt). Ví dụ up phụ đề YouTube: `format="srt", only_captions=true`.
- `capcut_export_audio(draft, output_path, stem="voice"|"music"|"sfx"|"other"|"mix"|"all", format=None (theo đuôi file, mặc định wav), sample_rate=48000, kinds=None, timeline=None, overwrite=False)`: stem lời thoại để lọc âm ngoài rồi đưa lại; `all` + thư mục → `voice.wav`, `music.wav`, `mix.wav`…
- `capcut_audio_fix(..., duck_music=False, duck_db=10, duck_fade_s=0.35, duck_hold_s=0.7, duck_overwrite=False)`: ducking chỉ chạy khi bật `duck_music`. Clip nhạc đã có keyframe volume không bị đụng trừ khi `duck_overwrite=true`.
- `timeline="Tên tab"` cho open / export / preview / xuất phụ đề / stem; `capcut_relink_media(all_timelines=True)` sửa cả tab phụ.
- Kết quả thử: xem HANDOFF.md mục "Xuất phụ đề / stem, ducking, timeline đích (11/12/2026)".

## Vùng In / Out (xuất một đoạn) (11/12/2026)
- Mark bằng phím I / O trong CapCut, hoặc `capcut_set_export_range(draft, start_s, end_s)`; `clear=true` để bỏ. Gọi không tham số để xem vùng hiện tại.
- `capcut_export` tôn trọng vùng đang mark (báo `export_range` + `note`); `export_range="full"` xuất cả timeline, `export_range=[a, b]` mark rồi xuất đoạn đó.
- `capcut_export_check` / `capcut_export_parts` tính theo vùng. Chi tiết và kết quả thử: HANDOFF.md mục "Vùng In / Out".

## Mask chuyển động, xuất đoạn theo tab, tìm source
- `capcut_blur_region(..., effect_layer=true, track=true, follow_scale=true)` tạo layer Blur độc lập và keyframe vị trí, kích thước mask theo vật thể. Vùng chọn là pixel canvas tại đầu đoạn. Có thể chỉnh tay bằng `capcut_add_mask_keyframes` trên segment Effect có một mask.
- `capcut_export(..., timeline="Version 2", export_range=[5,12])` xuất vùng trên timeline đích. Khi cần đổi vùng, dùng bản sao tạm để bảo toàn dấu In/Out và tab gốc. Khi CapCut đang mở, việc tạo bản sao cần switch=true để cho phép đóng app.
- `capcut_find_source(query="source/Ford/")` tìm theo một phần đường dẫn hoặc tên file trên các timeline và kho Media. Kết quả phân trang, có timecode và segment_id. bin_only là file chỉ trong kho. bin_unverified là file trong kho khi có timeline không đọc được.

Khi timeline hoặc kho Media không đọc được, `capcut_find_source` tìm thêm trong các file phụ đọc được của CapCut. `match_type="path"` có đường dẫn lưu trong dữ liệu. `match_type="filename_only"` chỉ có tên file và chỉ xuất hiện với truy vấn không chứa dấu phân cách thư mục. Kết quả `usage="sidecar"` có trường `evidence` ghi file phụ chứa thông tin. Các mục này chưa xác nhận vị trí clip trên timeline hiện tại. `skipped_count` vẫn đếm những file timeline hoặc kho Media không đọc được.

## Marker, kiểm tra file render và so sánh timeline

- `capcut_list_markers(draft, timeline)` đọc marker theo tab. `capcut_edit_marker(draft, action="add", time_s=23, title="Che biển số", timeline="V2")` tạo marker CapCut. Dùng `action="update"` hoặc `"delete"` cùng `marker_id` để sửa hoặc xoá. Thời gian làm tròn theo khung hình. Khi sửa tab phụ, đường dẫn bản sao lưu nằm ở `timeline_backup`.
- `capcut_check_render(path, width=1080, height=1920, fps=30, duration_s=30)` giải mã file xuất và báo đoạn đen, đoạn âm lượng dưới -50 dB, mức đỉnh mẫu gần 0 dBFS và thông số lệch kỳ vọng. Mặc định báo từ 0,5 giây hình đen và 1 giây im tiếng. Có thể chỉnh `black_s` và `silence_s`.
- `capcut_review_edits(draft)`: gọi đầu tiên khi được nhờ kiểm tra lại sau khi có người chỉnh tay trong CapCut. So với bản MCP ghi trước đó và liệt kê khoảng đen, chuyển cảnh mất, SFX còn sót hoặc lệch, lớp Adjust / hiệu ứng thừa, đuôi đen do clip ẩn. Chỉ đọc. `transition_lost` có `why="cut_still_there"` có thể do người dùng cố ý bỏ: hỏi trước khi gắn lại. `before="<tên backup>"` để so với bản khác.
- Dời nhiều clip liền nhau: gửi trong một `capcut_batch` để giữ chuyển cảnh.
- `capcut_export_parts` bị ngắt giữa chừng: gọi lại đúng tham số cũ, các phần đã xong được dùng lại.
- `capcut_compare_timelines(draft, before="V1", after="V2")` liệt kê đoạn thêm, xoá và sửa theo thời gian. Ghép theo ID trước, sau đó theo đường dẫn media hoặc nội dung chữ nếu chỉ xuất hiện một lần ở mỗi phía. Các đoạn có nhiều ứng viên ghép sẽ hiện là thêm hoặc xoá. Hỗ trợ phân trang qua `offset` và `limit`.

### Duyệt theo marker và QC tự động sau xuất

- `capcut_ripple_cut` dời marker ở sau mỗi đoạn cắt và trả `markers.moved` cùng `markers.removed`. Marker nằm trong vùng cắt được bỏ khỏi timeline và giữ tên, ID, thời gian cũ trong kết quả. Vùng cắt tính từ đầu đến sát điểm cuối, nên marker đúng điểm cuối sẽ dời về điểm nối.
- `capcut_review_grid(draft, timeline="V2", compare_from="V1")` chụp ảnh tab V2 tại marker và các mốc thay đổi so với V1. Bỏ `compare_from` để chỉ duyệt marker. Các ghi chú cùng khung được gộp. Dùng `offset` và `limit` để duyệt tối đa 24 mốc mỗi ảnh.
- `capcut_export(..., qc=true)` kiểm tra file dựa trên thời lượng tab hoặc vùng In/Out đã xuất. `capcut_export_parts(..., qc=true)` kiểm tra MP4/MOV sau khi nối. Cả hai trả kết quả ở `qc`. So độ phân giải kỳ vọng tự động cho canvas 16:9 và 9:16. Với các tỷ lệ khác, kết quả báo kích thước thực tế.

### Gom source về một thư mục

Gọi `capcut_collect_source(draft, root_folder="/Volumes/Media/Ten du an/source", dry_run=true)` để xem danh sách sao chép. Bỏ `dry_run` sau khi đóng project trong CapCut. Tool sao chép source video, ảnh và âm thanh từ các thư mục bên ngoài, sau đó cập nhật các tab timeline và kho Media sang bản trong root. Hai file trùng tên nhưng khác dữ liệu được giữ bằng tên riêng. Chạy lại sau khi kéo thêm source vào CapCut. Dữ liệu timeline và kho Media trước khi sửa được lưu ở đường dẫn `backup` trong kết quả. Nếu file gốc đã mất, relink trước hoặc truyền `allow_missing=true` để gom những file còn đọc được.

### Nhớ thư mục source và chuyển project giữa máy

- `capcut_set_source_root(draft, root_folder="/Volumes/Media/Ten du an/source", auto_collect=true)` lưu thư mục riêng cho draft. Sau đó `capcut_collect_source(draft)` dùng thư mục đã lưu. Bỏ `root_folder` trong lệnh cài đặt để xem cấu hình hoặc dùng `clear=true` để xoá.
- `capcut_export` và `capcut_export_parts` trả `source_preflight` khi project có thư mục source. Kết quả liệt kê file ngoài thư mục và file bị thiếu. Khi đã bật `auto_collect`, CapCut đã đóng project đích và đủ source, bước này gom file trước khi render. Nếu draft đích đang mở thì chỉ báo. `dry_run=true` chỉ xem kế hoạch. Với `capcut_export`, có thể bỏ bước này bằng `check_sources=false`.
- `capcut_package_project(draft, destination="/Volumes/Media/BanGiao/Ten du an")` đóng gói draft đã đóng, các tab và bản sao source. Chuyển cả thư mục bàn giao sang máy nhận, rồi gọi `capcut_import_package(package="/Volumes/Media/BanGiao/Ten du an", name="Ten du an - nhan")` khi CapCut đã thoát. Lệnh nhập tạo project mới và cập nhật đường dẫn media theo máy nhận. Gói có danh sách source và tài nguyên ngoài cần kiểm tra, chẳng hạn font hoặc hiệu ứng trong cache. Dùng `allow_missing=true` khi chủ đích thao tác với gói thiếu source.

### Tăng tốc tracking và tìm source

- Tracking Blur, sticker, callout và Brush dùng chung một tiến trình SAM 2.1 trong mỗi phiên MCP. Model nạp ở lần đầu. Tiến trình tự thoát sau 5 phút không có việc và được khởi động lại khi cần.
- `capcut_find_source` lập chỉ mục trong bộ nhớ ở truy vấn đầu của mỗi phiên. Các truy vấn sau kiểm tra thay đổi file draft, kho Media và dữ liệu phụ, rồi đọc lại các project thay đổi.
- Đo trên máy dựng, clip tracking 1 giây ở 5 fps, 6 khung, Apple MPS. Hai lượt sau của bản cũ mất 5,82 và 5,04 giây. Hai lượt sau với model giữ sẵn mất 2,96 và 2,82 giây. Bounding box và file mask giống nhau. Kho source 545 project. Bản cũ mất 1,61–2,04 giây trên bốn truy vấn. Bản mới lập chỉ mục trong 2,11 giây. Truy vấn tiếp theo mất khoảng 0,01 giây.

### Đo thời gian chạy

Kết quả preview, gom source, tracking và export có `timings`, đơn vị giây. Preview tách mở project, tua, chờ khung, chụp và xử lý ảnh. Gom source tách lập kế hoạch, sao chép/đối chiếu và cập nhật link. Export tách chuẩn bị, mở project, thao tác hộp thoại và render, chuyển file, probe và QC (nếu bật). Khi xuất chia phần, mỗi phần có số đo riêng và kết quả chung có thời gian nối. Tổng thời gian tool bắt đầu sau khi lấy được khoá giao diện.

Tracking sticker, callout và Blur dùng bounding box trong bộ nhớ. Brush vẫn ghi mask cần thiết cho CapCut. Trường `timings.sam` tách đọc hình, chuẩn bị model, inference, tính bounding box và thời gian ghi mask. `mask_write_s` nằm trong `boxes_and_output_s`.

`capcut_open_project` trả `timings` cho các bước xác định/chuyển tab, kiểm tra source, đợi Home, tìm ô project, vào editor và xác nhận đúng draft. Số đo ngày 12/12/2026 trên `H50_Tinhnang`, với CapCut đã thoát trước mỗi lượt và bật kiểm tra popup mặc định. Hai lượt bản cũ mở thẳng từ Home mất 9,29 và 10,79 giây. Ba lượt bản tối ưu mất 8,48, 9,00 và 7,49 giây. Số lần dò popup giảm từ 12–13 xuống 3. Lượt cũ mất 17,51 giây vì phải khởi động lại để đưa ô project ra Home được ghi riêng.

### Dung lượng cache
`capcut_cache_report(limit=12)` đo dung lượng đĩa của cache CapCut, cache MCP và ảnh preview tạm. Báo cáo liệt kê các nhóm lớn nhất và không dọn file. Chỉ mục thư viện tài nguyên MCP trong `cache/rp_index` dùng JSON gzip. Khi gặp chỉ mục JSON cũ còn hợp lệ, MCP chuyển sang gzip sau khi kiểm tra dữ liệu giải nén khớp bản cũ. Chỉ mục thiếu hoặc lỗi được dựng lại từ cơ sở dữ liệu CapCut.

MCP bảo trì cache khi khởi động và mỗi giờ trong phiên. Chỉ mục tài nguyên dùng giới hạn 64 MiB, transcript 128 MiB và ảnh preview tạm 256 MiB. Ảnh preview thuộc phạm vi bảo trì hết hạn sau 30 ngày. Khi vượt giới hạn, MCP ưu tiên bỏ file cũ nhất và giữ file mới hơn 24 giờ. Vì vậy các giới hạn có thể tạm thời bị vượt khi vừa tạo nhiều dữ liệu. Xem lượt gần nhất ở `capcut_cache_report().maintenance` và đặt `CAPCUT_MCP_CACHE_AUTO=0` để tắt tự động. Cache của ứng dụng CapCut được đo riêng.

MCP cũng bảo trì cache của ứng dụng CapCut khi kết nối và kiểm tra lại mỗi giờ. Mỗi ngày chạy tối đa một lượt, chỉ khi CapCut đã thoát. Phạm vi gồm thư mục thumbnail timeline `frameThumbnail` và file waveform đúng định dạng trong `audioWave`, với tuổi tối thiểu 30 ngày. MCP giữ mục có mã xuất hiện trong dữ liệu draft đọc được. Các nhóm effect, nhạc, ảnh tài nguyên, prerender, source và draft nằm ngoài phạm vi. CapCut đã tái tạo hai loại cache này trong phép thử mở lại project. Xem lần chạy gần nhất ở `capcut_cache_report().app_maintenance`. Đặt `CAPCUT_APP_CACHE_AUTO=0` để tắt riêng bảo trì cache ứng dụng.

### Khi một popup chặn công việc

Lỗi `CAPCUT_POPUP_BLOCKED` trả `stage`, tiêu đề, nội dung và các nút CapCut đưa ra qua Accessibility. Dùng `capcut_dismiss_popups(dry_run=true)` để đọc lại. Nếu không có nút đóng rõ nghĩa, xử lý hộp thoại trong CapCut rồi gọi lại thao tác. Khi popup xuất hiện lúc đang render, kiểm tra lần xuất hiện tại sau khi đóng popup. Nếu export dùng project tạm, lỗi trả tên project đó ở `temporary_project`.

## Tự kiểm sau khi CapCut cập nhật: `capcut_ui_selfcheck` (14/12/2026)

`capcut_ui_selfcheck(popup_check=True)` chạy thật các tool điều khiển CapCut trên project tạm `zz_mcp_selfcheck` (clip test 3 s + chữ "Self-check"):
- kiểm quyền CapCutHelper;
- thoát CapCut, mở project;
- thấy nút Export và timeline;
- tua 3 điểm và đọc đúng timecode;
- xuất 1080P mp4 đúng 3 s;
- với `popup_check`, mở `zz_mcp_selfcheck_popup` có file nguồn thiếu: phải báo `CAPCUT_POPUP_BLOCKED` khi `dismiss_popups=false`, rồi tự đóng được "Link media".

Kết quả `{ok, capcut_version, checks: [{check, ok, detail, seconds}], failed, next_action}`. Khoảng 37–40 s; CapCut được thoát, hai project tạm vào Thùng rác, file tạm ở `cache/selfcheck/`. Từ chối khi đang mở project không phải `zz_*`.
- **Lưu ý:** bước export chọn 1080P / mp4 / H.264 nên hộp Export của CapCut sẽ nhớ các lựa chọn này.
- **Cảnh báo bản lạ:** `capcut_ui_status` trả `capcut_version` và `version_warning` khi bản chưa có trong `TESTED_CAPCUT` (`capcut_ui.py`).

## Bổ sung 15/12/2026 (`capcut_freeze_frame`, crop tỉ lệ/xoay, font online, tìm theo media, batch & export_range theo tab)

- **`capcut_freeze_frame(draft, at_s, duration_s=3.0, segment_id=None, mode="insert"|"overlay", track_index=None)`:** đóng băng 1 khung hình tại `at_s` thành PNG chuẩn `Freeze` của CapCut (giữ nguyên crop/scale/transform). `mode="insert"` tự cắt clip, đẩy phần sau trên track sang phải rồi chèn khung đứng hình; `mode="overlay"` đặt lên track video phía trên.
- **`capcut_set_clip_crop` nâng cấp:** giữ nguyên `left/top/right/bottom`, thêm `aspect_ratio` (`"16:9"`, `"9:16"`, `"1:1"`, `"4:3"`, `"3:4"`, `"4:5"`, `"original"`, `"W:H"`), `center_x`, `center_y`, `zoom` và `rotation_deg` (tự thu khung nội tiếp khi xoay). Keyframe đổi khung dùng `capcut_set_clip_mask(shape="rectangle")` + `capcut_add_mask_keyframes`.
- **Font online (`kind="font"`):** `capcut_search_resources(kind="font", ...)` và `capcut_download_resources(..., kind="font")` tìm & tải font từ cache CapCut vào `templates/fonts.json`; `capcut_add_text(..., font="...")` tự nhận tên/ID font đã tải.
- **`capcut_list_drafts(media_query="...")`:** tìm nhanh project có chứa đường dẫn source trùng khớp (trả kèm `matched_media`).
- **`capcut_set_export_range(..., timeline=...)` & `capcut_export_check(..., timeline=...)`:** đặt/xoá vùng In/Out và kiểm tra trước khi xuất trên từng tab timeline bất kỳ.
- **`capcut_batch` & ổn định:** thêm `capcut_callout`, `capcut_edit_marker`, `capcut_freeze_frame` vào `BATCH_TOOLS`; `capcut_export_check` bỏ qua an toàn nếu bị hạn chế quyền chạy `ps`. Đã kiểm thử toàn bộ qua `tests/smoke_test.py` (151 tool) và mở kiểm tra trực tiếp trên CapCut `9.9.7-beta1` (`zz_polish_test`, đã xoá).

## Cập nhật MCP giữa phiên: supervisor và `capcut_mcp_update` (16/12/2026)

- **Tự động:** MCP chạy sau `capcut_supervisor.py`. Lúc khởi động và mỗi ngày một lần (`CAPCUT_MCP_UPDATE_HOURS`), nó kéo bản mới từ GitHub. Khi code đổi, nó chờ lúc không có lệnh nào chạy rồi khởi động lại server; danh sách tool được nạp lại trong cùng phiên.
- **`capcut_mcp_update(check=True)`:** kiểm tra và kéo bản mới ngay. Kết quả `state` là `updated` / `up_to_date` / `skipped` (kèm lý do) / `offline`. Có `supervised: true` khi chạy sau supervisor; khi đó server khởi động lại vài giây sau khi tool trả kết quả.
- **`check=false`:** chỉ đọc trạng thái: `running_commit`, `restarted {at, why, count}`, `next_check`.
- **Lưu ý:** server khởi động lại thì mất bộ nhớ đệm trong RAM (chỉ mục tài nguyên được dựng lại khi cần). Khoá giao diện CapCut nằm trong file nên không bị ảnh hưởng.

## Clip quay dọc và keyframe scale (22/12/2026)

- `capcut_set_clip_crop` tính `aspect_ratio`, `left/top/right/bottom`, `center_x/y` theo khung hình **như khi xem**, kể cả clip lưu ngang kèm cờ xoay 90 độ. Không cần tự tính 4 cạnh cho clip dọc nữa.
- Keyframe `scale` dùng được trên clip có scale bất kỳ. Draft cũ do MCP dựng trước ngày này mà bị bẹp: gọi lại `capcut_add_keyframes` với keyframe `scale` trên clip đó.

## Easing, J-cut, từ điển phụ đề, kiểm tra hook (28/12/2026)

### Easing của `capcut_add_keyframes` và `capcut_add_mask_keyframes`

| Kiểu | Chuyển động | Dùng khi |
|---|---|---|
| `linear` | Đều | Trôi chậm |
| `ease` | Chậm hai đầu | Zoom, di chuyển trong khung |
| `ease_out` | Nhanh đầu, chậm cuối | Vật vào khung |
| `ease_in` | Chậm đầu, nhanh cuối | Vật ra khung |
| `pop` | Quá đích 6% rồi về | Khung, icon, chữ bật ra (0,5–1 s) |
| `bounce` | Quá đích 10%, lùi 4%, rồi dừng | Nảy rõ hơn |

- Đặt chung cho cả lệnh, hoặc riêng từng keyframe bằng khoá `easing` (áp cho đoạn đi **đến** keyframe đó): `[{"time_s": 0, "x": -2}, {"time_s": 1, "x": 0, "easing": "ease_out"}, {"time_s": 3, "x": 0}, {"time_s": 4, "x": 2, "easing": "ease_in"}]`.
- `pop` / `bounce` tự thêm keyframe ở giữa, cần ít nhất 0,2 s giữa hai keyframe. Độ mờ, âm lượng và feather không vượt đích được nên chạy theo `ease_out`.
- Thêm keyframe về sau: đoạn `ease_out` / `ease_in` (và đường cong vẽ tay trong CapCut) mà lệnh không đụng tới được giữ nguyên.
- `capcut_split_segment` tính điểm cắt theo đường thẳng: cắt clip trước rồi mới đặt easing.
- Đã thử trong CapCut Windows 10.0.0 (`zz_dot1`, đã xoá): xuất 720p rồi đo vị trí từng khung, cả 6 kiểu lệch tối đa 0,2% quãng đường so với đường cong thiết kế. Keyframe mask dùng chung hàm nhưng chưa đo riêng.

### `capcut_j_cut(draft, segment_ids, frames=2)`
- `segment_ids` là các clip **sau** điểm cắt. Tiếng được tách ra (nếu chưa) và vào sớm `frames` khung; hình đứng yên. Hai giọng chồng nhau thì nằm ở hai track giọng.
- Bỏ qua và báo lý do trong `skipped`: file không còn đủ khung phía trước, clip tắt tiếng, có curve tốc độ, đã J-cut rồi.
- Phần tiếng lấy thêm là phần nằm ngay trước điểm vào của clip trong file nguồn. Với nhiều khung, kiểm tra xem có dính đuôi câu đã cắt bỏ không.
- Đã thử trong CapCut Windows 10.0.0: hình đổi ở khung 45, tiếng clip sau bắt đầu đúng khung 43.

### Từ điển phụ đề: tham số `glossary`
- Có ở `capcut_auto_captions`, `capcut_import_subtitles`, `capcut_transcribe_folder`, `capcut_transcript_words`. Dạng `{"nghe thành": "đúng"}`, vd. `{"cấp kết": "CapCut", "lút": "LUT"}`.
- Khớp nguyên từ, không phân biệt hoa thường, **phân biệt dấu** ("lút" không khớp "lụt"). Giữ dấu câu và thời gian từng từ, nên karaoke vẫn đúng giọng. Sửa trước khi chia dòng dài.
- Kết quả có `glossary.replaced` (từ, số lần) và `glossary.not_heard`. Bản bóc lời lưu trong cache vẫn là bản gốc.

### `capcut_hook_check(draft, until_s=5, repeat_s=5)` (`capcut_hook.py`)
- Chỉ đọc. Liệt kê thay đổi trong từng giây đầu và báo: `nothing_changes`, `text_only`, `silent_start`, `no_effect_sound` (không có SFX nào bắt đầu trong 2 s đầu), `effect_repeated` (cùng một SFX lặp lại trong `repeat_s`; chuỗi click cách nhau dưới 0,3 s tính là một).
- Chỉ nhìn thao tác dựng, không thấy chuyển động trong cảnh quay. Giây bị báo mà cảnh quay tự chuyển động mạnh thì có thể vẫn ổn: xem bằng `capcut_preview_grid`.

### `capcut_insert_broll`: nhiều tiếng whoosh
- `woosh` nhận cả danh sách, dùng xoay vòng theo từng cú cắt: `["Woosh", {"name": "Swish", "before_s": 0.15}]`. `before_s` là khoảng tiếng bắt đầu trước cú cắt (mặc định 0,24 s, hợp với "Woosh"); đỉnh tiếng nên rơi đúng cú cắt.
- Mới kiểm bằng test tự động; chưa nghe trong CapCut.

## Thẻ chữ nhấn từ khoá và vệt sáng trên sản phẩm (28/12/2026)

### `capcut_keyword_card(draft, text, highlight, style="bar", phrase=..., ...)` (`capcut_keycard.py`)
- `style="bar"`: thanh màu quét ra sau từ nhấn, chữ đổi sang màu sáng, thẻ trượt trái rồi mờ đi. `style="roll"`: chữ số cuộn rồi dừng ở giá trị, thẻ mờ đi (từ nhấn phải có chữ số).
- Khớp theo lời: `phrase="4 triệu 490 nghìn"` là câu MC nói (khác chữ trên thẻ cũng được). Hoặc `hit_s`, hoặc chỉ `start_s`.
- Ví dụ: `text="Chỉ 4.490.000đ", highlight="4.490.000đ", phrase="4 triệu 490 nghìn"`; hai dòng: `text="6 đèn hồng ngoại\ntự động bật", highlight="6 đèn"`.
- Mặc định theo kiểu Vietmap đã duyệt: chữ navy `#0550A9`, nền trắng bo góc, cỡ 19, y −0,46. Khung ngang: dùng cỡ khoảng 9–11 (CapCut vẽ cùng cỡ chữ to hơn 1,78 lần). Quá rộng thì tự thu cỡ và báo trong `notes`.
- Sửa nội dung: xoá các đoạn trong `segments` rồi gọi lại. Tiếng: `sound="auto"`, tên trong thư viện, hoặc `None`.

### `capcut_light_sweep(draft, segment_id, box_px, points_px, not_points_px, ...)` (`capcut_sweep.py`)
- Vệt sáng lướt qua đúng một vật và bám theo nó; nền giữ nguyên. Lớp sáng nằm ngay trên clip, dưới chữ và logo; xoá `light_segment_id` là hết.
- `box_px` / `points_px` tính bằng pixel khung hình từ góc trên trái, tại `start_s`. Vật có nhiều phần (thân máy, ống kính tròn) thì cho thêm điểm trên từng phần; dây cáp, tay cầm thì cho vào `not_points_px`.
- **Luôn xem `check_image`** trước khi xuất: 3 khung, viền đỏ là phần máy nhận ra.
- 1,2 giây ánh sáng mất khoảng 15–50 giây xử lý (M4). Không dùng được với clip xoay hoặc có curve tốc độ. Clip có chuyển cảnh: đặt vệt sáng ngoài đoạn chuyển.
