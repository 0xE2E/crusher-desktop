@echo off
setlocal
rem ============================================================
rem  Skullcandy Desktop Companion - Windows launcher
rem  First run: creates .venv, installs dependencies, remembers
rem  your headphones' address. Later runs just start the app.
rem ============================================================
cd /d "%~dp0"

rem --- find a Python 3 ---
set "PY="
where py >nul 2>nul && set "PY=py"
if defined PY goto pyfound
where python >nul 2>nul && set "PY=python"
if defined PY goto pyfound
echo [x] Python not found.
echo     Install Python 3.10+ from https://www.python.org/downloads/
echo     and tick "Add python.exe to PATH" during setup.
pause
exit /b 1
:pyfound

rem --- private environment ---
set "VPY=.venv\Scripts\python.exe"
if exist "%VPY%" goto venvok
echo Creating a private Python environment ...
"%PY%" -m venv .venv 1>nul 2>nul
if exist "%VPY%" goto venvok
echo [x] Could not create .venv (Python 3.10+ required).
pause
exit /b 1
:venvok

rem --- dependencies ---
"%VPY%" -c "import bleak, webview, pystray, sounddevice" 2>nul && (goto depsok)
echo Installing dependencies ...
"%VPY%" -m pip install --quiet --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo [x] Dependency install failed. Check your internet connection.
  pause
  exit /b 1
)
:depsok

rem --- launch without a console window (finds the paired headset by itself) ---
start "" ".venv\Scripts\pythonw.exe" "%~dp0EvoCompanion.pyw"
