param([string]$DraftRoot)
$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$Venv = Join-Path $Root '.venv'
$Python = Join-Path $Venv 'Scripts\python.exe'
function Test-RealPython([string]$Exe, [string[]]$Pre = @()) {
    # Windows ships a python.exe in WindowsApps that only opens the Microsoft Store (exit 9009): skip it.
    try { & $Exe @Pre -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>$null }
    catch { return $false }
    return $LASTEXITCODE -eq 0
}
function Find-Uv {
    $cmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $hit = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages') -Filter uv.exe -Recurse `
        -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($hit) { return $hit.FullName }
    foreach ($p in (Join-Path $HOME '.local\bin\uv.exe'), (Join-Path $HOME '.cargo\bin\uv.exe')) {
        if (Test-Path -LiteralPath $p) { return $p }
    }
    return $null
}
if (-not (Test-Path -LiteralPath $Python)) {
    $uv = Find-Uv
    if ((Get-Command py -ErrorAction SilentlyContinue) -and (Test-RealPython 'py' @('-3'))) {
        & py -3 -m venv $Venv
    } elseif ((Get-Command python -ErrorAction SilentlyContinue) -and (Test-RealPython 'python')) {
        & python -m venv $Venv
    } elseif ($uv) {
        Write-Host "No Python 3.11+ found: uv creates the environment with its own Python 3.12."
        & $uv venv --seed --python 3.12 $Venv
    } else {
        throw ('No Python 3.11+ found (the python.exe in WindowsApps only opens the Microsoft Store). Install ' +
               'Python 3.12 x64 from python.org, or uv (winget install astral-sh.uv; also needed for captions), ' +
               'then run this script again.')
    }
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the virtual environment.' }
}
& $Python -m pip install -r (Join-Path $Root 'requirements-windows.txt')
if ($LASTEXITCODE -ne 0) { throw 'Package installation failed.' }
& $Python (Join-Path $Root 'smoke_test.py')
if ($LASTEXITCODE -ne 0) { throw 'MCP smoke test failed.' }
$Server = @{ command = $Python; args = @((Join-Path $Root 'server_windows.py')) }
if ($DraftRoot) {
    $Resolved = (Resolve-Path -LiteralPath $DraftRoot).Path
    if (-not (Test-Path -LiteralPath $Resolved -PathType Container)) { throw 'DraftRoot must be a folder.' }
    $Server.env = @{ CAPCUT_DRAFT_ROOT = $Resolved }
}
$Config = @{ mcpServers = @{ 'capcut-windows' = $Server } } | ConvertTo-Json -Depth 8
$ConfigPath = Join-Path $Root 'mcp.windows.json'
[System.IO.File]::WriteAllText($ConfigPath, $Config, [System.Text.UTF8Encoding]::new($false))
Write-Host "MCP smoke test passed. Configuration: $ConfigPath"
