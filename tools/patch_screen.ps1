#Requires -Version 5.1
<#
.SYNOPSIS
    AULA Neos75 屏幕固件保姆式一键刷写脚本（Windows）。
.DESCRIPTION
    自动完成：加锁初始化 firmware/.venv、下载并校验官方 Arm GNU Toolchain 14.3.Rel1、
    自动识别键盘内原厂固件版本（出厂 23:18:16 或 Aula Hub 云端 20:47:09）、
    只读备份、本地编译对应补丁、安全写入与回读校验、重启验收。
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1
    powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1 --restore
    powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1 --dry-run
#>
$ErrorActionPreference = "Stop"

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch {
    # Best effort for Windows PowerShell 5.1 TLS 1.2
}

$prevTemp = $env:TEMP
$prevTmp  = $env:TMP
$Root = Split-Path -Parent $PSScriptRoot
Push-Location $Root
try {

$FwVenv = Join-Path $Root "firmware\.venv"
$FwPy   = Join-Path $FwVenv "Scripts\python.exe"
$FwTmp  = Join-Path $Root "firmware\.tmp"
$TcDir  = Join-Path $Root "firmware\toolchain"
$GccExe = Join-Path $TcDir "bin\arm-none-eabi-gcc.exe"
$NmExe  = Join-Path $TcDir "bin\arm-none-eabi-nm.exe"
$ObjExe = Join-Path $TcDir "bin\arm-none-eabi-objcopy.exe"

$GccUrl = "https://developer.arm.com/-/media/Files/downloads/gnu/14.3.rel1/binrel/arm-gnu-toolchain-14.3.rel1-mingw-w64-x86_64-arm-none-eabi.zip"
$GccSha = "864c0c8815857d68a1bbba2e5e2782255bb922845c71c97636004a3d74f60986"

$IsRestore = $args -contains "--restore"

function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "命令执行失败（exit $LASTEXITCODE）：$Exe $($Arguments -join ' ')"
    }
}

function Test-PythonImports {
    param([string]$PythonExe, [string]$ImportStmt)
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $PythonExe -B -c "import sys`ntry:`n $ImportStmt`nexcept Exception:`n sys.exit(1)"
    $rc = $LASTEXITCODE
    $ErrorActionPreference = $prevPref
    return ($rc -eq 0)
}

function Test-ToolchainReady {
    return (Test-Path $GccExe) -and (Test-Path $NmExe) -and (Test-Path $ObjExe)
}

function Find-RealPython {
    # Test python / python3 / py -3 and reject broken Windows Store stub aliases or Python < 3.10.
    $candidates = @(
        @{ Exe = "python";  Prefix = @() },
        @{ Exe = "python3"; Prefix = @() },
        @{ Exe = "py";      Prefix = @("-3") }
    )
    foreach ($c in $candidates) {
        $cmd = Get-Command $c.Exe -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        $prevPref = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        $probeArgs = @($c.Prefix) + @("-c", "import sys, venv; sys.exit(0 if sys.version_info >= (3, 10) else 1)")
        & $cmd.Source @probeArgs 2>$null | Out-Null
        $rc = $LASTEXITCODE
        $ErrorActionPreference = $prevPref
        if ($rc -eq 0) {
            return @{ Source = $cmd.Source; Prefix = $c.Prefix }
        }
    }
    return $null
}

New-Item -ItemType Directory -Force $FwTmp | Out-Null
$env:TEMP = (Resolve-Path $FwTmp).Path
$env:TMP  = $env:TEMP

# Cross-process mutex so concurrent invocations never race on venv creation or toolchain extraction.
$mutex = New-Object System.Threading.Mutex($false, "Local\Neos75PatchSetupLock")
$hasLock = $false
try {
    try {
        $hasLock = $mutex.WaitOne([TimeSpan]::FromMinutes(15))
    } catch [System.Threading.AbandonedMutexException] {
        $hasLock = $true
    }
    if (-not $hasLock) {
        throw "等待另一个固件环境初始化进程超时，请稍后重试。"
    }

    if (-not (Test-Path $FwPy)) {
        $sysPy = Find-RealPython
        if (-not $sysPy) {
            throw "未找到可用的 Python 3.10+（已自动跳过失效的 Microsoft Store 占位符）。可先在终端运行 'winget install Python.Python.3.12' 或前往 https://www.python.org/downloads/ 安装并勾选 Add to PATH，然后重新打开终端重试。"
        }
        Write-Host "== [准备 1/2] 创建固件编译与刷写环境 firmware/.venv …" -ForegroundColor Cyan
        Invoke-Checked $sysPy.Source (@($sysPy.Prefix) + @("-m", "venv", $FwVenv))
        if ($IsRestore) {
            Invoke-Checked $FwPy @("-m", "pip", "--isolated", "install", "--index-url", "https://pypi.org/simple", "--no-cache-dir", "-q",
                "-r", (Join-Path $Root "tools\requirements-flash.txt"),
                "-e", (Join-Path $Root "sdk"))
        } else {
            Invoke-Checked $FwPy @("-m", "pip", "--isolated", "install", "--index-url", "https://pypi.org/simple", "--no-cache-dir", "-q",
                "-r", (Join-Path $Root "firmware\requirements.txt"),
                "-r", (Join-Path $Root "tools\requirements-flash.txt"),
                "-e", (Join-Path $Root "sdk"))
        }
    } else {
        if ($IsRestore) {
            # --restore only needs USB DFU + SDK; never force compiler/keystone download during field recovery.
            if (-not (Test-PythonImports $FwPy "import usb, libusb_package, neos75screen")) {
                Write-Host "== [准备 1/2] 补齐 DFU 恢复所需依赖 …" -ForegroundColor Cyan
                Invoke-Checked $FwPy @("-m", "pip", "--isolated", "install", "--index-url", "https://pypi.org/simple", "--no-cache-dir", "-q",
                    "-r", (Join-Path $Root "tools\requirements-flash.txt"),
                    "-e", (Join-Path $Root "sdk"))
            }
        } else {
            if (-not (Test-PythonImports $FwPy "import capstone, keystone, usb, libusb_package, neos75screen")) {
                Write-Host "== [准备 1/2] 补齐固件编译与刷写依赖 …" -ForegroundColor Cyan
                Invoke-Checked $FwPy @("-m", "pip", "--isolated", "install", "--index-url", "https://pypi.org/simple", "--no-cache-dir", "-q",
                    "-r", (Join-Path $Root "firmware\requirements.txt"),
                    "-r", (Join-Path $Root "tools\requirements-flash.txt"),
                    "-e", (Join-Path $Root "sdk"))
            }
        }
    }

    if (-not $IsRestore -and -not (Test-ToolchainReady)) {
        Write-Host "== [准备 2/2] 下载官方 Arm GNU Toolchain 14.3.Rel1（约 250 MB，仅首次需要）…" -ForegroundColor Cyan
        $zipPath = Join-Path $FwTmp "arm-gnu-toolchain-14.3.rel1.zip"
        $uid = [Guid]::NewGuid().ToString("N").Substring(0, 12)
        if (-not (Test-Path $zipPath)) {
            $part = Join-Path $FwTmp "arm-gnu-toolchain-14.3.rel1.$uid.part"
            try {
                Invoke-WebRequest -Uri $GccUrl -OutFile $part -UseBasicParsing
                Move-Item -Force $part $zipPath
            } finally {
                if (Test-Path $part) { Remove-Item -Force $part -ErrorAction SilentlyContinue }
            }
        }
        Write-Host "   校验官方工具链 SHA-256 …"
        $actual = (Get-FileHash $zipPath -Algorithm SHA256).Hash.ToLower()
        if ($actual -ne $GccSha) {
            Remove-Item -Force $zipPath -ErrorAction SilentlyContinue
            throw "Arm 工具链 SHA-256 校验失败：$actual != $GccSha"
        }
        Write-Host "   解压并校验到暂存目录 …"
        $extractDir = Join-Path $FwTmp "gcc_extract_$uid"
        $oldBackup = Join-Path $FwTmp "toolchain_old_$uid"
        try {
            Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force
            if (Test-Path (Join-Path $extractDir "bin\arm-none-eabi-gcc.exe")) {
                $stageRoot = $extractDir
            } else {
                $nested = Get-ChildItem $extractDir -Directory | Where-Object { Test-Path (Join-Path $_.FullName "bin\arm-none-eabi-gcc.exe") } | Select-Object -First 1
                if (-not $nested) {
                    throw "解压 Arm 工具链后未找到 bin\arm-none-eabi-gcc.exe"
                }
                $stageRoot = $nested.FullName
            }
            # Validate complete toolset in staging BEFORE touching any existing firmware/toolchain directory.
            foreach ($rel in @("bin\arm-none-eabi-gcc.exe", "bin\arm-none-eabi-nm.exe", "bin\arm-none-eabi-objcopy.exe")) {
                if (-not (Test-Path (Join-Path $stageRoot $rel))) {
                    throw "暂存 Arm 工具链不完整，缺少：$rel"
                }
            }
            if (Test-Path $TcDir) {
                Move-Item -Path $TcDir -Destination $oldBackup
            }
            try {
                Move-Item -Path $stageRoot -Destination $TcDir
            } catch {
                if ((Test-Path $oldBackup) -and -not (Test-Path $TcDir)) {
                    Move-Item -Path $oldBackup -Destination $TcDir -ErrorAction SilentlyContinue
                }
                throw
            }
            if (Test-Path $oldBackup) {
                Remove-Item -Recurse -Force $oldBackup -ErrorAction SilentlyContinue
            }
        } finally {
            if (Test-Path $extractDir) { Remove-Item -Recurse -Force $extractDir -ErrorAction SilentlyContinue }
        }
        if (-not (Test-ToolchainReady)) {
            throw "Arm 工具链安装后校验失败，请重试。"
        }
    }
} finally {
    if ($hasLock) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}

& $FwPy -B (Join-Path $Root "tools\patch_screen.py") @args
$exitCode = $LASTEXITCODE
} finally {
    Pop-Location
    $env:TEMP = $prevTemp
    $env:TMP  = $prevTmp
}
exit $exitCode
