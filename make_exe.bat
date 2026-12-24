@echo off
REM Build SignupBot.exe (Windows only - double-click me on your Windows PC).
cd /d %~dp0
setlocal

REM Find Python: try "python" first, then the "py" launcher.
set PY=
python --version >nul 2>&1 && set PY=python
if not defined PY py --version >nul 2>&1 && set PY=py
if not defined PY (
  echo.
  echo Python was not found on this PC.
  echo Install it from https://www.python.org/downloads/
  echo IMPORTANT: tick "Add python.exe to PATH" during install.
  echo Then double-click this file again.
  echo.
  pause
  exit /b 1
)
echo Using: %PY%
%PY% --version

echo.
echo [1/3] Installing Playwright + PyInstaller...
%PY% -m pip install --upgrade pip
%PY% -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto :fail

echo.
echo [2/3] Installing Chromium for Playwright...
%PY% -m playwright install chromium
if errorlevel 1 goto :fail

echo.
echo [3/3] Building SignupBot.exe (this can take a few minutes)...
%PY% -m PyInstaller --onefile --windowed --name SignupBot --collect-all playwright app.py
if errorlevel 1 goto :fail

echo.
echo ============================================
echo  DONE:  dist\SignupBot.exe
echo  Double-click it to open the Signup Bot window.
echo ============================================
echo Note: the .exe uses your installed Chrome if you have it,
echo otherwise the Chromium Playwright just installed on this PC.
echo.
pause
exit /b 0

:fail
echo.
echo Something failed above. Screenshot this window and send it to Muse.
echo.
pause
exit /b 1
