"""Startet den Agenten und oeffnet die Oberflaeche, oder beendet einen laufenden.

    .venv/Scripts/python.exe -m agent [--port 8420] [--no-browser | --stop] [--handy-adresse 192.168.1.20] [--notizen ordner] [--config ordner]
"""

from __future__ import annotations

import argparse
import ctypes
import http.client
import json
import logging
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
import winreg
from ctypes import wintypes
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import BUILD, COOKIE, HOST, PORT, paths
from .paths import LOGS

_TERMINATE, _SYNCHRONIZE = 0x1, 0x100000
_kernel32 = ctypes.WinDLL("kernel32")
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

# Wer auf dem Port lauscht. Das Programm in .venv startet das eigentliche Python, deshalb zaehlt auch der Elternprozess.
_LISTENER = """
$found = Get-NetTCPConnection -State Listen -LocalAddress {host} -LocalPort {port} -ErrorAction SilentlyContinue | Select-Object -First 1
if ($found) {{
  $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($found.OwningProcess)"
  $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($process.ParentProcessId)"
  [Console]::OutputEncoding = [Text.Encoding]::UTF8
  @{{ id = $process.ProcessId; command = $process.CommandLine; programs = @($process.ExecutablePath, $parent.ExecutablePath) }} | ConvertTo-Json
}}
"""


def _open_browser(url: str) -> None:
    """Bevorzugt Google Chrome: Nur dort ist der Echo-Filter gut genug, um dem Agenten ins Wort zu fallen."""
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            chrome = winreg.QueryValue(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe")
        except OSError:
            continue
        if os.path.exists(chrome):  # Der Eintrag bleibt manchmal stehen, wenn Chrome entfernt wird.
            subprocess.Popen([chrome, url], close_fds=True)
            return
    webbrowser.open(url)


def _claim(port: int) -> socket.socket | None:
    """Den Port gleich belegen, damit auch bei einem doppelten Doppelklick nur ein Agent startet."""
    claimed = socket.socket()
    claimed.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        claimed.bind((HOST, port))
    except OSError:
        claimed.close()
        return None
    return claimed


def _open(request: str | urllib.request.Request) -> http.client.HTTPResponse:
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10)


def _session(url: str) -> tuple[str, str]:
    """Cookie und Kennung des laufenden Agenten. Leer, wenn keiner antwortet oder ein fremdes Programm den Port belegt."""
    try:
        with _open(url) as answer:
            cookie = answer.headers.get("set-cookie", "").partition(";")[0]
            return (cookie, answer.headers.get("x-agent-build", "")) if cookie.startswith(f"{COOKIE}=") else ("", "")
    except (OSError, ValueError, http.client.HTTPException):
        return "", ""


def _ask(url: str) -> int | None:
    """Den Agenten bitten, sich zu beenden. Liefert seinen Prozess, oder None, wenn er nicht antwortet oder das noch nicht kennt."""
    cookie, _ = _session(url)
    if not cookie:
        return None
    try:
        with _open(urllib.request.Request(f"{url}api/quit", b"", {"Cookie": cookie, "Origin": url.rstrip("/")}, method="POST")) as answer:
            return _kernel32.OpenProcess(_TERMINATE | _SYNCHRONIZE, False, json.load(answer)["process"])
    except (OSError, ValueError, KeyError, http.client.HTTPException):
        return None


def _find(port: int) -> int | None:
    """Prozess des Agenten, der auf dem Port lauscht. None, wenn dort nichts oder ein fremdes Programm laeuft."""
    command = ["powershell", "-NoProfile", "-NonInteractive", "-Command", _LISTENER.format(host=HOST, port=port)]
    try:
        answer = subprocess.run(command, capture_output=True, timeout=30, encoding="utf-8", errors="replace").stdout
        found = json.loads(answer)
        own = any(program and program.lower() == sys.executable.lower() for program in found["programs"])
        if own and re.search(r"\s-m\s+agent(\s|$)", found["command"] or ""):
            return _kernel32.OpenProcess(_TERMINATE | _SYNCHRONIZE, False, found["id"])
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        pass
    return None


def _ended(process: int, seconds: float) -> bool:
    return _kernel32.WaitForSingleObject(process, int(seconds * 1000)) == 0


def _stop(port: int, url: str) -> str | None:
    """Einen laufenden Agenten beenden und warten, bis er weg ist. Liefert bei einem Fehler den Grund."""
    if claimed := _claim(port):
        claimed.close()
        print("Der Agent läuft gerade nicht.")
        return None
    asked = _ask(url)
    process = asked or _find(port)
    if not process:
        return f"Auf Port {port} läuft ein anderes Programm, oder der Agent startet gerade erst. Ist sein schwarzes Fenster offen, schließe es."
    print("Der Agent wird beendet …")
    try:
        # Der Port ist schon frei, bevor das Sprachmodell seinen Speicher zurueckgibt. Deshalb zaehlt das Ende des Programms.
        if not (asked and _ended(process, 20)):
            # Er haengt oder ist zu alt, um sich selbst zu beenden. Sprachmodell und MCP-Server beendet Windows dann mit.
            _kernel32.TerminateProcess(process, 0)
            if not _ended(process, 10):
                return "Der Agent lässt sich nicht beenden. Schließe sein schwarzes Fenster."
    finally:
        _kernel32.CloseHandle(process)
    print("Der Agent ist beendet, der Speicher ist wieder frei.")
    return None


def main() -> None:
    parser = argparse.ArgumentParser(prog="agent", description="Nova, der lokale Sprachagent")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--no-browser", action="store_true", help="Oberfläche nicht öffnen")
    parser.add_argument("--stop", action="store_true", help="einen laufenden Agenten beenden")
    parser.add_argument("--handy-adresse", help="eigene Adresse im Netzwerk, falls der Agent die falsche findet")
    parser.add_argument("--notizen", type=Path, metavar="ORDNER", help="anderer Ordner für Notizbuch und Verlauf, etwa für Tests")
    parser.add_argument("--config", type=Path, metavar="ORDNER", help="anderer Ordner für Einstellungen, MCP-Server, Zugangsdaten und Handys, etwa für Tests")
    options = parser.parse_args()
    url = f"http://{HOST}:{options.port}/"
    if options.stop:
        sys.exit(_stop(options.port, url))
    claimed = _claim(options.port)
    if claimed is None:
        cookie, running = _session(url)
        if cookie and (options.notizen or options.config):
            sys.exit("Der Agent läuft schon, und zwar mit seinen bisherigen Ordnern. Beende ihn zuerst mit --stop oder nimm mit --port eine andere Zahl.")
        if cookie and running == BUILD:
            print(f"Der Agent läuft bereits. Oberfläche: {url}")
            if not options.no_browser:
                _open_browser(url)
            return
        if cookie:
            print("Es läuft noch eine ältere Version des Agenten. Sie wird jetzt ersetzt.")
        if problem := _stop(options.port, url):
            sys.exit(f"{problem}\nBelegt ein anderes Programm den Port, starte den Agenten mit --port und einer anderen Zahl.")
        for _ in range(50):  # Windows gibt den Port manchmal erst kurz danach frei.
            if claimed := _claim(options.port):
                break
            time.sleep(0.2)
        else:
            sys.exit(f"Der Port {options.port} wird nicht frei. Versuche es in einer Minute noch einmal.")

    if options.config:  # Vor allem anderen: Wo seine Datei liegt, merkt sich jeder Teil des Programms beim Laden.
        paths.CONFIG = options.config.resolve()
        paths.CONFIG.mkdir(parents=True, exist_ok=True)

    import uvicorn  # Erst hier, damit das Beenden nicht auf die Spracherkennung wartet.

    from .server import create_app

    handler = RotatingFileHandler(LOGS / "agent.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    print(f"Der Agent läuft. Oberfläche: {url}\nZum Beenden stop.cmd doppelklicken, in der Oberfläche „Programm beenden“ drücken oder dieses Fenster schließen.")

    def leave() -> None:
        server.should_exit = True

    app = create_app(
        options.port, None if options.no_browser else lambda: _open_browser(url), on_quit=leave, phone_address=options.handy_adresse, notes=options.notizen,
        on_visit=lambda: _open_browser(url),
    )  # fmt: skip
    server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False, proxy_headers=False, ws_max_size=8_000_000, timeout_graceful_shutdown=3))
    server.run(sockets=[claimed])


if __name__ == "__main__":
    main()
