@echo off
setlocal
cd /d "%~dp0.."
dotnet test tests\PhoneEngine.Tests\PhoneEngine.Tests.csproj -c Release
exit /b %errorlevel%
