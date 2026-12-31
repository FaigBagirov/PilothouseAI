@echo off
rem Double-click installer: runs install.ps1 with PowerShell, for this script only (the machine's execution policy is not changed).
rem Arguments are passed on, e.g.  install.cmd -NonInteractive -Litellm no
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set RC=%ERRORLEVEL%
if "%~1"=="" if not "%PILOTHOUSE_NO_PAUSE%"=="1" (
  echo.
  pause
)
exit /b %RC%
