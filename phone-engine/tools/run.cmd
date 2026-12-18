@echo off
setlocal
cd /d "%~dp0.."
dotnet run --project src\PhoneEngine\PhoneEngine.csproj -c Release -- %*
exit /b %errorlevel%
