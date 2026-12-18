@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0wa-accounts.ps1" add
timeout /t 3 >nul
