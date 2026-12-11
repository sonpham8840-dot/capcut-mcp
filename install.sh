#!/bin/zsh
# Cài CapCut MCP trên một máy Mac khác.
# Chạy:  zsh ~/tools/capcut-mcp/install.sh            (cài phần chính)
#        zsh ~/tools/capcut-mcp/install.sh --tracker  (thêm Mask Brush bám vật thể, tải ~1 GB)
set -e
DIR="${0:A:h}"
echo "Thư mục MCP: $DIR"

[[ "$(uname -s)" == "Darwin" ]] || { echo "Chỉ chạy trên macOS."; exit 1; }

UV="$(command -v uv || true)"
if [[ -z "$UV" ]]; then
  if command -v brew >/dev/null; then brew install uv; UV="$(command -v uv)"
  else echo "Thiếu uv. Cài Homebrew (https://brew.sh) rồi chạy lại, hoặc: curl -LsSf https://astral.sh/uv/install.sh | sh"; exit 1; fi
fi
command -v ffmpeg >/dev/null || { command -v brew >/dev/null && brew install ffmpeg || echo "Cảnh báo: thiếu ffmpeg (cần cho phụ đề, beat, tracking)."; }

# Bản clone từ GitHub: bật filter đường dẫn home (repo lưu __HOME__/, mỗi máy thấy home của mình) để
# `git pull` / tự cập nhật không vướng templates/
if [[ -d "$DIR/.git" ]]; then
  (cd "$DIR" && python3 -c "import capcut_update as u; u.ensure_filter(); u.resmudge_templates(); print('Git filter OK; MCP tự cập nhật từ GitHub mỗi lần khởi động (tắt: CAPCUT_MCP_AUTO_UPDATE=0).')")
fi

# Mẫu JSON chứa đường dẫn tài nguyên CapCut theo thư mục home của máy cũ: đổi sang home máy này
"$UV" run --quiet python - "$DIR" "$HOME" <<'PY'
import re, sys
from pathlib import Path
root, home = Path(sys.argv[1]), sys.argv[2].rstrip("/")
pat = re.compile(r"/Users/[^/\"\\]+/(?=Movies/|Library/)")
n = 0
for f in [*root.glob("templates/**/*.json"), *root.glob("cache/*.json")]:
    s = f.read_text(encoding="utf-8")
    t = pat.sub(home + "/", s)
    if t != s:
        f.write_text(t, encoding="utf-8"); n += 1
print(f"Đã đổi đường dẫn home trong {n} file mẫu.")
PY

# Tải sẵn thư viện mcp và kiểm tra server khởi động được
(cd "$DIR" && "$UV" run --quiet --with 'mcp>=2.3,<3' --with pillow --with fonttools --with numpy --with pyobjc-framework-Vision python -c "import server; print('Server OK')")

# Đăng ký với Claude Code (phạm vi user: dùng được ở mọi thư mục)
if command -v claude >/dev/null; then
  claude mcp remove capcut -s user >/dev/null 2>&1 || true
  claude mcp add capcut -s user -- "$UV" run --quiet --script "$DIR/server.py"
  echo "Đã đăng ký MCP 'capcut' với Claude Code."
else
  echo "Không thấy lệnh 'claude'. Thêm tay vào ~/.claude.json → mcpServers:"
  echo "  \"capcut\": {\"type\": \"stdio\", \"command\": \"$UV\", \"args\": [\"run\", \"--quiet\", \"--script\", \"$DIR/server.py\"]}"
fi

# Helper giao diện "CapCut MCP Helper" (chạy sẵn qua socket; cuộn, chụp, bấm chuột / phím, đọc giao diện CapCut):
# build + đóng gói (Info.plist, icon) + ký lại ad-hoc cho máy này
APPD="$DIR/CapCutHelper.app/Contents"
mkdir -p "$APPD/MacOS" "$APPD/Resources"
cp "$DIR/helper/Info.plist" "$APPD/Info.plist"
cp "$DIR/helper/AppIcon.icns" "$APPD/Resources/AppIcon.icns"
if command -v swiftc >/dev/null; then
  (cd "$DIR/helper" && swiftc -O main.swift -o "$APPD/MacOS/CapCutHelper")
fi
codesign --force --deep -s - "$DIR/CapCutHelper.app" 2>/dev/null || true
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$DIR/CapCutHelper.app" 2>/dev/null || true

# Binary dò mặt cho capcut_safe_zone_check (Apple Vision, không cần quyền)
mkdir -p "$DIR/bin"
if command -v swiftc >/dev/null && [[ -f "$DIR/faces/main.swift" ]]; then
  swiftc -O "$DIR/faces/main.swift" -o "$DIR/bin/capcut-faces"
fi

if [[ "$1" == "--tracker" ]]; then
  echo "Tạo .venv-tracker cho Mask Brush bám vật thể..."
  "$UV" venv --python 3.11 "$DIR/.venv-tracker"
  "$UV" pip install --python "$DIR/.venv-tracker/bin/python" torch==2.8.0 torchvision==0.23.0 transformers==5.21.0 numpy
  echo "Mô hình SAM 2.1 Small sẽ tự tải lần đầu dùng."
fi

echo
mkdir -p "$DIR/locks" "$DIR/cache"
echo "Xong. Mở phiên Claude Code mới để thấy các tool capcut_*."
echo "Lần đầu dùng các tool giao diện (cuộn, chụp, mở project, preview, export): bật cho \"CapCut MCP Helper\" (CapCutHelper.app) quyền Accessibility (Device Control) và Screen Recording"
echo "  (System Settings > Privacy & Security; Screen Recording phải thêm tay bằng nút +, chọn $DIR/CapCutHelper.app)."
