@echo off
setlocal EnableExtensions
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (echo ERROR: .venv missing. Run SETUP-VOICE-AGENT.cmd first.& exit /b 1)
echo Forge voice helper diagnostics
echo =============================
echo Folder: %CD%
for /f "tokens=*" %%V in ('".venv\Scripts\python.exe" --version 2^>^&1') do echo Python: %%V
if exist ".env" (echo .env: OK) else (echo .env: MISSING)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0VOICE-DIAGNOSTICS.ps1"
echo Audio devices:
".venv\Scripts\python.exe" -c "import sounddevice as sd; print(sd.query_devices())"
if errorlevel 1 echo WARNING: Could not enumerate audio devices.
echo Check complete. No CRM action, call or message was sent.
pause
