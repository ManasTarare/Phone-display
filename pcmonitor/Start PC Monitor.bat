@echo off
title PC Monitor
cd /d "%~dp0"

rem ---- Python + psutil ----
where python >nul 2>&1
if errorlevel 1 (
  echo Python is not installed. Get it from https://www.python.org/downloads/
  echo  or run:  winget install Python.Python.3.12
  pause & exit /b 1
)
python -c "import psutil" >nul 2>&1
if errorlevel 1 (
  echo Installing psutil ^(one time^)...
  python -m pip install --quiet -r requirements.txt
)

rem ---- Optional: USB link, if adb is installed and a phone is plugged in ----
set "ADB="
for /f "delims=" %%A in ('where adb 2^>nul') do if not defined ADB set "ADB=%%A"
if not defined ADB if exist "%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe" set "ADB=%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"
if not defined ADB for /d %%D in ("%LOCALAPPDATA%\Microsoft\WinGet\Packages\Google.PlatformTools*") do if exist "%%D\platform-tools\adb.exe" set "ADB=%%D\platform-tools\adb.exe"
if defined ADB (
  "%ADB%" reverse tcp:8765 tcp:8765 >nul 2>&1 && echo USB phone linked.
)

python server.py %*
pause
