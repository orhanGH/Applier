@echo off
setlocal
pushd "%~dp0"
if not defined APPLIER_WSL_DISTRO set "APPLIER_WSL_DISTRO=Ubuntu"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -Command "wsl.exe --distribution $env:APPLIER_WSL_DISTRO -- bash scripts/setup.sh; if ($LASTEXITCODE -ne 0) { exit 1 }"
set "applier_result=%ERRORLEVEL%"
popd
if not "%applier_result%"=="0" (
  echo Setup failed. Check WSL and Python prerequisites in README.md.
  pause
)
exit /b %applier_result%
