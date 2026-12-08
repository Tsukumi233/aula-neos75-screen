; Neos75 屏幕 installer hooks (electron-builder "nsis.include").
;
; Before files are replaced or removed, the app must be gone, and with it the screen service it started
; (resources\python\python.exe, which holds files in the install folder and the keyboard). The default check
; kills Neos75Screen.exe by force, which would leave the service running. Instead: ask the running app to quit
; (it stops its service first), wait up to 10 s for everything started from the install folder to end, then end
; what is left.
!macro customCheckAppRunning
  nsExec::Exec `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -Command "$$f = Join-Path $$env:APPDATA 'neos75screen\flashing.lock'; if (Test-Path $$f) { try { $$j = Get-Content $$f -Raw | ConvertFrom-Json; if ($$j.pid -and (Get-Process -Id ([int]$$j.pid) -ErrorAction SilentlyContinue)) { exit 42 } } catch { exit 42 } }; exit 0"`
  Pop $0
  StrCmp $0 "42" 0 +3
    MessageBox MB_ICONSTOP|MB_OK "检测到正在刷写 Neos75 屏幕固件或处于重启静默保护期。为防止损坏设备，请等待刷写完成后再安装或卸载。" /SD IDOK
    Abort
  DetailPrint "正在关闭 ${PRODUCT_NAME}…"
  nsExec::Exec `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -Command "$$d = '$INSTDIR\'; $$exe = Join-Path '$INSTDIR' '${APP_EXECUTABLE_FILENAME}'; $$p = @(Get-Process | Where-Object { $$_.Path -and $$_.Path.StartsWith($$d, 'OrdinalIgnoreCase') }); if ($$p.Count -and (Test-Path -LiteralPath $$exe)) { try { Start-Process -FilePath $$exe -ArgumentList '--quit' -WindowStyle Hidden } catch {} }; for ($$i = 0; $$i -lt 20; $$i++) { $$p = @(Get-Process | Where-Object { $$_.Path -and $$_.Path.StartsWith($$d, 'OrdinalIgnoreCase') }); if (-not $$p.Count) { break }; Start-Sleep -Milliseconds 500 }; if ($$p.Count) { $$p | Stop-Process -Force -ErrorAction SilentlyContinue }"`
  Pop $0
  Sleep 200
!macroend
