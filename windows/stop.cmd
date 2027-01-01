@echo off
rem Beendet die laufende Nova und gibt ihren Speicher frei.
cd /d "%~dp0"
title Nova beenden
if exist "%~dp0lokal.cmd" call "%~dp0lokal.cmd"
".venv\Scripts\python.exe" -X utf8 -m agent --stop %*
if errorlevel 1 (
  pause
) else (
  "%SystemRoot%\System32\timeout.exe" /t 3 >nul
)
