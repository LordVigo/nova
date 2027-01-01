"""Ersatz fuer Novas Laute. Die echten sind mit Jette gesprochen und gehoeren nicht zum Repo."""

from __future__ import annotations

import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np

from agent import sounds, tts


# Sekunden: so lang wie die echten. Ob ein Laut ins Gedaechtnis kommt, haengt daran, wie viel davon zu hoeren war.
_LENGTHS = {
    "achso": 0.454, "glucksen": 1.104, "haha": 0.4575, "hm": 0.304, "lachen": 0.872, "raeuspern": 0.6475, "seufzen": 0.544, "tja": 0.34,
}  # fmt: skip


def _forget() -> None:
    tts.has_recordings.cache_clear()
    tts.recording.cache_clear()


def lend(test: unittest.TestCase, *, rate: int = tts.RATE) -> Path:
    """Fuer die Dauer eines Tests liegen alle Aufnahmen bereit, als Ton statt als Stimme."""
    folder = Path(test.enterContext(tempfile.TemporaryDirectory()))
    for name in sounds.NAMES:
        tone = (np.sin(np.arange(int(_LENGTHS[name] * rate)) * 2 * np.pi * 220 / rate) * 9000).astype(np.int16)
        with wave.open(str(folder / f"{name}.wav"), "wb") as file:
            file.setnchannels(1)
            file.setsampwidth(2)
            file.setframerate(rate)
            file.writeframes(tone.tobytes())
    test.enterContext(patch.object(tts, "_SOUNDS", folder))
    _forget()
    test.addCleanup(_forget)
    return folder
