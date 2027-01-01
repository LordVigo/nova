"""Mehrere Geraete im selben Gespraech: wer den Ton hat, wer was zu sehen bekommt und was geschieht, wenn eine Verbindung abreisst.

    .venv/Scripts/python.exe -m unittest tests.test_devices

Die Verbindungen sind nachgebaut, dahinter steht der echte Agent. Nur Sprachmodell, MCP-Server, Ohren und Stimme sind ersetzt.
"""

import asyncio
import io
import json
import re
import struct
import tempfile
import time
import unittest
import unittest.mock
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
from starlette.applications import Starlette
from starlette.testclient import TestClient

from agent import chimes, clients, dialog, screen, server, vault
from agent.bell import Bell
from agent.clients import App
from agent.llama import ModelError, ToolCall, ToolStart, Usage
from agent.mcp_hub import Question
from agent.paths import REPO
from agent.phone import Phones
from agent.reminders import Call, create
from agent.settings import Settings
from agent.tts import RATE

from .test_dialog import CALL, FakeModel, FakeServer
from .test_screen import EDITOR, Desk, drawn

HEADER = struct.Struct("<BBHI")
SOUND, PICTURE = 1, 2
LONG = "Das ist wirklich ein schöner Name für einen Hund. Wie alt ist er denn inzwischen?"
FIRST = "Das ist wirklich ein schöner Name für einen Hund."
FOUND = "Heute um drei ist der Zahnarzt."
SEEN = {"id": "window:7", "kind": "window", "title": "notiz.txt", "program": "Programm 4711"}
NOTHING = {"source": None, "state": "lost"}
OVER, MUTE = [880, 590, 440], [880, 590]  # Diese Toene heissen in der App dasselbe, siehe Receipt.kt.
WAKE = ToolCall("w", "erinnerung_stellen", '{"art": "wecker", "tag": "morgen", "uhrzeit": "07:00"}')
EXAMPLES = REPO / "schnittstelle" / "beispiele"
RECORD = False  # Einmal auf True stellen, dann schreibt ein Testlauf die Beispiele neu. Danach nachsehen, ob sie sich lesen lassen.


def pitches(sound: np.ndarray) -> list[int]:
    """Welche Toene nacheinander zu hoeren sind, auf zehn Hertz genau"""
    parts = [sound[round(at * RATE) :][: round(0.15 * RATE)] for at in (0, 0.16, 0.32)]
    return list(dict.fromkeys(round(int(np.abs(np.fft.rfft(part, RATE)).argmax()), -1) for part in parts))


class Hub(FakeServer):
    """Ein Server, dessen Beschreibung verraet, was nur am PC zu sehen sein darf"""

    def describe(self) -> list[dict[str, Any]]:
        return [{"name": "Kalender", "command": "C:/geheim.exe", "state": "error", "error": "C:/geheim.exe fehlt", "size": 10, "tools": []}]


class Wire:
    """Eine Verbindung, wie sie ein Geraet aufbaut. Solange `plays` gilt, spielt sie jeden Ton sofort ab und meldet das.
    `arms`: Wie der Kern der App sagt sie nach `hello`, was dort gestellt ist, und danach zu jedem Plan, dass sie ihn uebernommen hat."""

    def __init__(self, device: str | None = None, role: str = "", *, page: str = "", again: bool = False, plays: bool = True, arms: bool = False) -> None:
        self.scope = {"type": "websocket", "device": device}
        self.query_params = {"page": page or f"seite-{id(self)}", "api": "2"} | ({"role": role} if role else {}) | ({"again": ""} if again else {})
        self.got: list[dict[str, Any]] = []
        self.sounds: list[tuple[int, int, int]] = []  # Spur, Nummer, Abtastwerte
        self.hummed: list[list[int]] = []  # Kurze Toene, die nicht zu einer Antwort gehoeren
        self.stand: dict[int, int] = {}  # So viel ist von jeder Antwort da.
        self.accepted = self.closed = False
        self.plays, self.arms = plays, arms
        self.stuck = False  # Es kommt nichts mehr durch, ohne dass die Verbindung zu waere.
        self._inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def accept(self) -> None:
        self.accepted = True

    async def receive(self) -> dict[str, Any]:
        return await self._inbox.get()

    async def send_text(self, text: str) -> None:
        if self.stuck:
            await asyncio.Event().wait()
        self.got.append(message := json.loads(text))
        if message["type"] == "flush":
            stood = self.stand.pop(message["id"], 0)  # Danach zaehlt es wieder ab null.
            self.send("flushed", id=message["id"], samples=stood if self.plays else self.heard)
        if self.arms and message["type"] in ("hello", "plan"):
            self.arm(message)

    heard = 0  # So viel war von der Antwort zu hoeren, wenn sie nicht von selbst abspielt.

    async def send_bytes(self, data: bytes) -> None:
        if self.stuck:
            await asyncio.Event().wait()
        _, lane, _, number = HEADER.unpack_from(data)
        samples = (len(data) - HEADER.size) // 2
        self.sounds.append((lane, number, samples))
        if lane == 1:
            self.hummed.append(pitches(np.frombuffer(data, np.int16, offset=HEADER.size)))
        if lane == 0:
            self.stand[number] = self.stand.get(number, 0) + samples
            if self.plays:
                self.send("played", id=number, samples=self.stand[number], level=0.2)

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        self.closed = True
        self._inbox.put_nowait({"type": "websocket.disconnect", "code": code})

    # Was das Geraet tut

    def send(self, kind: str, /, **fields: Any) -> None:
        self._inbox.put_nowait({"type": "websocket.receive", "text": json.dumps({"type": kind, **fields})})

    def speak(self, blocks: int = 1, level: float = 0.25) -> None:
        for _ in range(blocks):
            block = np.full(512, round(level * 32767), np.int16)
            self._inbox.put_nowait({"type": "websocket.receive", "bytes": HEADER.pack(SOUND, 0, 0, 0) + block.tobytes()})

    def show(self, number: int, jpeg: bytes = b"bild") -> None:
        self._inbox.put_nowait({"type": "websocket.receive", "bytes": HEADER.pack(PICTURE, 0, 0, number) + jpeg})

    def arm(self, plan: dict[str, Any], *problems: str, **heard: int) -> None:
        self.send("armed", rev=plan.get("rev", 0), epoch=plan.get("epoch", ""), problems=[*problems], heard=heard)

    def tear(self) -> None:
        """Die Verbindung reisst ab."""
        self._inbox.put_nowait({"type": "websocket.disconnect", "code": 1006})

    # Was bei ihm ankam

    def kinds(self) -> list[str]:
        return [message["type"] for message in self.got]

    def last(self, kind: str) -> dict[str, Any] | None:
        return next((message for message in reversed(self.got) if message["type"] == kind), None)

    def all(self, kind: str) -> list[dict[str, Any]]:
        return [message for message in self.got if message["type"] == kind]


class Devices(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.enterContext(unittest.mock.patch.object(vault, "write_atomic"))
        self.enterContext(unittest.mock.patch.object(Settings, "save"))
        self.enterContext(unittest.mock.patch("agent.llama._EXE", Path("gibt-es-nicht.exe")))  # Hier darf nie ein echtes Modell starten.
        self.enterContext(unittest.mock.patch("agent.heat.degrees", lambda: 0.0))  # Sonst wartet ein Auftrag, wenn der Laptop gerade warm ist.
        self.enterContext(unittest.mock.patch("agent.dialog.pause", lambda *_: 0.0))  # Hier zaehlt, wer welche Stuecke bekommt. Atempausen waeren eigene.
        self.agent = self.nova()

    def nova(self, *steps: Any, policy: str = "ask", **settings: Any) -> server.Agent:
        """Der Agent mit diesen Antworten des Modells"""
        with (
            unittest.mock.patch.object(Settings, "load", lambda: Settings(**settings)),
            unittest.mock.patch.object(server, "Vault", unittest.mock.Mock()),
            unittest.mock.patch.object(server, "McpHub", lambda *_: Hub(policy)),
            unittest.mock.patch.object(server, "Phones", lambda *values, **more: Phones(*values, **more, folder=self.folder)),
        ):
            self.agent = agent = server.Agent(8420, notes=self.folder / "notizen")
        agent.phones.address, agent.phones._saved.on = "127.0.0.1", True
        self.dialog = dialog = agent.dialog
        self.model = dialog._llama = FakeModel(*steps)

        async def say(text: str, voice: str, speed: float = 1.0) -> np.ndarray:
            return np.zeros(480, np.int16)

        dialog._speaker, dialog._senses_loaded, dialog.load = SimpleNamespace(say=say), True, unittest.mock.AsyncMock()
        self.ears = dialog._ears = unittest.mock.Mock(tone=0.0, **{"voice.return_value": 0.0}, final=unittest.mock.AsyncMock(return_value=""), draft=unittest.mock.AsyncMock(return_value=""))
        self.tasks: list[asyncio.Task[None]] = []
        self.addAsyncCleanup(self.leave, dialog, self.tasks)
        return agent

    @staticmethod
    async def leave(dialog: Any, tasks: list[asyncio.Task[None]]) -> None:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)
        await dialog.shutdown()

    def pair(self, name: str = "Fold7", kind: str = "app") -> str:
        return self.agent.phones.pair(self.agent.phones.new_code()["code"], name, kind=kind, install=name if kind == "app" else "").id

    async def connect(self, device: str | None = None, role: str = "", **more: Any) -> Wire:
        wire = Wire(device, role, **more)
        self.tasks.append(asyncio.create_task(self.agent.connect(wire)))
        await self.until(lambda: wire.got or wire.closed)
        return wire

    async def until(self, condition: Callable[[], Any], seconds: float = 3) -> None:
        late = time.monotonic() + seconds
        while not condition():
            if time.monotonic() > late:
                self.fail("Darauf wurde vergeblich gewartet.")
            await asyncio.sleep(0.005)

    async def beat(self) -> None:
        """Die Uhr des Gespraechs laeuft mit."""
        beating = asyncio.create_task(self.dialog.heartbeat())
        self.tasks.append(beating)

    async def quiet(self) -> None:
        """Alles Laufende ist zu Ende."""
        await self.until(lambda: self.dialog._reply is None and self.dialog._speech is None and (self.dialog._settling is None or self.dialog._settling.done()))

    async def talking(self, wire: Wire, *, silent: bool = False) -> None:
        """Das Gespraech laeuft, und dieses Geraet hat den Ton. Die Begruessung ist vorbei."""
        wire.send("start")
        if not silent:
            wire.send("mic", on=True, fresh=True)
        await self.until(lambda: self.dialog.running)
        await self.quiet()
        await asyncio.sleep(0.02)

    async def speaking(self, wire: Wire, text: str) -> None:
        """Der Nutzer spricht an diesem Geraet und ist noch nicht fertig."""
        self.dialog._quiet_since -= 1  # Gleich nach einer Antwort hoert der Agent noch einen Moment weg.
        self.ears.voice.return_value, self.ears.draft.return_value, self.ears.final.return_value = 1.0, text, text
        wire.speak(16)
        await self.until(lambda: self.dialog._speech)

    async def answering(self, wire: Wire) -> int:
        """Eine Antwort laeuft und wird gerade gesprochen, aber nichts davon ist schon gehoert. Liefert ihre Nummer."""
        wire.plays = False
        wire.send("text", text="Mein Hund heißt Bodo.")
        await self.until(lambda: self.dialog._reply and self.dialog._reply.complete)
        await asyncio.sleep(0.02)
        return self.dialog._reply.number

    def writes(self, *rounds: list[Any]) -> None:
        """Das antwortet das Modell, Runde fuer Runde. An einem Ereignis wartet es, bis es gesetzt ist."""
        ahead = list(rounds)

        async def chat(*_: Any, **__: Any) -> Any:
            for step in ahead.pop(0):
                if isinstance(step, asyncio.Event):
                    await step.wait()
                else:
                    yield step
            yield Usage(100, 10, 5, 20.0, True)

        self.model.chat = chat

    async def disturb(self, event: str, pc: Wire, core: Wire, **more: Any) -> Wire:
        """Das Handy verliert den Ton. Liefert die Verbindung, die ihn danach hat."""
        now = pc if event == "geholt" else core
        if event == "geholt":
            pc.sounds.clear()
            pc.send("start")
            await self.until(lambda: self.dialog.clients.holder == "pc")
        elif event == "klingelt":
            core.send("mic", on=False, still=True)
            await self.until(lambda: not self.dialog._there.is_set() and core.last("flush"))
            core.sounds.clear()
            core.plays = True
        else:
            core.tear()
            await self.until(lambda: not self.dialog._there.is_set())
            now = await self.connect(core.scope["device"], "core", **more)
        now.send("mic", on=True, fresh=True)
        await self.until(lambda: self.dialog._there.is_set() and self.dialog._mic_on)
        return now

    def holder(self, wire: Wire) -> str | None:
        return wire.last("devices")["holder"]

    def like(self, message: dict[str, Any], name: str = "") -> None:
        """Dieselben Felder wie im Beispiel, nach dem sich auch die App richtet"""
        file = EXAMPLES / f"{name or message['type']}.json"
        if RECORD:
            file.write_text(json.dumps(message, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        example = json.loads(file.read_text(encoding="utf-8"))
        self.assertEqual({key: type(value) for key, value in message.items()}, {key: type(value) for key, value in example.items()}, message["type"])

    # --- Dasselbe Gespraech auf allen Geraeten

    async def test_two_devices_see_the_same_talk(self) -> None:
        self.nova("Rom.", LONG)
        fold = self.pair()
        pc, view, core = await self.connect(), await self.connect(fold, "view"), await self.connect(fold, "core")
        await self.talking(pc)
        pc.send("text", text="Was ist die Hauptstadt von Italien?")
        await self.until(lambda: pc.all("agent_end")[1:])
        for wire in (view, core):
            await self.until(lambda wire=wire: wire.all("agent_end")[1:])
            kinds = {"user_final", "agent_begin", "agent_text", "agent_audio", "agent_end", "phase"} | ({"stats"} if wire is view else set())
            shown = [[message for message in each.got if message["type"] in kinds] for each in (pc, wire)]
            self.assertEqual(shown[1], shown[0])
        await self.answering(pc)
        self.dialog._learned = 100
        self.ears.voice.return_value = 1.0
        pc.speak(4)  # Er spricht hinein: Die Antwort wird leiser.
        await self.until(lambda: "duck" in pc.kinds())
        pc.send("interrupt")
        await self.until(lambda: "flush" in pc.kinds())
        await asyncio.sleep(0.05)
        for wire in (view, core):
            self.assertEqual(({"duck", "flush", "sound", "mute"} & set(wire.kinds()), wire.sounds), (set(), []))
        self.assertGreaterEqual(len(pc.sounds), 3)

    async def test_joining_does_not_end_the_talk(self) -> None:
        self.nova(LONG)
        pc = await self.connect()
        await self.talking(pc)
        number = await self.answering(pc)
        view = await self.connect(self.pair(), "view")
        await asyncio.sleep(0.05)
        self.assertEqual((self.dialog.running, self.dialog.phase, self.dialog._reply.number), (True, "speaking", number))
        self.assertEqual((view.got[0]["type"], view.got[0]["phase"], pc.last("phase")["phase"]), ("hello", "speaking", "speaking"))
        self.assertNotIn("flush", pc.kinds())

    async def test_each_device_and_role_has_one_connection(self) -> None:
        fold = self.pair()
        pc, view, core = await self.connect(), await self.connect(fold, "view"), await self.connect(fold, "core")
        other = await self.connect(fold, "view")
        await self.until(lambda: view.closed)
        self.assertEqual((view.got[-1], pc.closed, core.closed, other.closed), ({"type": "replaced"}, False, False, False))
        shy = await self.connect(fold, "view", again=True)  # Von allein verdraengt keine Seite eine andere.
        await self.until(lambda: shy.closed)
        self.assertEqual((shy.got, other.closed), ([{"type": "replaced"}], False))
        same = await self.connect(fold, "view", page=other.query_params["page"], again=True)  # Dieselbe Seite nach einer Unterbrechung
        await self.until(lambda: other.closed)
        self.assertEqual((same.got[0]["type"], same.closed), ("hello", False))

    async def test_only_the_app_has_a_core(self) -> None:
        browser = self.pair("Chrome", "browser")
        for device in (None, browser):
            wire = Wire(device, "core")
            with self.subTest(device):
                await self.agent.connect(wire)
                self.assertEqual((wire.accepted, wire.closed, wire.got), (False, True, []))

    async def test_what_belongs_to_the_pc_stays_there(self) -> None:
        pc, view = await self.connect(), await self.connect(self.pair(), "view")
        self.assertEqual((view.got[0]["phones"], view.got[0]["mcp"][0].get("command"), view.got[0]["mcp"][0]["error"]), (None, None, "Einzelheiten stehen am PC."))
        self.assertEqual((pc.got[0]["phones"]["devices"], pc.got[0]["mcp"][0]["command"]), ([], "C:/geheim.exe"))
        self.agent._on_mcp()
        self.agent._on_phones()
        await self.until(lambda: "phones" in pc.kinds() and "mcp" in view.kinds())
        self.assertEqual((pc.last("mcp")["servers"][0]["command"], view.last("mcp")["servers"][0].get("command"), "phones" in view.kinds()), ("C:/geheim.exe", None, False))
        with unittest.mock.patch.object(self.agent.phones, "unlocked", return_value=True):
            self.agent._on_mcp()  # Auch wer die Server gerade einrichten darf, muss nach den Einzelheiten fragen.
        await self.until(lambda: len(view.all("mcp")) == 2)
        self.assertEqual(view.all("mcp")[0], view.all("mcp")[1])
        [known] = pc.last("phones")["devices"]
        self.assertEqual((known["name"], known["online"], bool(known["seen"])), ("Fold7", True, True))
        view.tear()
        await self.until(lambda: not pc.last("phones")["devices"][0]["online"])

    async def test_everyone_knows_which_devices_are_there(self) -> None:
        pc = await self.connect()
        fold, tablet = self.pair(), self.pair("Tablet")
        core = await self.connect(fold, "core")
        await self.until(lambda: any(device["id"] == fold and device["online"] for device in (pc.last("devices") or {"list": []})["list"]))
        self.assertEqual(
            [(device["id"], device["kind"], device["name"], device["online"]) for device in pc.last("devices")["list"]],
            [("pc", "pc", "Laptop", True), (fold, "app", "Fold7", True), (tablet, "app", "Tablet", False)],
        )
        self.assertEqual((core.got[0]["you"], core.got[0]["api"], core.got[0]["devices"]["holder"]), ({"device": fold, "role": "core"}, 2, None))
        self.like(pc.last("devices"))
        self.like(core.got[0])

    # --- Wer hat den Ton?

    async def test_only_the_holder_is_heard(self) -> None:
        self.nova(LONG, mode="vision")
        fold = self.pair()
        pc, core, view = await self.connect(), await self.connect(fold, "core"), await self.connect(fold, "view")
        await self.talking(pc)
        number = await self.answering(pc)
        self.ears.reset_mock()
        with unittest.mock.patch.object(self.dialog, "on_picture") as pictures:
            core.speak(5)
            core.send("played", id=number, samples=480, level=0.1)
            core.send("flushed", id=number, samples=480)
            core.send("mic", on=False)
            for wire in (core, view):
                wire.show(7)
            view.send("view", on=False)
            await asyncio.sleep(0.05)
            self.assertEqual((self.ears.voice.call_count, self.dialog._reply.played, self.dialog._mic_on, pictures.call_count), (0, 0, True, 0))
            pc.speak(5)
            pc.send("played", id=number, samples=480, level=0.1)
            pc.show(8)
            await self.until(lambda: pictures.call_count)
        self.assertEqual((self.ears.voice.call_count, self.dialog._reply.played, pictures.call_args.args[0]), (5, 480, 8))

    async def test_the_sound_moves_and_the_talk_goes_on(self) -> None:
        self.nova(LONG, "Bodo.")
        fold = self.pair()
        pc, core, view = await self.connect(), await self.connect(fold, "core"), await self.connect(fold, "view")
        await self.talking(pc)
        number = await self.answering(pc)
        pc.heard = 480  # Den ersten Satz hat er noch gehoert.
        seen = len(pc.got)
        view.send("start")  # Der Knopf ist in der Ansicht, der Ton im Kern.
        await self.until(lambda: "sound" in core.kinds() and "sound" in pc.kinds())
        order = [message for message in pc.got[seen:] if message["type"] in ("flush", "sound")]
        self.assertEqual(order, [{"type": "flush", "id": number}, {"type": "sound", "on": False}])
        self.assertEqual((core.last("sound"), "sound" in view.kinds()), ({"type": "sound", "on": True}, False))
        self.like(core.last("sound"))
        await self.quiet()
        await self.until(lambda: self.holder(pc) == self.holder(view) == fold)
        self.assertEqual((self.dialog.running, self.dialog.settings.mode), (True, "voice"))
        self.assertEqual(self.dialog._memory.entries[-1].text, f"{FIRST}…")
        before = len(pc.sounds)
        core.send("mic", on=True, fresh=True)
        self.ears.reset_mock()
        core.speak(3)
        await self.until(lambda: self.ears.voice.call_count == 3)
        core.send("text", text="Wie heißt er?")
        await self.until(lambda: core.sounds)
        await self.quiet()
        self.assertIn("Mein Hund heißt Bodo.", str(self.model.requests[-1]))
        self.assertEqual(len(pc.sounds), before)  # Die neue Antwort ist nur noch am Handy zu hoeren.

    async def test_an_answer_nobody_has_heard_yet_comes_out_at_the_new_device(self) -> None:
        self.nova("Rom.")
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.talking(pc)
        ready, chat = asyncio.Event(), self.model.chat

        async def slowly(*values: Any, **more: Any) -> Any:
            await ready.wait()
            async for event in chat(*values, **more):
                yield event

        self.model.chat = slowly
        pc.send("text", text="Was ist die Hauptstadt von Italien?")
        await self.until(lambda: self.dialog.phase == "thinking")
        core.send("start")
        await self.until(lambda: self.holder(pc) == fold)
        ready.set()
        await self.until(lambda: core.sounds)
        await self.quiet()
        await self.until(lambda: pc.last("agent_end")["text"] == "Rom.")
        self.assertNotIn("flush", pc.kinds())

    async def test_half_a_sentence_is_answered_at_the_new_device(self) -> None:
        self.nova("Rom.")
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.talking(pc)
        before = len(pc.sounds)
        await self.speaking(pc, "Was ist die Hauptstadt von Italien?")
        core.send("start")
        await self.until(lambda: core.sounds)
        await self.quiet()
        self.assertEqual((len(pc.sounds), core.last("user_final")["text"]), (before, "Was ist die Hauptstadt von Italien?"))

    async def test_both_ask_for_the_sound_at_once(self) -> None:
        for loading in (False, True):
            with self.subTest(loading=loading):
                self.nova(LONG)
                fold, tablet = self.pair(), self.pair("Tablet")
                pc, first, second = await self.connect(), await self.connect(fold, "core"), await self.connect(tablet, "core")
                ready = asyncio.Event()
                if loading:
                    self.dialog.load = ready.wait
                    pc.send("start")
                    await self.until(lambda: self.dialog.phase == "loading")
                else:
                    await self.talking(pc)
                    await self.answering(pc)
                first.send("start")
                second.send("start")
                await self.until(lambda: self.holder(pc) == tablet)
                ready.set()
                await self.until(lambda: self.dialog.running)
                await self.quiet()
                await asyncio.sleep(0.05)
                self.assertEqual([wire.last("sound") and wire.last("sound")["on"] for wire in (pc, first, second)], [False, False, True])
                self.assertEqual([self.holder(wire) for wire in (pc, first, second)], [tablet] * 3)
                if loading:  # Die Begruessung hoert nur, wer den Ton hat.
                    self.assertEqual([bool(wire.sounds) for wire in (pc, first, second)], [False, False, True])

    async def test_starting_twice_changes_nothing(self) -> None:
        self.nova(LONG)
        pc = await self.connect()
        await self.talking(pc)
        await self.answering(pc)
        pc.send("start")
        await asyncio.sleep(0.05)
        self.assertEqual((self.dialog.phase, "flush" in pc.kinds()), ("speaking", False))

    async def test_when_the_talk_ends_nobody_has_the_sound(self) -> None:
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.talking(core)
        pc.send("stop")  # Beenden darf jedes Geraet.
        await self.until(lambda: pc.last("phase")["phase"] == "off")
        await self.until(lambda: core.last("sound") == {"type": "sound", "on": False})
        self.assertEqual((self.holder(pc), self.dialog.running), (None, False))

    async def test_typing_elsewhere_is_answered_by_the_holder(self) -> None:
        self.nova("Rom.")
        fold = self.pair()
        pc, core, view = await self.connect(), await self.connect(fold, "core"), await self.connect(fold, "view")
        await self.talking(core)
        before = len(core.sounds)
        pc.send("text", text="Was ist die Hauptstadt von Italien?")
        await self.until(lambda: len(core.sounds) > before)
        await self.quiet()
        self.assertEqual((pc.sounds, self.holder(pc)), ([], fold))
        for wire in (pc, view):
            await self.until(lambda wire=wire: wire.last("agent_end")["text"] == "Rom.")

    async def test_who_types_first_gets_the_sound_but_no_microphone(self) -> None:
        self.nova("Rom.")
        pc = await self.connect()
        pc.send("text", text="Was ist die Hauptstadt von Italien?")
        await self.until(lambda: pc.sounds)
        self.assertEqual((self.holder(pc), self.dialog._mic_on, pc.last("muted")), ("pc", False, {"type": "muted", "on": True}))

    # --- Stumm

    async def test_mute_goes_to_whoever_has_the_sound(self) -> None:
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.talking(core)
        pc.send("mute", on=True)
        await self.until(lambda: core.last("mute") == {"type": "mute", "on": True})
        self.assertEqual((self.dialog._mic_on, "mute" in pc.kinds()), (True, False))  # Es gilt erst, wenn das Geraet es meldet.
        core.send("mic", on=False)
        await self.until(lambda: pc.last("muted") == core.last("muted") == {"type": "muted", "on": True})
        late = await self.connect(self.pair("Tablet"), "view")
        self.assertTrue(late.got[0]["muted"])
        for name in ("mute", "muted"):
            self.like((core if name == "mute" else pc).last(name))

    async def test_a_device_that_was_away_is_told_to_stay_mute(self) -> None:
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.talking(core)
        core.tear()
        await self.until(lambda: not self.agent.clients.online(fold))
        pc.send("mute", on=True)  # Unterdessen ist niemand da, der es tun koennte.
        await self.until(lambda: (pc.last("muted") or {}).get("on") is True)
        back = await self.connect(fold, "core")
        back.send("mic", on=True, fresh=True)
        await self.until(lambda: "mute" in back.kinds())
        self.assertEqual([message for message in back.got if message["type"] in ("sound", "mute")], [{"type": "sound", "on": True}, {"type": "mute", "on": True}])

    async def test_mute_does_not_wait_for_the_next_press(self) -> None:
        """Am zurueckgekehrten Handy laeuft Musik. Erfuehre es das „Stumm“ erst, wenn der Nutzer Stunden spaeter drueckt, spraeche er danach ins Leere."""
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.talking(core)
        core.tear()
        await self.until(lambda: not self.agent.clients.online(fold))
        pc.send("mute", on=True)
        await self.until(lambda: (pc.last("muted") or {}).get("on") is True)
        back = await self.connect(fold, "core")
        back.send("mic", on=False, fresh=True, still=True)
        await self.until(lambda: back.last("mute") == {"type": "mute", "on": True}, 1)
        back.send("mic", on=False, still=True)
        back.got.clear()
        back.send("mic", on=True)
        await self.until(lambda: self.dialog._mic_on)
        await asyncio.sleep(0.05)
        self.assertNotIn("mute", back.kinds())

    # --- Mitlesen, wie weit gesprochen ist

    async def test_the_others_see_how_far_it_is(self) -> None:
        self.nova(LONG)
        fold = self.pair()
        pc, core, view = await self.connect(), await self.connect(fold, "core"), await self.connect(fold, "view")
        await self.talking(core)
        number = await self.answering(core)
        await asyncio.sleep(clients.OFTEN)
        for samples in range(40, 961, 40):
            core.send("played", id=number, samples=samples, level=0.3)
        self.ears.voice.return_value = 0.0
        core.speak(24, level=0.25)
        await self.until(lambda: pc.all("progress") and pc.all("level"))
        await self.quiet()
        for wire in (pc, view):  # Auch die Ansicht am Handy selbst: Der Ton laeuft im Kern.
            self.assertLessEqual(max(len(wire.all("progress")), len(wire.all("level"))), 3)  # Hoechstens zehn je Sekunde
            self.assertEqual(wire.last("progress")["id"], number)
            self.assertAlmostEqual(wire.last("progress")["level"], 0.3, 2)
            self.assertAlmostEqual(wire.last("level")["you"], 0.25, 2)
        self.assertEqual({"progress", "level"} & set(core.kinds()), set())
        for name in ("progress", "level"):
            self.like(pc.last(name))

    async def test_the_app_is_back_at_once_on_a_weak_line(self) -> None:
        """Ihr Kern meldet sich erst, wenn die Begruessung ganz da ist, und nach 4 s ohne Lebenszeichen trennt ihn der Laptop. Mit dem ganzen Verlauf kaeme er
        unterwegs nie zurueck."""
        self.nova("Rom.", LONG)
        for number in range(300):
            self.dialog.transcript.apply({"type": "user_final", "turn": number, "text": "Das ist ein ganz gewöhnlicher Satz.", "frame": None, "typed": False})
        pc, fold = await self.connect(), self.pair()
        await self.talking(pc)
        core = await self.connect(fold, "core")
        self.assertEqual((core.got[0]["phase"], core.got[0]["turns"], core.got[0]["open"]), ("listening", [], None))
        number = await self.answering(pc)
        again = await self.connect(fold, "core")
        self.assertEqual(([item["text"] for item in again.got[0]["turns"]], again.got[0]["open"]), ([self.dialog._reply.text], number))
        for wire in (core, again):
            self.assertLess(len(json.dumps(wire.got[0], ensure_ascii=False)), 2000)

    async def test_a_waiting_phone_is_spared_what_it_cannot_read(self) -> None:
        """Allein die Token-Anzeige hielte es viermal in der Sekunde wach, waehrend am PC geredet wird."""
        source = (REPO / "android/core/src/main/kotlin/de/codepopper/nova/core/Protocol.kt").read_text(encoding="utf-8")
        reads = set(re.findall(r'"(\w+)" to ', source[source.index("val KNOWN") : source.index("fun read(")]))
        self.assertLess({"hello", "agent_audio", "plan", "quit"}, reads)
        self.assertEqual(clients.SHOWN & reads, set())
        self.nova("Rom.")
        pc, core = await self.connect(), await self.connect(self.pair(), "core")
        await self.talking(pc)
        pc.send("text", text="Was ist die Hauptstadt von Italien?")
        await self.until(lambda: pc.all("agent_end")[1:])  # Das erste gehoert zur Begruessung.
        self.agent._on_mcp()
        self.agent._on_feeds()
        self.agent.dialog.secretary.changed()
        await asyncio.sleep(0.02)
        self.assertEqual(clients.SHOWN & set(core.kinds()), set())
        self.assertLessEqual({"feeds", "mcp", "stats", "notebook"}, set(pc.kinds()))
        self.assertLessEqual({"user_final", "agent_text", "phase"}, set(core.kinds()))  # Holt sich das Handy gleich den Ton, steht der Satz dort in der Leiste.

    async def test_the_pc_does_not_need_its_own_progress(self) -> None:
        pc = await self.connect()
        await self.talking(pc)
        pc.speak(5)
        await asyncio.sleep(0.05)
        self.assertEqual({"progress", "level"} & set(pc.kinds()), set())

    # --- Wer spaeter kommt

    async def test_whoever_comes_late_gets_everything(self) -> None:
        self.nova(CALL, LONG)
        pc = await self.connect()
        await self.talking(pc)
        question = Question("f1", "Kalender", "Wie heißt du?", [{"name": "name"}])
        asking = asyncio.create_task(self.agent.dialog._desk._on_question(question))
        pc.plays = False
        pc.send("text", text="Lösch den Termin.")
        await self.until(lambda: self.dialog._reply and self.dialog._reply.complete)
        await asyncio.sleep(0.02)
        late = await self.connect(self.pair(), "view")
        hello = late.got[0]
        self.assertEqual(hello["open"], self.dialog._reply.number)
        self.assertEqual([item["text"] for item in hello["turns"] if item["kind"] == "agent" and item["id"] == hello["open"]], [self.dialog._reply.text])
        self.assertEqual([message["type"] for message in hello["pending"]], ["form", "confirm"])
        self.assertEqual(hello["pending"], [pc.last("form"), pc.last("confirm")])
        self.assertEqual((hello["partial"], hello["muted"], hello["devices"]["holder"], hello["sight"]), (None, False, "pc", NOTHING))
        self.like(hello, "hello-late")
        self.dialog._desk.answer("f1", {})
        await asking
        pc.send("confirm", id=self.dialog._desk.pending.id, ok=False)
        await self.until(lambda: self.dialog._desk.pending is None)
        self.assertEqual(self.dialog._desk.open_questions(), [])
        later = await self.connect(self.pair("Tablet"), "view")
        self.assertEqual(later.got[0]["pending"], [])

    async def test_whoever_comes_late_sees_how_far_it_is(self) -> None:
        self.nova(LONG)
        fold = self.pair()
        pc = await self.connect()
        await self.talking(pc)
        number = await self.answering(pc)
        late = await self.connect(fold, "view")
        await self.until(lambda: len(late.all("agent_audio")) == 2)
        self.assertEqual(late.all("agent_audio"), [message for message in pc.all("agent_audio") if message["id"] == number])
        self.assertEqual((late.sounds, late.got[0]["type"]), ([], "hello"))
        await asyncio.sleep(clients.OFTEN)
        pc.send("played", id=number, samples=480, level=0.1)
        await self.until(lambda: late.all("progress"))

    async def test_whoever_comes_late_reads_along(self) -> None:
        pc = await self.connect()
        await self.talking(pc)
        await self.speaking(pc, "Was ist")
        await self.until(lambda: "user_partial" in pc.kinds())
        late = await self.connect(self.pair(), "view")
        partial = pc.last("user_partial")
        self.assertEqual(late.got[0]["partial"], {"turn": partial["turn"], "text": "Was ist"})
        self.ears.voice.return_value, self.ears.final.return_value = 0.0, "Was ist das?"
        pc.speak(40)
        await self.until(lambda: "user_final" in pc.kinds())
        later = await self.connect(self.pair("Tablet"), "view")
        self.assertIsNone(later.got[0]["partial"])

    async def test_a_hidden_view_shows_nothing_anymore(self) -> None:
        """Am Handy trennt sich die Ansicht, sobald die App verdeckt ist. Das letzte Bild gilt dann nicht mehr."""
        self.nova(mode="vision")
        fold = self.pair()
        core, view = await self.connect(fold, "core"), await self.connect(fold, "view")
        await self.talking(core)
        with unittest.mock.patch.object(self.dialog._camera, "clear") as cleared:
            view.tear()
            await self.until(lambda: cleared.called)
        self.assertTrue(self.dialog.running)

    async def test_a_view_that_comes_later_opens_the_camera(self) -> None:
        self.nova(mode="vision")
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.talking(core)
        self.assertNotIn("camera", [*pc.kinds(), *core.kinds()])
        view = await self.connect(fold, "view")
        await self.until(lambda: "camera" in view.kinds())
        self.assertEqual(view.last("camera"), {"type": "camera", "on": True, "width": 640})
        pc.send("start")  # Mit dem Ton wandert die Kamera.
        await self.until(lambda: "camera" in pc.kinds() and not view.last("camera")["on"])
        self.assertTrue(pc.last("camera")["on"])

    async def test_a_phone_sees_only_while_its_app_is_open(self) -> None:
        self.nova("Nichts.", "Nichts.", mode="vision")
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.talking(core)
        self.enterContext(unittest.mock.patch("agent.dialog.CAMERA_STARTS", -1.0))  # Bei 0 muesste die Uhr schon weiter sein. Sie springt um 16 ms.
        self.assertIn("wenn der Nutzer die App am Handy öffnet", await self.asked(core))
        self.assertEqual(pc.last("notice"), {"type": "notice", "level": "warn", "text": "Öffne Nova am Handy, damit sie durch die Kamera sieht."})
        view = await self.connect(fold, "view")
        await self.until(lambda: view.last("camera"))
        self.assertNotIn("die App am Handy öffnet", said := await self.asked(core))
        self.assertIn("Gerade kommt kein Kamerabild an", said)
        await self.until(lambda: "ob die Kamera ausgewählt und freigegeben ist" in pc.last("notice")["text"])
        core.tear()  # Das Handy ist weg. Ihre Ansicht gilt noch minutenlang als verbunden, so spaet erst merkt es das System.
        await self.until(lambda: not self.agent.clients.sounding)
        self.assertTrue(self.agent.clients.online(fold) and self.agent.clients.covered)

    async def test_nobody_waits_for_a_camera_behind_a_closed_app(self) -> None:
        self.nova("Nichts.", mode="vision")
        fold = self.pair()
        core = await self.connect(fold, "core")
        core.send("text", text="Was siehst du?")
        await self.until(lambda: core.last("agent_end"), 1.5)  # FIRST_PICTURE waeren 2,5 s.

    async def test_an_old_picture_does_not_count(self) -> None:
        """Im geteilten Bildschirm kann eine andere App die Kamera uebernehmen. Die Seite erfaehrt davon nichts, es kommt nur kein Bild mehr."""
        self.nova("Ein Hund.", "Nichts.", mode="vision")
        pc = await self.connect()
        await self.talking(pc)
        file = io.BytesIO()
        drawn("red").save(file, "JPEG")
        pc.show(1, file.getvalue())
        await self.until(lambda: self.dialog._camera.newest)
        self.assertTrue("data:image" in await self.asked(pc))
        self.dialog._pictured_at -= 6
        said = await self.asked(pc)
        self.assertFalse("data:image" in said)
        self.assertIn("Gerade kommt kein Kamerabild an", said)

    # --- PC Vision: Aufgenommen wird am PC, waehlen und sehen kann es jedes Geraet

    def desk(self, *windows: Any) -> Desk:
        """Ein PC mit erfundenen Fenstern"""
        for name, value in (("_TICK", 0.002), ("_CHECK", 0.01)):
            self.enterContext(unittest.mock.patch.object(screen, name, value))
        desk = Desk(self, *(windows or (EDITOR,)))
        self.addCleanup(lambda: self.dialog._shared and self.dialog._shared.close())  # Bevor wieder die echten Fenster gelten
        return desk

    async def asked(self, wire: Wire, text: str = "Was siehst du?") -> str:
        """Eine Frage. Liefert, was das Sprachmodell dazu bekam, Bilder eingeschlossen."""
        before = len(self.model.requests)
        wire.send("text", text=text)
        await self.until(lambda: len(self.model.requests) > before)
        await self.quiet()
        return str(self.model.requests[before][-1]["content"])

    async def share(self, wire: Wire, source: str = "window:7", state: str = "live") -> None:
        wire.send("share", source=source)
        await self.until(lambda: self.dialog.sight["state"] == state and self.dialog.sight["source"] and self.dialog.sight["source"]["id"] == source)
        if state == "live":
            await self.until(lambda: self.dialog._camera.newest)

    async def test_any_device_chooses_what_nova_sees(self) -> None:
        self.nova()
        self.desk()
        pc, view = await self.connect(), await self.connect(self.pair(), "view")
        self.assertEqual(pc.got[0]["sight"], NOTHING)
        await self.talking(pc)
        view.send("mode", mode="screen")
        await self.share(view)
        for wire in (pc, view):
            await self.until(lambda wire=wire: wire.last("sight"))
            self.assertEqual(wire.all("sight"), [{"type": "sight", "source": SEEN, "state": "live"}])
        self.like(view.last("sight"))
        self.assertIn("image_url", await self.asked(pc))
        frame = view.last("user_final")["frame"]
        self.assertTrue(self.dialog.picture(frame).startswith(b"\xff\xd8"))
        self.assertGreater(frame, 2**32)  # Unter der Nummer einer Seite kann es kein anderes Bild geben.
        self.assertIn("Bildschirm unverändert", await self.asked(pc))
        late = await self.connect(self.pair("Tablet"), "view")
        self.assertEqual(late.got[0]["sight"], {"source": SEEN, "state": "live"})
        self.assertNotIn(True, [message["on"] for message in pc.all("camera")])  # Der Browser nimmt nichts mehr auf.

    async def test_everyone_learns_who_chose_the_mode(self) -> None:
        """Was Nova am PC sehen soll, fragt danach nur das Geraet, an dem jemand PC Vision gewaehlt hat."""
        fold = self.pair()
        pc, core, view = await self.connect(), await self.connect(fold, "core"), await self.connect(fold, "view")
        for wire, by in ((core, fold), (pc, "pc")):
            wire.send("mode", mode="screen")
            for other in (pc, core, view):
                await self.until(lambda other=other, by=by: other.last("mode") == {"type": "mode", "mode": "screen", "by": by})
        self.like(view.last("mode"))

    async def test_a_closed_window_makes_nova_blind(self) -> None:
        """Ebenso ein minimiertes Fenster und ein gesperrter PC. Kommt es wieder, sieht Nova es von selbst."""
        self.nova(mode="screen")
        desk = self.desk()
        pc, view = await self.connect(), await self.connect(self.pair(), "view")
        await self.talking(pc)
        await self.share(pc)
        for name, state, reason in (("hidden", "minimized", "minimiert"), ("locked", "locked", "gesperrt")):
            with self.subTest(state):
                self.assertIn("image_url", await self.asked(pc))
                setattr(desk, name, True)
                await self.until(lambda state=state: view.last("sight") == {"type": "sight", "source": SEEN, "state": state})
                asked = await self.asked(pc)
                self.assertNotIn("image_url", asked)
                self.assertIn(reason, asked)
                self.assertIsNone(pc.last("user_final")["frame"])
                setattr(desk, name, False)
                desk.picture = drawn("blue" if name == "hidden" else "red")
                await self.until(lambda: self.dialog._camera.newest)
        desk.windows.clear()
        await self.until(lambda: view.last("sight") == {"type": "sight", "source": SEEN, "state": "lost"})
        asked = await self.asked(pc)
        self.assertNotIn("image_url", asked)
        self.assertIn("kein Fenster und kein Monitor freigegeben", asked)

    async def test_nova_says_what_to_do_when_nothing_is_shared(self) -> None:
        """Der Knopf dafuer heisst am Handy anders als am PC, deshalb nennt der Satz keinen."""
        self.nova(mode="screen")
        self.enterContext(unittest.mock.patch("agent.dialog.CAMERA_STARTS", -1.0))
        pc = await self.connect()
        await self.talking(pc)
        await self.asked(pc)
        self.assertEqual(pc.last("notice")["text"], "Nova sieht deinen Bildschirm nicht. Wähle ein Fenster oder einen Monitor aus.")

    async def test_the_share_survives_a_change_of_device(self) -> None:
        self.nova(mode="screen")
        desk = self.desk()
        fold = self.pair()
        pc, core, view = await self.connect(), await self.connect(fold, "core"), await self.connect(fold, "view")
        await self.talking(pc)
        await self.share(pc)
        self.assertIn("image_url", await self.asked(pc))
        view.send("start")
        await self.until(lambda: self.holder(pc) == fold)
        self.assertIn("Bildschirm unverändert", await self.asked(view))  # Ein ruhiges Fenster schickt von sich aus kein Bild mehr.
        view.send("view", on=False)
        view.tear()  # Verdeckt trennt sich die App. Aufgenommen wird am PC.
        await self.until(lambda: "view" not in [client.role for client in self.agent.clients._all])
        self.assertIn("Bildschirm unverändert", await self.asked(pc))
        core.tear()
        await self.until(lambda: not self.dialog._there.is_set())
        desk.picture = drawn("blue")
        pc.send("start")
        await self.until(lambda: self.holder(pc) == "pc" and self.dialog._camera.newest.differs(self.dialog._seen))
        self.assertIn("image_url", await self.asked(pc))
        self.assertEqual([message["state"] for message in pc.all("sight")], ["live"])
        self.assertEqual(len(desk.eyes), 1)

    async def test_the_share_ends_with_the_mode_and_with_the_talk(self) -> None:
        self.nova(mode="screen")
        desk = self.desk()
        pc = await self.connect()
        await self.talking(pc)
        for how in (("share", {"source": None}), ("mode", {"mode": "voice"}), ("stop", {})):
            with self.subTest(how[0]):
                pc.send("mode", mode="screen")
                await self.share(pc)
                pc.send(how[0], **how[1])
                await self.until(lambda: pc.last("sight") == {"type": "sight", **NOTHING})
                await self.until(lambda: desk.eyes[-1].closed)
                self.assertEqual((self.dialog.sight, self.dialog._camera.newest is None, self.dialog.running), (NOTHING, True, how[0] != "stop"))
        pc.send("mode", mode="voice")
        pc.send("share", source="window:7")  # Die Auswahl war noch offen, als jemand anders den Modus gewechselt hat.
        await asyncio.sleep(0.05)
        self.assertEqual((self.dialog.sight, len(desk.eyes)), (NOTHING, 3))

    async def test_what_was_chosen_before_the_talk_counts(self) -> None:
        self.nova(mode="screen")
        desk = self.desk()
        pc = await self.connect()
        pc.send("share", source="window:7")
        await self.until(lambda: desk.eyes and desk.eyes[0].seen)  # Das einzige Bild kommt, bevor jemand zuhoert.
        self.assertTrue(self.dialog._camera.newest is None)
        self.assertIn("image_url", await self.asked(pc))  # Tippen beginnt das Gespraech.
        self.assertEqual(len(desk.eyes), 1)

    async def test_a_share_without_a_talk_ends_by_itself(self) -> None:
        self.nova(mode="screen")
        self.enterContext(unittest.mock.patch.object(dialog, "ALONE", 0.05))
        self.enterContext(unittest.mock.patch.object(dialog, "BEAT", 0.01))
        desk = self.desk()
        pc = await self.connect()
        await self.beat()
        await self.share_quietly(pc, desk)
        await self.until(lambda: pc.last("sight") == {"type": "sight", **NOTHING})
        await self.talking(pc)
        await self.share(pc)
        await asyncio.sleep(0.1)
        self.assertEqual(self.dialog.sight["state"], "live")

    async def share_quietly(self, wire: Wire, desk: Desk) -> None:
        wire.send("share", source="window:7")
        await self.until(lambda: wire.last("sight") and wire.last("sight")["state"] == "live" and desk.eyes)

    async def test_without_a_picture_nobody_waits(self) -> None:
        """Wer das Gespraech tippend beginnt, bekommt sonst erst nach 2,5 s eine Antwort."""
        for state in ("nothing", "minimized"):
            with self.subTest(state):
                self.nova(mode="screen")
                pc = await self.connect()
                if state == "minimized":
                    self.desk().hidden = True
                    await self.share(pc, state="minimized")
                begun = time.monotonic()
                asked = await self.asked(pc)
                self.assertLess(time.monotonic() - begun, 1)
                self.assertNotIn("image_url", asked)

    async def test_only_the_newest_choice_counts(self) -> None:
        self.nova(mode="screen")
        desk = self.desk(EDITOR, replace(EDITOR, handle=8, title="Rechnung"))
        pc = await self.connect()
        await self.talking(pc)
        for source in ("window:7", "window:8") * 5:
            pc.send("share", source=source)
        await self.until(lambda: pc.last("sight") and pc.last("sight")["source"] and pc.last("sight")["source"]["title"] == "Rechnung")
        await self.until(lambda: self.dialog._camera.newest)
        await self.until(lambda: [eye.closed for eye in desk.eyes[:-1]] == [True] * (len(desk.eyes) - 1))
        self.assertEqual((self.dialog.sight["source"]["title"], desk.eyes[-1].target.handle, desk.eyes[-1].closed), ("Rechnung", 8, False))

    async def test_the_last_source_is_remembered_but_not_shown_by_itself(self) -> None:
        self.nova(mode="screen")
        desk = self.desk()
        pc = await self.connect()
        await self.talking(pc)
        pc.send("share", source="window:12")
        await self.until(lambda: pc.last("sight") == {"type": "sight", **NOTHING})  # Das gab es schon nicht mehr.
        self.assertEqual(self.dialog.settings.screen_source, "")
        await self.share(pc)
        await self.until(lambda: pc.last("settings"))
        self.assertEqual(pc.last("settings")["values"]["screen_source"], "window:7")
        pc.send("stop")
        await self.until(lambda: not self.dialog.running)
        await self.talking(pc)
        self.assertEqual((self.dialog.sight, len(desk.eyes)), (NOTHING, 1))

    async def test_a_late_photo_is_no_screen(self) -> None:
        """Beim Wechsel von Vision zu PC Vision ist vielleicht noch ein Kamerabild unterwegs."""
        self.nova(mode="vision")
        pc = await self.connect()
        await self.talking(pc)
        file = io.BytesIO()
        drawn("red").save(file, "JPEG")
        pc.show(1, file.getvalue())
        await self.until(lambda: self.dialog._camera.newest)
        pc.send("mode", mode="screen")
        pc.show(2, file.getvalue())
        await self.until(lambda: pc.last("mode") and pc.last("mode")["mode"] == "screen")
        await asyncio.sleep(0.02)
        self.assertEqual((self.dialog._camera.newest is None, pc.last("camera")["on"]), (True, False))

    # --- Nur fuer den, der gefragt hat

    async def test_samples_are_played_where_they_were_asked_for(self) -> None:
        fold = self.pair()
        pc, core, view = await self.connect(), await self.connect(fold, "core"), await self.connect(fold, "view")
        for message in ({"kind": "preview", "voice": "kartoffel:f01"}, {"kind": "audition", "what": "signal"}):
            for asking, playing, silent in ((view, core, pc), (pc, pc, core)):
                with self.subTest(message["kind"], device=asking.scope["device"]):
                    before = len(playing.sounds), len(silent.sounds)
                    if message["kind"] == "preview":
                        asking.send("preview", voice=message["voice"])
                    else:
                        asking.send("audition", kind=message["what"])
                    await self.until(lambda playing=playing, before=before: len(playing.sounds) > before[0])
                    self.assertEqual((playing.sounds[-1][0], len(silent.sounds)), (1, before[1]))
                    for each in list(self.dialog.bell._playing):  # Die Probe soll nicht in die naechste hineinklingen.
                        each.fade(0)
                    self.dialog.bell._playing.clear()
                    await asyncio.sleep(0.3)

    # --- Abreissen und wiederkommen

    async def test_a_lost_holder_may_come_back(self) -> None:
        self.enterContext(unittest.mock.patch.object(clients, "STANDBY", 0.9))
        self.nova(LONG, "Bodo.")
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.talking(core)
        await self.answering(core)
        core.send("played", id=self.dialog._reply.number, samples=480, level=0.1)
        core.tear()
        await self.until(lambda: self.dialog._reply is None)
        self.assertEqual((self.dialog.running, self.holder(pc), self.dialog._mic_on), (True, fold, False))
        await self.quiet()
        self.assertEqual(self.dialog._memory.entries[-1].text, f"{FIRST}…")
        back = await self.connect(fold, "core")
        await self.until(lambda: back.last("sound") == {"type": "sound", "on": True})
        back.send("mic", on=True, fresh=True)
        await asyncio.sleep(1.0)  # Die Nachsicht waere jetzt vorbei.
        self.assertEqual((self.dialog.running, self.dialog._mic_on, self.holder(pc)), (True, True, fold))
        back.tear()
        await self.until(lambda: pc.last("phase")["phase"] == "off")
        await self.until(lambda: self.holder(pc) is None)
        self.assertNotIn("sound", pc.kinds())  # Kein anderes Mikrofon geht von selbst auf.

    async def test_what_was_said_before_the_loss_is_answered_after_the_return(self) -> None:
        self.nova("Rom.")
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.talking(core)
        await self.speaking(core, "Was ist die Hauptstadt von Italien?")
        core.tear()  # Mitten im Satz wechselt das Netz.
        await self.until(lambda: pc.last("user_final"))
        self.ears.voice.return_value = 0.0
        await asyncio.sleep(0.1)
        self.assertEqual((pc.last("user_final")["text"], pc.all("agent_text")[1:]), ("Was ist die Hauptstadt von Italien?", []))
        back = await self.connect(fold, "core")
        back.send("mic", on=True, fresh=True)
        await self.until(lambda: back.sounds)
        await self.quiet()
        await self.until(lambda: pc.last("agent_end")["text"] == "Rom.")

    async def test_nobody_waits_forever_for_the_answer(self) -> None:
        """Kommt das Geraet nicht gleich wieder, steht die Antwort trotzdem im Verlauf, und was der Nutzer aufgetragen hat, geschieht."""
        self.enterContext(unittest.mock.patch("agent.dialog.HOLD", 0.1))
        self.nova(LONG)
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.talking(core)
        core.tear()
        await self.until(lambda: not self.agent.clients.online(fold))
        before = len(pc.all("agent_audio"))
        pc.send("text", text="Mein Hund heißt Bodo.")
        await asyncio.sleep(0.05)
        self.assertEqual(pc.all("agent_text")[1:], [])
        await self.until(lambda: pc.all("agent_end")[1:], 1)  # Ohne so lange zu warten, als spraeche jemand.
        self.assertEqual((pc.last("agent_end")["text"], pc.last("agent_end")["cut"], len(pc.all("agent_audio"))), (LONG, False, before))
        self.assertEqual(self.dialog._memory.entries[-1].text, LONG)
        back = await self.connect(fold, "core")
        await asyncio.sleep(0.05)
        self.assertEqual(([message["on"] for message in back.all("sound")], back.sounds, self.dialog.running), ([True], [], True))

    async def test_nobody_is_told_anything_while_the_sound_is_away(self) -> None:
        """Ein Ergebnis wartet, sonst spraeche Nova ins Leere. Eine Erinnerung wartet nicht, die melden der PC und das Handy dann selbst."""
        fold = self.pair()
        await self.connect()
        core = await self.connect(fold, "core")
        await self.beat()
        await self.talking(core)
        self.dialog._quiet_since -= 5
        self.assertTrue(self.dialog.lull())
        core.tear()
        await self.until(lambda: not self.agent.clients.online(fold))
        self.dialog._news.append("Der Bericht ist fertig.")
        self.dialog._quiet_since -= 5
        await asyncio.sleep(0.4)
        self.assertEqual((self.dialog.lull(), len(self.dialog._news)), (False, 1))
        back = await self.connect(fold, "core")
        back.send("mic", on=True, fresh=True)
        await self.until(lambda: back.sounds)

    async def test_an_announcement_waits_until_it_is_clear_that_the_phone_may_speak(self) -> None:
        """Gleich nach der Rueckkehr sagt es vielleicht, dass dort Musik laeuft. Die Ansage waere sonst schon verbraucht."""
        fold = self.pair()
        core = await self.connect(fold, "core")
        await self.beat()
        await self.talking(core)
        core.tear()
        await self.until(lambda: not self.agent.clients.online(fold))
        self.dialog._news.append("Der Bericht ist fertig.")
        self.dialog._quiet_since -= 5
        back = await self.connect(fold, "core")
        await asyncio.sleep(0.4)
        back.send("mic", on=False, still=True)
        await asyncio.sleep(0.6)
        self.assertEqual((back.sounds, len(self.dialog._news)), ([], 1))
        back.send("mic", on=True)
        await self.until(lambda: back.sounds)

    async def test_whoever_types_does_not_wait_for_a_phone_that_is_long_gone(self) -> None:
        self.enterContext(unittest.mock.patch("agent.dialog.HOLD", 0.8))
        self.nova("Rom.", "Paris.")
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.talking(core)
        for still in (True, False):
            with self.subTest(still=still):
                if still:
                    core.send("mic", on=False, still=True)
                else:
                    core.send("mic", on=False)
                    await self.until(self.dialog._there.is_set)
                    core.tear()
                await self.until(lambda: not self.dialog._there.is_set())
                await asyncio.sleep(0.9)
                before = len(pc.all("agent_end"))
                pc.send("text", text="Und die Hauptstadt?")
                await self.until(lambda: len(pc.all("agent_end")) > before, 0.5)
                self.assertEqual(pc.last("agent_end")["text"], "Rom." if still else "Paris.")

    async def test_a_phone_that_must_be_quiet_holds_everything_back(self) -> None:
        """Am Handy klingelt das Telefon, oder eine andere App spielt etwas ab. Nova bricht ab, und was inzwischen kommt, wartet."""
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.beat()
        await self.talking(core)
        number = await self.answering(core)
        core.heard = 480  # Den ersten Satz hat er noch gehoert.
        self.like({"type": "mic", "on": False, "still": True}, "mic-still")
        with unittest.mock.patch.object(self.dialog.bell, "wake") as wake:
            core.send("mic", on=False, still=True)
            await self.until(lambda: core.last("flush"))
            await self.quiet()
        wake.assert_not_called()  # „Stopp“ erledigt einen klingelnden Wecker, ein Anruf am Handy darf das nicht.
        self.assertEqual((core.last("flush")["id"], self.dialog.running, self.dialog.muted, self.holder(pc)), (number, True, True, fold))
        self.dialog._news.append("Der Bericht ist fertig.")
        self.dialog._quiet_since -= 5
        core.plays = True
        core.sounds.clear()
        await asyncio.sleep(0.4)
        self.assertEqual((core.sounds, len(self.dialog._news)), ([], 1))
        core.send("mic", on=True)
        await self.until(lambda: core.sounds)
        self.assertEqual((self.dialog._mic_on, self.dialog.muted), (True, False))

    async def test_a_phone_that_must_be_quiet_can_be_asked_to_speak_again(self) -> None:
        """Hat dort Musik den Ton uebernommen, holt ihn nur „Stumm aufheben“ zurueck. Der Klick darf nicht warten, bis der Ton von selbst wiederkommt."""
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.talking(core)
        core.send("mic", on=False, still=True)
        await self.until(lambda: pc.last("muted") and pc.last("muted")["on"])
        pc.send("mute", on=False)
        await self.until(lambda: core.last("mute"))
        self.assertEqual((core.last("mute")["on"], self.dialog.muted), (False, True))  # Aufgehoben ist es erst, wenn das Handy es meldet.

    # --- Mitten in der Antwort

    async def test_whoever_waits_for_an_answer_gets_it(self) -> None:
        """Zu hoeren war erst „Ich sehe kurz nach“. Braeche die Antwort damit ab, bliebe es danach still, und am gesperrten Handy wuesste niemand, warum."""
        for event in ("geholt", "klingelt", "abgerissen"):
            for lead in ([], ["Ich schaue kurz in deinen Kalender. "]):  # Den Satz sagt das Programm oder das Modell selbst.
                with self.subTest(event, own=bool(lead)):
                    self.nova(policy="auto", mode="mcp")
                    found = asyncio.Event()
                    self.writes([*lead, ToolStart("k__delete"), CALL], [found, FOUND])
                    pc, core = await self.connect(), await self.connect(self.pair(), "core")
                    await self.talking(core)
                    core.send("text", text="Was steht heute im Kalender?")
                    await self.until(lambda: self.agent.hub.ran and self.dialog._reply.played)
                    reply = self.dialog._reply
                    said = reply.shown()
                    now = await self.disturb(event, pc, core)
                    found.set()
                    await self.quiet()
                    await self.until(lambda now=now, reply=reply: now.last("agent_end") and now.last("agent_end")["id"] == reply.number)
                    self.assertEqual(now.last("agent_end"), {"type": "agent_end", "id": reply.number, "text": f"{said} {FOUND}", "cut": False})
                    self.assertEqual(now.sounds, [(0, reply.number, span["samples"]) for span in reply.spans()])  # Dort kommt alles heraus, und zwar einmal.
                    self.assertTrue(self.dialog._memory.entries[-1].text.endswith(FOUND))
                    self.assertEqual((self.agent.hub.ran, self.dialog.phase), (1, "listening"))

    async def test_no_service_is_asked_twice(self) -> None:
        """Das Werkzeug laeuft gerade, wenn der Ton geht. Abgebrochen braechte es nichts, und ein zweites Mal gestartet, loeschte es vielleicht zwei Termine."""
        for read_only in (True, False):
            for event in ("geholt", "klingelt", "abgerissen"):
                with self.subTest(event, read_only=read_only):
                    self.nova(policy="auto", mode="mcp")
                    hub, done = self.agent.hub, asyncio.Event()
                    hub.tool, call = replace(hub.tool, read_only=read_only), hub.call

                    async def slowly(*values: Any, done: asyncio.Event = done, call: Any = call) -> Any:
                        await done.wait()
                        return await call(*values)

                    hub.call = slowly
                    self.writes([ToolStart("k__delete"), CALL], [FOUND])
                    pc, core = await self.connect(), await self.connect(self.pair(), "core")
                    await self.talking(core)
                    core.send("text", text="Lösch den Termin.")
                    await self.until(lambda pc=pc: pc.last("tool") and self.dialog._reply.played)
                    now = await self.disturb(event, pc, core)
                    done.set()
                    await self.quiet()
                    await self.until(lambda now=now: now.last("agent_end") and now.last("agent_end")["text"].endswith(FOUND))
                    self.assertEqual((hub.ran, [message["state"] for message in pc.all("tool")], len(self.dialog._news)), (1, ["running", "done"], 0))

    async def test_an_answer_that_is_already_heard_stops(self) -> None:
        """Von vorn beginnt nur, was davor kam. Die Antwort selbst bricht ab wie immer."""
        for event in ("geholt", "klingelt", "abgerissen"):
            with self.subTest(event):
                self.nova(policy="auto", mode="mcp")
                more = asyncio.Event()
                self.writes([ToolStart("k__delete"), CALL], [f"{FOUND} ", more, "Danach ist frei."])
                pc, core = await self.connect(), await self.connect(self.pair(), "core")
                await self.talking(core)
                core.send("text", text="Was steht heute im Kalender?")
                await self.until(lambda: self.agent.hub.ran and self.dialog._reply.heard() == FOUND)
                now = await self.disturb(event, pc, core)
                more.set()
                await self.quiet()
                self.assertEqual((now.sounds, self.dialog._memory.entries[-1].text, self.dialog.phase), ([], FOUND, "listening"))

    async def test_it_starts_over_as_often_as_needed(self) -> None:
        """Beim Wechsel vom WLAN ins VPN reisst die Verbindung gern zweimal kurz hintereinander ab, das zweite Mal mitten in „Ich schaue nach“."""
        self.nova(policy="auto", mode="mcp")
        found = asyncio.Event()
        self.writes(["Ich schaue kurz in deinen Kalender. ", ToolStart("k__delete"), CALL], [found, FOUND])
        pc, core = await self.connect(), await self.connect(self.pair(), "core")
        await self.talking(core)
        core.send("text", text="Was steht heute im Kalender?")
        await self.until(lambda: self.agent.hub.ran and self.dialog._reply.played)
        for plays in (False, True):
            core = await self.disturb("abgerissen", pc, core, plays=plays)
            await self.until(lambda core=core: core.sounds)
        found.set()
        await self.quiet()
        await self.until(lambda: core.last("agent_end"))
        self.assertEqual((core.last("agent_end")["cut"], core.last("agent_end")["text"]), (False, f"Ich schaue kurz in deinen Kalender. {FOUND}"))

    async def test_a_finished_answer_nobody_has_heard_waits_too(self) -> None:
        """Eine kurze Antwort ist oft schon ganz hinausgegangen, ohne dass sie jemand gehoert hat: Eine tote Leitung faellt erst nach Sekunden auf, und am Handy
        steht vielleicht der Weg zum Headset noch nicht."""
        for event in ("geholt", "klingelt", "abgerissen"):
            for looks_up in (False, True):
                with self.subTest(event, looks_up=looks_up):
                    self.nova(policy="auto", mode="mcp")
                    self.writes(*([[ToolStart("k__delete"), CALL]] if looks_up else []), [FOUND])
                    pc, core = await self.connect(), await self.connect(self.pair(), "core")
                    await self.talking(core)
                    core.plays = False
                    core.sounds.clear()
                    core.send("text", text="Was steht heute im Kalender?")
                    await self.until(lambda core=core, pieces=1 + looks_up: len(core.sounds) == pieces and self.dialog._reply.complete)
                    if looks_up:  # So weit kam sie noch an.
                        core.send("played", id=self.dialog._reply.number, samples=480, level=0.1)
                        await self.until(lambda: self.dialog._reply.played)
                    now = await self.disturb(event, pc, core)
                    await self.quiet()
                    await self.until(lambda pc=pc: pc.last("agent_end")["text"].endswith(FOUND))
                    self.assertEqual((len(now.sounds), pc.last("agent_end")["cut"]), (1 + looks_up, False))
                    self.assertTrue(self.dialog._memory.entries[-1].text.endswith(FOUND))

    async def test_an_answer_nobody_has_heard_goes_there_and_back(self) -> None:
        """Er holt den Ton an den PC und gibt ihn gleich zurueck. Weder hier noch dort war schon ein Wort zu hoeren."""
        for at_once in (False, True):
            with self.subTest(at_once=at_once):
                self.nova(FOUND)
                pc, core = await self.connect(plays=False), await self.connect(self.pair(), "core")
                await self.talking(core)
                core.plays = False
                core.sounds.clear()
                core.send("text", text="Was steht heute im Kalender?")
                await self.until(lambda core=core: core.sounds and self.dialog._reply.complete)
                core.sounds.clear()
                pc.send("start")
                await self.until(lambda pc=pc, core=core, at_once=at_once: core.last("flush") if at_once else pc.sounds)
                core.plays = True
                core.send("start")
                await self.until(lambda core=core: core.sounds)
                await self.quiet()
                await self.until(lambda pc=pc: pc.last("agent_end")["text"] == FOUND)
                self.assertEqual((len(core.sounds), pc.last("agent_end")["cut"]), (1, False))

    async def test_a_device_that_does_not_answer_holds_nothing_up(self) -> None:
        """Wie weit es kam, sagt das alte Geraet vielleicht nie. Lange wartet darauf niemand."""
        self.nova(FOUND)
        pc, core = await self.connect(), await self.connect(self.pair(), "core")
        await self.talking(core)
        core.plays = False
        core.send("text", text="Was steht heute im Kalender?")
        await self.until(lambda: self.dialog._reply and self.dialog._reply.complete)
        core.stuck = True
        pc.send("start")
        await self.until(lambda: pc.sounds, 1)
        await self.quiet()
        await self.until(lambda: pc.last("agent_end")["text"] == FOUND)

    async def test_the_pc_shows_when_the_phone_must_be_quiet(self) -> None:
        """Sonst stuende dort „Spricht“, waehrend am Handy das Telefon klingelt."""
        self.nova(policy="auto", mode="mcp")
        self.writes(["Ich schaue kurz in deinen Kalender. ", ToolStart("k__delete"), CALL], [asyncio.Event()])
        pc, core = await self.connect(), await self.connect(self.pair(), "core")
        await self.talking(core)
        core.send("text", text="Was steht heute im Kalender?")
        await self.until(lambda: self.agent.hub.ran and self.dialog._reply.played)
        await self.until(lambda: pc.last("phase")["phase"] == "speaking")
        core.send("mic", on=False, still=True)
        await self.until(lambda: pc.last("phase")["phase"] == "thinking")
        core.send("mic", on=True)
        await self.until(lambda: pc.last("phase")["phase"] == "speaking")

    async def test_starting_over_forgets_nothing_that_was_heard(self) -> None:
        """Das alte Geraet verstummt sofort, das neue zaehlt wieder ab null. Bricht der Nutzer dort gleich ab, bleibt im Verlauf, was er vorher gehoert hat."""
        lead = "Ich schaue kurz in deinen Kalender."
        whole = f"{lead} {FIRST}"
        for further, text, kept in ((False, lead, f"{lead}…"), (True, whole, whole)):  # Wie weit das neue kam, sagt es erst beim Abbrechen.
            with self.subTest(further=further):
                await self.start_over_and_stop(further, text, kept)

    async def start_over_and_stop(self, further: bool, text: str, kept: str) -> None:
        more = asyncio.Event()
        self.nova(policy="auto", mode="mcp")
        self.writes(["Ich schaue kurz in deinen Kalender. ", ToolStart("k__delete"), CALL], [more, f"{FIRST} ", asyncio.Event()])
        pc, core = await self.connect(), await self.connect(self.pair(), "core")
        await self.talking(core)
        core.send("text", text="Was steht heute im Kalender?")
        await self.until(lambda: self.agent.hub.ran and self.dialog._reply.played)
        number, pieces, before = self.dialog._reply.number, self.dialog.spans(), len(pc.got)
        core.got.clear()
        pc.plays = False
        pc.send("start")
        await self.until(lambda: len(pc.sounds) == len(pieces) and core.last("sound"))
        left = [message for message in core.got if message["type"] in ("flush", "sound")]
        self.assertEqual(left, [{"type": "flush", "id": number}, {"type": "sound", "on": False}])
        told = [message for message in pc.got[before:] if message["type"] in ("sound", "flush", "agent_begin", "agent_text", "agent_audio")]
        self.assertEqual((told, self.dialog.phase), ([{"type": "sound", "on": True}, {"type": "flush", "id": number}, *pieces], "speaking"))
        more.set()
        await self.until(lambda: len(pc.sounds) > len(pieces))
        pc.heard = self.dialog._reply.samples if further else 0
        pc.send("interrupt")
        await self.quiet()
        await self.until(lambda: pc.last("agent_end")["id"] == number)
        self.assertEqual((pc.last("agent_end")["text"], self.dialog._memory.entries[-1].text), (text, kept))

    async def test_the_phone_comes_back_while_nova_still_thinks(self) -> None:
        """Nach zehn Sekunden steht eine fertige Antwort nur noch im Verlauf. Eine, die noch entsteht, ist am zurueckgekehrten Handy zu hoeren."""
        self.enterContext(unittest.mock.patch("agent.dialog.HOLD", 0.2))
        for name, pieces in (("ohne nachzusehen", 1), ("sieht waehrenddessen nach", 2), ("hat schon nachgesehen", 2)):
            with self.subTest(name):
                self.nova(policy="auto", mode="mcp")
                gone, found = asyncio.Event(), asyncio.Event()
                looks_up = [ToolStart("k__delete"), CALL]
                self.writes(*{1: [[found, FOUND]], 2: [[gone, *looks_up] if "waehrend" in name else looks_up, [found, FOUND]]}[pieces])
                pc, core = await self.connect(), await self.connect(self.pair(), "core")
                await self.talking(core)
                before = len(pc.all("agent_begin"))
                core.send("text", text="Was steht heute im Kalender?")
                await self.until(lambda pc=pc, before=before: len(pc.all("agent_begin")) > before)
                if "schon" in name:
                    await self.until(lambda: self.agent.hub.ran and self.dialog._reply.played)
                core.tear()
                await self.until(lambda: not self.dialog._there.is_set())
                gone.set()
                await asyncio.sleep(0.4)
                self.assertEqual((self.agent.hub.ran, self.dialog.phase), (pieces - 1, "thinking"))  # Was er aufgetragen hat, geschieht trotzdem.
                back = await self.connect(core.scope["device"], "core")
                back.send("mic", on=True, fresh=True)
                await self.until(self.dialog._there.is_set)
                found.set()
                await self.quiet()
                await self.until(lambda back=back: back.last("agent_end"))
                self.assertEqual((len(back.sounds), back.last("agent_end")["cut"], back.last("agent_end")["text"].endswith(FOUND)), (pieces, False, True))

    # --- Lange fort

    async def test_silence_from_the_core_counts_as_lost(self) -> None:
        self.enterContext(unittest.mock.patch.object(clients, "SILENCE", 0.3))
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        self.tasks.append(asyncio.create_task(self.agent.clients.watch()))
        await asyncio.sleep(0.4)
        self.assertFalse(core.closed)  # In Bereitschaft darf er schweigen.
        await self.talking(core)
        for _ in range(8):
            core.send("alive")
            await asyncio.sleep(0.05)
        self.assertEqual((core.closed, core.last("alive"), "alive" in pc.kinds()), (False, {"type": "alive"}, False))
        self.like(core.last("alive"))
        await self.until(lambda: core.closed)
        await self.until(lambda: not self.agent.clients.online(fold))
        self.assertEqual((self.dialog.running, self.holder(pc)), (True, fold))
        await self.talking(pc)  # Am PC gilt das nicht: Die Seite schickt stumm geschaltet nichts.
        await asyncio.sleep(0.5)
        self.assertFalse(pc.closed)

    async def test_a_phone_that_only_shows_does_not_count_as_there(self) -> None:
        """Bricht das Netz weg, faellt das am Kern nach Sekunden auf, an der Ansicht erst nach Minuten. So lange stuende am PC „Hört zu“."""
        self.enterContext(unittest.mock.patch.object(clients, "SILENCE", 0.3))
        fold = self.pair()
        pc, view, core = await self.connect(), await self.connect(fold, "view"), await self.connect(fold, "core")
        self.tasks.append(asyncio.create_task(self.agent.clients.watch()))
        await self.talking(core)

        def there() -> bool:
            return next(device["online"] for device in pc.last("devices")["list"] if device["id"] == fold)

        self.assertTrue(there())
        await self.until(lambda: core.closed)
        await self.until(lambda: not there())
        self.assertEqual((view.closed, self.holder(pc)), (False, fold))
        await self.connect(fold, "core")
        await self.until(there)

    async def test_a_jammed_connection_is_dropped(self) -> None:
        fold = self.pair()
        pc, view = await self.connect(), await self.connect(fold, "view")
        view.stuck = True
        await asyncio.sleep(0.02)
        self.agent.clients.tell({"type": "note_progress", "id": "n1", "characters": 0})
        await asyncio.sleep(0.02)  # Diese eine steckt schon in der Leitung.
        for number in range(1, 2001):
            self.agent.clients.tell({"type": "note_progress", "id": "n1", "characters": number})
            if number % 100 == 0:  # Wo nichts klemmt, geht es unterdessen hinaus.
                await asyncio.sleep(0)
        self.assertTrue(self.agent.clients.online(fold))
        self.agent.clients.tell({"type": "note_progress", "id": "n1", "characters": 2001})
        await self.until(lambda: not self.agent.clients.online(fold))
        await self.until(lambda: pc.last("note_progress")["characters"] == 2001)
        await self.until(lambda: view.closed)
        self.assertFalse(pc.closed)

    async def test_a_quiet_phone_ends_the_talk(self) -> None:
        self.nova(idle_minutes=10)
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.beat()
        await self.talking(pc)
        self.dialog._said_at -= 601
        await asyncio.sleep(0.4)
        self.assertTrue(self.dialog.running)  # Am PC sitzt man oft lange davor.
        await self.talking(core)
        await asyncio.sleep(0.4)
        self.assertTrue(self.dialog.running)  # Mit dem Wechsel beginnt die Zeit neu.
        self.dialog.settings = Settings(idle_minutes=0)
        self.dialog._said_at -= 601
        await asyncio.sleep(0.4)
        self.assertTrue(self.dialog.running)
        self.dialog.settings = Settings(idle_minutes=10)
        before = len(core.sounds)
        await self.until(lambda: not self.dialog.running)
        self.assertEqual({lane for lane, _, _ in core.sounds[before:]}, {1})  # Ein kurzer Ton sagt, dass sie nicht mehr zuhoert.
        self.assertEqual(core.hummed, [OVER])
        await self.until(lambda: core.last("sound") == {"type": "sound", "on": False})
        await self.until(lambda: core.last("phase")["phase"] == "off")
        self.assertIn("10 Minuten", core.last("phase")["detail"])
        core.send("start")
        await self.until(lambda: self.dialog.running)
        core.send("stop")
        await self.until(lambda: core.last("phase") == {"type": "phase", "phase": "off", "detail": ""})  # Wer selbst beendet, weiss, warum.

    async def test_whoever_is_mute_may_stay_silent_for_hours(self) -> None:
        self.nova(idle_minutes=10, followup=60)
        core = await self.connect(self.pair(), "core")
        await self.beat()
        await self.talking(core)
        core.send("mic", on=False)
        await self.until(lambda: self.dialog.muted)
        self.dialog._said_at = self.dialog._quiet_since = self.dialog._now() - 5 * 3600
        await asyncio.sleep(0.4)
        self.assertEqual((self.dialog.running, self.dialog._leaving), (True, None))
        core.send("mic", on=True)
        await self.until(lambda: not self.dialog.muted)
        await asyncio.sleep(0.4)
        self.assertEqual((self.dialog.running, self.dialog._leaving, self.dialog._reply), (True, None, None))  # Ab jetzt zaehlt die Zeit neu, und Nova redet ihm nicht hinein.

    async def test_it_waits_for_a_service_that_is_still_working(self) -> None:
        self.nova(CALL, "Moment.", policy="auto", idle_minutes=10)
        self.agent.hub.seconds = 1.0
        self.enterContext(unittest.mock.patch("agent.tools.PATIENCE", 0.05))
        core = await self.connect(self.pair(), "core")
        await self.beat()
        await self.talking(core)
        core.send("text", text="Lösch den Termin.")
        await self.until(lambda: self.dialog._desk.busy)
        await self.quiet()
        self.dialog._said_at -= 601
        await asyncio.sleep(0.4)
        self.assertEqual((self.dialog.running, self.dialog._leaving), (True, None))

    async def test_a_phone_may_be_out_of_reach_for_hours(self) -> None:
        """Ob sie unterdessen stumm geschaltet wurde, erfaehrt der Laptop erst danach. Eine halbe Minute nach dem Abriss tut sie es von selbst."""
        for name, value in (("GRACE", 0.2), ("STANDBY", 1.2)):
            self.enterContext(unittest.mock.patch.object(clients, name, value))
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.talking(core)
        core.tear()
        await self.until(lambda: not self.dialog._there.is_set())
        await asyncio.sleep(0.5)
        self.assertEqual((self.dialog.running, self.holder(pc), self.dialog.muted), (True, fold, False))
        back = await self.connect(fold, "core")
        await self.until(lambda: back.last("sound") == {"type": "sound", "on": True})
        back.send("mic", on=False, fresh=True)
        await asyncio.sleep(1.4)  # Die Frist waere jetzt vorbei.
        self.assertTrue(self.dialog.running)
        back.tear()
        await self.until(lambda: not self.dialog._there.is_set())
        await asyncio.sleep(0.5)
        self.assertTrue(self.dialog.running)
        await self.until(lambda: not self.dialog.running)  # Irgendwann ist Schluss, sonst schliefe der Laptop nie wieder ein.
        await self.until(lambda: pc.last("phase")["phase"] == "off")
        self.assertIn("kam nicht wieder", pc.last("phase")["detail"])

    async def test_only_an_app_may_be_away_that_long(self) -> None:
        """Eine geschlossene Seite sagt nicht Bescheid, dass sie nicht wiederkommt. Und was nicht mehr hereindarf, kommt nie."""
        for name, value in (("GRACE", 0.2), ("STANDBY", 60)):
            self.enterContext(unittest.mock.patch.object(clients, name, value))

        async def browser(_: Wire) -> None: ...

        async def removed(_: Wire) -> None:
            self.agent.phones.remove(self.dialog.clients.holder)

        async def shut(pc: Wire) -> None:
            await asyncio.sleep(0.4)
            self.assertTrue(self.dialog.running)
            self.agent.phones._saved.on = False
            self.agent.phones._on_change()  # Das macht sonst der Teil, der hier nicht laeuft.

        for kind, before in (("browser", browser), ("app", removed), ("app", shut)):
            with self.subTest(before.__name__):
                self.nova()
                device = self.pair(kind=kind)
                pc, wire = await self.connect(), await self.connect(device, "core" if kind == "app" else "")
                await self.talking(wire)
                wire.send("mic", on=False)
                await self.until(lambda: self.dialog.muted)
                wire.tear()
                await self.until(lambda: not self.dialog._there.is_set())
                await before(pc)
                await self.until(lambda: not self.dialog.running)

    async def test_a_click_at_the_pc_does_not_end_the_waiting(self) -> None:
        """„Stumm aufheben“ kann das Handy erst, wenn es wieder da ist. Stunden spaeter soll es das aber nicht mehr von selbst tun."""
        self.enterContext(unittest.mock.patch.object(clients, "GRACE", 0.2))
        self.nova(idle_minutes=10)
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.beat()
        await self.talking(core)
        core.send("mic", on=False)
        await self.until(lambda: self.dialog.muted)
        core.tear()
        await self.until(lambda: not self.dialog._there.is_set())
        self.dialog._said_at -= 3600
        pc.send("mute", on=False)
        await self.until(lambda: pc.last("notice"))
        self.assertIn("Hole das Gespräch hierher", pc.last("notice")["text"])
        await asyncio.sleep(0.6)
        self.assertEqual((self.dialog.running, self.dialog.muted, self.dialog._leaving), (True, True, None))
        back = await self.connect(fold, "core")
        await self.until(lambda: back.last("sound"))
        self.assertNotIn("mute", back.kinds())

    async def test_a_short_break_does_not_hide_a_forgotten_microphone(self) -> None:
        self.nova(idle_minutes=10)
        fold = self.pair()
        core = await self.connect(fold, "core")
        await self.talking(core)
        self.dialog._said_at = spoken = self.dialog._now() - 500
        core.tear()
        await self.until(lambda: not self.dialog._there.is_set())
        back = await self.connect(fold, "core")
        back.send("mic", on=True, fresh=True)
        await self.until(lambda: self.dialog._mic_on)
        self.assertEqual(self.dialog._said_at, spoken)

    async def test_whoever_was_away_for_long_is_not_sent_off_at_the_door(self) -> None:
        """Der Kern sagt erst nach einem Augenblick, dass er stumm ist. Bis dahin saehe es nach einem vergessenen Mikrofon aus."""
        self.nova(idle_minutes=10)
        fold = self.pair()
        core = await self.connect(fold, "core")
        await self.beat()
        await self.talking(core)
        core.tear()
        await self.until(lambda: not self.dialog._there.is_set())
        self.dialog._said_at -= 3600
        back = await self.connect(fold, "core")
        await asyncio.sleep(0.8)
        back.send("mic", on=False, fresh=True)
        await self.until(lambda: self.dialog.muted)
        await asyncio.sleep(0.4)
        self.assertEqual((self.dialog.running, back.sounds, self.dialog._leaving), (True, [], None))

    async def test_whoever_presses_play_after_a_long_absence_is_heard(self) -> None:
        """Nach einer halben Minute schaltet sich die App selbst stumm, davon erfaehrt der Laptop nichts. Ist ihr Mikrofon danach offen, hat jemand gedrueckt."""
        self.nova(idle_minutes=10)
        fold = self.pair()
        core = await self.connect(fold, "core")
        await self.beat()
        await self.talking(core)
        core.tear()
        await self.until(lambda: not self.dialog._there.is_set())
        self.dialog._said_at -= 3600
        self.dialog._lost_at -= 3600
        back = await self.connect(fold, "core")
        back.send("mic", on=True, fresh=True)
        await self.until(lambda: self.dialog._mic_on)
        await asyncio.sleep(0.6)
        self.assertEqual((self.dialog.running, back.sounds, self.dialog._leaving), (True, [], None))
        self.dialog._said_at -= 601  # Es war doch nur ein Druck in der Tasche.
        await self.until(lambda: back.last("mute") == {"type": "mute", "on": True})
        self.assertTrue(self.dialog.running)

    async def test_a_talk_muted_at_the_last_moment_goes_on(self) -> None:
        self.nova(idle_minutes=10)
        core = await self.connect(self.pair(), "core")
        await self.talking(core)
        self.dialog._said_at -= 601
        self.assertTrue(self.dialog._forgotten())
        core.send("mic", on=False)
        await self.until(lambda: self.dialog.muted)
        await self.dialog._take_leave()  # War schon beschlossen, kommt aber erst jetzt an die Reihe.
        self.assertTrue(self.dialog.running)

    async def test_even_a_mute_talk_is_over_at_some_point(self) -> None:
        """Vergessen hiesse sonst: Das Modell belegt tagelang seinen Speicher, und der Laptop schlaeft nie wieder ein."""
        self.nova(idle_minutes=10)
        core = await self.connect(self.pair(), "core")
        await self.beat()
        await self.talking(core)
        core.send("mic", on=False)
        await self.until(lambda: self.dialog.muted)
        self.dialog._said_at = self.dialog._now() - clients.STANDBY - 1
        core.sounds.clear()
        await self.until(lambda: not self.dialog.running)
        self.assertEqual(core.sounds, [])  # Den Ton dazu hoerte niemand gern mitten in der Nacht.
        await self.until(lambda: core.last("phase")["phase"] == "off")
        self.assertIn("stumm", core.last("phase")["detail"])

    async def test_whoever_opens_the_microphone_and_says_nothing_is_mute_again(self) -> None:
        """Ein Druck in der Tasche, oder das Headset hat von selbst aufgelegt: Wer stumm war, will sein Gespraech danach noch vorfinden."""
        self.nova("Hallo.", idle_minutes=10)
        core = await self.connect(self.pair(), "core")
        await self.beat()
        await self.talking(core)
        for on in (False, True):
            core.send("mic", on=on)
            await self.until(lambda: self.dialog.muted is not on)
        self.dialog._said_at -= 601
        await self.until(lambda: core.last("mute") == {"type": "mute", "on": True})
        self.assertEqual(core.hummed, [MUTE])
        await asyncio.sleep(0.3)
        self.assertTrue(self.dialog.running)
        for on in (False, True):
            core.send("mic", on=on)
            await self.until(lambda: self.dialog.muted is not on)
        await self.speaking(core, "Hallo Nova.")
        self.ears.voice.return_value = 0.0
        core.speak(40)
        await self.until(lambda: core.last("agent_end") and core.last("agent_end")["text"] == "Hallo.")
        await self.quiet()
        self.dialog._said_at -= 601
        await self.until(lambda: not self.dialog.running)  # Danach ist es wieder wie immer.
        self.assertEqual(core.hummed, [MUTE, OVER])

    async def test_a_phone_hears_that_nova_had_to_give_up(self) -> None:
        """Warum, steht in der App. Steckt das Handy in der Tasche, liest das niemand, und beim naechsten Druck auf Play kaeme Musik."""
        for case in ("Handy", "Handy am Ohr", "PC"):
            with self.subTest(case):
                self.nova()
                core, pc = await self.connect(self.pair(), "core"), await self.connect()
                wire = pc if case == "PC" else core
                await self.talking(wire)
                if case == "Handy am Ohr":  # Der Nutzer telefoniert.
                    core.send("mic", on=False, still=True)
                    await self.until(lambda: not self.dialog._there.is_set())
                with self.assertLogs("agent.dialog", "ERROR"):
                    self.dialog._not_loaded(ModelError("Es fehlt eine Datei."))
                await self.until(lambda: wire.last("sound") == {"type": "sound", "on": False} and wire.last("phase")["phase"] == "error")
                self.assertEqual(core.hummed + pc.hummed, [OVER] if case == "Handy" else [])

    async def test_nobody_reads_pictures_ahead_that_nobody_asks_about(self) -> None:
        """Vor bewegtem Bild rechnete die Grafikeinheit sonst stundenlang fuer niemanden."""
        self.enterContext(unittest.mock.patch("agent.dialog.LOOK_EVERY", 0.0))
        self.nova(mode="vision", idle_minutes=0)
        fold = self.pair()
        core, view = await self.connect(fold, "core"), await self.connect(fold, "view")
        await self.talking(core)
        self.model.warm = warm = unittest.mock.AsyncMock()
        numbers = iter(range(1, 100))

        async def reads() -> bool:
            before, number, file = warm.await_count, next(numbers), io.BytesIO()
            picture = drawn("black")
            picture.paste("white", (200 * (number % 4), 0, 200 * (number % 4) + 200, 600))
            picture.save(file, "JPEG")
            view.show(number, file.getvalue())
            await asyncio.sleep(0.1)
            return warm.await_count > before

        self.assertTrue(await reads())
        core.send("mic", on=False)
        await self.until(lambda: self.dialog.muted)
        self.assertTrue(await reads())  # Wer gerade erst stumm ist, tippt vielleicht.
        self.dialog._said_at -= dialog.DROWSY + 1
        self.assertFalse(await reads())
        core.send("mic", on=True)
        await self.until(lambda: not self.dialog.muted)
        self.assertTrue(await reads())
        self.dialog._said_at -= dialog.DROWSY + 1
        self.assertTrue(await reads())  # Er schweigt nur eine Weile.
        self.dialog._said_at -= dialog.DOZING
        self.assertFalse(await reads())  # Er ist wohl nicht mehr da. Ein Gespraech am PC hat kein Ende.
        await self.speaking(core, "Und was siehst du jetzt?")
        self.dialog._speech.text = ""
        self.assertTrue(await reads())  # Sobald er etwas sagt, ist das neueste Bild wieder dran.
        self.ears.voice.return_value = 0.0
        self.dialog._drop_speech()
        core.send("mic", on=False, still=True)
        await self.until(lambda: not self.dialog._there.is_set())
        self.assertFalse(await reads())

    async def test_the_new_day_is_read_before_the_first_question(self) -> None:
        """Im Systemtext steht das Datum. Ein Gespraech ueber Mitternacht liesse sonst die erste Frage am Morgen warten."""
        self.nova()
        core = await self.connect(self.pair(), "core")
        await self.talking(core)
        await self.beat()
        await asyncio.sleep(0.3)
        self.model.warm = warm = unittest.mock.AsyncMock()
        self.dialog._quiet_since -= 5
        await asyncio.sleep(0.6)
        warm.assert_not_awaited()
        self.dialog._read_on -= timedelta(days=1)
        await self.until(lambda: warm.await_count)
        await asyncio.sleep(0.6)
        self.assertEqual(warm.await_count, 1)

    async def test_the_phone_does_not_inherit_the_mute_of_the_pc(self) -> None:
        for name, value in (("GRACE", 0.3), ("STANDBY", 60)):
            self.enterContext(unittest.mock.patch.object(clients, name, value))
        fold = self.pair()
        pc, view = await self.connect(), await self.connect(fold, "view")
        await self.talking(pc)
        pc.send("mic", on=False)
        await self.until(lambda: self.dialog.muted)
        view.send("start")
        await self.until(lambda: self.holder(pc) == fold)
        self.assertFalse(self.dialog.muted)
        await self.until(lambda: not self.dialog.running)  # Ihr Kern kam nie.

    async def test_the_old_device_forgets_its_mute_after_the_sound_is_gone(self) -> None:
        """Solange sich eine Seite fuer das Geraet mit dem Ton haelt, uebergeht sie `muted`. Kaeme es zu frueh, bliebe dort „Stumm“ stehen."""
        for name in ("wechseln", "beenden"):
            with self.subTest(name):
                self.nova()
                pc, core = await self.connect(), await self.connect(self.pair(), "core")
                await self.talking(pc)
                pc.send("mic", on=False)
                await self.until(lambda: self.dialog.muted)
                pc.got.clear()
                if name == "wechseln":
                    core.send("start")
                else:
                    pc.send("stop")
                await self.until(lambda: {"devices", "muted"} <= set(pc.kinds()))
                told = [message["holder"] if message["type"] == "devices" else message["on"] for message in pc.got if message["type"] in ("devices", "muted")]
                self.assertEqual(told, [self.dialog.clients.holder, False])

    # --- Erinnerungen und Wecker

    def bell(self) -> Bell:
        """Die Klingel, aber ohne echte Toene und Meldungen an diesem PC"""
        bell = self.dialog.bell
        bell._speakers, bell._toasts, bell._busy = unittest.mock.AsyncMock(), unittest.mock.Mock(), lambda: False
        bell._speakers.silent.return_value, bell._speakers.play.return_value = False, unittest.mock.Mock()
        return bell

    def wake(self) -> None:
        tomorrow = datetime.now() + timedelta(days=1)
        self.dialog.bell.save({"art": "wecker", "text": "Zug", "day": f"{tomorrow:%Y-%m-%d}", "time": "07:00"})

    async def test_a_reminder_is_heard_at_the_pc_while_the_phone_is_away(self) -> None:
        """Am PC meldet sie sich auch, wenn das Gespraech am Handy laeuft: Vielleicht liegt es in einem anderen Zimmer."""
        fold = self.pair()
        pc, core = await self.connect(), await self.connect(fold, "core")
        await self.talking(core)
        bell = self.bell()
        for reachable in (True, False):
            with self.subTest(reachable=reachable):
                self.dialog._quiet_since -= 1  # Sie platzt nicht in eine Antwort hinein.
                bell._looked = 0.0
                if not reachable:
                    core.send("mic", on=False)
                    await self.until(lambda: self.dialog.muted)
                    core.tear()
                    await self.until(lambda: not self.dialog._there.is_set())
                before = len(core.sounds)
                bell._speakers.play.reset_mock()
                bell._toasts.reset_mock()
                bell.shelf.calls.append(Call(f"c{reachable}", "r1", "erinnerung", "Zahnarzt", datetime.now()))
                bell._knock(time.time())
                await asyncio.sleep(0.05)
                self.assertEqual((len(core.sounds) > before, bell._speakers.play.await_count, bell._toasts.show.call_count), (reachable, 1, 1))
        self.assertEqual(pc.last("bell")["text"], "Zahnarzt")

    async def test_the_app_sets_every_alarm_itself(self) -> None:
        """Erst sagt ihr Kern, was am Handy geschehen ist, dann bekommt er den ganzen Plan, und danach nach jeder Aenderung. Sonst staende im ersten noch,
        was dort laengst erledigt ist. Die Ansicht und der PC brauchen ihn nicht."""
        bell, fold = self.bell(), self.pair()
        bell.shelf.put(create("erinnerung", "Tee", datetime.now() - timedelta(hours=1)))
        [tea] = bell.shelf.plans
        pc, view, core = await self.connect(), await self.connect(fold, "view"), await self.connect(fold, "core")
        self.wake()
        core.send("bell", id=tea.call_id, action="done", at=int(tea.due) + 60)
        await self.until(lambda: tea not in bell.shelf.plans)
        await asyncio.sleep(0.05)
        self.assertEqual((core.got[0]["type"], core.all("plan")), ("hello", []))
        core.arm({})
        await self.until(lambda: core.last("plan"))
        plan, example = core.last("plan"), json.loads((EXAMPLES / "plan.json").read_text(encoding="utf-8"))
        self.assertEqual([(call["text"], call["rung"]) for call in plan["calls"]], [("Zug", False)])
        self.like(plan)
        [shape, expected] = [{key: type(value) for key, value in calls[0].items()} for calls in (plan["calls"], example["calls"])]
        self.assertEqual(shape, expected)
        core.arm(plan)
        await self.until(lambda: self.agent.clients.armed(fold))
        await asyncio.sleep(0.05)
        self.assertEqual(core.all("plan"), [plan])  # Nur auf sein erstes Wort hin, sonst schriebe er sich mit dem Agenten endlos hin und her.
        self.wake()
        await self.until(lambda: core.last("plan")["rev"] > plan["rev"])
        back = await self.connect(fold, "core")  # Auch wenn sich nichts geaendert hat
        await asyncio.sleep(0.05)
        self.assertNotIn("plan", back.kinds())
        back.arm(core.last("plan"))
        await self.until(lambda: back.last("plan"))
        self.assertEqual(back.last("plan"), core.last("plan"))
        self.assertNotIn("plan", [*pc.kinds(), *view.kinds()])

    async def test_everyone_sees_which_phone_has_set_the_alarms(self) -> None:
        """Das sagt nur der Kern, und nur solange dort nichts im Weg steht. Sonst bleibt es dabei, bis er geht: Kommt etwas dazu, zieht er gleich nach."""
        self.bell()
        fold = self.pair()
        pc, view, core = await self.connect(), await self.connect(fold, "view"), await self.connect(fold, "core")
        core.arm({})
        self.wake()
        await self.until(lambda: core.last("plan") and core.last("plan")["calls"])

        def shown() -> list[bool]:
            return [next(device["armed"] for device in known if device["id"] == fold) for known in (pc.last("devices")["list"], pc.last("phones")["devices"])]

        plan = {key: core.last("plan")[key] for key in ("rev", "epoch")}
        self.like({"type": "armed", **plan, "problems": [], "heard": {}})
        for wire, stand in ((pc, plan), (view, plan), (core, plan | {"rev": plan["rev"] - 1}), (core, plan | {"epoch": ""}), (core, {"rev": plan["rev"]})):
            wire.send("armed", **stand, problems=[])
        await asyncio.sleep(0.05)
        self.assertEqual(shown(), [False, False])
        mute = ["Die Weckerlautstärke am Handy steht auf 0."]
        core.send("armed", **plan, problems=mute)
        await self.until(lambda: "notice" in pc.kinds())
        self.assertEqual((shown(), pc.last("notice")["text"]), ([False, False], "Fold7: Die Weckerlautstärke am Handy steht auf 0."))
        for problems, armed in (([], True), (mute, False), ([], True)):  # Er stellt sie wieder laut, leise und noch einmal laut.
            core.send("armed", **plan, problems=problems)
            await self.until(lambda armed=armed: shown() == [armed, armed])
        before = len(pc.all("devices")), len(pc.all("phones"))
        core.send("armed", **plan, problems=[])
        self.wake()
        await self.until(lambda: core.last("plan")["rev"] > plan["rev"])
        self.assertEqual((shown(), (len(pc.all("devices")), len(pc.all("phones")))), ([True, True], before))
        core.tear()
        await self.until(lambda: shown() == [False, False])

    async def test_the_examples_of_the_app_are_understood(self) -> None:
        """Genau diese Nachrichten schickt die App."""
        bell, fold = self.bell(), self.pair()
        core = await self.connect(fold, "core")

        def example(name: str) -> dict[str, Any]:
            message = json.loads((EXAMPLES / f"{name}.json").read_text(encoding="utf-8"))
            core.send(message["type"], **{key: value for key, value in message.items() if key != "type"})
            return message

        bell.shelf.rev, bell.shelf.epoch = 12, "5f3a9c1e"
        with unittest.mock.patch.object(bell, "armed", wraps=bell.armed) as told:
            armed = example("armed")
            await self.until(lambda: told.called)
        told.assert_called_once_with(fold, *(armed[key] for key in ("rev", "epoch", "problems", "heard")))
        bell.shelf.put(create("wecker", "Zug", datetime(2026, 12, 31, 7), number="a1b2c3d4"))
        now = datetime(2026, 12, 31, 7, 1).timestamp()
        bell._clock = lambda: now
        later = example("bell-later")
        await self.until(lambda: bell.shelf.calls)
        [call] = bell.shelf.calls
        self.assertEqual((call.id, call.state, call.again), (later["id"], "später", min(later["at"], now) + 600))
        example("bell-done")
        await self.until(lambda: not bell.shelf.calls)
        await self.until(lambda: core.last("plan")["calls"] == [])  # Die Quittung

    async def test_a_removed_phone_forgets_its_alarms(self) -> None:
        """Sonst klingelte dort weiter, was hier laengst geloescht ist, auch wenn sein Kern sich eben erst verbunden hat. Wird es wieder gekoppelt, darf es
        nicht aussehen, als stuende dort noch alles."""
        self.bell()
        self.wake()
        for arms in (True, False):
            with self.subTest(arms=arms):
                fold = self.pair()
                core = await self.connect(fold, "core", arms=arms)
                await self.until(lambda core=core, fold=fold: core.last("plan") and self.agent.clients.armed(fold) or not core.arms)
                self.agent.phones.remove(fold)
                await self.until(lambda core=core: core.closed)
                self.like(core.last("plan"))
                self.assertEqual([core.last("plan")[key] for key in ("rev", "epoch", "calls")], [0, "", []])

    async def test_broken_messages_change_nothing(self) -> None:
        """Eine kaputte Angabe loest weder etwas aus, noch trennt sie die Verbindung. Dahinter haengt am Handy das ganze Gespraech."""
        bell, fold = self.bell(), self.pair()
        core = await self.connect(fold, "core")
        self.wake()
        [plan] = bell.shelf.plans
        bell._clock = lambda: plan.due + 60
        number, now = plan.call_id, int(plan.due) + 60
        tea = create("erinnerung", "Tee", plan.moment - timedelta(hours=1)).call(late=True)  # Was noch wartet, wird mit jedem `heard` verglichen.
        bell.shelf.calls = [tea]
        broken = [
            *({"type": "bell", "id": number, "action": "later", "later": wrong} for wrong in ("²", "٣", "9" * 5000, "-5", "", None, 1.5, [], {}, "abend ")),
            *({"type": "bell", "id": other, "action": "done"} for other in (None, 7, "", "@", "weg@2026-12-31T07:00", f"{plan.id}@2026-12-31", "\u0000" * 99)),
            {"type": "bell", "id": number, "action": "done!"}, {"type": "bell", "id": number}, {"type": "bell"},
            *({"type": "armed", "rev": 5, "epoch": "a", "problems": []} | wrong for wrong in (
                {"rev": "5"}, {"rev": 10**400}, {"epoch": None}, {"problems": None}, {"problems": [None, {"x": 1}]}, {"heard": None}, {"heard": []},
                {"heard": "a"}, {"heard": {tea.id: "x"}}, {"heard": {tea.id: None}}, {"heard": {tea.id: []}}, {"heard": {tea.id: -(10**400)}},
            )),
        ]  # fmt: skip
        for text in (*map(json.dumps, broken), "[" * 100_000, "{", "\u0000", "null", "[]"):
            core._inbox.put_nowait({"type": "websocket.receive", "text": text})
        core.send("alive")
        await self.until(lambda: "alive" in core.kinds() or core.closed)
        self.assertEqual((core.closed, bell.shelf.plans, bell.shelf.calls, tea.state), (False, [plan], [tea], "kommt"))
        core.send("bell", id=number, action="later", later="10", at=-(10**400))
        await self.until(lambda: not bell.shelf.plans or core.closed)
        self.assertEqual([(call.state, call.again) for call in bell.shelf.calls], [("kommt", 0), ("später", now + 540)])

    async def test_a_promise_waits_for_a_phone(self) -> None:
        """Nova sagt erst „auf allen Geräten“, wenn ein Handy den Wecker gestellt hat. Solange steht sonst nichts still, und laenger als eine Sekunde wartet
        sie nicht."""
        for arms, ending in ((True, r"um 7 Uhr auf allen Geräten\.$"), (False, r"um 7 Uhr\. Lass dafür bitte den Laptop und das Programm an\.$")):
            with self.subTest(arms=arms):
                self.nova(WAKE)
                bell, fold = self.bell(), self.pair()
                pc, core = await self.connect(), await self.connect(fold, "core", arms=arms)
                await self.talking(pc)
                before = len(pc.all("agent_end"))
                pc.send("text", text="Weck mich morgen um sieben.")
                await self.until(lambda bell=bell: bell.shelf.plans)
                if not arms:
                    pc.send("alive")
                    await self.until(lambda pc=pc: "alive" in pc.kinds())
                    self.assertEqual(len(pc.all("agent_end")), before)
                await self.until(lambda pc=pc, before=before: len(pc.all("agent_end")) > before)
                self.assertRegex(pc.last("agent_end")["text"], ending)
                self.assertNotIn("notice", pc.kinds())
                core.tear()
                await self.until(lambda bell=bell: bell._host.apps[0].there is False)
                bell.tick()
                await asyncio.sleep(0.02)
                self.assertEqual([message["text"].partition(".")[0] for message in pc.all("notice")], [] if arms else ["Fold7 hat das noch nicht übernommen"])
                bell.remove(bell.shelf.plans[0].id)

    async def test_who_speaks_into_a_promise_keeps_the_alarm(self) -> None:
        """Gestellt ist er da schon. Wuesste das Modell nichts davon, stellte es ihn beim naechsten Satz noch einmal."""
        self.nova(WAKE)
        bell, fold = self.bell(), self.pair()
        pc = await self.connect()
        await self.connect(fold, "core")
        await self.talking(pc)
        pc.send("text", text="Weck mich morgen um sieben.")
        await self.until(lambda: bell.shelf.plans)
        pc.send("interrupt")
        await self.until(lambda: self.dialog._reply is None)
        await self.quiet()
        self.assertEqual([entry.role for entry in self.dialog._memory.entries][-3:], ["user", "assistant", "tool"])
        self.assertIn("Gestellt: Wecker", self.dialog._memory.entries[-1].text)
        self.assertEqual(len(bell.shelf.plans), 1)

    async def test_after_a_break_the_melody_does_not_go_on_at_the_app(self) -> None:
        """Dort klingelt laengst die eigene, auch wenn nur eine andere App den Ton nahm. Ein Browser kann das nicht und bekommt den Rest."""
        for kind, breaks, goes_on in (("app", True, False), ("app", False, False), ("browser", True, True), ("browser", False, True)):
            with self.subTest(kind=kind, breaks=breaks):
                self.nova()
                bell, device = self.bell(), self.pair("Fold7" if kind == "app" else "Chrome", kind)
                role = "core" if kind == "app" else ""
                wire = await self.connect(device, role)
                await self.talking(wire)
                self.wake()
                due = bell.shelf.plans[0].due
                bell._clock = lambda due=due: due
                bell.tick()
                await self.until(lambda wire=wire: any(lane == 1 for lane, _, _ in wire.sounds))
                wire.tear() if breaks else wire.send("mic", on=False, still=True)
                await self.until(lambda: not self.dialog._there.is_set())
                await asyncio.sleep(0.3)
                if breaks:
                    wire = await self.connect(device, role)
                wire.send("mic", on=True)
                await self.until(lambda: self.dialog._there.is_set())
                wire.sounds.clear()
                await asyncio.sleep(0.6)
                self.assertEqual(any(lane == 1 for lane, _, _ in wire.sounds), goes_on)
                bell._hush()

    async def test_bringing_the_talk_to_the_pc_does_not_double_the_melody(self) -> None:
        """Dort klingeln die Lautsprecher schon seit dem Anfang der Runde."""
        for kind, stops in (("app", False), ("browser", False), ("browser", True)):
            with self.subTest(kind=kind, stops=stops):
                self.nova()
                bell, device = self.bell(), self.pair("Fold7" if kind == "app" else "Chrome", kind)
                pc, wire = await self.connect(), await self.connect(device, "core" if kind == "app" else "")
                await self.talking(wire)
                self.wake()
                due = bell.shelf.plans[0].due
                bell._clock = lambda due=due: due
                bell.tick()
                await self.until(lambda wire=wire: any(lane == 1 for lane, _, _ in wire.sounds))
                self.assertEqual((bell._speakers.play.await_count, pc.sounds), (1, []))
                if stops:  # Erst am Handy beendet, dann am PC begonnen
                    wire.send("stop")
                    await self.until(lambda: not self.dialog.running)
                pc.send("start")
                await self.until(lambda pc=pc: self.holder(pc) == "pc")
                await asyncio.sleep(0.6)
                rest = sum(samples for lane, _, samples in pc.sounds if lane == 1)
                self.assertLessEqual(rest, chimes.RATE // 4)  # Hoechstens das eine schon ausgeblendete Stueck
                bell._hush()

    async def test_where_a_melody_comes_out(self) -> None:
        """Dort, wo Nova gerade zu hoeren ist, auch waehrend ein Modell laedt. Muss das Geraet schweigen oder ist es weg, nirgends."""
        fold, tablet, _ = self.pair(), self.pair("Tablet"), self.pair("Chrome", "browser")
        pc, core, _ = await self.connect(), await self.connect(fold, "core"), await self.connect(tablet, "view")  # Eine Ansicht allein stellt keinen Wecker.
        self.assertEqual((self.dialog.talks_at, self.dialog.apps), (None, [App(fold, "Fold7", True), App(tablet, "Tablet", False)]))
        loaded = asyncio.Event()
        self.dialog.load = loaded.wait
        core.send("start")
        await self.until(lambda: self.dialog.phase == "loading")
        self.assertEqual(self.dialog.talks_at, fold)
        loaded.set()
        await self.talking(core)
        self.assertEqual(self.dialog.talks_at, fold)
        core.send("mic", on=False, still=True)
        await self.until(lambda: self.dialog.talks_at is None)
        core.send("mic", on=True)
        await self.until(lambda: self.dialog.talks_at == fold)
        core.tear()
        await self.until(lambda: self.dialog.talks_at is None)
        self.assertEqual([app.there for app in self.dialog.apps], [False, False])
        await self.talking(pc)
        self.assertEqual(self.dialog.talks_at, "pc")
        await self.dialog.stop()
        self.assertIsNone(self.dialog.talks_at)
        self.agent.phones._saved.on = False
        self.assertEqual(self.dialog.apps, [])  # Von dort kaeme nichts herein.

    async def test_the_speakers_at_the_pc_can_be_chosen_at_the_phone(self) -> None:
        built = []
        with (
            unittest.mock.patch.object(server, "Agent", lambda *_: self.agent),
            unittest.mock.patch.object(server, "Starlette", lambda **more: built.append(Starlette(**more)) or built[-1]),
        ):
            server.create_app(preload=False)
        self.bell()._speakers.names.return_value = ["Lautsprecher (Realtek)"]
        phones = self.agent.phones
        token = phones.pair(phones.new_code()["code"], "Fold7", kind="app", install="Fold7").token
        client = TestClient(built[0], base_url=f"https://{phones.host}")
        self.assertEqual(client.get("/api/reminders/devices").status_code, 403)
        client.cookies.set(server.DEVICE_COOKIE, token)
        self.assertEqual(client.get("/api/reminders/devices").json(), {"devices": ["Lautsprecher (Realtek)"]})

    async def test_half_a_character_does_not_end_the_access(self) -> None:
        """Ein Name, der sich nicht speichern laesst, sperrte sonst bis zum Neustart alle Handys aus."""
        phones = self.agent.phones
        token = phones.pair(phones.new_code()["code"], "Fold\ud800", kind="app", install="Fold7\ud800").token
        self.assertEqual([device.name for device in phones._saved.devices if phones.who(token) == device.id], ["Fold"])
        phones._save()

    async def test_a_removed_phone_is_cut_off(self) -> None:
        fold = self.pair()
        pc, core, view = await self.connect(), await self.connect(fold, "core"), await self.connect(fold, "view")
        await self.talking(core)
        self.assertTrue(self.dialog._mic_on)
        self.agent.phones.remove(fold)
        await self.until(lambda: core.closed and view.closed)
        self.assertEqual((self.dialog.running, self.dialog._mic_on, [device["id"] for device in pc.last("devices")["list"]]), (True, False, ["pc"]))
        await self.talking(pc)  # Der PC kann uebernehmen.
        self.assertEqual(self.holder(pc), "pc")

    async def test_a_removed_phone_has_no_say_even_if_it_does_not_listen(self) -> None:
        """Nimmt es nichts mehr ab, kommt das Ende seiner Verbindung nie an die Reihe. Es haette Nova noch minutenlang gesteuert."""
        fold = self.pair()
        pc, view = await self.connect(), await self.connect(fold, "view")
        await self.talking(pc)
        view.stuck = True
        self.agent.clients.tell({"type": "notice", "level": "info", "text": "Die steckt schon in der Leitung."})
        await asyncio.sleep(0.02)
        self.agent.phones.remove(fold)
        view.send("mode", mode="screen")
        view.send("start")
        await asyncio.sleep(0.05)
        self.assertEqual((self.dialog.settings.mode, self.holder(pc)), ("voice", "pc"))
        await self.until(lambda: view.closed)

    async def test_a_removed_phone_is_cut_off_even_if_its_file_is_locked(self) -> None:
        """Auch wenn gerade eine Sicherung die Liste offen hat: Wer ein verlorenes Handy entfernt, verlaesst sich darauf."""
        fold = self.pair()
        pc, core, view = await self.connect(), await self.connect(fold, "core"), await self.connect(fold, "view")
        await self.talking(core)
        with unittest.mock.patch("agent.phone.write_atomic", side_effect=PermissionError), self.assertRaisesRegex(ValueError, "Das Gerät ist getrennt."):
            self.agent.phones.remove(fold)
        await self.until(lambda: core.closed and view.closed)
        self.assertEqual((self.dialog._mic_on, pc.last("phones")["devices"], [device["id"] for device in pc.last("devices")["list"]]), (False, [], ["pc"]))

    async def test_a_removed_phone_still_gets_what_is_on_its_way(self) -> None:
        """Etwa, dass es Novas Wecker vergessen soll. Unterwegs dauert das einen Augenblick."""
        fold = self.pair()
        core = await self.connect(fold, "core")
        send = core.send_text

        async def slowly(text: str) -> None:
            await asyncio.sleep(0.1)
            await send(text)

        core.send_text = slowly
        for text in ("Eins", "Zwei"):
            self.agent.clients.tell({"type": "notice", "level": "info", "text": text})
        self.agent.phones.remove(fold)
        await self.until(lambda: core.closed)
        self.assertEqual([message["text"] for message in core.all("notice")], ["Eins", "Zwei"])

    async def test_the_app_may_be_seen_before_its_core_is_there(self) -> None:
        self.enterContext(unittest.mock.patch.object(clients, "GRACE", 0.3))
        fold = self.pair()
        view = await self.connect(fold, "view")
        view.send("start")
        await self.until(lambda: self.dialog.running)
        core = await self.connect(fold, "core")
        await self.until(lambda: core.last("sound") == {"type": "sound", "on": True})
        await asyncio.sleep(0.4)
        self.assertTrue(self.dialog.running)

    async def test_the_examples_are_complete(self) -> None:
        """Nach diesen Beispielen richtet sich auch die App."""
        for file in EXAMPLES.glob("*.json"):
            message = json.loads(file.read_text(encoding="utf-8"))
            self.assertEqual(message["type"], file.stem.partition("-")[0], file.name)
        wanted = {"hello", "devices", "mode", "start", "sound", "mute", "muted", "progress", "level", "alive", "played", "mic"}
        wanted |= {"plan", "armed", "bell-done", "bell-later"}
        self.assertLessEqual(wanted, {file.stem for file in EXAMPLES.glob("*.json")})


if __name__ == "__main__":
    unittest.main()
