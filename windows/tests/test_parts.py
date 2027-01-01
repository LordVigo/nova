"""Bausteine des Gespraechs ohne Modelle: Antwort, Mitschrift, Kamera, Werkzeuge und der Schutz der Webseite.

    .venv/Scripts/python.exe -m unittest tests.test_parts
"""

import asyncio
import base64
import contextlib
import functools
import hashlib
import io
import json
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import numpy as np
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from PIL import Image, ImageDraw, ImageFont
from starlette.applications import Starlette
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.client import connect as connect_beside
from websockets.sync.client import connect

from agent import __version__, echo, heat, llama, papers, phone, prompts, server, tools, web
from agent.__main__ import _find
from agent.camera import Album, Camera
from agent.clients import PC, Client
from agent.llama import Llama, ModelError, Refused, ToolCall, Usage, _pace
from agent.mcp_hub import Question, ToolInfo, ToolResult, validate
from agent.notebook import Edit, Notebook
from agent.paths import ROOT
from agent.reply import Reply
from agent.server import create_app
from agent.settings import Settings
from agent.transcript import Transcript

from .fake_llama import FakeLlama
from .test_screen import EDITOR, Desk

LETTER = 100  # Abtastwerte je Buchstabe der Teststimme


class Apart(unittest.TestCase):
    """Wer den ganzen Agenten aufbaut, bekommt ein eigenes, leeres Notizbuch, eigene MCP-Server und Zugangsdaten, nie die des Nutzers."""

    def setUp(self):
        self.notes, config = (Path(self.enterContext(tempfile.TemporaryDirectory())) for _ in range(2))
        self.enterContext(patch.object(server, "NOTES", self.notes))
        self.enterContext(patch.object(server, "McpHub", functools.partial(server.McpHub, file=config / "mcp.json")))
        self.enterContext(patch.object(server, "Vault", functools.partial(server.Vault, config / "secrets.json")))


class Replies(unittest.IsolatedAsyncioTestCase):
    def reply(self) -> Reply:
        async def say(text: str) -> np.ndarray:
            return np.zeros(len(text) * LETTER, np.int16)

        self.sent = []
        return Reply(7, 3, lambda message, sound: self.sent.append(message["type"]), say)

    async def spoken(self, *steps) -> Reply:
        reply = self.reply()
        for step in steps:
            (reply.aside if step.startswith("!") else reply.write)(step.lstrip("!"))
        reply.close()
        await asyncio.sleep(0.02)
        return reply

    async def test_stays_silent_until_released(self):
        reply = await self.spoken("Der Rhein ist lang.")
        self.assertEqual(self.sent, [])
        reply.release()
        self.assertEqual(self.sent, ["agent_begin", "agent_text", "agent_audio"])

    async def test_only_heard_words_count(self):
        reply = await self.spoken("Der Rhein ist lang. Die Elbe auch.")
        reply.release()
        reply.on_played(len("Der Rhein is") * LETTER)
        self.assertEqual(reply.heard(), "Der Rhein")
        self.assertFalse(reply.over.is_set())
        reply.on_played(reply.samples)
        self.assertEqual(reply.heard(), "Der Rhein ist lang. Die Elbe auch.")
        self.assertTrue(reply.over.is_set())

    async def test_knows_its_latest_sound(self):
        async def say(text: str) -> np.ndarray:
            return np.full(len(text) * LETTER, 16384, np.int16)

        reply = Reply(1, 1, lambda message, sound: None, say)
        reply.write("Eins. " * 200)
        reply.close()
        await asyncio.sleep(0.02)
        reply.release()
        reply.on_played(24000)
        lately = reply.sound_lately(1)  # Eineinhalb Sekunden davor und eine Viertelsekunde danach
        self.assertEqual((len(lately), lately[47999], lately[48000], lately[-1]), (84000, 0, 0.5, 0.5))

    async def test_remarks_are_shown_but_not_remembered(self):
        reply = await self.spoken("!Moment, ich schaue nach.", "Morgen regnet es.")
        reply.release()
        reply.on_played(reply.samples)
        self.assertEqual(reply.shown(), "Moment, ich schaue nach. Morgen regnet es.")
        self.assertEqual(reply.heard(), "Morgen regnet es.")

    async def test_text_before_a_tool_is_spoken_at_once(self):
        reply = self.reply()
        reply.write("Moment, ich schaue nach.")
        reply.pause()
        reply.release()
        await asyncio.sleep(0.02)
        self.assertEqual(self.sent.count("agent_audio"), 2 if reply.samples else 0)
        reply.write("Morgen regnet es.")
        reply.close()
        await asyncio.sleep(0.02)
        self.assertEqual(reply.text, "Moment, ich schaue nach. Morgen regnet es.")
        self.assertEqual(reply._pieces[-1].end, len(reply.text))

    async def test_stopping_ends_it_at_once(self):
        reply = await self.spoken("Der Rhein ist lang.")
        reply.release()
        reply.stop()
        self.assertEqual(self.sent[-1], "flush")
        self.assertTrue(reply.over.is_set())
        self.assertEqual(reply.heard(), "")

    async def test_starts_over_at_another_device(self):
        """Dort beginnt der Ton wieder bei null. Was der Nutzer am alten schon gehoert hat, bleibt gehoert."""
        reply = self.reply()
        reply.aside("Moment, ich schaue nach.")
        await asyncio.sleep(0.02)
        reply.release()
        reply.on_played(reply.samples)
        self.assertFalse(reply.under_way())
        self.sent.clear()
        reply.start_over()
        reply.write("Morgen regnet es.")
        reply.close()
        await asyncio.sleep(0.02)
        self.assertEqual((self.sent, reply.audible, reply.shown()), (["flush"], False, "Moment, ich schaue nach."))
        reply.release()
        self.assertEqual(self.sent[1:], ["flush", "agent_audio", "agent_text", "agent_audio"])
        reply.on_played(480)
        self.assertEqual((reply.shown(), reply.over.is_set()), ("Moment, ich schaue nach.", False))
        reply.on_played(reply.samples)
        self.assertEqual((reply.heard(), reply.over.is_set()), ("Morgen regnet es.", True))

    async def test_knows_when_the_answer_itself_is_heard(self):
        reply = await self.spoken("!Moment, ich schaue nach.", "Morgen regnet es.")
        reply.release()
        for played, heard in ((0, False), (len("Moment, ich schaue nach. ") * LETTER, False), (len("Moment, ich schaue nach. Morgen ") * LETTER, True)):
            reply.on_played(played)
            self.assertEqual(reply.under_way(), heard, played)
        reply = await self.spoken("Morgen regnet es.")
        reply.release()  # Ganz hinaus, aber ob davon schon etwas zu hoeren war, weiss nur das Geraet.
        self.assertFalse(reply.under_way())

    async def test_starting_over_takes_as_long_as_before(self):
        """Meldet das neue Geraet nichts, gilt sie erst als gehoert, wenn sie dort ganz verklungen sein muss."""
        reply = await self.spoken("!" + "Moment, ich schaue nach. " * 4, "Ja.")
        reply.release()
        reply.on_played(reply.samples - LETTER)
        reply.start_over()
        reply.release()
        with patch("agent.reply.GRACE", 0):
            await asyncio.sleep(0.05)
            reply.check_stalled()
            self.assertFalse(reply.over.is_set())
            await asyncio.sleep(reply.samples / 48000)
            reply.check_stalled()
            self.assertTrue(reply.over.is_set())


def babble(seed: int, seconds: float = 3.0) -> np.ndarray:
    """Sprachaehnliches Geraeusch mit 48 kHz: Toene, deren Lautstaerke unabhaengig voneinander schwankt."""
    random, time = np.random.default_rng(seed), np.arange(int(seconds * 48000)) / 48000
    beats = np.linspace(0, seconds, int(seconds * 12))
    sound = sum(np.interp(time, beats, random.random(len(beats)) ** 3) * np.sin(2 * np.pi * tone * time) for tone in np.geomspace(300, 6000, 24))
    return (sound / np.abs(sound).max() / 2).astype(np.float32)


class Model(unittest.IsolatedAsyncioTestCase):
    """Die Verbindung zum Sprachmodell"""

    async def ask(self, *deltas: dict) -> list:
        self.bodies = []

        def answer(request: httpx.Request) -> httpx.Response:
            self.bodies.append(json.loads(request.content))
            return httpx.Response(200, text="".join(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n" for delta in deltas) + "data: [DONE]\n\n")

        model = Llama()
        model._client = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://modell")
        async with model._client:
            return [event async for event in model.chat([{"role": "tool", "content": "Ergebnis"}])]

    async def test_endless_hidden_thoughts_are_cut_off(self):
        with self.assertLogs("agent.llama", "WARNING"):
            events = await self.ask(*[{"reasoning_content": "17"}] * 500, {"content": "Zu spät."})
        self.assertEqual([type(event) for event in events], [Usage])

    async def test_a_few_hidden_thoughts_do_no_harm(self):
        events = await self.ask({"role": "assistant", "content": None}, *[{"reasoning_content": "Hm"}] * 20, *[{"content": "Ja. "}] * 200)
        self.assertEqual("".join(event for event in events if isinstance(event, str)), "Ja. " * 200)

    def test_the_display_counts_tokens(self):
        reading = _pace({"prompt_progress": {"total": 5000, "cache": 4000, "processed": 4500}}, aside=False)
        self.assertEqual((reading.state, reading.prompt, reading.fresh, reading.read), ("reading", 5000, 1000, 500))
        writing = _pace({"timings": {"cache_n": 4000, "prompt_n": 1000, "predicted_n": 30, "predicted_per_second": 21.5}}, aside=False, before=10)
        self.assertEqual((writing.state, writing.prompt, writing.written, writing.rate), ("writing", 5000, 40, 21.5))
        self.assertIsNone(_pace({"choices": []}, aside=False))

    async def test_the_model_never_thinks_in_secret(self):
        await self.ask({"content": "Ja."})
        self.assertIn([100, False], self.bodies[0]["logit_bias"])
        closing = (Path(server.__file__).parent / "gemma.jinja").read_text(encoding="utf-8").split("add_generation_prompt")[-1]
        self.assertEqual(closing.count("<|channel>thought\\n<channel|>"), 2)  # nach dem Nutzer und nach einem Werkzeug


class Requests(unittest.IsolatedAsyncioTestCase):
    """Womit ein Sprachmodell startet und was es mit jeder Anfrage bekommt"""

    TALK = [{"role": "system", "content": "Sprich."}, {"role": "user", "content": "Hör zu."}]
    TOOLS = [{"type": "function", "function": {"name": "suchen"}}]
    # Zeichen fuer Zeichen so wie bei den Messungen. Daran haengen der Zwischenspeicher und alle Messungen.
    HEARD = '{"messages":[{"role":"system","content":"Sprich."},{"role":"user","content":"Hör zu."}],'
    GEMMA = '"cache_prompt":true,"id_slot":%d,"chat_template_kwargs":{"enable_thinking":false},"logit_bias":[[100,false]]'
    WITH_TOOLS = ',"tools":[{"type":"function","function":{"name":"suchen"}}],"tool_choice":"%s","parallel_tool_calls":false'
    SAMPLING = ',"temperature":%s,"top_p":0.95,"top_k":64'
    LIVE = ',"stream":true,"timings_per_token":true,"return_progress":true}'

    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(llama, "_LOG", folder / "llama.log"))  # Die Protokolle des Nutzers bleiben, wie sie sind.
        self.enterContext(patch.object(llama, "LOGS", folder))
        self.shelf = folder / "anfang"
        self.enterContext(patch.object(llama, "BEGINNINGS", self.shelf))
        self.enterContext(patch.object(llama, "_CALM", 0))
        self.bodies: list[str] = []

    def connected(self, model: Llama) -> Llama:
        def answer(request: httpx.Request) -> httpx.Response:
            self.bodies.append(request.content.decode())
            if not json.loads(request.content).get("stream"):
                return httpx.Response(200, json={})
            return httpx.Response(200, text='data: {"choices": [{"delta": {"content": "Ja."}, "finish_reason": "stop"}]}\n\ndata: [DONE]\n\n')

        model._client = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://modell")
        self.addAsyncCleanup(model._client.aclose)
        return model

    async def command(self, model: Llama) -> list[str]:
        """Die Befehlszeile, mit der es starten wuerde"""
        start = AsyncMock(side_effect=ModelError("Genug gesehen."))
        with (
            patch.object(asyncio, "create_subprocess_exec", start), patch.object(llama, "free_memory_gb", lambda: 64.0),
            patch.object(Path, "exists", lambda _: True), self.assertRaises(ModelError),
        ):  # fmt: skip
            await model.start()
        return list(start.call_args.args)

    async def test_gemma_is_asked_as_ever(self):
        model = self.connected(Llama())
        [_ async for _ in model.chat(self.TALK)]
        [_ async for _ in model.chat(self.TALK, self.TOOLS, tool_choice="required")]
        await model.warm(self.TALK)
        await model.warm(self.TALK, self.TOOLS)
        talk = self.GEMMA % 0
        self.assertEqual(self.bodies, [
            self.HEARD + '"max_tokens":1500,' + talk + self.SAMPLING % "1.0" + self.LIVE,
            self.HEARD + '"max_tokens":1500,' + talk + self.WITH_TOOLS % "required" + self.SAMPLING % "1.0" + self.LIVE,
            self.HEARD + '"max_tokens":0,' + talk + self.SAMPLING % "1.0" + "}",
            self.HEARD + '"max_tokens":0,' + talk + self.WITH_TOOLS % "auto" + self.SAMPLING % "1.0" + "}",
        ])  # fmt: skip

    async def test_gemma_writes_notes_as_ever(self):
        await self.connected(Llama()).write([{"role": "system", "content": "Schreib."}, {"role": "user", "content": "x" * 1100}], 50)
        task = '{"messages":[{"role":"system","content":"Schreib."},{"role":"user","content":"%s"}],"max_tokens":%d,' + self.GEMMA % 1 + self.SAMPLING % "0.3"
        self.assertEqual(self.bodies, [task % ("x" * 992, 0) + "}", task % ("x" * 1100, 50) + self.LIVE])

    async def test_muse_thinks_for_itself_when_it_writes(self):
        """Der fertige Gedanke genuegt dafuer nicht: Ohne eigenes Nachdenken trug es in eine Kostentabelle 38 statt 836 Euro ein."""
        model = self.connected(Llama(profile=llama.muse()))
        for casual in (True, False):  # Worum es im Gespraech gerade geht, spielt keine Rolle.
            model.casual = casual
            self.bodies.clear()
            await model.write([{"role": "system", "content": "Schreib."}, {"role": "user", "content": "x" * 1100}], 50)
            for body, size, length, live in zip(map(json.loads, self.bodies), (992, 1100), (0, 1550), (False, True), strict=True):
                self.assertEqual(body, {
                    "messages": [{"role": "system", "content": "Schreib."}, {"role": "user", "content": "x" * size}], "max_tokens": length,
                    "cache_prompt": True, "id_slot": 1, "reasoning_effort": "low", "temperature": 0.3, "top_p": 0.95, "top_k": 64,
                } | ({"stream": True, "timings_per_token": True, "return_progress": True} if live else {}))  # fmt: skip

    async def test_gemma_starts_as_ever(self):
        program, host, address, port, _, *options = await self.command(Llama())
        folder, code = llama.MODELS / "gemma-4-26b-a4b-qat", Path(llama.__file__).parent
        self.assertEqual((program, host, address, port), (str(llama.RUNTIME / "llama-vulkan" / "llama-server.exe"), "--host", "127.0.0.1", "--port"))
        self.assertEqual(options, [
            "-m", str(folder / "gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf"), "--mmproj", str(folder / "mmproj-BF16.gguf"), "--image-max-tokens", "280",
            "-ngl", "99", "-fa", "on", "--load-mode", "none", "--fit", "off", "-np", "2", "-c", "32768", "-b", "384", "-ub", "384", "--swa-full",
            "--cache-ram", "0", "--chat-template-file", str(code / "gemma.jinja"), "--reasoning", "off", "-t", "4", "--poll", "0", "--no-ui",
            "--no-slots", "--offline",
        ])  # fmt: skip

    async def test_muse_starts_with_its_own_options(self):
        models, code = self.shelf.parent / "models", Path(llama.__file__).parent
        folder = models / "muse"
        self.enterContext(patch.object(llama, "MODELS", models))  # Die echten Dateien muessen fuer die Tests nicht da sein.
        self.enterContext(patch.object(llama, "_EXE", models / "llama-server.exe"))
        folder.mkdir(parents=True)
        for path in (llama._EXE, *llama.muse().files[:3]):
            path.touch()
        program, _, _, _, _, *options = await self.command(Llama(profile=llama.muse()))
        self.assertEqual(program, str(llama._EXE))
        self.assertEqual(options, [
            "-m", str(folder / "Muse-Glimmer-1.5-30B-UD-Q4_K_XL.gguf"), "-md", str(folder / "dflash-Muse-Glimmer-1.5-30B-Q4_K_M.gguf"), "-ngld", "99",
            "--spec-type", "draft-dflash2", "--spec-draft-n-max", "3", "--spec-draft-sampling", "probabilistic",
            "--mmproj", str(folder / "mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf"), "--image-max-tokens", "280",
            "-ngl", "99", "-fa", "on", "--load-mode", "none", "--fit", "off", "-np", "2", "-c", "40960", "-b", "64", "-ub", "64", "--swa-full",
            "--cache-ram", "0", "--chat-template-file", str(code / "muse.jinja"), "-t", "4", "--poll", "0", "--no-ui", "--offline",
            "--slot-save-path", str(self.shelf),
        ])  # fmt: skip
        self.assertTrue((code / "muse.jinja").exists())
        self.assertTrue(self.shelf.is_dir())  # Fehlt der Ordner, startet llama-server nicht.

    async def test_muse_gets_a_ready_thought_with_every_request(self):
        """Ganz ohne trifft es nur 7 von 20 Aufrufen. Das gilt fuers Einlesen genauso, sonst passt der Zwischenspeicher nicht zur Antwort."""
        model = self.connected(Llama(profile=llama.muse()))
        [_ async for _ in model.chat(self.TALK, self.TOOLS)]
        await model.read(self.TALK, self.TOOLS)
        for body, length in zip(map(json.loads, self.bodies), (llama.ANSWER, 0), strict=True):
            banned = [token for token, allowed in body.pop("logit_bias") if not allowed]
            self.assertEqual((len(banned), len(set(banned)), banned[0]), (429, 429, 19669))  # „=self“ und alles mit einer Leerzeile
            self.assertEqual(body, {
                "messages": self.TALK, "max_tokens": length, "cache_prompt": True, "id_slot": 0,
                "reasoning_effort": "low", "chat_template_kwargs": {"thought": prompts.THOUGHT},
                "tools": self.TOOLS, "tool_choice": "auto", "parallel_tool_calls": False, "temperature": 1.0, "top_p": 0.95, "top_k": 64,
                "stream": True, "timings_per_token": True, "return_progress": True,
            })  # fmt: skip
        self.assertIn("thought", (Path(llama.__file__).parent / "muse.jinja").read_text(encoding="utf-8"))  # Die Vorlage des Herstellers kennt das nicht.

    async def test_muse_gets_another_thought_for_mere_talk(self):
        """Der fuer Auftraege macht es beim Plaudern uebereifrig, der fuers Reden („Tool only if asked“) bremst es bei Auftraegen."""
        model = self.connected(Llama(profile=llama.muse()))
        for casual, thought in ((True, prompts.TALK_THOUGHT), (False, prompts.THOUGHT)):
            model.casual = casual
            await model.warm(self.TALK, self.TOOLS)
            body = json.loads(self.bodies[-1])
            self.assertEqual((body["chat_template_kwargs"], body["reasoning_effort"], len(body["logit_bias"])), ({"thought": thought}, "low", 429))
        self.assertNotEqual(prompts.TALK_THOUGHT, prompts.THOUGHT)

    async def test_gemma_does_not_care_what_it_is_for(self):
        model = self.connected(Llama())
        for casual in (True, False):
            model.casual = casual
            await model.warm(self.TALK, self.TOOLS)
        self.assertEqual(self.bodies[0], self.bodies[1])

    async def test_each_model_asks_for_its_own_files_and_memory(self):
        model = Llama(profile=llama.muse())
        for missing in ("dflash-Muse", "mmproj-Muse"):
            with patch.object(Path, "exists", lambda path, missing=missing: missing not in path.name), self.assertRaisesRegex(ModelError, missing):
                await model.start()
        enough = patch.object(Path, "exists", lambda _: True), patch.object(llama, "free_memory_gb", lambda: 23.0)
        with enough[0], enough[1], self.assertRaisesRegex(ModelError, "24 GB nötig"):
            await model.start()


class Ending(unittest.IsolatedAsyncioTestCase):
    """Beenden, laden, schreiben: Nie laeuft ein Modell doppelt, und eine Schreibarbeit wartet nie auf eines, das nicht wiederkommt."""

    TASK = [{"role": "system", "content": "Schreib."}, {"role": "user", "content": "Holz kostet 600 Euro. " * 30}]

    async def asyncSetUp(self):
        self.enterContext(patch.object(llama, "_CALM", 0.01))
        self.server = FakeLlama(self)
        self.crashes = 0
        self.model = Llama(self.on_crash, None, self.server.gemma())
        self.addAsyncCleanup(self.model.stop)

    def on_crash(self) -> None:
        self.crashes += 1

    async def reading(self) -> asyncio.Task:
        """Eine Schreibarbeit, die gerade einliest"""
        self.server.pause = 0.02
        work = asyncio.create_task(self.model.write(self.TASK, 100))
        while not sum(self.server.read):
            await asyncio.sleep(0.005)
        return work

    async def test_stop_waits_until_the_process_is_gone(self):
        self.server.ending = 0.05
        await self.model.start()
        await self.model.stop()
        self.assertEqual(self.server.alive, [])
        await self.model.start()
        stopping = asyncio.create_task(self.model.stop())
        for _ in range(3):  # Der Nutzer klickt weiter, das bricht den ganzen Wechsel ab.
            await asyncio.sleep(0.01)
            stopping.cancel()
        await asyncio.wait([stopping])
        self.assertEqual((stopping.cancelled(), self.server.alive, self.model.running, self.crashes), (True, [], False, 0))

    async def test_a_cancelled_start_leaves_no_process(self):
        self.server.loaded.clear()
        self.server.ending = 0.03
        starting = asyncio.create_task(self.model.start())
        while not self.server.alive:
            await asyncio.sleep(0.005)
        starting.cancel()
        await asyncio.wait([starting])
        self.assertEqual((self.server.alive, self.model.running), ([], False))

    async def test_starting_waits_until_the_old_process_is_gone(self):
        self.server.ending = 0.05
        await self.model.start()
        stopping = asyncio.create_task(self.model.stop())
        await asyncio.sleep(0.01)
        await self.model.start()
        await stopping
        self.assertEqual((self.server.most, len(self.server.commands), self.model.running), (1, 2, True))

    async def test_writing_gives_up_when_the_model_is_ended_on_purpose(self):
        await self.model.start()
        self.enterContext(patch.object(llama, "_SECOND", 0.001))
        for trouble in ("liest gerade", "wartet auf das Gespräch", "wartet auf das Modell", "kühlt ab"):
            with self.subTest(trouble), patch.object(llama.heat, "degrees", lambda hot=trouble == "kühlt ab": 95.0 if hot else 60.0):
                work = await self.reading()
                if trouble == "kühlt ab":
                    async with asyncio.timeout(10):
                        while not self.model._hot:
                            await asyncio.sleep(0.005)
                elif trouble != "liest gerade":
                    self.model.hold(True)
                if trouble == "wartet auf das Modell":
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(asyncio.shield(work), 0.05)
                    self.server.crash()
                    await asyncio.sleep(0.02)
                await self.model.stop()
                with self.assertRaises(llama.Unloaded):
                    await asyncio.wait_for(work, 1)
                self.server.read.clear()
                await self.model.start()

    async def test_after_a_crash_writing_goes_on_with_the_same_model(self):
        self.server.answers = ["Fertig."]
        await self.model.start()
        work = await self.reading()
        self.server.crash()
        while not self.crashes:
            await asyncio.sleep(0.005)
        self.server.pause = 0
        await self.model.start()
        self.assertEqual(await asyncio.wait_for(work, 5), ("Fertig.", True))

    async def test_a_held_model_is_free_again_after_loading(self):
        """Der Nutzer sprach gerade, als er umschaltete. Beim naechsten Laden darf das keine Notiz mehr aufhalten."""
        await self.model.start()
        self.model.hold(True)
        await self.model.stop()
        await self.model.start()
        self.assertEqual((await asyncio.wait_for(self.model.write(self.TASK, 100), 1))[1], True)


class Warmth(unittest.TestCase):
    """Danach richtet sich, wann eine lange Schreibarbeit Pause macht."""

    def test_the_temperature_is_plausible(self):
        """Ein Rechner ohne diesen Fuehler meldet 0. Dann gibt es eben keine Pausen."""
        degrees = heat.degrees()
        self.assertTrue(degrees == 0 or 10 < degrees < 110, degrees)

    def test_without_a_sensor_it_is_zero(self):
        for name, broken in (("_SENSOR", "\\Thermal Zone Information(\\_TZ.FEHLT)\\Temperature"), ("_LIBRARY", "gibt-es-nicht")):
            heat.gauge.cache_clear()
            self.addCleanup(heat.gauge.cache_clear)
            with self.subTest(name), patch.object(heat, name, broken):
                self.assertEqual((heat.degrees(), heat.degrees()), (0, 0))


class Reading(unittest.IsolatedAsyncioTestCase):
    """Muse liest sechsmal so langsam wie Gemma. Die Oberflaeche zeigt deshalb, wie weit es ist."""

    TASK = [{"role": "system", "content": "Schreib."}, {"role": "user", "content": "Los."}]

    async def asyncSetUp(self):
        self.enterContext(patch.object(llama, "_CALM", 0.01))
        self.server, self.paces = FakeLlama(self), []
        self.muse = Llama(None, self.paces.append, self.server.profile())
        await self.muse.start()
        self.addAsyncCleanup(self.muse.stop)

    async def test_it_tells_how_far_it_is(self):
        text = {"role": "user", "content": "Wort " * 100}
        await self.muse.read([self.TASK[0], text], [{"type": "function"}])
        [request] = self.server.requests
        self.assertEqual((request["max_tokens"], request["tools"]), (0, [{"type": "function"}]))
        whole = len(self.server.slot)
        told = [(pace.state, pace.read, pace.written) for pace in self.paces]
        self.assertEqual(told, [*(("reading", read, 0) for read in [*range(0, whole, 64), whole]), ("done", whole, 0)])  # Von einer Ausgabe ist keine Rede.

    async def test_a_failed_reading_is_reported(self):
        """Anders als bei `warm`: Sonst hielte der Agent Muse fuer bereit."""
        self.server.trouble["Muse"] = httpx.Response(400, json={"error": {"message": "zu lang"}})
        with self.assertRaisesRegex(Refused, "zu lang"):
            await self.muse.read(self.TASK)

    async def test_notes_rest_while_it_reads(self):
        self.server.pause, self.server.answers = 0.01, ["Eins."]
        work = asyncio.create_task(self.muse.write([self.TASK[0], {"role": "user", "content": "Wort " * 190}], 100))
        while not self.server.read:
            await asyncio.sleep(0.005)
        await self.muse.read(self.TASK)  # Das Gespraech geht vor.
        self.assertEqual(await work, ("Eins.", True))
        self.assertEqual([request["id_slot"] for request in self.server.requests], [1, 0, 1])
        self.assertEqual(sum(self.server.read[::2]), len(self.server.slots[1]))  # Was schon gelesen war, liest es nicht noch einmal.


class Recalling(unittest.IsolatedAsyncioTestCase):
    """Was Muse einmal eingelesen hat, liegt auf der Platte. Nach dem naechsten Laden muss es das nicht noch einmal lesen."""

    SYSTEM = {"role": "system", "content": "Heute ist Mittwoch. " + "Sprich kurz und deutlich. " * 40}
    TOOLS = [{"type": "function", "function": {"name": f"suchen_{number}", "description": "Sucht etwas."}} for number in range(20)]
    TALK = [{"role": "user", "content": "Mein Geheimnis ist Himbeereis."}, {"role": "assistant", "content": "Verstanden."}, {"role": "user", "content": ""}]

    async def asyncSetUp(self):
        self.server = FakeLlama(self)
        self.whole = len(self.server.tokens({"messages": [self.SYSTEM], "tools": self.TOOLS, "add_generation_prompt": False}))

    async def loaded(self) -> Llama:
        """Frisch gestartet. Bis eben Eingelesenes ist damit vergessen."""
        model = Llama(profile=self.server.profile())
        await model.start()
        self.addAsyncCleanup(model.stop)
        self.server.read.clear()
        self.server.actions.clear()
        return model

    async def begun(self, system: dict | None = None, tools: list | None = None) -> int:
        """So viele Token liest es nach dem Laden, bis es den Anfang kennt."""
        model = await self.loaded()
        await model.begin(system or self.SYSTEM, tools or self.TOOLS)
        await model.stop()
        return sum(self.server.read)

    async def test_after_loading_again_nothing_is_read_twice(self):
        self.assertEqual([await self.begun(), await self.begun()], [self.whole, 1])  # Ein Token liest llama.cpp immer.
        model = await self.loaded()
        await model.begin(self.SYSTEM, self.TOOLS)
        await model.read([self.SYSTEM, *self.TALK], self.TOOLS)
        everything = len(self.server.tokens({"messages": [self.SYSTEM, *self.TALK], "tools": self.TOOLS}))
        self.assertEqual(self.server.read, [1, everything - self.whole])
        self.assertEqual(self.server.helped, self.server.slot)  # Auch der Helfer ist auf dem Stand.

    async def test_whatever_shapes_the_beginning_must_be_the_same(self):
        """Der Ersatz bemerkt geaenderte Dateien und Optionen nicht, genau wie llama.cpp. Darauf achten muss der Agent."""
        server, profile = self.server, FakeLlama.profile
        changed = {
            "Anweisungen": {"system": self.SYSTEM | {"content": self.SYSTEM["content"].replace("Mittwoch", "Donnerstag")}},
            "Werkzeuge": {"tools": self.TOOLS[:-1]},
            "Reihenfolge der Werkzeuge": {"tools": self.TOOLS[::-1]},
            "Vorlage": server.template, "Modell": server.model, "Helfer": server.helper, "llama.cpp": server.program,
        }  # fmt: skip
        await self.begun()
        for what, change in changed.items():
            with self.subTest(what):
                if isinstance(change, Path):
                    change.write_text("eine andere Fassung")
                await self.begun(**(change if isinstance(change, dict) else {}))
                self.assertNotIn("restore", server.actions)
        for what, change in {
            "Startoption": lambda muse: replace(muse, arguments=[*muse.arguments, "-ctk", "q8_0"]),
            "Denkstufe": lambda muse: replace(muse, extras=muse.extras | {"reasoning_effort": "medium"}),
        }.items():
            with self.subTest(what), patch.object(FakeLlama, "profile", lambda fake, change=change: change(profile(fake))):
                self.assertEqual(await self.begun(), self.whole)
        self.assertEqual(await self.begun(), 1)  # Ist alles gleich, gilt es.

    async def test_damaged_files_are_read_anew_and_replaced(self):
        for what, damage in {
            "halb": lambda raw: raw[: len(raw) // 3], "leer": lambda raw: b"", "Unfug": lambda raw: bytes(9000), "ohne Ende": lambda raw: raw[:-100],
        }.items():  # fmt: skip
            with self.subTest(what):
                await self.begun()
                [file] = self.server.kept()
                whole = file.read_bytes()
                file.write_bytes(damage(whole))
                with self.assertLogs("agent.llama", "WARNING"):
                    self.assertEqual(await self.begun(), self.whole)
                self.assertEqual(self.server.helped, self.server.slot)
                self.assertEqual([path.read_bytes() for path in self.server.kept()], [whole])
                self.assertEqual(await self.begun(), 1)

    async def test_trouble_with_the_disk_only_costs_time(self):
        refusal = httpx.Response(400, json={"error": {"message": "Unable to save slot"}})
        nothing = httpx.Response(200, json={"n_saved": 0, "n_written": 0})
        for what, action, trouble in (
            ("lehnt ab", "save", refusal), ("schreibt nichts", "save", nothing), ("braucht zu lange", "save", httpx.ReadTimeout("zu lange")),
            ("lehnt auch das Leeren ab", "erase", refusal), ("bricht ab", "restore", httpx.ReadError("weg")), ("antwortet Unfug", "restore", httpx.Response(200, text="?")),
        ):  # fmt: skip
            with self.subTest(what):
                if action != "save":
                    await self.begun()
                    file = self.server.kept()[0]
                    file.write_bytes(file.read_bytes()[:-100])
                self.server.trouble = {action: trouble}
                with self.assertLogs("agent.llama", "WARNING"):
                    await self.begun()
                self.assertEqual(len(self.server.slot), self.whole)
                self.server.trouble = {}
                await self.begun()
                self.assertEqual(await self.begun(), 1)
                for path in self.server.kept():
                    path.unlink()

    async def test_half_written_files_do_not_stay(self):
        """Ist die Platte voll, belegte so ein Rest den letzten freien Platz, und Nova koennte auch keine Notizen mehr speichern."""
        self.server.trouble = {"save": httpx.Response(500, json={"error": {"message": "disk full"}})}
        model = await self.loaded()
        (self.server.shelf / llama._DRAFT).write_bytes(bytes(100))  # So viel ging noch hinein.
        with self.assertLogs("agent.llama", "WARNING"):
            await model.begin(self.SYSTEM, self.TOOLS)
        self.assertEqual(self.server.kept(), [])
        (self.server.shelf / llama._DRAFT).write_bytes(bytes(100))  # Der Laptop ging mitten im Schreiben aus.
        await self.loaded()
        self.assertEqual(self.server.kept(), [])

    async def test_an_interruption_never_leaves_a_state_without_the_helper(self):
        """Ohne den Helfer schreibt Muse nur halb so schnell. Laege so ein Stand auf der Platte, bliebe es dabei."""
        await self.begun()
        [file] = self.server.kept()
        file.write_bytes(file.read_bytes()[:-100])
        model = await self.loaded()
        self.server.stuck = "erase"
        with self.assertLogs("agent.llama", "WARNING"):
            reading = asyncio.create_task(model.begin(self.SYSTEM, self.TOOLS))
            await asyncio.sleep(0.05)
            reading.cancel()
            await asyncio.wait([reading])
            self.server.stuck = ""
            await model.begin(self.SYSTEM, self.TOOLS)
        self.assertEqual(await self.begun(), 1)
        self.assertEqual(self.server.helped, self.server.slot)

    async def test_without_a_folder_it_starts_and_reads_as_before(self):
        self.server.shelf.write_text("Hier liegt schon eine Datei.")
        with self.assertLogs("agent.llama", "WARNING"):
            model = await self.loaded()
        await model.begin(self.SYSTEM, self.TOOLS)
        await model.read([self.SYSTEM, *self.TALK], self.TOOLS)
        self.assertNotIn("--slot-save-path", self.server.commands[-1])
        self.assertEqual((len(self.server.read), self.server.actions), (1, []))

    async def test_a_file_that_cannot_be_put_in_place_does_no_harm(self):
        with patch.object(llama.os, "replace", side_effect=PermissionError("Zugriff verweigert")), self.assertLogs("agent.llama", "WARNING"):
            self.assertEqual(await self.begun(), self.whole)
        self.assertEqual([await self.begun(), await self.begun()], [self.whole, 1])

    async def test_old_beginnings_are_cleared_away(self):
        """Jede Datei ist rund 200 MB gross. Drei bleiben: fuers Reden, fuer MCP und fuer MCP mit einem Server, der erst spaeter dazukommt."""
        days = [{"role": "system", "content": f"Heute ist der {day}. Dezember."} for day in range(1, 5)]
        for day in days[:3]:
            await self.begun(day)
        self.assertEqual(await self.begun(days[0]), 1)  # Zuletzt benutzt ist damit wieder der erste.
        await self.begun(days[3])
        self.assertEqual(len(self.server.kept()), 3)
        self.assertEqual(await self.begun(days[0]), 1)
        self.assertGreater(await self.begun(days[1]), 1)
        self.assertEqual(len(self.server.kept()), 3)

    async def test_nothing_of_the_conversation_is_kept(self):
        """„Verlauf löschen“ muss sich deshalb nicht um diese Dateien kuemmern."""
        model = await self.loaded()
        for system in (self.SYSTEM, self.SYSTEM | {"content": "Heute ist Donnerstag."}, self.SYSTEM):
            await model.begin(system, self.TOOLS)
            await model.read([system, *self.TALK], self.TOOLS)
        self.assertIn("Himbeereis", self.server.slot)
        self.assertEqual(len(self.server.kept()), 2)
        self.assertNotIn(b"Himbeereis", b"".join(path.read_bytes() for path in self.server.kept()))

    async def test_writing_beside_it_costs_the_conversation_nothing(self):
        """Dafuer hat Muse einen zweiten Platz. Auf demselben muesste es danach alles noch einmal lesen."""
        model = await self.loaded()
        await model.begin(self.SYSTEM, self.TOOLS)
        await model.read([self.SYSTEM, *self.TALK], self.TOOLS)
        with patch.object(llama, "_CALM", 0):
            await model.write([{"role": "system", "content": "Schreib."}, {"role": "user", "content": "Los."}], 50)
        await model.read([self.SYSTEM, *self.TALK], self.TOOLS)
        self.assertEqual(self.server.read[-1], 1)
        self.assertEqual([request["id_slot"] for request in self.server.requests], [0, 0, 1, 0])

    async def test_what_it_already_knows_is_left_alone(self):
        """Es wird nach jeder Antwort gefragt. Laese es den Anfang jedes Mal fuer sich, waere danach das Gespraech vergessen."""
        model = await self.loaded()
        await model.begin(self.SYSTEM, self.TOOLS)
        await model.read([self.SYSTEM, *self.TALK], self.TOOLS)
        asked = len(self.server.requests), list(self.server.actions)
        await model.begin(self.SYSTEM, self.TOOLS)
        self.assertEqual((len(self.server.requests), self.server.actions), asked)

    async def test_after_an_interruption_it_goes_on_where_it_stopped(self):
        model = await self.loaded()
        self.server.pause = 0.02
        reading = asyncio.create_task(model.begin(self.SYSTEM, self.TOOLS))
        await asyncio.sleep(0.1)
        reading.cancel()
        await asyncio.wait([reading])
        self.assertEqual(self.server.kept(), [])  # Halb Gelesenes gilt nicht.
        self.server.pause = 0
        await model.begin(self.SYSTEM, self.TOOLS)
        first, rest = self.server.read
        self.assertGreater(first, 0)
        self.assertEqual(first + rest, self.whole)
        self.assertEqual(await self.begun(), 1)

    async def test_what_cannot_be_read_is_reported(self):
        """Hier hilft keine Platte. Der Agent muss es wissen, sonst hielte er Muse fuer bereit."""
        model = await self.loaded()
        await model.stop()
        with self.assertRaisesRegex(ModelError, "läuft nicht"):
            await model.begin(self.SYSTEM, self.TOOLS)


class Echo(unittest.TestCase):
    def heard(self, sound: np.ndarray) -> np.ndarray:
        """Eine halbe Sekunde aus der Mitte, leise und verrauscht, mit 16 kHz."""
        piece = sound[60000:84000:3] * 0.05
        return (piece + np.random.default_rng(9).normal(0, 0.0005, len(piece))).astype(np.float32)

    def test_own_voice_is_recognised(self):
        played = babble(1)
        self.assertGreater(echo.similarity(self.heard(played), 16000, played[30000:100000], 48000), echo.SAME)

    def test_another_voice_is_not(self):
        played, user = babble(1), babble(2)
        self.assertLess(echo.similarity(self.heard(user), 16000, played[30000:100000], 48000), 0.6)
        self.assertLess(echo.similarity(self.heard(user * 2 + played), 16000, played[30000:100000], 48000), echo.SAME)

    def test_nothing_played(self):
        self.assertEqual(echo.similarity(self.heard(babble(1)), 16000, np.zeros(0, np.float32), 48000), 0.0)
        self.assertLess(echo.similarity(self.heard(babble(1)), 16000, np.zeros(60000, np.float32), 48000), 0.1)


class Cards(unittest.TestCase):
    def test_tools_stand_before_the_answer_that_uses_them(self):
        """Sonst rutscht die Antwort bei 30 Schritten weit nach oben, waehrend sie noch entsteht."""
        lines = Transcript()
        card = {"type": "tool", "server": "Kalender", "title": "Suchen", "args": {}, "state": "running", "text": ""}
        lines.apply({"type": "user_final", "turn": 1, "text": "Such das.", "frame": None, "typed": False})
        lines.apply(card | {"id": "t0"})
        lines.apply({"type": "agent_begin", "turn": 1, "id": 7})
        for number in ("t1", "t2"):
            lines.apply(card | {"id": number})
        lines.apply({"type": "agent_text", "id": 7, "text": "Gefunden."})
        lines.apply({"type": "agent_end", "id": 7, "text": "Gefunden.", "cut": False})
        lines.apply(card | {"id": "t1", "state": "done"})  # Schon da: bleibt, wo es steht.
        lines.apply(card | {"id": "t3"})
        self.assertEqual([(item["kind"], item.get("id")) for item in lines.items], [("user", None), ("tool", "t0"), ("tool", "t1"), ("tool", "t2"), ("agent", 7), ("tool", "t3")])


class Notes(unittest.TestCase):
    def test_follows_the_conversation(self):
        notes = Transcript()
        for message in (
            {"type": "user_final", "turn": 1, "text": "Hallo", "frame": None, "typed": False},
            {"type": "agent_begin", "turn": 1, "id": 1},
            {"type": "agent_text", "id": 1, "text": "Hallo, wie geht es dir?"},
            {"type": "agent_end", "id": 1, "text": "Hallo, wie", "cut": True},
            {"type": "agent_begin", "turn": 2, "id": 2},
            {"type": "agent_end", "id": 2, "text": "", "cut": True},
            {"type": "user_final", "turn": 1, "text": "Hallo du", "frame": None, "typed": False},
            {"type": "tool", "id": "t1", "state": "running", "text": ""},
            {"type": "tool", "id": "t1", "state": "done", "text": "42"},
        ):
            notes.apply(message)
        self.assertEqual([item["kind"] for item in notes.items], ["user", "agent", "tool"])
        self.assertEqual([item["text"] for item in notes.items], ["Hallo du", "Hallo, wie", "42"])


class Seeing(unittest.TestCase):
    def picture(self, change=lambda draw: None, noise=3):
        """Ein unscharfes Zimmer mit Bildrauschen"""
        rough = Image.fromarray(np.random.default_rng(1).integers(40, 200, (6, 8, 3), np.uint8))
        room = rough.resize((640, 360), Image.Resampling.BICUBIC)
        change(ImageDraw.Draw(room))
        pixels = np.asarray(room) + np.random.default_rng(noise).normal(0, noise, (360, 640, 3))
        file = io.BytesIO()
        Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8)).save(file, "JPEG", quality=85)
        camera = Camera()
        camera.add(1, file.getvalue())
        return camera.newest

    def test_only_real_changes_count(self):
        before = self.picture()
        self.assertFalse(self.picture(noise=6).differs(before))
        self.assertTrue(self.picture(lambda draw: draw.rectangle((400, 150, 480, 260), fill="white")).differs(before))

    def test_broken_pictures_are_skipped(self):
        camera = Camera()
        camera.add(1, b"kein Bild")
        self.assertIsNone(camera.newest)
        self.assertIsNone(camera.album.find(1))

    def test_pictures_stay_as_long_as_the_chat_shows_them(self):
        album = Album()
        for number in range(1, 101):
            album.add(number, b"%d" % number)
            if number in (5, 50):
                album.keep(number)  # Gehoert zu einem Satz im Verlauf
        self.assertEqual([number for number in range(1, 101) if album.find(number)], [5, 50, *range(61, 101)])
        self.assertEqual(album.find(5), b"5")
        album.keep(3)  # Das gibt es nicht mehr.
        for number in range(101, 1001):
            album.add(number, b"-")
            album.keep(number)
        self.assertEqual(sum(album.find(number) is not None for number in range(1, 1001)), 400)  # Mehr zeigt der Verlauf nicht.
        album.clear()
        self.assertIsNone(album.find(1000))

    def test_what_it_sees_now_ends_before_what_the_chat_shows(self):
        camera = Camera()
        file = io.BytesIO()
        Image.new("RGB", (64, 48), "teal").save(file, "JPEG")
        camera.add(7, file.getvalue())
        camera.clear()
        self.assertEqual((camera.newest, camera.album.find(7)), (None, file.getvalue()))


class FakeServer:
    """Verbindung und Hub in einem, mit einem einzigen Werkzeug"""

    built_in, browser = (), None
    validate = staticmethod(validate)

    def __init__(self, work, policy="auto", read_only=True):
        schema = {"type": "object", "properties": {"ort": {"type": "string"}}, "required": ["ort"]}
        self.tool = ToolInfo("Wetter", "holen", "wetter", "Wetter holen", "", schema, read_only, False)
        self.on_question = None
        self.calls = 0
        self._work, self._policy = work, policy

    def find(self, name):
        return (self, self.tool) if name == "wetter" else None

    def policy(self, _tool):
        return self._policy

    async def call(self, _tool, arguments, _progress):
        self.calls += 1
        return ToolResult(await self._work(self, arguments))


async def quickly(_server, arguments):
    return f"Sonne in {arguments['ort']}"


async def slowly(_server, arguments):
    await asyncio.sleep(0.1)
    return f"Regen in {arguments['ort']}"


async def asking(server, _arguments):
    answers = await server.on_question(Question("f1", "Wetter", "Welcher Tag?"))
    return f"Antwort {answers}"


class Tools(unittest.IsolatedAsyncioTestCase):
    def desk(self, work, **more):
        self.server, self.sent, self.news = FakeServer(work, **more), [], []
        return tools.ToolDesk(self.server, self.sent.append, self.news.append)

    def states(self):
        return [message["state"] for message in self.sent if message["type"] == "tool"]

    CALL = ToolCall("1", "wetter", '{"ort": "Kiel"}')

    async def test_quick_result(self):
        self.assertEqual(await self.desk(quickly).run(self.CALL), ("Sonne in Kiel", None))
        self.assertEqual(self.states(), ["running", "done"])

    async def test_wrong_calls_run_nothing(self):
        desk = self.desk(quickly)
        for name, arguments in (("wind", "{}"), ("wetter", "{"), ("wetter", "[]"), ("wetter", "{}")):
            text, pending = await desk.run(ToolCall("1", name, arguments))
            self.assertTrue(text)
            self.assertIsNone(pending)
        self.assertEqual(self.server.calls, 0)

    async def test_asks_before_running(self):
        desk = self.desk(quickly, policy="ask")
        text, pending = await desk.run(self.CALL)
        self.assertEqual((text, self.server.calls), (prompts.ASK_FIRST, 0))
        self.assertIs(desk.take_pending(True), pending)
        self.assertEqual(await desk.approved(pending), "Sonne in Kiel")
        self.assertEqual(json.loads(pending.call().arguments), {"ort": "Kiel"})

    async def test_long_work_moves_to_the_background(self):
        desk = self.desk(slowly)
        with patch.object(tools, "PATIENCE", 0.02):
            self.assertEqual((await desk.run(self.CALL))[0], prompts.RUNNING_ON)
        await asyncio.sleep(0.15)
        self.assertEqual(self.states(), ["running", "background", "done"])
        self.assertIn("Regen in Kiel", self.news[0])

    async def test_server_may_ask_the_user(self):
        desk = self.desk(asking)
        self.assertEqual((await desk.run(self.CALL))[0], prompts.form_open("Wetter"))
        desk.answer("f1", {"tag": "morgen"})
        await asyncio.sleep(0.02)
        self.assertIn("morgen", self.news[0])
        self.assertEqual([message["type"] for message in self.sent if message["type"].startswith("form")], ["form", "form_end"])

    async def test_a_form_that_is_gone_is_not_announced(self):
        """War das Handy so lange weg, steht die Bitte noch an. Sie kaeme sonst, wenn es nichts mehr auszufuellen gibt."""
        self.server, news = FakeServer(asking), []
        tools.ToolDesk(self.server, lambda _: None, news.append, news.remove)
        with patch.object(tools, "FORM_SECONDS", 0.05):
            answer = asyncio.create_task(self.server.on_question(Question("f1", "Wetter", "Welcher Tag?")))
            await asyncio.sleep(0.02)
            self.assertEqual(news, [prompts.form_open("Wetter")])
            self.assertIsNone(await answer)
        self.assertEqual(news, [])

    async def test_user_cancels(self):
        desk = self.desk(slowly)
        run = asyncio.create_task(desk.run(self.CALL))
        await asyncio.sleep(0.02)
        desk.cancel("t1")
        self.assertEqual((await run)[0], prompts.CANCELLED)
        self.assertEqual(self.states(), ["running", "cancelled"])

    async def test_talking_on_stops_reading_but_not_writing(self):
        for read_only, states, news in ((True, ["running", "background", "cancelled"], 0), (False, ["running", "background", "done"], 1)):
            desk = self.desk(slowly, read_only=read_only)
            run = asyncio.create_task(desk.run(self.CALL))
            await asyncio.sleep(0.02)
            run.cancel()
            await asyncio.sleep(0.15)
            self.assertEqual((self.states(), len(self.news)), (states, news))


class Access(Apart):
    """Fremde Seiten kommen nicht an den Agenten."""

    HOME = "http://127.0.0.1:8420"

    def client(self, **headers):
        return TestClient(create_app(preload=False), base_url=self.HOME, headers=headers, follow_redirects=False)

    def test_own_page(self):
        client = self.client()
        self.assertEqual(client.get("/api/mcp").status_code, 403)
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.get("/api/mcp").status_code, 200)
        self.assertEqual(client.post("/api/mcp/parse", json={"text": "https://a.de/mcp"}).status_code, 403)
        own = {"Origin": self.HOME}
        self.assertEqual(client.post("/api/mcp/parse", json={"text": "https://a.de/mcp"}, headers=own).status_code, 200)
        self.assertEqual(client.post("/api/mcp/parse", json={"text": "{"}, headers=own).status_code, 400)
        self.assertEqual(client.post("/api/unlock", json={"secret": "x"}, headers=own).status_code, 405)  # Am PC gibt es nichts freizuschalten.

    def test_foreign_page(self):
        client = self.client()
        client.get("/")
        self.assertEqual(client.get("/api/mcp", headers={"Origin": "https://evil.example"}).status_code, 403)
        self.assertEqual(client.get("/", headers={"Host": "evil.example:8420"}).status_code, 403)
        self.assertEqual(client.get("/", headers={"Host": "localhost:8420"}).status_code, 307)

    def test_other_programs_are_left_alone(self):
        with socket.create_server(("127.0.0.1", 0)) as other:
            self.assertIsNone(_find(other.getsockname()[1]))
        self.assertIsNone(_find(1))

    def test_page_knows_when_the_agent_is_outdated(self):
        page = Client(PC, "Laptop", PC, "full")
        with patch.object(server, "build", return_value="neu"):
            self.assertTrue(server.Agent()._hello(page)["stale"])
        self.assertFalse(server.Agent()._hello(page)["stale"])

    def test_only_a_page_learns_the_version(self):
        """Der Kern der App liest sie nicht, und sein Beispiel in `schnittstelle/` bleibt, wie es ist."""
        agent = server.Agent()
        self.assertEqual(agent._hello(Client(PC, "Laptop", PC, "full"))["release"], __version__)
        self.assertEqual(agent._hello(Client("a1", "Fold7", "app", "view"))["release"], __version__)
        self.assertNotIn("release", agent._hello(Client("a1", "Fold7", "app", "core")))

    def test_notebook(self):
        topic, _ = Notebook(self.notes).open("Umbau")
        topic.change([Edit(None, "Holz kostet 600 Euro.")])
        document = topic.store("Größe & Kosten", "excel", "| Posten | Euro |\n|---|---|\n| Holz | 600 |\n| Summe | =SUMME |\n")
        client, own = self.client(), {"Origin": self.HOME}
        page, file = f"/api/notebook/{topic.id}", f"/api/files/{document.id}"
        self.assertEqual((client.get(page).status_code, client.get(file).status_code), (403, 403))
        client.get("/")
        shown = client.get(page).json()
        self.assertEqual((shown["title"], [point["text"] for point in shown["points"]], shown["text"]), ("Umbau", ["Holz kostet 600 Euro."], "## Kernpunkte\n\n- Holz kostet 600 Euro."))
        for kind in papers.FORMATS:
            answer = client.get(file, params={"format": kind})
            self.assertEqual((answer.status_code, answer.headers["content-type"].partition(";")[0]), (200, papers.FORMATS[kind].mime.partition(";")[0]))
            self.assertIn("attachment", answer.headers["content-disposition"])
            self.assertGreater(len(answer.content), 20)
        self.assertEqual([client.get(address).status_code for address in ("/api/notebook/x", "/api/files/x?format=word", f"{file}?format=exe", file)], [400] * 4)
        changed = {"title": "Werkstatt", "text": shown["text"].replace("600", "700"), "before": shown["text"]}
        self.assertEqual(client.put(page, json=changed).status_code, 403)
        self.assertEqual(client.put(page, json=changed, headers=own).json()["points"][0]["text"], "Holz kostet 700 Euro.")
        self.assertTrue((self.notes / "Werkstatt" / "Notizen.md").exists())
        self.assertEqual(client.delete(page).status_code, 403)
        self.assertEqual(client.delete(file, headers=own).json()["topics"][0]["files"], [])
        self.assertEqual(client.delete(page, headers=own).json()["topics"], [])

    def test_quit(self):
        client = TestClient(create_app(preload=False, on_quit=lambda: None), base_url=self.HOME)
        self.assertEqual(client.post("/api/quit", headers={"Origin": self.HOME}).status_code, 403)
        client.get("/")
        self.assertEqual(client.post("/api/quit").status_code, 403)
        self.assertEqual(client.post("/api/quit", headers={"Origin": self.HOME}).status_code, 200)


class Screens(unittest.TestCase):
    def picture(self, size=(1920, 1080), change=lambda draw: None):
        image = Image.new("RGB", size, "white")
        draw = ImageDraw.Draw(image)
        for y in range(20, size[1] - 20, 40):
            draw.text((30, y), "Hier steht eine Zeile Text " * 12, fill="black")
        change(draw)
        file, camera = io.BytesIO(), Camera()
        image.save(file, "JPEG", quality=92)
        camera.add(1, file.getvalue(), "screen")
        return camera.newest

    def test_only_changed_parts_are_read_again(self):
        before = self.picture((1280, 720))
        after = self.picture((1280, 720), lambda draw: draw.rectangle((900, 300, 1200, 400), fill="red"))
        self.assertEqual([part.label for part in before.parts], ["links", "rechts"])
        self.assertTrue(after.differs(before))
        merged = after.after(before)
        self.assertIs(merged.parts[0], before.parts[0])
        self.assertEqual([part.label for part in merged.parts], ["links", "rechts"])
        self.assertEqual([part.label for part in self.picture((1280, 720)).after(after).parts], ["links", "rechts"])

    def test_a_pointer_is_not_a_change(self):
        before = self.picture()
        self.assertFalse(self.picture(change=lambda draw: draw.polygon([(700, 505), (700, 522), (711, 516)], fill="black")).differs(before, calm=False))

    def test_small_changes_count(self):
        """Eine andere Ziffer oder Farbe muss auffallen, die blinkende Schreibmarke nicht."""

        def shows(text, font, colour="red", caret=False):
            def change(draw):
                draw.rectangle((100, 100, 900, 400), fill="white")
                draw.text((120, 200), text, font=font, fill="black")
                draw.rectangle((600, 150, 640, 190), fill=colour)
                if caret:
                    draw.line((400, 200, 400, 218), fill="black")

            return self.picture((1280, 720), change)

        for size in (12, 16, 24):
            font = ImageFont.truetype("C:/Windows/Fonts/segoeui.ttf", size)
            for old, new in (("12:41", "12:42"), ("120 Euro", "150 Euro"), ("an", "aus"), ("Summe 1.234,00", "Summe 9.876,00")):
                self.assertTrue(shows(new, font).differs(shows(old, font)), (size, new))
            self.assertTrue(shows("an", font, "#008000").differs(shows("an", font, "#ff0000")))
            self.assertFalse(shows("an", font, caret=True).differs(shows("an", font)))
            self.assertFalse(shows("an", font).differs(shows("an", font)))

    def test_parts_stay_small(self):
        for size in ((400, 300), (1280, 720), (2560, 720), (720, 1500), (1900, 970), (8000, 60)):
            for part in self.picture(size).parts:
                with Image.open(io.BytesIO(part.jpeg)) as tile:
                    self.assertLess(tile.width * tile.height, 700_000, size)


class Folders(unittest.TestCase):
    """Ein Testlauf mit eigenen Ordnern laesst die Daten des Nutzers in Ruhe."""

    # Startet das ganze Programm, nur ohne Sprachmodelle. `echt` steht fuer den Ordner des Nutzers: Selbst wenn der Schalter versagt, bleibt der wahre heil.
    START = """
import runpy, sys
from pathlib import Path
import agent.paths as paths
home = Path(sys.argv[1])
for name in ("CONFIG", "LOGS", "MODELS", "RUNTIME", "BEGINNINGS"):
    folder = home / ("echt" if name == "CONFIG" else name.lower())
    folder.mkdir()
    setattr(paths, name, folder)
sys.argv = ["agent", "--no-browser", *sys.argv[2:]]
runpy.run_module("agent", run_name="__main__", alter_sys=True)
"""

    def test_a_test_run_leaves_the_real_config_alone(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        with socket.create_server(("127.0.0.1", 0)) as probe:
            port = probe.getsockname()[1]
        options = ("--port", str(port), "--handy-adresse", "127.0.0.1", "--notizen", str(home / "notizen"), "--config", str(home / "neu" / "eigen"))
        process = subprocess.Popen([sys.executable, "-X", "utf8", "-c", self.START, str(home), *options], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        address = f"http://127.0.0.1:{port}"
        with httpx.Client(base_url=address, headers={"Origin": address}, timeout=20) as client:
            for _ in range(240):
                with contextlib.suppress(httpx.TransportError):
                    client.get("/")
                    break
                self.assertIsNone(process.poll(), "Das Programm ist gleich wieder ausgegangen.")
                time.sleep(0.25)
            entry = {"name": "probe", "transport": "stdio", "command": "gibt-es-nicht", "enabled": False}
            self.assertEqual(client.post("/api/mcp", json={"server": entry}).status_code, 200)
            self.assertEqual(client.post("/api/phones", json={"on": True}).status_code, 200)
            cookie = "; ".join(f"{name}={value}" for name, value in client.cookies.items())
            with connect(f"ws://127.0.0.1:{port}/ws?page=probe", origin=address, additional_headers={"Cookie": cookie}, proxy=None) as page:
                self.assertEqual(json.loads(page.recv(20))["type"], "hello")
                page.send(json.dumps({"type": "settings", "values": {"name": "Testlauf"}}))
                while json.loads(page.recv(20))["type"] != "settings":
                    pass
            self.assertEqual(client.post("/api/quit").status_code, 200)
        process.wait(30)
        self.assertEqual([file.name for file in (home / "echt").iterdir()], [])
        self.assertLessEqual({"settings.json", "mcp.json", "secrets.json", "handy.json"}, {file.name for file in (home / "neu" / "eigen").iterdir()})


class Phone(Apart, unittest.IsolatedAsyncioTestCase):
    """Aus dem Netzwerk kommt nur ein gekoppeltes Geraet herein, und auch das darf nicht alles."""

    HOME = "https://192.168.1.20:8443"

    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

        def remember(*values, **more):
            self.phones = phone.Phones(*values, **more, folder=self.folder)
            self.phones.address = "192.168.1.20"
            return self.phones

        def begin(*values):
            self.agent = agent(*values)
            return self.agent

        captured, agent = [], server.Agent
        with (
            patch("agent.server.Phones", remember), patch("agent.server.Agent", begin),
            patch("agent.server.Starlette", lambda **more: captured.append(Starlette(**more)) or captured[-1]),
        ):  # fmt: skip
            create_app(preload=False)
        self.outside = captured[0]

    def client(self, **headers):
        return TestClient(self.outside, base_url=self.HOME, headers={"Origin": self.HOME} | headers, follow_redirects=False)

    def pair(self, client, code=None):
        return client.post("/api/pair", json={"code": code or self.phones.new_code()["code"], "name": "Handy"})

    async def test_strangers_only_see_the_pairing_page(self):
        client = self.client()
        self.assertIn("pairing", client.get("/").text)
        for path in ("/js/main.js", "/ws", "/api/mcp", "/api/unlock", "/index.html/../js/main.js"):
            self.assertEqual(client.get(path).status_code, 403, path)
        with self.assertRaises(WebSocketDisconnect), client.websocket_connect("/ws"):
            pass
        self.assertEqual(self.client(Host="evil.example").get("/").status_code, 403)
        self.assertEqual(self.client(Origin="https://evil.example").get("/").status_code, 403)

    async def test_paired_phones_see_the_pictures_in_the_chat(self):
        client = self.client()
        self.assertEqual(client.get("/api/pictures/7").status_code, 403)
        self.pair(client)
        self.assertEqual(client.get("/api/pictures/7").status_code, 404)
        self.agent.dialog._camera.album.add(7, b"\xff\xd8bild")
        answer = client.get("/api/pictures/7")
        self.assertEqual((answer.status_code, answer.headers["content-type"], answer.content), (200, "image/jpeg", b"\xff\xd8bild"))
        self.assertIn("no-store", answer.headers["cache-control"])  # Sonst legt Chrome es auf die Festplatte, und „Verlauf löschen“ erreicht es dort nicht.
        self.assertEqual(client.get("/api/pictures/x").status_code, 404)

    async def test_paired_phones_choose_what_nova_sees(self):
        """Die Auswahl fuer PC Vision steht am PC und an jedem gekoppelten Geraet. Hier sind die Fenster erfunden."""
        Desk(self, EDITOR, replace(EDITOR, handle=8, title="Rechnung"), replace(EDITOR, handle=9, visible=False))
        client = self.client()
        for path in ("/api/screen", "/api/screen/window:7/preview"):
            self.assertEqual(client.get(path).status_code, 403, path)
        self.pair(client)
        self.agent.dialog.settings = Settings(screen_source="window:8")
        sources = client.get("/api/screen").json()["sources"]
        self.assertEqual([source["id"] for source in sources], ["window:8", "monitor:1", "window:7"])
        self.assertEqual(sources[0], {"id": "window:8", "kind": "window", "title": "Rechnung", "program": "Programm 4711", "minimized": False})
        answer = client.get("/api/screen/window%3A7/preview")
        self.assertEqual((answer.status_code, answer.headers["content-type"], answer.headers["cache-control"]), (200, "image/jpeg", "no-store, no-cache"))
        self.assertEqual(Image.open(io.BytesIO(answer.content)).size, (320, 240))
        for source in ("window:9", "window:12", "monitor:7", "x"):  # Was nicht zur Auswahl steht, bleibt verborgen.
            self.assertEqual(client.get(f"/api/screen/{source}/preview").status_code, 404, source)

    async def test_paired_phones_enter_feeds(self):
        """Ohne Fingerabdruck, auch im Browser: Eine Feed-Adresse startet kein Programm. Wer nicht gekoppelt ist, kommt trotzdem nicht heran."""
        client = self.client()
        for method, path in (("GET", "/api/feeds"), ("POST", "/api/feeds"), ("DELETE", "/api/feeds/1")):
            self.assertEqual(client.request(method, path).status_code, 403, path)
        self.pair(client)

        async def fetch(url: str) -> web.Page:
            return web.Page(url, 200, "text/xml", {}, b"<rss><channel><title>Blatt</title><item><title>Neues</title></item></channel></rss>")

        with patch.object(web, "fetch", fetch):
            answer = client.post("/api/feeds", json={"address": "blatt.test/rss"})
            self.assertEqual((answer.status_code, [(feed["title"], feed["url"]) for feed in answer.json()["feeds"]]), (200, [("Blatt", "https://blatt.test/rss")]))
            again = client.post("/api/feeds", json={"address": "blatt.test/rss"})
            self.assertEqual((again.status_code, again.json()), (400, {"error": "Dieser Feed ist schon eingetragen."}))
            self.assertEqual(client.post("/api/feeds", json=["x"]).status_code, 400)
        self.assertEqual(self.client(Origin="https://evil.example").post("/api/feeds", json={"address": "blatt.test/rss"}, cookies=dict(client.cookies)).status_code, 403)
        [feed] = client.get("/api/feeds").json()["feeds"]
        self.assertEqual((client.delete(f"/api/feeds/{feed['id']}").json(), client.delete(f"/api/feeds/{feed['id']}").status_code), ({"feeds": []}, 400))

    async def test_paired_phones_cannot_administrate(self):
        client = self.client()
        answer = self.pair(client)
        self.assertEqual(answer.status_code, 200)
        for flag in ("HttpOnly", "Secure", "SameSite=lax"):  # Mit „strict“ kaeme das Cookie nicht mit, wenn eine andere App die Adresse oeffnet.
            self.assertIn(flag, answer.headers["set-cookie"])
        self.assertIn("main.js", client.get("/").text)
        for method, path in (("POST", "/api/quit"), ("POST", "/api/phones"), ("POST", "/api/phones/code")):
            self.assertIn(client.request(method, path).status_code, (404, 405), path)
        self.assertNotIn(client.cookies["agent_device"], (self.folder / "handy.json").read_text())
        self.phones.remove(self.phones.describe()["devices"][0]["id"])
        self.assertIn("pairing", client.get("/").text)

    async def test_codes_work_once_and_not_forever(self):
        client = self.client()
        self.assertEqual(self.pair(client, "000000").status_code, 400)
        code = self.phones.new_code()["code"]
        self.assertEqual(self.pair(client, code).status_code, 200)
        self.assertEqual(self.pair(client, code).status_code, 400)
        code = self.phones.new_code()["code"]
        for _ in range(5):
            self.assertEqual(self.pair(client, "x").status_code, 400)
        self.assertEqual(self.pair(client, code).status_code, 400)
        code = self.phones.new_code()["code"]
        self.phones._code_until = 0
        self.assertEqual(self.pair(client, code).status_code, 400)

    # Der PC hat einen einzigen Schluessel. An dessen Fingerabdruck erkennt ihn die App, egal unter welcher Adresse.

    @staticmethod
    def pin(shown):
        """So rechnet es die App aus dem Zertifikat aus, das ihr der PC zeigt."""
        key = x509.load_pem_x509_certificate(shown.read_bytes() if isinstance(shown, Path) else shown.encode()).public_key()
        raw = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        return base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")

    def older(self, address, folder):
        """Ein Zertifikat wie frueher: Damals hatte jede Adresse ihren eigenen Schluessel, und der stand nur in dieser Datei."""
        with tempfile.TemporaryDirectory() as elsewhere:
            return Path(shutil.copy(phone.certificate(address, Path(elsewhere)), folder))

    async def test_the_key_stays_when_the_address_changes(self):
        files = [phone.certificate(address, self.folder) for address in ("192.168.1.20", "10.8.0.2")]
        self.assertNotEqual(*(file.read_bytes() for file in files))
        self.assertEqual({self.pin(file) for file in files}, {phone.fingerprint(self.folder)})

    async def test_a_valid_certificate_is_not_replaced(self):
        file = self.older("192.168.1.20", self.folder)
        before, pin = file.read_bytes(), self.pin(file)
        self.assertEqual(phone.certificate("192.168.1.20", self.folder), file)
        self.assertEqual(file.read_bytes(), before)
        self.assertEqual((phone.fingerprint(self.folder), self.pin(phone.certificate("10.8.0.2", self.folder))), (pin, pin))

    async def test_a_certificate_with_another_key_is_renewed(self):
        self.older("10.8.0.2", self.folder)
        own = self.older("192.168.1.20", self.folder)
        pin = self.pin(own)
        phone.certificate("192.168.1.20", self.folder)  # Die Adresse von heute entscheidet, welcher Schluessel bleibt.
        self.assertEqual(self.pin(phone.certificate("10.8.0.2", self.folder)), pin)

    async def test_a_new_certificate_keeps_the_key(self):
        with patch.object(phone, "_CERTIFICATE_DAYS", 20):  # Laeuft so bald ab, dass gleich ein neues faellig ist.
            old = phone.certificate("192.168.1.20", self.folder).read_bytes()
        pin = phone.fingerprint(self.folder)
        file = phone.certificate("192.168.1.20", self.folder)
        self.assertNotEqual(file.read_bytes(), old)
        self.assertEqual(self.pin(file), pin)

    async def test_the_link_carries_code_and_fingerprint(self):
        offer = self.phones.new_code()
        self.assertRegex(offer["link"], r"^https://[\d.]+:\d+/#v=2&c=\d{6}&k=[\w-]{43}&n=")
        found = dict(part.split("=", 1) for part in offer["link"].partition("#")[2].split("&"))
        self.assertEqual((found["c"], found["k"], found["n"]), (offer["code"], phone.fingerprint(self.folder), socket.gethostname()))

    # Ein Geraet steht nur einmal in der Liste, auch wenn es neu gekoppelt wird.

    def pair_app(self, name="Fold7", install="a" * 64):
        return self.phones.pair(self.phones.new_code()["code"], name, kind="app", install=install)

    def listed(self):
        return [(device["name"], device["kind"]) for device in self.phones.describe()["devices"]]

    async def test_the_same_phone_replaces_its_entry(self):
        first, second = self.pair_app(), self.pair_app("Fold7 neu")
        self.assertEqual(first.id, second.id)
        self.assertEqual(self.listed(), [("Fold7 neu", "app")])
        self.assertEqual((self.phones.who(first.token), self.phones.who(second.token)), (None, first.id))
        self.assertNotEqual(self.pair_app("Tablet", "b" * 64).id, first.id)
        self.assertEqual(self.listed(), [("Fold7 neu", "app"), ("Tablet", "app")])

    async def test_a_browser_that_pairs_again_replaces_itself(self):
        client = self.client()
        self.pair(client)
        [before] = self.phones.describe()["devices"]
        self.assertEqual(self.pair(client).status_code, 200)
        [after] = self.phones.describe()["devices"]
        self.assertEqual(after["id"], before["id"])
        self.assertIn("main.js", client.get("/").text)
        self.pair(self.client())  # Ein anderer Browser hat kein Cookie.
        self.assertEqual(len(self.listed()), 2)

    async def test_old_files_are_still_read(self):
        entries = [{"id": f"0000000{number}", "name": f"Handy {number}", "token": hashlib.sha256(f"alt{number}".encode()).hexdigest(), "since": "2026-12-28"} for number in range(6)]
        (self.folder / "handy.json").write_text(json.dumps({"on": True, "devices": entries}), encoding="utf-8")
        phones = phone.Phones(8443, lambda: None, lambda _: None, folder=self.folder)
        self.assertEqual([(device["name"], device["kind"], device["seen"]) for device in phones.describe()["devices"]], [(f"Handy {number}", "browser", None) for number in range(6)])
        self.assertEqual(phones.who("alt3"), "00000003")

    # Die Datei mit der Liste. Haelt sie ein anderes Programm fest, darf niemand vergessen werden und niemand Entferntes zurueckkommen.

    def again(self):
        """Nova startet neu."""
        return phone.Phones(8443, lambda: None, lambda _: None, folder=self.folder)

    async def running(self, phones, condition):
        """Der Zugang ist aus, nur die Runden laufen."""
        task = asyncio.create_task(phones.run(self.outside))
        for _ in range(100):
            if condition():
                break
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(condition())

    async def test_a_removal_is_saved_as_soon_as_possible(self):
        app = self.pair_app()
        with patch("agent.phone.write_atomic", side_effect=PermissionError), self.assertRaises(ValueError):
            self.phones.remove(app.id)
        self.assertEqual((self.listed(), len(self.again().devices)), ([], 1))
        await self.running(self.phones, lambda: not self.again().devices)

    async def test_a_damaged_list_is_kept(self):
        self.pair_app()
        file = self.folder / "handy.json"
        file.write_text(half := file.read_text(encoding="utf-8")[:-20], encoding="utf-8")
        with self.assertLogs("agent.phone", "ERROR"):
            phones = self.again()
        self.assertEqual((phones.devices, phones.describe()["detail"]), ([], ""))
        self.assertEqual((self.folder / "handy.json.defekt").read_text(encoding="utf-8"), half)

    async def test_a_locked_list_is_read_later(self):
        app = self.pair_app()
        kept = (self.folder / "handy.json").read_text(encoding="utf-8")
        with patch.object(Path, "read_text", side_effect=PermissionError):
            with self.assertLogs("agent.phone", "WARNING"):
                phones = self.again()
            self.assertIn("handy.json", phones.describe()["detail"])
            with self.assertRaisesRegex(ValueError, "handy.json"):
                await phones.switch(True)
            with self.assertRaisesRegex(ValueError, "handy.json"):
                phones.remove(app.id)
        self.assertEqual(((self.folder / "handy.json").read_text(encoding="utf-8"), phones.on), (kept, False))
        await self.running(phones, lambda: phones.find(app.id))
        self.assertEqual(phones.describe()["detail"], "")

    async def test_the_app_gets_its_keys_as_text(self):
        body = {"code": self.phones.new_code()["code"], "name": "Fold7", "kind": "app", "install": "a" * 64}
        answer = self.client().post("/api/pair", json=body)
        self.assertNotIn("set-cookie", answer.headers)
        found = answer.json()
        self.assertEqual((found["computer"], self.phones.who(found["token"])), (socket.gethostname(), found["id"]))
        kept = (self.folder / "handy.json").read_text(encoding="utf-8")
        for secret in (found["token"], found["unlock"]):
            self.assertNotIn(secret, kept)
        self.assertEqual(self.phones.describe()["devices"][0].keys() & {"token", "unlock", "install"}, set())

    async def test_only_the_app_can_unlock(self):
        app = self.pair_app()
        self.assertTrue(self.phones.unlock(app.id, app.unlock))
        self.assertFalse(self.phones.unlock(app.id, "falsch"))
        browser = self.phones.pair(self.phones.new_code()["code"], "Chrome")
        for secret in ("", browser.token, app.unlock):
            self.assertFalse(self.phones.unlock(browser.id, secret), secret)
        self.assertFalse(self.phones.unlock("gibt es nicht", ""))

    # MCP-Server richtet am Handy nur die App ein, und auch die erst nach Fingerabdruck oder PIN.

    def app(self, paired):
        """So fragen die App und die Seite in ihrem WebView."""
        return self.client(Cookie=f"agent_device={paired.token}")

    @staticmethod
    def later(seconds):
        """So viel spaeter ist es fuer den Zugang, alle anderen Uhren gehen weiter wie immer."""
        return patch.object(phone, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + seconds))

    async def test_servers_are_locked_on_a_phone(self):
        paired, browser = self.pair_app(), self.client()
        app = self.app(paired)
        self.pair(browser)
        entry = {"name": "Probe", "transport": "stdio", "command": "gibt-es-nicht", "enabled": False}
        ways = (
            ("GET", "", None), ("POST", "", {"server": entry}), ("POST", "/parse", {"text": "https://a.de/mcp"}),
            ("POST", "/Probe/enabled", {"enabled": False}), ("POST", "/Probe/reconnect", {}), ("POST", "/Probe/policy", {"policy": "ask"}),
            ("GET", "/Probe/log", None), ("DELETE", "/Probe", None),
        )  # fmt: skip

        def tried(client):
            return {client.request(method, f"/api/mcp{path}", json=body).status_code for method, path, body in ways}

        self.assertEqual(tried(app), {423})
        self.assertEqual(app.get("/api/mcp").json(), {"error": "Bestätige zuerst mit Fingerabdruck oder PIN.", "unlock": True})
        answer = app.post("/api/unlock", json={"secret": paired.unlock})
        self.assertEqual((answer.status_code, answer.json()), (200, {"ok": True, "seconds": 600}))
        with patch.object(self.agent.hub, "reconnect", AsyncMock()):
            self.assertEqual(tried(app), {200})
        [saved] = app.post("/api/mcp", json={"server": entry}).json()["servers"]
        self.assertEqual(saved["command"], "gibt-es-nicht")  # Alles wie am PC, sonst liesse sich nichts bearbeiten.
        self.assertEqual(tried(browser), {403})
        self.assertEqual(browser.get("/api/mcp").json(), {"error": "MCP-Server lassen sich am Handy nur in der Nova-App einrichten."})
        with self.later(599):
            self.assertEqual(app.get("/api/mcp").status_code, 200)
        with self.later(601):  # Auch wer die ganze Zeit etwas einrichtet, muss sich dann neu ausweisen.
            self.assertEqual(tried(app), {423})

    async def test_a_slow_request_is_checked_again(self):
        """Der Anfang der Anfrage ist da, der Rest laesst auf sich warten. Bis er kommt, gilt vielleicht nicht mehr, was am Anfang galt."""
        entry = json.dumps({"server": {"name": "Probe", "transport": "stdio", "command": "gibt-es-nicht", "enabled": False}}).encode()

        def expire(device):
            self.phones._locks[device].open_until = 0

        for meanwhile, status in ((self.phones.remove, 403), (expire, 423)):
            with self.subTest(status):
                paired = self.pair_app()
                self.assertTrue(self.phones.unlock(paired.id, paired.unlock))

                def slowly(device=paired.id, meanwhile=meanwhile):
                    yield entry[:20]
                    meanwhile(device)
                    yield entry[20:]

                answer = self.app(paired).post("/api/mcp", content=slowly())
                self.assertEqual((answer.status_code, list(self.agent.hub.connections)), (status, []))

    async def test_the_wrong_secret_does_not_unlock(self):
        paired, other = self.pair_app(), self.pair_app("Tablet", "b" * 64)
        app = self.app(paired)

        def unlock(secret, client=app):
            answer = client.post("/api/unlock", json={"secret": secret})
            if answer.status_code in (403, 429):
                self.assertRegex(answer.json()["error"], r"^[A-ZÄÖÜ].+[a-z]\.$")
            return answer.status_code

        self.assertEqual([unlock("falsch") for _ in range(4)], [403] * 4)
        self.assertEqual((app.get("/api/mcp").status_code, unlock(paired.unlock), app.get("/api/mcp").status_code), (423, 200, 200))
        with self.later(601):
            wrong = "", "falsch", paired.token, other.unlock, "ä"
            self.assertEqual([unlock(secret) for secret in wrong], [403] * 5)  # Der richtige hat die ersten vier getilgt.
            self.assertEqual((unlock("falsch"), unlock(paired.unlock), app.get("/api/mcp").status_code), (429, 429, 423))
            self.assertEqual(unlock(other.unlock, self.app(other)), 200)  # Das andere Handy kann nichts dafuer.
        with self.later(1200):
            self.assertEqual(unlock(paired.unlock), 429)
        with self.later(1202):
            self.assertEqual([unlock("falsch") for _ in range(4)], [403] * 4)  # Gezaehlt wird jetzt wieder von vorn.
            self.assertEqual((unlock(paired.unlock), app.get("/api/mcp").status_code), (200, 200))
        self.assertEqual(app.post("/api/unlock", json=[paired.unlock]).status_code, 400)

    async def test_a_new_pairing_starts_locked(self):
        paired = self.pair_app()
        self.assertTrue(self.phones.unlock(paired.id, paired.unlock))
        self.assertTrue(self.phones.unlocked(paired.id))
        again = self.pair_app()
        self.assertEqual((again.id, self.phones.unlocked(again.id), self.phones.unlock(again.id, paired.unlock)), (paired.id, False, False))
        for _ in range(4):
            self.phones.unlock(again.id, "falsch")
        self.assertFalse(self.phones.unlock(again.id, again.unlock))
        final = self.pair_app()
        self.assertTrue(self.phones.unlock(final.id, final.unlock))
        self.phones.remove(final.id)
        self.assertFalse(self.phones.unlocked(final.id))

    async def test_phones_still_cannot_quit(self):
        """Auch eine freigeschaltete App beendet Nova nicht, laesst keine Handys herein und oeffnet am PC keine Ordner."""
        paired = self.pair_app()
        app = self.app(paired)
        self.assertEqual(app.post("/api/unlock", json={"secret": paired.unlock}).status_code, 200)
        ways = (
            ("POST", "/api/quit"), ("GET", "/api/phones"), ("POST", "/api/phones"), ("POST", "/api/phones/code"),
            ("DELETE", f"/api/phones/{paired.id}"), ("POST", "/api/notebook/open"),
        )  # fmt: skip
        for method, path in ways:
            self.assertIn(app.request(method, path).status_code, (404, 405), path)

    async def test_the_list_knows_when_a_device_was_there(self):
        app = self.pair_app()
        self.assertIsNone(self.phones.describe()["devices"][0]["seen"])
        self.phones.saw(app.id)
        again = phone.Phones(8443, lambda: None, lambda _: None, folder=self.folder)
        seen = again.describe()["devices"][0]["seen"]
        self.assertRegex(seen, r"^20\d\d-\d\d-\d\dT\d\d:\d\d")
        self.assertEqual(seen, self.phones.describe()["devices"][0]["seen"])

    async def test_certificate_stays_the_same(self):
        first = phone.certificate("192.168.1.20", self.folder).read_bytes()
        self.assertEqual(phone.certificate("192.168.1.20", self.folder).read_bytes(), first)
        self.assertNotEqual(phone.certificate("192.168.1.21", self.folder).read_bytes(), first)

    async def test_opens_and_closes(self):
        phones = phone.Phones(48443, lambda: None, lambda _: None, address="127.0.0.1", folder=self.folder)
        with patch("agent.phone.firewall", lambda *_: "open"):
            task = asyncio.create_task(phones.run(self.outside))
            for wanted in (True, False, True):
                await phones.switch(wanted)
                self.assertEqual(phones.address is not None, wanted)
            address = ("127.0.0.1", 48443)
            self.assertEqual(self.pin(await asyncio.to_thread(ssl.get_server_certificate, address)), phone.fingerprint(self.folder))
            token = self.phones.pair(self.phones.new_code()["code"], "Fold7", kind="app", install="fold7").token
            headers = {"Cookie": f"agent_device={token}", "Origin": self.HOME}
            trust = ssl._create_unverified_context()
            async with connect_beside(f"wss{self.HOME[5:]}/ws?role=core&api=2", host=address[0], port=address[1], ssl=trust, additional_headers=headers, proxy=None) as core:
                self.assertEqual(json.loads(await core.recv())["type"], "hello")
                self.assertNotIn("Sec-WebSocket-Extensions", core.response.headers)  # Ton laesst sich nicht packen, der Versuch kostet nur Zeit.
            await asyncio.to_thread(self.knock, address)
            await asyncio.sleep(2.5)  # So oft sieht der Agent nach, ob noch offen ist.
            with await asyncio.to_thread(socket.create_connection, address, 2):
                pass
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 48443))

    @staticmethod
    def knock(address):
        """Viele Verbindungen, die gleich wieder abbrechen"""
        for _ in range(300):
            with socket.socket() as probe, contextlib.suppress(OSError):
                probe.setblocking(False)
                probe.connect_ex(address)
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 0))

    async def test_a_neighbour_cannot_lock_the_phone_out(self):
        """Wer im selben WLAN nur Verbindungen oeffnet und nichts schickt, belegt hoechstens ein paar Plaetze, und auch die nicht lange."""
        token = self.phones.pair(self.phones.new_code()["code"], "Fold7", kind="app", install="fold7").token
        headers = {"Cookie": f"agent_device={token}", "Origin": self.HOME}
        trust, host, port = ssl._create_unverified_context(), "127.0.0.1", 48444
        with patch("agent.phone._FIRST_BYTE", 1):
            door = await phone._Door.open(self.outside, host, port, phone.certificate(host, self.folder))
            self.addAsyncCleanup(door.close)

            def strangers():
                return sum(guest.client[0] == "127.0.0.2" for guest in door._server.server_state.connections)

            async with (
                connect_beside(f"wss{self.HOME[5:]}/ws?role=core&api=2", host=host, port=port, ssl=trust, additional_headers=headers, proxy=None) as core,
                httpx.AsyncClient(base_url=f"https://{host}:{port}", headers=headers | {"Host": self.HOME[8:]}, verify=trust, trust_env=False) as client,
            ):
                self.assertEqual(json.loads(await core.recv())["type"], "hello")
                knocking = [asyncio.open_connection(host, port, ssl=trust, local_addr=("127.0.0.2", 0)) for _ in range(64)]
                silent = await asyncio.gather(*knocking, return_exceptions=True)
                self.assertEqual((len(silent), (await client.get("/")).status_code), (64, 200))
                self.assertIn(strangers(), range(1, 21))
                await asyncio.sleep(1.2)
                self.assertEqual(strangers(), 0)
                await core.send(json.dumps({"type": "alive"}))  # Wer etwas geschickt hat, bleibt, auch wenn er danach schweigt.
                async with asyncio.timeout(3):
                    while json.loads(await core.recv())["type"] != "alive":
                        pass
                door._server.servers[0].close()  # So schliesst ihn Python 3.12, wenn ein Geraet im falschen Moment abbricht.
                await door.repair()
                silent.append(await asyncio.open_connection(host, port, ssl=trust, local_addr=("127.0.0.2", 0)))
                async with asyncio.timeout(3):
                    while not strangers():
                        await asyncio.sleep(0.01)
                await asyncio.sleep(1.2)
                self.assertEqual(strangers(), 0)

    async def test_big_requests_are_cut_off(self):
        answer = self.client().post("/api/pair", content=(b"x" * 500 for _ in range(10)))
        self.assertEqual(answer.status_code, 413)

    def test_firewall_rules(self):
        allow = r"v2.10|Action=Allow|Active=TRUE|Dir=In|Protocol=6|Profile=Public|App=C:\Py\python.exe|Name=a|"
        block = r"v2.10|Action=Block|Active=TRUE|Dir=In|Protocol=6|App=c:\py\PYTHON.exe|Name=b|"
        narrow = r"v2.10|Action=Allow|Active=TRUE|Dir=In|Protocol=6|LPort=8443|RA4=LocalSubnet|App=C:\Py\python.exe|"

        def judge(*rules, profile="Public"):
            return phone.judge(rules, r"C:\Py\python.exe", 8443, profile)

        self.assertEqual(judge(), "missing")
        self.assertEqual(judge(allow), "open")
        self.assertEqual(judge(allow, profile="Private"), "missing")
        self.assertEqual(judge(allow, block), "blocked")
        self.assertEqual(judge(narrow, profile="Private"), "open")
        self.assertEqual(judge(narrow.replace("8443", "80")), "missing")
        self.assertEqual(judge(allow.replace("TRUE", "FALSE"), allow.replace("python.exe", "other.exe")), "missing")

    def test_an_error_from_windows_is_no_error_of_ours(self):
        """PowerShell meldet Fehler in der alten DOS-Kodierung. Als UTF-8 gelesen, stand bei jedem Start ohne WLAN eine Fehlerspur in der Konsole."""
        run = subprocess.run

        def windows(_command, **rest):
            return run([sys.executable, "-c", "import sys; sys.stderr.buffer.write(b'f\\x81r')"], **rest)

        with patch("subprocess.run", windows), patch("threading.excepthook") as trace:
            self.assertEqual(phone.firewall("127.0.0.1", 8443), "unknown")
        trace.assert_not_called()


if __name__ == "__main__":
    unittest.main()
