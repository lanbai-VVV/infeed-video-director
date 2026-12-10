@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1"
set "installExit=%errorlevel%"
if not "%installExit%"=="0" echo Installation could not finish.
pause
exit /b %installExit%