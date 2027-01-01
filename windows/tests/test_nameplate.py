"""Das Namensschild im Heimnetz: Wer nach dem Namen des PCs fragt, bekommt seine Adresse, und nichts bringt es zum Schweigen.

    .venv/Scripts/python.exe -m unittest tests.test_nameplate

Gefragt wird nur auf 127.0.0.1 und an einem freien Anschluss, nie am echten 5353. Der Rechnername ist erfunden.
"""

import asyncio
import random
import socket
import ssl
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.applications import Starlette

from agent import nameplate, phone
from agent.nameplate import GROUP, Nameplate, answer

HERE, HOME, NAME = "127.0.0.1", "192.168.1.20", "nova-probe"

# Dieselben Bytes wie in NameSearchTest.kt. So passen App und Laptop zusammen, ohne dass einer den anderen startet.
ASKED = "0a 4e6f76612d50726f6265 05 6c6f63616c 00 0001 0001"  # Nova-Probe.local, Art A
QUESTION = bytes.fromhex(f"1234 0000 0001 0000 0000 0000 {ASKED}")
ANSWER = bytes.fromhex(f"1234 8400 0001 0001 0000 0000 {ASKED} c00c 0001 0001 0000000a 0004 c0a80114")


def question(name: str, kind: int = 1, net: int = 1, head: str = "1234 0000 0001 0000 0000 0000") -> bytes:
    labels = b"".join(bytes([len(part)]) + part for part in name.encode().split(b"."))
    return bytes.fromhex(head) + labels + b"\0" + struct.pack("!2H", kind, net)


def reply(asked: bytes, address: str | None = HOME) -> bytes:
    """So muss die Antwort auf diese Frage aussehen. Ohne `address` sagt sie nur, dass es so eine Angabe hier nicht gibt."""
    record = bytes.fromhex("c00c 0001 0001 0000000a 0004") + socket.inet_aton(address) if address else b""
    return asked[:2] + bytes.fromhex(f"8400 0001 000{len(record) // 16} 0000 0000") + asked[12:] + record


class Answers(unittest.TestCase):
    def test_app_and_pc_understand_each_other(self):
        self.assertEqual(answer(QUESTION, NAME, HOME), ANSWER)

    def test_only_its_own_name_counts(self):
        for name in ("nova-prob.local", "nova-probe2.local", "nova-probe", "nova-probe.lokal", "nova-probe.local.fritz.box", "x.nova-probe.local"):
            self.assertIsNone(answer(question(name), NAME, HOME), name)

    def test_capital_letters_do_not_matter(self):
        """Windows schreibt Rechnernamen gern gross. Nach Umlauten fragt die App genau so, wie der PC sie beim Koppeln genannt hat."""
        for own, asked in (("nova-probe", "NOVA-Probe.LOCAL"), ("NOVA-PROBE", "nova-probe.local"), ("NOVA-PRÜFUNG", "NOVA-PRÜFUNG.local")):
            query = question(asked)
            self.assertEqual(answer(query, own, HOME), reply(query), own)

    def test_android_may_ask_for_itself(self):
        """Nach IPv6 gefragt ist die Antwort leer. Ganz ohne wartete Android vergeblich."""
        more = bytes.fromhex("00 0029 04d0 0000 0000 0000")  # Ein Anhang, den die Antwort nicht wiederholt
        for kind, address in ((1, HOME), (28, None), (16, None), (255, HOME)):
            for net in (1, 0x8001):  # Das zweite heisst: Antworte nur mir.
                query = question("Nova-Probe.local", kind, net, "1234 0120 0001 0000 0000 0001")
                self.assertEqual(answer(query + more, NAME, HOME), reply(query, address), (kind, net))

    def test_nonsense_is_no_question(self):
        name = "0a 4e6f76612d50726f6265"
        heads = {
            "zwei Fragen": "0000 0002", "gar keine Frage": "0000 0000", "viele Fragen": "0000 ffff", "schon eine Antwort": "8400 0001",
            "ein anderer Auftrag": "2800 0001", "eine Fehlermeldung": "0003 0001",
        }  # fmt: skip
        bodies = {
            "ohne Frage": "", "Zeiger statt Name": "c00c 0001 0001", "Zeiger im Namen": f"{name} c00c 0001 0001",
            "Zeiger auf sich selbst": f"{name} c017 0001 0001", "Name ohne Ende": f"{name} 05 6c6f63616c 0001 0001",
            "zu langer Teil": f"ff{ASKED[2:]}", "ein anderes Netz": f"{ASKED[:-4]}0003",
        }  # fmt: skip
        nonsense = {title: f"1234 {head} 0000 0000 0000 {ASKED} {ASKED}" for title, head in heads.items()}
        nonsense |= {title: f"1234 0000 0001 0000 0000 0000 {body}" for title, body in bodies.items()}
        nonsense |= {"leer": "", "nur Nullen": "00" * 9_000, "9.000 Byte": "ff" * 9_000, "die eigene Antwort": ANSWER.hex()}
        for title, query in nonsense.items():
            self.assertIsNone(answer(bytes.fromhex(query), NAME, HOME), title)
        for length in range(len(QUESTION)):
            self.assertIsNone(answer(QUESTION[:length], NAME, HOME), f"{length} Byte")

    def test_it_never_says_more_than_needed(self):
        """Sonst taugte es als Verstaerker: wenig fragen, unter falschem Absender, und ein anderer bekommt viel."""
        for more in (1, 512, 9_000 - len(QUESTION)):
            self.assertEqual(answer(QUESTION + bytes(more), NAME, HOME), ANSWER)

    def test_chance_finds_no_gap(self):
        chance, answered = random.Random(7), 0
        for _ in range(20_000):
            query = bytearray(QUESTION + bytes(chance.randrange(40)))
            for _ in range(chance.randrange(4)):
                query[chance.randrange(len(query))] = chance.randrange(256)
            if found := answer(bytes(query), NAME, HOME):
                asked, answered = query[: len(QUESTION)], answered + 1
                self.assertIn(found, (reply(asked), reply(asked, None)))
        self.assertGreater(answered, 5_000)

    def test_a_name_nobody_can_ask_for_does_no_harm(self):
        """In einen Teil eines Namens passen 63 Byte, ein Umlaut braucht zwei. Nach laengeren fragt auch die App nicht."""
        self.assertIsNotNone(answer(question("n" * 63 + ".local"), "N" * 63, HOME))
        for name in ("", "n" * 64, "ü" * 32, "n" * 300):
            label = name.encode()
            for query in (QUESTION, QUESTION[:12] + bytes([len(label) % 256]) + label + QUESTION[-11:]):
                self.assertIsNone(answer(query, name, HOME), len(label))


class Network(unittest.IsolatedAsyncioTestCase):
    """Ein Heimnetz aus einem einzigen Rechner. Auch Rundrufe verlassen ihn nicht."""

    def setUp(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind((HERE, 0))
            self.port = probe.getsockname()[1]

    def asker(self, address=HERE, port=0):
        """Fragt wie die App von einem eigenen Anschluss aus."""
        asker = self.enterContext(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        asker.setblocking(False)
        asker.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(HERE))
        asker.bind((address, port))
        return asker

    async def heard(self, asker, seconds=5):
        """Die naechste Antwort. None: Bis dahin kam keine."""
        try:
            return (await asyncio.wait_for(asyncio.get_running_loop().sock_recvfrom(asker, 2_000), seconds))[0]
        except TimeoutError:
            return None

    async def ask(self, query=QUESTION, **patience):
        asker = self.asker()
        asker.sendto(query, (GROUP, self.port))
        return await self.heard(asker, **patience)

    def occupy(self):
        """Ein anderes Programm will den Anschluss fuer sich allein."""
        other = self.enterContext(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        other.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        other.bind((HERE, self.port))


class Hanging(Network):
    REPLY = reply(QUESTION, HERE)

    def hang(self, name=NAME):
        plate = Nameplate(name, HERE, self.port)
        self.addCleanup(plate.close)
        return plate

    async def test_it_answers_whoever_asks_like_the_app(self):
        self.hang()
        asker = self.asker()
        asker.sendto(QUESTION, (GROUP, self.port))
        self.assertEqual(await self.heard(asker), self.REPLY)
        self.assertIsNone(await self.heard(asker, 0.3))  # Je Frage nur einmal

    async def test_other_nameplates_get_no_answer(self):
        """Sie fragen vom selben Anschluss aus, an dem es selbst haengt, und erwarten eine andere Art von Antwort."""
        self.hang()
        for port, seconds, wanted in ((self.port, 0.3, None), (0, 5, self.REPLY)):
            asker = self.asker("127.0.0.2", port)
            asker.sendto(QUESTION, (HERE, self.port))
            self.assertEqual(await self.heard(asker, seconds), wanted)

    async def test_the_port_is_shared(self):
        """Am echten Anschluss hoeren auch Chrome und Windows zu."""
        self.hang()
        self.hang("Nova-Zwei")
        self.assertEqual(await self.ask(), self.REPLY)
        other = question("nova-zwei.local")
        self.assertEqual(await self.ask(other), reply(other, HERE))

    async def test_nonsense_and_hasty_people_do_not_silence_it(self):
        self.hang()
        for nonsense in (b"", QUESTION[:20], ANSWER, b"\xff" * 9_000, QUESTION + bytes(40_000)):
            self.asker().sendto(nonsense, (HERE, self.port))
        for _ in range(3):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as hasty:  # Schon weg, wenn die Antwort kommt. Windows meldet das als Fehler.
                hasty.sendto(QUESTION, (HERE, self.port))
        self.assertEqual(await self.ask(), self.REPLY)

    async def test_trouble_with_the_network_passes(self):
        """Der fertige Empfaenger von asyncio hoerte nach so einem Fehler nie wieder zu. Und bleibt der Fehler, soll der Rechner nicht heiss laufen."""
        self.hang()
        await asyncio.sleep(0)
        proactor, tries = asyncio.get_running_loop()._proactor, 0
        receive = proactor.recvfrom

        def troubled(*values):
            nonlocal tries
            tries += 1
            if tries > 1_000:  # Sonst hinge der Test, statt zu scheitern.
                return receive(*values)
            raise OSError(10052, "Das Netz ist weg")

        with patch.object(proactor, "recvfrom", troubled):
            self.asker().sendto(b"weckt es auf", (HERE, self.port))
            await asyncio.sleep(0.3)
        self.assertEqual(await self.ask(), self.REPLY)
        self.assertLess(tries, 30)

    async def test_a_flood_leaves_room_for_the_talk(self):
        """Das Gespraech laeuft in derselben Schleife. Auch wenn schon die naechste Frage wartet, kommt es dazwischen dran."""
        self.hang()
        await asyncio.sleep(0)
        asker, turns, seen = self.asker(), 0, []
        with patch.object(nameplate, "answer", lambda *_: seen.append(turns)):
            for _ in range(100):
                asker.sendto(QUESTION, (HERE, self.port))
            async with asyncio.timeout(5):
                while len(seen) < 100:
                    await asyncio.sleep(0)
                    turns += 1
        self.assertEqual(len(set(seen)), 100)

    async def test_no_answer_leaves_the_home_network(self):
        """Den Absender einer Frage kann jeder faelschen. Hinter dem ersten Router ist Schluss."""
        self.assertEqual(self.hang()._door.getsockopt(socket.IPPROTO_IP, socket.IP_TTL), 1)

    async def test_once_taken_down_it_is_gone(self):
        plate = self.hang()
        self.assertEqual(await self.ask(), self.REPLY)
        plate.close()
        self.assertIsNone(await self.ask(seconds=0.3))
        self.assertTrue(plate._task.done())  # Sonst liefe nach jedem Netzwechsel eine Schleife mehr leer.
        self.occupy()  # Der Anschluss ist wieder frei.
        with self.assertRaises(OSError):
            Nameplate(NAME, HERE, self.port)


class AtTheDoor(Network):
    """Es haengt genau so lange, wie der Zugang fuer Handys offen ist. Der glaubt hier, er sei im Heimnetz, und bleibt doch auf diesem Rechner."""

    def setUp(self):
        super().setUp()
        self.folder, listen = Path(self.enterContext(tempfile.TemporaryDirectory())), phone._listen
        self.enterContext(patch.object(phone, "_listen", lambda _, port: listen(HERE, port)))
        self.enterContext(patch.object(phone, "Nameplate", self.hang))
        self.enterContext(patch.object(socket, "gethostname", lambda: NAME))

    def hang(self, name, address):
        """Nennt die Adresse im Heimnetz, lauscht aber nur hier."""
        plate = Nameplate(name, HERE, self.port)
        plate._address = address
        return plate

    async def open(self, address=HOME):
        door = await phone._Door.open(Starlette(), address, 0, phone.certificate(address, self.folder))
        self.addAsyncCleanup(door.close)
        _, writer = await asyncio.open_connection(*door._listener.getsockname(), ssl=ssl._create_unverified_context())  # Handys kommen herein.
        writer.close()
        return door

    async def test_it_comes_and_goes_with_the_door(self):
        door = await self.open()
        self.assertEqual(await self.ask(), ANSWER)
        await door.close()
        self.assertIsNone(await self.ask(seconds=0.3))

    async def test_after_a_move_it_names_the_new_address(self):
        """Dafuer ist es da: Der PC hat eine neue Adresse, und die App findet ihn trotzdem."""
        address = HOME
        phones = phone.Phones(0, lambda: None, lambda _: None, folder=self.folder)
        phones._find = lambda: address
        with patch.object(phone, "_LOOK_EVERY", 0.02), patch.object(phone, "firewall", lambda *_: "open"):
            running = asyncio.create_task(phones.run(Starlette()))
            await phones.switch(True)
            self.assertEqual(await self.ask(), ANSWER)
            address = "192.168.1.7"
            async with asyncio.timeout(10):
                while phones.address != address:
                    await asyncio.sleep(0.02)
            self.assertEqual(await self.ask(), reply(QUESTION, address))
            running.cancel()
            await asyncio.wait([running])
        self.assertIsNone(await self.ask(seconds=0.3))

    async def test_the_door_opens_without_it(self):
        self.occupy()
        with self.assertLogs("agent.phone", "WARNING") as log:
            door = await self.open()
        self.assertEqual((len(log.records), door._plate), (1, None))
        await door.close()

    async def test_over_usb_nobody_looks_for_it(self):
        await self.open(HERE)
        self.assertIsNone(await self.ask(seconds=0.3))


if __name__ == "__main__":
    unittest.main()
