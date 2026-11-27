@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\bootstrap.ps1"
set "LEDGER_EXIT=%ERRORLEVEL%"
echo.
pause
exit /b %LEDGER_EXIT%
