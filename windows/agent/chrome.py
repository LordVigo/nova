"""Ein unsichtbares Chrome fuer Seiten, die ihren Text erst mit Skripten aufbauen. Auch Novas eigener Browser (`browser.py`) startet und endet hiermit.

Es hat ein leeres eigenes Profil und kommt selbst nicht ins Netz: Jeder Name fuehrt ins Leere, und jede Anfrage beantwortet `web.fetch`, das alles ausserhalb
des offenen Internets ablehnt. Ein normales Chrome oeffnete auf Wunsch einer fremden Seite auch 127.0.0.1:8420, also Nova selbst, und verdraengte den Nutzer.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import itertools
import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
import winreg
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import websockets

from . import web, winjob

log = logging.getLogger("agent.chrome")

FOLDER = "nova-chrome-"  # So beginnt der Ordner mit seinem Profil.
SECONDS = 15.0  # So lange darf eine Seite brauchen, samt dem Start von Chrome.
CALM = 0.7  # Sekunden: So lange schreiben die Skripte nach dem Laden meist noch.
MOST = 150  # Anfragen je Seite
_SPARED = {"Image", "Media", "Font", "Ping", "CSPViolationReport", "Prefetch"}  # Fuer den Text braucht es das nicht.
_KEPT_BACK = {"content-encoding", "content-length", "transfer-encoding", "set-cookie", "connection", "strict-transport-security"}
_UNSEEN = (
    "--headless=new", "--mute-audio", "--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-extensions",
    "--disable-background-networking", "--disable-component-update", "--remote-debugging-port=0",
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",  # WebRTC schickte sonst ueber UDP an jede Adresse, auch im eigenen Netz.
)  # fmt: skip
_NO_WAY_OUT = ("--host-resolver-rules=MAP * ~NOTFOUND", "--proxy-server=direct://")


def program() -> str:
    """Wo Chrome liegt. Leer: Es ist nicht installiert."""
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        with contextlib.suppress(OSError):
            path = winreg.QueryValue(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe")
            if os.path.exists(path):
                return path
    return ""


class Page:
    """Das Noetigste des Chrome-Fernsteuerungsprotokolls. `on_event` bekommt alles, was Chrome von sich aus meldet."""

    def __init__(self, socket: websockets.ClientConnection, on_event: Callable[[str, dict[str, Any]], None] = lambda *_: None) -> None:
        self._socket, self._on_event = socket, on_event
        self._numbers = itertools.count(1)
        self._waiting: dict[int, asyncio.Future] = {}
        self.reader = asyncio.create_task(self._read())  # Endet mit der Verbindung.
        self.reader.add_done_callback(lambda task: task.cancelled() or task.exception())  # Wie, ist gleich. Ungefragt schriebe asyncio es ins Protokoll.

    async def _read(self) -> None:
        async for text in self._socket:
            message = json.loads(text)
            if waiting := self._waiting.pop(message.get("id", 0), None):
                if not waiting.done():  # Vielleicht wartet niemand mehr darauf.
                    waiting.set_result(message)
            elif "method" in message:
                self._on_event(message["method"], message["params"])

    async def call(self, method: str, session: str = "", **params: object) -> dict:
        """`session` meint eine einzelne Seite, wenn die Verbindung fuer den ganzen Browser gilt."""
        number = next(self._numbers)
        self._waiting[number] = asyncio.get_running_loop().create_future()
        await self._socket.send(json.dumps({"id": number, "method": method, "params": params} | ({"sessionId": session} if session else {})))
        answer = await asyncio.wait_for(self._waiting[number], 20)
        if "error" in answer:
            raise RuntimeError(f"{method}: {answer['error']['message']}")
        return answer["result"]

    async def run(self, script: str) -> object:
        result = await self.call("Runtime.evaluate", expression=script, awaitPromise=True, returnByValue=True, userGesture=True)
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"]["exception"].get("description"))
        return result["result"].get("value")


class _Visit:
    """Eine Seite, solange sie laedt"""

    def __init__(self) -> None:
        self.page: Page | None = None
        self.loaded = asyncio.Event()
        self.work: set[asyncio.Task[None]] = set()
        self._left = MOST

    def on_event(self, method: str, params: dict[str, Any]) -> None:
        match method:
            case "Fetch.requestPaused":
                self._do(self._answer(params))
            case "Page.javascriptDialogOpening":  # Sonst wartet die Seite, bis jemand darauf klickt.
                self._do(self.page.call("Page.handleJavaScriptDialog", accept=False))
            case "Page.loadEventFired":
                self.loaded.set()

    def _do(self, step: Any) -> None:
        async def quietly() -> None:
            with contextlib.suppress(RuntimeError, OSError, TimeoutError, websockets.ConnectionClosed):  # Die Seite ist vielleicht schon wieder zu.
                await step

        task = asyncio.create_task(quietly())
        self.work.add(task)
        task.add_done_callback(self.work.discard)

    async def _answer(self, params: dict[str, Any]) -> None:
        number, request, self._left = params["requestId"], params["request"], self._left - 1
        try:
            if params["resourceType"] in _SPARED or request["method"] != "GET" or self._left < 0:
                raise web.Unreachable
            found = await web.fetch(request["url"])
        except web.Unreachable:
            await self.page.call("Fetch.failRequest", requestId=number, errorReason="BlockedByClient")
            return
        headers = [{"name": name, "value": value} for name, value in found.headers.items() if name.lower() not in _KEPT_BACK]
        body = base64.b64encode(found.data).decode()
        await self.page.call("Fetch.fulfillRequest", requestId=number, responseCode=found.status, responseHeaders=headers, body=body)


async def render(url: str) -> str:
    """Die Seite so, wie sie aussieht, wenn ihre Skripte gelaufen sind. Leer: Es ging nicht."""
    if not (chrome := program()):
        return ""
    visit, folder = _Visit(), tempfile.mkdtemp(prefix=FOLDER)
    starting = asyncio.create_task(asyncio.to_thread(_start, chrome, folder))
    try:
        async with asyncio.timeout(SECONDS):
            await asyncio.shield(starting)
            debug, _ = await steering(folder)
            return await _read(url, debug, visit)
    except (OSError, RuntimeError, TimeoutError, httpx.HTTPError, websockets.WebSocketException) as error:
        log.warning("Das unsichtbare Chrome kam nicht weiter: %r", error)
        return ""
    finally:
        for task in [*visit.work]:
            task.cancel()
        tidying = asyncio.create_task(_tidy(starting, folder))
        _tidying.add(tidying)
        tidying.add_done_callback(_tidying.discard)
        await asyncio.shield(tidying)


_tidying: set[asyncio.Task[None]] = set()


async def _tidy(starting: asyncio.Task[subprocess.Popen[bytes]], folder: str) -> None:
    """Auch wenn der Nutzer „Stopp“ sagt, waehrend Chrome erst startet, bleibt nichts zurueck."""
    process = None
    with contextlib.suppress(OSError):
        process = await starting
    await asyncio.to_thread(clean_up, process, folder)


def launch(chrome: str, folder: str, *more: str) -> subprocess.Popen[bytes]:
    """Unsichtbar, mit dem Profil in `folder` und an dieses Programm gebunden. `more` sagt, welchen Weg ins Netz es hat."""
    process = subprocess.Popen([chrome, *_UNSEEN, *more, f"--user-data-dir={folder}", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    winjob.bind(process.pid)
    return process


def _start(chrome: str, folder: str) -> subprocess.Popen[bytes]:
    return launch(chrome, folder, *_NO_WAY_OUT)


async def steering(folder: str) -> tuple[int, str]:
    """Der Anschluss, unter dem es sich fernsteuern laesst, und die Adresse fuer den ganzen Browser. Chrome schreibt beides kurz nach dem Start auf."""
    entry = Path(folder, "DevToolsActivePort")
    while True:
        with contextlib.suppress(OSError):  # Solange es schreibt, laesst Windows niemanden lesen.
            if len(found := entry.read_text().split()) == 2:
                return int(found[0]), f"ws://127.0.0.1:{found[0]}{found[1]}"
        await asyncio.sleep(0.05)


def clean_up(process: subprocess.Popen[bytes] | None, folder: str) -> None:
    if process:
        process.kill()
        process.wait()
    for _ in range(20):  # Seine Hilfsprozesse geben die Dateien im Ordner erst kurz danach frei.
        shutil.rmtree(folder, ignore_errors=True)
        if not os.path.exists(folder):
            return
        time.sleep(0.1)


async def _read(url: str, debug: int, visit: _Visit) -> str:
    async with httpx.AsyncClient(verify=False, trust_env=False) as client:  # noqa: S501 - geht nur an dieses Chrome und ohne TLS
        pages = (await client.get(f"http://127.0.0.1:{debug}/json/list")).json()
    address = next(page["webSocketDebuggerUrl"] for page in pages if page["type"] == "page")
    async with websockets.connect(address, max_size=None, proxy=None) as socket:
        visit.page = page = Page(socket, visit.on_event)
        await page.call("Page.enable")
        await page.call("Fetch.enable", patterns=[{"urlPattern": "*"}])
        await page.call("Browser.setDownloadBehavior", behavior="deny")  # Sonst laege die Datei im Download-Ordner des Nutzers.
        await page.call("Page.navigate", url=url)
        with contextlib.suppress(TimeoutError):  # Manche Seiten laden immer weiter. Der Text ist dann meist laengst da.
            await asyncio.wait_for(visit.loaded.wait(), 8)
        await asyncio.sleep(CALM)
        html = await page.run("document.documentElement.outerHTML")
        with contextlib.suppress(RuntimeError, websockets.ConnectionClosed, TimeoutError):  # Es beendet sich dabei und antwortet nicht immer noch.
            await asyncio.wait_for(page.call("Browser.close"), 2)
    return str(html)
