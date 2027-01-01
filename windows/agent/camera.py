"""Das neueste Bild der Kamera oder des Bildschirms, was sich darauf veraendert hat, und die Bilder, die der Verlauf zeigt."""

from __future__ import annotations

import io
import math
from dataclasses import dataclass, replace
from typing import Literal

import numpy as np
from PIL import Image

Source = Literal["camera", "screen"]

_LIMIT = 8_000_000
_RECENT = 40  # So viele Bilder warten darauf, dass ein Satz dazu kommt.
_KEPT = 400  # So viele Saetze zeigt eine Oberflaeche hoechstens.

# Kamera: So viele der 768 Bildfelder muessen sich deutlich aendern, rund ein Prozent der Flaeche.
_CELLS = 8
_CHANGED = 60.0  # Helligkeitsunterschied dieser Felder: Wer sich leicht bewegt, bleibt darunter, eine erhobene Hand liegt bei 100.

# Bildschirm: verglichen Bildpunkt fuer Bildpunkt, denn schon eine andere Ziffer zaehlt.
_PIXEL_CHANGED = 40
_PIXELS_SMALL = 4  # Zwei aehnliche Ziffern in verkleinerter Schrift
_PIXELS_BUSY = 1000  # Solange sich staendig etwas bewegt, lohnt das Einlesen im Voraus erst ab hier. Ein Mauszeiger genuegt nicht.

_TILE = 620_000  # Bildpunkte je Ausschnitt. Mehr als 280 Token verkleinert das Sprachmodell von sich aus, das sind 645.000.
_SEAM = 40  # Um so viel ueberlappen die Ausschnitte, sonst geht zerschnittene Schrift verloren.
_ACROSS = {1: ("",), 2: ("links", "rechts"), 3: ("links", "Mitte", "rechts")}
_DOWN = {1: ("",), 2: ("oben", "unten"), 3: ("oben", "Mitte", "unten")}


@dataclass(frozen=True)
class Part:
    """Ein Bild, wie es das Sprachmodell bekommt: das ganze Kamerabild oder ein Ausschnitt des Bildschirms."""

    jpeg: bytes
    outline: np.ndarray
    label: str = ""  # Nur beim Bildschirm: wo der Ausschnitt liegt
    grid: tuple[int, int] = (1, 1)  # und wie viele es nebeneinander und untereinander gibt

    def differs(self, other: Part, pixels: int = _PIXELS_SMALL) -> bool:
        if self.jpeg == other.jpeg:
            return False
        if self.outline.shape != other.outline.shape or self.label != other.label:
            return True
        if self.label:
            changed = (np.maximum(self.outline, other.outline) - np.minimum(self.outline, other.outline)).max(axis=2) > _PIXEL_CHANGED
            return int(changed.sum()) >= pixels and not _only_caret(changed)
        change = np.abs(self.outline - other.outline).ravel()
        return float(np.partition(change, -_CELLS)[-_CELLS:].mean()) > _CHANGED


@dataclass(frozen=True)
class Picture:
    number: int
    parts: tuple[Part, ...]

    def differs(self, other: Picture, *, calm: bool = True) -> bool:
        """Lohnt es sich, dieses Bild im Voraus einzulesen? `calm`: Der Bildschirm steht still, dann zaehlen auch Kleinigkeiten."""
        pixels = _PIXELS_SMALL if calm else _PIXELS_BUSY
        before = {part.label: part for part in other.parts}
        return len(before) != len(self.parts) or any(part.label not in before or part.differs(before[part.label], pixels) for part in self.parts)

    def after(self, other: Picture | None) -> Picture:
        """
        Dieses Bild, aber mit den schon eingelesenen Ausschnitten von `other`, soweit sie noch stimmen. Geaendertes kommt nach hinten:
        Das Sprachmodell liest nur ab der ersten Aenderung neu.
        """
        if other is None or {part.label for part in other.parts} != {part.label for part in self.parts}:
            return self
        mine = {part.label: part for part in self.parts}
        kept = [part for part in other.parts if not mine[part.label].differs(part)]
        fresh = [mine[part.label] for part in other.parts if mine[part.label].differs(part)]
        return replace(self, parts=(*kept, *fresh))


def _only_caret(changed: np.ndarray) -> bool:
    """Ein schmaler, hoher Strich ist die blinkende Schreibmarke."""
    rows, columns = np.flatnonzero(changed.any(axis=1)), np.flatnonzero(changed.any(axis=0))
    height, width = rows[-1] - rows[0] + 1, columns[-1] - columns[0] + 1
    return bool(width <= 4 and height >= 3 * width and height >= 8)


def _grid(width: int, height: int) -> tuple[int, int]:
    """So wenige Ausschnitte wie moeglich, und die moeglichst quadratisch."""
    needed = min(9, math.ceil(width * height / _TILE))
    choices = [(columns, rows) for columns in _ACROSS for rows in _DOWN if columns * rows >= needed]
    return min(choices, key=lambda grid: (grid[0] * grid[1], abs(math.log(width / grid[0] * grid[1] / height))))


def _slices(length: int, count: int) -> list[tuple[int, int]]:
    seam = _SEAM // 2 if count > 1 else 0
    return [(max(0, length * i // count - seam), min(length, length * (i + 1) // count + seam)) for i in range(count)]


def _camera(jpeg: bytes) -> tuple[Part, ...]:
    with Image.open(io.BytesIO(jpeg), formats=["JPEG"]) as image:
        image.draft("L", (160, 120))
        outline = np.asarray(image.convert("L").resize((32, 24)), np.float32)
    return (Part(jpeg, outline - outline.mean()),)


def _screen(jpeg: bytes) -> tuple[Part, ...]:
    parts = []
    with Image.open(io.BytesIO(jpeg), formats=["JPEG"]) as file:
        image = file.convert("RGB")
    columns, rows = _grid(*image.size)
    for row, (top, bottom) in zip(_DOWN[rows], _slices(image.height, rows), strict=True):
        for column, (left, right) in zip(_ACROSS[columns], _slices(image.width, columns), strict=True):
            tile, data = image.crop((left, top, right, bottom)), io.BytesIO()
            tile.save(data, "JPEG", quality=90)
            parts.append(Part(data.getvalue(), np.asarray(tile), " ".join(filter(None, (row, column))) or "ganz", (columns, rows)))
    return tuple(parts)


class Album:
    """
    Bilder zu Saetzen im Verlauf. Sie kommen von einem Geraet, zu sehen sind sie auf allen. Es gibt sie nur im Arbeitsspeicher: Was die Kamera sieht, kommt
    nicht auf die Festplatte.
    """

    def __init__(self) -> None:
        self._recent: dict[int, bytes] = {}
        self._kept: dict[int, bytes] = {}

    def add(self, number: int, jpeg: bytes) -> None:
        self._recent[number] = jpeg
        if len(self._recent) > _RECENT:
            del self._recent[next(iter(self._recent))]

    def keep(self, number: int) -> None:
        """Dieses Bild gehoert zu einem Satz und bleibt."""
        if jpeg := self._recent.get(number):
            self._kept[number] = jpeg
            if len(self._kept) > _KEPT:
                del self._kept[next(iter(self._kept))]

    def find(self, number: int) -> bytes | None:
        return self._recent.get(number) or self._kept.get(number)

    def clear(self) -> None:
        self._recent.clear()
        self._kept.clear()


class Camera:
    def __init__(self) -> None:
        self.newest: Picture | None = None
        self.album = Album()

    def add(self, number: int, jpeg: bytes, source: Source = "camera") -> None:
        if len(jpeg) > _LIMIT:
            return
        try:
            self.newest = Picture(number, (_screen if source == "screen" else _camera)(jpeg))
        except (OSError, Image.DecompressionBombError):
            return
        self.album.add(number, jpeg)

    def clear(self) -> None:
        """Was zu sehen war, gilt nicht mehr. Im Verlauf bleibt es."""
        self.newest = None
