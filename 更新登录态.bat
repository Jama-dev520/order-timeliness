@echo off
chcp 936 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"
set PORT=9222
set "PROFILE=%~dp0.chrome-debug"

set "CHROME="
for %%P in (
  "%ProgramFiles%\Google\Chrome\Application\chrome.exe"
  "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
  "%LocalAppData%\Google\Chrome\Application\chrome.exe"
) do if exist %%P set "CHROME=%%~P"

if "!CHROME!"=="" (
  echo [X] 没找到 chrome.exe，请手动把本文件里的路径改成你的 Chrome
  pause
  exit /b 1
)

netstat -ano | findstr /R /C:":!PORT!.*LISTENING" >nul 2>&1
if not errorlevel 1 (
  echo [=] 调试端口 !PORT! 已在监听，复用已开的那个 Chrome
  goto LOGIN
)

if not exist "!PROFILE!" mkdir "!PROFILE!"

echo 正在启动专用 Chrome（调试端口 !PORT!）...
echo   配置目录：!PROFILE!
echo   这是独立配置，不会动你日常用的 Chrome，两个可以同时开。
echo.
start "" "!CHROME!" --remote-debugging-port=!PORT! --user-data-dir="!PROFILE!" --no-first-run --no-default-browser-check "https://sso-portal-hk.orangeconnex.com"

set /a WAITN=0
:WAITPORT
netstat -ano | findstr /R /C:":!PORT!.*LISTENING" >nul 2>&1
if not errorlevel 1 goto LOGIN
set /a WAITN+=1
if !WAITN! GEQ 25 (
  echo.
  echo [X] 调试端口 25 秒内没起来，同步中止。
  echo     若 Chrome 版本较新、或公司策略限制调试端口，可试试新版 Chrome：
  echo     https://www.google.com/chrome/
  pause
  exit /b 1
)
ping -n 2 127.0.0.1 >nul
goto WAITPORT

:LOGIN
echo.
echo ================================================
echo   第 1 步  在弹出的 Chrome 里登录 OC 后台
echo            https://sso-portal-hk.orangeconnex.com
echo   第 2 步  登录好了回到本窗口按【回车】
echo ================================================
echo.
echo   正在等待你登录 …… 现在按【回车】就开始同步
echo.
pause
echo 正在同步 cookie ...
echo.
python sync_cookie.py
echo.
pause
