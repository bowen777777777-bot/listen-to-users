@echo off
setlocal
chcp 65001 >nul
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0启动.ps1" %*
set "taskExitCode=%ERRORLEVEL%"
if /I not "%~1"=="-CheckOnly" pause
exit /b %taskExitCode%
