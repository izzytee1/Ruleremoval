@echo off
setlocal
cd /d "%~dp0.."
dotnet publish src\PhoneEngine\PhoneEngine.csproj -c Release -r win-x64 --self-contained false -o dist\win-x64
exit /b %errorlevel%
