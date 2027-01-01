"""Ersatz fuer llama-server mit seinen Plaetzen: zaehlt, was er neu lesen muss, und legt einen Platz auf die Platte.

Er verhaelt sich so, wie es das Original am 30. Dezember 2026 mit Muse und dessen Helfer tat (docs/messungen.md). Alles andere im Test ist echt.
"""

from __future__ import annotations

import asyncio
import functools
import json
import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx

from agent import llama
from agent.dialog import Dialog
from agent.llama import ToolCall

BATCH = 64  # So viele Token liest er am Stueck. Dazwischen laesst er sich anhalten.
_MAGIC, _HELPER = b"platz:", b"\nhelfer:"


class FakeLlama:
    """Steht fuer den Prozess, die Verbindung, die Modelldateien und den Ordner auf der Platte."""

    def __init__(self, case: unittest.IsolatedAsyncioTestCase) -> None:
        self.folder = Path(case.enterContext(tempfile.TemporaryDirectory()))
        self.shelf = self.folder / "anfang"
        names = ("llama-server.exe", "muse.gguf", "helfer.gguf", "augen.gguf", "muse.jinja")
        self.program, self.model, self.helper, self.eyes, self.template = (self.folder / name for name in names)
        self.gemmas = self.folder / "gemma.gguf", self.folder / "gemma-augen.gguf"
        for path in (self.program, self.model, self.helper, self.eyes, self.template, *self.gemmas):
            path.write_text(path.name)
        self.commands: list[list[str]] = []  # Jeder Start mit seinen Optionen
        self.requests: list[dict[str, Any]] = []
        self.actions: list[str] = []  # Was mit dem Platz geschah
        self.read: list[int] = []  # Neu gelesene Token je Anfrage
        self.answers: list[Any] = ["Hier ist Muse."]  # Der Reihe nach: Text, ein Aufruf, ein Fehler oder `crash`
        self.asked: list[tuple[str, dict[str, Any]]] = []  # Wer eine Antwort schreiben sollte und worauf, ohne blosses Einlesen
        self.fresh: list[int] = []  # So viele Token las er vor jeder dieser Antworten neu.
        self.log: list[str] = []  # Was nacheinander geschah
        self.alive: list[str] = []  # Diese Modelle laufen gerade.
        self.most = 0  # So viele liefen hoechstens zugleich.
        self.loaded = asyncio.Event()  # Solange das fehlt, wird ein gestartetes Modell nicht fertig.
        self.loaded.set()
        self.ending = 0.0  # Sekunden vom Beenden, bis der Prozess wirklich weg ist
        self.pause = 0.0  # Sekunden je Stapel
        self.trouble: dict[str, httpx.Response | Exception] = {}  # Damit antwortet er statt mit der gewuenschten Aktion, unter „Muse“ statt mit einer Antwort von Muse.
        self.stuck = ""  # Diese Aktion wird nicht fertig.
        self.slots: list[list[str]] = []
        self.helpers: list[list[str]] = []  # Was der Helfer kennt. Fehlt ihm etwas, schreibt Muse nur langsamer.
        case.enterContext(patch.object(asyncio, "create_subprocess_exec", self._launch))
        case.enterContext(patch.object(httpx, "AsyncClient", functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(self._answer))))
        case.enterContext(patch.object(llama, "_EXE", self.program))
        case.enterContext(patch.object(llama, "free_memory_gb", lambda: 64.0))
        case.enterContext(patch.object(llama.winjob, "bind", lambda _: None))

    def profile(self) -> llama.Profile:
        """Muse, wie es der Agent startet, aber mit Dateien aus dem Ordner des Tests"""
        muse = llama.muse()
        places = dict(zip(map(str, muse.files), (self.model, self.helper, self.eyes, self.template), strict=True))
        arguments = [str(places.get(argument, argument)) for argument in muse.arguments]
        return replace(muse, files=tuple(places.values()), arguments=arguments, log=self.folder / "muse.log", shelf=self.shelf)

    def gemma(self) -> llama.Profile:
        """Gemma, ebenso"""
        gemma = llama.gemma()
        places = dict(zip(map(str, gemma.files), self.gemmas, strict=True))
        return replace(gemma, files=self.gemmas, arguments=[str(places.get(argument, argument)) for argument in gemma.arguments], log=self.folder / "llama.log")

    def carry(self, dialog: Dialog) -> None:
        """Das Gespraech behaelt beide Modelle, nur steht jetzt dieser Ersatz dahinter."""
        dialog._models = {
            "gemma": llama.Llama(dialog._on_crash, dialog._on_pace, self.gemma()), "muse": llama.Llama(dialog._on_crash, dialog._on_muse_pace, self.profile()),
        }  # fmt: skip
        dialog._llama = dialog._models[dialog.settings.model]

    @property
    def slot(self) -> list[str]:
        """Der Platz fuers Gespraech"""
        return self.slots[0]

    @property
    def helped(self) -> list[str]:
        return self.helpers[0]

    def kept(self) -> list[Path]:
        return sorted(self.shelf.iterdir()) if self.shelf.is_dir() else []

    @staticmethod
    def tokens(body: dict[str, Any]) -> list[str]:
        """Wie in muse.jinja: erst die Anweisungen, dann die Werkzeuge, dann das Gespraech"""
        first, *rest = body["messages"]
        parts = [first["content"], json.dumps(body.get("tools")), "|ende|", *(f"|{message['role']}|{json.dumps(message, ensure_ascii=False)}" for message in rest)]
        return re.findall(r"\w+|\W", "".join(parts) + ("|antwort|" if body.get("add_generation_prompt", True) else ""))

    async def _launch(self, *command: str, **_: Any) -> Any:
        name = "Muse" if str(self.model) in command else "Gemma"
        self.commands.append(list(command))
        self.log.append(f"{name} startet")
        self.alive.append(name)
        self.most = max(self.most, len(self.alive))
        places = int(command[command.index("-np") + 1])
        self.slots, self.helpers = [[] for _ in range(places)], [[] for _ in range(places)]  # Ein neuer Prozess weiss noch nichts.
        ended = asyncio.Event()
        process = SimpleNamespace(pid=0, returncode=None, wait=ended.wait)

        def gone(code: int = 1) -> None:
            if process.returncode is None:
                process.returncode = code
                self.alive.remove(name)
                self.log.append(f"{name} ist weg")
                ended.set()

        process.terminate = lambda: asyncio.get_running_loop().call_later(self.ending, gone) if self.ending else gone()
        self.crash = lambda: gone(-1073741819)
        return process

    async def _answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200 if self.loaded.is_set() else 503, json={"status": "ok"})
        if not self.alive:
            raise httpx.ConnectError("weg")
        body = json.loads(request.content)
        if request.url.path == "/v1/chat/completions":
            self.requests.append(body)
            if body["id_slot"] >= len(self.slots):  # Das Original naehme irgendeinen freien Platz, notfalls den des Gespraechs.
                return httpx.Response(400, json={"error": {"message": f"Es gibt keinen Platz {body['id_slot']}."}})
            if refusal := self.trouble.get(self.alive[-1]):
                return refusal
            return httpx.Response(200, content=self._talk(body, body["id_slot"]))
        action = request.url.params["action"]
        self.actions.append(action)
        if action == self.stuck:
            await asyncio.sleep(10)
        if trouble := self.trouble.get(action):
            if isinstance(trouble, Exception):
                raise trouble
            return trouble
        return self._erase() if action == "erase" else getattr(self, f"_{action}")(Path(self.commands[-1][self.commands[-1].index("--slot-save-path") + 1]), body["filename"])

    async def _talk(self, body: dict[str, Any], number: int):
        name, wanted, known, slot, helper = self.alive[-1], self.tokens(body), 0, self.slots[number], self.helpers[number]
        while known < min(len(wanted) - 1, len(slot)) and wanted[known] == slot[known]:  # Das letzte Token liest er immer neu.
            known += 1
        del slot[known:], helper[known:]
        self.read.append(0)
        place = len(self.read) - 1

        def line(data: dict[str, Any]) -> bytes:
            return f"data: {json.dumps(data)}\n\n".encode()

        yield line({"prompt_progress": {"total": len(wanted), "cache": known, "processed": known}})
        while len(slot) < len(wanted):
            await asyncio.sleep(self.pause)
            if slot is not self.slots[number] or not self.alive:  # Der Prozess ist inzwischen weg.
                raise httpx.ReadError("weg")
            batch = wanted[len(slot) : len(slot) + BATCH]
            slot += batch
            helper += batch
            self.read[place] += len(batch)
            yield line({"prompt_progress": {"total": len(wanted), "cache": known, "processed": len(slot)}})
        answer: Any = " to"  # Auch wer nur lesen soll, schreibt ein Token.
        if body["max_tokens"]:
            self.asked.append((name, body))
            self.fresh.append(self.read[place])
            answer = self.answers.pop(0) if self.answers else "Gut."
        else:
            self.log.append(f"{name} hat gelesen")
        if callable(answer):
            answer = answer() or httpx.ReadError("weg")
        if isinstance(answer, Exception):
            raise answer
        delta = {"content": answer}
        if isinstance(answer, ToolCall):
            delta = {"tool_calls": [{"index": 0, "id": answer.id, "function": {"name": answer.name, "arguments": answer.arguments}}]}
        yield line({"choices": [{"delta": delta, "finish_reason": "length" if not body["max_tokens"] else "stop"}], "timings": {
            "prompt_n": len(wanted) - known, "cache_n": known, "predicted_n": 1, "predicted_per_second": 20.0,
        }})  # fmt: skip
        yield b"data: [DONE]\n\n"

    def _save(self, folder: Path, name: str) -> httpx.Response:
        written = (folder / name).write_bytes(_MAGIC + json.dumps(self.slot).encode() + _HELPER + json.dumps(self.helped).encode() + b"\n")
        return httpx.Response(200, json={"id_slot": 0, "filename": name, "n_saved": len(self.slot), "n_written": written, "timings": {"save_ms": 123.4}})

    def _restore(self, folder: Path, name: str) -> httpx.Response:
        self.slots[0], self.helpers[0] = [], []
        raw = (folder / name).read_bytes() if (folder / name).exists() else b""
        main, found, helper = raw.partition(_HELPER)
        if not (raw.startswith(_MAGIC) and found):
            message = "Unable to restore slot: No available space in KV cache or invalid slot save file"
            return httpx.Response(400, json={"error": {"code": 400, "message": message, "type": "invalid_request_error"}})
        self.slots[0] = json.loads(main[len(_MAGIC) :])
        used = len(main)
        if helper.endswith(b"\n"):  # Fehlt das Ende, meldet er trotzdem Erfolg. Nur der Helfer weiss dann nichts.
            self.helpers[0], used = json.loads(helper), len(raw)
        return httpx.Response(200, json={"id_slot": 0, "filename": name, "n_restored": len(self.slot), "n_read": used, "timings": {"restore_ms": 80.3}})

    def _erase(self) -> httpx.Response:
        erased, self.slots[0], self.helpers[0] = len(self.slot), [], []
        return httpx.Response(200, json={"id_slot": 0, "n_erased": erased})
