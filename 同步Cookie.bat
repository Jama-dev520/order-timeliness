@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0"
echo ================================================
echo   仅同步 cookie（专用 Chrome 需已在运行）
echo ================================================
echo.
python sync_cookie.py %*
echo.
pause
