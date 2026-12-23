@echo off
title PC Monitor
cd /d "%~dp0"

rem ---- Python + psutil ----
rem (really run it: Windows has a fake "python" that only opens the Microsoft Store)
python -c "" >nul 2>&1
if errorlevel 1 (
  echo Python is not installed. Get it from https://www.python.org/downloads/
  echo  or run:  winget install Python.Python.3.12
  pause & exit /b 1
)
python -c "import psutil" >nul 2>&1
if errorlevel 1 (
  echo Installing psutil ^(one time^)...
  python -m pip install --quiet psutil
)
rem Optional extras for the Controls tab: volume slider + "Now playing"
python -c "import pycaw, winrt.windows.media.control" >nul 2>&1
if errorlevel 1 (
  echo Installing extras for the Controls tab ^(one time, optional^)...
  python -m pip install --quiet pycaw winrt-Windows.Media.Control winrt-Windows.Foundation >nul 2>&1
)

rem ---- Optional: USB link, if adb is installed and a phone is plugged in ----
set "ADB="
for /f "delims=" %%A in ('where adb 2^>nul') do if not defined ADB set "ADB=%%A"
if not defined ADB if exist "%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe" set "ADB=%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"
if not defined ADB for /d %%D in ("%LOCALAPPDATA%\Microsoft\WinGet\Packages\Google.PlatformTools*") do if exist "%%D\platform-tools\adb.exe" set "ADB=%%D\platform-tools\adb.exe"
rem server.py makes the link once it knows its port (in the background, so stuck USB can't block it).
set "PCMON_ADB=%ADB%"

python server.py %*
pause
