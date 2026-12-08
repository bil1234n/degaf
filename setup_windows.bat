@echo off
REM ---------------------------------------------------------------
REM  Degaf backend - first-time setup on Windows
REM  Requires: Python 3.11+ and PostgreSQL running locally.
REM  Create the database first (psql or pgAdmin):
REM     CREATE USER degaf WITH PASSWORD 'degaf' CREATEDB;
REM     CREATE DATABASE degaf OWNER degaf;
REM ---------------------------------------------------------------
cd /d %~dp0
if not exist .venv (
  python -m venv .venv
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt
if not exist .env copy .env.example .env
python manage.py migrate
python manage.py seed_demo
echo.
echo Setup complete. Start the API with:  run_windows.bat
pause
