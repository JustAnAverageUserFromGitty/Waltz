@echo off
rem ======================================================================
rem  Install Waltz: the only file you need. Double-click it.
rem  It downloads Waltz from GitHub into a "Tunes" folder in your user
rem  folder (outside OneDrive), then sets everything up in this window.
rem  Waltz is open source (MIT): everything it runs is in that folder.
rem ======================================================================
setlocal
title Install Waltz
set "REPO=JustAnAverageUserFromGitty/Waltz"
set "DEST=%USERPROFILE%\Tunes"
echo.
echo   ===================  INSTALL WALTZ  ===================
echo.
echo   Waltz goes in:  %DEST%
echo   Everything happens in this window. It takes a few minutes.
echo.

if exist "%DEST%\server.py" (
  echo   Waltz is already here. Checking its setup again...
  goto setup
)
if exist "%DEST%\*" (
  dir /b /a "%DEST%" | findstr "." >nul && set "DEST=%USERPROFILE%\Waltz"
)
if exist "%DEST%\server.py" goto setup
if exist "%DEST%\*" (
  dir /b /a "%DEST%" | findstr "." >nul && (
    echo   There are already other files in %USERPROFILE%\Tunes and %DEST%.
    echo   Rename one of those folders, then run this again.
    pause
    exit /b 1
  )
)

echo   Downloading Waltz from GitHub...
set "TMPD=%TEMP%\waltz_install_%RANDOM%%RANDOM%"
mkdir "%TMPD%" || goto failed
curl -fsSL -o "%TMPD%\waltz.zip" "https://codeload.github.com/%REPO%/zip/refs/heads/main" || goto failed
tar -xf "%TMPD%\waltz.zip" -C "%TMPD%" || goto failed
set "SRC="
for /d %%D in ("%TMPD%\*") do set "SRC=%%D"
if not defined SRC goto failed
mkdir "%DEST%" 2>nul
robocopy "%SRC%" "%DEST%" /E /NFL /NDL /NJH /NJS /NP >nul
if not exist "%DEST%\start.bat" goto failed
rd /s /q "%TMPD%" 2>nul
echo   Downloaded.
echo.

:setup
rem The rest is Waltz's own setup (start.bat): Python, yt-dlp, Tailscale, your password,
rem and running in the background. It continues in this same window.
call "%DEST%\start.bat"
exit /b

:failed
echo.
echo   Couldn't download Waltz. Check the internet connection and try again.
echo   (Or get it by hand: https://github.com/%REPO% , Code, Download ZIP.)
if defined TMPD rd /s /q "%TMPD%" 2>nul
pause
exit /b 1
