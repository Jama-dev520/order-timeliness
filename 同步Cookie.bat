@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0"
echo ================================================
echo   仅同步 cookie（Chrome 需是调试模式）
echo ================================================
echo.
python sync_cookie.py %*
echo.
pause
