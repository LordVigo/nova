"""Der Gespraechsverlauf. Er waechst, bis er zu lang wird, dann werden die aeltesten Runden vergessen."""

from __future__ import annotations

import base64
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from .camera import Part

CHARS_PER_TOKEN = 3.6  # Startwert fuer Deutsch, wird an echten Zahlen nachgefuehrt.
IMAGE_TOKENS, TILE_TOKENS = 145, 275  # Kamerabild, Ausschnitt des Bildschirms


@dataclass
class Entry:
    role: Literal["user", "assistant", "tool"]
    text: str = ""
    note: str = ""  # Hinweis des Programms vor dem Text des Nutzers, etwa die Uhrzeit
    images: tuple[Part, ...] = ()
    calls: list[dict[str, Any]] = field(default_factory=list)
    call_id: str = ""
    turn: int = 0
    strange: bool = False  # Hier steht womoeglich etwas aus einer Webseite, einem Feed oder einem fremden Dienst.

    def remark(self, note: str) -> None:
        self.note = f"{self.note}. {note}" if self.note else note

    def message(self) -> dict[str, Any]:
        if self.role == "tool":
            return {"role": "tool", "tool_call_id": self.call_id, "content": self.text}
        if self.role == "assistant":
            return {"role": "assistant", "content": self.text} | ({"tool_calls": self.calls} if self.calls else {})
        text = f"[{self.note}] {self.text}".strip() if self.note else self.text
        if not self.images:
            return {"role": "user", "content": text}
        # Erst die Bilder, dann der Text: So lassen sich die Bilder schon einlesen, waehrend der Nutzer noch spricht.
        content = []
        for part in self.images:
            if part.label:
                content.append({"type": "text", "text": f"[Bildschirm jetzt, {part.label}]"})
            content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(part.jpeg).decode("ascii")}})
        return {"role": "user", "content": [*content, {"type": "text", "text": text}]}

    def size(self) -> int:
        """Ungefaehre Laenge in Zeichen, Bilder umgerechnet."""
        calls = sum(len(call["function"]["name"]) + len(call["function"]["arguments"]) for call in self.calls)
        return len(self.text) + len(self.note) + calls + 16 + int(sum(TILE_TOKENS if part.label else IMAGE_TOKENS for part in self.images) * CHARS_PER_TOKEN)

    def sightless(self) -> Entry:
        """Fuer ein Modell, das diese Bilder nicht mehr lesen soll. Der Eintrag selbst behaelt sie."""
        if not self.images:
            return self
        copy = replace(self, images=())
        copy.remark("Bild von damals")
        return copy


def last_screen(entries: Iterable[Entry]) -> dict[str, Part]:
    """Was das Sprachmodell vom Bildschirm zuletzt gesehen hat, je Ausschnitt."""
    known: dict[str, Part] = {}
    for entry in entries:
        for part in entry.images:
            if part.label:
                if any(old.grid != part.grid for old in known.values()):  # Eine andere Aufteilung kommt immer vollstaendig.
                    known = {}
                known[part.label] = part
    return known


class Memory:
    def __init__(self) -> None:
        self.entries: list[Entry] = []
        self._chars_per_token = {False: CHARS_PER_TOKEN, True: CHARS_PER_TOKEN}  # `True` fuer Muse. Es zerlegt denselben Text in mehr Token als Gemma.

    def messages(self) -> list[dict[str, Any]]:
        return [entry.message() for entry in self.entries]

    def add(self, *entries: Entry) -> None:
        self.entries.extend(entries)

    def clear(self) -> None:
        self.entries.clear()

    def tokens(self) -> int:
        return self.estimate(sum(entry.size() for entry in self.entries))

    def estimate(self, characters: int, *, muse: bool = False) -> int:
        return int(characters / self._chars_per_token[muse])

    def calibrate(self, characters: int, tokens: int, *, muse: bool = False) -> None:
        """Schaetzung an einer echten Zaehlung ausrichten."""
        if tokens > 200:
            self._chars_per_token[muse] = min(6.0, max(2.0, characters / tokens))

    def forget(self, keep_tokens: int, *, muse: bool = False) -> int:
        """Aelteste Runden vergessen, bis hoechstens `keep_tokens` uebrig sind. Der Verlauf beginnt danach mit dem Nutzer."""
        budget = keep_tokens * self._chars_per_token[muse]
        start = len(self.entries)
        for index in range(len(self.entries) - 1, -1, -1):
            budget -= self.entries[index].size()
            if budget < 0:
                break
            if self.entries[index].role == "user":
                start = index
        if start == len(self.entries):  # Selbst die letzte Runde ist zu gross: wenigstens sie behalten.
            start = max((i for i, entry in enumerate(self.entries) if entry.role == "user"), default=0)
        del self.entries[:start]
        return start

    def images(self) -> int:
        return sum(len(entry.images) for entry in self.entries)

    def drop_images(self, keep: int) -> int:
        """Aeltere Bilder entfernen. Was darueber gesagt wurde, bleibt im Text erhalten."""
        found = [entry for entry in self.entries if entry.images]
        old = found[: max(0, len(found) - keep)]
        for entry in old:
            entry.images = ()
            entry.remark("Bild von damals")
        return len(old)
