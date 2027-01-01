@echo off
rem Startet Nova und oeffnet die Oberflaeche in Google Chrome.
rem Liegen Modelle und persoenliche Daten in einem anderen Ordner als windows\daten, nennt ihn lokal.cmd, siehe lokal.beispiel.cmd.
cd /d "%~dp0"
title Nova
if exist "%~dp0lokal.cmd" call "%~dp0lokal.cmd"
if not exist ".venv\Scripts\python.exe" (
  echo Die Python-Umgebung fehlt. Wie sie eingerichtet wird, steht in README.md.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -X utf8 -m agent %*
if errorlevel 1 pause
