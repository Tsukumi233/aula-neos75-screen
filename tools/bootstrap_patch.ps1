# AULA Neos75 Screen Firmware One-Click Cloud Bootstrapper (Windows PowerShell 5.1 / 7+)
# No git clone required. Usage:
#   irm https://raw.githubusercontent.com/Tsukumi233/aula-neos75-screen/main/tools/bootstrap_patch.ps1 | iex
#   & ([scriptblock]::Create((irm https://raw.githubusercontent.com/Tsukumi233/aula-neos75-screen/main/tools/bootstrap_patch.ps1))) --restore
# Note: Pure ASCII without UTF-8 BOM so `irm ... | iex` works reliably in Windows PowerShell 5.1 and 7+.

& {
    $ErrorActionPreference = "Stop"
    $ForwardArgs = @($args)
    $IsRestore = $ForwardArgs -contains "--restore"

    $prevTls = [Net.ServicePointManager]::SecurityProtocol
    try {
        [Net.ServicePointManager]::SecurityProtocol = $prevTls -bor [Net.SecurityProtocolType]::Tls12
    } catch {
        # Best effort on older .NET / newer PowerShell defaults
    }

    $RepoSlug = "Tsukumi233/aula-neos75-screen"
    $Ref = if ($env:NEOS75_PATCH_REF) { $env:NEOS75_PATCH_REF.Trim() } else { "main" }
    if ($Ref.Length -eq 0 -or $Ref.Length -gt 64 -or $Ref -notmatch '^[0-9A-Za-z._/-]+$' -or $Ref.Contains('..') -or $Ref.StartsWith('/') -or $Ref.EndsWith('/')) {
        throw "Invalid NEOS75_PATCH_REF: $Ref"
    }
    if ($Ref -match '^[0-9a-fA-F]{40}$') {
        $ZipUrl = "https://github.com/$RepoSlug/archive/$Ref.zip"
    } elseif ($Ref -match '^v\d+\.\d+\.\d+') {
        $ZipUrl = "https://github.com/$RepoSlug/archive/refs/tags/$Ref.zip"
    } else {
        $ZipUrl = "https://github.com/$RepoSlug/archive/refs/heads/$Ref.zip"
    }

    $LocalRoot = if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "Neos75Screen" } else { Join-Path $HOME ".neos75screen" }
    $BaseDir = Join-Path $LocalRoot "patcher"
    $WorkTmp = Join-Path $LocalRoot "patcher_tmp"
    New-Item -ItemType Directory -Force $LocalRoot | Out-Null
    New-Item -ItemType Directory -Force $WorkTmp | Out-Null

    function Replace-DirSafe {
        param([string]$SourceDir, [string]$DestDir, [string]$BackupDir)
        if (Test-Path $BackupDir) { Remove-Item -Recurse -Force $BackupDir -ErrorAction SilentlyContinue }
        if (Test-Path $DestDir) { Move-Item -Path $DestDir -Destination $BackupDir }
        try {
            Move-Item -Path $SourceDir -Destination $DestDir
        } catch {
            if ((Test-Path $BackupDir) -and -not (Test-Path $DestDir)) {
                Move-Item -Path $BackupDir -Destination $DestDir -ErrorAction SilentlyContinue
            }
            throw
        }
        if (Test-Path $BackupDir) { Remove-Item -Recurse -Force $BackupDir -ErrorAction SilentlyContinue }
    }

    function Sync-FirmwareSources {
        param([string]$SrcFw, [string]$DstFw)
        New-Item -ItemType Directory -Force $DstFw | Out-Null
        $preserve = @(".venv", "toolchain", ".tmp", "build", "analysis")
        foreach ($item in Get-ChildItem -LiteralPath $SrcFw -Force) {
            if ($preserve -contains $item.Name) { continue }
            $target = Join-Path $DstFw $item.Name
            if ($item.PSIsContainer) {
                $uidLocal = [Guid]::NewGuid().ToString("N").Substring(0, 8)
                $bak = Join-Path $WorkTmp ("fw_" + $item.Name + "_old_" + $uidLocal)
                Replace-DirSafe -SourceDir $item.FullName -DestDir $target -BackupDir $bak
            } else {
                Copy-Item -LiteralPath $item.FullName -Destination $target -Force
            }
        }
    }

    $mutex = New-Object System.Threading.Mutex($false, "Local\Neos75BootstrapLock")
    $hasLock = $false
    $TargetScript = Join-Path $BaseDir "tools\patch_screen.ps1"
    $TargetPy = Join-Path $BaseDir "tools\patch_screen.py"

    try {
        try {
            $hasLock = $mutex.WaitOne([TimeSpan]::FromMinutes(10))
        } catch [System.Threading.AbandonedMutexException] {
            $hasLock = $true
        }
        if (-not $hasLock) {
            throw "Timed out waiting for another Neos75 bootstrap process."
        }

        $uid = [Guid]::NewGuid().ToString("N").Substring(0, 12)
        $zipPart = Join-Path $WorkTmp "repo_$uid.zip.part"
        $zipFile = Join-Path $WorkTmp "repo_$uid.zip"
        $stageDir = Join-Path $WorkTmp "stage_$uid"

        Write-Host "== [Neos75 Cloud Patcher] Fetching latest tools from GitHub ($RepoSlug @ $Ref) ..." -ForegroundColor Cyan
        $downloaded = $false
        try {
            Invoke-WebRequest -Uri $ZipUrl -OutFile $zipPart -UseBasicParsing
            Move-Item -Force $zipPart $zipFile
            $downloaded = $true
        } catch {
            if ($IsRestore -and (Test-Path $TargetScript) -and (Test-Path $TargetPy)) {
                Write-Host "   Warning: Could not reach GitHub ($($_.Exception.Message)); continuing --restore with cached local files at $BaseDir" -ForegroundColor Yellow
            } else {
                throw "Failed to download repository archive from $ZipUrl : $($_.Exception.Message)"
            }
        }

        if ($downloaded) {
            try {
                Expand-Archive -Path $zipFile -DestinationPath $stageDir -Force
                $roots = @(Get-ChildItem -LiteralPath $stageDir -Directory)
                if ($roots.Count -ne 1) {
                    throw "Unexpected archive layout (expected 1 top-level folder, got $($roots.Count))."
                }
                $repoSrc = $roots[0].FullName
                $required = @(
                    "tools\patch_screen.ps1",
                    "tools\patch_screen.py",
                    "tools\flash.py",
                    "tools\enter_dfu.py",
                    "tools\requirements-flash.txt",
                    "firmware\make_patch.py",
                    "firmware\runtime.c",
                    "firmware\runtime.ld",
                    "firmware\requirements.txt",
                    "sdk\pyproject.toml"
                )
                foreach ($rel in $required) {
                    if (-not (Test-Path (Join-Path $repoSrc $rel))) {
                        throw "Downloaded archive is missing required file: $rel"
                    }
                }

                New-Item -ItemType Directory -Force $BaseDir | Out-Null
                Replace-DirSafe -SourceDir (Join-Path $repoSrc "tools") -DestDir (Join-Path $BaseDir "tools") -BackupDir (Join-Path $WorkTmp "tools_old_$uid")
                Replace-DirSafe -SourceDir (Join-Path $repoSrc "sdk") -DestDir (Join-Path $BaseDir "sdk") -BackupDir (Join-Path $WorkTmp "sdk_old_$uid")
                Sync-FirmwareSources -SrcFw (Join-Path $repoSrc "firmware") -DstFw (Join-Path $BaseDir "firmware")
                Write-Host "   Ready in $BaseDir (cached venv & Arm GCC toolchain preserved)." -ForegroundColor DarkGray
            } finally {
                Remove-Item -Force $zipFile -ErrorAction SilentlyContinue
                Remove-Item -Force $zipPart -ErrorAction SilentlyContinue
                Remove-Item -Recurse -Force $stageDir -ErrorAction SilentlyContinue
            }
        }
    } finally {
        try { [Net.ServicePointManager]::SecurityProtocol = $prevTls } catch {}
        if ($hasLock) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }

    if (-not (Test-Path $TargetScript)) {
        throw "Patch script not found at $TargetScript"
    }

    # Run in a child shell with -ExecutionPolicy Bypass so default Windows Restricted policy never blocks it,
    # and the caller's working directory and environment variables remain untouched.
    $psExe = if ($PSVersionTable.PSEdition -eq "Core") { "pwsh.exe" } else { "powershell.exe" }
    & (Join-Path $PSHOME $psExe) -NoProfile -ExecutionPolicy Bypass -File $TargetScript @ForwardArgs
    $rc = $LASTEXITCODE
    if ($rc -ne 0) {
        throw "patch_screen.ps1 exited with code $rc"
    }
} @args
