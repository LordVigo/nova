"""PC Vision: welche Fenster zur Auswahl stehen, wie eines laufend zu sehen ist, und was geschieht, wenn es verschwindet.

    .venv/Scripts/python.exe -m unittest tests.test_screen

Fenster, Monitore und deren Bilder sind hier erfunden. Ob Windows wirklich welche liefert, zeigt `-m tests.live_screen`.
"""

import io
import os
import threading
import time
import unittest
from dataclasses import replace
from unittest.mock import patch

from PIL import Image

from agent import capture, screen
from agent.capture import Monitor, Window

EDITOR = Window(7, 4711, "notiz.txt", width=800, height=600)


def drawn(colour: str, size: tuple[int, int] = (800, 600)) -> Image.Image:
    return Image.new("RGB", size, colour)


def middle(jpeg: bytes) -> tuple[tuple[int, int], str]:
    """Groesse und Farbe eines Bilds, das bei Nova ankam"""
    with Image.open(io.BytesIO(jpeg)) as image:
        red, _, blue = image.getpixel((image.width // 2, image.height // 2))
        return image.size, "red" if red > blue else "blue"


class Eye:
    """Eine Aufnahme, bei der der Test bestimmt, was sie sieht. Wie bei Windows gibt es ein Bild nur, wenn sich etwas geaendert hat."""

    def __init__(self, desk: "Desk", target: Window | Monitor, *manner) -> None:
        self.desk, self.target, self.manner = desk, target, manner
        self.stale = self.closed = False
        self.seen: Image.Image | None = None

    def take(self) -> Image.Image | None:
        now = self.desk.picture
        if self.stale or now is self.seen:
            return None
        if isinstance(now, OSError):
            raise now
        if self.seen and self.seen.size != now.size:
            self.stale = True
            return None
        self.seen = now
        return now

    def close(self) -> None:
        self.closed = True
        self.desk.log.append("zu")


class Desk:
    """Ein PC mit diesen Fenstern. Ersetzt alles, was sonst Windows gefragt wird."""

    def __init__(self, case: unittest.TestCase, *windows: Window, monitors=(Monitor(1, 1920, 1080),), console: int = 0) -> None:
        self.windows, self.hidden, self.locked = [*windows], False, False
        self.picture: Image.Image | OSError = drawn("red")  # Das ist gerade zu sehen.
        self.eyes: list[Eye] = []
        self.log: list[str] = []
        for name, answer in {
            "windows": lambda: [*self.windows], "monitors": lambda: [*monitors], "exists": lambda target: target in (*self.windows, *monitors),
            "program": lambda window: f"Programm {window.process}", "console": lambda: console, "hidden": lambda _: self.hidden, "locked": lambda: self.locked,
            "Eye": self.open, "real_pixels": lambda: None, "stay_on": lambda: self.log.append("bleibt an"),
        }.items():  # fmt: skip
            case.enterContext(patch.object(capture, name, answer))

    def open(self, *values) -> Eye:
        if isinstance(self.picture, OSError):
            raise self.picture
        self.eyes.append(Eye(self, *values))
        self.log.append("auf")
        return self.eyes[-1]


class Choice(unittest.TestCase):
    def test_the_scale_is_the_one_from_the_page(self):
        """So rechnete die Seite, als Chrome den Bildschirm aufnahm. Alle Messungen in docs/messungen.md beruhen darauf."""
        for size, wanted, small in (
            ((1920, 1080), 0.6667, (1280, 720)), ((2560, 1600), 0.5, (1280, 800)), ((3840, 2160), 0.4723, (1814, 1020)), ((800, 600), 1, (800, 600)),
            ((5120, 1440), 0.5, (2560, 720)), ((2561, 1601), 0.5, (1281, 801)),  # Hier rundet Python von sich aus anders als JavaScript.
        ):  # fmt: skip
            with self.subTest(size):
                self.assertAlmostEqual(screen.scale(*size), wanted, 4)
                self.assertEqual(screen.shrunk(*size), small)

    def test_sources_leave_out_what_nobody_sees(self):
        others = {
            "unsichtbar": {"visible": False}, "auf einem anderen Desktop": {"cloaked": True}, "Nova selbst": {"process": os.getpid()},
            "ohne Titel": {"title": ""}, "Werkzeugleiste": {"tool": True}, "gehört zu einem anderen": {"owned": True},
            "Schreibtisch": {"frame": "Progman"}, "winzig": {"width": 1},
        }  # fmt: skip
        nobody = [replace(EDITOR, handle=20 + number, **change) for number, change in enumerate(others.values())]
        Desk(self, *nobody, EDITOR, replace(EDITOR, handle=99), console=99)  # In der Konsole mit der Nummer 99 laeuft Nova.
        self.assertEqual([one["id"] for one in screen.sources()], ["monitor:1", "window:7"])

    def test_monitors_come_first_and_the_last_choice_on_top(self):
        small = replace(EDITOR, handle=8, process=5, title="Rechnung", minimized=True, width=0, height=0)
        Desk(self, small, EDITOR, monitors=(Monitor(1, 1920, 1080), Monitor(2, 1280, 1024)))
        self.assertEqual(
            screen.sources(),
            [
                {"id": "monitor:1", "kind": "monitor", "title": "Bildschirm 1", "program": "", "minimized": False},
                {"id": "monitor:2", "kind": "monitor", "title": "Bildschirm 2", "program": "", "minimized": False},
                {"id": "window:7", "kind": "window", "title": "notiz.txt", "program": "Programm 4711", "minimized": False},
                {"id": "window:8", "kind": "window", "title": "Rechnung", "program": "Programm 5", "minimized": True},  # Davon gibt es gerade kein Bild.
            ],
        )
        self.assertEqual([one["id"] for one in screen.sources("window:7")], ["window:7", "monitor:1", "monitor:2", "window:8"])
        self.assertEqual([one["id"] for one in screen.sources("window:12")][0], "monitor:1")  # Gibt es nicht mehr.

    def test_a_single_monitor_needs_no_number(self):
        Desk(self)
        self.assertEqual([one["title"] for one in screen.sources()], ["Ganzer Bildschirm"])

    def test_previews_are_small_and_only_of_what_is_listed(self):
        desk = Desk(self, EDITOR, replace(EDITOR, handle=9, visible=False))
        self.assertEqual(middle(screen.preview("window:7")), ((320, 240), "red"))
        self.assertEqual((desk.eyes[0].manner, desk.eyes[0].closed), ((False, 0), True))  # Ohne Rahmen, sonst blitzten alle Fenster auf.
        for source in ("window:9", "window:12", "monitor:2", "", "x"):  # Ein Handy soll nicht ansehen koennen, was niemand sieht.
            self.assertIsNone(screen.preview(source), source)
        desk.hidden = True
        self.assertIsNone(screen.preview("window:7"))
        desk.hidden, desk.picture = False, OSError("Dieses Fenster laesst sich nicht aufnehmen")
        with self.assertLogs("agent.screen", "WARNING"):
            self.assertIsNone(screen.preview("window:7"))


class Watching(unittest.TestCase):
    """Eine Freigabe laeuft in ihrem eigenen Faden."""

    def setUp(self):
        for name, value in (("_TICK", 0.002), ("_CHECK", 0.01), ("_REST", 0.01)):
            self.enterContext(patch.object(screen, name, value))
        self.pictures: list[tuple[tuple[int, int], str]] = []
        self.states: list[str] = []

    def watch(self, source: str = "window:7") -> screen.Share:
        share = screen.Share(source, lambda _, jpeg: self.pictures.append(middle(jpeg)), lambda _, state: self.states.append(state))
        self.addCleanup(share.close)
        return share

    def until(self, condition) -> None:
        late = time.monotonic() + 3
        while not condition():
            if time.monotonic() > late:
                self.fail(f"Darauf wurde vergeblich gewartet: {self.states}, {self.pictures}")
            time.sleep(0.002)

    def test_a_quiet_window_is_sent_once(self):
        desk = Desk(self, EDITOR)
        share = self.watch()
        self.until(lambda: self.pictures)
        desk.picture = drawn("red")  # Windows meldet eine Aenderung, aber zu sehen ist dasselbe.
        self.until(lambda: desk.eyes[0].seen is desk.picture)
        time.sleep(0.02)
        self.assertEqual((self.states, self.pictures), (["live"], [((800, 600), "red")]))
        self.assertEqual(share.source, {"id": "window:7", "kind": "window", "title": "notiz.txt", "program": "Programm 4711"})
        self.assertEqual((desk.eyes[0].manner, desk.log), ((True, screen.PAUSE), ["bleibt an", "auf"]))
        desk.picture = drawn("blue")
        self.until(lambda: len(self.pictures) == 2)
        share.again()
        self.assertEqual(self.pictures[1:], [((800, 600), "blue")] * 2)  # Wer das letzte Bild verlor, bekommt es noch einmal.

    def test_large_ones_are_made_smaller(self):
        Desk(self, EDITOR).picture = drawn("blue", (1920, 1080))
        self.watch("monitor:1")
        self.until(lambda: self.pictures)
        self.assertEqual(self.pictures, [((1280, 720), "blue")])

    def test_another_size_is_seen_whole(self):
        """Windows behaelt die Groesse vom Oeffnen und schneidet danach ab. Die neue Aufnahme beginnt vor dem Ende der alten, sonst blinkt der Rahmen."""
        desk = Desk(self, EDITOR)
        self.watch()
        self.until(lambda: self.pictures)
        desk.picture = drawn("red", (600, 500))
        self.until(lambda: len(self.pictures) == 2)
        self.assertEqual((self.pictures[1], desk.log), (((600, 500), "red"), ["bleibt an", "auf", "auf", "zu"]))

    def test_what_is_hidden_or_locked_is_not_seen(self):
        desk = Desk(self, EDITOR)
        share = self.watch()
        self.until(lambda: self.pictures)
        for name, state in (("hidden", "minimized"), ("locked", "locked")):
            with self.subTest(state):
                setattr(desk, name, True)
                self.until(lambda state=state: self.states[-1] == state and desk.eyes[-1].closed)
                before = len(self.pictures)
                share.again()
                desk.picture = drawn("blue")
                time.sleep(0.03)
                self.assertEqual(len(self.pictures), before)
                setattr(desk, name, False)
                self.until(lambda before=before: self.states[-1] == "live" and len(self.pictures) > before)  # Von selbst wieder da
        self.assertEqual(self.states, ["live", "minimized", "live", "locked", "live"])

    def test_a_closed_window_is_the_end(self):
        desk = Desk(self, EDITOR)
        share = self.watch()
        self.until(lambda: self.pictures)
        desk.windows = [replace(EDITOR, process=5)]  # Windows vergibt die Nummern neu. Das hier gehoert einem anderen Programm.
        self.until(lambda: self.states == ["live", "lost"])
        self.until(lambda: desk.eyes[0].closed)
        self.assertEqual((share.state, share.source["title"]), ("lost", "notiz.txt"))

    def test_what_is_already_gone_is_lost_at_once(self):
        Desk(self)
        share = self.watch()
        self.until(lambda: self.states == ["lost"])
        self.assertIsNone(share.source)

    def test_a_stumble_is_forgiven_but_not_forever(self):
        """Etwa wenn der Grafiktreiber neu startet"""
        desk = Desk(self, EDITOR)
        self.watch()
        self.until(lambda: self.pictures)
        with self.assertLogs("agent.screen", "WARNING"):
            desk.picture = OSError("Das Geraet ist weg")
            time.sleep(0.015)
            desk.picture = drawn("blue")
            self.until(lambda: len(self.pictures) == 2)
        self.assertEqual(self.states, ["live"])
        with self.assertLogs("agent.screen", "WARNING"):
            desk.picture = OSError("Das Geraet ist weg")
            self.until(lambda: self.states == ["live", "lost"])

    def test_nothing_comes_after_the_end(self):
        desk = Desk(self, EDITOR)
        share = self.watch()
        self.until(lambda: self.pictures)
        share.close()
        share.again()
        desk.picture = drawn("blue")
        self.until(lambda: desk.eyes[0].closed)
        self.assertEqual((self.states, len(self.pictures)), (["live"], 1))
        self.until(lambda: not any(thread.name == "Bildschirm" for thread in threading.enumerate()))


if __name__ == "__main__":
    unittest.main()
