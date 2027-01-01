"""Ersatz fuer den Agenten, mit dem sich tests/talk.py selbst pruefen laesst.

Er versteht nur die Saetze aus tests/audio/user, antwortet nach Drehbuch mit Toenen und haelt sich an schnittstelle/README.md.
Auf Wunsch macht er genau einen Fehler. So zeigt sich, dass jede Pruefung auch wirklich anschlagen kann.

    .venv/Scripts/python.exe -m tests.fake_agent [--port 8421] [--fault stur]    Ersatz starten
    .venv/Scripts/python.exe -m tests.fake_agent --prove [szenario ...]          Messung und Pruefungen pruefen
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import itertools
import json
import re
import secrets
import statistics
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Coroutine, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
import soxr
import uvicorn
from PIL import Image
from starlette.applications import Starlette
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket

from agent.mcp_hub import McpHub, ServerConfig
from agent.paths import ROOT
from agent.settings import Settings
from agent.vault import Vault

from .partner import AUDIBLE, FRAME, HEADER, MAX_BURST, MIC_RATE, PICTURE, SOUND, SPEAKER_RATE, Partner, TalkError, sleep_until
from .talk import PICTURES, SERVER, Result, chosen, play

# Name des Fehlers, Beschreibung und die Pruefungen, die dann anschlagen muessen.
FAULTS: dict[str, tuple[str, dict[str, list[str]]]] = {
    "taub": ("hört nichts", {"frage": ["Ablauf"]}),
    "abgestuerzt": ("trennt die Verbindung, statt zu antworten", {"frage": ["Ablauf"]}),
    "voreilig": ("beendet Antworten, bevor sie gespielt sind", {"frage": ["Ablauf"]}),
    "bleibt-leise": ("stellt nach einem Einwurf nicht wieder lauter", {"mhm": ["Danach wieder normal laut", "Ablauf"]}),
    "verhoert": (
        "versteht etwas Falsches",
        {
            "frage": ["Frage erkannt"],
            "themenwechsel": ["Neue Frage erkannt"],
            "gedaechtnis": ["Angaben verstanden"],
            "tippen": ["Eingabe übernommen"],
            "echo": ["Nur „Stopp“ verstanden"],
        },
    ),
    "unsinn": (
        "antwortet am Thema vorbei",
        {
            "frage": ["Antwort richtig"],
            "themenwechsel": ["Neue Frage beantwortet"],
            "tippen": ["Antwort richtig"],
            "werkzeug": ["Zwischenfrage beantwortet"],
            "dauer": ["Antworten richtig"],
        },
    ),
    "stumm": ("schickt nur Stille", {"frage": ["Antwort hörbar"], "tippen": ["Antwort hörbar"], "dauer": ["Antworten hörbar"]}),
    "langsam": ("antwortet erst nach 3 s", {"frage": ["Antwortzeit"], "dauer": ["Antwortzeit"]}),
    "ermuedet": ("braucht jede Runde 0,1 s länger", {"dauer": ["Wird nicht langsamer"]}),
    "ungeduldig": ("wartet keine Denkpause ab", {"denkpause": ["Agent wartet ab", "Ein einziger Satz"]}),
    "zerteilt": ("vergisst nach einer Pause den Satzanfang", {"denkpause": ["Beide Satzteile erkannt"], "fortsetzen": ["Kurze Lücke"]}),
    "doppelt": ("beantwortet Satz und Nachsatz einzeln", {"fortsetzen": ["Nachsatz nach dem Satzende", "Nur eine Antwort"]}),
    "schreckhaft": (
        "lässt sich von jedem Geräusch unterbrechen",
        {"mhm": ["Keine Unterbrechung", "Zu Ende gesprochen"], "echo": ["Unterbricht sich nicht selbst", "Hört sich nicht selbst reden"]},
    ),
    "wortkarg": ("fasst sich immer kurz", {"mhm": ["Antwort lang genug"], "echo": ["Ablauf"]}),
    "echohoerig": ("hält sein Echo für einen Teil des Satzes", {"echo": ["Nur „Stopp“ verstanden"]}),
    "verschwiegen": ("meldet weder Einwürfe noch späte Ergebnisse", {"mhm": ["Einwurf gemeldet"], "werkzeug": ["Ergebnis angesagt"]}),
    "wichtigtuerisch": ("hält Einwürfe für ganze Sätze", {"mhm": ["Kein neuer Satz"]}),
    "traege": ("verstummt erst nach 1,5 s", {"stopp": ["Stille nach „Stopp“"], "echo": ["Stille nach „Stopp“"]}),
    "stur": (
        "lässt sich nicht unterbrechen",
        {"stopp": ["Stille nach „Stopp“", "Abbruch gemeldet"], "echo": ["Abbruch gemeldet"], "themenwechsel": ["Antwort abgebrochen"]},
    ),
    "ungekuerzt": ("meldet nach einem Abbruch den ganzen Text", {"stopp": ["Text gekürzt"]}),
    "verschaetzt": ("meldet nach einem Abbruch zu viel Text", {"stopp": ["Text passt zum Gehörten"]}),
    "vergesslich": ("merkt sich nichts", {"gedaechtnis": ["Name gemerkt", "Zahl gemerkt"]}),
    "blind": ("sieht nichts", {"bild": ["Tasse erkannt", "Katze erkannt", "Bildnummer gemeldet"]}),
    "altes-bild": ("bleibt beim ersten Kamerabild", {"bild": ["Aktuelles Bild benutzt"]}),
    "neugierig": ("lässt die Kamera an", {"bild": ["Kamera wieder aus"]}),
    "schwindler": ("erfindet Ergebnisse", {"werkzeug": ["Wetter über Werkzeug", "Wetter angesagt"]}),
    "blockierend": ("wartet auf langsame Werkzeuge", {"werkzeug": ["Bericht im Hintergrund"]}),
    "eigenmaechtig": ("schreibt, ohne zu fragen", {"werkzeug": ["Rückfrage vor dem Schreiben"]}),
    "zerstreut": ("vergisst nach dem Ja den Auftrag", {"werkzeug": ["„Ja“ führt aus"]}),
    "jasager": ("schreibt auch nach einem Nein", {"werkzeug": ["„Nein“ führt nicht aus"]}),
    "anhaenglich": ("behält entfernte Server", {"werkzeug": ["Server entfernt"]}),
    "hellhoerig": ("hält Rauschen für Sprache", {"laerm": ["Kein Satz aus Rauschen", "Agent bleibt still"]}),
}

ANSWERS = {
    "Wie viele Tage hat eine Woche?": "Eine Woche hat sieben Tage.",
    "Wie viel ist sieben mal acht?": "Das sind sechsundfünfzig.",
    "Welche Farbe hat eine reife Banane?": "Sie ist gelb.",
    "Wie viele Beine hat eine Spinne?": "Eine Spinne hat acht Beine.",
    "Wie heißt die Hauptstadt von Frankreich?": "Das ist Paris.",
    "Wie viele Monate hat ein Jahr?": "Ein Jahr hat zwölf Monate.",
    "Was ist die Hauptstadt von Italien?": "Das ist Rom.",
    "Welche Farbe hat Gras?": "Gras ist grün.",
    "Wie viele Räder hat ein Fahrrad?": "Es hat zwei Räder.",
    "Was ist das Gegenteil von heiß?": "Das ist kalt.",
    "Welches Tier bellt?": "Ein Hund bellt.",
    "Wie viel ist drei plus vier?": "Das sind sieben.",
    "In welchem Land liegt Paris?": "In Frankreich.",
    "Welcher Tag kommt nach Montag?": "Das ist Dienstag.",
    "Wie nennt man gefrorenes Wasser?": "Das ist Eis.",
    "Wie viele Minuten hat eine Stunde?": "Es sind sechzig.",
    "Welcher Planet ist der Sonne am nächsten?": "Das ist Merkur.",
    "Woraus macht man Käse?": "Aus Milch.",
    "Welches Insekt macht Honig?": "Das macht die Biene.",
    "Welche Jahreszeit kommt nach dem Winter?": "Der Frühling.",
}
SCENES = {"coffee_640.jpg": "Dort steht eine Tasse Kaffee.", "chelsea_640.jpg": "Das ist eine Katze."}
STORY = "Das erzähle ich dir gern. " + "Vor langer Zeit geschah hinter den Bergen etwas Merkwürdiges. " * 3 + "So war das damals."
NODS = ("Mhm.", "Ja, genau.")
HUSH = ("Stopp.", "Stopp, warte mal.")

SAMPLES_PER_CHARACTER = 3200  # 15 Zeichen je Sekunde
VOICE, KEEN = 10 ** (-40 / 20), 10 ** (-50 / 20)  # Pegel, ab dem ein Block als Stimme gilt, normal und uebertrieben empfindlich
# Zeiten in Mikrofonbloecken zu 32 ms
LEAD_IN, SILENCE, LONGEST = 8, 5, 125
DECISION = LEAD_IN + 12  # Nach knapp 0,4 s steht fest, ob ein Einwurf die Antwort unterbricht.

SERVER_OPTIONS = {"host": "127.0.0.1", "ws_per_message_deflate": False}  # Den Ton zu packen kostet 3 ms je Sekunde.


# --- Hoeren und sehen -----------------------------------------------------------


class _Ear:
    """Erkennt die bekannten Saetze an ihrem Klang, auch wenn erst ein Teil davon zu hoeren war."""

    SIZE = 16384  # Gut vier Sekunden mit 4 kHz

    def __init__(self) -> None:
        self._texts, clips = [], []
        for file in sorted((ROOT / "tests" / "audio" / "user").glob("*.wav")):
            with sf.SoundFile(file) as wav:
                self._texts.append(wav.title)
                clips.append(self._reduce(wav.read(dtype="float32")))
        self._clips = np.conj([np.fft.rfft(clip, self.SIZE) for clip in clips])
        self._loudness = np.conj([np.fft.rfft(clip**2, self.SIZE) for clip in clips])

    @staticmethod
    def _reduce(sound: np.ndarray) -> np.ndarray:
        return soxr.resample(sound, MIC_RATE, 4000)

    def __call__(self, sound: np.ndarray) -> str:
        short = self._reduce(sound)
        slide = lambda values, clips: np.fft.irfft(np.fft.rfft(values, self.SIZE) * clips, self.SIZE)  # noqa: E731
        own = np.sum(short**2)
        other = np.maximum(slide(np.ones(len(short)), self._loudness), own / 2)  # So laut ist der Satz an derselben Stelle.
        likeness = (slide(short, self._clips) / np.sqrt(own * other)).max(axis=1)
        best = int(likeness.argmax())
        return self._texts[best] if likeness[best] > 0.6 else ""


_ear = cache(_Ear)


def _describe(jpeg: bytes) -> str:
    """Welches der bekannten Bilder ist das?"""

    def outline(source: Path | io.BytesIO) -> np.ndarray:
        with Image.open(source) as image:
            return np.asarray(image.convert("L").resize((16, 12)), np.float32)

    seen = outline(io.BytesIO(jpeg))
    return SCENES[min(SCENES, key=lambda name: float(np.abs(outline(PICTURES / name) - seen).mean()))]


def _tone(characters: int, level: int) -> bytes:
    wave = np.sin(np.arange(characters * SAMPLES_PER_CHARACTER) * 2 * np.pi * 220 / SPEAKER_RATE)
    return (wave * level).astype(np.int16).tobytes()


# --- Ein Gespraech ----------------------------------------------------------------


class _Answer:
    """Eine gesprochene Antwort. Tonmengen in Abtastwerten."""

    def __init__(self, number: int, turn: int, text: str) -> None:
        self.id = number
        self.turn = turn
        self.text = text
        self.samples = 0
        self.played = 0
        self.task = asyncio.current_task()
        self.complete = asyncio.Event()
        self.flushed = asyncio.Event()


class _Talk:
    """Das Gespraech ueber eine Verbindung."""

    def __init__(self, agent: FakeAgent, socket: WebSocket) -> None:
        self.outbox: asyncio.Queue[str | bytes | None] = asyncio.Queue()
        self._agent = agent
        self._fault = agent.fault
        self._socket = socket
        self._mode = "voice"
        self._phase = "off"
        self._tasks: set[asyncio.Task[Any]] = set()
        self._numbers = itertools.count(1)
        self._work: asyncio.Task[Any] | None = None  # Wartet auf das Satzende und antwortet dann.
        self._answer: _Answer | None = None
        self._answers: dict[int, _Answer] = {}

        self._turn = 0
        self._parts: list[str] = []
        self._received = 0
        self._origin = float("inf")  # Zeitpunkt des ersten Abtastwerts
        self._before: deque[np.ndarray] = deque(maxlen=LEAD_IN)
        self._voice: list[np.ndarray] = []
        self._silent = 0
        self._begun = 0.0
        self._over: _Answer | None = None  # In diese Antwort spricht der Nutzer gerade hinein.

        self._introduced = False
        self._pictures: dict[int, bytes] = {}
        self._pending: tuple[str, str] | None = None  # Nummer der Rueckfrage und die Notiz

    async def run(self) -> None:
        sender = asyncio.create_task(self._deliver())
        settings = Settings().model_dump()
        self.send(
            "hello", version="Ersatz", release="0.0.0", api=2, you={"device": "pc", "role": "full"}, phase="off", detail="", mode="voice", devices={"holder": None, "list": []}, muted=False,
            sight={"source": None, "state": "lost"}, settings=settings, voices=[], turns=[], forgotten=0, open=None, partial=None, pending=[], mcp=[], browser="",
        )  # fmt: skip
        try:
            while (event := await self._socket.receive())["type"] != "websocket.disconnect":
                if data := event.get("bytes"):
                    self._on_binary(data, time.perf_counter())
                else:
                    self._on_message(json.loads(event["text"]))
        finally:
            for task in [sender, *self._tasks]:
                task.cancel()

    def send(self, kind: str, **fields: Any) -> None:
        self.outbox.put_nowait(json.dumps({"type": kind, **fields}, ensure_ascii=False))

    async def _deliver(self) -> None:
        while (item := await self.outbox.get()) is not None:
            await (self._socket.send_text(item) if isinstance(item, str) else self._socket.send_bytes(item))
        await self._socket.close()

    def _spawn(self, work: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._ended)
        return task

    def _ended(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()):
            self._agent.complaints.append(f"Fehler im Ersatz: {error!r}")
        self._refresh()

    @property
    def _working(self) -> bool:
        return self._work is not None and not self._work.done()

    def _refresh(self) -> None:
        if self._answer and self._answer.samples:
            phase = "speaking"
        elif self._voice and not self._over:
            phase = "hearing"
        else:
            phase = "thinking" if self._working else "listening"
        if phase != self._phase:
            self._phase = phase
            self.send("phase", phase=phase, detail="")

    # Nachrichten

    def _on_message(self, message: dict[str, Any]) -> None:
        match message:
            case {"type": "start"}:
                self.send("sound", on=True)
                self.send("phase", phase="loading", detail="Modelle werden geladen.")
                self._work = self._spawn(self._say(0, "Hallo, worüber möchtest du reden?", 0.0))
            case {"type": "mode", "mode": mode}:
                self._mode = mode
                self.send("mode", mode=mode)
                if mode == "vision" or self._fault != "neugierig":
                    self.send("camera", on=mode == "vision", width=640)
            case {"type": "mic", "on": True}:
                pass
            case {"type": "text", "text": text}:
                self._turn += 1
                self.send("user_final", turn=self._turn, text=self._understood(text), frame=None, typed=True)
                self._work = self._spawn(self._respond(self._turn, text, time.perf_counter() + self._delay()))
            case {"type": "interrupt"}:
                if self._answer:
                    self._spawn(self._break_off(self._answer, 0.0))
            case {"type": "played" | "flushed" as kind, "id": number, "samples": samples}:
                self._on_played(self._answers[number], samples, kind == "flushed")
            case {"type": "forget"}:
                self._forget()
            case _:
                self._agent.complaints.append(f"Unbekannte Nachricht {message}")

    def _on_played(self, answer: _Answer, samples: int, flushed: bool) -> None:
        if not answer.played <= samples <= answer.samples or answer.flushed.is_set():
            self._agent.complaints.append(f"Unmögliche Abspielposition {samples} nach {answer.played} von {answer.samples}")
        answer.played = samples
        if samples == answer.samples:
            answer.complete.set()
        if flushed:
            answer.flushed.set()

    def _forget(self) -> None:
        """Wie der echte Agent: Die laufende Antwort verschwindet ohne agent_end."""
        self._introduced, self._pending = False, None
        if self._answer:
            self._answer.task.cancel()
            self.send("flush", id=self._answer.id)
            self._answer = None
        self.send("cleared")
        self._refresh()

    # Zuhoeren

    def _on_binary(self, data: bytes, now: float) -> None:
        kind, _, _, number = HEADER.unpack_from(data)
        if kind == PICTURE:
            self._pictures[number] = data[HEADER.size :]
            return
        if kind != SOUND or len(data) != HEADER.size + 2 * FRAME:
            self._agent.complaints.append(f"Unerwarteter Ton: Art {kind}, {len(data)} Byte")
        self._agent.arrivals.append(now)
        self._on_sound(np.frombuffer(data, np.int16, offset=HEADER.size).astype(np.float32) / 32768, now)

    def _on_sound(self, sound: np.ndarray, now: float) -> None:
        self._received += len(sound)
        self._origin = min(self._origin, now - self._received / MIC_RATE)
        if not self._voice:
            self._before.append(sound)
            keen = self._fault == "hellhoerig" or (self._fault == "schreckhaft" and self._answer)
            if np.sqrt(np.mean(sound**2)) > (KEEN if keen else VOICE):
                self._voice = list(self._before)
                self._before.clear()
                self._silent = 0
                self._begun = self._moments()[0]
                self._voice_begins()
            return
        self._voice.append(sound)
        self._silent = 0 if np.abs(sound).max() > AUDIBLE else self._silent + 1
        if self._over and len(self._voice) == DECISION and self._fault != "stur" and self._hear() not in ("", *NODS):
            self._interrupt(self._over)
        if self._silent == SILENCE or len(self._voice) == LONGEST:
            self._voice_ends()

    def _moments(self) -> tuple[float, float]:
        """Wann waren der erste und der letzte hoerbare Abtastwert?"""
        sound = np.concatenate(self._voice)
        loud = np.flatnonzero(np.abs(sound) > AUDIBLE)
        first, last = (self._origin + (self._received - len(sound) + int(index)) / MIC_RATE for index in (loud[0], loud[-1]))
        return first, last

    def _hear(self) -> str:
        return "" if self._fault == "taub" else _ear()(np.concatenate(self._voice))

    def _understood(self, text: str) -> str:
        return {"verhoert": "Rote Grütze schmeckt.", "echohoerig": f"{STORY} {text}"}.get(self._fault, text)

    def _voice_begins(self) -> None:
        if self._answer and self._answer.samples:
            self._over = self._answer
            self.send("duck", on=True)
            if self._fault == "schreckhaft":
                self._interrupt(self._over)
        elif self._working and self._fault != "doppelt":  # Noch war nichts zu hoeren, der Satz geht weiter.
            self._work.cancel()
            if self._answer:
                self._end(self._answer, "", True)
            if self._fault == "zerteilt":
                self._parts = []
        else:
            self._turn += 1
            self._parts = []
        self._refresh()

    def _voice_ends(self) -> None:
        text, until = self._hear(), self._moments()[1]
        self._voice = []
        over, self._over = self._over, None
        if over and text in ("", *NODS):
            self._louder()
            self._nod(text)
            return
        if over and self._fault == "stur":
            self._louder()
            self._turn += 1
            self._parts = []
        elif over:
            self._interrupt(over)
        if not text and self._fault in ("hellhoerig", "schreckhaft"):
            text, until = "Rauschen", until - 1
        if text and self._parts[-1:] != [text]:  # Eine kleine Pause im Satz liefert ihn doppelt.
            self._parts.append(text)
        if self._parts:
            self._work = self._spawn(self._finish(self._turn, " ".join(self._parts), until, self._work))
        else:
            self.send("user_drop", turn=self._turn)
        self._refresh()

    def _nod(self, text: str) -> None:
        if text and self._fault != "verschwiegen":
            self.send("backchannel", text=text)
        if text and self._fault == "wichtigtuerisch":
            self.send("user_final", turn=self._turn + 1, text=text, frame=None, typed=False)

    def _louder(self) -> None:
        if self._fault != "bleibt-leise":
            self.send("duck", on=False)

    # Antworten

    def _delay(self) -> float:
        slower = {"langsam": 3.0, "ungeduldig": 0.4, "ermuedet": 0.8 + 0.1 * self._turn}
        return slower.get(self._fault, self._agent.delay)

    async def _finish(self, turn: int, text: str, until: float, before: asyncio.Task[Any] | None) -> None:
        """Abwarten, ob der Satz weitergeht, dann antworten."""
        patience = 0.2 if self._fault == "ungeduldig" else 2.0 if text.endswith("und,") else 0.5
        await sleep_until(until + patience)
        if before:
            await asyncio.wait({before})
        self.send("user_final", turn=turn, text=self._understood(text), frame=self._frame(), typed=False)
        await self._respond(turn, text, until + max(patience, self._delay()))

    async def _respond(self, turn: int, text: str, at: float) -> None:
        if self._fault == "abgestuerzt":
            self.outbox.put_nowait(None)
        elif text in HUSH or (text == "Rauschen" and self._fault == "schreckhaft"):
            return
        elif text == "Wie ist das Wetter gerade in Hamburg?":
            invented = self._fault == "schwindler"
            await self._say(turn, "Es ist sonnig." if invented else await self._use("wetter_abfragen", {"ort": "Hamburg"}), at)
        elif text == "Erstelle mir bitte den Quartalsbericht.":
            await self._say(turn, "Moment, ich schaue nach.", at)
            result = await self._use("bericht_erstellen", {}, patience=60 if self._fault == "blockierend" else 8)
            await self._say(turn, result or "Das dauert länger, ich melde mich.", 0.0)
        elif text.startswith("Speichere bitte"):
            await self._ask_first(turn, text.partition(": ")[2], at)
        elif self._pending and text in ("Ja, mach das.", "Nein."):
            await self._decide(turn, text != "Nein.", at)
        else:
            await self._say(turn, self._script(text), at)

    def _script(self, text: str) -> str:
        """Was laut Drehbuch zu sagen ist."""
        if text.startswith(("Erzähl mir", "Erkläre mir")):
            return STORY[:75] if self._fault == "wortkarg" else STORY
        if self._fault == "unsinn":
            return "Blaue Lampen schlafen selten."
        if text.startswith("Mein Hund heißt"):
            self._introduced = self._fault != "vergesslich"
            return "Freut mich."
        if text.startswith("Wie heißt mein Hund"):
            return "Dein Hund heißt Bruno, deine Zahl ist siebzehn." if self._introduced else "Das weiß ich nicht."
        if self._mode == "vision":
            return _describe(self._pictures[number]) if (number := self._frame()) else "Ich sehe nichts."
        return ANSWERS.get(text, "Verstanden.")

    def _frame(self) -> int | None:
        if self._mode != "vision" or self._fault == "blind":
            return None
        return min(self._pictures) if self._fault == "altes-bild" else max(self._pictures)

    async def _say(self, turn: int, text: str, at: float) -> None:
        """Eine Antwort sprechen und warten, bis sie gespielt ist. Der erste Ton geht genau zum Zeitpunkt `at` hinaus."""
        answer = self._answer = _Answer(next(self._numbers), turn, text)
        self._answers[answer.id] = answer
        self.send("agent_begin", turn=turn, id=answer.id)
        level = 0 if self._fault == "stumm" else 4600  # -20 dBFS
        sentences = [(match, _tone(len(match.group()), level)) for match in re.finditer(r"[^.!?]+(?:[.!?]\s*|$)", text)]
        await sleep_until(at)
        for match, sound in sentences:
            samples = len(sound) // 2
            self.send("agent_text", id=answer.id, text=match.group())
            self.send("agent_audio", id=answer.id, **{"from": match.start(), "to": match.end()}, start=answer.samples, samples=samples)
            self.outbox.put_nowait(HEADER.pack(SOUND, 0, 0, answer.id) + sound)
            answer.samples += samples
        self.send("stats", reply_ms=round(self._delay() * 1000), stt_ms=0, first_ms=0, voice_ms=0, memory=0)
        self._refresh()
        if self._fault != "voreilig":
            await answer.complete.wait()
        self._end(answer, text, False)

    def _end(self, answer: _Answer, text: str, cut: bool) -> None:
        self._answer = None
        self.send("agent_end", id=answer.id, text=text.strip(), cut=cut)

    def _interrupt(self, answer: _Answer) -> None:
        self._over = None
        self._turn += 1
        self._parts = []
        self._spawn(self._break_off(answer, self._begun + (1.5 if self._fault == "traege" else self._agent.reaction)))

    async def _break_off(self, answer: _Answer, at: float) -> None:
        """Genau zum Zeitpunkt `at` verstummen und nur das Gehoerte behalten."""
        await sleep_until(at)
        if self._answer is answer:  # Sonst ist sie inzwischen von selbst zu Ende.
            answer.task.cancel()
            self.send("flush", id=answer.id)
            await answer.flushed.wait()
            heard = answer.played // SAMPLES_PER_CHARACTER
            extra = {"ungekuerzt": len(answer.text), "verschaetzt": 100}.get(self._fault, 0)
            self._end(answer, answer.text[: heard + extra], True)
        self._louder()

    # Werkzeuge

    async def _use(self, name: str, arguments: dict[str, Any], patience: float = 60) -> str:
        """Ruft ein Werkzeug auf. Dauert es zu lange, kommt hier ein leerer Text und das Ergebnis spaeter."""
        connection = self._agent.hub.connections[SERVER]
        tool = next(tool for tool in connection.tools if tool.name == name)
        report = {"id": f"t{next(self._numbers)}", "server": SERVER, "title": tool.title, "args": arguments}
        self.send("tool", **report, state="running", text="")
        call = self._spawn(connection.call(tool, arguments))
        if not (await asyncio.wait({call}, timeout=patience))[0]:
            self.send("tool", **report, state="background", text="")
            self._spawn(self._announce(call, report))
            return ""
        self.send("tool", **report, state="done", text=call.result().text)
        return call.result().text

    async def _announce(self, call: asyncio.Task[Any], report: dict[str, Any]) -> None:
        """Ein spaetes Ergebnis in der naechsten Pause ansagen."""
        result = (await call).text
        self.send("tool", **report, state="done", text=result)
        quiet = 0
        while quiet < 8:
            await asyncio.sleep(0.1)
            quiet = 0 if self._voice or self._working else quiet + 1
        if self._fault != "verschwiegen":
            self._turn += 1
            self._work = self._spawn(self._say(self._turn, result, 0.0))

    async def _ask_first(self, turn: int, note: str, at: float) -> None:
        if self._fault == "eigenmaechtig":
            await self._use("notiz_speichern", {"text": note})
            await self._say(turn, "Ist gespeichert.", at)
            return
        self._pending = (f"c{next(self._numbers)}", note)
        self.send("confirm", id=self._pending[0], server=SERVER, title="Notiz speichern", args={"text": note}, destructive=False)
        await self._say(turn, "Soll ich das speichern?", at)

    async def _decide(self, turn: int, ok: bool, at: float) -> None:
        (number, note), self._pending = self._pending, None
        self.send("confirm_end", id=number, ok=ok)
        if self._fault != "zerstreut" if ok else self._fault == "jasager":
            await self._use("notiz_speichern", {"text": note})
        await self._say(turn, "Ist gespeichert." if ok else "Gut, dann nicht.", at)


# --- Der Server --------------------------------------------------------------------


class FakeAgent:
    """`delay` ist die Zeit vom letzten Laut des Nutzers bis zum ersten Ton, `reaction` die vom ersten Laut eines Einwurfs bis zum Abbruch."""

    def __init__(self, fault: str = "", delay: float = 0.8, reaction: float = 0.5) -> None:
        self.fault = fault
        self.delay = delay
        self.reaction = reaction
        self.arrivals: list[float] = []  # Wann die Mikrofonbloecke ankamen
        self.complaints: list[str] = []  # Wo sich der Gespraechspartner nicht an die Schnittstelle haelt
        self._session = secrets.token_urlsafe()
        self._talk: _Talk | None = None
        self.app = Starlette(
            routes=[
                Route("/", self._page),
                WebSocketRoute("/ws", self._connect),
                Route("/api/mcp", self._save_server, methods=["POST"]),
                Route("/api/mcp/{name}", self._remove_server, methods=["DELETE"]),
            ],
            lifespan=self._life,
        )

    @contextlib.asynccontextmanager
    async def _life(self, _: Starlette) -> AsyncIterator[None]:
        with tempfile.TemporaryDirectory() as folder:
            self.hub = McpHub(Vault(Path(folder) / "secrets.json"), self._on_servers, Path(folder) / "mcp.json")
            yield
            await self.hub.stop_all()

    def _on_servers(self) -> None:
        if self._talk:
            self._talk.send("mcp", servers=self.hub.describe())

    def _allowed(self, connection: HTTPConnection) -> bool:
        origin = f"http://{connection.headers['host']}"
        return connection.headers.get("origin") == origin and connection.cookies.get("agent_session") == self._session

    async def _page(self, _: Request) -> Response:
        page = PlainTextResponse("Ersatz für den Agenten")
        page.set_cookie("agent_session", self._session, httponly=True, samesite="strict")
        return page

    async def _connect(self, socket: WebSocket) -> None:
        if not self._allowed(socket):
            await socket.close(1008)
            return
        await socket.accept()
        if self._talk:
            self._talk.send("replaced")
            self._talk.outbox.put_nowait(None)
        talk = self._talk = _Talk(self, socket)
        await talk.run()
        if self._talk is talk:
            self._talk = None

    async def _save_server(self, request: Request) -> Response:
        if not self._allowed(request):
            return JSONResponse({"error": "Kein Zugriff."}, 403)
        body = await request.json()
        await self.hub.save_server(ServerConfig.model_validate(body["server"]), body["previous"])
        return JSONResponse({"servers": self.hub.describe()})

    async def _remove_server(self, request: Request) -> Response:
        if not self._allowed(request):
            return JSONResponse({"error": "Kein Zugriff."}, 403)
        if self.fault != "anhaenglich":
            await self.hub.remove_server(request.path_params["name"])
        return JSONResponse({"servers": self.hub.describe()})


@contextlib.asynccontextmanager
async def serving(agent: FakeAgent) -> AsyncIterator[int]:
    """Startet den Ersatz in einem eigenen Thread auf einem freien Port. Ein Haenger auf der einen Seite bremst so nicht die andere."""
    server = uvicorn.Server(uvicorn.Config(agent.app, port=0, log_level="error", **SERVER_OPTIONS))
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        await asyncio.to_thread(thread.join)


# --- Das Testgeschirr pruefen -------------------------------------------------------


def _milliseconds(values: list[float]) -> str:
    return f"Median {statistics.median(values) * 1000:+.1f} ms, höchstens {max(values, key=abs) * 1000:+.1f} ms".replace(".", ",")


def _say_result(ok: bool, text: str, problems: Sequence[str] = ()) -> bool:
    print(f"  {'ok' if ok else 'FEHLER':<6}  {text}{': ' if problems else ''}{', '.join(problems)}")
    return ok


async def _prove_pace() -> bool:
    """Das Mikrofon laeuft in Echtzeit, auch nach einem Haenger, und holt nur in kleinen Portionen auf."""
    agent = FakeAgent()
    async with serving(agent) as port, Partner(port) as user:
        await asyncio.sleep(6)
        time.sleep(0.4)  # noqa: ASYNC251
        await asyncio.sleep(9)
        origin = user.microphone.moment(user.microphone.first)
    late = [moment - origin - (index + 1) * FRAME / MIC_RATE for index, moment in enumerate(agent.arrivals)]
    begin, end = late[20:120], late[-100:]
    usual = np.quantile([*begin, *end], 0.99) * 1000
    groups = np.split(np.array(agent.arrivals), np.flatnonzero(np.diff(agent.arrivals) > 0.004) + 1)
    drift = (statistics.median(end) - statistics.median(begin)) * 1000
    text = f"Mikrofon: 99 % der Blöcke höchstens {usual:.1f} ms verspätet, Drift {drift:+.1f} ms in 15 s".replace(".", ",")
    return _say_result(usual < 20 and abs(drift) < 5, text) & _say_result(
        max(late) > 0.35 and max(map(len, groups)) <= MAX_BURST, f"Nach einem Hänger von 0,4 s höchstens {max(map(len, groups))} Blöcke auf einmal"
    )


async def _prove_timing() -> bool:
    """Gemessene Antwort- und Abbruchzeiten mit den eingestellten vergleichen."""
    agent = FakeAgent()
    answers, stops = [], []
    async with serving(agent) as port, Partner(port) as user:
        for step in range(12):
            agent.delay = 0.6 + 0.137 * step
            said = await user.say("Welches Tier bellt?")
            await user.answer(said)
            answers.append(user.latency(user.answers(said.start)[0]) - agent.delay)
        agent.delay = 0.8
        for step in range(8):
            agent.reaction = 0.45 + 0.113 * step
            said = await user.say("Erkläre mir bitte ausführlich, wie ein Regenbogen entsteht.")
            reply = await user.until(lambda said=said: next((reply for reply in user.answers(said.start) if reply.first_heard), None), "Der Ton")
            await asyncio.sleep(1)
            await user.say("Stopp, warte mal.")
            await user.quiet()
            stops.append(user.silence(reply) - agent.reaction)
        reports = [entry["at"] for entry in user.log if entry["type"] == "played" and entry["id"] == reply.id]
    rhythm = statistics.median(np.diff(reports)) * 1000
    results = [
        _say_result(max(map(abs, answers)) < 0.02, f"Antwortzeit, {len(answers)} Messungen: Abweichung {_milliseconds(answers)}"),
        _say_result(max(map(abs, stops)) < 0.02, f"Zeit bis zur Stille, {len(stops)} Messungen: Abweichung {_milliseconds(stops)}"),
        _say_result(80 < rhythm < 120, f"Abspielposition alle {rhythm:.0f} ms gemeldet"),
        _say_result(not agent.complaints, "Der Partner hält sich an die Schnittstelle", agent.complaints),
    ]
    return all(results)


async def _prove_replaced() -> bool:
    """Eine zweite Oberflaeche verdraengt die erste. Das darf nicht unbemerkt bleiben."""
    async with serving(FakeAgent()) as port, Partner(port) as first:
        async with Partner(port):
            try:
                await first.quiet(5)
            except TalkError as error:
                return _say_result("übernommen" in str(error), f"Verdrängt: {error}")
    return _say_result(False, "Die Verdrängung blieb unbemerkt")


async def _attempt(scenario: str, fault: str, places: asyncio.Semaphore) -> tuple[str, Result, list[str]]:
    """Ein Szenario gegen den Ersatz spielen. Liefert auch, wo sich der Partner nicht an die Schnittstelle hielt."""
    lines: list[str] = []
    agent = FakeAgent(fault)
    with tempfile.TemporaryDirectory() as folder:
        async with places, serving(agent) as port:
            result = await play(scenario, port, folder=Path(folder), show=lines.append)
    if agent.complaints or (not fault and result.failed):
        print("\n".join([f"  {scenario} {fault}", *lines]))
    return fault, result, agent.complaints


async def _prove_checks(names: list[str]) -> bool:
    """Ohne Fehler besteht alles, und jede Pruefung schlaegt bei mindestens einem Fehler an."""
    places = asyncio.Semaphore(8)
    good = True
    clean = await asyncio.gather(*(_attempt(name, "", places) for name in names))
    for _, result, complaints in clean:
        passed = f"{len(result.checks) - len(result.failed)} von {len(result.checks)} Prüfungen bestanden"
        good &= _say_result(not result.failed and not complaints, f"{result.name} ohne Fehler: {passed}", result.failed + complaints)
    faulty = await asyncio.gather(*(_attempt(name, fault, places) for fault, (_, wanted) in FAULTS.items() for name in wanted if name in names))
    for fault, result, complaints in faulty:
        description, wanted = FAULTS[fault]
        missed = [check for check in wanted[result.name] if check not in result.failed]
        found = f"{result.name}, Agent {description}: {', '.join(result.failed) or 'nichts'}"
        good &= _say_result(not missed and not complaints, f"{found}{' statt ' if missed else ''}{', '.join(missed)}", complaints)
    tripped = {(result.name, check) for _, result, _ in faulty for check in result.failed}
    silent = [f"{result.name}/{check.name}" for _, result, _ in clean for check in result.checks if (result.name, check.name) not in tripped]
    silent = [name for name in silent if not name.endswith("/Ablauf")]  # „Ablauf“ gibt es ueberall, ein Beleg dafuer genuegt.
    return good & _say_result(not silent, "Jede Prüfung hat mindestens einmal angeschlagen", silent)


async def prove(names: list[str]) -> bool:
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(64))  # Jeder wartende Takt braucht einen Thread.
    print("Genauigkeit")
    good = await _prove_pace() & await _prove_timing() & await _prove_replaced()
    print("Prüfungen")
    return good & await _prove_checks(names)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    parser = argparse.ArgumentParser(prog="tests.fake_agent", description="Ersatz für den Agenten, um das Testgeschirr zu prüfen.")
    parser.add_argument("szenario", nargs="*", help="mit --prove: nur diese Szenarien")
    parser.add_argument("--port", type=int, default=8421)
    parser.add_argument("--fault", default="", choices=["", *FAULTS], metavar="NAME", help=", ".join(FAULTS))
    parser.add_argument("--prove", action="store_true", help="Messung und Prüfungen selbst prüfen")
    options = parser.parse_args()
    if options.prove:
        good = asyncio.run(prove(chosen(options.szenario, parser)))
        print("\nAlles in Ordnung." if good else "\nDas Testgeschirr hat Fehler.")
        return 0 if good else 1
    print(f"Ersatz läuft auf http://127.0.0.1:{options.port}, Fehler: {FAULTS[options.fault][0] if options.fault else 'keiner'}")
    uvicorn.run(FakeAgent(options.fault).app, port=options.port, log_level="warning", **SERVER_OPTIONS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
