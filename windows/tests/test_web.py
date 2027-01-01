"""Der Abruf aus dem Internet: Was darf er, was nicht? Alles gegen einen kleinen Server auf diesem Rechner, nichts geht hinaus.

    .venv/Scripts/python.exe -X utf8 -m unittest tests.test_web
"""

import asyncio
import contextlib
import gzip
import json
import os
import socket
import tempfile
import tracemalloc
import unittest
import unittest.mock
from pathlib import Path

from agent import chrome, web


class Site:
    """Ein kleiner Webserver. `pages` sagt zu jedem Pfad, was er antwortet, `asked` merkt sich jede Anfrage samt Kopfzeilen."""

    def __init__(self) -> None:
        self.pages: dict[str, tuple[int, dict[str, str], bytes]] = {}
        self.asked: list[tuple[str, dict[str, str]]] = []
        self.endless = self.slow = False
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._answer, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        self._server.close()

    def page(self, path: str, body: str | bytes, kind: str = "text/html; charset=utf-8", status: int = 200, **headers: str) -> str:
        data = body.encode() if isinstance(body, str) else body
        self.pages[path] = status, {"Content-Type": kind} | {name.replace("_", "-"): value for name, value in headers.items()}, data
        return self.url(path)

    def url(self, path: str = "/", host: str = "beispiel.test") -> str:
        return f"http://{host}:{self.port}{path}"

    async def _answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
            path = head[0].split()[1]
            self.asked.append((path, {name.lower(): value.strip() for name, _, value in (line.partition(":") for line in head[1:]) if name}))
            status, headers, body = self.pages.get(path, (404, {}, b"Nicht da"))
            if self.slow:
                await asyncio.sleep(5)
            lines = [f"HTTP/1.1 {status} X", *(f"{name}: {value}" for name, value in headers.items()), "Connection: close"]
            writer.write("\r\n".join([*lines, "", ""]).encode() + body)
            while self.endless:
                writer.write(b"x" * 65536)
                await writer.drain()
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()


class Online(unittest.IsolatedAsyncioTestCase):
    """Jeder Name fuehrt zu diesem Server, und nur zu ihm darf der Abruf."""

    async def asyncSetUp(self) -> None:
        self.site = Site()
        await self.site.start()
        self.addAsyncCleanup(self.site.stop)
        self.looked_up: list[str] = []
        self.names: dict[str, list[str]] = {}

        async def look_up(host: str, port: int) -> list[str]:
            self.looked_up.append(host)
            return self.names.get(host, ["127.0.0.1"])

        self.enterContext(unittest.mock.patch.object(web, "look_up", look_up))
        self.enterContext(unittest.mock.patch.object(web, "allowed", lambda address, port: (address, port) == ("127.0.0.1", self.site.port)))


class Rules(unittest.IsolatedAsyncioTestCase):
    def test_only_public_addresses_and_web_ports(self) -> None:
        for address in ("127.0.0.1", "10.0.0.8", "192.168.178.1", "172.16.3.4", "169.254.169.254", "100.64.0.7", "0.0.0.0", "224.0.0.1", "239.1.1.1", "255.255.255.255", "::1", "fe80::1", "2001:4860:4860::8888", "kein.name"):
            self.assertFalse(web.allowed(address, 443), address)
        for port in (80, 443):
            self.assertTrue(web.allowed("8.8.8.8", port))
        for port in (22, 8420, 8443, 8080):
            self.assertFalse(web.allowed("8.8.8.8", port), port)

    async def test_nothing_on_this_computer_is_reached(self) -> None:
        with unittest.mock.patch("httpx.AsyncClient.send", side_effect=AssertionError("Das darf nicht hinaus.")):
            for url in ("http://127.0.0.1:8420/", "http://localhost/", "http://2130706433/", "http://[::1]/", "https://user:pw@example.com/", "file:///C:/Windows/win.ini",
                        "ftp://example.com/", "javascript:alert(1)", "http://", "", "http://exa mple.com/", "http://example.com:99999/"):  # fmt: skip
                with self.assertRaises(web.Unreachable, msg=url):
                    await web.fetch(url)


class Fetching(Online):
    async def test_a_page_arrives_and_the_server_learns_nothing_about_the_user(self) -> None:
        url = self.site.page("/a?b=1", gzip.compress("Grüße".encode()), "text/html; charset=utf-8", Content_Encoding="gzip", Set_Cookie="spur=1")
        with unittest.mock.patch.dict("os.environ", {"HTTP_PROXY": "http://127.0.0.1:9", "ALL_PROXY": "http://127.0.0.1:9"}):
            page = await web.fetch(url)
        self.assertEqual((page.status, page.kind, page.data.decode(), page.url), (200, "text/html", "Grüße", url))
        path, headers = self.site.asked[0]
        self.assertEqual((path, headers["host"]), ("/a?b=1", f"beispiel.test:{self.site.port}"))
        self.assertFalse({"cookie", "referer", "authorization", "from"} & headers.keys())

    async def test_only_the_checked_address_is_used(self) -> None:
        """Ein Name kann beim zweiten Nachsehen woanders hinfuehren, etwa zu Novas eigener Seite."""
        self.site.page("/", "da")
        await web.fetch(self.site.url())
        self.assertEqual(self.looked_up, ["beispiel.test"])
        self.names["gemischt.test"] = ["127.0.0.1", "192.168.178.1"]
        with self.assertRaises(web.Unreachable):
            await web.fetch(self.site.url(host="gemischt.test"))
        self.names["leer.test"] = []
        with self.assertRaises(web.Unreachable):
            await web.fetch(self.site.url(host="leer.test"))
        self.assertEqual(len(self.site.asked), 1)

    async def test_every_redirect_is_checked(self) -> None:
        self.site.page("/ziel", "angekommen")
        for number in range(6):
            self.site.page(f"/{number}", "", status=302, Location=f"/{number + 1}" if number < 5 else self.site.url("/ziel", "anderswo.test"), Set_Cookie="spur=1")
        page = await web.fetch(self.site.url("/1"))
        self.assertEqual((page.data, page.url), (b"angekommen", self.site.url("/ziel", "anderswo.test")))
        self.assertEqual(self.looked_up, ["beispiel.test"] * 5 + ["anderswo.test"])
        self.assertFalse(any("cookie" in headers for _, headers in self.site.asked))
        with self.assertRaisesRegex(web.Unreachable, "weitergeleitet"):
            await web.fetch(self.site.url("/0"))
        self.names["innen.test"] = ["192.168.178.1"]
        for target in ("http://innen.test/", "http://127.0.0.1:1/", "file:///C:/geheim.txt"):
            before = len(self.site.asked)
            with self.assertRaises(web.Unreachable):
                await web.fetch(self.site.page("/um", "", status=301, Location=target))
            self.assertEqual(len(self.site.asked), before + 1)

    async def test_what_is_packed_does_not_fill_the_memory(self) -> None:
        """Wenige Bytes koennen Gigabytes ergeben. Gezaehlt wird deshalb schon beim Entpacken."""
        url = self.site.page("/", gzip.compress(bytes(50_000_000)), Content_Encoding="gzip")
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        with self.assertRaisesRegex(web.Unreachable, "zu groß"):
            await web.fetch(url)
        self.assertLess(tracemalloc.get_traced_memory()[1], 3 * web.MOST)
        for packed, name in ((gzip.compress(gzip.compress(b"x")), "gzip, gzip"), (b"x", "br"), (b"kein gzip", "gzip")):
            with self.assertRaises(web.Unreachable, msg=name):
                await web.fetch(self.site.page("/", packed, Content_Encoding=name))
        self.assertEqual((await web.fetch(self.site.page("/", b"x", Content_Encoding="identity"))).data, b"x")

    async def test_neither_size_nor_time_is_endless(self) -> None:
        self.site.page("/", "x")
        self.site.endless = True
        with unittest.mock.patch.object(web, "MOST", 300_000), self.assertRaisesRegex(web.Unreachable, "zu groß"):
            await web.fetch(self.site.url())
        self.site.endless, self.site.slow = False, True
        with unittest.mock.patch.object(web, "SECONDS", 0.2), self.assertRaisesRegex(web.Unreachable, "antwortet nicht"):
            await web.fetch(self.site.url())
        with self.assertRaisesRegex(web.Unreachable, "antwortet nicht"):
            with unittest.mock.patch.object(web, "allowed", lambda *_: True):
                await web.fetch("http://beispiel.test:1/")


@unittest.skipUnless(chrome.program(), "Chrome fehlt")
class Rendering(Online):
    async def test_chrome_sees_what_scripts_write_and_reaches_nothing_on_its_own(self) -> None:
        """Der einzige Test mit echtem Chrome. Die Seite versucht alles, um an Novas eigene Seite zu kommen."""
        nova = Site()
        await nova.start()
        self.addAsyncCleanup(nova.stop)
        nova.page("/", "Novas Seite")
        self.site.page("/text.js", "document.querySelector('p').textContent = 'Erst das Skript schreibt diesen Text.'", "text/javascript")
        self.site.page("/bild.png", b"\x89PNG", "image/png")
        inside = f"127.0.0.1:{nova.port}"
        url = self.site.page("/", f"""<!doctype html><title>Artikel</title><p>leer</p><img src="/bild.png"><script src="/text.js"></script>
          <iframe src="http://{inside}/"></iframe><script>
          alert("Halt"); fetch("http://{inside}/", {{mode: "no-cors"}}).catch(() => 0); new WebSocket("ws://{inside}/ws"); open("http://{inside}/");
          navigator.sendBeacon("http://{inside}/", "x");</script>""")
        folder = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        with unittest.mock.patch.object(tempfile, "tempdir", folder):
            html = await chrome.render(url)
        self.assertIn("Erst das Skript schreibt diesen Text.", html)
        self.assertEqual(nova.asked, [])
        self.assertEqual({path for path, _ in self.site.asked} - {"/favicon.ico"}, {"/", "/text.js"})
        self.assertEqual(os.listdir(folder), [])  # Auch sein Profil ist wieder weg.

    async def test_a_page_leaves_no_file_and_asks_nobody_past_the_filter(self) -> None:
        """Ein Download laege im echten Ordner des Nutzers. Hier zeigt das Profil deshalb auf einen eigenen. WebRTC fragt am Filter vorbei, ueber UDP."""
        folder = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        saved = Path(folder, "gespeichert")
        saved.mkdir()
        start = chrome._start

        def prepared(program: str, profile: str):
            Path(profile, "Default").mkdir()
            Path(profile, "Default", "Preferences").write_text(json.dumps({"download": {"default_directory": str(saved), "prompt_for_download": False}}), encoding="utf-8")
            return start(program, profile)

        heard = []
        ear = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ear.bind(("127.0.0.1", 0))
        ear.setblocking(False)
        self.addCleanup(ear.close)
        self.site.page("/datei.exe", b"MZ" * 500, "application/octet-stream", Content_Disposition="attachment; filename=datei.exe")
        url = self.site.page("/", f"""<!doctype html><p>Text</p><script>
          setTimeout(() => location.href = "/datei.exe", 100);
          const call = new RTCPeerConnection({{iceServers: [{{urls: "stun:127.0.0.1:{ear.getsockname()[1]}"}}]}});
          call.createDataChannel("x"); call.createOffer().then((offer) => call.setLocalDescription(offer));</script>""")
        with unittest.mock.patch.object(chrome, "_start", prepared), unittest.mock.patch.object(chrome, "CALM", 2):
            self.assertIn("Text", await chrome.render(url))
        with contextlib.suppress(BlockingIOError):
            heard.append(ear.recv(100))
        self.assertIn("/datei.exe", [path for path, _ in self.site.asked])
        self.assertEqual(([file.name for file in saved.iterdir()], heard), ([], []))


if __name__ == "__main__":
    unittest.main()
