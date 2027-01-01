"""Ohren des Agenten: Stimme erkennen, Gesprochenes in Text verwandeln, am Tonfall hoeren, ob der Satz zu Ende ist."""

from __future__ import annotations

import asyncio
import re
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import transcribe_cpp

from .paths import MODELS

SAMPLE_RATE = 16000
FRAME = 512
FRAME_SECONDS = FRAME / SAMPLE_RATE

_FOLDER = MODELS / "stt"
_PAD = np.zeros(SAMPLE_RATE // 5, np.float32)  # Ein wenig Stille davor und danach, sonst fehlen Silben am Rand.

transcribe_cpp.set_log_callback(lambda *_: None)


class Ears:
    """Vier kleine Modelle. Die Grafikeinheit erkennt den Text, der Prozessor erkennt Stimme und Satzende."""

    def __init__(self) -> None:
        self.tone = 0.0  # Wie sehr klingt es gerade nach Satzende? 0 bis 1

    def load(self) -> None:
        load = lambda name, backend: transcribe_cpp.Model(str(_FOLDER / name), backend=backend)  # noqa: E731
        self._voice = load("silero-vad-v6.2-F32.gguf", "cpu").vad_session(n_threads=1)
        self._turn = load("sava-Q8_0.gguf", "cpu").turn_session(n_threads=2)
        # Das kleine Modell liest waehrend des Sprechens mit, das grosse schreibt den fertigen Satz.
        # Jedes hat einen eigenen Thread, weil ein Modell immer nur eine Aufnahme gleichzeitig verarbeitet.
        self._draft = load("cohere-transcribe-2.0-nano-Q8_0.gguf", "vulkan").session()
        self._final = load("cohere-transcribe-2.0-Q8_0.gguf", "vulkan").session()
        self._draft_thread = ThreadPoolExecutor(1, "mitlesen")
        self._final_thread = ThreadPoolExecutor(1, "schreiben")
        for session in (self._draft, self._final):
            self._transcribe(session, np.zeros(SAMPLE_RATE, np.float32))

    def voice(self, frame: np.ndarray) -> float:
        """Wahrscheinlichkeit, dass in diesen 32 ms jemand spricht."""
        return self._voice.stream_feed(frame).probs[-1]

    def forget(self) -> None:
        """Neues Mikrofon oder neues Gespraech: Der Nachhall des letzten Lauts darf nicht mehr als Stimme zaehlen."""
        self._voice.stream_reset()

    def start_turn(self, audio: np.ndarray) -> None:
        self._turn.stream_reset()
        self.tone = 0.0
        self.follow_turn(audio)

    def follow_turn(self, audio: np.ndarray) -> None:
        if probs := self._turn.stream_feed(audio).probs:
            self.tone = probs[-1]

    async def draft(self, audio: np.ndarray) -> str:
        """Schneller Zwischenstand, waehrend noch gesprochen wird."""
        return await asyncio.get_running_loop().run_in_executor(self._draft_thread, self._transcribe, self._draft, audio)

    async def final(self, audio: np.ndarray) -> str:
        return await asyncio.get_running_loop().run_in_executor(self._final_thread, self._transcribe, self._final, audio)

    @staticmethod
    def _transcribe(session: transcribe_cpp.Session, audio: np.ndarray) -> str:
        try:
            # „verbatim“ behaelt „mhm“ und „äh“. Daran erkennen die Gespraechsregeln Zuhoeren und Nachdenken.
            text = session.run(np.concatenate([_PAD, audio, _PAD]), language="de", transcript_style="verbatim").text
        except transcribe_cpp.OutputTruncated:
            return ""  # Das Modell hat sich in einer Wiederholung verfangen, meist bei Geraeuschen.
        return re.sub(r"\s+", " ", text).strip()
