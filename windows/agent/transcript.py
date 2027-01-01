"""Die Mitschrift fuer die Oberflaeche. Sie entsteht aus den gesendeten Nachrichten und uebersteht auch einen Neustart des Programms."""

from __future__ import annotations

import contextlib
import json
import logging
import time
from pathlib import Path
from typing import Any

from .vault import write_atomic

log = logging.getLogger("agent.transcript")

_LIMIT = 3000
_SHOWN = 400  # So viel bekommt eine Oberflaeche beim Verbinden.
_KEYS = {"user": "turn", "agent": "id", "tool": "id", "note": "id", "bell": "id"}
_LASTING = ("user", "agent", "note", "bell")  # Ergebnisse von MCP-Servern bleiben nicht auf der Festplatte.


def _erase(file: Path) -> bool:
    """Loeschen, oder wenigstens leeren, falls ein anderes Programm die Datei offen haelt. Bliebe sie, staende nach dem naechsten Start alles wieder da."""
    for pause in (0.02, 0.05, 0.1, 0):
        try:
            file.unlink(missing_ok=True)
            return True
        except OSError:  # Meist haelt sie nur kurz ein Virenscanner oder eine Sicherung fest.
            time.sleep(pause)
    try:
        file.open("w").close()
        return True
    except OSError as error:
        log.warning("Verlauf laesst sich nicht loeschen: %s", error)
        return False


class Transcript:
    def __init__(self, file: Path | None = None) -> None:
        self.items: list[dict[str, Any]] = []
        self.forgotten = 0  # Ab dieser Runde erinnert sich der Agent.
        self.open: int | None = None  # Diese Antwort laeuft gerade.
        self.partial: dict[str, Any] | None = None  # So weit ist der Satz des Nutzers mitgelesen.
        self._file = file
        if file and file.exists():
            self._load(file)

    def _load(self, file: Path) -> None:
        lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in lines:
            with contextlib.suppress(ValueError, KeyError, TypeError):  # Eine halbe Zeile nach einem Absturz
                item = json.loads(line)
                self._put(item | {"turn": int(item["turn"])} if item["kind"] in ("user", "agent") else item)
        for item in self.items:
            if item["kind"] == "user":
                item["frame"] = None  # Die Bilder gab es nur im Arbeitsspeicher.
            elif item["kind"] == "note" and item["state"] == "running":
                item |= {"state": "error", "text": f"{item['text']}: nicht fertig geworden, weil der Agent beendet wurde"}
        self.forgotten = self.last("turn") + 1 if self.items else 0
        if len(lines) > len(self.items):
            self._rewrite()

    def last(self, key: str) -> int:
        """Hoechste vergebene Nummer: `turn` fuer Runden, `id` fuer Antworten"""
        return max((item[key] for item in self.items if item["kind"] == "agent" or (key == "turn" and item["kind"] == "user")), default=0)

    @property
    def latest(self) -> list[dict[str, Any]]:
        return self.items[-_SHOWN:]

    def keep(self, file: Path | None) -> bool:
        """Ab jetzt in dieser Datei behalten, oder gar nicht mehr. Falsch: Die bisherige liess sich nicht loeschen."""
        old, self._file = self._file, file
        if file:
            self._rewrite()
        return file is not None or old is None or _erase(old)

    def clear(self) -> bool:
        """Falsch: Auf der Platte steht der Verlauf noch."""
        self.items.clear()
        self.forgotten, self.open, self.partial = 0, None, None
        return self._file is None or _erase(self._file)

    def apply(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Nachricht uebernehmen. Liefert, was damit fertig gesagt ist."""
        match message["type"]:
            case "user_partial":
                self.partial = {"turn": message["turn"], "text": message["text"]}
            case "user_drop":
                self.partial = None
            case "user_final":
                self.partial = None
                return self._keep(self._put({"kind": "user"} | {key: message[key] for key in ("turn", "text", "frame", "typed")}))
            case "agent_begin":
                self.open = message["id"]
                self._put({"kind": "agent", "turn": message["turn"], "id": message["id"], "text": "", "cut": False})
            case "agent_text":
                if item := self._find("agent", message["id"]):
                    item["text"] += message["text"]
            case "agent_end":
                if self.open == message["id"]:
                    self.open = None
                if item := self._find("agent", message["id"]):
                    item |= {"text": message["text"], "cut": message["cut"]}
                    if item["text"]:
                        return self._keep(item)
                    self.items.remove(item)
            case "tool" if message["state"] != "running" and not self._find("tool", message["id"]):
                pass  # Der Verlauf wurde geloescht, waehrend es lief. Sonst staende es samt Angaben wieder da.
            case "tool" | "note" as kind:
                item = self._put({"kind": kind} | {key: value for key, value in message.items() if key != "type"})
                if kind == "note":
                    self._keep(item)
            case "bell":  # Karte einer Erinnerung. Ist der Verlauf geloescht, soll nicht nur noch ihr Ende dastehen.
                if message["state"] != "erledigt" or self._find("bell", message["id"]):
                    self._keep(self._put({"kind": "bell"} | {key: value for key, value in message.items() if key != "type"}))
            case "forgotten":
                self.forgotten = message["turn"]
            case "backchannel":
                self._put({"kind": "backchannel", "text": message["text"]})
        return None

    def _put(self, item: dict[str, Any]) -> dict[str, Any]:
        key = _KEYS.get(item["kind"])
        if key and (known := self._find(item["kind"], item[key])):
            known.update(item)
            return known
        item.setdefault("time", int(time.time()))
        # Ein Auftrag kann 30 Werkzeuge brauchen. Ihre Karten stehen vor der Antwort, die gerade laeuft, damit sie unten bleibt.
        running = self._find("agent", self.open) if item["kind"] == "tool" and self.open is not None else None
        self.items.insert(self.items.index(running) if running else len(self.items), item)
        del self.items[:-_LIMIT]
        return item

    def _find(self, kind: str, number: Any) -> dict[str, Any] | None:
        return next((item for item in reversed(self.items) if item["kind"] == kind and item[_KEYS[kind]] == number), None)

    def _keep(self, item: dict[str, Any]) -> dict[str, Any]:
        if self._file:
            try:
                with self._file.open("a", encoding="utf-8", newline="\n") as file:
                    file.write(json.dumps(item, ensure_ascii=False) + "\n")
            except OSError as error:  # Das Gespraech geht vor.
                log.warning("Verlauf laesst sich nicht speichern: %s", error)
        return item

    def _rewrite(self) -> None:
        assert self._file is not None
        write_atomic(self._file, "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in self.items if item["kind"] in _LASTING))
