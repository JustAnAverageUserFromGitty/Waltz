@echo off
rem Runs Tunes in the background (started by Windows Task Scheduler at boot).
rem Keeps it running: if Tunes stops for any reason, it updates yt-dlp and starts again.
cd /d "%~dp0.."
if not exist data mkdir data
if exist "service\env.bat" call "service\env.bat"
set "TUNES_SERVICE=1"
set "PYTHONIOENCODING=utf-8"
:loop
for %%F in ("data\tunes.log") do if %%~zF GTR 5000000 move /y "data\tunes.log" "data\tunes.old.log" >nul
echo [%date% %time%] Updating yt-dlp... >> "data\tunes.log"
".venv\Scripts\python.exe" -m pip install -q --upgrade -r requirements.txt >> "data\tunes.log" 2>&1
echo [%date% %time%] Starting Tunes >> "data\tunes.log"
".venv\Scripts\python.exe" -u server.py >> "data\tunes.log" 2>&1
echo [%date% %time%] Tunes stopped - starting again in 10 seconds >> "data\tunes.log"
ping -n 11 127.0.0.1 >nul
goto loop
