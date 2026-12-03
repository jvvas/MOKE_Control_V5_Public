@echo off
setlocal EnableExtensions
cd /d "%~dp0\..\.."
title Build Amity MOKE Control V5 Installer

where powershell.exe >nul 2>nul
if errorlevel 1 (
  echo Windows PowerShell was not found.
  goto :FAILED
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0build_installer_v5.ps1"
if errorlevel 1 goto :FAILED

echo.
echo Installer build complete.
echo See dist\installer\Amity_MOKE_Control_V5_Setup.exe
pause
exit /b 0

:FAILED
echo.
echo The V5 installer build failed. Read the message above before retrying.
pause
exit /b 1
