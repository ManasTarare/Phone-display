@echo off
rem Lets the phone reach PC Monitor over Wi-Fi: allows TCP port 8765 (and its two spares, 18765 and 28765)
rem from your local network only. Replaces the rule made by older versions.
rem Run once. Windows will ask for administrator permission.
net session >nul 2>&1
if errorlevel 1 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0network.ps1" -Fix
echo.
echo To remove it later (admin PowerShell):
echo   Remove-NetFirewallRule -DisplayName 'PC Monitor (local network)'
pause
