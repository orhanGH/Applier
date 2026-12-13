@echo off
setlocal
pushd "%~dp0"
call "%~dp0Setup-Applier.cmd"
if errorlevel 1 (
  popd
  exit /b 1
)
if not defined APPLIER_WSL_DISTRO set "APPLIER_WSL_DISTRO=Ubuntu"
set "applier_listen_port=8767"
set "applier_environment=production"
if /i "%~1"=="synthetic" (
  set "applier_listen_port=8768"
  set "applier_environment=synthetic"
)
if defined APPLIER_PORT set "applier_listen_port=%APPLIER_PORT%"
set "applier_url=http://127.0.0.1:%applier_listen_port%/"
set "applier_powershell=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
set "applier_chrome=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not exist "%applier_chrome%" set "applier_chrome=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
if not exist "%applier_chrome%" set "applier_chrome=%LocalAppData%\Google\Chrome\Application\chrome.exe"
set "applier_workspace="
for /f %%I in ('call "%applier_powershell%" -NoProfile -Command "wsl.exe --distribution $env:APPLIER_WSL_DISTRO -- bash scripts/setup.sh --workspace-id"') do set "applier_workspace=%%I"
if not defined applier_workspace (
  echo Could not identify the Applier workspace in WSL.
  popd
  pause
  exit /b 1
)
"%applier_powershell%" -NoProfile -Command "try { $health = Invoke-RestMethod -TimeoutSec 2 ($env:applier_url + 'api/health') } catch { exit 1 }; if ($health.workspace -ne $env:applier_workspace -or $health.environment -ne $env:applier_environment) { exit 2 }; exit 0"
if errorlevel 2 (
  echo Port %applier_listen_port% is in use by another dashboard. Select a different APPLIER_PORT or close that dashboard.
  popd
  pause
  exit /b 1
)
if not errorlevel 1 (
  if exist "%applier_chrome%" (start "" "%applier_chrome%" "%applier_url%") else (start "" "%applier_url%")
  popd
  exit /b 0
)
start "" /min "%applier_powershell%" -NoProfile -Command "for ($i=0; $i -lt 30; $i++) { try { $health = Invoke-RestMethod -TimeoutSec 2 ($env:applier_url + 'api/health'); if ($health.workspace -eq $env:applier_workspace -and $health.environment -eq $env:applier_environment) { if (Test-Path -LiteralPath $env:applier_chrome) { Start-Process -FilePath $env:applier_chrome -ArgumentList $env:applier_url } else { Start-Process $env:applier_url }; break } } catch {}; Start-Sleep -Seconds 1 }"
"%applier_powershell%" -NoProfile -Command "$applierArgs = @('--port', $env:applier_listen_port); if ($env:applier_environment -eq 'synthetic') { $applierArgs += '--synthetic' }; wsl.exe --distribution $env:APPLIER_WSL_DISTRO -- .venv/bin/python -m scripts.dashboard @applierArgs; if ($LASTEXITCODE -ne 0) { exit 1 }"
set "applier_result=%ERRORLEVEL%"
popd
if not "%applier_result%"=="0" pause
exit /b %applier_result%
