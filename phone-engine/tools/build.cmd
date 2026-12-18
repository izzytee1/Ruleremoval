@echo off
setlocal
cd /d "%~dp0.."
dotnet build src\PhoneEngine\PhoneEngine.csproj -c Release
exit /b %errorlevel%
