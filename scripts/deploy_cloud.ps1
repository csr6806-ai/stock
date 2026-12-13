#Requires -Version 5.1
<#
.SYNOPSIS
  Local one-command deploy: pytest -> git push main -> remote cloud_update.sh

.PARAMETER SyncSettings
  If set, also scp config/data/settings.json to the VM (off by default).

.PARAMETER SkipTests
  Skip local pytest (not recommended).

.PARAMETER Force
  Pass --force to remote cloud_update.sh
#>
[CmdletBinding()]
param(
    [switch]$SyncSettings,
    [switch]$SkipTests,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
if (-not (Test-Path (Join-Path $Root "main.py"))) {
    $Root = "D:\AIStock\ai-stock"
}
Set-Location $Root

$Key = "C:\Users\soo\Downloads\ssh-key-2026-12-13.key"
$Ip = "129.203.199.180"
$User = "opc"

Write-Host "=== deploy_cloud: root=$Root ==="

if (-not $SkipTests) {
    Write-Host "=== local pytest ==="
    & python -m pytest -q
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Local pytest failed — abort deploy"
        exit $LASTEXITCODE
    }
}

Write-Host "=== git push origin main ==="
$branch = (git rev-parse --abbrev-ref HEAD).Trim()
if ($branch -ne "main") {
    Write-Warning "Current branch is '$branch' (expected main). Pushing current branch to origin/main is not automatic."
}
git push origin main
if ($LASTEXITCODE -ne 0) {
    Write-Error "git push failed"
    exit $LASTEXITCODE
}

if ($SyncSettings) {
    Write-Host "=== SyncSettings: scp settings.json (content not printed) ==="
    $localSettings = Join-Path $Root "config\data\settings.json"
    if (-not (Test-Path $localSettings)) {
        Write-Error "settings.json not found locally"
        exit 1
    }
    scp -i $Key $localSettings "${User}@${Ip}:~/ai-stock/config/data/settings.json"
    if ($LASTEXITCODE -ne 0) {
        Write-Error "scp settings.json failed"
        exit $LASTEXITCODE
    }
}

$remoteCmd = "bash ~/ai-stock/scripts/cloud_update.sh"
if ($Force) { $remoteCmd += " --force" }

Write-Host "=== remote cloud_update ==="
ssh -i $Key -o ConnectTimeout=20 "${User}@${Ip}" $remoteCmd
$remoteEc = $LASTEXITCODE
Write-Host "remote_exit=$remoteEc"

Write-Host "=== journalctl ai-stock (last 15) ==="
ssh -i $Key -o ConnectTimeout=15 "${User}@${Ip}" "journalctl -u ai-stock -n 15 --no-pager"
exit $remoteEc
