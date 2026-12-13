param([string]$DraftRoot)
$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$Venv = Join-Path $Root '.venv'
$Python = Join-Path $Venv 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 -c 'import sys; raise SystemExit(sys.version_info < (3, 11))'
        if ($LASTEXITCODE -ne 0) { throw 'Python 3.11 or newer is required.' }
        & py -3 -m venv $Venv
    } elseif (Get-Command python -ErrorAction SilentlyContinue) {
        & python -c 'import sys; raise SystemExit(sys.version_info < (3, 11))'
        if ($LASTEXITCODE -ne 0) { throw 'Python 3.11 or newer is required.' }
        & python -m venv $Venv
    } else {
        throw 'Install Python 3.11 or newer and enable its launcher or PATH.'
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
