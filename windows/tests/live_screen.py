"""Prueft PC Vision mit echten Fenstern: Auswahl, Vorschau und Freigabe. Dauert rund 20 s und oeffnet dafuer zwei eigene Fenster.

    .venv/Scripts/python.exe -X utf8 -m tests.live_screen

Von allem anderen auf dem Bildschirm nennt es nur Anzahl, Groesse und Dauer, nie Titel oder Inhalt.
"""

from __future__ import annotations

import io
import subprocess
import sys
import time
from collections.abc import Callable

from PIL import Image

from agent import screen

TEAL, ORANGE = "#008080", "#ffa500"
WINDOW = """
import sys, threading, tkinter
title, place, colour = sys.argv[1:]
root = tkinter.Tk()
root.title(title)
root.geometry(place)
root.configure(bg=colour)
label = tkinter.Label(root, font=("Segoe UI", 20), bg=colour)
label.pack(expand=True)

orders = {
    "size": root.geometry, "hide": lambda _: root.iconify(), "show": lambda _: root.deiconify(), "text": lambda text: label.configure(text=text),
    "quit": lambda _: root.destroy(),
}

def listen():
    for line in sys.stdin:
        word, _, rest = line.strip().partition(" ")
        root.after(0, orders[word], rest)

threading.Thread(target=listen, daemon=True).start()
root.mainloop()
"""


class Own:
    """Ein eigenes Fenster, das auf Zuruf die Groesse aendert, verschwindet oder etwas anderes zeigt"""

    def __init__(self, title: str, place: str, colour: str) -> None:
        self._process = subprocess.Popen([sys.executable, "-c", WINDOW, title, place, colour], stdin=subprocess.PIPE, text=True, encoding="utf-8")
        self.title = title

    def __call__(self, order: str) -> None:
        self._process.stdin.write(order + "\n")
        self._process.stdin.flush()

    def end(self) -> None:
        self._process.terminate()


class Check:
    def __init__(self) -> None:
        self.failed = 0

    def __call__(self, name: str, fine: bool, detail: object = "") -> None:
        self.failed += not fine
        print("ok      " if fine else "FEHLER  ", name, detail)


def seen(jpeg: bytes | None) -> tuple[tuple[int, int], str]:
    """Groesse und Farbe unten in der Mitte, wo in den eigenen Fenstern nie Schrift steht"""
    if jpeg is None:
        return (0, 0), "nichts"
    with Image.open(io.BytesIO(jpeg)) as image:
        red, _, blue = image.getpixel((image.width // 2, image.height - 12))
        return image.size, "blaugruen" if blue > red + 60 else "orange" if red > blue + 60 else "anders"


def until(condition: Callable[[], object], seconds: float = 3) -> float | None:
    """Wie lange es dauerte. None: gar nicht"""
    begun = time.monotonic()
    while time.monotonic() - begun < seconds:
        if condition():
            return round(time.monotonic() - begun, 2)
        time.sleep(0.01)
    return None


def main() -> int:
    check = Check()
    behind, before = Own("Nova Probe hinten", "500x300+200+200", TEAL), Own("Nova Probe vorne", "700x500+150+150", ORANGE)
    try:
        until(lambda: sum(one["title"].startswith("Nova Probe") for one in screen.sources()) == 2, 10)
        time.sleep(0.5)
        begun = time.perf_counter()
        found = screen.sources()
        took = 1000 * (time.perf_counter() - begun)
        monitors = [one for one in found if one["kind"] == "monitor"]
        check("Monitore stehen vorn", bool(monitors) and found[: len(monitors)] == monitors, f"{len(monitors)} Monitore, {len(found)} Quellen in {took:.0f} ms")
        ours = {one["title"]: one for one in found if one["title"].startswith("Nova Probe")}
        check("Beide eigenen Fenster stehen in der Liste", len(ours) == 2, [one["program"] for one in ours.values()])
        mine = ours[behind.title]
        durations = []
        for one in found:
            begun = time.perf_counter()
            jpeg = screen.preview(one["id"])
            durations.append(round(1000 * (time.perf_counter() - begun)))
            if one is mine:
                size, colour = seen(jpeg)
                check("Vorschau eines verdeckten Fensters", size[0] == screen.PREVIEW_WIDTH and colour == "blaugruen", size)
        check("Vorschaubilder kommen schnell", sorted(durations)[len(durations) // 2] < 200, f"{durations} ms")

        pictures: list[tuple[tuple[int, int], str]] = []
        states: list[str] = []
        share = screen.Share(mine["id"], lambda _, jpeg: pictures.append(seen(jpeg)), lambda _, state: states.append(state))
        took = until(lambda: pictures)
        check("Freigabe eines verdeckten Fensters", states == ["live"] and pictures[0][1] == "blaugruen", f"{pictures[:1]} nach {took} s")
        time.sleep(1)
        check("Ein ruhiges Fenster schickt nur ein Bild", len(pictures) == 1, len(pictures))
        for order, what in (("text Zweiter Satz", "Neue Schrift"), ("size 620x380", "Neue Groesse")):
            count = len(pictures)
            behind(order)
            took = until(lambda count=count: len(pictures) > count)
            check(what, took is not None and pictures[-1][1] == "blaugruen", f"{pictures[-1][0]} nach {took} s")
        check("Das neue Bild ist groesser", pictures[-1][0][0] > pictures[0][0][0], (pictures[0][0], pictures[-1][0]))
        count = len(pictures)
        behind("hide")
        check("Minimiert", (took := until(lambda: states[-1] == "minimized")) is not None and len(pictures) == count, f"nach {took} s")
        behind("show")
        check("Wieder da", (took := until(lambda: states[-1] == "live" and len(pictures) > count)) is not None, f"nach {took} s")
        count = len(pictures)
        share.again()
        check("Noch einmal dasselbe Bild", len(pictures) == count + 1)
        behind("quit")
        check("Geschlossen", (took := until(lambda: states[-1] == "lost")) is not None, f"nach {took} s, {states}")
        share.close()

        sizes: list[tuple[int, int]] = []
        share = screen.Share("monitor:1", lambda _, jpeg: sizes.append(seen(jpeg)[0]), lambda *_: None)
        time.sleep(4)
        share.close()
        check("Ganzer Monitor", 1 <= len(sizes) <= 10 and len(set(sizes)) == 1, f"{len(sizes)} Bilder in 4 s, {sizes[:1]}")
    finally:
        behind.end()
        before.end()
    return check.failed


if __name__ == "__main__":
    sys.exit(main())
