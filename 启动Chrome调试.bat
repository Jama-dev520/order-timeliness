@echo off
setlocal enabledelayedexpansion
set PORT=9222

set "CHROME="
for %%P in (
  "%ProgramFiles%\Google\Chrome\Application\chrome.exe"
  "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
  "%LocalAppData%\Google\Chrome\Application\chrome.exe"
) do if exist %%P set "CHROME=%%~P"

if "!CHROME!"=="" (
  echo [X] 没找到 chrome.exe，请把本文件里的路径改成你的 Chrome
  pause
  exit /b 1
)

tasklist /FI "IMAGENAME eq chrome.exe" | find /I "chrome.exe" >nul
if not errorlevel 1 (
  echo [!] Chrome 还在运行，调试端口开不起来。
  echo     请先完全退出 Chrome：任务栏右键 - 退出，或运行下面的命令
  echo         taskkill /IM chrome.exe
  echo     然后在 Chrome 里恢复标签页即可。
  pause
  exit /b 1
)

echo 正在启动 Chrome（调试端口 !PORT!）...
start "" "!CHROME!" --remote-debugging-port=!PORT!
echo.
echo 已启动。在里面登录 OC 后台，然后回到命令行运行：
echo     python sync_cookie.py
echo.
timeout /t 6 >nul
