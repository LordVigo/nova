"""Eine Antwort des Agenten. Sie wird schon gesprochen, waehrend sie noch entsteht, und merkt sich, was davon zu hoeren war."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import numpy as np

from .memory import Entry
from .sounds import Moment
from .speakable import Chunker
from .tts import CHARS, RATE, Flow

if TYPE_CHECKING:
    from .tools import Order

log = logging.getLogger("agent.reply")

SCARCE = 0.5  # Sekunden: Hat das Geraet weniger Ton vorraetig, geht vom naechsten Stueck der Anfang schon hinaus, waehrend der Rest noch entsteht.
LOW = 0.25  # Spaetestens bei so wenig Vorrat folgt, was vom Rest da ist.
BEGINNING = 0.8  # Anteil am Text, der einem Anfang hoechstens zugeschrieben wird. Wie lang das ganze Stueck wird, weiss dann noch niemand.
GRACE = 3.0  # So lange nach dem erwarteten Ende gilt eine Antwort als gehoert, auch wenn der Browser nichts meldet.

type Send = Callable[[dict[str, Any], np.ndarray | None], None]


@dataclass(frozen=True)
class Piece:
    begin: int  # Zeichen im Text
    end: int
    start: int  # Abtastwerte im Ton
    samples: int
    chunk: tuple[int, int]  # Das ganze Stueck Text, zu dem es gehoert. Eine Pause gehoert zu dem davor.


class Reply:
    def __init__(
        self, number: int, turn: int, send: Send, say: Callable[[str], Awaitable[np.ndarray]],
        begin: Callable[[str], Flow | None] = lambda _: None, pause: Callable[[str], float] = lambda _: 0.0,
    ) -> None:  # fmt: skip
        """`say` spricht ein ganzes Stueck. `begin` liefert es in Teilen, falls das geht. `pause`: So viele Sekunden Stille folgen darauf."""
        self.number = number
        self.turn = turn
        self.entries: list[Entry] = []  # Was diese Runde zum Verlauf beitraegt, ohne den gesprochenen Text.
        self.text = ""
        self.samples = 0
        self.played = 0
        self.complete = False  # Text und Ton sind fertig, es wird nur noch abgespielt.
        self.first_sound: float | None = None
        self.released = asyncio.Event()  # Der Nutzer ist fertig, die Antwort darf heraus.
        self.over = asyncio.Event()  # Zu Ende gespielt oder abgebrochen.
        self.flushed = asyncio.Event()  # Nur offen, solange ein Geraet auf `flush` noch melden muss, wie weit es kam.
        self.flushed.set()
        self.writer: asyncio.Task[None] | None = None
        self.muse: tuple[dict[str, Any], list[dict[str, Any]]] | None = None  # Anweisungen und Werkzeuge, mit denen Muse antwortet. None: Gemma antwortet.
        self.first_ms = self.voice_ms = 0  # Messwerte fuer die Anzeige
        self.shortened = False  # Ein Satz fehlt, weil er nicht stimmte.
        self.announced = False  # Das Programm hat schon gesagt, was gestellt ist. Das Modell soll es nicht wiederholen.
        self.finished = False  # Es ist alles gesagt, das Modell muss nicht noch einmal gefragt werden.
        self.order: Order | None = None  # Im Agent-Modus der Auftrag, an dem sie arbeitet
        self.ahead = False  # Der naechste Schritt ist schon angesagt.
        self.closed = False  # Mehr Text kommt nicht.
        self.bridged = -math.inf  # Da sagte Nova zuletzt, dass sie noch dabei ist.
        self.moment = Moment()  # Ob ein Laut dazu passt
        self.uttered = ""  # Mit diesem Laut beginnt sie.

        self._send = send
        self._say, self._begin, self._pause = say, begin, pause
        self._held: list[tuple[dict[str, Any], np.ndarray | None]] | None = []  # Zurueckgehaltenes, None: alles geht sofort hinaus.
        self._unheard = False  # Es ist niemand da, der sie hoeren koennte.
        self._lead = 0  # Bis zu diesem Zeichen ist es nur Einleitung, etwa „Ich sehe kurz nach“. Die Antwort selbst kommt erst danach.
        self._pieces: list[Piece] = []
        self._sound: list[np.ndarray] = []
        self._asides: list[tuple[int, int]] = []
        self._chunker = Chunker()
        self._chunks: asyncio.Queue[tuple[str, str] | np.ndarray | None] = asyncio.Queue()  # Text und was davon zu sprechen ist, oder ein Laut
        self._until = math.inf  # Kommt sie erst spaeter heraus, dann ohne den Laut.
        self._voice = asyncio.create_task(self._speak())
        self._progress = asyncio.get_running_loop().time()

    # --- Schreiben und sprechen

    def utter(self, name: str, sound: np.ndarray, until: float = math.inf) -> None:
        """Ein Laut ganz am Anfang. Er hat keinen Text, also kommt von ihm auch nichts ins Gedaechtnis."""
        self.uttered, self._until = name, until
        self._chunks.put_nowait(sound)

    def write(self, text: str, whole: bool = False, spoken: str | None = None) -> None:
        """`whole`: Der Text ist schon ein Stueck, das sich so sprechen laesst. `spoken`: nur das davon, denn fuer den Anfang steht ein Laut."""
        if not self.text:
            text = text.lstrip()
        if text:
            self.text += text
            self._show({"type": "agent_text", "id": self.number, "text": text})
            if whole:
                self._end_chunk()
                self._chunks.put_nowait((text, text if spoken is None else spoken))
                return
            for chunk in self._chunker.feed(text):
                self._chunks.put_nowait((chunk, chunk))

    def pause(self) -> None:
        """Gleich entsteht eine Pause, etwa durch ein Werkzeug: alles bisher Geschriebene schon sprechen."""
        if self.text and not self.text[-1].isspace():
            self.write(" ")
        self._end_chunk()
        self._lead = len(self.text)

    def aside(self, text: str) -> None:
        """Bemerkung des Programms: zu hoeren und zu lesen, aber nicht Teil dessen, was das Modell gesagt hat."""
        self.pause()
        begin = len(self.text)
        self.text += text + " "
        self._lead = len(self.text)
        self._asides.append((begin, self._lead))
        self._show({"type": "agent_text", "id": self.number, "text": text + " "})
        self._chunks.put_nowait((text + " ", text + " "))

    def close(self) -> None:
        """Mehr Text kommt nicht."""
        self.closed = True
        self._end_chunk()
        self._chunks.put_nowait(None)

    def _end_chunk(self) -> None:
        for chunk in self._chunker.flush():
            self._chunks.put_nowait((chunk, chunk))
        self._chunker = Chunker()

    async def _speak(self) -> None:
        end, chunk, pause = 0, (0, 0), 0.0
        while (item := await self._chunks.get()) is not None:
            if isinstance(item, np.ndarray):
                if self.uttered:  # Sonst ist es dafuer schon zu spaet.
                    self._add(item, 0, 0, (0, 0))
                continue
            text, spoken = item
            asked, at, end = asyncio.get_running_loop().time(), end, end + len(text)
            first = True
            try:
                async for sound, length in self._parts(text, spoken):
                    self.voice_ms = self.voice_ms or int((asyncio.get_running_loop().time() - asked) * 1000)
                    if not len(sound):
                        continue
                    if first:  # Erst jetzt: Nach dem letzten Wort soll die Antwort zu Ende sein und nicht noch eine Pause lang als sprechend gelten.
                        self._rest(pause, chunk)
                        first, chunk, pause = False, (at, end), self._pause(text)
                    self._add(sound, max(at, self._pieces[-1].end if self._pieces else 0), chunk[0] + length, chunk)
            except Exception:  # Ein Satzteil ohne Ton ist besser als eine Antwort, die nie endet.
                log.exception("Die Stimme ist an einem Stueck gescheitert")
        self.complete = True
        self._check()

    async def _parts(self, text: str, words: str) -> AsyncIterator[tuple[np.ndarray, int]]:
        """Der Ton dazu und wie viele Zeichen bis dahin gesprochen sind. Wartet der Nutzer schon, in mehreren Teilen."""
        flow = self._begin(words) if self._left() < SCARCE else None
        if flow is None:
            yield await self._say(words), len(text)
            return
        samples, ahead = 0, len(text) - len(words)
        try:
            sound, done = await flow.take()
            while not done:
                samples += len(sound)
                spoken = ahead + int(min(samples / RATE * CHARS, BEGINNING * len(words)))
                yield sound, text.rfind(" ", 0, spoken + 1) + 1  # Nur ganze Woerter, sonst stuende nach einer Unterbrechung ein halbes im Gedaechtnis.
                sound, done = await flow.take(self._left() - LOW)
            yield sound, len(text)
        finally:
            flow.stop()

    def _left(self) -> float:
        """So viele Sekunden Ton sind noch nicht gespielt."""
        return self.samples / RATE if self.first_sound is None else -self.silent_for()

    def _rest(self, seconds: float, chunk: tuple[int, int]) -> None:
        """Atempause. Was davon schon verstrichen ist, weil das Modell langsam schrieb oder ein Werkzeug lief, faellt weg."""
        if self.first_sound is not None:
            seconds -= max(0.0, self.silent_for())
        if (samples := int(seconds * RATE)) > 0:
            self._add(np.zeros(samples, np.int16), chunk[1], chunk[1], chunk)

    def _add(self, sound: np.ndarray, begin: int, end: int, chunk: tuple[int, int]) -> None:
        piece = Piece(begin, end, self.samples, len(sound), chunk)
        if self.played >= self.samples:  # Bis hierhin war es still, etwa waehrend ein Werkzeug lief.
            self._progress = asyncio.get_running_loop().time()
        self._pieces.append(piece)
        self._sound.append(sound)
        self.samples += piece.samples
        self._show(self._span(piece), sound)

    def _span(self, piece: Piece) -> dict[str, Any]:
        return {"type": "agent_audio", "id": self.number, "from": piece.begin, "to": piece.end, "start": piece.start, "samples": piece.samples}

    def spans(self) -> list[dict[str, Any]]:
        """Welcher Text wo im Ton steht, fuer eine Ansicht, die mitten in der Antwort dazukommt"""
        return [self._span(piece) for piece in self._pieces]

    def _show(self, message: dict[str, Any], sound: np.ndarray | None = None) -> None:
        if self._held is not None:
            self._held.append((message, sound))
            return
        if sound is not None and self._unheard:
            return
        if sound is not None and self.first_sound is None:
            self.first_sound = asyncio.get_running_loop().time()
            self._progress = self.first_sound + self.heard_seconds  # Faengt sie von vorn an, kommt erst einmal nur, was er schon kennt.
        self._send(message, sound)

    def release(self) -> None:
        """Alles Zurueckgehaltene herausgeben. Ab jetzt ist die Antwort zu hoeren."""
        if self.uttered and not self.played and self.first_sound is None and asyncio.get_running_loop().time() > self._until:
            self._leave_out_sound()
        held, self._held = self._held or [], None
        if not self.released.is_set():
            self.released.set()
            self._send({"type": "agent_begin", "turn": self.turn, "id": self.number}, None)
        for message, sound in held:
            self._show(message, sound)
        self._check()

    def _leave_out_sound(self) -> None:
        """Fuer den Laut ist es zu spaet. Alles danach rueckt vor, denn heraus ist davon noch nichts."""
        self.uttered = ""
        if not self._pieces:
            return
        gone = self._pieces.pop(0).samples
        self._sound.pop(0)
        self._pieces = [replace(piece, start=piece.start - gone) for piece in self._pieces]
        self.samples -= gone
        held, self._held = self._held or [], []
        for message, sound in held:
            if message["type"] != "agent_audio":
                self._held.append((message, sound))
            elif message["start"]:  # Der Laut selbst begann bei null.
                self._held.append((message | {"start": message["start"] - gone}, sound))

    def hold(self) -> None:
        """Noch einmal zurueckhalten, weil der Nutzer gerade wieder spricht oder das Geraet mit dem Ton weg ist."""
        if self._held is None:
            self._held = []

    def leave_unheard(self) -> None:
        """Nur noch in den Verlauf schreiben. Dort steht sie dann ganz, und sie endet, sobald sie geschrieben ist."""
        self._unheard = True

    @property
    def written_off(self) -> bool:
        """Es war niemand da, der sie hoeren koennte, sie entsteht aber noch."""
        return self._unheard and not self.complete

    def start_over(self) -> None:
        """Zurueckhalten, um am naechsten Geraet ganz von vorn anzufangen. Geschrieben wird unterdessen weiter. `played` bleibt stehen: So viel hat der Nutzer
        schon gehoert, auch wenn nach `flush` wieder ab null gezaehlt wird."""
        self._hush()
        self.first_sound, self._unheard = None, False
        self._held = [({"type": "flush", "id": self.number}, None), *((self._span(piece), sound) for piece, sound in zip(self._pieces, self._sound))]

    def _hush(self) -> None:
        if self.audible:
            self.flushed.clear()
            self._send({"type": "flush", "id": self.number}, None)

    # --- Abspielen

    @property
    def audible(self) -> bool:
        return self.first_sound is not None and not self.over.is_set()

    @property
    def heard_seconds(self) -> float:
        return self.played / RATE

    @property
    def heard_words(self) -> float:
        """Sekunden, die er schon von ihren Worten gehoert hat. Ein Laut davor zaehlt nicht."""
        return max(0, self.played - (self._pieces[0].samples if self.uttered and self._pieces else 0)) / RATE

    def under_way(self) -> bool:
        """Hat der Nutzer schon etwas von der Antwort selbst gehoert und nicht erst die Einleitung? Es zaehlt nur, was ein Geraet gemeldet hat."""
        return bool(self.text[self._lead : self._heard_until()].strip())

    def silent_for(self) -> float:
        """So viele Sekunden ist nichts mehr von ihr zu hoeren. Unter null spricht sie noch. Das gilt auch, wenn kein Geraet meldet, was es abspielt."""
        return asyncio.get_running_loop().time() - self._progress - (self.samples - self.played) / RATE

    def on_played(self, samples: int) -> None:
        if samples > self.played:
            self.played = min(samples, self.samples)
            self._progress = asyncio.get_running_loop().time()
            self._check()

    def check_stalled(self) -> None:
        """Meldet der Browser keinen Fortschritt, etwa ohne Lautsprecher, endet die Antwort nach der erwarteten Zeit."""
        remaining = (self.samples - self.played) / RATE
        if self.complete and self._held is None and asyncio.get_running_loop().time() > self._progress + remaining + GRACE:
            self.on_played(self.samples)

    def _check(self) -> None:
        if self.complete and self._held is None and (self._unheard or self.played >= self.samples):
            self.played = self.samples
            self.over.set()

    def stop(self) -> None:
        """Sofort verstummen und nicht weiterschreiben."""
        self._voice.cancel()
        if self.writer:
            self.writer.cancel()
        self._hush()
        self.over.set()

    # --- Was war zu hoeren?

    def shown(self) -> str:
        """Gehoerter Text in ganzen Woertern."""
        return self.text[: self._heard_until()].strip()

    def heard(self) -> str:
        """Gehoerter Text ohne die Bemerkungen des Programms."""
        return self.own_text(self._heard_until())

    def own_text(self, end: int | None = None) -> str:
        """Was das Modell geschrieben hat."""
        end = len(self.text) if end is None else end
        text, position = "", 0
        for begin, stop in [*self._asides, (end, end)]:
            text += self.text[position : max(position, min(begin, end))]
            position = min(stop, end)
        return text.strip()

    def _heard_until(self) -> int:
        for piece in self._pieces:
            if self.played < piece.start + piece.samples:
                share = max(0, self.played - piece.start) / piece.samples
                cut = piece.begin + int(share * (piece.end - piece.begin))
                return max(piece.begin, self.text.rfind(" ", piece.begin, cut + 1) + 1)
        return len(self.text) if self.complete else self._pieces[-1].end if self._pieces else 0

    def spoken_lately(self) -> str:
        """Was in den letzten Sekunden aus dem Lautsprecher kam. Taucht es im Mikrofon auf, ist es ein Echo."""
        begin, end = self.played - 4 * RATE, self.played + RATE // 2
        return "".join(self.text[p.begin : p.end] for p in self._pieces if p.start < end and p.start + p.samples > begin)

    def sound_lately(self, seconds: float) -> np.ndarray:
        """Der Ton der letzten Sekunden. Etwas grosszuegig, denn die gemeldete Stelle ist ungenau und Funklautsprecher spielen spaeter."""
        begin, end = self.played - round((seconds + 0.5) * RATE), self.played + RATE // 4
        lately = np.zeros(end - begin, np.float32)  # Vor dem ersten Wort war es still.
        for piece, sound in zip(self._pieces, self._sound):
            first, last = max(begin, piece.start), min(end, piece.start + piece.samples)
            if first < last:
                lately[first - begin : last - begin] = sound[first - piece.start : last - piece.start] / 32768
        return lately

    def asked(self) -> bool:
        """Hat der Agent gerade eine Frage gestellt? Das gilt auch noch in der Pause danach."""
        current = [p for p in self._pieces if p.start < self.played + RATE // 4 and p.start + p.samples > self.played] or self._pieces[-1:]
        return any(self.text[slice(*piece.chunk)].rstrip().endswith("?") for piece in current)
