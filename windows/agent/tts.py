"""Stimmen des Agenten. Sie laufen auf dem Prozessor, damit die Grafikeinheit fuer das Sprachmodell frei bleibt."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import os
import random
import re
import sys
import threading
import wave
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Protocol

import numpy as np
import soxr

from . import sounds
from .paths import MODELS
from .speakable import speakable

log = logging.getLogger("agent.tts")

RATE = 48000
_FOLDER = MODELS / "tts"
_SOUNDS = _FOLDER / "laute"  # Sie gehoeren nicht zum Repo. Fehlen sie, gibt Nova einfach keine Laute von sich.
_LEVEL = 0.11  # Zielpegel der Stimme, rund -19 dB
_PROBE = "Hallo, schön, dich zu hören. Wie geht es dir heute?"

JETTE, SUBSTITUTE = "phonon:Jette", "kartoffel:f01"  # Faellt Jette aus, springt f01 ein.
JETTE_LEVEL = 0.98  # Damit ist sie so laut wie f01. `_loudness` kaeme auf 0,86 und machte sie 1,1 dB zu leise (docs/messungen.md).
EVEN = 1.1  # Bei dieser Stellung des Tempo-Reglers bleibt Jette, wie sie ist. Sonst wird ihr fertiger Ton gestreckt.
CHARS = 18.5  # Zeichen spricht sie je Sekunde, im Median.
QUICK_START = True  # Der Anfang eines Stuecks geht schon hinaus, waehrend der Rest entsteht. False: immer ganze Stuecke.
_START = 0.25  # Sekunden: So viel muss davon fertig sein. Sie kommt in Haeppchen, nach 50 bis 70 ms sind es 0,32 oder 0,4 s.
_QUIET = 0.01  # Leiser gilt beim Pruefen und am Ende eines Anfangs als Stille.
_FLOOR = 0.02  # Anteil an der lautesten Stelle, unter dem am Rand weggeschnitten wird
AFTER_SOUND = 0.22  # Sekunden vom letzten lauten Wert eines Lauts bis zum Satz
_TAIL = 0.1  # Sekunden Ausklang nach dem letzten lauten Wert
_TRAIL = 3.0  # Sekunden: So viel Stille darf Jette am Ende hoechstens anhaengen, gemessen sind bis zu 1,3 s.

# Kennung und Beschreibung. Die Tonhoehen sind gemessen, der Hoereindruck ist Geschmackssache.
VOICES: dict[str, str] = {
    JETTE: "Jette, Frau, warm und natürlich",
    "kartoffel:f01": "Frau, hell und klar",
    "kartoffel:f30": "Frau, hell und lebhaft",
    "kartoffel:f29": "Frau, warm, Erzählerin",
    "kartoffel:f32": "Frau, mittlere Lage",
    "kartoffel:f15": "Frau, mittlere Lage, lebhaft",
    "kartoffel:f24": "Frau, tief und lebhaft",
    "kartoffel:m26": "Mann, mittlere Lage, lebhaft",
    "kartoffel:m10": "Mann, tief und lebhaft",
    "kartoffel:m24": "Mann, tief",
    "kartoffel:m22": "Mann, sehr tief",
    "piper:thorsten": "Thorsten, sachlich",
    "piper:kerstin": "Kerstin, sachlich",
}


class _Engine(Protocol):
    rate: int

    def speak(self, text: str, voice: str, speed: float) -> np.ndarray: ...


class _Kartoffel:
    rate = 24000

    def __init__(self) -> None:
        import onnxruntime

        folder = _FOLDER / "kartoffel-nano"
        sys.path.append(str(folder / "src"))
        from tiny_voca import text

        text.set_frontend("own")
        self._text = text
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = 4
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")  # Zwischen den Saetzen keine Rechenzeit verbrauchen.
        load = lambda name: onnxruntime.InferenceSession(str(folder / "onnx" / name), options, providers=["CPUExecutionProvider"])  # noqa: E731
        self._acoustic, self._vocoder = load("acoustic.onnx"), load("vocoder.onnx")
        self._speakers = json.loads((folder / "config.json").read_text(encoding="utf-8"))["speakers"]

    def speak(self, text: str, voice: str, speed: float) -> np.ndarray:
        try:
            sounds = self._text.phonemize(text)
        except self._text.NothingToPronounce:
            return np.zeros(0, np.float32)
        one = lambda value, kind: np.array([value], kind)  # noqa: E731
        mel, pitch, voiced, _ = self._acoustic.run(None, {
            "tokens": one(sounds.ids, np.int64), "stress": one(sounds.stress, np.int64),
            "speaker": one(self._speakers.index(voice), np.int64), "speed": one(speed, np.float32),
            "emotion": one(0, np.int64), "strength": one(1.0, np.float32), "noise_scale": one(1.0, np.float32),
        })  # fmt: skip
        return self._vocoder.run(None, {"mel": mel, "f0": pitch, "uv": voiced})[0][0]


class _Piper:
    def __init__(self, voice: str) -> None:
        from piper_tts import PiperVoice

        self._voice = PiperVoice.load(next((_FOLDER / "piper").glob(f"*{voice}*.onnx")))
        self.rate = self._voice.config.sample_rate

    def speak(self, text: str, voice: str, speed: float) -> np.ndarray:
        from piper_tts import SynthesisConfig

        parts = [part.audio_float_array for part in self._voice.synthesize(text, SynthesisConfig(length_scale=1 / speed))]
        return np.concatenate(parts) if parts else np.zeros(0, np.float32)


class _Phonon:
    """Jette. Sie liefert ihren Ton in Haeppchen und laesst sich dazwischen abbrechen."""

    rate = 24000

    def __init__(self) -> None:
        os.environ["HF_HUB_OFFLINE"] = "1"  # Alles liegt lokal. Fehlte etwas, fragte das Paket sonst im Internet nach.
        import ptts

        folder = _FOLDER / "phonon-40m-de"
        ptts.set_num_threads(4)  # Vor dem Laden: Danach steht die Zahl fest, und ab Werk naehme es alle.
        self._tts = ptts.TTS(str(folder), quant="q8", lang=None, conditions={"duration_delta": 0.3}, voice_catalog=str(folder))
        self._tts.add_voice("Jette", folder / "stimmen" / "Jette.safetensors")
        for _ in self.stream("Ja.", 1):  # Der erste Aufruf dauert 30 ms laenger.
            pass

    def stream(self, text: str, seed: int) -> Iterator[np.ndarray]:
        with self._tts.stream(_for_jette(text), voice="Jette", seed=seed) as chunks:
            yield from chunks


_DAY = r"\b(?:[1-9]|[12]\d|3[01])\."
_MONTH = r"\s+(?:Januar|Jänner|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember)\b"
# Ein Datum oder mehrere hintereinander: „am 24. und 25. Dezember“, „vom 24. Dezember bis zum 6. Januar“. Mehr als sechs liest niemand vor.
_DAYS = re.compile(
    rf"(?:\b(am|vom|zum|beim|dem|den|des|jeden|ab|seit|bis|der)\s+)?(?<![\d.,]){_DAY}"
    rf"(?:(?:{_MONTH}(?:\s+\d{{4}}\b)?)?(?:,|,?\s+(?:und|oder|bis))(?:\s+(?:am|zum|dem|den|der))?\s+{_DAY}){{0,5}}(?={_MONTH})",
    re.IGNORECASE,
)
_DATED = re.compile(r"(?:\b(am|zum|dem|den|der)\s+)?\b(\d{1,2})\.", re.IGNORECASE)
_ORDINALS = (
    "erst zweit dritt viert fünft sechst siebt acht neunt zehnt elft zwölft dreizehnt vierzehnt fünfzehnt sechzehnt siebzehnt achtzehnt neunzehnt "
    "zwanzigst einundzwanzigst zweiundzwanzigst dreiundzwanzigst vierundzwanzigst fünfundzwanzigst sechsundzwanzigst siebenundzwanzigst "
    "achtundzwanzigst neunundzwanzigst dreißigst einunddreißigst"
).split()


def _ordinals(text: str) -> str:
    """„am 3. Oktober“ wird „am dritten Oktober“. In langen Saetzen machte Jette nach der Ziffer 0,4 s Pause, mitten im Datum."""

    def ending(before: str) -> str:
        return "e" if before.lower() == "der" else "en"

    def spell(match: re.Match[str]) -> str:
        first = ending(match[1]) if match[1] else "er"  # Gilt auch fuer die naechsten, solange keines sein eigenes Wort davor hat.
        return _DATED.sub(lambda day: day[0][: day.start(2) - day.start()] + _ORDINALS[int(day[2]) - 1] + (ending(day[1]) if day[1] else first), match[0])

    return _DAYS.sub(spell, text)


def _for_jette(text: str) -> str:
    """Aufbereitet wird hier und nicht von `ptts.TTS`: Das striche das Komma am Ende und setzte einen Punkt, und die Stimme senkte sich mitten im Satz."""
    import ptts

    ready = ptts.normalize(_ordinals(text), lang="de")  # Nie mit `rewrites="all"`, daraus wird „8 Uhr 20 Uhr“.
    return ready + "," if text.rstrip().endswith(",") and not ready.endswith(",") else ready


def _edges(audio: np.ndarray) -> tuple[int, int]:
    """Erster und letzter lauter Abtastwert"""
    loud = np.flatnonzero(np.abs(audio) > _FLOOR * max(0.2, float(np.abs(audio).max(initial=0))))
    return (int(loud[0]), int(loud[-1])) if len(loud) else (0, 0)


def soft_trim(audio: np.ndarray, rate: int, tail: float = _TAIL) -> np.ndarray:
    """Stille am Rand entfernen. Nach dem letzten lauten Ton bleibt der Ausklang stehen und wird weich ausgeblendet, statt gekappt zu werden."""
    first, last = _edges(audio)
    if not last:
        return audio[:0]
    audio = audio[max(0, first - rate // 80) : last + 1 + int(tail * rate)].astype(np.float32)
    _fade_in(audio, rate)
    _fade_out(audio, min(len(audio) // 2, int(0.8 * tail * rate)))
    return audio


def _fade_in(audio: np.ndarray, rate: int) -> None:
    rise = min(len(audio) // 2, rate // 150)
    audio[:rise] *= np.linspace(0, 1, rise, dtype=np.float32)


def _fade_out(audio: np.ndarray, fall: int) -> None:
    audio[len(audio) - fall :] *= (np.cos(np.linspace(0, np.pi, fall)) / 2 + 0.5).astype(np.float32)


def _stretch(audio: np.ndarray, speed: float, rate: int = 24000) -> np.ndarray:
    """Tempo aendern, Tonhoehe behalten (WSOLA, 30-ms-Fenster, Suche im Umkreis von 10 ms). speed > 1 ist schneller."""
    if abs(speed - 1) < 0.02 or len(audio) < rate * 0.08:
        return audio
    size, seek = int(rate * 0.03) // 2 * 2, int(rate * 0.01)
    half, window = size // 2, np.hanning(size + 1)[:size].astype(np.float32)
    total = round(len(audio) / speed)
    padded = np.concatenate([np.zeros(seek, np.float32), audio.astype(np.float32), np.zeros(size + half + 2 * seek, np.float32)])
    count = total // half + 2
    out = np.zeros(count * half + size, np.float32)
    norm, at = np.zeros_like(out), seek
    out[:size] += padded[at : at + size] * window
    norm[:size] += window
    for k in range(1, count):
        target = padded[at + half : at + half + size]  # So ginge es ohne Aenderung weiter.
        centre = seek + int(k * half * speed)
        if centre + seek + size > len(padded) or len(target) < size:
            break
        region = padded[centre - seek : centre + seek + size]
        power = np.concatenate([[0.0], np.cumsum(region.astype(np.float64) ** 2)])
        energy = np.sqrt(np.maximum(power[size:] - power[:-size], 1e-9))
        at = centre - seek + int(np.argmax(np.correlate(region, target, "valid") / energy))
        out[k * half : k * half + size] += padded[at : at + size] * window
        norm[k * half : k * half + size] += window
    return (out / np.maximum(norm, 1e-3))[:total]


def _pcm(audio: np.ndarray) -> np.ndarray:
    return (np.clip(audio, -0.97, 0.97) * 32767).astype(np.int16)


def pause(text: str, speed: float = EVEN) -> float:
    """Atempause nach einem Stueck, in Sekunden. Sie schwankt, denn immer gleich lange Pausen klingen nach Maschine."""
    end = speakable(text).rstrip("\"“”»«') ")[-1:]
    return (0.35 if end in ".!?…" else 0.12 if end in ",;:" else 0.0) * random.uniform(0.8, 1.2) * EVEN / speed if end else 0.0


@functools.cache
def has_recordings() -> bool:
    """Liegen alle Laute da, und im richtigen Format? Gefragt wird nur einmal, neue gelten nach dem naechsten Start."""
    try:
        for name in sounds.NAMES:
            with wave.open(str(_SOUNDS / f"{name}.wav")) as file:
                if (file.getframerate(), file.getnchannels(), file.getsampwidth()) != (RATE, 1, 2):
                    log.warning("Die Laute bleiben aus: %s.wav muss 48 kHz, mono und 16 Bit haben.", name)
                    return False
    except (OSError, EOFError, wave.Error) as error:
        log.info("Die Laute bleiben aus: %s", error)
        return False
    return True


@functools.cache
def recording(name: str) -> np.ndarray:
    """Ein Laut von Jette, schon so laut wie ihre Stimme, und die Ruhe danach. So folgt der Satz immer im selben Abstand."""
    with wave.open(str(_SOUNDS / f"{name}.wav")) as file:
        sound = np.frombuffer(file.readframes(file.getnframes()), np.int16)
    last = _edges(sound / 32768)[1] + 1
    return np.concatenate([sound[:last], np.append(sound[last:], np.zeros(round(AFTER_SOUND * RATE), np.int16))[: round(AFTER_SOUND * RATE)]])


def _expected(text: str) -> tuple[float, float]:
    """So viele Sekunden darf Jette fuer den Text mindestens und hoechstens brauchen. Eine Ziffer und ein einzelner Buchstabe sprechen sich viel laenger,
    als sie sich schreiben: Fuer das Alphabet braucht sie 10 Sekunden."""
    more = 9 * sum(char.isdigit() for char in text) + 4 * len(re.findall(r"\b[^\W\d_]\b", text))
    return 0.4 * (0.25 + len(text) / CHARS), 2.5 * (0.25 + (len(text) + more) / CHARS)


class _Spoilt(Exception):
    """Jette hat den Text verschluckt oder redet weiter."""


class _Gone(Exception):
    """Niemand braucht das Stueck mehr."""


class _Seam:
    """Macht aus Haeppchen nach und nach denselben Ton wie `Speaker` aus dem ganzen Stueck, ohne Knacken an den Naehten."""

    def __init__(self, rate: int) -> None:
        self._rate, self._raw, self._sent = rate, np.zeros(0, np.float32), 0
        self._resampler = soxr.ResampleStream(rate, RATE, 1, dtype="float32")  # Einer je Stueck: Fuer sich umgerechnet knackten die Teile.

    def add(self, chunk: np.ndarray) -> np.ndarray:
        """Was davon schon hinausgehen darf: hoechstens bis kurz vor den letzten lauten Wert. Vielleicht war das naemlich schon das Ende."""
        self._raw = np.concatenate([self._raw, chunk.astype(np.float32)])
        loud = np.flatnonzero(np.abs(self._raw) > max(_QUIET, _FLOOR * float(np.abs(self._raw).max(initial=0))))
        until = int(loud[-1]) + 1 - self._rate // 100 if len(loud) else 0
        if until <= self._sent or (not self._sent and until < _START * self._rate):
            return np.zeros(0, np.int16)
        part = self._raw[self._sent : until].copy()
        if not self._sent:
            part = part[max(0, _edges(self._raw)[0] - self._rate // 80) :]
            _fade_in(part, self._rate)
        self._sent = until
        return self._finish(part, last=False)

    def end(self) -> np.ndarray:
        """Der Rest, mit weichem Ausklang"""
        if not self._sent:
            return self._finish(soft_trim(self._raw, self._rate), last=True)
        until = min(len(self._raw), max(self._sent, _edges(self._raw)[1] + 1 + int(_TAIL * self._rate)))
        part = self._raw[self._sent : until].copy()
        _fade_out(part, min(len(part), int(0.8 * _TAIL * self._rate)))
        return self._finish(part, last=True)

    def _finish(self, part: np.ndarray, *, last: bool) -> np.ndarray:
        return _pcm(self._resampler.resample_chunk(part * np.float32(JETTE_LEVEL), last=last))


class Flow:
    """Ein Stueck, dessen Anfang schon hinausgeht, waehrend der Rest noch entsteht. Die Stimme legt in ihrem Thread hinein, die Antwort holt ab."""

    def __init__(self) -> None:
        self.gone = threading.Event()
        self._loop = asyncio.get_running_loop()
        self._parts: list[np.ndarray] = []
        self._any, self._done = asyncio.Event(), asyncio.Event()

    def put(self, sound: np.ndarray, done: bool = False) -> None:
        self._loop.call_soon_threadsafe(self._put, sound, done)

    def _put(self, sound: np.ndarray, done: bool) -> None:
        self._parts.append(sound)
        if done:
            self._done.set()
        self._any.set()

    async def take(self, within: float = 0) -> tuple[np.ndarray, bool]:
        """Alles, was da ist, und ob das der Rest war. Wartet bis zu `within` Sekunden auf das Ende, danach nur noch, bis ueberhaupt etwas da ist."""
        if within > 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._done.wait(), within)
        await self._any.wait()
        self._any.clear()
        sound, self._parts = np.concatenate(self._parts), []
        return sound, self._done.is_set()

    def stop(self) -> None:
        self.gone.set()


class Speaker:
    """Spricht mit der gewaehlten Stimme. Alle Aufrufe laufen nacheinander in einem eigenen Thread."""

    def __init__(self, tell: Callable[[str], None] = lambda _: None) -> None:
        self.lost = ""  # Warum statt Jette bis zum naechsten Start f01 spricht, als Satz fuer den Nutzer
        self._tell: Callable[[str], None] | None = tell  # None: Er weiss es schon.
        self._misses = 0  # So viele Stuecke nacheinander sind Jette misslungen.
        self._thread = ThreadPoolExecutor(1, "stimme")
        self._engines: dict[str, _Engine | _Phonon] = {}
        self._gain: dict[str, float] = {}

    async def prepare(self, voice: str) -> None:
        """Stimme laden und einmal sprechen lassen, damit der erste echte Satz nicht wartet."""
        await asyncio.get_running_loop().run_in_executor(self._thread, self._wake, voice)

    async def say(self, text: str, voice: str, speed: float = 1.0) -> np.ndarray:
        """Text als PCM16 mit 48 kHz, ohne Pause am Ende. Leer, wenn es nichts zu sprechen gibt."""
        spoken, gone = speakable(text), threading.Event()
        if not spoken:
            return np.zeros(0, np.int16)
        try:
            return await asyncio.get_running_loop().run_in_executor(self._thread, self._say, spoken, voice, speed, gone)
        except asyncio.CancelledError:  # Der Thread soll gleich fuer den naechsten Satz frei sein.
            gone.set()
            raise
        finally:
            self._confess()

    def begin(self, text: str, voice: str, speed: float) -> Flow | None:
        """Wie `say`, aber der Anfang ist schon nach einem Sechstel der Zeit da. None: Das geht hier nicht, dann gibt es den Text nur am Stueck."""
        spoken = speakable(text)
        if not (QUICK_START and voice == JETTE and abs(speed - EVEN) < 0.02 and spoken) or self.lost:
            return None
        flow = Flow()
        asyncio.get_running_loop().run_in_executor(self._thread, self._flow, spoken, speed, flow).add_done_callback(lambda _: self._confess())
        return flow

    def _confess(self) -> None:
        if self.lost and self._tell:
            tell, self._tell = self._tell, None
            tell(self.lost)

    # --- Ab hier im eigenen Thread

    def _wake(self, voice: str) -> None:
        self._loudness(voice if voice != JETTE or self._has_jette() else SUBSTITUTE)

    def _engine(self, voice: str) -> tuple[_Engine, str]:
        kind, name = voice.split(":")
        key = voice if kind == "piper" else kind  # Bei Piper ist jede Stimme ein eigenes Modell.
        if key not in self._engines:
            self._engines[key] = _Piper(name) if kind == "piper" else _Phonon() if kind == "phonon" else _Kartoffel()
        return self._engines[key], name

    def _loudness(self, voice: str) -> float:
        """Verstaerkung, mit der alle Stimmen gleich laut klingen."""
        if voice == JETTE:
            return JETTE_LEVEL
        if voice not in self._gain:
            engine, name = self._engine(voice)
            audio = np.abs(engine.speak(_PROBE, name, 1.0))
            self._gain[voice] = _LEVEL / max(0.01, float(np.sqrt(np.mean(audio[audio > 0.01] ** 2))))
        return self._gain[voice]

    def _say(self, text: str, voice: str, speed: float, gone: threading.Event) -> np.ndarray:
        try:
            if voice == JETTE:
                audio = self._jette(text, gone)
                if audio is not None:
                    return _pcm(soxr.resample(_stretch(soft_trim(audio, _Phonon.rate), speed / EVEN, _Phonon.rate) * np.float32(JETTE_LEVEL), _Phonon.rate, RATE))
                voice = SUBSTITUTE
            if gone.is_set():
                raise _Gone
        except _Gone:
            return np.zeros(0, np.int16)
        gain = self._loudness(voice)
        engine, name = self._engine(voice)
        return _pcm(soxr.resample(soft_trim(engine.speak(text, name, speed), engine.rate) * np.float32(gain), engine.rate, RATE))

    # --- Jette

    def _has_jette(self) -> bool:
        if not self.lost:
            try:
                self._engine(JETTE)
            except BaseException:  # Auch ein Absturz im Rust-Teil des Pakets soll nur die Stimme kosten.
                log.exception("Jette laesst sich nicht laden")
                self.lost = (
                    "Die Stimme Jette lässt sich nicht laden, bis zum nächsten Start von Nova spricht f01. "
                    "Wie man ihre Dateien lädt, zeigt am PC scripts/einrichten.sh, Einzelheiten stehen in logs/agent.log."
                )
        return not self.lost

    def _draw(self, text: str, gone: threading.Event) -> Iterator[np.ndarray]:
        """Ein Versuch, mit zufaelliger Startzahl. Verschluckt sie den Text oder redet sie weiter, endet er mit einem Fehler."""
        engine, _ = self._engine(JETTE)
        seed, (shortest, longest) = random.randrange(2**32), _expected(text)
        log.debug("Jette spricht %d Zeichen mit Startzahl %d", len(text), seed)
        total = last = 0
        if gone.is_set():
            raise _Gone
        with contextlib.closing(engine.stream(text, seed)) as chunks:
            for chunk in chunks:
                if gone.is_set():
                    raise _Gone
                if len(loud := np.flatnonzero(np.abs(chunk) > _QUIET)):
                    last = total + int(loud[-1]) + 1
                total += len(chunk)
                if last > longest * engine.rate or total > (longest + _TRAIL) * engine.rate:
                    raise _Spoilt(f"zu lang, Startzahl {seed}")
                yield chunk
        if last < shortest * engine.rate:
            raise _Spoilt(f"zu kurz, {last / engine.rate:.2f} s für {len(text)} Zeichen, Startzahl {seed}")

    def _jette(self, text: str, gone: threading.Event) -> np.ndarray | None:
        """Das ganze Stueck. None: Es ist ihr auch beim zweiten Mal misslungen."""
        for _ in range(2 if self._has_jette() else 0):
            try:
                audio = np.concatenate([*self._draw(text, gone)])
            except _Gone:
                raise
            except BaseException as error:
                self._stumbled(error)
            else:
                self._misses = 0
                return audio
        self._missed()
        return None

    def _flow(self, text: str, speed: float, flow: Flow) -> None:
        """Dasselbe in Teilen. Ist ein Anfang schon hinaus, laesst sich nichts mehr wiederholen, ein Fehler beendet dann nur dieses Stueck."""
        rest = np.zeros(0, np.int16)
        try:
            for _ in range(2 if self._has_jette() else 0):
                seam, out = _Seam(_Phonon.rate), False
                try:
                    for chunk in self._draw(text, flow.gone):
                        if len(part := seam.add(chunk)):
                            flow.put(part)
                            out = True
                except _Gone:
                    return
                except BaseException as error:
                    self._stumbled(error)
                    if not out:
                        continue
                    self._missed()
                else:
                    self._misses = 0
                rest = seam.end()
                return
            self._missed()
            rest = self._say(text, SUBSTITUTE, speed, flow.gone)
        finally:
            flow.put(rest, done=True)

    @staticmethod
    def _stumbled(error: BaseException) -> None:
        log.warning("Jette ist an einem Stueck gescheitert: %s", error, exc_info=None if isinstance(error, _Spoilt) else error)

    def _missed(self) -> None:
        """Zwei Stuecke nacheinander misslungen: Dann ist es kein Zufall mehr."""
        self._misses += 1
        if self._misses >= 2 and not self.lost:
            self.lost = "Die Stimme Jette ist zweimal nacheinander ausgefallen. Bis zum nächsten Start von Nova spricht f01, Einzelheiten stehen am PC in logs/agent.log."
