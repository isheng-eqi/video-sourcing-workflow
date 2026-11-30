# 启动器：真正的逻辑在 setup.py（macOS / Linux / Windows 共用同一份）
# 用法： powershell -ExecutionPolicy Bypass -File setup.ps1
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

Set-Location (Split-Path -Parent $MyInvocation.MyCommand.Path)

$cands = @(@('python'), @('py', '-3'), @('python3'))
foreach ($c in $cands) {
    $exe = $c[0]
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    $pre = @()
    if ($c.Count -gt 1) { $pre = $c[1..($c.Count - 1)] }
    & $exe @pre setup.py
    exit $LASTEXITCODE
}

Write-Host "找不到 Python。请先从 python.org 安装 Python 3.9+（安装时勾选 Add python.exe to PATH），然后重跑。" -ForegroundColor Red
exit 1
