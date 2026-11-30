@echo off
chcp 936 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"
set PORT=9222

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
  echo [=] 调试端口 !PORT! 已在监听，复用当前 Chrome
  goto LOGIN
)

tasklist /FI "IMAGENAME eq chrome.exe" 2>nul | findstr /I /C:"chrome.exe" >nul
if errorlevel 1 goto START

echo [注意] Chrome 正在运行，但没开调试端口。
echo     需要重启一次 Chrome 才能读取登录态（重开会自动恢复标签页）。
echo.
set "ANS="
set /p "ANS=现在自动重启 Chrome ？[Y=重启 其它=取消] "
if /I not "!ANS!"=="Y" goto CANCEL
echo 正在关闭 Chrome ...
taskkill /IM chrome.exe /F >nul 2>&1
ping -n 4 127.0.0.1 >nul

:START
echo 正在启动 Chrome（调试端口 !PORT!）...
start "" "!CHROME!" --remote-debugging-port=!PORT!

set /a WAITN=0
:WAITPORT
netstat -ano | findstr /R /C:":!PORT!.*LISTENING" >nul 2>&1
if not errorlevel 1 goto LOGIN
set /a WAITN+=1
if !WAITN! GEQ 20 (
  echo.
  echo [X] 调试端口 20 秒内没起来，同步中止。
  echo     可能原因：Chrome 策略限制调试端口，或启动参数没生效。
  pause
  exit /b 1
)
ping -n 2 127.0.0.1 >nul
goto WAITPORT

:CANCEL
echo.
echo 已取消。请手动完全退出 Chrome 后再运行本文件。
pause
exit /b 1

:LOGIN
echo.
echo ================================================
echo   第 1 步  在弹出的 Chrome 里登录 OC 后台
echo   第 2 步  登录好了回到本窗口按回车
echo ================================================
echo.
pause >nul
echo 正在同步 cookie ...
echo.
python sync_cookie.py
echo.
pause
