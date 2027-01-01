"""Misst, wie warm der Prozessor ist. Lange Schreibarbeiten (`Llama.write`) und lange Auftraege (`Dialog._cool_down`) machen danach Pause.

Der Wert kommt direkt aus den Leistungsindikatoren von Windows. Das dauert 1 bis 5 ms und kostet anders als ein PowerShell-Aufruf kaum Rechenzeit.
"""

from __future__ import annotations

import contextlib
import ctypes
import functools
from collections.abc import Callable
from ctypes import wintypes

_LIBRARY = "pdh"
_SENSOR = r"\Thermal Zone Information(\_TZ.CPUZ)\Temperature"  # in Kelvin
_DOUBLE = 0x200

HOT, COOL = 88, 75  # Grad: Ab da ruht, was warten kann, bis der Prozessor wieder so kuehl ist. Nach einer Minute Schreiben am Stueck waeren es sonst 90.
REST = 240  # Sekunden: Laenger dauert keine Pause. Vielleicht haelt ein anderes Programm den Prozessor warm.


class _Value(ctypes.Structure):
    _fields_ = [("status", wintypes.DWORD), ("value", ctypes.c_double)]


def degrees() -> float:
    """Der Prozessor in Grad. 0: Dieser Rechner hat keinen solchen Fuehler. Das erste Mal dauert eine Viertelsekunde."""
    kelvin = gauge()()
    return kelvin - 273 if kelvin else 0.0


@functools.cache
def gauge() -> Callable[[], float]:
    """Einmal anlegen, dann bleibt die Abfrage offen."""
    query, counter = ctypes.c_void_p(), ctypes.c_void_p()
    with contextlib.suppress(OSError):
        pdh = ctypes.WinDLL(_LIBRARY)
        if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)) == 0 and pdh.PdhAddEnglishCounterW(query, _SENSOR, 0, ctypes.byref(counter)) == 0:

            def read() -> float:
                value = _Value()
                pdh.PdhCollectQueryData(query)
                return value.value if pdh.PdhGetFormattedCounterValue(counter, _DOUBLE, None, ctypes.byref(value)) == 0 else 0.0

            return read
    return lambda: 0.0
