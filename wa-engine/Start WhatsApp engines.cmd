@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0wa-accounts.ps1" start-all
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0wa-accounts.ps1" open
timeout /t 3 >nul
