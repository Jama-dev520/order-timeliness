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
  echo [X] 没找到 chrome.exe，请把 Chrome 装到默认路径再跑
  pause
  exit /b 1
)

rem ---- 找 python ----
set "PY="
where python >nul 2>&1 && set "PY=python"
if "!PY!"=="" (
  where py >nul 2>&1 && set "PY=py"
)
if "!PY!"=="" (
  echo [X] 没找到 python，请确认已加入 PATH
  pause
  exit /b 1
)
echo [=] 用解释器：!PY!
echo.

netstat -ano | findstr /R /C:":!PORT!.*LISTENING" >nul 2>&1
if not errorlevel 1 (
  echo [=] 端口 !PORT! 已在监听，直接用那个 Chrome
  goto LOGIN
)

if not exist "!PROFILE!" mkdir "!PROFILE!"

echo 正在起专用 Chrome（调试端口 !PORT!）...
echo   配置目录：!PROFILE!
echo   这是独立配置，不会动你日常用的 Chrome，两个可以同时开
echo.
start "" "!CHROME!" --remote-debugging-port=!PORT! --user-data-dir="!PROFILE!" --no-first-run --no-default-browser-check "https://sso-portal-hk.orangeconnex.com"

set /a WAITN=0
:WAITPORT
netstat -ano | findstr /R /C:":!PORT!.*LISTENING" >nul 2>&1
if not errorlevel 1 goto LOGIN
set /a WAITN+=1
if !WAITN! GEQ 25 (
  echo.
  echo [X] 调试端口 25 秒没起来，同步终止
  echo     Chrome 版本太旧或公司策略限制了调试端口，装个新版 Chrome：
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
echo   第 2 步  登进去、看到后台首页后，回到这个黑窗口按回车
echo ================================================
echo.
echo   现在等待你登录 —— 登录完按回车就开始同步
echo.
pause
echo.
echo 正在同步 cookie ...
echo.
%PY% sync_cookie.py
set RC=!errorlevel!
echo.
if not "!RC!"=="0" (
  echo [X] 同步失败（退出码 !RC!），看上面报错。常见原因：
  echo     1. Chrome 里还没真正登录进后台 —— 重开 bat 再登一次
  echo     2. 端口 !PORT! 被别的程序占着 —— 关掉那个程序
  echo     3. 网络连不上 OC 接口 —— 确认能打开后台页面
) else (
  echo [OK] 同步完成，cookie 已写入 .env 和 GitHub Secret
  echo      有效期 24 小时，明天这个时候再来一次
)
echo.
pause
