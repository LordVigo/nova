"""Kurze Melodien fuer Erinnerungen und lange zum Wecken. Alle Toene sind hier berechnet, es gibt keine fremden Aufnahmen und damit auch keine Lizenzen.

Abgespielt werden sie auf zwei Wegen: im Gespraech ueber die Seite, sonst ueber die Lautsprecher am PC.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from typing import Any, Literal, Protocol

import numpy as np

from .tts import RATE

log = logging.getLogger("agent.chimes")

Signal = Literal["glockenspiel", "marimba", "harfe"]
Melody = Literal["morgenlicht", "spieluhr", "glocken"]
SIGNALS: dict[Signal, str] = {"glockenspiel": "Glockenspiel", "marimba": "Marimba", "harfe": "Harfe"}
MELODIES: dict[Melody, str] = {"morgenlicht": "Morgenlicht", "spieluhr": "Spieluhr", "glocken": "Glocken"}

ROUND = 60  # Sekunden Melodie je Runde
_LEAD = 0.3  # Sekunden Stille vorweg. Ein Funk-Headset verschluckt sonst leicht den ersten Ton, wenn es gerade erst aufwacht.
_BEAT = 60 / 105  # Sekunden: Das Tempo stammt aus der Studie zu Wecktoenen, siehe docs/messungen.md.
_BUILT_IN = ("realtek", "synaptics", "conexant", "cirrus", "senary", "internal", "intern")  # So heissen eingebaute Lautsprecher.


# --- Klaenge berechnen ----------------------------------------------------------


def _struck(partials: list[tuple[float, float, float]], seconds: float, attack: float = 0.002) -> np.ndarray:
    """Etwas Angeschlagenes: Teiltoene aus Frequenz, Staerke und Abklingzeit"""
    time = np.arange(round(seconds * RATE)) / RATE
    sound = sum(level * np.exp(-time / decay) * np.sin(2 * np.pi * tone * time) for tone, level, decay in partials)
    end = np.minimum(1, (seconds - time) / 0.02)  # Damit es am Schluss nicht knackt
    return (sound * np.minimum(1, time / attack) * end).astype(np.float32)


def _place(target: np.ndarray, sound: np.ndarray, at: float, level: float = 1.0) -> None:
    begin = round(at * RATE)
    part = sound[: max(0, len(target) - begin)]
    target[begin : begin + len(part)] += level * part


def _even(sound: np.ndarray, peak: float = 0.9) -> np.ndarray:
    return (sound * (peak / float(np.abs(sound).max()))).astype(np.float32)


def _tone(steps: int) -> float:
    """Halbtoene ueber dem e'' mit 659 Hz"""
    return 659.26 * 2 ** (steps / 12)


# Halbtoene der Durtonleiter ohne Reibungen, None ist eine Pause. Jede Zeile sind acht Schlaege.
_LIGHT = [12, None, 16, 19, None, 24, 19, None, 14, None, 19, 21, None, 24, 21, None, 9, None, 16, 21, None, 24, 21, 19, 14, None, 19, 23, None, 21, 19, None]
_BOX = [19, 16, 12, 21, 16, 12, 24, 19, 16, 21, 19, 16, 19, 14, 11, 21, 14, 11, 23, 19, 14, 21, 19, None]
_BELLS = [12, None, None, 19, None, None, 16, None, None, 24, None, None, 21, None, None, 16, None, None, 19, None, None, 14, None, None]


# Erst ein Ruf nach oben, dann eine kurze Antwort: Sekunde, Halbtoene ueber dem e'', Staerke
_CALLS: dict[Signal, list[tuple[float, int, float]]] = {
    "glockenspiel": [(0, 3, 0.8), (0.16, 8, 0.85), (0.32, 12, 0.9), (0.48, 15, 1), (1.05, 12, 0.85), (1.21, 15, 1)],
    "marimba": [(0, 3, 0.9), (0.15, 3, 0.8), (0.3, 8, 0.9), (0.45, 12, 1), (0.95, 8, 0.85), (1.1, 12, 0.9), (1.25, 15, 1)],
    "harfe": [(0, -4, 0.7), (0.11, 0, 0.75), (0.22, 3, 0.8), (0.33, 8, 0.9), (0.44, 12, 1), (1.05, 8, 0.8), (1.16, 12, 0.9), (1.27, 15, 1)],
}


@lru_cache(maxsize=3)
def signal(name: Signal) -> np.ndarray:
    """Eine Erinnerung meldet sich: ein paar Toene, knapp drei Sekunden. Deutlich lauter als die Stimme, ohne im Ohr zu erschrecken."""
    sound = np.zeros(round((_LEAD + 2.7) * RATE), np.float32)
    for at, steps, level in _CALLS[name]:
        tone = _tone(steps)
        match name:
            case "glockenspiel":
                voice = _struck([(tone, 1, 0.5), (tone * 2, 0.3, 0.22), (tone * 2.76, 0.18, 0.1)], 1.3, 0.002)
            case "marimba":
                voice = _struck([(tone, 1, 0.26), (tone / 2, 0.35, 0.3), (tone * 3.98, 0.25, 0.04)], 1.0, 0.002)
            case "harfe":
                voice = _struck([(tone, 1, 0.6), (tone * 2, 0.45, 0.35), (tone * 3, 0.2, 0.18), (tone * 4, 0.08, 0.1)], 1.4, 0.003)
        _place(sound, voice, _LEAD + at, level)
    return _even(sound, 0.6)


@lru_cache(maxsize=2)
def melody(name: Melody) -> np.ndarray:
    """Eine Runde Wecken, 60 Sekunden lang, mit allmaehlichem Anfang"""
    notes, beat = {"morgenlicht": (_LIGHT, _BEAT), "spieluhr": (_BOX, _BEAT / 1.5), "glocken": (_BELLS, _BEAT)}[name]
    sound = np.zeros(ROUND * RATE, np.float32)
    voices: dict[int, np.ndarray] = {}
    for index in range(int((ROUND - 3) / beat)):  # Die letzten Toene duerfen ausklingen.
        steps = notes[index % len(notes)]
        if steps is None:
            continue
        if steps not in voices:
            tone = _tone(steps)
            match name:
                case "morgenlicht":  # Weich wie eine Celesta, mit der Oktave darunter
                    voices[steps] = _struck([(tone, 1, 0.55), (tone / 2, 0.5, 0.8), (tone * 2, 0.18, 0.25)], 2.6, 0.012)
                case "spieluhr":
                    voices[steps] = _struck([(tone, 1, 0.45), (tone * 2, 0.35, 0.2), (tone * 5.4, 0.12, 0.05)], 1.8, 0.002)
                case "glocken":
                    voices[steps] = _struck([(tone / 2, 0.8, 1.6), (tone, 1, 1.1), (tone * 1.5, 0.25, 0.6), (tone * 2.76, 0.12, 0.3)], 4.5, 0.006)
        _place(sound, voices[steps], index * beat, 1.0 if index % 4 == 0 else 0.75)
    sound[: 6 * RATE] *= np.linspace(0.25, 1, 6 * RATE, dtype=np.float32)
    return _even(sound)


@lru_cache(maxsize=2)
def farewell(over: bool) -> np.ndarray:
    """Leise Toene abwaerts: Nova hoert jetzt nicht mehr zu. Zwei heissen stumm, drei, dass das Gespraech vorbei ist, wie in der App (Receipt.kt)."""
    notes = ((0, 5), (0.16, -2), (0.32, -7))[: 3 if over else 2]
    sound = np.zeros(round((notes[-1][0] + 0.64) * RATE), np.float32)
    for at, steps in notes:
        _place(sound, _struck([(_tone(steps), 1, 0.2), (_tone(steps) / 2, 0.3, 0.25)], 0.6, 0.004), at)
    return _even(sound, 0.25)


def pcm(sound: np.ndarray) -> np.ndarray:
    return (np.clip(sound, -1, 1) * 32767).astype(np.int16)


# --- Abspielen --------------------------------------------------------------------


class Playing(Protocol):
    def fade(self, seconds: float) -> None:
        """Ausblenden und aufhoeren"""


class OnPage:
    """Spielt ueber die geoeffnete Seite. Nur so kennt der Echo-Filter von Chrome den Ton, sonst hoerte der Agent seine eigenen Toene."""

    _PART = RATE // 4
    _AHEAD = 0.6  # Sekunden: So viel ist immer schon unterwegs. Mehr liesse sich nicht mehr rechtzeitig ausblenden.

    def __init__(self, sound: np.ndarray, send: Callable[[np.ndarray], None]) -> None:
        self._sound, self._send = sound, send
        self._fade: tuple[int, int] | None = None  # Ab welcher Stelle und wie lange
        self._at = 0
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        begun = loop.time()
        while self._at < len(self._sound):
            part = self._sound[self._at : self._at + self._PART].copy()
            if self._fade:
                begin, length = self._fade
                part *= np.clip(1 - (np.arange(self._at, self._at + len(part)) - begin) / length, 0, 1)
                if self._at > begin + length:
                    return
            self._send(pcm(part))
            self._at += self._PART
            await asyncio.sleep(max(0, begun + self._at / RATE - self._AHEAD - loop.time()))

    def fade(self, seconds: float) -> None:
        if not self._fade:
            self._fade = self._at, max(1, round(seconds * RATE))


class _Stream:
    """Ein Ton auf einem Lautsprecher am PC"""

    def __init__(self, sound: np.ndarray, device: int, on_end: Callable[[_Stream], None]) -> None:
        import sounddevice

        self._sound, self._at = sound, 0
        self._length = 0  # So viele Abtastwerte dauert das Ausblenden. 0: noch nicht
        self._faded = 0
        self._stop = sounddevice.CallbackStop
        self.stream = sounddevice.OutputStream(
            samplerate=RATE, device=device, channels=1, dtype="float32", latency="high", callback=self._feed, finished_callback=lambda: on_end(self),
            extra_settings=sounddevice.WasapiSettings(auto_convert=True),
        )  # fmt: skip

    def _feed(self, output: np.ndarray, frames: int, _time: Any, _status: Any) -> None:
        part = self._sound[self._at : self._at + frames]
        output[: len(part), 0] = part
        output[len(part) :] = 0
        self._at += frames
        if self._length:
            output[:, 0] *= np.clip(1 - np.arange(self._faded, self._faded + frames) / self._length, 0, 1)
            self._faded += frames
        if self._at >= len(self._sound) or (self._length and self._faded >= self._length):
            raise self._stop

    def fade(self, seconds: float) -> None:
        self._length = self._length or max(1, round(seconds * RATE))


class OnPc:
    def __init__(self, streams: list[_Stream]) -> None:
        self._streams = streams

    def fade(self, seconds: float) -> None:
        for stream in self._streams:
            stream.fade(seconds)


class Speakers:
    """Die Lautsprecher am PC. Alle Aufrufe laufen in einem eigenen Thread, damit das Gespraech nie auf ein Geraet wartet."""

    def __init__(self) -> None:
        self._thread = ThreadPoolExecutor(1, "toene")
        self._open: set[_Stream] = set()

    async def names(self) -> list[str]:
        return await self._call(lambda: [name for name, _ in self._outputs()[0]])

    async def play(self, sound: np.ndarray, wanted: str, everywhere: bool = False) -> OnPc | None:
        """Auf dem gewuenschten Geraet, sonst auf dem Standardgeraet. `everywhere`: dazu ueber die eingebauten Lautsprecher"""
        return await self._call(self._play, sound, wanted, everywhere)

    async def silent(self, wanted: str, everywhere: bool = False) -> bool:
        """Waere gerade nichts zu hoeren, weil der Ton am PC aus ist?"""
        return await self._call(self._silent, wanted, everywhere)

    async def _call(self, work: Callable[..., Any], *values: Any) -> Any:
        return await asyncio.get_running_loop().run_in_executor(self._thread, work, *values)

    def _outputs(self) -> tuple[list[tuple[str, int]], int]:
        """Namen und Nummern aller Ausgaenge, dazu die Nummer des Standardgeraets"""
        import sounddevice

        if not self._open:  # Sonst kennt PortAudio nur die Geraete vom Programmstart.
            sounddevice._terminate()
            sounddevice._initialize()
        number, api = next((index, api) for index, api in enumerate(sounddevice.query_hostapis()) if "WASAPI" in api["name"])
        found = [(device["name"], index) for index, device in enumerate(sounddevice.query_devices()) if device["hostapi"] == number and device["max_output_channels"]]
        return found, api["default_output_device"]

    def _targets(self, wanted: str, everywhere: bool) -> list[tuple[str, int]]:
        found, default = self._outputs()
        chosen = [entry for entry in found if entry[0] == wanted] or [entry for entry in found if entry[1] == default]
        built_in = [entry for entry in found if everywhere and any(word in entry[0].lower() for word in _BUILT_IN)]
        return list(dict.fromkeys([*chosen, *built_in]))

    def _play(self, sound: np.ndarray, wanted: str, everywhere: bool) -> OnPc | None:
        streams = []
        for name, index in self._targets(wanted, everywhere):
            stream = None  # Sonst traefe das Aufraeumen unten den Ton auf dem Geraet davor.
            try:
                stream = _Stream(sound, index, self._ended)
                self._open.add(stream)
                stream.stream.start()
                streams.append(stream)
            except Exception as error:  # Ein Geraet, das gerade verschwindet, soll das andere nicht verstummen lassen.
                log.warning("Kein Ton über %s: %s", name, error)
                self._open.discard(stream)
        return OnPc(streams) if streams else None

    def _ended(self, stream: _Stream) -> None:
        def close() -> None:
            self._open.discard(stream)
            with contextlib.suppress(Exception):
                stream.stream.close()

        with contextlib.suppress(RuntimeError):  # Das Programm endet gerade.
            self._thread.submit(close)

    def _silent(self, wanted: str, everywhere: bool) -> bool:
        from .desktop import volumes

        levels = volumes()
        heard = [levels[name] for name, _ in self._targets(wanted, everywhere) if name in levels]
        return bool(heard) and max(heard) < 0.04
