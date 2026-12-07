@echo off
cd /d "%~dp0"
call .venv\Scripts\activate.bat
python export_mp3.py
pause
