# Creates the Python environment for object tracking (capcut_track_object, tracked Brush masks):
# torch (CUDA 12.4 build; it also runs on the CPU) + transformers (SAM 2.1), at
# %LOCALAPPDATA%\CapCutMCP\venv-tracker. About 3 GB. The SAM model (~180 MB) downloads on first use.
$ErrorActionPreference = "Stop"
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) {
    $uv = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Recurse -Filter uv.exe -ErrorAction SilentlyContinue |
        Select-Object -First 1 -ExpandProperty FullName
}
if (-not $uv) { throw "uv not found. Install it: winget install astral-sh.uv" }
$venv = Join-Path $env:LOCALAPPDATA "CapCutMCP\venv-tracker"
& $uv venv --python 3.12 $venv
if ($LASTEXITCODE) { throw "uv venv failed" }
$py = Join-Path $venv "Scripts\python.exe"
& $uv pip install --python $py torch torchvision --index-url https://download.pytorch.org/whl/cu124
if ($LASTEXITCODE) { throw "torch install failed" }
& $uv pip install --python $py "transformers>=4.56" numpy pillow accelerate
if ($LASTEXITCODE) { throw "transformers install failed" }
& $py -c "import torch, transformers; from transformers import Sam2VideoModel; print('torch', torch.__version__, 'cuda', torch.cuda.is_available(), 'transformers', transformers.__version__)"
Write-Host "Tracker environment ready: $py"
