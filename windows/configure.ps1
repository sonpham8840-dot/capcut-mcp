param([string]$DraftRoot, [string]$FFmpegDir)
$ErrorActionPreference = 'Stop'
$Exe = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'CapCut-MCP-Windows.exe')).Path
$Server = @{ command = $Exe; args = @(); env = @{} }
if ($DraftRoot) {
    if (-not (Test-Path -LiteralPath $DraftRoot -PathType Container)) { throw 'DraftRoot must be a folder.' }
    $Server.env.CAPCUT_DRAFT_ROOT = (Resolve-Path -LiteralPath $DraftRoot).Path
}
if ($FFmpegDir) {
    foreach ($Name in 'ffmpeg.exe','ffprobe.exe') {
        if (-not (Test-Path -LiteralPath (Join-Path $FFmpegDir $Name) -PathType Leaf)) { throw "Missing $Name" }
    }
    $Server.env.PATH = (Resolve-Path -LiteralPath $FFmpegDir).Path + ';' + $env:PATH
}
$Config = @{ mcpServers = @{ 'capcut-windows' = $Server } } | ConvertTo-Json -Depth 8
$ConfigPath = Join-Path $PSScriptRoot 'mcp.windows.json'
[System.IO.File]::WriteAllText($ConfigPath, $Config, [System.Text.UTF8Encoding]::new($false))
Write-Host "MCP configuration: $ConfigPath"
