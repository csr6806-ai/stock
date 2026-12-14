#Requires -Version 5.1
<#
.SYNOPSIS
  ai-stock 소스 트리를 날짜 폴더에 백업하고 zip 아카이브를 만든다.

.DESCRIPTION
  대상: D:\AIStock\backups\ai-stock\yyyy-MM-dd_HHmm\
  제외: .venv, .git, __pycache__, logs, backups, .cursor 캐시, *.pyc 등
  보관: 기본 14일 초과 폴더 삭제
#>
[CmdletBinding()]
param(
    [string]$Source = "D:\AIStock\ai-stock",
    [string]$BackupRoot = "D:\AIStock\backups\ai-stock",
    [int]$KeepDays = 14
)

$ErrorActionPreference = "Stop"
$Stamp = Get-Date -Format "yyyy-MM-dd_HHmmss"
$DestDir = Join-Path $BackupRoot $Stamp
$ZipPath = Join-Path $BackupRoot ("ai-stock_" + $Stamp + ".zip")

if (-not (Test-Path -LiteralPath $Source)) {
    throw "Source not found: $Source"
}

New-Item -ItemType Directory -Force -Path $DestDir | Out-Null

$ExcludeDirs = @(
    ".venv", ".git", "__pycache__", "logs", "backups",
    ".cursor", "node_modules", ".pytest_cache", ".mypy_cache",
    "agent-transcripts", "agent-tools", "htmlcov", "dist", "build"
)

# robocopy: 0-7 = success-ish; >=8 = failure
$xdArgs = @()
foreach ($d in $ExcludeDirs) {
    $xdArgs += "/XD"
    $xdArgs += (Join-Path $Source $d)
}

$roboArgs = @(
    $Source, $DestDir, "/E",
    "/NFL", "/NDL", "/NJH", "/NJS", "/NP", "/R:1", "/W:1",
    "/XF", "*.pyc", "*.pyo", "*.pyd", ".DS_Store"
) + $xdArgs

& robocopy @roboArgs | Out-Null
$rc = $LASTEXITCODE
if ($rc -ge 8) {
    throw "robocopy failed with exit code $rc"
}

# zip of the dated folder (single archive). Prefer tar (fewer file locks than Compress-Archive).
if (Test-Path -LiteralPath $ZipPath) {
    Remove-Item -LiteralPath $ZipPath -Force
}
$zipOk = $false
try {
    & tar -a -c -f $ZipPath -C $DestDir . 2>$null
    if ((Test-Path -LiteralPath $ZipPath) -and ((Get-Item -LiteralPath $ZipPath).Length -gt 0)) {
        $zipOk = $true
    }
} catch {
    $zipOk = $false
}
if (-not $zipOk) {
    try {
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [System.IO.Compression.ZipFile]::CreateFromDirectory($DestDir, $ZipPath)
        $zipOk = (Test-Path -LiteralPath $ZipPath)
    } catch {
        Write-Warning "ZIP skipped: $($_.Exception.Message)"
        $ZipPath = "(none)"
    }
}

# retention: remove old folders and zips
$cutoff = (Get-Date).AddDays(-[Math]::Abs($KeepDays))
Get-ChildItem -LiteralPath $BackupRoot -Directory -ErrorAction SilentlyContinue |
    Where-Object { $_.CreationTime -lt $cutoff } |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
Get-ChildItem -LiteralPath $BackupRoot -Filter "ai-stock_*.zip" -File -ErrorAction SilentlyContinue |
    Where-Object { $_.CreationTime -lt $cutoff } |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue }

$fileCount = (Get-ChildItem -LiteralPath $DestDir -Recurse -File -ErrorAction SilentlyContinue | Measure-Object).Count
$zipSizeMb = 0
if ($ZipPath -ne "(none)" -and (Test-Path -LiteralPath $ZipPath)) {
    $zipSizeMb = [Math]::Round((Get-Item -LiteralPath $ZipPath).Length / 1MB, 2)
}
Write-Output "BACKUP_OK dir=$DestDir files=$fileCount zip=$ZipPath size_mb=$zipSizeMb keep_days=$KeepDays"
exit 0
