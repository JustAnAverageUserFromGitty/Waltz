@echo off
cd /d "%~dp0"
call .venv\Scripts\activate.bat
echo Set a new password for Waltz. (Every device will be logged out.)
python -c "import server; server.set_password()"
set "KEY="
if exist "data\control.key" set /p KEY=<"data\control.key"
curl -s -f -o nul -m 5 -X POST -H "X-Tunes-Key: %KEY%" http://127.0.0.1:8765/api/control/restart && echo Waltz is restarting with the new password.
pause
