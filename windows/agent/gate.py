"""Die Pforte: der einzige Weg ins Netz fuer das Chrome, das Nova im Modus Agent bedient.

Sie ist ein Proxy nur fuer diesen Rechner. Jedes Ziel geht durch `web.checked`, und verbunden wird allein mit der Adresse, die das liefert. Ohne sie oeffnete
Novas Browser auf Wunsch einer fremden Seite auch 127.0.0.1:8420, also Nova selbst, oder den Router.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from urllib.parse import urlsplit

from . import web

log = logging.getLogger("agent.gate")

CONNECT_SECONDS = 8.0
_HEAD = 256 * 1024  # Bytes: So lang darf der Kopf einer Anfrage oder Antwort sein. Manche Seiten setzen sehr viele Cookies.
_PIECE = 65536
_OURS = {"connection", "proxy-connection", "proxy-authorization", "keep-alive", "upgrade", "te"}  # Gilt nur bis zur Pforte.


class _Odd(Exception):
    """Eine Anfrage, die Chrome so nie schickt"""


class Gate:
    def __init__(self) -> None:
        self.refused: dict[str, str] = {}  # Rechnername und warum er nicht erreichbar ist, als Satz fuer den Nutzer
        self._server: asyncio.Server | None = None
        self._open: set[asyncio.Task[None]] = set()

    async def start(self) -> int:
        """Liefert den Anschluss auf 127.0.0.1."""
        self._server = await asyncio.start_server(self._on_guest, "127.0.0.1", 0, limit=_HEAD)
        return self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server:
            self._server.close()
        for task in self._open:
            task.cancel()
        if self._open:
            await asyncio.wait([*self._open])

    @property
    def listening(self) -> bool:
        """Reisst eine Leitung genau beim Annehmen ab, macht asyncio unter Windows den ganzen Anschluss zu, und niemand erfaehrt davon."""
        return bool(self._server) and any(one.fileno() != -1 for one in self._server.sockets)

    async def _on_guest(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self._open.add(task)
        try:
            await self._serve(reader, writer)
        except (OSError, EOFError, _Odd, asyncio.LimitOverrunError, asyncio.CancelledError):
            pass  # Eine Seite ging zu, eine Leitung riss ab, oder die Pforte schliesst. Fuer Chrome ist dann einfach Schluss.
        finally:
            self._open.discard(task)
            writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        first, headers = await _head(reader)
        try:
            method, target, _ = first.split(" ")
            url = urlsplit(f"//{target}" if method == "CONNECT" else target)
            host, port = url.hostname, url.port or {"http": 80}.get(url.scheme)
        except ValueError:
            raise _Odd from None
        if not host or not port:
            raise _Odd
        try:
            address = await web.checked(host, port)
            async with asyncio.timeout(CONNECT_SECONDS):
                there, away = await asyncio.open_connection(address, port, limit=_HEAD)
        except web.Unreachable as problem:
            log.info("Abgewiesen: %s", host)
            self.refused[host] = str(problem)
            # Ohne Inhalt: Dann zeigt Chrome seine eigene Fehlerseite, und was hier steht, gaelte nie als Text der Seite.
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return await writer.drain()
        except (OSError, TimeoutError):
            self.refused[host] = f"„{host}“ antwortet nicht."
            writer.write(b"HTTP/1.1 504 Gateway Timeout\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return await writer.drain()
        self.refused.pop(host, None)
        try:
            if method == "CONNECT":
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await _both_ways((reader, away), (there, writer))
            else:
                path = url._replace(scheme="", netloc="", fragment="").geturl() or "/"
                await self._forward(f"{method} {path} HTTP/1.1", headers, (reader, away), (there, writer))
        finally:
            away.close()

    @staticmethod
    async def _forward(first: str, headers: list[tuple[str, str]], out: tuple, back: tuple) -> None:
        """Eine einfache Anfrage ohne TLS. Danach ist die Leitung zu, sonst ginge die naechste Anfrage an einen anderen Rechner ungeprueft hier entlang."""
        (reader, away), (there, writer) = out, back
        given = {name.lower(): value for name, value in headers}
        if "transfer-encoding" in given:
            raise _Odd
        away.write(_lines(first, headers))
        left = int(given.get("content-length") or 0)
        while left > 0 and (piece := await reader.read(min(left, _PIECE))):
            left -= len(piece)
            away.write(piece)
            await away.drain()
        first, headers = await _head(there)
        while first.split(" ")[1:2] and first.split(" ")[1].startswith("1"):  # Zum Beispiel „103 Early Hints“. Die eigentliche Antwort kommt noch.
            first, headers = await _head(there)
        writer.write(_lines(first, headers))
        await _pour(there, writer)


async def _head(reader: asyncio.StreamReader) -> tuple[str, list[tuple[str, str]]]:
    first, *lines = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").strip("\r\n").split("\r\n")
    return first, [(name.strip(), value.strip()) for name, found, value in (line.partition(":") for line in lines) if found]


def _lines(first: str, headers: list[tuple[str, str]]) -> bytes:
    kept = [f"{name}: {value}" for name, value in headers if name.lower() not in _OURS]
    return "\r\n".join([first, *kept, "Connection: close", "", ""]).encode("latin-1")


async def _pour(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while piece := await reader.read(_PIECE):
        writer.write(piece)
        await writer.drain()


async def _both_ways(*ways: tuple[asyncio.StreamReader, asyncio.StreamWriter]) -> None:
    """Bis beide Seiten fertig sind. Hoert eine auf, erfaehrt es die andere und darf noch zu Ende reden."""

    async def one_way(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await _pour(reader, writer)
        with contextlib.suppress(OSError):
            writer.write_eof()

    tasks = [asyncio.create_task(one_way(*way)) for way in ways]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
