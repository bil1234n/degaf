@echo off
REM Start the Degaf API on all interfaces (so phones on your Wi-Fi can reach it)
cd /d %~dp0
call .venv\Scripts\activate.bat
python manage.py runserver 0.0.0.0:8000
