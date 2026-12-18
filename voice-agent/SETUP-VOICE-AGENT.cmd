@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"
where py >nul 2>&1
if errorlevel 1 (
  echo ERROR: Python launcher 'py' was not found. Install Python 3.12+ from python.org.
  exit /b 1
)
for /f "tokens=*" %%V in ('py -3 --version 2^>^&1') do set "PY_VERSION=%%V"
echo [setup] !PY_VERSION!
if not exist ".env" (
  copy /Y ".env.example" ".env" >nul
  echo Created .env. Leave GROQ_API_KEY blank for local recognition, or add an authorized test key, then run this file again.
  start "Forge voice helper configuration" notepad.exe "%~dp0.env"
  exit /b 2
)
if not exist ".venv\Scripts\python.exe" (
  echo [setup] Creating virtual environment...
  py -3 -m venv .venv
  if errorlevel 1 (echo ERROR: Could not create .venv.& exit /b 1)
)
echo [setup] Installing helper dependencies...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 (echo ERROR: pip upgrade failed. Check network/proxy.& exit /b 1)
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (echo ERROR: dependency installation failed.& exit /b 1)
".venv\Scripts\python.exe" -c "import numpy, sounddevice; print('Python audio imports: OK')"
if errorlevel 1 (echo ERROR: audio dependencies did not import.& exit /b 1)
echo [setup] Complete.
exit /b 0
