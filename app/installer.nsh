; Neos75 屏幕 installer hooks (electron-builder "nsis.include").
;
; Before files are replaced or removed, the app must be gone, and with it the screen service it started
; (resources\python\python.exe, which holds files in the install folder and the keyboard). The default check
; kills Neos75Screen.exe by force, which would leave the service running. Instead: ask the running app to quit
; (it stops its service first), wait up to 10 s for everything started from the install folder to end, then end
; what is left.
;
; Also migrate legacy user-authored HTML pages from <installDir>\resources\design\custom (used by v1.0-v1.6.1)
; into %APPDATA%\neos75screen\design\custom before uninstallOldVersion deletes the old install directory.
;
; Also reject ARM64-only installers on non-ARM64 Windows (e.g. Intel/AMD x64): electron-builder's
; common.nsh does not reject x64 when only APP_ARM64 is defined, causing extractAppPackage.nsh to skip
; app-arm64.7z and leave only Uninstall Neos75Screen.exe behind.

!macro neos75ResolveDataDir OUTVAR
  ReadEnvStr ${OUTVAR} "NEOS75_HOME"
  ${If} ${OUTVAR} == ""
    ReadEnvStr ${OUTVAR} "APPDATA"
    ${If} ${OUTVAR} == ""
      StrCpy ${OUTVAR} "$APPDATA"
    ${EndIf}
    StrCpy ${OUTVAR} "${OUTVAR}\neos75screen"
  ${EndIf}
!macroend

!macro neos75WriteUpdatingLock
  Push $0
  Push $1
  Push $2
  !insertmacro neos75ResolveDataDir $1
  CreateDirectory "$1"
  System::Call 'kernel32::GetCurrentProcessId() i .r0'
  FileOpen $2 "$1\updating.lock" w
  ${If} $2 != ""
    FileWrite $2 '{"pid":$0,"version":"${VERSION}"}'
    FileClose $2
  ${EndIf}
  Pop $2
  Pop $1
  Pop $0
!macroend

!macro neos75RemoveUpdatingLock
  Push $1
  !insertmacro neos75ResolveDataDir $1
  Delete "$1\updating.lock"
  Pop $1
!macroend

!macro neos75SetInstallerEnv
  ReadRegStr $1 HKCU "${INSTALL_REGISTRY_KEY}" InstallLocation
  System::Call 'Kernel32::SetEnvironmentVariable(t "NEOS75_NSIS_INSTDIR", t "$INSTDIR")'
  System::Call 'Kernel32::SetEnvironmentVariable(t "NEOS75_NSIS_PREVDIR", t "$1")'
  System::Call 'Kernel32::SetEnvironmentVariable(t "NEOS75_NSIS_UNINSTKEY", t "HKCU:\${UNINSTALL_REGISTRY_KEY}")'
  System::Call 'Kernel32::SetEnvironmentVariable(t "NEOS75_NSIS_EXE", t "${APP_EXECUTABLE_FILENAME}")'
!macroend

!macro neos75ClearInstallerEnv
  System::Call 'Kernel32::SetEnvironmentVariable(t "NEOS75_NSIS_INSTDIR", p 0)'
  System::Call 'Kernel32::SetEnvironmentVariable(t "NEOS75_NSIS_PREVDIR", p 0)'
  System::Call 'Kernel32::SetEnvironmentVariable(t "NEOS75_NSIS_UNINSTKEY", p 0)'
  System::Call 'Kernel32::SetEnvironmentVariable(t "NEOS75_NSIS_EXE", p 0)'
!macroend

!macro neos75MigrateCustomPages
  Push $0
  Push $1
  !insertmacro neos75SetInstallerEnv
  DetailPrint "正在迁移自定义屏幕页面…"
  nsExec::Exec `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -Command "$$a = if ($$env:APPDATA) { $$env:APPDATA } else { [Environment]::GetFolderPath('ApplicationData') }; $$b = if ($$env:NEOS75_HOME) { $$env:NEOS75_HOME } else { Join-Path $$a 'neos75screen' }; $$d = [IO.Path]::GetFullPath((Join-Path $$b 'design\custom')).TrimEnd('\'); $$rs = @($$env:NEOS75_NSIS_INSTDIR, $$env:NEOS75_NSIS_PREVDIR); if ($$env:NEOS75_NSIS_UNINSTKEY) { try { $$u = (Get-ItemProperty -LiteralPath $$env:NEOS75_NSIS_UNINSTKEY -Name UninstallString -ErrorAction Stop).UninstallString; if ($$u -match '^\x22([^\x22]+)\x22') { $$rs += [IO.Path]::GetDirectoryName($$Matches[1]) } elseif ($$u -match '^(.+?\.exe)(?:\s|$$)') { $$rs += [IO.Path]::GetDirectoryName($$Matches[1]) } } catch {} }; $$seen = @{}; foreach ($$r in $$rs) { try { if (-not $$r) { continue }; $$s = Join-Path $$r 'resources\design\custom'; if (-not (Test-Path -LiteralPath $$s -PathType Container)) { continue }; $$si = Get-Item -LiteralPath $$s -Force -ErrorAction SilentlyContinue; if (-not $$si -or ($$si.Attributes -band [IO.FileAttributes]::ReparsePoint)) { continue }; $$sf = [IO.Path]::GetFullPath($$s).TrimEnd('\'); if ($$sf.Equals($$d, [StringComparison]::OrdinalIgnoreCase) -or $$seen[$$sf.ToLowerInvariant()]) { continue }; $$seen[$$sf.ToLowerInvariant()] = 1; $$st = New-Object System.Collections.Stack; $$st.Push($$sf); while ($$st.Count) { $$c = $$st.Pop(); foreach ($$i in @(Get-ChildItem -LiteralPath $$c -Force -ErrorAction SilentlyContinue)) { if ($$i.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }; if ($$i.PSIsContainer) { $$st.Push($$i.FullName); continue }; $$rel = $$i.FullName.Substring($$sf.Length).TrimStart('\'); if ($$rel.Equals('README.md', [StringComparison]::OrdinalIgnoreCase)) { continue }; $$t = Join-Path $$d $$rel; if (Test-Path -LiteralPath $$t) { continue }; try { [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($$t)) | Out-Null; [IO.File]::Copy($$i.FullName, $$t, $$false) } catch {} } } } catch {} }"`
  Pop $0
  !insertmacro neos75ClearInstallerEnv
  Pop $1
  Pop $0
!macroend

!ifdef APP_ARM64
  !ifndef APP_64
    !ifndef APP_32
      !macro customInit
        ${IfNot} ${IsNativeARM64}
          ${If} ${RunningX64}
            MessageBox MB_ICONSTOP|MB_OK "此安装包仅适用于 Windows ARM64 设备。$\r$\n$\r$\n检测到当前电脑为 x64（Intel / AMD）架构，请改用 x64 安装包：$\r$\nNeos75Screen-Setup-${VERSION}-x64.exe" /SD IDOK
          ${Else}
            MessageBox MB_ICONSTOP|MB_OK "此安装包仅适用于 64 位 Windows ARM64 设备。$\r$\n$\r$\n当前系统不满足架构要求，无法安装。" /SD IDOK
          ${EndIf}
          SetErrorLevel 2
          Quit
        ${EndIf}
      !macroend
    !endif
  !endif
!endif

!macro customCheckAppRunning
  nsExec::Exec `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -Command "$$a = if ($$env:APPDATA) { $$env:APPDATA } else { [Environment]::GetFolderPath('ApplicationData') }; $$b = if ($$env:NEOS75_HOME) { $$env:NEOS75_HOME } else { Join-Path $$a 'neos75screen' }; $$f = Join-Path $$b 'flashing.lock'; if (Test-Path -LiteralPath $$f) { try { $$j = Get-Content -LiteralPath $$f -Raw | ConvertFrom-Json; if ($$j.pid -and (Get-Process -Id ([int]$$j.pid) -ErrorAction SilentlyContinue)) { exit 42 } } catch { exit 42 } }; exit 0"`
  Pop $0
  StrCmp $0 "42" 0 +3
    MessageBox MB_ICONSTOP|MB_OK "检测到正在刷写 Neos75 屏幕固件或处于重启静默保护期。为防止损坏设备，请等待刷写完成后再安装或卸载。" /SD IDOK
    Abort
  !ifndef BUILD_UNINSTALLER
    !insertmacro neos75WriteUpdatingLock
  !endif
  DetailPrint "正在关闭 ${PRODUCT_NAME}…"
  Push $1
  !insertmacro neos75SetInstallerEnv
  nsExec::Exec `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -Command "$$dirs = @($$env:NEOS75_NSIS_INSTDIR, $$env:NEOS75_NSIS_PREVDIR | Where-Object { $$_ } | ForEach-Object { $$_.TrimEnd('\') + '\' } | Select-Object -Unique); $$find = { @(Get-Process | Where-Object { $$path = $$_.Path; $$path -and ($$dirs | Where-Object { $$path.StartsWith($$_, 'OrdinalIgnoreCase') }) }) }; $$p = & $$find; if ($$p.Count -and $$env:NEOS75_NSIS_EXE) { foreach ($$d in $$dirs) { $$exe = Join-Path $$d $$env:NEOS75_NSIS_EXE; if (Test-Path -LiteralPath $$exe) { try { Start-Process -FilePath $$exe -ArgumentList '--quit' -WindowStyle Hidden } catch {} } } }; for ($$i = 0; $$i -lt 20; $$i++) { $$p = & $$find; if (-not $$p.Count) { break }; Start-Sleep -Milliseconds 500 }; if ($$p.Count) { $$p | Stop-Process -Force -ErrorAction SilentlyContinue }"`
  Pop $0
  !insertmacro neos75ClearInstallerEnv
  Pop $1
  Sleep 200
  !ifndef BUILD_UNINSTALLER
    !insertmacro neos75MigrateCustomPages
  !endif
!macroend

!macro customInstall
  !insertmacro neos75RemoveUpdatingLock
!macroend

!macro customUnInstall
  !insertmacro neos75MigrateCustomPages
!macroend
