"""Novas Laute: entscheidet, ob vor einer Antwort gelacht, geseufzt oder geraeuspert wird. Ohne Ton und ohne Modell, und im Zweifel gegen den Laut."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import NamedTuple

from . import turns

LAUGHS = ("glucksen", "lachen")  # Im Wechsel
_LAUGH_AGAIN = 180.0, 2  # Sekunden und Antworten, die dazwischen liegen muessen
LAUGH_WITHIN = 2.0  # Sekunden nach dem Ende seines Lachens. Danach wirkt es wie eine eigene Bemerkung.
_MUSINGS = {"hm": "hm", "tja": "tja", "ach so": "achso", "achso": "achso", "puh": "seufzen", "uff": "seufzen"}
NAMES = ("haha", "raeuspern", *LAUGHS, *dict.fromkeys(_MUSINGS.values()))  # Alle Aufnahmen, die es dafuer braucht
_MUSE_AGAIN, _SAME_AGAIN = 4, 8  # Hoechstens in jeder vierten Antwort einer davon, derselbe fruehestens acht Antworten spaeter
_COUGH_AGAIN = 30 * 60.0  # Sekunden

_OPENER = re.compile(r"^\s*(hm+|tja|ach ?so|puh+|uff|a?haha(?:ha)*h?)\s*(?:[,.!…]+|[–—-](?=\s))\s*", re.IGNORECASE)
_WORRY = re.compile(
    r"krank|schmerz|unf[aä]ll|gestorben|\btod(?!o)|\btot\b|\btote[nrs]?\b|angst|ängst|traurig|beerdigung|gekündigt|kündigung|notfall|notfäll|trennung",
    re.IGNORECASE,
)
_SORRY = re.compile(
    r"\bleid\b|entschuldig|\bsorry\b|verzeih|\bleider\b|\bfehler|nicht geklappt|klappt (gerade |leider )?nicht|funktioniert (gerade |leider )?nicht|"
    r"schief\s?gegangen|schief\s?gelaufen",
    re.IGNORECASE,
)
_NUMBER = re.compile(
    r"(?:ein|eins|zwei|zwo|drei|dreißig|vier|fünf|sechs?|sieben|sieb|acht|neun|zehn|elf|zwölf|zwanzig|(?:vier|fünf|sech|sieb|acht|neun)zig|hundert|tausend|und)+|\d+"
)
_DATES = frozenset(
    """montag dienstag mittwoch donnerstag freitag samstag sonntag januar februar märz april mai juni juli august september oktober november dezember
    null""".split()
)
_AROUND_FIGURES = frozenset(
    """es das heute morgen gestern jetzt ist sind wird macht ergibt war gleich genau etwa rund kurz halb viertel vor nach um am der den ein eine und komma minus
    uhr minute minuten stunde stunden sekunde sekunden grad prozent euro cent meter kilometer kilo jahr jahre tag tage""".split()
)

# Er bittet um eine Geschichte, ein Maerchen, einen Witz oder ums Vorlesen. „Ich erzaehle dir einen Witz“, „etwas ueber die Geschichte Roms“ und
# „Kennst du die Geschichte von Hannibal?“ sind es nicht.
_YOU = r"(?:kannst|könntest|würdest|magst|möchtest|willst|erzählst|kennst|weißt|hast) du"
_TALE = re.compile(
    rf"\b(?:erzähle?|lies|{_YOU})\b[^.?!]*\b(?:gute[- ]?nacht[- ]?|kurz|grusel|tier|liebes|weihnachts)?(?:geschichten?|märchen|witze?)\b|"
    rf"\b(?:will|möchte|würde)\b[^.?!]*\b(?:geschichten?|märchen|witze?)\b[^.?!]*\bhören\b",
    re.IGNORECASE,
)
_READS = re.compile(rf"\b(?:lies|liest du)\b[^.?!]*\bvor\b|\b{_YOU}\b[^.?!]*\bvorlesen\b", re.IGNORECASE)
_NO_TALE = re.compile(
    r"\bdir\b|\bkeinen?\b|\bnicht\b|\b(?:über|zur|aus)\b[^.?!]*\bgeschichte\b|\bgemacht\b|\berzählt\b|\bgelesen\b|"
    r"\b(?:kennst|weißt|hast) du\b[^.?!]*\b(?:die|der|das|den|dies\w+)\s+(?:\w+\s+)?(?:geschichten?|märchen|witze?)\b",
    re.IGNORECASE,
)


def wants_tale(text: str) -> bool:
    """Bittet er darum, dass Nova etwas erzaehlt oder vorliest?"""
    return any((_TALE.search(sentence) or _READS.search(sentence)) and not _NO_TALE.search(sentence) for sentence in re.split(r"[.?!]+", text))


def only_a_figure(text: str) -> bool:
    """Nur eine Zahl, eine Uhrzeit oder ein Datum"""
    rest = [word for word in turns.words(text) if word not in _AROUND_FIGURES]
    return bool(rest) and all(word in _DATES or _NUMBER.fullmatch(word) for word in rest)


@dataclass(frozen=True)
class Moment:
    """Worauf Nova antwortet und was dagegen spricht, dabei einen Laut von sich zu geben"""

    said: str = ""  # Was er gesagt hat
    before: str = ""  # Was er davor gesagt hat
    ended: float = -math.inf  # Da hoerte er auf zu sprechen.
    cheerful: bool = False  # Beim Mal davor hat er gelacht.
    solemn: bool = True  # Hier passt keiner, etwa weil ein Wecker klingelt. Gilt auch, wenn Nova von sich aus spricht.


class Choice(NamedTuple):
    sound: str  # Name der Aufnahme, oder nichts
    text: str  # Zu lesen und zu merken
    spoken: str  # Zu sprechen. Steht ein Laut fuer das erste Wort, fehlt es hier.
    until: float = math.inf  # Danach waere der Laut zu spaet.


class Sounds:
    """Merkt sich, welcher Laut wann zu hoeren war. `choose` aendert daran nichts: Die meisten heimlichen Antworten werden verworfen."""

    def __init__(self) -> None:
        self._answers = 0
        self._last: dict[str, tuple[int, float]] = {}  # In der wievielten Antwort und wann

    def count(self, sound: str, now: float) -> None:
        """Eine Antwort ist zu hoeren, mit diesem Laut oder ohne."""
        self._answers += 1
        if sound:
            self._last[sound] = self._answers, now

    def choose(self, moment: Moment, answer: str, now: float) -> Choice:
        """`answer` ist das erste Stueck der Antwort, leer, wenn er nur gelacht hat."""
        found = _OPENER.match(answer)
        word = re.sub(r"\s+", " ", found[1].lower()) if found else ""
        rest = answer[found.end() :] if found else answer
        rest = rest[:1].upper() + rest[1:] if found else rest
        if moment.solemn or _WORRY.search(f"{moment.said} {moment.before}") or _SORRY.search(answer) or only_a_figure(rest):
            return Choice("", rest, rest)
        laughs = "haha" in word
        if sound := self._before(moment, now):
            until = moment.ended + LAUGH_WITHIN if sound in LAUGHS else math.inf
            if not word or rest:
                return Choice(sound, rest, rest, until)
            return Choice(sound, answer, "", until) if laughs else Choice("", "", "")  # Ohne das Wort bleibt nichts. Ueber den Laut entscheidet dann das naechste Stueck.
        if laughs:
            merry = moment.cheerful or turns.laughs(moment.said) or turns.laughs(moment.before)
            sound = "haha" if merry and not self._may_laugh(now) else ""
        elif word:
            sound = self._musing(next(sound for name, sound in _MUSINGS.items() if word.startswith(name)))
        return Choice(sound, answer, rest) if sound else Choice("", rest, rest)

    def _before(self, moment: Moment, now: float) -> str:
        """Ein Laut vor der Antwort, zusaetzlich zu ihrem Text"""
        if turns.ends_laughing(moment.said) and now <= moment.ended + LAUGH_WITHIN and self._may_laugh(now):
            return LAUGHS[1] if self._latest(LAUGHS) == self._last.get(LAUGHS[0]) else LAUGHS[0]
        if wants_tale(moment.said) and now - self._latest(("raeuspern",))[1] >= _COUGH_AGAIN:
            return "raeuspern"
        return ""

    def _may_laugh(self, now: float) -> bool:
        answer, at = self._latest(LAUGHS)
        return now - at >= _LAUGH_AGAIN[0] and self._answers - answer >= _LAUGH_AGAIN[1]

    def _musing(self, sound: str) -> str:
        """Steht die Aufnahme fuer das Wort? Zu oft klaenge sie wie eine Marotte."""
        coming = self._answers + 1
        free = coming - self._latest(tuple(_MUSINGS.values()))[0] >= _MUSE_AGAIN and coming - self._latest((sound,))[0] >= _SAME_AGAIN
        return sound if free else ""

    def _latest(self, sounds: tuple[str, ...]) -> tuple[float, float]:
        return max((self._last[sound] for sound in sounds if sound in self._last), default=(-math.inf, -math.inf))
