@echo off
title PC Monitor
cd /d "%~dp0"
set ADB=%LOCALAPPDATA%\Microsoft\WinGet\Packages\Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe\platform-tools\adb.exe
echo If the phone is plugged in by USB, linking it (otherwise this is skipped)...
"%ADB%" reverse tcp:8765 tcp:8765 >nul 2>&1 && echo   USB linked: on the phone open http://localhost:8765
echo.
echo Wi-Fi: phone and PC must be on the same Wi-Fi / hotspot.
echo Open the link below on the phone (bookmark it):
echo.
echo Keep this window open. Close it to stop the monitor.
echo.
python server.py --wifi
pause
