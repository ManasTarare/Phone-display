@echo off
rem Phone can't find this PC? This says what is blocking it. It only looks; it changes nothing.
title PC Monitor connection check
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0network.ps1"
pause
