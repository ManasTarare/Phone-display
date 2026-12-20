@echo off
rem Lets the phone reach PC Monitor over Wi-Fi: allows TCP port 8765 from your local network only.
rem Run once. Windows will ask for administrator permission.
net session >nul 2>&1
if errorlevel 1 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
powershell -NoProfile -Command ^
  "if (Get-NetFirewallRule -DisplayName 'PC Monitor (port 8765, local network)' -ErrorAction SilentlyContinue) { 'Rule already exists.' } else { New-NetFirewallRule -DisplayName 'PC Monitor (port 8765, local network)' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8765 -RemoteAddress LocalSubnet -Profile Any | Out-Null; 'Firewall rule added.' }"
echo.
echo To remove it later (admin PowerShell):
echo   Remove-NetFirewallRule -DisplayName 'PC Monitor (port 8765, local network)'
pause
