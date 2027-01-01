"""
Webseite, WebSocket und MCP-Verwaltung. Erreichbar nur fuer die eigene Oberflaeche: am PC selbst und, wenn eingeschaltet, von gekoppelten
Smartphones. Diese bekommen eine eigene, kleinere Anwendung: reden ja, den Agenten beenden nein, und Server einrichten nur in der Nova-App
nach Fingerabdruck oder PIN.
Wer wovon etwas erfaehrt, entscheidet clients.py.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import struct
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from socket import gethostname
from typing import Any
from urllib.parse import quote

import numpy as np
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocket, WebSocketDisconnect

from . import BUILD, COOKIE, HOST, PORT, __version__, build, papers, screen
from .browser import Browser
from .clients import PC, Client, Clients
from .dialog import Dialog
from .feeds import Feeds
from .mcp_hub import McpHub, parse_servers, read_config
from .notebook import Topic, compose
from .paths import NOTES, WEB
from .phone import PORT_OFFSET, UNLOCK_SECONDS, Phones
from .tts import VOICES
from .vault import Vault

log = logging.getLogger("agent.server")

DEVICE_COOKIE = "agent_device"
_YEAR = 365 * 24 * 3600
_HEADER = struct.Struct("<BBHI")  # Art, Spur, 0, Nummer
_SOUND, _PICTURE = 1, 2
API = 2  # Fassung dessen, was App und Seite mit dem Agenten austauschen. Sie steigt, wenn eine aeltere App nicht mehr mitkaeme.
Endpoint = Callable[[Request], Awaitable[Response]]


def _headers(socket_url: str) -> list[tuple[bytes, bytes]]:
    return [
        (b"cache-control", b"no-cache"),
        (b"x-content-type-options", b"nosniff"),
        (b"referrer-policy", b"no-referrer"),
        (b"permissions-policy", b"camera=(self), microphone=(self), speaker-selection=(self), screen-wake-lock=(self)"),
        (
            b"content-security-policy",
            f"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; media-src blob:; "
            f"connect-src 'self' {socket_url}; base-uri 'none'; form-action 'none'; frame-ancestors 'none'".encode(),
        ),
    ]


class Guard:
    """Fremde Webseiten im selben Browser duerfen den Agenten weder ansehen noch steuern."""

    def __init__(self, app: ASGIApp, port: int, session: str) -> None:
        self._app = app
        self._host = f"{HOST}:{port}"
        self._session = session
        self._headers = _headers(f"ws://{self._host}")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self._app(scope, receive, send)
            return
        connection = HTTPConnection(scope)
        if connection.headers.get("host") != self._host:  # Schutz vor Adressen, die nur auf diesen Rechner umgebogen wurden.
            wrong = RedirectResponse(f"http://{self._host}/") if connection.url.hostname == "localhost" else Response(status_code=403)
            await wrong(scope, receive, send)
            return
        if scope["path"].startswith(("/ws", "/api/")) and not self._allowed(connection, scope.get("method", "WEBSOCKET")):
            await JSONResponse({"error": "Kein Zugriff. Bitte lade die Seite neu."}, 403)(scope, receive, send)
            return

        async def reply(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), *self._headers]
                if scope["path"] == "/":
                    cookie = f"{COOKIE}={self._session}; Path=/; HttpOnly; SameSite=Strict"
                    message["headers"] += [(b"set-cookie", cookie.encode()), (b"x-agent-build", BUILD.encode())]
            await send(message)

        await self._app(scope, receive, reply)

    def _allowed(self, connection: HTTPConnection, method: str) -> bool:
        origin = connection.headers.get("origin")
        # Beim Lesen von der eigenen Seite schickt der Browser keine Herkunft mit.
        if origin != f"http://{self._host}" and not (origin is None and method == "GET"):
            return False
        return secrets.compare_digest(connection.cookies.get(COOKIE, ""), self._session)


class PhoneGuard:
    """Aus dem Netzwerk kommt nur herein, wer gekoppelt ist. Alle anderen sehen die Seite zum Koppeln und sonst nichts."""

    def __init__(self, app: ASGIApp, phones: Phones) -> None:
        self._app, self._phones = app, phones

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self._app(scope, receive, send)
            return
        connection = HTTPConnection(scope)
        host, path, method = self._phones.host, scope["path"], scope.get("method", "WEBSOCKET")
        origin = connection.headers.get("origin")
        own = origin == f"https://{host}" or (origin is None and method in ("GET", "HEAD"))
        if connection.headers.get("host") != host or not own:
            await Response(status_code=403)(scope, receive, send)
            return
        device = self._phones.who(connection.cookies.get(DEVICE_COOKIE, ""))
        if device is None and path in ("/", "/index.html"):
            scope = scope | {"path": "/pair.html", "raw_path": b"/pair.html"}
        elif device is None and path not in _FOR_ALL:
            await JSONResponse({"error": "Dieses Gerät ist nicht gekoppelt. Bitte lade die Seite neu."}, 403)(scope, receive, send)
            return
        headers = _headers(f"wss://{host}")
        if scope["path"] == "/pair.html":
            headers.append((b"x-pairing", b"1"))

        async def reply(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), *headers]
            await send(message)

        await self._app(scope | {"device": device}, receive, reply)


_FOR_ALL = ("/pair.html", "/style.css", "/favicon.svg", "/js/pair.js", "/js/dom.js", "/api/pair")


def _loudness(sound: bytes) -> float:
    """Wie `loudness` in web/js/sound.js"""
    samples = np.frombuffer(sound[: len(sound) // 2 * 2], "<i2").astype(np.float32)
    return float(np.sqrt(np.mean(samples**2))) / 32768 if len(samples) else 0.0


class Agent:
    """Verbindet die Geraete mit dem Gespraech und den MCP-Servern."""

    def __init__(
        self, port: int = PORT, on_quit: Callable[[], None] | None = None, address: str | None = None, notes: Path | None = None,
        on_visit: Callable[[], None] | None = None,
    ) -> None:  # fmt: skip
        self._on_quit, self._on_visit = on_quit, on_visit
        self.clients = Clients(self._hello, lambda: self.phones.devices, lambda: self.phones.on)
        self.phones = Phones(port + PORT_OFFSET, self._on_phones, self._on_removed, address=address)
        self.hub = McpHub(Vault(), self._on_mcp)
        self.hub.feeds = self.feeds = Feeds(self.hub.folder / "feeds.json", self._on_feeds)
        self.dialog = Dialog(self.hub, self._send, self._play, (notes or NOTES).resolve(), self.clients)
        self.dialog.open_page = self._visit
        self.hub.browser = Browser()
        self.hub.browser.switch(self.dialog.settings.browser)

    # --- Zur Oberflaeche

    def _send(self, message: dict[str, Any], sound: np.ndarray | None = None) -> None:
        self.clients.tell(message)
        if sound is not None:
            self._play(0, message["id"], sound)

    def _play(self, lane: int, number: int, sound: np.ndarray, device: str | None = None) -> None:
        self.clients.sound(_HEADER.pack(_SOUND, lane, 0, number) + sound.tobytes(), device)

    def _visit(self) -> None:
        """Die Oberflaeche am PC zeigen, falls sie dort nicht offen ist"""
        if self._on_visit and not self.clients.online(PC):
            asyncio.get_running_loop().run_in_executor(None, self._on_visit)

    def _on_mcp(self) -> None:
        for remote, clients in ((False, self.clients.at_pc), (True, self.clients.outside)):
            self.clients.tell({"type": "mcp", "servers": self._servers(remote)}, clients)
        self.dialog.on_tools_changed()

    def _on_feeds(self) -> None:
        self._send({"type": "feeds", "feeds": self.feeds.describe()})
        self.dialog.on_tools_changed()

    def _servers(self, remote: bool) -> list[dict[str, Any]]:
        """Aufs Smartphone gehen keine Befehle, Pfade und Adressen."""
        found = self.hub.describe()
        if not remote:
            return found
        return [
            {"name": server["name"], "state": server["state"], "error": "Einzelheiten stehen am PC." if server["error"] else "", "size": server["size"], "tools": server["tools"]}
            for server in found
        ]

    def _phones(self) -> dict[str, Any]:
        """Stand des Zugangs, nur fuer den PC"""
        found = self.phones.describe()
        devices = [device | {"online": self.clients.online(device["id"]), "armed": self.clients.armed(device["id"])} for device in found["devices"]]
        return found | {"devices": devices}

    def _on_phones(self) -> None:
        self._send({"type": "phones", **self._phones()})
        self.clients.changed()

    def _on_removed(self, device: str) -> None:
        if core := self.clients.find(device, "core"):  # Sonst klingelte dort weiter, was hier laengst geloescht ist.
            self.clients.tell(self.dialog.bell.plan() | {"rev": 0, "epoch": "", "calls": []}, [core])
        self.clients.cut(device)

    async def _deliver(self, client: Client) -> None:
        while (item := await client.outbox.get()) is not None:
            if isinstance(item, str):
                await client.socket.send_text(item)
            else:
                await client.socket.send_bytes(item)

    # --- Von der Oberflaeche

    async def connect(self, socket: WebSocket) -> None:
        """Eine Verbindung von ihrem Anfang bis zu ihrem Ende. Kommt oder geht eine Ansicht, laeuft das Gespraech weiter."""
        client = self._client(socket)
        if client is None:
            await socket.close()
            return
        if "again" in socket.query_params and (other := self.clients.find(client.device, client.role)) and other.page != client.page:
            await socket.accept()
            await socket.send_text(json.dumps({"type": "replaced"}))  # Von allein verdraengt keine Seite eine andere.
            await socket.close()
            return
        self.clients.join(client)  # Noch vor dem ersten Warten. Sonst bliebe ein Handy verbunden, das gerade in diesem Moment entfernt wird.
        if client.shows:
            for span in self.dialog.spans():
                self.clients.tell(span, [client])
            if client.device == self.clients.holder:
                self.dialog.on_view(True)
        self.phones.saw(client.device)
        work: set[asyncio.Task[Any]] = set()
        try:
            await socket.accept()
            work |= {asyncio.create_task(step) for step in (self._deliver(client), self._listen(client), client.gone.wait())}
            done, _ = await asyncio.wait(work, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                with contextlib.suppress(WebSocketDisconnect, RuntimeError):  # So meldet sich eine Verbindung, die schon zu ist.
                    task.result()
        finally:
            for task in work:
                task.cancel()
            if self.clients.leave(client) and client.shows and client.device == self.clients.holder:
                self.dialog.on_view(False)
            self.phones.saw(client.device)
        with contextlib.suppress(WebSocketDisconnect, RuntimeError, TimeoutError):  # Durch eine verstopfte Leitung geht auch der Abschied nicht.
            await asyncio.wait_for(socket.close(), 1)

    def _client(self, socket: WebSocket) -> Client | None:
        """Wer verbindet sich da und wofuer? Den Ton allein bekommt nur die App."""
        page, role = socket.query_params.get("page", ""), socket.query_params.get("role", "full")
        key = socket.scope.get("device")
        if key is None:
            return Client(PC, "Laptop", PC, "view" if role == "view" else "full", page, socket) if role != "core" else None
        device = self.phones.find(key)
        if device is None or (role == "core" and device.kind != "app"):
            return None
        if device.kind == "app":  # Den Ton hat dort der Kern. Zwei Stimmen aus einem Handy waeren eine zu viel.
            return Client(key, device.name, device.kind, "core" if role == "core" else "view", page, socket)
        return Client(key, device.name, device.kind, "view" if role == "view" else "full", page, socket)

    async def _listen(self, client: Client) -> None:
        loop = asyncio.get_running_loop()
        while (message := await client.socket.receive())["type"] != "websocket.disconnect":
            client.heard = loop.time()
            if data := message.get("bytes"):
                self._on_binary(client, data)
            elif text := message.get("text"):
                await self._on_text(client, text)

    def _hello(self, client: Client) -> dict[str, Any]:
        """Der ganze Stand, auch mitten in einer Antwort. Der Kern der App bekommt nur, was er liest: Er meldet sich erst danach, und bei schwachem Empfang
        waere der Verlauf nicht da, bevor ihn `Clients.watch` fuer abgerissen haelt."""
        dialog, remote = self.dialog, client.device != PC
        running = dialog.transcript.open
        core = {
            "type": "hello", "version": BUILD, "stale": build() != BUILD, "api": API, "you": {"device": client.device, "role": client.role},
            "phase": dialog.phase, "detail": dialog.detail, "mode": dialog.settings.mode, "devices": self.clients.describe(), "muted": dialog.muted,
            "open": running, "turns": [item for item in dialog.transcript.latest if item["kind"] == "agent" and item["id"] == running],
        }  # fmt: skip
        if not client.shows:
            return core
        return core | {
            "release": __version__,  # Zum Anzeigen. Wonach sich die Seite richtet, ist `version`.
            "sight": dialog.sight, "settings": dialog.settings.model_dump(), "voices": [{"id": key, "name": name} for key, name in VOICES.items()],
            "turns": dialog.transcript.latest, "forgotten": dialog.transcript.forgotten, "partial": dialog.transcript.partial,
            "pending": dialog.open_questions(), "mcp": self._servers(remote), "feeds": self.feeds.describe(), "browser": self.hub.browser.missing,
            "notebook": dialog.secretary.describe(), "reminders": dialog.bell.describe(), "model": dialog.model_state(), "phones": None if remote else self._phones(),
        }  # fmt: skip

    def _on_binary(self, client: Client, data: bytes) -> None:
        if len(data) <= _HEADER.size:
            return
        kind, _, _, number = _HEADER.unpack_from(data)
        content = data[_HEADER.size :]
        if kind == _SOUND and self.clients.heeds(client, "sound"):
            self.dialog.on_sound(content)
            self.clients.relay("level", _loudness(content))
        elif kind == _PICTURE and self.clients.heeds(client, "picture"):
            self.dialog.on_photo(number, content)

    async def _on_text(self, client: Client, text: str) -> None:
        try:
            message = json.loads(text)
        except (ValueError, RecursionError):
            return
        if not isinstance(message, dict) or not self.clients.heeds(client, str(message.get("type"))):
            return
        match message:
            case {"type": "alive"}:
                self.clients.tell({"type": "alive"}, [client])
                return
            case {"type": "played", "id": int(number), "samples": int(samples), "level": int() | float() as level}:
                self.clients.relay("progress", float(level), id=number, samples=samples)
            case {"type": "armed", "rev": int(rev), "epoch": str(epoch), "problems": list(problems)}:
                book = message.get("heard")
                heard = {number: at for number, at in book.items() if isinstance(at, int)} if isinstance(book, dict) else {}
                current = self.dialog.bell.armed(client.device, rev, epoch, [str(problem) for problem in problems], heard)
                if client.armed != (armed := not problems and (client.armed or current)):
                    client.armed = armed
                    self._on_phones()
                if not client.told:
                    client.told = True
                    self.clients.tell(self.dialog.bell.plan(), [client])
                return
        await self.dialog.handle(message, client.device)

    async def quit(self, request: Request) -> Response:
        """Das ganze Programm beenden. Gespraech, Sprachmodell und MCP-Server raeumt der Ablauf beim Herunterfahren auf."""
        if self._on_quit is None:
            raise ValueError("Der Agent lässt sich hier nicht beenden.")
        log.info("Beenden angefordert")
        self._send({"type": "quit"})
        asyncio.get_running_loop().call_later(0.3, self._on_quit)  # Erst die Antwort hinauslassen.
        return JSONResponse({"process": os.getpid()})

    # --- Smartphones

    async def phones_list(self, request: Request) -> Response:
        return JSONResponse(self._phones())

    async def phones_switch(self, request: Request) -> Response:
        await self.phones.switch(bool((await request.json()).get("on")))
        return JSONResponse(self._phones())

    async def phones_code(self, request: Request) -> Response:
        return JSONResponse(self.phones.new_code())

    async def phones_remove(self, request: Request) -> Response:
        self.phones.remove(request.path_params["id"])
        return JSONResponse(self._phones())

    async def pair(self, request: Request) -> Response:
        """Einzige Anfrage, die ein fremdes Geraet stellen darf."""
        data = b""
        async for piece in request.stream():
            data += piece
            if len(data) > 1000:  # Die Laenge selbst zaehlen, der Angabe eines fremden Geraets ist nicht zu trauen.
                return JSONResponse({"error": "Die Anfrage ist zu groß."}, 413, {"connection": "close"})
        body = json.loads(data)
        if not isinstance(body, dict):
            raise ValueError("Die Anfrage ist unvollständig.")
        code, name, kind, install = (str(body.get(key, "")) for key in ("code", "name", "kind", "install"))
        paired = self.phones.pair(code, name, kind=kind, install=install, known=request.cookies.get(DEVICE_COOKIE, ""))
        if paired.unlock:  # Die App legt ihre Schluessel selbst ab, ein Browser soll seinen nie zu sehen bekommen.
            return JSONResponse({"ok": True, "id": paired.id, "token": paired.token, "unlock": paired.unlock, "computer": gethostname()})
        answer = JSONResponse({"ok": True})
        # „lax“ statt „strict“: Sonst fehlte es, wenn eine andere App die Adresse oeffnet, und Nova wollte noch einmal gekoppelt werden.
        answer.set_cookie(DEVICE_COOKIE, paired.token, max_age=_YEAR, path="/", secure=True, httponly=True, samesite="lax")
        return answer

    async def unlock(self, request: Request) -> Response:
        """Die App schickt ihren zweiten Schluessel erst, wenn Android den Fingerabdruck oder die PIN gesehen hat."""
        body, device = await request.json(), request.scope["device"]
        if not isinstance(body, dict):
            raise ValueError("Die Anfrage ist unvollständig.")
        if self.phones.barred(device):
            return JSONResponse({"error": "Das war zu oft falsch. Versuche es in zehn Minuten noch einmal."}, 429)
        if not self.phones.unlock(device, str(body.get("secret", ""))):
            return JSONResponse({"error": "Der PC erkennt die Bestätigung nicht. Kopple das Handy neu."}, 403)
        return JSONResponse({"ok": True, "seconds": UNLOCK_SECONDS})

    def guarded(self, endpoint: Endpoint) -> Endpoint:
        """Server einrichten heisst Programme starten. Am Handy darf das nur die App, und nur solange sie freigeschaltet ist."""

        def refused(device_id: str) -> Response | None:
            device = self.phones.find(device_id)
            if device is None or device.kind != "app":
                return JSONResponse({"error": "MCP-Server lassen sich am Handy nur in der Nova-App einrichten."}, 403)
            if not self.phones.unlocked(device.id):
                return JSONResponse({"error": "Bestätige zuerst mit Fingerabdruck oder PIN.", "unlock": True}, 423)
            return None

        async def wrapped(request: Request) -> Response:
            if "device" in request.scope:  # Das traegt allein der Zugang fuer Handys ein.
                if answer := refused(request.scope["device"]):
                    return answer
                await request.body()  # Der Rest kann auf sich warten lassen. Bis er da ist, ist das Geraet vielleicht entfernt oder die Zeit um.
                if answer := refused(request.scope["device"]):
                    return answer
            return await endpoint(request)

        return wrapped

    # --- Verlauf

    async def picture(self, request: Request) -> Response:
        """Das Bild zu einem Satz. Der Browser darf es nicht aufheben, sonst laege es auf der Festplatte, auch noch nach „Verlauf löschen“."""
        jpeg = self.dialog.picture(request.path_params["number"])
        if jpeg is None:
            return JSONResponse({"error": "Dieses Bild gibt es nicht mehr."}, 404)
        return Response(jpeg, media_type="image/jpeg", headers={"cache-control": "no-store"})

    # --- PC Vision

    async def screen_list(self, request: Request) -> Response:
        """Fenster und Monitore zur Auswahl"""
        return JSONResponse({"sources": await asyncio.to_thread(screen.sources, self.dialog.settings.screen_source)})

    async def screen_preview(self, request: Request) -> Response:
        jpeg = await asyncio.to_thread(screen.preview, request.path_params["id"])
        if jpeg is None:
            return JSONResponse({"error": "Davon gibt es gerade kein Bild."}, 404)
        return Response(jpeg, media_type="image/jpeg", headers={"cache-control": "no-store"})

    # --- Erinnerungen

    async def reminder_save(self, request: Request) -> Response:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("Die Anfrage ist unvollständig.")
        self.dialog.bell.save(body, request.path_params.get("id", ""))
        return JSONResponse(self.dialog.bell.describe())

    async def reminder_remove(self, request: Request) -> Response:
        self.dialog.bell.remove(request.path_params["id"])
        return JSONResponse(self.dialog.bell.describe())

    async def reminder_devices(self, request: Request) -> Response:
        return JSONResponse({"devices": await self.dialog.bell.devices()})

    # --- Notizbuch

    async def topic_read(self, request: Request) -> Response:
        topic = self._topic(request)
        notes = topic.current()  # Gesperrt ist nicht leer: Dann kommt eine Meldung.
        points = [{"section": point.section, "text": point.text, "day": point.day, "listed": point.listed, "deep": bool(point.indent)} for point in notes if point.text]
        text = compose(topic.title, notes, stamps=False).partition("\n")[2].strip()
        return JSONResponse({"id": topic.id, "title": topic.title, "points": points, "text": text, "record": topic.wording(), "mixed": topic.mixed})

    async def topic_write(self, request: Request) -> Response:
        topic, body = self._topic(request), await request.json()
        text = str(body.get("text", ""))
        if len(text) > 500_000:
            raise ValueError("Der Text ist zu lang.")
        self.dialog.secretary.book.rename(topic, str(body.get("title", "")))
        topic.rewrite(text, str(body.get("before", "")))
        self.dialog.secretary.changed()
        return await self.topic_read(request)

    async def topic_remove(self, request: Request) -> Response:
        self.dialog.secretary.remove(self._topic(request))
        return JSONResponse(self.dialog.secretary.describe())

    async def file_read(self, request: Request) -> Response:
        """Datei zum Herunterladen, in jedem Format frisch aus demselben Text erzeugt"""
        found = self.dialog.secretary.book.paper(request.path_params["id"])
        kind = request.query_params.get("format", "")
        if not found or kind not in papers.FORMATS:
            raise ValueError("Diese Datei gibt es nicht mehr.")
        topic, document = found
        if not (source := topic.source(document)).strip():
            raise ValueError("Den Text dieser Datei gibt es nicht mehr. Bitte den Agenten, sie neu zu schreiben.")
        data = await asyncio.to_thread(papers.render, document.title, source, kind, document.updated.date())
        name = quote(f"{document.name}{papers.FORMATS[kind].suffix}")
        return Response(data, media_type=papers.FORMATS[kind].mime, headers={"content-disposition": f"attachment; filename*=UTF-8''{name}"})

    async def file_remove(self, request: Request) -> Response:
        self.dialog.secretary.book.remove_paper(request.path_params["id"])
        self.dialog.secretary.changed()
        return JSONResponse(self.dialog.secretary.describe())

    async def notebook_open(self, request: Request) -> Response:
        """Den Ordner am PC zeigen"""
        os.startfile(self.dialog.secretary.book.root)
        return JSONResponse({"ok": True})

    def _topic(self, request: Request) -> Topic:
        topic = self.dialog.secretary.book.by_id(request.path_params["id"])
        if topic is None:
            self.dialog.secretary.changed()  # Sonst stuende es weiter in der Liste.
            raise ValueError("Dieses Thema gibt es nicht mehr.")
        return topic

    # --- Feeds

    async def feeds_list(self, request: Request) -> Response:
        return JSONResponse({"feeds": self.feeds.describe()})

    async def feeds_add(self, request: Request) -> Response:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("Die Anfrage ist unvollständig.")
        await self.feeds.add(str(body.get("address", "")))
        return await self.feeds_list(request)

    async def feeds_remove(self, request: Request) -> Response:
        self.feeds.remove(request.path_params["id"])
        return await self.feeds_list(request)

    # --- MCP-Verwaltung

    async def mcp_list(self, request: Request) -> Response:
        return JSONResponse({"servers": self.hub.describe()})

    async def mcp_parse(self, request: Request) -> Response:
        body = await request.json()
        found = parse_servers(str(body.get("text", "")), str(body.get("name", "")))
        return JSONResponse({"servers": [config.model_dump() for config in found]})

    async def mcp_save(self, request: Request) -> Response:
        body = await request.json()
        await self.hub.save_server(read_config(body.get("server")), body.get("previous") or None)
        return await self.mcp_list(request)

    async def mcp_remove(self, request: Request) -> Response:
        await self.hub.remove_server(self._name(request))
        return await self.mcp_list(request)

    async def mcp_enabled(self, request: Request) -> Response:
        await self.hub.set_enabled(self._name(request), bool((await request.json()).get("enabled")))
        return await self.mcp_list(request)

    async def mcp_reconnect(self, request: Request) -> Response:
        await self.hub.reconnect(self._name(request), sign_in=bool((await request.json()).get("sign_in")))
        return await self.mcp_list(request)

    async def mcp_policy(self, request: Request) -> Response:
        body = await request.json()
        if body.get("policy") not in ("auto", "ask", "off"):
            raise ValueError("Erlaubt sind nur auto, ask und off.")
        self.hub.set_policy(self._name(request), body.get("tool") or None, body["policy"])
        return await self.mcp_list(request)

    async def mcp_log(self, request: Request) -> Response:
        file = self.hub.connections[self._name(request)].log_file
        text = file.read_text(encoding="utf-8", errors="replace") if file.exists() else ""
        return JSONResponse({"log": "\n".join(text.splitlines()[-200:])})

    def _name(self, request: Request) -> str:
        name = request.path_params["name"]
        if name not in self.hub.connections:
            raise ValueError(f"Einen Server „{name}“ gibt es nicht.")
        return name


def _polite(endpoint: Endpoint) -> Endpoint:
    """Fehler als deutschen Satz zurueckgeben."""

    async def wrapped(request: Request) -> Response:
        try:
            return await endpoint(request)
        except ValueError as error:
            return JSONResponse({"error": str(error)}, 400)
        except PermissionError:
            log.exception("%s", request.url.path)
            return JSONResponse({"error": "Eine Datei ist gerade in einem anderen Programm offen. Schließe es und versuche es noch einmal."}, 409)
        except OSError:
            log.exception("%s", request.url.path)
            return JSONResponse({"error": "Das hat nicht geklappt. Einzelheiten stehen am PC in logs/agent.log."}, 500)

    return wrapped


def create_app(
    port: int = PORT, on_ready: Callable[[], None] | None = None, preload: bool = True, on_quit: Callable[[], None] | None = None,
    phone_address: str | None = None, notes: Path | None = None, on_visit: Callable[[], None] | None = None,
) -> Starlette:  # fmt: skip
    agent = Agent(port, on_quit, phone_address, notes, on_visit)
    pages = Mount("/", StaticFiles(directory=WEB, html=True, check_dir=False))
    api = [
        ("", agent.mcp_list, "GET"),
        ("", agent.mcp_save, "POST"),
        ("/parse", agent.mcp_parse, "POST"),
        ("/{name}", agent.mcp_remove, "DELETE"),
        ("/{name}/enabled", agent.mcp_enabled, "POST"),
        ("/{name}/reconnect", agent.mcp_reconnect, "POST"),
        ("/{name}/policy", agent.mcp_policy, "POST"),
        ("/{name}/log", agent.mcp_log, "GET"),
    ]
    everywhere = [
        Route("/api/pictures/{number:int}", _polite(agent.picture), methods=["GET"]),
        Route("/api/screen", _polite(agent.screen_list), methods=["GET"]),
        Route("/api/screen/{id}/preview", _polite(agent.screen_preview), methods=["GET"]),
        Route("/api/notebook/{id}", _polite(agent.topic_read), methods=["GET"]),
        Route("/api/notebook/{id}", _polite(agent.topic_write), methods=["PUT"]),
        Route("/api/notebook/{id}", _polite(agent.topic_remove), methods=["DELETE"]),
        Route("/api/files/{id}", _polite(agent.file_read), methods=["GET"]),
        Route("/api/files/{id}", _polite(agent.file_remove), methods=["DELETE"]),
        Route("/api/reminders", _polite(agent.reminder_save), methods=["POST"]),
        Route("/api/reminders/devices", _polite(agent.reminder_devices), methods=["GET"]),
        Route("/api/reminders/{id}", _polite(agent.reminder_save), methods=["PUT"]),
        Route("/api/reminders/{id}", _polite(agent.reminder_remove), methods=["DELETE"]),
        # Anders als bei den Servern ohne Fingerabdruck: Eine Feed-Adresse startet kein Programm, und ins eigene Netz fuehrt sie nie.
        Route("/api/feeds", _polite(agent.feeds_list), methods=["GET"]),
        Route("/api/feeds", _polite(agent.feeds_add), methods=["POST"]),
        Route("/api/feeds/{id}", _polite(agent.feeds_remove), methods=["DELETE"]),
        *(Route(f"/api/mcp{path}", _polite(agent.guarded(endpoint)), methods=[method]) for path, endpoint, method in api),
    ]
    outside = Starlette(
        routes=[
            WebSocketRoute("/ws", agent.connect),
            Route("/api/pair", _polite(agent.pair), methods=["POST"]),
            Route("/api/unlock", _polite(agent.unlock), methods=["POST"]),
            *everywhere,
            pages,
        ],
        middleware=[Middleware(PhoneGuard, phones=agent.phones)],
    )

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        agent.hub.start_all()
        dialog = agent.dialog
        tasks = [asyncio.create_task(work) for work in (dialog.heartbeat(), dialog.secretary.work(), dialog.bell.work(), agent.clients.watch())]
        access = asyncio.create_task(agent.phones.run(outside))
        if preload:
            tasks.append(asyncio.create_task(agent.dialog.preload()))
        if on_ready:
            asyncio.get_running_loop().call_later(0.5, on_ready)
        yield
        for task in (*tasks, access):
            task.cancel()
        await asyncio.gather(access, return_exceptions=True)
        await agent.dialog.shutdown()
        await asyncio.gather(agent.hub.stop_all(), agent.hub.browser.close())

    return Starlette(
        routes=[
            WebSocketRoute("/ws", agent.connect),
            Route("/api/quit", _polite(agent.quit), methods=["POST"]),
            Route("/api/notebook/open", _polite(agent.notebook_open), methods=["POST"]),
            *everywhere,
            Route("/api/phones", _polite(agent.phones_list), methods=["GET"]),
            Route("/api/phones", _polite(agent.phones_switch), methods=["POST"]),
            Route("/api/phones/code", _polite(agent.phones_code), methods=["POST"]),
            Route("/api/phones/{id}", _polite(agent.phones_remove), methods=["DELETE"]),
            pages,
        ],
        middleware=[Middleware(Guard, port=port, session=secrets.token_urlsafe(32))],
        lifespan=lifespan,
    )
