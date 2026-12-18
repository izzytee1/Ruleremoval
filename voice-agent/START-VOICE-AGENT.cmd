@echo off
setlocal EnableExtensions
cd /d "%~dp0"
call "%~dp0SETUP-VOICE-AGENT.cmd"
if errorlevel 2 exit /b 2
if errorlevel 1 exit /b 1
echo.
echo Starting Forge voice helper on http://127.0.0.1:8796
echo Close this window to stop it. Crashes are restarted automatically.
:restart
".venv\Scripts\python.exe" forge_voice.py
set "EXIT_CODE=%ERRORLEVEL%"
if "%EXIT_CODE%"=="0" exit /b 0
echo [voice-helper] exited with code %EXIT_CODE%. Restarting in 5 seconds...
timeout /t 5 /nobreak >nul
goto restart
