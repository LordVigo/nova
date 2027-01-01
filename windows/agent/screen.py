"""PC Vision: welche Fenster und Monitore zur Auswahl stehen, Vorschaubilder dazu, und eine Quelle laufend als Bild fuer Nova.

Eine Freigabe haengt an keinem Geraet. Sie laeuft am PC weiter, auch wenn das Gespraech zum Handy wandert.
"""

from __future__ import annotations

import io
import logging
import math
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal

from PIL import Image

from . import capture
from .capture import Target, Window

log = logging.getLogger("agent.screen")

type State = Literal["live", "minimized", "locked", "lost"]

PAUSE = 0.45  # Sekunden zwischen zwei Bildern. Oefter sah auch die Seite nicht nach, und der letzte Stand kommt danach immer noch.
PREVIEW_WIDTH = 320
_TICK = 0.05  # Sekunden: So oft wird nach einem Bild gesehen,
_CHECK = 0.5  # und so oft, ob es die Quelle noch gibt und ob sie zu sehen ist.
_REST = 1.0  # Pause nach einem Fehler, etwa wenn der Grafiktreiber neu startet
_FAILURES = 4  # So viele hintereinander, dann ist die Freigabe zu Ende.
_FIRST = 0.5  # So lange wartet ein Vorschaubild. Gemessen sind 30 bis 130 ms.


# --- Groesse ----------------------------------------------------------------------


def scale(width: int, height: int) -> float:
    """Normale Schrift liest das Modell noch bei halber Groesse, kleine Fenster ganz. Mehr als 1,85 Millionen Bildpunkte kosten nur Zeit."""
    return min(1.0, max(0.5, math.sqrt(921_600 / (width * height))), math.sqrt(1_850_000 / (width * height)))


def shrunk(width: int, height: int) -> tuple[int, int]:
    factor = scale(width, height)
    return max(1, math.floor(width * factor + 0.5)), max(1, math.floor(height * factor + 0.5))  # `round` ginge bei 0,5 zur geraden Zahl.


def _pack(image: Image.Image, size: tuple[int, int], quality: int) -> bytes:
    data = io.BytesIO()
    (image if size == image.size else image.resize(size, Image.Resampling.LANCZOS)).save(data, "JPEG", quality=quality)
    return data.getvalue()


# --- Auswahl ----------------------------------------------------------------------


def _worth_showing(window: Window, console: int) -> bool:
    """Was auch Alt+Tab zeigt, ohne Nova selbst"""
    return (
        window.visible
        and not (window.cloaked or window.tool or window.owned)
        and bool(window.title)
        and window.process != os.getpid()
        and window.handle != console
        and window.frame not in ("Progman", "WorkerW", "Button")  # Schreibtisch und Startknopf
        and (window.minimized or min(window.width, window.height) > 40)
    )


def _listed() -> list[tuple[Target, dict[str, Any]]]:
    """Monitore, dann Fenster, das vorderste zuerst und minimierte zuletzt. Nur davon gibt es Bilder, sonst koennte ein Handy auch verborgene ansehen."""
    monitors, console = capture.monitors(), capture.console()
    found: list[tuple[Target, dict[str, Any]]] = []
    for monitor in monitors:
        title = f"Bildschirm {monitor.number}" if len(monitors) > 1 else "Ganzer Bildschirm"
        found.append((monitor, {"id": f"monitor:{monitor.number}", "kind": "monitor", "title": title, "program": "", "minimized": False}))
    for window in sorted(capture.windows(), key=lambda window: window.minimized):
        if _worth_showing(window, console):
            about = {"title": window.title, "program": capture.program(window), "minimized": window.minimized}
            found.append((window, {"id": f"window:{window.handle}", "kind": "window", **about}))
    return found


def _find(source: str) -> tuple[Target | None, dict[str, Any] | None]:
    return next((entry for entry in _listed() if entry[1]["id"] == source), (None, None))


def _look(target: Target | None) -> State:
    if target is None or not capture.exists(target):
        return "lost"
    if capture.locked():
        return "locked"
    return "minimized" if capture.hidden(target) else "live"


def _preview(source: str) -> bytes | None:
    target, _ = _find(source)
    if _look(target) != "live":
        return None
    try:
        eye = capture.Eye(target, False, 0)  # Ohne Rahmen, sonst blitzte um jedes Fenster der Auswahl einer auf.
        try:
            late = time.monotonic() + _FIRST
            while (image := eye.take()) is None and time.monotonic() < late:
                time.sleep(0.002)
        finally:
            eye.close()
    except OSError as error:
        log.warning("Ein Vorschaubild ist nicht gelungen: %s", error)
        return None
    if image is None:
        return None
    width = min(PREVIEW_WIDTH, image.width)
    return _pack(image, (width, max(1, round(image.height * width / image.width))), 75)


_worker = ThreadPoolExecutor(1, "Vorschau", lambda: capture.real_pixels())  # Ein Faden, denn jeder braucht sein eigenes Grafikgeraet.


def sources(last: str = "") -> list[dict[str, Any]]:
    """Was sich freigeben laesst. `last`: Die zuletzt benutzte Quelle steht ganz oben."""
    return _worker.submit(lambda: sorted((about for _, about in _listed()), key=lambda about: about["id"] != last)).result()


def preview(source: str) -> bytes | None:
    """JPEG. None, wenn es davon gerade nichts zu sehen gibt. Dauert, also nicht in der Schleife des Gespraechs aufrufen."""
    return _worker.submit(_preview, source).result()


# --- Freigabe ---------------------------------------------------------------------


class Share:
    """Eine Quelle laufend ansehen.

    Beide Rueckrufe kommen aus einem eigenen Faden. Sie nennen die Freigabe, denn von der vorigen ist vielleicht noch etwas unterwegs.
    """

    def __init__(self, source: str, on_picture: Callable[[Share, bytes], None], on_state: Callable[[Share, State], None]) -> None:
        self.source: dict[str, Any] | None = None  # `id`, `kind`, `title` und `program`. None: Es gibt sie nicht.
        self.state: State | None = None
        self._id, self._on_picture, self._on_state = source, on_picture, on_state
        self._last: bytes | None = None
        self._done = threading.Event()
        threading.Thread(target=self._run, name="Bildschirm", daemon=True).start()

    def close(self) -> None:
        self._done.set()  # Der Faden raeumt selbst auf, darauf muss niemand warten.

    def again(self) -> None:
        """Das letzte Bild noch einmal schicken. Ein ruhiges Fenster liefert von sich aus keins mehr."""
        if (jpeg := self._last) and not self._done.is_set():
            self._on_picture(self, jpeg)

    def _tell(self, state: State) -> None:
        if state != self.state and not self._done.is_set():
            self.state, self._last = state, None  # Was vorher zu sehen war, gilt nicht mehr.
            self._on_state(self, state)

    def _run(self) -> None:
        try:
            capture.stay_on()
            capture.real_pixels()
            target, about = _find(self._id)
            if about:
                self.source = {name: about[name] for name in ("id", "kind", "title", "program")}
            self._watch(target)
        except Exception:
            log.exception("Die Aufnahme des Bildschirms ist abgebrochen")
            self._tell("lost")

    def _watch(self, target: Target | None) -> None:
        eye: capture.Eye | None = None
        check, failures = 0.0, 0
        while not self._done.wait(_TICK) and self.state != "lost":
            if time.monotonic() >= check:
                check = time.monotonic() + _CHECK
                self._tell(_look(target))
            before, image = eye, None
            try:
                if self.state != "live":
                    eye = None
                elif eye is None or eye.stale:
                    eye = capture.Eye(target, True, PAUSE)
                if eye:
                    image = eye.take()
            except OSError as error:
                log.warning("Die Aufnahme des Bildschirms beginnt neu: %s", error)
                eye, failures = None, failures + 1
                if failures >= _FAILURES or self._done.wait(_REST):
                    self._tell("lost")
            if before and before is not eye:
                before.close()  # Erst nach dem Oeffnen der neuen, sonst blinkt der Rahmen von Windows.
            if image:
                failures = 0
                self._show(_pack(image, shrunk(*image.size), 85))
        if eye:
            eye.close()

    def _show(self, jpeg: bytes) -> None:
        """Windows meldet auch Aenderungen, die nach dem Verkleinern niemand mehr sieht."""
        if jpeg != self._last and not self._done.is_set():
            self._last = jpeg
            self._on_picture(self, jpeg)
