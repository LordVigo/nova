"""Die Pforte vor Novas Browser: Was laesst sie hinaus, was nicht? Alles gegen kleine Server auf diesem Rechner, nichts geht hinaus.

    .venv/Scripts/python.exe -X utf8 -m unittest tests.test_gate
"""

import asyncio
import unittest
import unittest.mock

from agent import gate, web
from agent.gate import Gate

from .test_web import Online, Site


class Passing(Online):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.nova = Site()  # Steht fuer Novas eigene Seite auf demselben Rechner.
        await self.nova.start()
        self.addAsyncCleanup(self.nova.stop)
        self.nova.page("/", "Novas Seite")
        self.gate = Gate()
        self.port = await self.gate.start()
        self.addAsyncCleanup(self.gate.stop)

    async def ask(self, *pieces: bytes, until_end: bool = True) -> bytes:
        """Wie Chrome mit einem Proxy spricht. Liefert alles, was zurueckkommt."""
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        self.addCleanup(writer.close)
        for piece in pieces:
            writer.write(piece)
            await writer.drain()
        async with asyncio.timeout(5):
            return await (reader.read() if until_end else reader.readuntil(b"\r\n\r\n"))

    async def test_a_simple_request_arrives_without_what_was_meant_for_the_gate(self) -> None:
        url = self.site.page("/a?b=1", "Grüße")
        answer = await self.ask(f"GET {url} HTTP/1.1\r\nHost: beispiel.test:{self.site.port}\r\nProxy-Connection: keep-alive\r\nProxy-Authorization: x\r\nCookie: a=1\r\n\r\n".encode())
        self.assertTrue(answer.startswith(b"HTTP/1.1 200"))
        self.assertTrue(answer.endswith("Grüße".encode()))
        path, headers = self.site.asked[0]
        self.assertEqual((path, headers["host"], headers["cookie"], headers["connection"]), ("/a?b=1", f"beispiel.test:{self.site.port}", "a=1", "close"))
        self.assertFalse({"proxy-connection", "proxy-authorization"} & headers.keys())
        self.assertEqual(self.gate.refused, {})

    async def test_a_second_request_does_not_slip_through_behind_the_first(self) -> None:
        """Sonst ginge sie ungeprueft an den Rechner der ersten, samt ihren Cookies."""
        first = f"GET {self.site.page('/eins', 'Eins')} HTTP/1.1\r\nHost: x\r\n\r\n".encode()
        second = f"GET {self.site.page('/zwei', 'Zwei')} HTTP/1.1\r\nHost: x\r\n\r\n".encode()
        answer = await self.ask(first + second)
        self.assertIn(b"Eins", answer)
        self.assertNotIn(b"Zwei", answer)
        self.assertEqual([path for path, _ in self.site.asked], ["/eins"])

    async def test_a_form_is_sent_with_its_content(self) -> None:
        sent = []

        async def receive(reader, writer):
            head = await reader.readuntil(b"\r\n\r\n")
            sent.append((head.split(b"\r\n")[0], await reader.readexactly(9)))
            writer.write(b"HTTP/1.1 103 Early Hints\r\nLink: x\r\n\r\nHTTP/1.1 200 OK\r\nConnection: keep-alive\r\nContent-Length: 2\r\n\r\nok")
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(receive, "127.0.0.1", 0)
        self.addCleanup(server.close)
        port = server.sockets[0].getsockname()[1]
        with unittest.mock.patch.object(web, "allowed", lambda *_: True):
            answer = await self.ask(f"POST http://beispiel.test:{port}/weg HTTP/1.1\r\nContent-Length: 9\r\n\r\n".encode(), b"name=Nova")
        self.assertEqual(sent, [(b"POST /weg HTTP/1.1", b"name=Nova")])
        self.assertTrue(answer.startswith(b"HTTP/1.1 200 OK"))
        self.assertIn(b"Connection: close", answer)
        self.assertNotIn(b"keep-alive", answer)

    async def test_a_tunnel_carries_both_ways_to_the_checked_address_only(self) -> None:
        self.site.page("/", "durch den Tunnel")
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        self.addCleanup(writer.close)
        writer.write(f"CONNECT beispiel.test:{self.site.port} HTTP/1.1\r\nHost: beispiel.test:{self.site.port}\r\n\r\n".encode())
        self.assertIn(b" 200 ", await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5))
        writer.write(b"GET / HTTP/1.1\r\n\r\n")
        self.assertIn("durch den Tunnel".encode(), await asyncio.wait_for(reader.read(), 5))
        self.assertEqual(self.looked_up, ["beispiel.test"])

    async def test_nothing_in_the_own_network_is_reached(self) -> None:
        self.names |= {"innen.test": ["192.168.178.1"], "gemischt.test": ["127.0.0.1", "10.0.0.8"], "leer.test": []}
        nova, site = self.nova.port, self.site.port
        for target in (f"127.0.0.1:{nova}", f"localhost:{nova}", f"[::1]:{nova}", "192.168.178.1:80", f"innen.test:{site}", f"gemischt.test:{site}", f"leer.test:{site}", f"127.0.0.1:{self.port}"):
            for request in (f"CONNECT {target} HTTP/1.1\r\n\r\n", f"GET http://{target}/ HTTP/1.1\r\n\r\n"):
                with self.subTest(request):
                    self.gate.refused.clear()
                    answer = await self.ask(request.encode())
                    self.assertTrue(answer.startswith(b"HTTP/1.1 403"), answer)
                    self.assertTrue(answer.endswith(b"\r\n\r\n"))  # Ohne Inhalt, sonst hielte ihn jemand fuer die Seite.
                    self.assertEqual([*self.gate.refused], [target.rpartition(":")[0].strip("[]")])
                    self.assertRegex([*self.gate.refused.values()][0], "liegt nicht im offenen Internet|gibt es nicht")
        self.assertEqual((self.nova.asked, self.site.asked), ([], []))

    async def test_what_is_reachable_again_is_no_longer_refused(self) -> None:
        self.names["beispiel.test"] = []
        url = self.site.page("/", "da")
        await self.ask(f"GET {url} HTTP/1.1\r\n\r\n".encode())
        self.assertIn("beispiel.test", self.gate.refused)
        del self.names["beispiel.test"]
        await self.ask(f"GET {url} HTTP/1.1\r\n\r\n".encode())
        self.assertEqual(self.gate.refused, {})

    async def test_who_does_not_answer_is_named(self) -> None:
        with unittest.mock.patch.object(web, "allowed", lambda *_: True), unittest.mock.patch.object(gate, "CONNECT_SECONDS", 0.2):
            answer = await self.ask(b"CONNECT beispiel.test:1 HTTP/1.1\r\n\r\n")
        self.assertTrue(answer.startswith(b"HTTP/1.1 504"))
        self.assertEqual(self.gate.refused, {"beispiel.test": "„beispiel.test“ antwortet nicht."})

    async def test_nonsense_ends_the_connection_and_nothing_else(self) -> None:
        for request in (b"\r\n\r\n", b"GET / HTTP/1.1\r\n\r\n", b"GET ftp://beispiel.test/ HTTP/1.1\r\n\r\n", b"CONNECT beispiel.test HTTP/1.1\r\n\r\n", b"CONNECT a:99999 HTTP/1.1\r\n\r\n",
                        b"GET http://[ HTTP/1.1\r\n\r\n", f"POST {self.site.url()} HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n".encode(), b"x" * (gate._HEAD + 10) + b"\r\n\r\n"):  # fmt: skip
            with self.subTest(request[:60]):
                try:
                    self.assertEqual(await self.ask(request), b"")
                except ConnectionError:
                    pass  # Auch so darf sie enden.
        self.assertEqual(self.site.asked, [])
        self.site.page("/", "geht noch")
        self.assertIn(b"geht noch", await self.ask(f"GET {self.site.url()} HTTP/1.1\r\n\r\n".encode()))

    async def test_it_notices_when_windows_closed_the_door(self) -> None:
        self.gate._server._sockets[0].close()
        self.assertFalse(self.gate.listening)

    async def test_nothing_stays_open_when_the_gate_closes(self) -> None:
        self.site.slow = True
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        self.addCleanup(writer.close)
        writer.write(f"CONNECT beispiel.test:{self.site.port} HTTP/1.1\r\n\r\n".encode())
        await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
        self.assertTrue(self.gate.listening)
        await asyncio.wait_for(self.gate.stop(), 2)
        self.assertFalse(self.gate.listening)
        self.assertEqual(self.gate._open, set())
        with self.assertRaises(ConnectionError):
            if await asyncio.wait_for(reader.read(), 2) == b"":
                raise ConnectionResetError
        with self.assertRaises(OSError):
            await asyncio.open_connection("127.0.0.1", self.port)


if __name__ == "__main__":
    unittest.main()
