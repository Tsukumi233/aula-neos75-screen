#Requires -Version 5.1
<#
.SYNOPSIS
    AULA Neos75 屏幕固件保姆式一键刷写脚本（Windows）。
.DESCRIPTION
    自动完成：创建 firmware/.venv、下载并校验官方 Arm GNU Toolchain 14.3.Rel1、
    自动识别键盘内原厂固件版本（出厂 23:18:16 或 Aula Hub 云端 20:47:09）、
    只读备份、本地编译对应补丁、安全写入与回读校验、重启验收。
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1
    powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1 --restore
    powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1 --dry-run
#>
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$FwVenv = Join-Path $Root "firmware\.venv"
$FwPy   = Join-Path $FwVenv "Scripts\python.exe"
$FwTmp  = Join-Path $Root "firmware\.tmp"
$GccExe = Join-Path $Root "firmware\toolchain\bin\arm-none-eabi-gcc.exe"

$GccUrl = "https://developer.arm.com/-/media/Files/downloads/gnu/14.3.rel1/binrel/arm-gnu-toolchain-14.3.rel1-mingw-w64-x86_64-arm-none-eabi.zip"
$GccSha = "864c0c8815857d68a1bbba2e5e2782255bb922845c71c97636004a3d74f60986"

New-Item -ItemType Directory -Force $FwTmp | Out-Null
$env:TEMP = (Resolve-Path $FwTmp).Path
$env:TMP  = $env:TEMP

if (-not (Test-Path $FwPy)) {
    $sysPy = Get-Command python -ErrorAction SilentlyContinue
    if (-not $sysPy) {
        throw "未找到 Python 3.10+，请先安装 Python（https://www.python.org/downloads/）并勾选 Add to PATH。"
    }
    Write-Host "== [准备 1/2] 创建固件编译环境 firmware/.venv …" -ForegroundColor Cyan
    & $sysPy.Source -m venv $FwVenv
    & $FwPy -m pip --isolated install --index-url https://pypi.org/simple --no-cache-dir -q `
        -r (Join-Path $Root "firmware\requirements.txt") `
        -r (Join-Path $Root "tools\requirements-flash.txt") `
        -e (Join-Path $Root "sdk")
} else {
    # 确保 sdk 与刷写依赖已安装
    & $FwPy -B -c "import capstone, keystone, usb, libusb_package, neos75screen" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "== [准备 1/2] 补齐固件编译与刷写依赖 …" -ForegroundColor Cyan
        & $FwPy -m pip --isolated install --index-url https://pypi.org/simple --no-cache-dir -q `
            -r (Join-Path $Root "firmware\requirements.txt") `
            -r (Join-Path $Root "tools\requirements-flash.txt") `
            -e (Join-Path $Root "sdk")
    }
}

if (-not (Test-Path $GccExe)) {
    Write-Host "== [准备 2/2] 下载官方 Arm GNU Toolchain 14.3.Rel1（约 250 MB，仅首次需要）…" -ForegroundColor Cyan
    $zipPath = Join-Path $FwTmp "arm-gnu-toolchain-14.3.rel1.zip"
    if (-not (Test-Path $zipPath)) {
        $part = "$zipPath.part"
        Invoke-WebRequest -Uri $GccUrl -OutFile $part -UseBasicParsing
        Move-Item -Force $part $zipPath
    }
    Write-Host "   校验官方工具链 SHA-256 …"
    $actual = (Get-FileHash $zipPath -Algorithm SHA256).Hash.ToLower()
    if ($actual -ne $GccSha) {
        Remove-Item -Force $zipPath -ErrorAction SilentlyContinue
        throw "Arm 工具链 SHA-256 校验失败：$actual != $GccSha"
    }
    Write-Host "   解压到 firmware/toolchain …"
    $extractDir = Join-Path $FwTmp "gcc_extract"
    if (Test-Path $extractDir) { Remove-Item -Recurse -Force $extractDir }
    Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force
    $inner = Get-ChildItem $extractDir -Directory | Select-Object -First 1
    $target = Join-Path $Root "firmware\toolchain"
    if (Test-Path $target) { Remove-Item -Recurse -Force $target }
    Move-Item -Path $inner.FullName -Destination $target
    Remove-Item -Recurse -Force $extractDir -ErrorAction SilentlyContinue
}

& $FwPy -B (Join-Path $Root "tools\patch_screen.py") @args
exit $LASTEXITCODE
