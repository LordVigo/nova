"""Der einzige Weg ins Internet fuer Feeds und Artikel, auch fuer das unsichtbare Chrome. Die Pforte vor Novas Browser (`gate.py`) prueft mit `checked` genauso.

Eine fremde Seite darf nichts erreichen, was im eigenen Netz oder auf diesem Rechner laeuft, auch nicht ueber Umleitungen oder einen Namen, der dorthin
fuehrt. Deshalb wird jede Adresse geprueft und dann genau mit ihr verbunden.
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import socket
import zlib
from dataclasses import dataclass

import httpx

MOST = 5_000_000  # Bytes: Groesser ist keine Seite und kein Feed.
SECONDS = 6.0  # So lange darf ein Abruf dauern, samt allen Umleitungen.
HOPS = 5
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; Nova Feedreader)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "de,en;q=0.7",
    "Accept-Encoding": "gzip",  # Andere Verfahren packen so dicht, dass schon wenige Bytes den Speicher fuellen.
}


_certificates = functools.cache(httpx.create_ssl_context)  # Sie zu laden, dauert 0,13 s. So lange stuende sonst bei jedem Abruf das Gespraech.


class Unreachable(ValueError):
    """Warum es nicht ging, als Satz fuer den Nutzer"""


@dataclass
class Page:
    url: str  # Nach allen Umleitungen
    status: int
    kind: str  # Zum Beispiel „text/html“
    headers: dict[str, str]
    data: bytes


def allowed(address: str, port: int) -> bool:
    """Nur das offene Internet und nur dessen uebliche Ports. IPv6 bleibt aussen vor, dort fuehren mehrere Schreibweisen ins eigene Netz."""
    try:
        found = ipaddress.IPv4Address(address)
    except ValueError:
        return False
    return port in (80, 443) and found.is_global and not found.is_multicast


async def look_up(host: str, port: int) -> list[str]:
    found = await asyncio.get_running_loop().getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_STREAM)
    return [entry[4][0] for entry in found]


async def checked(host: str, port: int) -> str:
    """Mit der Adresse, die das liefert, wird verbunden, und nur mit ihr. Beim zweiten Nachsehen fuehrte derselbe Name vielleicht woanders hin."""
    try:
        found = await look_up(host, port)
    except (OSError, UnicodeError):
        found = []
    if not found:
        raise Unreachable(f"Die Adresse „{_readable(host)}“ gibt es nicht, oder der Laptop ist gerade nicht im Internet.")
    if not all(allowed(address, port) for address in found):
        raise Unreachable(f"„{_readable(host)}“ liegt nicht im offenen Internet. Aus deinem eigenen Netz ruft Nova nichts ab.")
    return found[0]


def _readable(host: str) -> str:
    """Umlaute stehen in einer Anfrage als „xn--…“."""
    try:
        return httpx.URL(scheme="http", host=host).host
    except (httpx.InvalidURL, UnicodeError):
        return host


async def _checked(url: httpx.URL) -> tuple[str, int]:
    port = url.port or {"http": 80, "https": 443}.get(url.scheme, 0)
    if not port or not url.host:
        raise Unreachable("Das ist keine Internetadresse. Sie beginnt mit https://.")
    if url.userinfo:
        raise Unreachable("Adressen mit Benutzername und Passwort gehen hier nicht.")
    return await checked(url.raw_host.decode(), port), port


async def fetch(url: str) -> Page:
    """Eine Seite holen. Der Server erfaehrt dabei nichts ueber den Nutzer, und Cookies gibt es nicht."""
    try:
        async with asyncio.timeout(SECONDS):
            target = httpx.URL(url)
            for _ in range(HOPS + 1):
                page = await _get(target)
                if page.status not in (301, 302, 303, 307, 308) or not (location := page.headers.get("location")):
                    return page
                target = target.join(location)
    except (httpx.InvalidURL, UnicodeError):
        raise Unreachable("Das ist keine gültige Internetadresse.") from None
    except (httpx.HTTPError, OSError, TimeoutError, zlib.error):
        raise Unreachable(f"„{httpx.URL(url).host}“ antwortet nicht.") from None
    raise Unreachable("Die Seite wird immer weitergeleitet und kommt nirgends an.")


async def _get(url: httpx.URL) -> Page:
    address, port = await _checked(url)
    host = url.raw_host.decode()
    known = await asyncio.to_thread(_certificates)
    async with httpx.AsyncClient(verify=known, trust_env=False, timeout=SECONDS) as client:  # Je Abruf ein neuer: So bleibt kein Cookie und keine Verbindung.
        request = client.build_request(
            "GET", url.copy_with(host=address, port=port, fragment=None),
            headers=_HEADERS | {"Host": url.netloc.decode()}, extensions={"sni_hostname": host},
        )  # fmt: skip
        answer = await client.send(request, stream=True)
        try:
            packed = answer.headers.get("content-encoding", "").strip().lower()
            if packed not in ("", "identity", "gzip"):
                raise Unreachable("Die Seite ist so verpackt, dass Nova sie nicht lesen kann.")
            data, unpack = bytearray(), zlib.decompressobj(wbits=31)  # 31: gzip
            async for piece in answer.aiter_raw(65536):  # httpx entpackte jedes Stueck ganz, und aus 220 Bytes werden dabei leicht 30 MB.
                data += unpack.decompress(piece, MOST + 1 - len(data)) if packed == "gzip" else piece
                if len(data) > MOST:
                    raise Unreachable("Die Seite ist zu groß.")
        finally:
            await answer.aclose()
    return Page(str(url), answer.status_code, answer.headers.get("content-type", "").partition(";")[0].strip().lower(), dict(answer.headers), bytes(data))
