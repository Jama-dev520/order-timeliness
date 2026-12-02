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

rem ---- 找 python：必须能 import playwright ----
rem 注意 where python 可能命中 Microsoft Store 的假 python
rem （AppInstallerPythonRedirector.exe），它什么都不执行就返回 0，
rem 会让「同步」看起来成功。所以逐个试 + 真跑一次 import 才算数。
set "PY="
call :TRYPY "%~dp0.venv\Scripts\python.exe"
for /d %%D in ("%USERPROFILE%\.workbuddy\binaries\python\versions\*") do (
  if not defined PY call :TRYPY "%%~D\python.exe"
)
for /f "delims=" %%P in ('where python 2^>nul') do (
  if not defined PY call :TRYPY "%%P"
)
for /f "delims=" %%P in ('where py 2^>nul') do (
  if not defined PY call :TRYPY "%%P"
)
if not defined PY (
  echo [X] 没找到装了 playwright 的 python
  echo     装一个：https://www.python.org/downloads/
  echo     然后执行：python -m pip install playwright requests openpyxl
  pause
  exit /b 1
)
echo [=] 解释器：!PY!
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
  echo     新版 Chrome 才能开调试端口：https://www.google.com/chrome/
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
for %%F in (".env") do set "MT0=%%~tF"
echo 正在同步 cookie ...
echo.
"!PY!" sync_cookie.py
set RC=!errorlevel!
for %%F in (".env") do set "MT1=%%~tF"
echo.
if not "!RC!"=="0" (
  echo [X] 同步失败（退出码 !RC!），看上面报错。常见原因：
  echo     1. Chrome 里还没真正登录进后台 —— 重开 bat 再登一次
  echo     2. 端口 !PORT! 被别的程序占着 —— 关掉那个程序
  echo     3. 网络连不上 OC 接口 —— 确认能打开后台页面
) else (
  if "!MT0!"=="!MT1!" (
    echo [X] 命令跑完了但 .env 没变化 —— 同步其实没生效
    echo     多半是 python 解释器不对，把上面 [=] 解释器那行发我
  ) else (
    echo [OK] 同步完成，cookie 已写入 .env 和 GitHub Secret
    echo      有效期 24 小时，明天这个时候再来一次
  )
)
echo.
pause
exit /b 0

:TRYPY
if defined PY goto :eof
if not exist "%~1" goto :eof
"%~1" -c "import playwright,requests,openpyxl" >nul 2>&1
if errorlevel 1 goto :eof
set "PY=%~1"
goto :eof
