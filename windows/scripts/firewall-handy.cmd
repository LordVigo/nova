@echo off
rem Erlaubt Smartphones im eigenen Netzwerk den Zugang zu Nova: auf Port 8443, und unter seinem Namen finden sie den PC. Windows fragt vorher um Erlaubnis.
rem Hat Windows eingehende Verbindungen zu diesem Python frueher gesperrt, wird diese Sperre ausgeschaltet.
rem Rueckgaengig machen: firewall-handy.cmd entfernen
setlocal
cd /d "%~dp0.."
title Nova: Firewall
rem Ohne Anfuehrungszeichen um das Programm: Sonst streicht cmd das erste und das letzte der ganzen Zeile, und der Aufruf misslingt.
set "AGENT_PROGRAM="
for /f "usebackq delims=" %%p in (`.venv\Scripts\python.exe -c "import sys; print(sys._base_executable)"`) do set "AGENT_PROGRAM=%%p"
if not defined AGENT_PROGRAM (
  echo Die Python-Umgebung fehlt. Richte Nova zuerst mit scripts\einrichten.sh ein.
  pause
  exit /b 1
)
set "AGENT_SCRIPT=%~dp0firewall-handy.ps1"
set "AGENT_MODE=%~1"
powershell -NoProfile -Command "try { $q = [char]34; $p = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -WindowStyle Hidden -ArgumentList ('-NoProfile -ExecutionPolicy Bypass -File ' + $q + $env:AGENT_SCRIPT + $q + ' -Program ' + $q + $env:AGENT_PROGRAM + $q + ' -Mode ' + $q + $env:AGENT_MODE + $q); exit $p.ExitCode } catch { exit 1223 }"
if errorlevel 1223 (
  echo Abgebrochen, es wurde nichts geaendert.
) else if errorlevel 1 (
  echo Das hat nicht geklappt. Starte das Skript noch einmal.
) else (
  echo Erledigt.
)
pause
