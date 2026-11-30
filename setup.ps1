# Launcher for setup.py -- the real logic lives in setup.py (shared by all platforms).
# Usage:  powershell -ExecutionPolicy Bypass -File setup.ps1
#
# NOTE: keep this file pure ASCII. Windows PowerShell 5.1 reads .ps1 as ANSI
# unless there is a BOM, so non-ASCII characters here would break parsing
# (verified in CI on windows-latest). All Chinese user-facing output comes
# from setup.py, which sets stdout/stderr to UTF-8 explicitly.

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

Set-Location (Split-Path -Parent $MyInvocation.MyCommand.Path)

$candidates = @(@('python'), @('py', '-3'), @('python3'))
foreach ($c in $candidates) {
    $exe = $c[0]
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    $pre = @()
    if ($c.Count -gt 1) { $pre = $c[1..($c.Count - 1)] }
    & $exe @pre setup.py
    exit $LASTEXITCODE
}

Write-Host "Python not found. Install Python 3.9+ from python.org (tick 'Add python.exe to PATH'), then re-run this script." -ForegroundColor Red
exit 1
