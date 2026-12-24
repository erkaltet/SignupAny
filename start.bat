@echo off
REM Signup Bot - all in one (Windows). Double-click me.
cd /d %~dp0
python -m pip install -r requirements.txt
python -m playwright install chromium
python app.py
pause
