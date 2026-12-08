#Requires -Version 5.1
# Download the patcher from the same official GitHub commit as this bootstrap.
# Cache layout: patcher/<commit>/{tools,sdk,firmware}. Each checkout is published once.
param([string]$Revision = $env:NEOS75_PATCH_REF)

$ErrorActionPreference = "Stop"
if ($Revision -notmatch '\A[0-9a-fA-F]{40}\z') {
    throw "Specify -Revision with the full 40-character GitHub commit ID."
}
$Revision = $Revision.ToLowerInvariant()
$cache = Join-Path $env:LOCALAPPDATA "Neos75Screen\patcher"
$checkout = Join-Path $cache $Revision
$target = Join-Path $checkout "tools\patch_screen.ps1"

if (-not [IO.Directory]::Exists($checkout)) {
    if ($args -ccontains "--restore") {
        throw "No cached patcher for $Revision. Prepare it online with -PrepareRestore, then retry --restore."
    }
    $url = "https://codeload.github.com/Tsukumi233/aula-neos75-screen/zip/$Revision"
    [void][IO.Directory]::CreateDirectory($cache)
    $stage = Join-Path $cache (".stage-" + [guid]::NewGuid().ToString("N"))
    [void][IO.Directory]::CreateDirectory($stage)
    $tls = [Net.ServicePointManager]::SecurityProtocol
    try {
        [Net.ServicePointManager]::SecurityProtocol = $tls -bor [Net.SecurityProtocolType]::Tls12
        Write-Host "Downloading Neos75 patcher $Revision from GitHub ..."
        $zip = Join-Path $stage "repo.zip"
        Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
        $unpacked = Join-Path $stage "src"
        Expand-Archive -LiteralPath $zip -DestinationPath $unpacked
        $repo = Join-Path $unpacked "aula-neos75-screen-$Revision"
        $payload = Join-Path $stage "payload"
        [void][IO.Directory]::CreateDirectory($payload)
        foreach ($name in "tools", "sdk", "firmware") {
            [IO.Directory]::Move((Join-Path $repo $name), (Join-Path $payload $name))
        }
        foreach ($file in "tools\patch_screen.ps1", "tools\patch_screen.py", "tools\flash.py",
                         "tools\enter_dfu.py", "tools\requirements-flash.txt", "sdk\pyproject.toml",
                         "sdk\src\neos75screen\__init__.py", "firmware\requirements.txt",
                         "firmware\make_patch.py", "firmware\runtime.c", "firmware\runtime.ld") {
            if (-not [IO.File]::Exists((Join-Path $payload $file))) {
                throw "Incomplete patcher archive (missing $file)."
            }
        }
        try {
            # Same-volume rename. A concurrent publisher can win, but neither can replace live code.
            [IO.Directory]::Move($payload, $checkout)
        } catch [IO.IOException] {
            if (-not [IO.Directory]::Exists($checkout)) { throw }
        }
    } finally {
        [Net.ServicePointManager]::SecurityProtocol = $tls
        Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
    }
}
if (-not [IO.File]::Exists($target)) {
    throw "Incomplete local cache: $target is missing."
}
Write-Host "Offline restore command (append --backup and the backup path if needed):"
Write-Host ('powershell -NoProfile -ExecutionPolicy Bypass -File "' + $target + '" --restore')
# An interactive shell may have Restricted execution policy. Run the cached file in a child
# with the same PowerShell version, without changing the caller's policy or current directory.
$exe = if ($PSVersionTable.PSEdition -eq "Core") { "pwsh.exe" } else { "powershell.exe" }
& (Join-Path $PSHOME $exe) -NoProfile -ExecutionPolicy Bypass -File $target @args
if ($LASTEXITCODE -ne 0) { throw "patch_screen.ps1 exited with code $LASTEXITCODE" }
