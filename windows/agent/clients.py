"""Welche Geraete verbunden sind, welches davon Mikrofon und Stimme hat, und wer welche Nachricht bekommt.

Alle zeigen dasselbe Gespraech, aber nur eines hat den Ton. Ein Handy mit der App hat zwei Verbindungen: `core` fuer den Ton, `view` fuer die Ansicht. Im Browser
ist beides eins (`full`). Reisst die Verbindung mit dem Ton ab, wartet das Gespraech auf dieses Geraet, auf eine App stundenlang. Ein anderes bekommt ihn nie von
selbst.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal, NamedTuple

from starlette.websockets import WebSocket

from .phone import Device

log = logging.getLogger("agent.clients")

PC = "pc"
GRACE = 30.0  # Sekunden: So lange wartet das Gespraech auf einen Browser. Wurde die Seite geschlossen, sagt er das nicht.
# Sekunden: So lange wartet es auf die App. Sie schaltet sich bald selbst stumm und kommt wieder, sobald sie kann. Dann genuegt ein Druck auf Play.
STANDBY = 24 * 3600.0
SILENCE = 4.0  # Sekunden: Der Kern der App meldet sich im Gespraech jede Sekunde. Eine tote Leitung merkt das System erst nach Minuten.
JAM = 2000  # So viele Nachrichten duerfen auf eine Verbindung warten.
OFTEN = 0.1  # Sekunden: So oft erfahren die anderen hoechstens, wie laut es ist und wie weit gesprochen wurde.

Role = Literal["full", "view", "core"]


class App(NamedTuple):
    """Ein gekoppeltes Handy mit der App. Sie stellt Erinnerungen und Wecker selbst und meldet sich auch ohne den PC."""

    id: str
    name: str
    there: bool  # Ihr Kern ist gerade verbunden.


@dataclass(eq=False)
class Client:
    """Eine Verbindung"""

    device: str  # `PC` oder die Kennung des gekoppelten Geraets
    name: str
    kind: str  # „pc“, „app“ oder „browser“
    role: Role
    page: str = ""  # Daran erkennt sich dieselbe Seite nach einer Unterbrechung wieder.
    socket: WebSocket | None = None
    outbox: asyncio.Queue[str | bytes | None] = field(default_factory=asyncio.Queue)  # None: Danach wird getrennt.
    gone: asyncio.Event = field(default_factory=asyncio.Event)  # Sofort trennen, ohne das Wartende noch abzuschicken
    heard: float = 0.0  # Da kam zuletzt etwas von ihm.
    told: bool = False  # Er hat gesagt, was am Handy geschehen ist. Vorher bekommt er keinen Plan, denn darin staende noch, was dort laengst erledigt ist.
    armed: bool = False  # Er hat Erinnerungen und Wecker am Handy gestellt, und dort steht dem Klingeln nichts im Weg.

    @property
    def sounds(self) -> bool:
        return self.role != "view"

    @property
    def shows(self) -> bool:
        return self.role != "core"


# Das zeigt nur eine Seite. Den Kern der App weckte es bloss, die Token-Anzeige viermal in der Sekunde.
SHOWN = {"feeds", "mcp", "model", "note_progress", "notebook", "reminders", "settings", "stats", "tokens"}


class Clients:
    """Kennt alle Verbindungen und verteilt, was der Agent sagt."""

    def __init__(
        self, hello: Callable[[Client], dict[str, Any]] = lambda _: {"type": "hello"}, paired: Callable[[], Iterable[Device]] = tuple,
        admits: Callable[[], bool] = lambda: True,
    ) -> None:  # fmt: skip
        self.holder: str | None = None  # Dieses Geraet hat Mikrofon und Stimme. Nur waehrend eines Gespraechs.
        self.on_lost: Callable[[], None] = lambda: None  # Die Verbindung mit dem Ton ist weg.
        self.on_back: Callable[[], None] = lambda: None  # Sie ist wieder da.
        self.on_over: Callable[[], None] = lambda: None  # Sie kam nicht wieder.
        self._hello, self._paired, self._admits = hello, paired, admits  # `admits`: Duerfen Handys ueberhaupt herein?
        self._all: list[Client] = []
        self._announced: dict[str, Any] = {}
        self._timer: asyncio.TimerHandle | None = None  # Laeuft, solange auf das Geraet mit dem Ton gewartet wird.
        self._flushing: Client | None = None  # Diese Verbindung sollte zuletzt verstummen und meldet noch, was zu hoeren war.
        self._relayed = {"progress": (0.0, 0.0), "level": (0.0, 0.0)}  # Ab wann es wieder hinausgeht, und das Lauteste seit dem letzten Mal

    # --- Kommen und gehen

    def join(self, client: Client) -> None:
        """Ein Geraet kommt dazu, und das Gespraech laeuft weiter. Hatte es schon so eine Verbindung, gilt ab jetzt die neue."""
        if former := self.find(client.device, client.role):
            self._dismiss(former, {"type": "replaced"})
        self._all.append(client)
        self.tell(self._hello(client), [client])
        self.announce()
        if client is self.sounding:
            self._stop_waiting()
            self._open(client)
            if client.role == "full":  # Der Kern der App sagt gleich selbst, wie es um sein Mikrofon steht und ob dort gerade etwas anderes laeuft.
                self.on_back()

    def leave(self, client: Client) -> bool:
        """Liefert False, wenn sie schon abgeloest oder getrennt ist."""
        if client not in self._all:
            return False
        sounding = client is self.sounding
        self._all.remove(client)
        if sounding:
            self._lose()
        self.announce()
        return True

    def drop(self, client: Client) -> None:
        """Sofort trennen: Von dort kommt nichts mehr, oder dorthin geht nichts mehr durch."""
        client.gone.set()
        self.leave(client)

    def cut(self, device: str) -> None:
        """Dieses Geraet gehoert nicht mehr dazu. Was noch wartet, darf kurz hinaus. Nimmt es nichts mehr ab, kaeme das Ende sonst nie an die Reihe."""
        for client in [client for client in self._all if client.device == device]:
            self._dismiss(client)
            asyncio.get_running_loop().call_later(1, client.gone.set)
        self.announce()

    def changed(self) -> None:
        """Ein Geraet wurde gekoppelt oder entfernt, oder der Zugang ging auf oder zu. Wer nicht mehr hereindarf, auf den wartet niemand stundenlang."""
        if self._timer and not self._returns():
            left = self._timer.when() - asyncio.get_running_loop().time()
            self._wait(min(left, GRACE))
        self.announce()

    def _dismiss(self, client: Client, farewell: dict[str, Any] | None = None) -> None:
        sounding = client is self.sounding
        self._all.remove(client)
        if farewell:
            self.tell(farewell, [client])
        client.outbox.put_nowait(None)
        if sounding:
            self._lose()

    def find(self, device: str, role: Role) -> Client | None:
        return next((client for client in self._all if (client.device, client.role) == (device, role)), None)

    def online(self, device: str) -> bool:
        return any(client.device == device for client in self._all)

    async def watch(self) -> None:
        """Schweigt der Kern, der den Ton hat, ist seine Leitung tot. Im Gespraech meldet er sich auch dann, wenn er stumm ist."""
        loop = asyncio.get_running_loop()
        while True:
            before = loop.time()
            await asyncio.sleep(SILENCE / 8)
            now, client = loop.time(), self.sounding
            if client is None or client.role != "core":
                continue
            if now - before > SILENCE / 2:  # Das Programm selbst stand so lange still. Was der Kern geschickt hat, wartet noch.
                client.heard = now
            elif now - client.heard > SILENCE:
                log.warning("Von %s kommt nichts mehr, die Verbindung gilt als abgerissen.", client.kind)
                self.drop(client)

    # --- Der Ton

    @property
    def sounding(self) -> Client | None:
        """Die Verbindung mit dem Ton. Fehlt, wenn ihn niemand hat oder das Geraet gerade weg ist."""
        return self._voice_of(self.holder)

    @property
    def covered(self) -> bool:
        """Den Ton hat ein Handy, dessen App gerade nicht zu sehen ist. Dann hat Nova dort auch keine Kamera. Fehlt sein Kern, fehlt laengst auch die Ansicht."""
        return self.holder not in (None, PC) and not (self.sounding and self._receivers("camera"))

    def _voice_of(self, device: str | None) -> Client | None:
        return next((client for client in self._all if client.device == device and client.sounds), None)

    def give(self, device: str | None) -> None:
        """Dieses Geraet bekommt Mikrofon und Stimme, bei None niemand."""
        if device == self.holder:
            return
        self._stop_waiting()
        if before := self.sounding:
            self.tell({"type": "sound", "on": False}, [before])
        self.holder = device
        self.announce()
        if now := self.sounding:
            self._open(now)
            self.on_back()
        elif device:  # Die Ansicht der App ist da, ihr Kern noch nicht. Vielleicht kommt er nie.
            self._wait(GRACE)
            self.on_lost()

    def _open(self, client: Client) -> None:
        client.heard = asyncio.get_running_loop().time()
        self.tell({"type": "sound", "on": True}, [client])

    def _lose(self) -> None:
        self._wait(STANDBY if self._returns() else GRACE)
        self.on_lost()

    def _returns(self) -> bool:
        """Kommt das Geraet mit dem Ton von selbst wieder, sobald es kann? Eine geschlossene Seite tut das nie."""
        return any(app.id == self.holder for app in self.apps)

    def _wait(self, seconds: float) -> None:
        self._stop_waiting()
        self._timer = asyncio.get_running_loop().call_later(seconds, self._give_up)

    def _give_up(self) -> None:
        self._timer = None
        self.on_over()

    def _stop_waiting(self) -> None:
        if self._timer:
            self._timer.cancel()
            self._timer = None

    # --- Verteilen

    def tell(self, message: dict[str, Any], to: Iterable[Client] | None = None) -> None:
        """An alle, die es angeht, oder nur an `to`"""
        if message["type"] == "flush":
            self._flushing = self.sounding
        text = json.dumps(message, ensure_ascii=False)
        for client in self._receivers(message["type"]) if to is None else to:
            self._put(client, text)

    def sound(self, data: bytes, device: str | None = None) -> None:
        """Ton an das Geraet, das ihn hat, oder an `device`, das um eine Probe gebeten hat"""
        if client := self._voice_of(device or self.holder):
            self._put(client, data)

    def _receivers(self, kind: str) -> list[Client]:
        match kind:
            case "duck" | "flush" | "sound" | "mute":
                return [client for client in (self.sounding,) if client]
            case "camera":
                return [client for client in self._all if client.shows and client.device == self.holder]
            case "progress" | "level":  # Wer selbst abspielt, weiss es genauer.
                return [client for client in self._all if client.shows and client is not self.sounding]
            case "phones":
                return self.at_pc
            case "plan":
                return [client for client in self._all if client.told]
        return [client for client in self._all if client.shows or kind not in SHOWN]

    @property
    def at_pc(self) -> list[Client]:
        return [client for client in self._all if client.device == PC]

    @property
    def outside(self) -> list[Client]:
        """Die Seiten auf den Handys, ohne den Kern der App"""
        return [client for client in self._all if client.device != PC and client.shows]

    def _put(self, client: Client, item: str | bytes) -> None:
        if client.gone.is_set():
            return
        client.outbox.put_nowait(item)
        if client.outbox.qsize() > JAM:
            log.warning("Bei %s stauen sich %d Nachrichten, die Verbindung wird getrennt.", client.kind, client.outbox.qsize())
            self.drop(client)

    def heeds(self, client: Client, kind: str) -> bool:
        """Gilt so etwas von dieser Verbindung? Ton und Abspielstand zaehlen nur von dem Geraet, das den Ton hat, Bilder nur von seiner Ansicht."""
        if client not in self._all:  # Abgeloest oder entfernt, aber noch nicht getrennt
            return False
        match kind:
            case "sound" | "mic" | "played":
                return client is self.sounding
            case "flushed":  # Auch noch von dem Geraet, das den Ton gerade abgegeben hat. Sonst fehlte, wie viel dort zu hoeren war.
                return client in (self.sounding, self._flushing)
            case "picture" | "view":
                return client.shows and client.device == self.holder
            case "armed":
                return client.role == "core"
        return True

    def relay(self, kind: Literal["progress", "level"], level: float, **fields: Any) -> None:
        """Fuer Ansichten ohne eigenen Ton. Dazwischen zaehlt das Lauteste."""
        now, (due, peak) = asyncio.get_running_loop().time(), self._relayed[kind]
        peak = max(peak, level)
        if now < due:
            self._relayed[kind] = due, peak
            return
        self._relayed[kind] = now + OFTEN, 0.0
        self.tell({"type": kind, **fields, "level" if kind == "progress" else "you": round(peak, 4)})

    # --- Wer ist da?

    @property
    def apps(self) -> list[App]:
        """Ohne Zugang kommt von keinem mehr etwas."""
        found = [device for device in self._paired() if device.kind == "app"] if self._admits() else []
        return [App(device.id, device.name, self.find(device.id, "core") is not None) for device in found]

    def armed(self, device: str) -> bool:
        return (core := self.find(device, "core")) is not None and core.armed

    def describe(self) -> dict[str, Any]:
        known = [(PC, "Laptop", PC), *((device.id, device.name, device.kind) for device in self._paired())]
        found = [  # Das Geraet mit dem Ton ist erst da, wenn es ihn auch spielen kann. An seiner Ansicht faellt ein Abriss erst nach Minuten auf.
            {"id": key, "name": name, "kind": kind, "online": self.sounding is not None if key == self.holder else self.online(key), "armed": self.armed(key)}
            for key, name, kind in known
        ]
        return {"holder": self.holder, "list": found}

    def announce(self) -> None:
        """Allen sagen, wer da ist und wer den Ton hat, falls sich daran etwas geaendert hat"""
        if (state := self.describe()) != self._announced:
            self._announced = state
            self.tell({"type": "devices", **state})
