$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $Python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path $Python)) { & .\setup.ps1 }
    & $Python -m pip install -r requirements-windows.txt pyinstaller==6.22.3
    if ($LASTEXITCODE) { throw 'Build dependencies failed.' }
    & $Python -m PyInstaller --noconfirm --onefile --paths .. --name CapCut-MCP-Windows --copy-metadata mcp server_windows.py
    if ($LASTEXITCODE) { throw 'Packaging failed.' }
    & $Python smoke_test.py (Resolve-Path dist\CapCut-MCP-Windows.exe).Path
    if ($LASTEXITCODE) { throw 'Packaged server test failed.' }
    Copy-Item configure.ps1, README-WINDOWS.md dist
    Compress-Archive -Path dist\CapCut-MCP-Windows.exe,dist\configure.ps1,dist\README-WINDOWS.md -DestinationPath dist\CapCut-MCP-Windows-x64.zip -Force
} finally { Pop-Location }
