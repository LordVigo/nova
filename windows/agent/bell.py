"""Klopft an und weckt. Beim Klingeln rechnet kein Sprachmodell: Hier laufen nur eine Uhr, ein Ton und eine Benachrichtigung.

Eine Erinnerung meldet sich einmal mit ein paar Toenen und wartet dann still. Ein Wecker klingelt in Runden, bis der Nutzer reagiert, hoechstens eine halbe Stunde lang.
Gesprochen wird bei beiden erst, wenn er es freigibt.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import re
import time
from collections.abc import Callable, Coroutine, Iterable
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from . import chimes, turns
from .clients import PC, App
from .desktop import Toasts, undisturbed
from .llama import ToolCall
from .reminders import (
    DAYS,
    EVENING,
    MONTHLY,
    MOST,
    PLAIN,
    Call,
    Kind,
    Reminder,
    Shelf,
    Unclear,
    after_rest,
    clock,
    create,
    read_day,
    read_repeat,
    read_time,
    settle,
    spoken,
    spoken_repeat,
    tidy,
    without_date,
)
from .secretary import tool
from .settings import Settings

log = logging.getLogger("agent.bell")

GAP = 180.0  # Sekunden: So oft beginnt eine neue Runde.
LEVELS = ((12, 0.95), (6, 0.45), (0, 0.18))  # Ab dieser Minute klingelt der Wecker so stark.
LATE = 120.0  # Sekunden: Ab dann gilt etwas als verpasst, weil der PC oder das Programm aus war.
FADE, BREATH = 2.0, 1.0  # Nach der Freigabe blendet die Melodie aus, dann ist kurz Ruhe, dann kommt die Stimme.
SOFT = 0.7  # So leise spricht sie nach dem Wecken.
MOMENTS = 60.0  # Sekunden: So lange gelten eine Erinnerung, ein Wecker und die Antwort darauf als eben erst gewesen.
FRESH = 600.0  # Sekunden: So lange weiss das Modell noch von selbst, weswegen es geklopft hat.
STARTS = 4.0  # So lange nach dem Programmstart wird erst nachgeholt. Dann ist die Seite meist schon da.
PHONES = 15.0  # So lange hoechstens wartet es dabei auf Handys, die vielleicht schon alles gemeldet haben.
JUST_DUE = 15.0  # Sekunden: Was erst so kurz faellig ist, hat am Handy noch niemand abgestellt. Darauf wartet der PC nicht.
SLACK = 30.0  # Sekunden: So weit gehen die Uhren von PC und Handy auseinander, ohne dass es etwas bedeutet. Wie in Plan.kt
EARLY = 300.0  # Sekunden: So lange vor der Zeit gilt eine Reaktion schon. Dann hat es am Handy geklingelt, und nur dessen Uhr geht vor.
PROMISE = 1.0  # Sekunden: So lange wartet Nova mit „auf allen Geräten“, bis ein Handy den Wecker gestellt hat.
TAKES = 10.0  # So lange darf es dafuer brauchen, bevor der Nutzer gewarnt wird.
ANSWERS = 5.0  # Sekunden: So lange wartet der PC nach einem „Später“ von vorhin darauf, ob es am Handy zur neuen Zeit zu hoeren war.
SNOOZE = (5, 30)  # Minuten: „Spaeter“ geht beim Wecker nur in diesem Rahmen.
ALL = "alle"
_DAYTIME = re.compile(r"früh|vormittag|mittag|nachmittag|abend", re.IGNORECASE)
_OFTEN = re.compile(r"\b(jede[nrs]?|täglich|werktags|wochentags|wöchentlich|monatlich)\b|tags? bis \w+tag", re.IGNORECASE)
_WEEKDAY = re.compile(rf"(am )?({'|'.join(DAYS)})", re.IGNORECASE)
# Damit nennt der Nutzer einen Anfang: „ab Montag werktags“, „nächste Woche jeden Tag“, „am Freitag und dann jeden Werktag“
_BEGINS = re.compile(
    rf"\bab (?!sofort|jetzt)|\b(am|diesen) ({'|'.join(DAYS)})\b|\bvon \w+ an\b|\b(über)?nächste|\bkommende|\bbeginn|\bstart|\bdann\b", re.IGNORECASE
)
_REPORTED = "Schon gemeldet, aber noch nicht als erledigt bestätigt"
_ONLY_WAKING = re.compile(r"(auf)?(wecke[nr]|wachen|stehen)|weckruf|wach werden|guten morgen", re.IGNORECASE)

TOOLS = [
    tool(
        "erinnerung_stellen", "Stellt eine Erinnerung oder einen Wecker. Für jede Uhrzeit ein eigener Aufruf. Das Datum rechnet das Programm aus.",
        ("text", "tag", "uhrzeit", "in_minuten", "wiederholung"),
        art={"enum": ["erinnerung", "wecker"], "description": "erinnerung meldet sich einmal kurz. wecker nur, wenn er geweckt werden will oder es klingeln soll, bis er reagiert"},
        text="Woran, in zwei bis sechs Wörtern, zum Beispiel: Zahnarzt anrufen",
        tag="Tag, wie der Nutzer ihn nennt: heute, morgen, Freitag oder 30.12. Weglassen, wenn er keinen nennt",
        uhrzeit="Uhrzeit als HH:MM. Nennt er keine genaue: morgens, mittags, nachmittags oder abends. Nennt er gar keine Zeit, frag ihn zuerst danach",
        in_minuten={"type": "integer", "description": "Statt Tag und Uhrzeit, wenn er eine Dauer nennt, zum Beispiel in einer halben Stunde: 30"},
        wiederholung="Nur wenn er es verlangt: täglich, werktags, monatlich oder Wochentage wie Montag und Donnerstag",
    ),
    tool("erinnerungen_lesen", "Zeigt, welche Erinnerungen und Wecker gestellt sind.", ("zeitraum",), zeitraum={"enum": ["heute", "morgen", "alle"], "description": "alle, wenn er nichts anderes sagt"}),
    tool(
        "erinnerung_aendern", "Verschiebt, ändert oder löscht eine gestellte Erinnerung oder einen Wecker.", ("tag", "uhrzeit", "in_minuten", "text"),
        welche="Woran man sie erkennt: Wörter aus ihrem Text oder ihre Uhrzeit. Das Wort alle für alle",
        aktion={"enum": ["verschieben", "text", "absagen"], "description": "absagen auch, wenn sie erledigt ist"},
        tag="Neuer Tag", uhrzeit="Neue Uhrzeit als HH:MM", in_minuten={"type": "integer", "description": "Statt Tag und Uhrzeit: in so vielen Minuten"}, text="Neuer Text",
    ),
]  # fmt: skip
_NAMES = {entry["function"]["name"]: entry["function"]["parameters"] for entry in TOOLS}


class Host(Protocol):
    """Was der Rest des Programms dafuer bereitstellt"""

    settings: Settings
    talks_at: str | None  # Das Geraet, an dem gerade ein Gespraech zu hoeren ist
    muted: bool  # Dessen Mikrofon ist zu.
    apps: list[App]  # Die Handys mit der App. Sie melden sich auch selbst.

    def lull(self) -> bool:
        """Spricht gerade niemand?"""

    def hum(self, sound: np.ndarray, device: str | None = None) -> None:
        """Ton neben der Stimme spielen, dort wo das Gespraech gerade ist oder auf `device`"""

    async def voice(self, text: str) -> np.ndarray:
        """Text als Ton"""

    def last_said(self) -> tuple[int, str]:
        """Der letzte Satz des Nutzers mit seiner Nummer"""

    def visit(self) -> None:
        """Die Seite oeffnen, falls sie es nicht ist, und das Sprachmodell laden"""


@dataclass(frozen=True)
class Answer:
    """Ergebnis eines Aufrufs. `spoken` sagt das Programm selbst, damit die ausgerechnete Zeit sicher stimmt."""

    result: str
    spoken: str = ""
    done: bool = False  # Es ist wirklich etwas gestellt oder geaendert.
    everywhere: str = ""  # Derselbe Satz, falls der Wecker auch an einem Handy gestellt ist


class Bell:
    def __init__(
        self, file: Path, host: Host, send: Callable[[dict[str, Any]], None], *, clock: Callable[[], float] = time.time,
        speakers: chimes.Speakers | None = None, toasts: Toasts | None = None, busy: Callable[[], bool] = undisturbed,
    ) -> None:  # fmt: skip
        self.shelf = Shelf(file)
        self._host, self._send, self._clock, self._busy = host, send, clock, busy
        self._speakers = speakers or chimes.Speakers()
        self._toasts = toasts or Toasts(self._pressed, self._closed)
        self._tasks: set[asyncio.Task[Any]] = set()
        self._playing: list[chimes.Playing] = []
        self._round: tuple[str, int] | None = None  # Welcher Wecker klingelt und in der wievielten Runde
        self._bundle: list[str] = []  # Was in der gesammelten Benachrichtigung steht
        self._note: tuple[float, str] = (0.0, "")
        self._answered = -math.inf  # Da hat er zuletzt auf einen Knopf gedrueckt oder einen Wecker mit einem Satz abgestellt.
        self._asked = -10  # In dieser Runde hat er nach der Uhrzeit gefragt.
        self._latest = "", 0  # Zuletzt gestellt, mit der Runde
        self._looked = 0.0
        self._heard: dict[str, dict[str, int]] = {}  # Was an jedem Handy schon zu hoeren war, und fuer welche Zeit. Zaehlt ab dem Start oder dem Aufwachen.
        self._owing: dict[str, float] = {}  # Diese Handys sagen gleich noch, was dort zu hoeren war, spaetestens bis dann.
        self._sounded: dict[str, float] = {}  # Wann sich etwas zuletzt hier gemeldet hat
        self._unsure: dict[str, tuple[str, float]] = {}  # Name der Handys, die das zuletzt Gestellte noch nicht bestaetigt haben, und bis wann sie das sollten
        self._taken = False  # Ein Handy hat es gestellt, und ihm steht nichts im Weg.
        self._over_page: chimes.Playing | None = None  # Der Wecker, soweit er ueber das Gespraech klingelt

    # --- Fuer die Oberflaeche und die Handys ------------------------------------------

    def describe(self) -> dict[str, Any]:
        return {
            "open": [self._card(call) for call in sorted(self.shelf.calls, key=lambda call: call.moment)],
            "planned": [
                {"id": plan.id, "art": plan.kind, "text": plan.text, "when": plan.moment.isoformat(timespec="minutes"), "repeat": plan.repeat, "often": spoken_repeat(plan.repeat, plan.anchor)}
                for plan in self.shelf.upcoming()
            ],
        }  # fmt: skip

    def changed(self) -> None:
        self._send({"type": "reminders", **self.describe()})
        self._send(self.plan())

    def plan(self) -> dict[str, Any]:
        """Der ganze Stand fuer die Handys. Was darin fehlt, ist erledigt oder geloescht."""
        settings = self._host.settings
        return {
            "type": "plan", "rev": self.shelf.rev, "epoch": self.shelf.epoch, "calls": self.shelf.occurrences(self._now(), self._quiet),
            "signal": settings.signal, "melody": settings.melody, "ring_minutes": settings.ring_minutes,
        }  # fmt: skip

    def armed(self, device: str, rev: int, epoch: str, problems: list[str], heard: dict[str, int]) -> bool:
        """Diesen Stand hat ein Handy gestellt, das steht ihm im Weg, und das war dort schon zu hoeren. Liefert, ob es der jetzige Stand ist."""
        self._heard[device] = heard
        self._owing.pop(device, None)
        if device == self._host.talks_at and (ringing := self._ringing()) and self._was_heard(ringing, device):  # Vielleicht war dort eben erst stumm.
            self.parted(device)
        if current := (rev, epoch) == (self.shelf.rev, self.shelf.epoch):
            name, _ = self._unsure.pop(device, ("", 0))
            if not problems:
                self._taken = True
            elif name:
                self._send({"type": "notice", "level": "warn", "text": f"{name}: {' '.join(problems)}"})
        self._learn()
        return current

    def _learn(self) -> None:
        """Der PC hat es verpasst, und erst jetzt sagt ein Handy, dass es dort laengst zu hoeren war."""
        late = [call for call in self.shelf.calls if call.late and self._was_heard(call) and (call.state == "kommt" or call.named != call.due(self._quiet))]
        for call in late:
            if call.state == "kommt":
                self._list(call)
            call.named = call.due(self._quiet)  # Eine spaetere Zeit hielte das Handy fuer eine neue und klopfte noch einmal an.
        if late:
            self.keep()

    def _was_heard(self, call: Call, device: str = "") -> bool:
        """War er an einem Handy oder an genau diesem schon zu hoeren, und zwar fuer die Zeit, die jetzt gilt?"""
        books = [self._heard.get(device, {})] if device else self._heard.values()
        return any(book.get(call.id, 0) >= call.due(self._quiet) - SLACK for book in books)

    @staticmethod
    def _card(call: Call, state: str = "") -> dict[str, Any]:
        again = datetime.fromtimestamp(call.again).isoformat(timespec="minutes") if call.state == "später" else None
        return {"id": call.id, "art": call.kind, "text": call.text, "when": call.moment.isoformat(timespec="minutes"), "state": state or call.state, "again": again, "late": call.late}

    def _show(self, call: Call, state: str = "") -> None:
        self._send({"type": "bell", **self._card(call, state)})

    def settle_cards(self, items: Iterable[dict[str, Any]]) -> None:
        """Karten aus frueheren Gespraechen, zu denen es nichts mehr zu tun gibt"""
        for item in items:
            if item["kind"] == "bell" and self.shelf.call(item["id"]) is None and item["state"] != "erledigt":
                item["state"] = "erledigt"

    def save(self, values: dict[str, Any], number: str = "") -> None:
        """Aus dem Formular der Oberflaeche. Dort steht alles eindeutig."""
        now = self._now()
        kind: Kind = "wecker" if values.get("art") == "wecker" else "erinnerung"
        text = str(values.get("text", "")) or (PLAIN if kind == "wecker" else "")
        day, (at, _) = read_day(str(values.get("day", "")), now.date()), read_time(str(values.get("time", "")))
        repeat = str(values.get("repeat", ""))
        moment = datetime.combine(day or now.date(), at)
        if repeat and moment <= now:
            moment = datetime.combine(now.date(), at) + timedelta(days=at <= now.time())
        if moment <= now:
            raise ValueError("Dieser Zeitpunkt ist schon vorbei.")
        plan, old = create(kind, text, moment, read_repeat(repeat, moment.date(), now.date()), number=number), self.shelf.find(number)
        if number and old is None:
            raise ValueError("Diese Erinnerung gibt es nicht mehr.")
        if old and old.repeat == plan.repeat == MONTHLY and old.day == plan.day:  # Aus dem 31. ist im Februar der 28. geworden. Im Maerz gilt wieder der 31.
            plan = replace(plan, anchor=old.anchor)
        self._put(plan)

    def remove(self, number: str) -> None:
        self.shelf.drop(number)
        self.changed()

    def _put(self, plan: Reminder) -> None:
        if len(self.shelf.plans) >= MOST and self.shelf.find(plan.id) is None:
            raise ValueError(f"Es warten schon {MOST} Erinnerungen. Lösche zuerst welche, die du nicht mehr brauchst.")
        self.shelf.put(plan)
        self._latest = plan.id, self._host.last_said()[0]
        self._taken, until = False, self._clock() + TAKES
        self._unsure = {app.id: (app.name, until) for app in self._host.apps if app.there} | self._unsure
        self.changed()
        self._spawn(self._warn_if_silent(plan))

    async def _warn_if_silent(self, plan: Reminder) -> None:
        with suppress(Exception):  # Nur ein Hinweis
            if await self._speakers.silent(self._host.settings.bell_device, plan.kind == "wecker"):
                where = "Dort" if self._host.apps else "So"  # Ein Handy mit der App klingelt trotzdem.
                text = f"Der Ton am PC ist gerade aus oder sehr leise. {where} hörst du weder Erinnerungen noch Wecker."
                self._send({"type": "notice", "level": "warn", "text": text})

    async def devices(self) -> list[str]:
        try:
            return await self._speakers.names()
        except Exception:
            log.exception("Die Lautsprecher lassen sich nicht auflisten")
            return []

    # --- Uhr -------------------------------------------------------------------------

    async def work(self) -> None:
        """Laeuft, solange das Programm laeuft."""
        if self.shelf.damaged:
            self._send({"type": "notice", "level": "error", "text": "Die Datei mit deinen Erinnerungen war beschädigt. Es ist gerade nichts gestellt. Die alte Datei liegt noch im Ordner des Notizbuchs."})
        seen = 0.0
        while True:
            try:
                if self._clock() - seen > LATE and (self._host.apps or not seen):  # Der Laptop hat geschlafen, oder das Programm ist eben erst gestartet.
                    await self._ask_phones()
                self.tick()
            except Exception:  # Die naechste Erinnerung soll trotzdem kommen.
                log.exception("Unerwarteter Fehler bei den Erinnerungen")
            seen = self._clock()
            await asyncio.sleep(0.25)

    async def _ask_phones(self) -> None:
        """Bevor der PC etwas nachholt: War es an einem Handy schon zu hoeren, steht es hier nur noch in der Liste. Auch Reaktionen kommen in dieser Zeit an.
        Es zaehlt nur, was die Handys ab jetzt sagen. Dass eines alles gestellt hatte, heisst nicht, dass es dort auch geklingelt hat."""
        loop = asyncio.get_running_loop()
        end, before = loop.time() + PHONES, self._clock() - JUST_DUE
        self._heard.clear()
        self._send(self.plan())  # Wer noch verbunden ist, antwortet darauf.
        await asyncio.sleep(STARTS)
        while loop.time() < end and any(app.id not in self._heard for app in self._host.apps):
            if all(self._was_heard(call) for call in self._missed() if call.due(self._quiet) < before):
                break
            await asyncio.sleep(0.25)
        if heard := [call for call in self._overdue() if self._was_heard(call)]:
            for call in heard:
                self._list(self.shelf.call(call.id) or self.shelf.belated(call.id, self._clock()))
            log.info("Am Handy schon gemeldet: %d", len(heard))
            self.keep()

    def _missed(self) -> list[Call]:
        """Was sich schon haette melden sollen, von jeder Erinnerung nur das letzte Mal"""
        now, moment = self._clock(), self._now()
        missed = [plan.latest(moment).call() for plan in self.shelf.plans if plan.due <= now]
        newer = {call.plan for call in missed}
        return missed + [call for call in self.shelf.calls if call.state not in ("offen", "verpasst") and call.plan not in newer]

    def _overdue(self) -> list[Call]:
        """Davon alles, wofuer es zu spaet ist"""
        now = self._clock()
        return [call for call in self._missed() if self._over(call, now)]

    def _list(self, call: Call) -> None:
        """Ohne Ton und ohne Meldung von Windows"""
        call.state, call.late, call.named = "verpasst" if call.kind == "wecker" else "offen", False, call.due(self._quiet)
        self._toasts.hide(call.id)  # Vielleicht hat er hier noch geklingelt, bevor der Laptop einschlief.
        self._show(call)

    def _over(self, call: Call, now: float) -> bool:
        """Ist es fuer einen Ton zu spaet? Ein Wecker, der schon einmal geklingelt hat, darf seine Zeit ausklingeln."""
        longest = 60 * self._host.settings.ring_minutes if call.kind == "wecker" and call.state != "kommt" else LATE
        return now - call.due(self._quiet) >= longest

    def tick(self) -> None:
        now, moment, changed = self._clock(), self._now(), False
        for plan in [plan for plan in self.shelf.upcoming() if plan.due <= now]:
            due = plan.latest(moment).due
            call = self.shelf.fire(plan, moment, late=now - due > LATE)
            if call.kind == "wecker" and not call.late:
                call.state, call.since = "klingelt", due  # Nicht erst ab jetzt: Die Handys zaehlen ihre Runden genauso.
            log.info("%s ausgelöst, %.0f s nach der Zeit", call.kind, now - due)
            changed = True
        for call in self.shelf.calls:
            if call.state == "später" and call.again <= now:
                call.late = self._over(call, now)
                call.state, call.since = "klingelt" if call.kind == "wecker" and not call.late else "kommt", call.again
                changed = True
        if changed:
            self.keep()
        self._knock(now)
        self._ring(now)
        self._chase(now)

    def _chase(self, now: float) -> None:
        """Was ein Handy nicht bestaetigt, hat es vielleicht nie bekommen. Das muss der Nutzer wissen, bevor er den Laptop zuklappt."""
        there = [app.id for app in self._host.apps if app.there]
        for device, (name, until) in [*self._unsure.items()]:
            if device not in there or now > until:
                del self._unsure[device]
                text = f"{name} hat das noch nicht übernommen. Lass bitte den Laptop und das Programm an, bis das Handy wieder verbunden ist."
                self._send({"type": "notice", "level": "warn", "text": text})

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self._clock())

    @property
    def _quiet(self) -> tuple[str, str]:
        return self._host.settings.quiet_from, self._host.settings.quiet_to

    def keep(self) -> None:
        """Speichern und allen zeigen, auch neue Melodien, Klingeldauer und Ruhezeit. Beim Klingeln selbst darf ein Fehler nichts aufhalten."""
        try:
            self.shelf.save()
        except OSError:
            log.exception("Die Erinnerungen lassen sich nicht speichern")
        self.changed()

    def _spawn(self, work: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # --- Anklopfen ---------------------------------------------------------------------

    def _knock(self, now: float) -> None:
        waiting, moment = [call for call in self.shelf.calls if call.state == "kommt"], self._now()
        if any(until > now for until in self._owing.values()):
            waiting = [call for call in waiting if not call.late]
        if self._resting():  # Nur was der Nutzer nicht auf die Minute genau bestellt hat, darf warten.
            for call in waiting:
                if call.late:
                    call.named = call.at(moment, self._quiet)  # So nennt ihn der Plan auch noch, wenn danach ein Film weiterlaeuft.
            waiting = [call for call in waiting if not (call.late or (call.vague and not call.again))]
        if not self._host.lull():
            waiting = [call for call in waiting if not self._over_talk(call)]
        at_pc, busy = self._host.talks_at == PC, False
        if waiting and not at_pc:
            if now - self._looked < 1:
                return
            self._looked, busy = now, self._busy()
            if busy:
                waiting = [call for call in waiting if self._over_talk(call)]
        if not waiting:
            return
        for call in waiting:
            call.named = min(call.at(moment, self._quiet), now)  # Vielleicht hat der Nutzer die Ruhezeit eben verkuerzt.
            call.state, self._sounded[call.id] = "verpasst" if call.kind == "wecker" else "offen", now
            self._show(call)
        self.keep()
        about = "; ".join(self._name(call) for call in waiting)
        self._remember(
            f"Du hast dich gerade mit einer kurzen Melodie gemeldet, wegen: {about}. "
            "Fragt der Nutzer, was ist, sag es ihm kurz. Sonst geh nicht darauf ein"
        )
        sound = chimes.signal(self._host.settings.signal)
        if any(map(self._over_talk, waiting)):
            self._host.hum(chimes.pcm(sound))
        if not at_pc:
            self._toast(waiting)
            if not busy:  # Ein Film am PC haelt nur dort den Ton auf, nicht am Handy.
                self._spawn(self._play(sound))

    def _over_talk(self, call: Call, turn: int = 0) -> bool:
        """Kommt der Ton ueber das Gespraech? Eine App meldet sich selbst, sobald dort das Mikrofon zu ist, und einen Wecker ab der zweiten Runde immer.
        Was sie schon selbst gemeldet hat, kommt nicht noch einmal: Auch ein Wecker klingelt dort vielleicht seit einem kurzen Abriss."""
        device = self._host.talks_at
        if device is None or not self._is_app(device):
            return device is not None
        return turn == 0 and not self._host.muted and not self._was_heard(call, device)

    def _is_app(self, device: str | None) -> bool:
        return any(app.id == device for app in self._host.apps)

    def parted(self, device: str | None, to: str | None = None) -> None:
        """Ueber das Gespraech ist an diesem Geraet nichts mehr zu hoeren, oder es geht nach `to`. Eine App klingelt sofort selbst weiter, und am PC laufen
        laengst die Lautsprecher. Kaeme auch der Rest der Runde dort heraus, spielten zwei Melodien. Nur ein Handy im Browser braucht ihn."""
        if self._over_page and (to == PC or self._is_app(to or device)):
            self._over_page.fade(0)

    def _resting(self) -> bool:
        """Ist gerade Ruhezeit?"""
        return after_rest(self._now(), *self._quiet) > self._now()

    def _toast(self, calls: list[Call]) -> None:
        if len(calls) > 1:
            self._bundle = [call.id for call in calls]
            lines = [", ".join(call.text for call in calls)]
            self._toasts.show(ALL, f"{len(calls)} Erinnerungen", lines, [(f"done|{ALL}", "Alle erledigt"), ("open", "Ansehen")])
            return
        [call] = calls
        at = clock(call.moment)
        if call.kind == "wecker":
            why = "" if call.again else ", weil der PC oder das Programm aus war"  # Vom „Später“ am Handy erfaehrt er manchmal nur zu spaet.
            missed = f"verpasst{why}" if call.late else "ohne Reaktion"
            self._toasts.show(call.id, f"Wecker um {at} {missed}", _more(call), [(f"done|{call.id}", "Erledigt")])
            return
        later = [("10", "10 Minuten"), ("60", "1 Stunde")] + ([("abend", "Heute Abend")] if self._now().hour < EVENING - 1 else [])
        buttons = [(f"done|{call.id}", "Erledigt"), (f"later|{call.id}", "Später"), (f"read|{call.id}", "Vorlesen")]
        self._toasts.show(call.id, call.text, [f"War für {at} gestellt" if call.late else f"Erinnerung für {at}"], buttons, later=later)

    # --- Wecken --------------------------------------------------------------------------

    def _ring(self, now: float) -> None:
        for call in self.shelf.calls:
            if call.state == "klingelt" and self._over(call, now):
                call.state = "verpasst"
                self._show(call)
                self.keep()
                self._toast([call])
        ringing = self._ringing()
        if ringing is None:
            if self._round:
                self._hush()
            return
        elapsed = max(0.0, now - ringing.since)
        turn = ringing.id, int(elapsed // GAP)
        if turn == self._round:
            return
        if self._round is None or self._round[0] != ringing.id:
            self._show(ringing)
        at_pc = self._host.talks_at == PC
        if not at_pc:  # Jede Runde neu, falls das Gespraech gerade erst zu Ende ging.
            buttons = [(f"done|{ringing.id}", "Ich bin wach"), (f"later10|{ringing.id}", "Noch 10 Minuten"), (f"talk|{ringing.id}", "Mit Nova reden")]
            self._toasts.show(ringing.id, f"Wecker {clock(ringing.moment)}", _more(ringing), buttons, scenario="alarm")
        self._round, self._sounded[ringing.id] = turn, now
        level = next(level for minute, level in LEVELS if elapsed >= minute * 60)
        sound = chimes.melody(self._host.settings.melody) * level
        if self._over_talk(ringing, turn[1]):
            self._over_page = chimes.OnPage(sound, self._host.hum)
            self._playing.append(self._over_page)
        if not at_pc or turn[1]:  # Im Gespraech am PC klingelt er erst ab der zweiten Runde auch daneben.
            self._spawn(self._play(sound, turn))

    def _ringing(self) -> Call | None:
        """Klingeln mehrere, gilt der, der am laengsten faellig ist, wie am Handy."""
        return min((call for call in self.shelf.calls if call.state == "klingelt"), key=lambda call: call.since, default=None)

    async def _play(self, sound: np.ndarray, turn: tuple[str, int] | None = None) -> None:
        """Am PC abspielen. Ein Wecker klingelt immer auch ueber die eingebauten Lautsprecher, denn ein Headset schaltet sich nach einer Weile ab."""
        try:
            playing = await self._speakers.play(sound, self._host.settings.bell_device, everywhere=turn is not None)
        except Exception:
            log.exception("Der Ton lässt sich nicht abspielen")
            return
        if playing is None:
            log.warning("Es gibt keinen Lautsprecher, über den sich etwas abspielen lässt.")
        elif turn and turn != self._round:  # Inzwischen hat der Nutzer schon reagiert.
            playing.fade(0.05)
        elif turn:
            self._playing.append(playing)

    def _hush(self) -> None:
        self._round = None
        for playing in self._playing:
            playing.fade(FADE)
        self._playing.clear()

    # --- Was der Nutzer damit macht ---------------------------------------------------------

    def _pressed(self, action: str, later: str) -> None:
        """Knopf auf der Windows-Benachrichtigung"""
        what, _, number = action.partition("|")
        if what == "open":
            self._host.visit()
        elif number == ALL:
            for one in self._bundle:
                self.act("done", one)
        elif what == "later10":
            self.act("later", number, "10")
        else:
            self.act(what, number, later or "10")

    def _closed(self, tag: str) -> None:
        """Mit dem Kreuz geschlossen: Fuer den Wecker ist das eine Reaktion, eine Erinnerung bleibt in der Liste stehen."""
        if (call := self.shelf.call(tag)) and call.kind == "wecker":
            self.act("done", tag)

    def act(self, action: str, number: str, later: str = "", device: str = PC, at: float | None = None) -> None:
        """Knopf auf einer Karte oder Benachrichtigung. `device`: Dort hat der Nutzer gedrueckt, und dort wird auch vorgelesen. `at`: wann das war.
        Ein Handy ohne Verbindung meldet es vielleicht erst Stunden spaeter."""
        now = self._clock()
        valid = action in ("done", "talk", "read") or (action == "later" and re.fullmatch(r"abend|[0-9]{1,4}", later))
        call = (self.shelf.call(number) or self.shelf.belated(number, now + EARLY)) if valid else None
        if call:
            at = min(max(now if at is None else at, call.moment.timestamp()), now)
        if call is None or (action == "later" and at < call.pressed - SLACK):  # Ein aelteres „Später“ kommt vielleicht erst nach dem juengeren an.
            self.changed()  # Schon erledigt, etwa auf der anderen Oberflaeche. Fuer ein Handy ist das die Quittung.
            return
        self._answered = at
        if action == "talk" and now - at > 60:  # Er ist laengst wach und hat es sich anders ueberlegt.
            action = "done"
        rang = call.state == "klingelt"
        match action:
            case "done" | "talk":
                self.shelf.calls.remove(call)
                self._show(call, "erledigt")
            case "later":
                call.state, call.again, call.pressed, call.named = "später", self._later(call, later, at), at, 0.0
                if not self._over(call, now):
                    self._show(call)
                elif self._sounded.get(call.id, 0) >= call.again:  # Hier hat es sich seitdem schon gemeldet.
                    self._list(call)
                else:  # Ob es am Handy zu hoeren war, sagt es gleich danach. Sonst holt der PC es nach.
                    call.state, call.late, self._owing[device] = "kommt", True, now + ANSWERS
                    self._show(call)
            case "read":
                self._spawn(self._read(call, device=device))
                if device == PC and self._host.talks_at != PC and call.state == "offen":
                    self._toast([call])  # Der Knopfdruck hat sie geschlossen, erledigt ist sie aber noch nicht.
                return
        self._toasts.hide(number)
        self.keep()
        if rang:
            self._hush()
        if action == "talk":
            self._remember(f"Der Wecker hat eben geklingelt: {self._name(call)}. Der Nutzer ist gerade wach geworden und will mit dir reden. Sei ruhig und knapp")
            self._spawn(self._read(call, FADE + BREATH if rang else 0, SOFT, device))
            if device == PC:
                self._host.visit()

    @staticmethod
    def _later(call: Call, later: str, at: float) -> float:
        """Gerechnet ab dem Druck auf den Knopf. Plan.kt rechnet genauso, sonst meldete es sich am Handy zu einer anderen Zeit."""
        if later == "abend" and call.kind == "erinnerung":
            pressed = datetime.fromtimestamp(at)
            evening = pressed.replace(hour=EVENING, minute=0, second=0, microsecond=0)
            return (evening if evening > pressed else evening + timedelta(days=1)).timestamp()
        minutes = 10 if later == "abend" else int(later)
        return at + 60 * (min(max(minutes, SNOOZE[0]), SNOOZE[1]) if call.kind == "wecker" else min(max(minutes, 1), 24 * 60))

    async def _read(self, call: Call, wait: float = 0, level: float = 1.0, device: str = PC) -> None:
        """Den vorbereiteten Satz sprechen. Das Sprachmodell braucht es dafuer nicht."""
        sound = await self._host.voice(self.sentence(call))
        await asyncio.sleep(wait)
        if device != PC or self._host.talks_at == PC:
            self._host.hum((sound * level).astype(np.int16), device)
        else:
            await self._play(sound.astype(np.float32) / 32768 * level)

    def sentence(self, call: Call) -> str:
        text = "" if call.text == PLAIN else f" {call.text}."
        return f"Um {clock(call.moment)} war:{text}" if call.late and text else f"Es ist {clock(self._now())}.{text}"

    # --- Im Gespraech ---------------------------------------------------------------------------

    @staticmethod
    def _name(call: Call) -> str:
        return f"{'Wecker' if call.kind == 'wecker' else 'Erinnerung'} „{call.text}“ für {clock(call.moment)}"

    def _remember(self, text: str) -> None:
        self._note = self._clock(), text

    def note(self) -> str:
        """Was das Modell beim naechsten Satz wissen muss"""
        if ringing := self._ringing():
            return f"Gerade klingelt: {self._name(ringing)}. Mit seinem Satz stellt der Nutzer ihn ab. Will er länger schlafen, stell einen neuen"
        at, text = self._note
        return text if text and self._clock() - at < FRESH else ""

    def lately(self) -> bool:
        """Klingelt etwas, oder war eben erst etwas? Dann ist Nova nicht zum Lachen zumute."""
        return self._ringing() is not None or self._clock() - max(self._note[0], self._answered) < MOMENTS

    def on_said(self) -> None:
        """Der Nutzer hat im Gespraech etwas gesagt. Klingelt gerade ein Wecker, ist das eine Reaktion."""
        self._note = (0.0, "")
        self.wake()

    def wake(self) -> None:
        for call in [call for call in self.shelf.calls if call.state == "klingelt"]:
            self.act("done", call.id)

    def state(self) -> str:
        """Was stimmt, wenn der Nutzer nach seinen Erinnerungen fragt"""
        lines, reported = self._lines(self.shelf.upcoming()[:6]), self._reported()[-6:]
        planned = f"Gestellt: {'; '.join(lines)}" if lines else "Gerade ist keine Erinnerung und kein Wecker gestellt"
        return f"{planned}. {_REPORTED}: {'; '.join(reported)}" if reported else planned

    def _reported(self) -> list[str]:
        return [f"{self._name(call)}{' (verpasst)' if call.state == 'verpasst' else ''}" for call in self.shelf.calls]

    def close(self) -> None:
        """Das Programm endet."""
        for playing in self._playing:
            playing.fade(0.05)

    def audition(self, kind: str, device: str = PC) -> None:
        """Hoerprobe in den Einstellungen, auf dem Geraet, auf dem gedrueckt wurde"""
        for playing in self._playing:
            playing.fade(0.1)
        self._playing.clear()
        settings = self._host.settings
        sound = chimes.signal(settings.signal) if kind == "signal" else chimes.melody(settings.melody)[: 9 * chimes.RATE] * LEVELS[1][1]
        playing = chimes.OnPage(sound, lambda part: self._host.hum(part, device))
        if kind != "signal":
            asyncio.get_running_loop().call_later(7, playing.fade, 1.5)
        self._playing.append(playing)

    # --- Werkzeuge --------------------------------------------------------------------------------

    @staticmethod
    def knows(name: str) -> bool:
        return name in _NAMES

    @staticmethod
    def filler(name: str) -> str:
        """Ueberbrueckt die Zeit, bis der Aufruf geschrieben ist. Es darf noch nicht nach Erledigung klingen."""
        return "Moment, ich sehe nach." if name == "erinnerungen_lesen" else random.choice(("Gern.", "Alles klar.", "Moment."))

    def run(self, call: ToolCall) -> Answer:
        try:
            arguments = json.loads(call.arguments)
        except ValueError:
            return Answer("Die Angaben waren kein gültiges JSON. Versuche es noch einmal.")
        schema = _NAMES[call.name]
        values = {key: " ".join(str(value).split()) for key, value in arguments.items() if key in schema["properties"] and value is not None} if isinstance(arguments, dict) else {}
        for key in schema["required"]:
            if not values.get(key):
                return Answer(f"Die Angabe „{key}“ fehlt. Versuche es noch einmal oder frag den Nutzer danach.")
        for key, value in values.items():
            allowed = schema["properties"][key].get("enum")
            if allowed and value not in allowed:
                return Answer(f"„{value}“ geht bei „{key}“ nicht. Erlaubt sind: {', '.join(allowed)}. Versuche es noch einmal.")
        try:
            return getattr(self, f"_{call.name}")(**values)
        except Unclear as question:
            self._asked = self._host.last_said()[0]
            return Answer(f"Noch nichts gestellt oder geändert. Der Nutzer wird gerade gefragt: {question} Ruf das Werkzeug nach seiner Antwort noch einmal auf.", str(question))
        except ValueError as error:
            return Answer(f"Das ging nicht: {error}", str(error))
        except OSError as error:
            log.exception("Erinnerungen")
            return Answer("Das ließ sich nicht speichern.", f"Das konnte ich nicht speichern: {error.strerror}. Es ist nichts gestellt.")

    def _when(self, tag: str, uhrzeit: str, in_minuten: str, day: date | None = None, waking: bool = False) -> tuple[datetime, bool]:
        now = self._now()
        if in_minuten and in_minuten != "0":
            if not in_minuten.isdigit() or int(in_minuten) > 60 * 24 * 366:
                raise Unclear("In wie vielen Minuten?")
            return now + timedelta(minutes=int(in_minuten), seconds=30), False  # Sekunden fallen weg, das gleicht es aus.
        turn, said = self._host.last_said()
        at, vague = read_time(uhrzeit or (without_date(tag) if _DAYTIME.search(tag) else ""))
        again = 0 < turn - self._asked <= 2  # Hat er schon einmal nachgefragt, gilt jetzt, was das Modell verstanden hat.
        return settle("" if again or vague else said, read_day(tag, now.date()) or day, at, now, waking), vague

    def _begins_at_once(self, tag: str, wiederholung: str) -> bool:
        """Nennt der Nutzer in diesem Satz mehrere Tage, aber keinen Anfang?

        Zu „werktags“ gibt das Modell gern noch den Montag mit. Am Mittwoch gestellt, schwiege der Wecker damit bis nach dem Wochenende.
        """
        said, today = self._host.last_said()[1], self._now().date()
        if not _WEEKDAY.match(tag) or _BEGINS.search(said):
            return False
        try:
            days = read_repeat(wiederholung, None, today)
            return "," in days and read_repeat(said, None, today) == days
        except Unclear:  # Der Satz antwortet nur auf eine Rueckfrage. Dann gilt, was das Modell verstanden hat.
            return False

    def _erinnerung_stellen(self, art: Kind, text: str = "", tag: str = "", uhrzeit: str = "", in_minuten: str = "", wiederholung: str = "") -> Answer:
        now = self._now()
        if not text and art == "erinnerung":
            raise Unclear("Woran soll ich dich erinnern?")
        if not wiederholung and _OFTEN.search(tag):  # Das Modell schreibt „jeden Montag“ auch gern hierhin.
            wiederholung = tag
        if wiederholung and (tag == wiederholung or tag.lower().startswith("heute") or self._begins_at_once(tag, wiederholung)):
            tag = ""
        moment, vague = self._when(tag, uhrzeit, in_minuten, waking=art == "wecker")
        if art == "wecker" and _ONLY_WAKING.fullmatch(tidy(text)):
            text = ""
        plan = create(art, text or PLAIN, moment, read_repeat(wiederholung, moment.date(), now.date()), vague=vague)
        if any((old.kind, old.text.lower(), old.moment, old.repeat) == (plan.kind, plan.text.lower(), plan.moment, plan.repeat) for old in self.shelf.plans):
            return Answer("Genau das ist schon gestellt.", "Das ist schon gestellt.", True)
        self._put(plan)
        return self._told("Gestellt", plan, now, int(in_minuten) if in_minuten.isdigit() else 0)

    def _told(self, what: str, plan: Reminder, now: datetime, minutes: int = 0) -> Answer:
        done = f"{what}: {'; '.join(self._lines([plan]))}"
        everywhere = self._confirm(plan, now, minutes, " auf allen Geräten") if plan.kind == "wecker" else ""
        return Answer(
            f"{done}. Das ist dem Nutzer schon gesagt, wiederhole es nicht. Hat er noch etwas anderes verlangt, mach das jetzt.",
            self._confirm(plan, now, minutes), True, everywhere,
        )  # fmt: skip

    async def wording(self, answer: Answer) -> str:
        """„Auf allen Geräten“ sagt Nova nur, wenn ein Handy den Wecker wirklich gestellt hat. Verbunden zu sein beweist das nicht."""
        loop = asyncio.get_running_loop()
        until = loop.time() + PROMISE
        while answer.everywhere and self._unsure and not self._taken and loop.time() < until:
            await asyncio.sleep(0.02)
        return answer.everywhere if answer.everywhere and self._taken else answer.spoken

    @staticmethod
    def _confirm(plan: Reminder, now: datetime, minutes: int, where: str = "") -> str:
        """Der Satz mit der ausgerechneten Zeit. Hier faellt dem Nutzer auf, wenn etwas falsch verstanden wurde."""
        often = spoken_repeat(plan.repeat, plan.anchor)
        if often:
            when = f"{often} um {clock(plan.moment)}{where}, das erste Mal {spoken(plan.moment, now).rpartition(' um ')[0].rstrip(',')}"
        elif 0 < minutes < 100:
            when = (f"in {minutes} Minuten" if minutes > 1 else "in einer Minute") + f", um {clock(plan.moment)}{where}"
        else:
            when = f"{spoken(plan.moment, now)}{where}"
        if plan.kind == "wecker":
            about = "" if plan.text == PLAIN else f": {plan.text}"
            return f"Dein Wecker klingelt {when}{about}.{'' if where else ' Lass dafür bitte den Laptop und das Programm an.'}"
        return f"{when[0].upper()}{when[1:]} klopfe ich an: {plan.text}."

    @staticmethod
    def _lines(plans: Iterable[Reminder | Call]) -> list[str]:
        lines = []
        for plan in plans:
            repeat = spoken_repeat(plan.repeat, plan.anchor) if isinstance(plan, Reminder) else ""
            when = f"{repeat} um {clock(plan.moment)}" if repeat else spoken(plan.moment, datetime.now())
            lines.append(f"{'Wecker' if plan.kind == 'wecker' else 'Erinnerung'} „{plan.text}“ {when}")
        return lines

    def _erinnerungen_lesen(self, zeitraum: str = "alle") -> Answer:
        today = self._now().date()
        day = {"heute": today, "morgen": today + timedelta(days=1)}.get(zeitraum)
        lines = self._lines([plan for plan in self.shelf.upcoming() if day is None or _falls_on(plan, day)][:25])
        text = "Gestellt:\n" + "\n".join(f"- {line}" for line in lines) if lines else f"Für {zeitraum} ist nichts gestellt." if day else "Es ist nichts gestellt."
        if reported := self._reported():
            text += f"\n{_REPORTED}:\n" + "\n".join(f"- {line}" for line in reported)
        return Answer(f"{text}\nSag dem Nutzer nur, wonach er gefragt hat.")

    def _erinnerung_aendern(self, welche: str, aktion: str, tag: str = "", uhrzeit: str = "", in_minuten: str = "", text: str = "") -> Answer:
        now = self._now()
        if aktion == "absagen" and re.search(r"\balle\b", welche, re.IGNORECASE) and re.search(r"\b(alle|alles|sämtliche)\b", self._host.last_said()[1], re.IGNORECASE):
            count = len(self.shelf.plans) + len(self.shelf.calls)
            for call in list(self.shelf.calls):
                self.act("done", call.id)
            for plan in list(self.shelf.plans):
                self.shelf.drop(plan.id)
            self.changed()
            return Answer(f"{count} gelöscht. Das ist dem Nutzer schon gesagt.", "Alle Erinnerungen und Wecker sind gelöscht." if count else "Es war nichts gestellt.", True)
        found = self._find(welche)
        if aktion == "absagen":
            if isinstance(found, Call):
                self.act("done", found.id)
            else:
                self.remove(found.id)
            about = f"Der Wecker {spoken(found.moment, now)}" if found.text == PLAIN else f"„{found.text}“"
            return Answer(f"Gelöscht: {self._lines([found])[0]}. Das ist dem Nutzer schon gesagt.", f"{about} ist gestrichen.", True)
        repeat = found.repeat if isinstance(found, Reminder) else ""
        moment, vague = found.moment, isinstance(found, Reminder) and found.vague
        if aktion == "verschieben":
            if not (tag or uhrzeit or in_minuten):
                raise Unclear("Auf wann soll ich es verschieben?")
            kept = found.day if isinstance(found, Reminder) and not repeat else None
            moment, vague = self._when(tag, uhrzeit or f"{found.moment:%H:%M}", in_minuten, None if tag else kept, found.kind == "wecker")
        elif not text:
            raise Unclear("Wie soll der Text heißen?")
        if tag and repeat != MONTHLY and "," not in repeat and repeat:  # „Verschieb das auf Dienstag“ gilt auch fuer die naechsten Wochen.
            repeat = read_repeat("wöchentlich", moment.date(), now.date())
        if isinstance(found, Call):
            if moment <= now:
                raise Unclear("Diese Erinnerung hat sich schon gemeldet. Wann soll sie wiederkommen?")
            self.act("done", found.id)
        plan = create(found.kind, text or found.text, moment, repeat, vague=vague, number=found.id if isinstance(found, Reminder) else "")
        if isinstance(found, Reminder) and repeat == MONTHLY and not tag:
            plan = replace(plan, anchor=found.anchor)
            if not in_minuten:  # „Auf zehn Uhr“ meint weiter den Fuenfzehnten, nicht morgen um zehn.
                plan = plan.after(moment - timedelta(minutes=1)) or plan
        self._put(plan)
        return self._told("Geändert", plan, now)

    def _find(self, wanted: str) -> Reminder | Call:
        """Die gemeinte Erinnerung. Passen mehrere, soll der Nutzer entscheiden."""
        everything: list[Reminder | Call] = [*self.shelf.upcoming(), *self.shelf.calls]
        if not everything:
            raise ValueError("Es ist gerade nichts gestellt.")
        heard = wanted.lower()
        kinds = [kind for kind, word in (("wecker", "weck"), ("erinnerung", "erinner")) if word in heard]
        entries = [entry for entry in everything if entry.kind in kinds] or everything
        words = [word for word in re.findall(r"\w+", re.sub(r"\b(\w*wecker\w*|\w*erinnerung\w*|uhr|um|am|an|der|die|das|den|für|mit|dem|von|meine?n?)\b", " ", heard)) if word]

        def score(entry: Reminder | Call) -> int:
            about = [*re.findall(r"\w+", entry.text.lower()), str(entry.moment.hour), *re.findall(r"\w+", spoken(entry.moment, self._now()).lower())]
            return sum(any(word == other or (len(word) > 3 and (other.startswith(word[:5]) or word.startswith(other[:5]) and len(other) > 3)) for other in about) for word in words)

        best = max(map(score, entries))
        fitting = [entry for entry in entries if score(entry) == best]
        latest, turn = self._latest
        if len(fitting) > 1 and not words and self._host.last_said()[0] - turn <= 2:  # „Doch nicht, lösch die Erinnerung wieder“
            fitting = [entry for entry in fitting if entry.id == latest] or fitting
        if len(fitting) == 1 and (best or len(entries) == 1 or not words):
            return fitting[0]
        names = [f"„{entry.text}“ {spoken(entry.moment, self._now())}" for entry in fitting[:3]]
        raise Unclear(f"Welche meinst du: {' oder '.join(name.replace(',', '') for name in names)}?")


def _falls_on(plan: Reminder, day: date) -> bool:
    """Steht sie an diesem Tag an? `plan.day` ist nur das naechste Mal, und eine taegliche kommt danach wieder."""
    following = plan.after(datetime.combine(day, plan.at) - timedelta(minutes=1)) if plan.day < day else plan
    return following is not None and following.day == day


def _more(call: Call) -> list[str]:
    return [] if call.text == PLAIN else [call.text]


def wants_more(said: str) -> bool:
    """Steckt in dem Satz vielleicht noch eine zweite Bitte oder Frage?"""
    return bool(re.search(r"\b(und|außerdem|dazu|danach|sowie)\b|\?.*\w|[.!]\s+\w", said, re.IGNORECASE)) or turns.names_notebook(said)
