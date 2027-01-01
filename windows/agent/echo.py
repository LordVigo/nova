"""Erkennt am Klang, ob das Mikrofon nur den Agenten selbst aufnimmt. Das faengt auf, was der Echo-Filter des Browsers durchlaesst."""

from __future__ import annotations

from itertools import pairwise

import numpy as np

# Ungefiltertes Echo kam in den Messungen auf 0,77 bis 0,93. Die Stimme des Nutzers kam auf hoechstens 0,48, wenn der Echo-Filter
# arbeitet, und auf hoechstens 0,76, wenn sie sich mit gleich lautem Echo mischt.
SAME, ALIKE = 0.75, 0.45

_WINDOW, _STEP = 0.032, 0.016  # Sekunden
_BINS = 257  # Ein Fenster von 32 ms liefert bei jeder Abtastrate dieselben Frequenzen, alle 31,25 Hz bis 8 kHz.


def _bands() -> np.ndarray:
    tones = np.arange(_BINS) * 31.25
    return np.array([(tones >= low) & (tones < high) for low, high in pairwise(np.geomspace(250, 6500, 21))], np.float32).T


_BANDS = _bands()


def _energy(sound: np.ndarray, rate: int) -> np.ndarray:
    """Energie in 20 Frequenzbaendern, alle 16 ms."""
    size, step = round(_WINDOW * rate), round(_STEP * rate)
    windows = np.lib.stride_tricks.sliding_window_view(sound, size)[::step] * np.hanning(size).astype(np.float32)
    return np.abs(np.fft.rfft(windows)[:, :_BINS]) ** 2 @ _BANDS


def _shape(energy: np.ndarray) -> np.ndarray:
    """Nur das Muster zaehlt: Lautstaerke und Klangfarbe von Lautsprecher und Raum fallen heraus."""
    loud = np.log(energy + energy.max() * 1e-3 + 1e-9)
    loud -= loud.mean(0)
    loud -= loud.mean(1, keepdims=True)
    return loud / (np.linalg.norm(loud) + 1e-9)


def similarity(heard: np.ndarray, heard_rate: int, played: np.ndarray, played_rate: int) -> float:
    """Wie sehr gleicht das Gehoerte irgendeiner Stelle des Abgespielten? 0 bis 1. `played` muss laenger sein als `heard`."""
    if len(heard) < _WINDOW * heard_rate or len(played) / played_rate < len(heard) / heard_rate:
        return 0.0
    pattern, source = _shape(_energy(heard, heard_rate)), _energy(played, played_rate)
    length = len(pattern)
    return max((float((pattern * _shape(source[at : at + length])).sum()) for at in range(len(source) - length + 1)), default=0.0)
