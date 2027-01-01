"""Kuenstlicher Gespraechspartner: verhaelt sich wie der Browser, nur mit nachgebautem Mikrofon und Lautsprecher.

Alle Zeitpunkte sind Sekunden von `time.perf_counter()`. Anfang und Ende jedes gesprochenen Satzes und jeder gehoerten
Antwort sind auf den Abtastwert genau bekannt, daraus entstehen die Messwerte.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import re
import struct
import sys
import threading
import time
import zlib
from collections import deque
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import soundfile as sf
import soxr
from PIL import Image
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from agent.paths import MODELS, ROOT

MIC_RATE = 16000
SPEAKER_RATE = 48000
RATIO = SPEAKER_RATE // MIC_RATE
FRAME = 512  # 32 ms je Mikrofonblock
MAX_BURST = 3  # Hoechstens so viele Bloecke auf einmal, auch nach einem Haenger
AUDIBLE = 10 ** (-45 / 20)  # Ab diesem Pegel gilt ein Abtastwert als hoerbar.
VOICE_LEVEL = 10 ** (-24 / 20)
DUCKED = 0.22  # Wie im Browser
REPORT_SECONDS = 0.09  # Im Takt des Mikrofons werden daraus rund 100 ms.
LOADING_SECONDS = 240

HEADER = struct.Struct("<BBHI")  # Art, Spur, 0, Nummer
SOUND, PICTURE = 1, 2


class TalkError(Exception):
    """Das Gespraech ist nicht moeglich oder abgerissen. Der Text ist fuer Menschen gedacht."""


class NoAgent(TalkError):
    pass


async def sleep_until(moment: float) -> None:
    """Auf etwa eine Millisekunde genau warten. asyncio.sleep kommt unter Windows bis zu 16 ms zu spaet."""
    while (left := moment - time.perf_counter()) > 0:
        await asyncio.to_thread(time.sleep, left)


# --- Stimme des Nutzers -------------------------------------------------------

_FOLDER = ROOT / "tests" / "audio" / "user"
_PAUSE = re.compile(r"\[pause ([\d.]+)\]")
_ASCII = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
_ONE_BY_ONE = threading.Lock()


def compose(what: str | Path) -> tuple[np.ndarray, list[tuple[int, int]]]:
    """Text oder Tondatei als Abtastwerte mit 16 kHz, dazu die Grenzen der Denkpausen."""
    if isinstance(what, Path):
        audio, rate = sf.read(what, dtype="float32", always_2d=True)
        return _trim(soxr.resample(audio.mean(axis=1), rate, MIC_RATE)), []
    parts = _PAUSE.split(what)  # Text und Dauer wechseln sich ab.
    pieces, pauses, length = [], [], 0
    for index, part in enumerate(parts):
        if index % 2:
            piece = np.zeros(round(float(part) * MIC_RATE), np.float32)
            pauses.append((length, length + len(piece)))
        else:
            text = part.strip()
            if index + 1 < len(parts) and text[-1] not in ".,!?":
                text += ","  # Vor einer Denkpause bleibt die Stimme oben.
            piece = sentence(text)
        pieces.append(piece)
        length += len(piece)
    return np.concatenate(pieces), pauses


@cache
def sentence(text: str) -> np.ndarray:
    """Gesprochener Satz. Er wird nur einmal erzeugt und liegt danach als WAV bereit."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower().translate(_ASCII)).strip("-")[:48]
    file = _FOLDER / f"{slug}-{zlib.crc32(text.encode()):08x}.wav"
    with _ONE_BY_ONE:
        if not file.exists():
            _FOLDER.mkdir(parents=True, exist_ok=True)
            audio = _trim(_mhm() if text == "Mhm." else _piper(text))
            with sf.SoundFile(file, "w", MIC_RATE, 1, "PCM_16") as wav:
                wav.title = text
                wav.write(audio)
    return sf.read(file, dtype="float32")[0]


def _trim(audio: np.ndarray) -> np.ndarray:
    """Einheitliche Lautstaerke und keine Stille am Rand, damit Anfang und Ende der Stimme genau feststehen."""
    voiced = audio[np.abs(audio) > 0.1 * np.abs(audio).max()]
    audio = audio * (VOICE_LEVEL / np.sqrt(np.mean(voiced**2)))
    loud = np.flatnonzero(np.abs(audio) > AUDIBLE)
    return audio[loud[0] : loud[-1] + 1]


@cache
def _voice() -> Any:
    from piper_tts import PiperVoice

    return PiperVoice.load(next((MODELS / "tts" / "piper").glob("*thorsten*.onnx")))


def _piper(text: str) -> np.ndarray:
    audio = np.concatenate([part.audio_float_array for part in _voice().synthesize(text)])
    return soxr.resample(audio, _voice().config.sample_rate, MIC_RATE)


def _mhm() -> np.ndarray:
    """Piper spricht „Mhm“ so aus, dass keine Spracherkennung es versteht. Kartoffel summt es aus einzelnen Lauten."""
    import onnxruntime

    folder = MODELS / "tts" / "kartoffel-nano"
    sys.path.append(str(folder / "src"))
    from tiny_voca.text import BOS, EOS, SYMBOL_TO_ID

    load = lambda name: onnxruntime.InferenceSession(folder / "onnx" / name, providers=["CPUExecutionProvider"])  # noqa: E731
    one = lambda value, kind: np.array([value], kind)  # noqa: E731
    speakers = json.loads((folder / "config.json").read_text(encoding="utf-8"))["speakers"]
    mel, pitch, voiced, _ = load("acoustic.onnx").run(None, {
        "tokens": one([SYMBOL_TO_ID[sound] for sound in (BOS, "m", "h", "m", ".", EOS)], np.int64),
        "stress": one([0, 0, 0, 1, 0, 0], np.int64), "speaker": one(speakers.index("m10"), np.int64), "emotion": one(0, np.int64),
        "strength": one(1.0, np.float32), "speed": one(1.0, np.float32), "noise_scale": one(1.0, np.float32),
    })  # fmt: skip
    audio = load("vocoder.onnx").run(None, {"mel": mel, "f0": pitch, "uv": voiced})[0][0]
    return soxr.resample(audio, 24000, MIC_RATE)


# --- Was gesagt und gehoert wurde ---------------------------------------------


@dataclass(frozen=True)
class Utterance:
    """Satz des Nutzers. `start` und `end` sind der erste und der letzte Laut."""

    text: str
    start: float
    end: float
    pauses: list[tuple[float, float]] = field(default_factory=list)


@dataclass
class Reply:
    """Antwort des Agenten, so wie sie am Lautsprecher ankam. Tonmengen in Abtastwerten."""

    id: int
    turn: int | None
    began: float
    text: str = ""  # Alles, was der Agent sagen wollte
    final: str | None = None  # Endgueltiger Text, solange die Antwort laeuft None
    cut: bool = False
    spans: list[dict[str, Any]] = field(default_factory=list)
    received: int = 0
    played: int = 0
    reported: int = 0
    flushed: bool = False
    first_heard: float | None = None
    last_heard: float | None = None

    def heard_characters(self) -> int:
        """Bis zu welchem Zeichen war die Antwort zu hoeren? Innerhalb eines Stuecks wird gleichmaessig verteilt."""
        heard = 0
        for span in self.spans:
            share = (self.played - span["start"]) / max(1, span["samples"])
            if share > 0:
                heard = span["from"] + round(min(1.0, share) * (span["to"] - span["from"]))
        return heard


# --- Mikrofon und Lautsprecher --------------------------------------------------


def _pcm(audio: np.ndarray) -> bytes:
    return np.clip(audio * 32768, -32768, 32767).astype(np.int16).tobytes()


def _floats(pcm: bytes | bytearray) -> np.ndarray:
    return np.frombuffer(pcm, np.int16).astype(np.float32) / 32768


class Loudspeaker:
    """Spielt Antworten lueckenlos in Echtzeit. Vor jeder Aenderung wird bis zum aktuellen Abtastwert weitergerechnet."""

    def __init__(self, start: float) -> None:
        self.start = start
        self.position = 0
        self.gain = 1.0
        self.recording = bytearray()
        self._queue: deque[tuple[Reply, np.ndarray]] = deque()
        self._aside = np.zeros(0, np.float32)

    @property
    def empty_at(self) -> float:
        """Wann ist alles gespielt, was bisher da ist?"""
        waiting = sum(len(samples) for _, samples in self._queue)
        return self.start + (self.position + waiting) / SPEAKER_RATE if waiting else float("inf")

    def feed(self, reply: Reply, samples: np.ndarray) -> None:
        reply.received += len(samples)
        self._queue.append((reply, samples))

    def feed_aside(self, samples: np.ndarray) -> None:
        """Zuhoerlaute laufen neben den Antworten her."""
        self._aside = np.concatenate([self._aside, samples])

    def flush(self, reply: Reply) -> None:
        """Verwirft den Rest der Antwort. Danach ist die Wiedergabe wieder normal laut."""
        self._queue = deque(entry for entry in self._queue if entry[0] is not reply)
        self.gain = 1.0

    def advance(self, now: float) -> None:
        count = int((now - self.start) * SPEAKER_RATE) - self.position
        if count <= 0:
            return
        block = np.zeros(count, np.float32)
        filled = 0
        while self._queue and filled < count:
            reply, samples = self._queue.popleft()
            part = samples[: count - filled] * self.gain
            block[filled : filled + len(part)] = part
            self._track(reply, part, self.position + filled)
            filled += len(part)
            if len(part) < len(samples):
                self._queue.appendleft((reply, samples[len(part) :]))
        aside, self._aside = self._aside[:count], self._aside[count:]
        block[: len(aside)] += aside
        self.recording += _pcm(block)
        self.position += count

    def _track(self, reply: Reply, part: np.ndarray, begin: int) -> None:
        reply.played += len(part)
        loud = np.flatnonzero(np.abs(part) > AUDIBLE)
        if len(loud):
            if reply.first_heard is None:
                reply.first_heard = self.start + (begin + int(loud[0])) / SPEAKER_RATE
            reply.last_heard = self.start + (begin + int(loud[-1])) / SPEAKER_RATE

    def heard(self, begin: float, end: float) -> bool:
        """War zwischen diesen Zeitpunkten etwas zu hoeren?"""
        first, last = (int((moment - self.start) * SPEAKER_RATE) for moment in (begin, end))
        return bool(np.any(np.abs(_floats(self.recording[2 * first : 2 * last])) > AUDIBLE))

    def echo(self, first: int, count: int) -> np.ndarray:
        """Schon Gespieltes mit 16 kHz. Ein Rand auf beiden Seiten sorgt dafuer, dass die Stuecke nahtlos aneinanderpassen."""
        margin = 80
        window = np.zeros((count + 2 * margin) * RATIO, np.float32)
        begin = (first - margin) * RATIO
        missing = min(len(window), max(0, -begin))
        played = _floats(self.recording[2 * (begin + missing) : 2 * (begin + len(window))])
        window[missing : missing + len(played)] = played
        return soxr.resample(window, SPEAKER_RATE, MIC_RATE)[margin : margin + count]


class Microphone:
    """Liefert fortlaufend Bloecke von 32 ms: Stimme, Rauschen und auf Wunsch das Echo des Lautsprechers."""

    def __init__(self, speaker: Loudspeaker, noise_db: float, echo_db: float | None, echo_delay: float) -> None:
        self.noise_db = noise_db
        self.echo_db = echo_db
        self.recording = bytearray()
        self.first = 0  # Mit diesem Abtastwert ging das Mikrofon auf.
        self._speaker = speaker
        self._echo_delay = round(echo_delay * MIC_RATE)
        self._position = 0
        self._voices: deque[tuple[int, np.ndarray]] = deque()
        self._random = np.random.default_rng(1)

    def moment(self, index: int) -> float:
        return self._speaker.start + index / MIC_RATE

    @property
    def due(self) -> float:
        """Wann ist der naechste Block vollstaendig aufgenommen?"""
        return self.moment(self._position + FRAME)

    def open(self, now: float) -> None:
        self.first = self._position = int((now - self._speaker.start) * MIC_RATE)

    def say(self, samples: np.ndarray, now: float) -> int:
        """Ab jetzt sprechen, bei Bedarf erst nach dem vorigen Satz. Liefert die Nummer des ersten Abtastwerts."""
        first = int((now - self._speaker.start) * MIC_RATE)
        if self._voices:
            first = max(first, self._voices[-1][0] + len(self._voices[-1][1]))
        self._voices.append((first, samples))
        return first

    def record(self) -> bytes:
        begin, end = self._position, self._position + FRAME
        block = self._random.standard_normal(FRAME) * 10 ** (self.noise_db / 20)
        for first, samples in self._voices:
            low, high = max(begin, first), min(end, first + len(samples))
            if low < high:
                block[low - begin : high - begin] += samples[low - first : high - first]
        while self._voices and self._voices[0][0] + len(self._voices[0][1]) <= end:
            self._voices.popleft()
        if self.echo_db is not None:
            block += self._speaker.echo(begin - self._echo_delay, FRAME) * 10 ** (self.echo_db / 20)
        self._position = end
        pcm = _pcm(block)
        self.recording += pcm
        return pcm


@cache
def _jpeg(file: Path, width: int) -> bytes:
    with Image.open(file) as image:
        picture = image.convert("RGB").resize((width, round(image.height * width / image.width)))
    data = io.BytesIO()
    picture.save(data, "JPEG", quality=85)
    return data.getvalue()


# --- Der Gespraechspartner --------------------------------------------------------


HAS_HISTORY = (
    "Dieser Test löscht den Verlauf des Agenten, und dort steht schon etwas. Starte den Agenten dafür mit --notizen und einem leeren Ordner. "
    "Darf der Verlauf wirklich weg, gib --verlauf-loeschen an."
)


class Partner:
    """Verbindet sich wie die Oberflaeche mit dem Agenten, spricht, hoert zu und schreibt alles mit.

    `echo_db` mischt das Gehoerte so viel leiser ins Mikrofon, `noise_db` ist der Pegel des Grundrauschens in dBFS.
    """

    may_forget = False  # Einen vorhandenen Verlauf loescht er nur auf Wunsch.

    def __init__(self, port: int = 8420, *, echo_db: float | None = None, echo_delay: float = 0.08, noise_db: float = -70.0) -> None:
        self.origin = f"http://127.0.0.1:{port}"
        self.start = time.perf_counter()
        self.speaker = Loudspeaker(self.start)
        self.microphone = Microphone(self.speaker, noise_db, echo_db, echo_delay)
        self.picture: Path | None = None  # Was die Kamera gerade sieht
        self.frames: dict[int, str] = {}  # Bildnummer und Dateiname
        self.phase = "off"
        self.mode = "voice"
        self.has_sound = False  # Mikrofon und Stimme sind hier, nicht an einem anderen Geraet.
        self.settings: dict[str, Any] = {}
        self.log: list[dict[str, Any]] = []
        self.replies: dict[int, Reply] = {}
        self.utterances: list[Utterance] = []
        self.violations: list[str] = []  # Wo sich der Agent nicht an die Schnittstelle haelt
        self.lag = 0.0  # Groesste Verspaetung eines Mikrofonblocks in Sekunden
        self._reported_at = 0.0
        self._failure: BaseException | None = None
        self._news = asyncio.Event()
        self._tasks: set[asyncio.Task[None]] = set()
        self._filming: asyncio.Task[None] | None = None

    # Verbindung

    async def __aenter__(self) -> Partner:
        async with contextlib.AsyncExitStack() as stack:
            await self._connect(stack)
            self._stack = stack.pop_all()
        return self

    async def __aexit__(self, *_: object) -> None:
        try:
            with contextlib.suppress(TalkError):
                await self._leave()
        finally:
            await self._stack.aclose()

    async def _connect(self, stack: contextlib.AsyncExitStack[Any]) -> None:
        browser = httpx.AsyncClient(base_url=self.origin, headers={"Origin": self.origin}, trust_env=False, timeout=60)
        self._http = await stack.enter_async_context(browser)
        try:
            (await self._http.get("/")).raise_for_status()
        except httpx.TransportError as error:
            raise NoAgent(f"Unter {self.origin} antwortet kein Agent.") from error
        except httpx.HTTPStatusError as error:
            raise TalkError(f"Die Startseite meldet HTTP {error.response.status_code}.") from error
        cookie = f"agent_session={self._http.cookies.get('agent_session')}"
        address = self.origin.replace("http", "ws", 1) + "/ws?role=full&api=2"
        socket = connect(address, origin=self.origin, additional_headers={"Cookie": cookie}, proxy=None, max_size=None)
        try:
            self._socket = await stack.enter_async_context(socket)
        except InvalidStatus as error:
            raise TalkError(f"Der Agent lehnt die Verbindung ab: HTTP {error.response.status_code}.") from error
        stack.push_async_callback(self._stop_tasks)
        self._spawn(self._listen())
        await self._prepare()

    async def _prepare(self) -> None:
        """Gespraech beginnen: Modelle laden lassen, Mikrofon oeffnen und alles Bisherige vergessen, auch eine Begruessung."""
        if (await self.wait_for("hello"))["turns"] and not self.may_forget:
            raise TalkError(HAS_HISTORY)
        self._mode_before = self.mode
        if self.phase in ("off", "error") or not self.has_sound:  # Laeuft das Gespraech an einem anderen Geraet, kommt der Ton damit hierher.
            await self.send("start")
        await self.until(lambda: self.phase not in ("off", "loading", "error"), "Die Bereitschaft des Agenten", LOADING_SECONDS)
        await self.send("mic", on=True)
        self.microphone.open(time.perf_counter())
        self._spawn(self._run_sound())
        await self.set_mode("voice")
        await self.send("forget")
        await self.quiet(timeout=10)

    async def _leave(self) -> None:
        """Nichts zuruecklassen: alten Modus einstellen, Verlauf loeschen und damit auch eine laufende Antwort beenden."""
        await self.set_mode(self._mode_before)
        await self.send("forget")
        await self.quiet(0.2, timeout=5)

    def _spawn(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._stopped)
        return task

    def _stopped(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()):
            self._failure = self._failure or error
            self._pulse()

    async def _stop_tasks(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # Handeln

    async def send(self, kind: str, **fields: Any) -> None:
        self._note("out", {"type": kind, **fields})
        await self._transmit(json.dumps({"type": kind, **fields}, ensure_ascii=False))

    async def _transmit(self, data: str | bytes) -> None:
        try:
            await self._socket.send(data)
        except ConnectionClosed as error:
            raise TalkError("Der Agent hat die Verbindung beendet.") from error

    async def api(self, method: str, path: str, body: Any = None) -> Any:
        """Aufruf der MCP-Verwaltung."""
        try:
            answer = await self._http.request(method, path, json=body, headers={"Content-Type": "application/json"})
        except httpx.TransportError as error:
            raise TalkError(f"{method} {path} blieb ohne Antwort.") from error
        if answer.is_error:
            raise TalkError(f"{method} {path} meldet HTTP {answer.status_code}: {answer.text[:300]}")
        return answer.json()

    async def set_mode(self, mode: str) -> None:
        if self.mode != mode:
            await self.send("mode", mode=mode)
            await self.until(lambda: self.mode == mode, f"Der Modus „{mode}“", 10)

    async def say(self, what: str | Path, wait: bool = True) -> Utterance:
        """Spricht ins Mikrofon. `[pause 0.9]` im Text ist eine Denkpause von 0,9 Sekunden."""
        samples, pauses = await asyncio.to_thread(compose, what)
        first = self.microphone.say(samples, time.perf_counter())
        moment = lambda index: self.microphone.moment(first + index)  # noqa: E731
        text = " ".join(_PAUSE.sub("", str(what)).split())
        said = Utterance(text, moment(0), moment(len(samples) - 1), [(moment(begin), moment(end)) for begin, end in pauses])
        self._remember(said, "say")
        if wait:
            await sleep_until(said.end)
        return said

    async def write(self, text: str) -> Utterance:
        """Tippt einen Satz."""
        now = time.perf_counter()
        said = Utterance(text, now, now)
        self._remember(said, "write")
        await self.send("text", text=text)
        return said

    def _remember(self, said: Utterance, kind: str) -> None:
        self.utterances.append(said)
        self._note("user", {"type": kind, "text": said.text, "seconds": round(said.end - said.start, 3)}, said.start)

    # Warten und nachsehen

    async def until[T](self, condition: Callable[[], T], what: str, timeout: float = 30) -> T:
        """Wartet, bis `condition` etwas Wahres liefert. `what` steht in der Fehlermeldung."""
        end = time.perf_counter() + timeout
        while not (found := condition()):
            if self._failure:
                raise self._failure
            if time.perf_counter() > end:
                raise TalkError(f"{what} blieb aus ({timeout:.0f} s gewartet).")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._news.wait(), 0.1)
        return found

    def messages(self, kind: str, after: float = 0.0, **fields: Any) -> list[dict[str, Any]]:
        """Nachrichten des Agenten seit `after`, deren Felder zu `fields` passen."""
        return [
            entry
            for entry in self.log
            if entry["dir"] == "in" and entry["type"] == kind and entry["at"] >= after
            and all(entry.get(name) == value for name, value in fields.items())
        ]  # fmt: skip

    async def wait_for(self, kind: str, after: float = 0.0, timeout: float = 30, **fields: Any) -> dict[str, Any]:
        return (await self.until(lambda: self.messages(kind, after, **fields), f"Die Nachricht „{kind}“", timeout))[0]

    @property
    def busy(self) -> bool:
        return self.phase != "listening" or any(reply.final is None for reply in self.replies.values())

    async def quiet(self, seconds: float = 0.5, timeout: float = 120) -> None:
        """Wartet, bis der Agent `seconds` lang nur zuhoert."""
        since = time.perf_counter()

        def calm() -> bool:
            nonlocal since
            now = time.perf_counter()
            if self.busy:
                since = now
            return now - since >= seconds

        await self.until(calm, "Ein ruhiger Moment", timeout)

    async def answer(self, said: Utterance, timeout: float = 60) -> str:
        """Hoert sich die ganze Antwort auf einen Satz an und liefert ihren Text."""
        await self.until(lambda: self.answers(said.start), "Eine Antwort", timeout)
        await self.quiet()
        return self.answer_text(said.start)

    def answers(self, after: float) -> list[Reply]:
        """Alle Antworten, die nach `after` begonnen haben. Leere, also zurueckgezogene, zaehlen nicht."""
        return [reply for reply in self.replies.values() if reply.began >= after and reply.final != ""]

    def answer_text(self, after: float) -> str:
        """Alles, was der Agent seit `after` gesagt hat."""
        return " ".join((reply.text if reply.final is None else reply.final).strip() for reply in self.answers(after))

    def latency(self, reply: Reply) -> float | None:
        """Sekunden vom letzten Laut des Nutzers bis zum ersten hoerbaren Ton. Negativ, wenn der Agent ins Wort faellt."""
        before = [said for said in self.utterances if reply.first_heard is not None and said.start < reply.first_heard]
        return reply.first_heard - before[-1].end if before else None

    def silence(self, reply: Reply) -> float | None:
        """Sekunden vom ersten Laut des Einwurfs bis zur Stille, falls die Antwort unterbrochen wurde."""
        if not reply.flushed or reply.first_heard is None:
            return None
        during = [said for said in self.utterances if reply.first_heard < said.start <= reply.last_heard]
        return reply.last_heard - during[-1].start if during else None

    # Empfangen

    async def _listen(self) -> None:
        with contextlib.suppress(ConnectionClosed):
            async for data in self._socket:
                now = time.perf_counter()
                if isinstance(data, bytes):
                    self._hear(data, now)
                else:
                    await self._understand(json.loads(data), now)
                self._pulse()
        raise TalkError("Der Agent hat die Verbindung beendet.")

    def _hear(self, data: bytes, now: float) -> None:
        kind, lane, _, number = HEADER.unpack_from(data)
        if kind != SOUND or len(data) % 2:
            self.violations.append(f"Unbekannte Binärnachricht der Art {kind} mit {len(data)} Byte")
            return
        samples = _floats(data[HEADER.size :])
        self._note("in", {"type": "sound", "id": number, "lane": lane, "samples": len(samples)}, now)
        self.speaker.advance(now)
        reply = self.replies.get(number)
        if lane:
            self.speaker.feed_aside(samples)
        elif reply is None or reply.final is not None:
            self.violations.append(f"Ton für die Antwort {number}, die nicht läuft")
        elif not reply.flushed:
            self.speaker.feed(reply, samples)

    async def _understand(self, message: dict[str, Any], now: float) -> None:
        self._note("in", message, now)
        try:
            match message["type"]:
                case "hello":
                    self.phase, self.mode, self.settings = message["phase"], message["mode"], message["settings"]
                    self.has_sound = message["devices"]["holder"] == message["you"]["device"]
                case "sound":
                    self.has_sound = message["on"]
                    if not self.has_sound:
                        raise TalkError("Ein anderes Gerät hat den Ton übernommen.")
                case "phase":
                    self.phase = message["phase"]
                    if self.phase == "error":
                        raise TalkError(f"Der Agent meldet einen Fehler: {message['detail']}")
                case "mode":
                    self.mode = message["mode"]
                case "cleared":  # Mit dem Verlauf verschwindet auch eine laufende Antwort.
                    for reply in self.replies.values():
                        if reply.final is None:
                            reply.final, reply.cut = "", True
                case "replaced":
                    raise TalkError("Eine andere Oberfläche hat die Verbindung übernommen.")
                case "notice" if message["level"] == "error":
                    self.violations.append(f"Fehlermeldung „{message['text']}“")
                case "duck":
                    self.speaker.advance(now)
                    self.speaker.gain = DUCKED if message["on"] else 1.0
                case "camera":
                    if self._filming:
                        self._filming.cancel()
                    self._filming = self._spawn(self._film(message["width"])) if message["on"] else None
                case "agent_begin":
                    self.replies[message["id"]] = Reply(message["id"], message["turn"], now)
                case "agent_text" | "agent_audio" | "agent_end" | "flush" as kind:
                    if reply := self.replies.get(message["id"]):
                        await self._follow(reply, kind, message, now)
                    else:
                        self.violations.append(f"„{kind}“ für die unbekannte Antwort {message['id']}")
        except KeyError as error:
            raise TalkError(f"In der Nachricht {message} fehlt das Feld {error}.") from error

    async def _follow(self, reply: Reply, kind: str, message: dict[str, Any], now: float) -> None:
        """Eine laufende Antwort geht weiter, wird abgebrochen oder ist zu Ende."""
        if kind == "agent_text":
            reply.text += message["text"]
        elif kind == "agent_audio":
            reply.spans.append({name: message[name] for name in ("from", "to", "start", "samples")})
        elif kind == "flush":
            self.speaker.advance(now)
            self.speaker.flush(reply)
            reply.flushed = True
            reply.reported = reply.played
            await self.send("flushed", id=reply.id, samples=reply.played)
        else:
            reply.final, reply.cut = message["text"], message["cut"]
            if not reply.cut and reply.reported < reply.received:
                self.violations.append(f"Die Antwort {reply.id} endete, bevor alles gespielt war")
            if not reply.cut and any(span["start"] + span["samples"] > reply.received for span in reply.spans):
                self.violations.append(f"Für die Antwort {reply.id} wurde mehr Ton angekündigt als geschickt")

    # Laufende Arbeiten

    async def _run_sound(self) -> None:
        """Takt fuer Mikrofon und Lautsprecher. Er folgt festen Zeitpunkten, deshalb laeuft auf Dauer nichts auseinander."""
        while True:
            await sleep_until(min(self.microphone.due, self.speaker.empty_at))
            now = time.perf_counter()
            self.speaker.advance(now)
            await self._report(now)
            self.lag = max(self.lag, now - self.microphone.due)
            for _ in range(MAX_BURST):
                if self.microphone.due > now:
                    break
                await self._transmit(HEADER.pack(SOUND, 0, 0, 0) + self.microphone.record())
            else:
                await sleep_until(now + FRAME / MIC_RATE / 2)  # Nach einem Haenger in kleinen Portionen aufholen
            self._pulse()

    async def _report(self, now: float) -> None:
        for reply in list(self.replies.values()):
            if reply.played > reply.reported and (reply.played == reply.received or now - self._reported_at >= REPORT_SECONDS):
                reply.reported = reply.played
                self._reported_at = now
                await self.send("played", id=reply.id, samples=reply.played)

    async def _film(self, width: int) -> None:
        while True:
            if self.picture:
                image = await asyncio.to_thread(_jpeg, self.picture, width)
                number = len(self.frames) + 1
                self.frames[number] = self.picture.name
                self._note("out", {"type": "frame", "number": number, "picture": self.picture.name})
                await self._transmit(HEADER.pack(PICTURE, 0, 0, number) + image)
            await asyncio.sleep(0.5)

    # Mitschrift

    def _note(self, direction: str, message: dict[str, Any], at: float | None = None) -> None:
        self.log.append({"at": at or time.perf_counter(), "dir": direction, **message})

    def _pulse(self) -> None:
        self._news.set()
        self._news = asyncio.Event()

    def save(self, file: Path) -> None:
        """Schreibt das Gespraech als WAV (links Mikrofon, rechts Lautsprecher) und alle Nachrichten als JSONL."""
        file.parent.mkdir(parents=True, exist_ok=True)
        left = soxr.resample(_floats(self.microphone.recording), MIC_RATE, SPEAKER_RATE)
        right = _floats(self.speaker.recording[2 * RATIO * self.microphone.first :])[: len(left)]
        sound = np.zeros((len(left), 2), np.float32)
        sound[:, 0] = left
        sound[: len(right), 1] = right
        sf.write(file.with_suffix(".wav"), sound, SPEAKER_RATE)
        origin = self.microphone.moment(self.microphone.first)
        with file.with_suffix(".jsonl").open("w", encoding="utf-8") as lines:
            for entry in sorted(self.log, key=lambda entry: entry["at"]):
                shown = {name: value for name, value in entry.items() if name != "at"}
                lines.write(json.dumps({"t": round(entry["at"] - origin, 4)} | shown, ensure_ascii=False) + "\n")
            for reply in self.replies.values():
                measured = {"type": "measured", "id": reply.id, "latency": self.latency(reply), "silence": self.silence(reply)}
                lines.write(json.dumps(measured, ensure_ascii=False) + "\n")
