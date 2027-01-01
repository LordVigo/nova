"""Erinnerungen und Wecker: was wann faellig ist, wie es heisst und wo es steht. Ohne Ton und ohne Sprachmodell.

Uhrzeiten sind immer Ortszeit: 7 Uhr bleibt auch nach der Zeitumstellung 7 Uhr. Gerechnet und verglichen wird in Sekunden seit 1970.
"""

from __future__ import annotations

import calendar
import heapq
import json
import logging
import os
import re
import secrets
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from itertools import islice, takewhile
from operator import itemgetter
from pathlib import Path
from typing import Any, Literal

from .vault import write_atomic

log = logging.getLogger("agent.reminders")

Kind = Literal["erinnerung", "wecker"]
State = Literal["kommt", "klingelt", "offen", "verpasst", "später"]

FILE = ".erinnerungen.json"  # Im Ordner des Notizbuchs
LONGEST = 300  # Zeichen: Laenger darf ein Text nicht sein, er wird vorgelesen.
MOST = 200  # So viele Erinnerungen duerfen warten.
SOON = 3 * 3600  # „Um sieben“ meint um halb fuenf nachmittags nicht den naechsten Morgen.
PLAIN = "Wecker"  # So heisst ein Wecker, zu dem nichts weiter zu sagen ist.
FAR = 3653  # Tage, also zehn Jahre: Weiter voraus ist es ein Tippfehler, und mit Zeiten nach dem Jahr 3000 kann Windows nicht rechnen.
AHEAD, HORIZON = 200, timedelta(days=60)  # So viele Termine stellen sich die Handys selbst, und so weit voraus. Android erlaubt 500 je App.
ALARMS, REPORTED = 100, 25  # So viele Wecker gehen darunter vor, und so viele duerfen schon gemeldet sein: Auch wer nie etwas abhakt, wird geweckt.

DAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember")
_SHORT = ("mo", "di", "mi", "do", "fr", "sa", "so")
EVERY_DAY, WORKDAYS, WEEKEND = _SHORT, _SHORT[:5], _SHORT[5:]
MONTHLY = "monatlich"

# Wer keine genaue Uhrzeit nennt, meint ungefaehr das.
_DAYTIMES = {"früh": 8, "morgen": 8, "vormittag": 10, "mittag": 12, "nachmittag": 15, "abend": 19}
EVENING = _DAYTIMES["abend"]


class Unclear(ValueError):
    """Eine Angabe fehlt oder ist mehrdeutig. Der Text ist die Frage an den Nutzer."""


# --- Lesen, was gemeint ist ---------------------------------------------------


_NAMES = "|".join(name.lower() for name in MONTHS)
_DATE = re.compile(rf"\d{{4}}-\d{{1,2}}-\d{{1,2}}|\b\d{{1,2}}\. ?(?:\d{{1,2}}\.|(?:{_NAMES}))(?: ?(?:\d{{4}}|\d\d)\b)?", re.IGNORECASE)


def without_date(text: str) -> str:
    """„nachmittags“ aus „3. Januar nachmittags“. Die Drei ist keine Uhrzeit."""
    return _DATE.sub(" ", text)


def read_day(text: str, today: date) -> date | None:
    """„morgen“, „Freitag“, „30.12.“, „30. Dezember“ oder „2026-12-30“. None: keine Angabe"""
    text = text.strip().lower()
    if not text:
        return None
    for name, offset in (("heute", 0), ("übermorgen", 2), ("morgen", 1)):
        if text.startswith(name):
            return today + timedelta(days=offset)
    try:
        if found := re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", text):
            day = date(int(found[1]), int(found[2]), int(found[3]))
        elif found := re.search(rf"\b(\d{{1,2}})\. ?(?:(\d{{1,2}})\.?|({_NAMES}))(?: ?(\d{{4}}|\d\d)\b)?", text):
            month = int(found[2]) if found[2] else [name.lower() for name in MONTHS].index(found[3]) + 1
            if found[4]:
                day = date(int(found[4]) + (2000 if len(found[4]) == 2 else 0), month, int(found[1]))
            elif (day := date(today.year, month, int(found[1]))) < today:
                day = date(today.year + 1, month, int(found[1]))
    except ValueError:
        raise Unclear("Dieses Datum gibt es nicht. Welchen Tag meinst du?") from None
    if not found:  # Erst jetzt: Bei „Freitag, 15. Januar“ gilt das Datum.
        for index, name in enumerate(DAYS):
            if re.search(rf"\b{name.lower()}", text):
                return today + timedelta(days=(index - today.weekday()) % 7 or 7)  # Der naechste, nicht der heutige
        raise Unclear("Welchen Tag meinst du?")
    if (day - today).days > FAR:
        raise Unclear("Das liegt mehr als zehn Jahre voraus. Welchen Tag meinst du?")
    return day


def read_time(text: str) -> tuple[time, bool]:
    """Uhrzeit und ob sie nur ungefaehr gemeint ist: „15:00“, „7.30 Uhr“, „abends“"""
    text = text.strip().lower()
    if found := re.search(r"\b(\d{1,2})(?:[:.](\d{2}))?\b", text):
        hour, minute = int(found[1]), int(found[2] or 0)
        if hour > 23 or minute > 59:
            raise Unclear("Diese Uhrzeit gibt es nicht. Um wie viel Uhr?")
        return time(hour, minute), False
    for name in ("vormittag", "nachmittag", "mittag", "abend", "früh", "morgen"):
        if name in text:
            return time(_DAYTIMES[name]), True
    raise Unclear("Um wie viel Uhr?")


_ANY_DAY = "|".join((*(name.lower() for name in DAYS), *_SHORT))
_SPAN = re.compile(rf"\b({_ANY_DAY})s? ?(?:bis|-|–) ?({_ANY_DAY})s?\b")

# „Alle zwei Wochen“, „jeden zweiten Montag“, „jeden 1. Montag im Monat“: So etwas kann Nova nicht.
_RARER = re.compile(
    rf"\balle \w+ (woche|monat)|\b((erste|zweite|dritte|vierte|fünfte|letzte|andere)[nrsm]?|[1-5]\.) ?(woche|monat\b|{'|'.join(name.lower() for name in DAYS)})"
    r"|(zwei|drei|vier|vierzehn|sechs|\d)-?(wöch|monatl|tägl|tägig)"
)


def read_repeat(text: str, day: date | None, today: date) -> str:
    """Wiederholung in Kurzform: leer, „monatlich“ oder Wochentage wie „mo,do“"""
    text = text.strip().lower()
    if not text or text in ("nein", "keine", "einmalig", "nie", "null", "none"):
        return ""
    if _RARER.search(text):
        raise Unclear("Größere Abstände kann ich nicht. Soll sich das täglich, werktags, an bestimmten Wochentagen oder monatlich wiederholen?")
    if "monat" in text:
        return MONTHLY
    if found := _SPAN.search(text):  # „Montag bis Freitag“ meint auch die Tage dazwischen.
        first, last = (_SHORT.index(name[:2]) for name in found.groups())
        return ",".join(short for index, short in enumerate(_SHORT) if (index - first) % 7 <= (last - first) % 7)
    if "täglich" in text or "jeden tag" in text:
        return ",".join(EVERY_DAY)
    if "werktag" in text or "arbeitstag" in text or "wochentags" in text:
        return ",".join(WORKDAYS)
    if "wochenende" in text:
        return ",".join(WEEKEND)
    if named := [_SHORT[index] for index, name in enumerate(DAYS) if name.lower() in text or re.search(rf"\b{_SHORT[index]}\b", text)]:
        return ",".join(named)
    if "woche" in text or "wöchentlich" in text:
        return _SHORT[(day or today).weekday()]
    raise Unclear("Wie oft soll sich das wiederholen: täglich, werktags, an bestimmten Wochentagen oder monatlich?")


_HOURS = ("null", "ein", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht", "neun", "zehn", "elf", "zwölf")
_DAYTIME = re.compile(
    r"\b(morgens|(jeden|heute|am|diesen|\w+tag) ?morgen|\w*früh|\w*vormittags?|\w*mittags?|\w*nachmittags?|\w*abends?|\w*nachts?)\b", re.IGNORECASE
)
_FULL_DAY = re.compile(
    r"\b(1[3-9]|2[0-3])( uhr|[:.][0-5]\d\b)|\b(um|gegen|auf|ab) (1[3-9]|2[0-3])\b|\b(drei|vier|fünf|sech|sieb|acht|neun)zehn\b|\b((ein|zwei|drei)und)?zwanzig uhr\b",
    re.IGNORECASE,
)


def _names_hour(said: str, at: time) -> bool:
    """Nennt der Nutzer diese Stunde selbst? „Halb acht“ und „Viertel vor acht“ zaehlen fuer 7:30 und 7:45."""
    hours = {at.hour % 12 or 12} | ({(at.hour + 1) % 12 or 12} if at.minute >= 15 else set())
    return any(re.search(rf"\b({hour}|{_HOURS[hour]}s?)\b", said, re.IGNORECASE) for hour in hours)


def settle(said: str, day: date | None, at: time, now: datetime, waking: bool = False) -> datetime:
    """Tag und Uhrzeit zusammensetzen. „Um drei“ meint nachmittags, bei „um sieben“ kann beides gemeint sein.

    `said` ist der Satz des Nutzers. Das Sprachmodell legt sich gern still auf eine der beiden Moeglichkeiten fest.
    Mit `waking` geht es ums Wecken, und das meint den Morgen, ausser es ist gleich so weit.
    """
    if at.hour % 12 and not _DAYTIME.search(said) and not _FULL_DAY.search(said) and _names_hour(said, at):
        options = [_next(day, at.replace(hour=hour), now) for hour in (at.hour % 12, at.hour % 12 + 12)]
        options = sorted(option for option in options if option > now)
        if not waking and (awake := [option for option in options if option.hour >= 6]):
            options = awake
        if len(options) == 1:
            return options[0]
        if options:
            if day is None and (options[0] - now).total_seconds() < SOON:
                return options[0]
            early, late = sorted(options, key=lambda option: option.hour)
            if waking and early.hour >= 3:
                return early
            if at.hour % 12 in (6, 7, 8):
                raise Unclear(f"Meinst du {clock(early)} morgens oder {clock(late)} abends?")
    moment = _next(day, at, now)
    if moment <= now:
        raise Unclear(f"{clock(moment)} ist heute schon vorbei. Meinst du morgen?" if moment.date() == now.date() else "Dieser Tag ist schon vorbei. Welchen meinst du?")
    return moment


def _next(day: date | None, at: time, now: datetime) -> datetime:
    """Ohne Tag: heute, oder wenn das schon vorbei ist, morgen"""
    moment = datetime.combine(day or now.date(), at)
    return moment + timedelta(days=1) if day is None and moment <= now else moment


# --- Sagen, wann es ist ---------------------------------------------------------


def clock(moment: datetime | time) -> str:
    return f"{moment.hour} Uhr" if not moment.minute else f"{moment.hour}:{moment.minute:02} Uhr"


def spoken_day(day: date, today: date) -> str:
    """„heute“, „morgen, Mittwoch,“ oder „am Freitag, dem 2. Januar,“. Den Wochentag hoert der Nutzer mit, dann faellt ein falscher Tag auf."""
    name = DAYS[day.weekday()]
    match (day - today).days:
        case 0:
            return "heute"
        case 1:
            return f"morgen, {name},"
        case 2:
            return f"übermorgen, {name},"
    year = f" {day.year}" if day.year != today.year and (day - today).days > 300 else ""
    return f"am {name}, dem {day.day}. {MONTHS[day.month - 1]}{year},"


def spoken(moment: datetime, now: datetime) -> str:
    return f"{spoken_day(moment.date(), now.date())} um {clock(moment)}"


def spoken_repeat(repeat: str, anchor: int = 1) -> str:
    """„jeden Werktag“, leer ohne Wiederholung"""
    if not repeat:
        return ""
    if repeat == MONTHLY:
        return f"jeden Monat am {anchor}."
    days = tuple(repeat.split(","))
    if days == EVERY_DAY:
        return "jeden Tag"
    if days == WORKDAYS:
        return "jeden Werktag"
    *first, last = (DAYS[_SHORT.index(day)] for day in days)
    return f"jeden {', '.join(first)} und {last}" if first else f"jeden {last}"


# --- Eine Erinnerung ------------------------------------------------------------


def after_rest(moment: datetime, begin: str, end: str) -> datetime:
    """Das Ende der Ruhezeit, falls es bis dahin warten muss, sonst der Zeitpunkt selbst"""
    at = f"{moment:%H:%M}"
    if not (begin <= at < end if begin <= end else at >= begin or at < end):
        return moment
    over = datetime.combine(moment.date(), time.fromisoformat(end))
    return over if over > moment else over + timedelta(days=1)


@dataclass(frozen=True)
class Reminder:
    """Geplant. Der Tag ist immer der des naechsten Mals."""

    id: str
    kind: Kind
    text: str
    day: date
    at: time
    repeat: str = ""
    anchor: int = 0  # Tag im Monat bei monatlicher Wiederholung: Aus dem 31. wird im Februar der 28. und im Maerz wieder der 31.
    vague: bool = False  # Der Nutzer hat keine genaue Uhrzeit genannt. Dann gilt die Ruhezeit.

    @property
    def moment(self) -> datetime:
        return datetime.combine(self.day, self.at)

    @property
    def due(self) -> float:
        return self.moment.timestamp()

    @property
    def call_id(self) -> str:
        """So heisst dieses eine Mal, wenn es sich meldet. Die Handys nennen es genauso, auch wenn der PC aus ist."""
        return f"{self.id}@{self.moment.isoformat(timespec='minutes')}"

    def call(self, late: bool = False) -> Call:
        """Dieses eine Mal, ausgeloest"""
        return Call(self.call_id, self.id, self.kind, self.text, self.moment, late=late, vague=self.vague)

    def latest(self, now: datetime) -> Reminder:
        """Das letzte faellige Mal. War der PC tagelang aus, sind die davor ueberholt. Liegt noch alles in der Zukunft, das naechste."""
        one = self
        while (following := one.after(one.moment)) and following.moment <= now:
            one = following
        return one

    def after(self, moment: datetime) -> Reminder | None:
        """Das naechste Mal nach diesem Zeitpunkt. None: Es gibt keins mehr."""
        if not self.repeat:
            return None
        day = moment.date() if moment.time() < self.at else moment.date() + timedelta(days=1)
        if self.repeat == MONTHLY:
            year, month = day.year, day.month
            while (found := date(year, month, min(self.anchor, calendar.monthrange(year, month)[1]))) < day:
                year, month = (year + 1, 1) if month == 12 else (year, month + 1)
            return replace(self, day=found)
        while _SHORT[day.weekday()] not in self.repeat.split(","):
            day += timedelta(days=1)
        return replace(self, day=day)

    def store(self) -> dict[str, Any]:
        return {
            "id": self.id, "art": self.kind, "text": self.text, "tag": self.day.isoformat(), "uhrzeit": f"{self.at:%H:%M}", "wiederholung": self.repeat or None,
            "monatstag": self.anchor or None, "ungefaehr": self.vague,
        }  # fmt: skip

    @classmethod
    def read(cls, item: dict[str, Any]) -> Reminder:
        repeat = item.get("wiederholung") or ""
        if repeat != MONTHLY and not set(filter(None, repeat.split(","))) <= set(_SHORT):
            raise ValueError(repeat)
        kind: Kind = "wecker" if item["art"] == "wecker" else "erinnerung"
        day = date.fromisoformat(item["tag"])
        return cls(str(item["id"]), kind, str(item["text"]), day, time.fromisoformat(item["uhrzeit"]), repeat, int(item.get("monatstag") or day.day), bool(item.get("ungefaehr")))


@dataclass
class Call:
    """Ausgeloest und noch nicht erledigt. Eine Wiederholung ist dann schon fuer das naechste Mal geplant."""

    id: str
    plan: str  # Kennung der Erinnerung, aus der er kommt
    kind: Kind
    text: str
    moment: datetime  # Wofuer er gestellt war
    state: State = "kommt"
    since: float = 0.0  # Seit wann er klingelt
    again: float = 0.0  # „Später“: dann wieder
    late: bool = False  # Nachgeholt: Der PC oder das Programm war aus, oder das „Später“ vom Handy kam erst nach der neuen Zeit an.
    vague: bool = False
    pressed: float = 0.0  # Wann der Nutzer zuletzt „Später“ gesagt hat. Von zwei Geraeten gilt das juengere.
    named: float = 0.0  # Mit dieser Zeit hat er sich gemeldet. So nennt ihn der Plan weiter: Eine andere haelt ein Handy fuer neu oder fuer laengst vorbei.

    def due(self, quiet: tuple[str, str]) -> float:
        """Dann sollte er sich melden. Eine nur ungefaehr gestellte Erinnerung wartet das Ende der Ruhezeit ab, „Später“ meint genau diese Zeit."""
        if self.kind == "erinnerung" and self.vague and not self.again:
            return after_rest(self.moment, *quiet).timestamp()
        return self.again or self.moment.timestamp()

    def at(self, now: datetime, quiet: tuple[str, str]) -> float:
        """Diese Zeit nennt der Plan. Auch eine nachgeholte Erinnerung wartet das Ende der Ruhezeit ab, ein Wecker nie."""
        if self.kind == "erinnerung" and self.state == "kommt" and self.late and (rested := after_rest(now, *quiet)) > now:
            return rested.timestamp()
        return self.named or self.due(quiet)

    def store(self) -> dict[str, Any]:
        return {
            "id": self.id, "plan": self.plan, "art": self.kind, "text": self.text, "fuer": self.moment.isoformat(timespec="minutes"), "zustand": self.state,
            "seit": self.since, "wieder": self.again, "nachgeholt": self.late, "ungefaehr": self.vague,
            "gedrueckt": self.pressed, "genannt": self.named,
        }  # fmt: skip

    @classmethod
    def read(cls, item: dict[str, Any]) -> Call:
        state: State = item["zustand"] if item["zustand"] in ("kommt", "klingelt", "offen", "verpasst", "später") else "offen"
        kind: Kind = "wecker" if item["art"] == "wecker" else "erinnerung"
        return cls(
            str(item["id"]), str(item.get("plan", "")), kind, str(item["text"]), datetime.fromisoformat(item["fuer"]), state,
            float(item.get("seit") or 0), float(item.get("wieder") or 0), bool(item.get("nachgeholt")), bool(item.get("ungefaehr")),
            float(item.get("gedrueckt") or 0), float(item.get("genannt") or 0),
        )  # fmt: skip


def tidy(text: str) -> str:
    """Der Text, so wie er dasteht und vorgelesen wird"""
    text = " ".join(text.split()).strip(" .\"„“")
    return (text[:1].upper() + text[1:])[:LONGEST]


def new_id() -> str:
    return secrets.token_hex(4)


class Shelf:
    """Alle Erinnerungen in einer Datei. Sie ist die einzige Wahrheit."""

    def __init__(self, file: Path) -> None:
        self.plans: list[Reminder] = []
        self.calls: list[Call] = []
        self.rev, self.epoch = 0, new_id()  # Der wievielte Stand dieser Datei es ist. Daran zeigt sich, ob ein Handy denselben hat.
        self.damaged = False
        self._file = file
        if file.exists():
            self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self._file.read_text(encoding="utf-8-sig"))
            self.plans = [Reminder.read(item) for item in data["geplant"]]
            self.calls = [Call.read(item) for item in data["gemeldet"]]
            self.rev = int(data.get("stand") or 0)
            self.epoch = str(data.get("epoche") or self.epoch)
        except (ValueError, KeyError, TypeError, AttributeError):
            self.plans, self.calls, self.damaged = [], [], True
            damaged = self._file.with_name(f"{self._file.name}.defekt")
            os.replace(self._file, damaged)
            log.error("%s war beschädigt und heißt jetzt %s.", self._file, damaged.name)

    def save(self) -> None:
        data = {"stand": self.rev + 1, "epoche": self.epoch, "geplant": [plan.store() for plan in self.plans], "gemeldet": [call.store() for call in self.calls]}
        write_atomic(self._file, json.dumps(data, ensure_ascii=False, indent=1))
        self.rev += 1

    def upcoming(self) -> list[Reminder]:
        return sorted(self.plans, key=lambda plan: plan.due)

    def find(self, number: str) -> Reminder | None:
        return next((plan for plan in self.plans if plan.id == number), None)

    def call(self, number: str) -> Call | None:
        return next((call for call in self.calls if call.id == number), None)

    def put(self, plan: Reminder) -> None:
        """Neu aufnehmen oder ersetzen. Was sich nicht speichern laesst, gilt auch nicht."""
        before = self.plans
        self.plans = [*(old for old in before if old.id != plan.id), plan]
        try:
            self.save()
        except OSError:
            self.plans = before
            raise

    def drop(self, number: str) -> None:
        before = self.plans, self.calls
        self.plans = [plan for plan in self.plans if plan.id != number]
        self.calls = [call for call in self.calls if call.id != number]
        try:
            self.save()
        except OSError:
            self.plans, self.calls = before
            raise

    def occurrences(self, now: datetime, quiet: tuple[str, str]) -> list[dict[str, Any]]:
        """Was die Handys selbst stellen sollen: erst, was sich schon gemeldet hat und noch offen ist, dann Ueberfaelliges, dann was kommt.
        Wird der Platz knapp, bekommen ihn die Wecker."""
        opened = sorted((_entry(call, call.at(now, quiet)) for call in self.calls), key=_at)
        reported = [entry for entry in opened if entry["rung"]][-REPORTED:]
        until = (now + HORIZON).timestamp()

        def coming(kind: Kind) -> Iterator[dict[str, Any]]:
            waiting = (entry for entry in opened if entry["art"] == kind and not entry["rung"])
            found = heapq.merge(waiting, *(_coming(plan.latest(now), quiet) for plan in self.plans if plan.kind == kind), key=_at)
            return takewhile(lambda entry: entry["at"] <= until, found)

        alarms = coming("wecker")
        first = [*islice(alarms, ALARMS)]
        rest = islice(heapq.merge(alarms, coming("erinnerung"), key=_at), AHEAD - len(reported) - len(first))
        known = {call.id for call in self.calls}
        return sorted([*reported, *first, *rest], key=lambda entry: (entry["id"] not in known, entry["at"]))

    def fire(self, plan: Reminder, now: datetime, late: bool) -> Call:
        """Ausloesen und die Wiederholung weiterstellen. Eine aeltere Meldung derselben Erinnerung ist damit ueberholt."""
        plan = plan.latest(now)
        call = plan.call(late)
        following = plan.after(now)
        self.plans = [old for old in self.plans if old.id != plan.id] + ([following] if following else [])
        self.calls = [old for old in self.calls if old.plan != plan.id] + [call]
        return call

    def belated(self, number: str, until: float) -> Call | None:
        """Genau dieses Mal ausloesen, weil der Nutzer am Handy schon darauf reagiert hat. None: Es ist verschoben, geloescht oder erst nach `until` faellig."""
        one = self.find(number.partition("@")[0])
        while one and one.due <= until:
            if one.call_id == number:
                return self.fire(one, one.moment, late=False)
            one = one.after(one.moment)
        return None


_at = itemgetter("at")


def _entry(call: Call, at: float) -> dict[str, Any]:
    text = "" if (call.kind, call.text) == ("wecker", PLAIN) else call.text
    return {"id": call.id, "art": call.kind, "text": text, "at": int(at), "rung": call.state in ("klingelt", "offen", "verpasst")}


def _coming(one: Reminder | None, quiet: tuple[str, str]) -> Iterator[dict[str, Any]]:
    """Dieses Mal und alle danach"""
    while one:
        call = one.call()
        yield _entry(call, call.due(quiet))
        one = one.after(one.moment)


def create(kind: Kind, text: str, moment: datetime, repeat: str = "", *, vague: bool = False, number: str = "") -> Reminder:
    """Pruefen und anlegen. Bei einer Wiederholung ist `moment` der frueheste Zeitpunkt."""
    text = tidy(text)
    if not text:
        raise Unclear("Woran soll ich dich erinnern?")
    plan = Reminder(number or new_id(), kind, text, moment.date(), moment.time().replace(second=0, microsecond=0), repeat, moment.day, vague)
    return (plan.after(moment - timedelta(minutes=1)) or plan) if repeat else plan
