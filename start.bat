@echo off
title Waltz
cd /d "%~dp0"
set "TS=C:\Program Files\Tailscale\tailscale.exe"
set "PY=python"
rem Lets this window find programs that winget just installed (like Deno).
set "PATH=%PATH%;%LOCALAPPDATA%\Microsoft\WinGet\Links"

rem ---------- Python ----------
python --version >nul 2>nul || (
  if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
    set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
  ) else (
    echo Installing Python, one time only...
    winget install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements -h
    set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
  )
)

rem ---------- Tailscale: gives Waltz an internet address ----------
if not exist "%TS%" (
  echo Installing Tailscale, one time only. If Windows asks, click Yes.
  winget install -e --id Tailscale.Tailscale --accept-source-agreements --accept-package-agreements -h
  timeout /t 8 /nobreak >nul
)
if not exist "%TS%" (
  echo Tailscale didn't install. Get it from tailscale.com, then run start.bat again.
  pause
  exit /b
)
"%TS%" status >nul 2>nul || (
  echo.
  echo ============================================================
  echo  ONE TIME ONLY: sign in to Tailscale.
  echo  Ctrl+click the link below, sign in with Google, Microsoft
  echo  or Apple, then come back to this window.
  echo ============================================================
  "%TS%" up
)

rem ---------- Waltz ----------
if not exist .venv (echo First-time setup, this takes a few minutes... & "%PY%" -m venv .venv)
call .venv\Scripts\activate.bat
echo Updating yt-dlp and friends...
python -m pip install -q --upgrade pip >nul
python -m pip install -q --upgrade -r requirements.txt || echo (Some updates will finish the next time Waltz restarts.)
where deno >nul 2>nul || (echo Installing Deno, which yt-dlp needs for YouTube... & winget install -e --id DenoLand.Deno --accept-source-agreements --accept-package-agreements -h)

rem ---------- Password (made on first run, saved in PASSWORD.txt) ----------
python server.py --init

rem ---------- Icon for the desktop shortcut ----------
python -c "from PIL import Image; Image.open(r'static\icon.png').save(r'service\waltz.ico', sizes=[(256,256),(64,64),(48,48),(32,32),(16,16)])" 2>nul

echo.
echo ONE TIME ONLY: if a link appears below, Ctrl+click it and click Enable.
"%TS%" funnel --bg 8765

rem ---------- Run Waltz in the background ----------
echo.
echo Setting Waltz up to run in the background.
echo When Windows asks "Do you want to allow this app to make changes", click Yes.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0service\install.ps1"
echo Starting...
for /l %%i in (1,1,30) do (
  ping -n 4 127.0.0.1 >nul
  curl -s -f -o nul -m 2 http://127.0.0.1:8765/api/ping && goto running
)
echo.
echo The background service didn't start, so Waltz will run in this window instead.
echo Keep this window open. (Send a photo of this window to get it fixed.)
python server.py
pause
exit /b

:running
echo.
echo ============================================================
echo  Waltz is running in the background. You can close this window.
echo.
echo  Your Waltz address - open the https:// link on your iPhone:
"%TS%" funnel status
type PASSWORD.txt
echo.
echo  On your desktop and in the Start menu:
echo    "Waltz"          - listen on this PC
echo    "Waltz Control"  - check on it, restart it, see your password
echo.
echo  NOW YOUR IPHONE: a page with a QR code opens. Point the iPhone's
echo  Camera at it and tap the link. Log in with the password above.
echo  ^(To see it again later: Waltz Control, option P.^)
echo ============================================================
start "" "http://127.0.0.1:8765/setup"
pause
