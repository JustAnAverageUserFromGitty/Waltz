@echo off
title Waltz
cd /d "%~dp0"
set "TS=C:\Program Files\Tailscale\tailscale.exe"
set "PS=powershell -NoProfile -ExecutionPolicy Bypass -File"

:menu
cls
set "ADDR=(not set up yet - run start.bat)"
if exist "%TS%" (
  "%TS%" funnel status > "%TEMP%\tunes_addr.txt" 2>nul
  for /f "usebackq tokens=1" %%a in (`findstr /b "https://" "%TEMP%\tunes_addr.txt"`) do set "ADDR=%%a"
)
set "PWLINE=(no password yet - run start.bat)"
if exist PASSWORD.txt set /p PWLINE=<PASSWORD.txt
echo.
echo   ===================  WALTZ  ===================
echo.
curl -s -f -o nul -m 3 http://127.0.0.1:8765/api/ping && (
  echo     Status:    RUNNING
) || (
  echo     Status:    NOT RUNNING
)
set "VER=?"
set "VNOTE="
if exist VERSION (
  < VERSION (
    set /p VER=
    set /p VNOTE=
  )
)
echo     Version:   Waltz %VER%
if defined VNOTE echo                What's new: %VNOTE%
echo     Address:   %ADDR%
echo     %PWLINE%
echo.
echo   -----------------------------------------------
echo     1   Restart Waltz ^(also installs any new version^)
echo     2   Stop Waltz
echo     3   Show the log ^(what Waltz has been doing^)
echo     4   Open the Waltz folder
echo     5   Listen on this PC ^(opens the Waltz player^)
echo     6   Turn off the screen ^(Waltz keeps playing^)
echo     7   Put the Waltz app on the desktop and Start menu
echo     P   Put Waltz on a phone ^(shows a QR code to scan^)
echo     U   Update now ^(get the newest Waltz from GitHub^)
set "INOD="
echo "%~dp0" | findstr /i "\OneDrive" >nul && set "INOD=1"
if defined INOD echo     M   Move Waltz out of OneDrive ^(OneDrive is uploading all its songs^)
echo     R   Refresh
echo     Q   Close this window ^(Waltz keeps running^)
echo   -----------------------------------------------
set "PICK="
set /p PICK="  Type a number or letter, then press Enter: "
if not defined PICK goto menu
set "PICK=%PICK:~0,1%"
if "%PICK%"=="1" goto restart
if "%PICK%"=="2" goto stop
if "%PICK%"=="3" goto log
if "%PICK%"=="4" goto folder
if "%PICK%"=="5" goto openapp
if "%PICK%"=="6" goto screenoff
if "%PICK%"=="7" goto makeapp
if /i "%PICK%"=="Q" exit /b
if /i "%PICK%"=="U" goto update
if /i "%PICK%"=="P" (start "" "http://127.0.0.1:8765/setup" & goto menu)
if /i "%PICK%"=="M" if defined INOD goto move
goto menu

:update
set "KEY="
if exist "data\control.key" set /p KEY=<"data\control.key"
echo.
echo   Checking GitHub for a newer Waltz...
rem All on one line on purpose: this file may be replaced by the update while it runs.
(curl -s -m 200 -X POST -H "X-Tunes-Key: %KEY%" http://127.0.0.1:8765/api/control/update > "%TEMP%\waltz_update.txt" || echo   Waltz isn't running, so it can't update. Use option 1 to start it.> "%TEMP%\waltz_update.txt") & type "%TEMP%\waltz_update.txt" & echo. & findstr /c:"Restarting" "%TEMP%\waltz_update.txt" >nul && (ping -n 21 127.0.0.1 >nul) & pause & start "" "%~f0" & exit

:move
rem In a new window, and this one closes: this file moves along with the rest of the folder.
start "Moving Waltz" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0service\move.ps1"
exit

:makeapp
echo.
%PS% "%~dp0service\make_app.ps1"
echo.
pause
goto menu

:screenoff
echo.
echo   Turning off the screen. Move the mouse or press a key to turn it back on.
powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "%~dp0service\screen_off.ps1"
goto menu

:openapp
set "EDGE=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if not exist "%EDGE%" set "EDGE=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
if exist "%EDGE%" (start "" "%EDGE%" --app=http://127.0.0.1:8765/) else (start "" http://127.0.0.1:8765/)
goto menu

:folder
start "" explorer "%~dp0."
goto menu

:log
if not exist "data\tunes.log" (
  echo   No log yet.
  pause
  goto menu
)
start "" notepad "data\tunes.log"
goto menu

:restart
set "KEY="
if exist "data\control.key" set /p KEY=<"data\control.key"
echo.
curl -s -f -o nul -m 5 -X POST -H "X-Tunes-Key: %KEY%" http://127.0.0.1:8765/api/control/restart && (
  echo   Restarting and updating... this takes about 30 seconds.
) || (
  echo   Starting Waltz. If Windows asks for permission, click Yes.
  %PS% "%~dp0service\start.ps1"
)
call :waitup
goto menu

:stop
echo.
echo   Stopping Waltz. If Windows asks for permission, click Yes.
echo   ^(It starts again when the PC restarts, or with option 1.^)
%PS% "%~dp0service\stop.ps1"
ping -n 3 127.0.0.1 >nul
goto menu

:waitup
rem wait up to ~90 seconds for Waltz to answer
for /l %%i in (1,1,30) do (
  ping -n 4 127.0.0.1 >nul
  curl -s -f -o nul -m 2 http://127.0.0.1:8765/api/ping && exit /b
)
echo   Waltz is taking a while to start - check the log ^(option 3^).
pause
exit /b
