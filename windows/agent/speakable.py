"""Text fuer die Sprachausgabe: fortlaufend in Stuecke teilen und Unsprechbares entfernen."""

from __future__ import annotations

import re

_SENTENCE = re.compile(r"[.!?…]+[\"“”»«')\]]*(?=\s)|\n+")
_CLAUSE = re.compile(r"[,;:](?=\s)|\s[–—-](?=\s)")
# Punkt nach Abkuerzung, einzelnem Buchstaben oder Ordnungszahl beendet keinen Satz.
_NO_END = re.compile(
    r"(?:^|[\s(„\"])(?:[A-Za-zÄÖÜäöü]|\d{1,2}|Dr|Prof|Nr|ca|bzw|Str|St|Mio|Mrd|inkl|evtl|ggf|vgl|Tel|Hr|Fr|geb|max|min|Abs|Art)\.$"
)

FIRST_CLAUSE = 8  # Ab so vielen Zeichen darf schon vor einem Komma gesprochen werden.
FIRST_LIMIT = 90
LONG = 150  # Laengere Saetze werden am Komma geteilt.
LIMIT = 260


class Chunker:
    """Teilt den entstehenden Text. Aneinandergehaengt ergeben die Stuecke wieder genau den Text."""

    def __init__(self) -> None:
        self._rest = ""
        self._first = True

    def feed(self, piece: str) -> list[str]:
        self._rest += piece
        chunks = []
        while cut := self._find():
            chunks.append(self._rest[:cut])
            self._rest = self._rest[cut:]
            self._first = False
        return chunks

    def flush(self) -> list[str]:
        rest, self._rest = self._rest, ""
        return [rest] if rest else []

    def _find(self) -> int:
        text = self._rest
        start = len(text) - len(text.lstrip())
        for match in _SENTENCE.finditer(text, start):
            if match.group().startswith("\n") or not _NO_END.search(text[: match.end()]):
                end = match.end()
                if self._first and (early := self._clause(text, start, FIRST_CLAUSE, end)):
                    return early
                return end if end <= LIMIT else self._clause(text, start, 40, LIMIT) or end
        if self._first:
            return self._clause(text, start, FIRST_CLAUSE, len(text)) or self._word(text, FIRST_LIMIT)
        if len(text) > LONG:
            return self._clause(text, start, 40, len(text)) or self._word(text, LIMIT)
        return 0

    @staticmethod
    def _clause(text: str, start: int, minimum: int, end: int) -> int:
        for match in _CLAUSE.finditer(text, start, end):
            if match.end() - start >= minimum:
                return match.end()
        return 0

    @staticmethod
    def _word(text: str, limit: int) -> int:
        return text.rfind(" ", 0, limit) + 1 if len(text) > limit else 0


_EMOJI = re.compile("[\U0001f000-\U0001faff\u2190-\u2bff\ufe0f\u200d\u20e3]+")
_FOREIGN = re.compile(r"[\u0370-\u1fff\u2e80-\ud7ff\uf900-\ufaff]+")  # Griechisch, Kyrillisch, Chinesisch …
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_URL = re.compile(r"https?://(?:www\.)?([^\s/)]+)\S*?(?=[.,;:!?)]*(?:\s|$))")
_PHONE = re.compile(r"(?<![\d.,])(?:\+\d{1,3}[\s/-]?)?0?\d{2,5}(?:[\s/-]\d{2,}){1,5}(?!\d)|(?<![\d.,:])0\d{4,}")
_MONTH = "Jan|Feb|März|Apr|Mai|Jun|Jul|Aug|Sep|Okt|Nov|Dez"
# Mitten in der Zeile beginnt ein Stueck mit einem Leerzeichen. Dann ist die Zahl keine Aufzaehlung, sondern etwa ein Datum.
_BULLET = re.compile(rf"^(?:\s*[-*•–]|\d{{1,2}}[.)](?!\s+(?:{_MONTH})))\s+", re.MULTILINE)
_LINE_END = re.compile(r"([^\s.!?:;,…])[ \t]*\n+")
_CLOCK = re.compile(r"\b(\d{1,2})[:.]([0-5]\d) Uhr\b")
_DIGITS = "null eins zwei drei vier fünf sechs sieben acht neun".split()


def _spell_phone(match: re.Match[str]) -> str:
    text = match.group()
    if not re.match(r"\+|0", text) or sum(char.isdigit() for char in text) < 5:
        return text  # Keine Telefonnummer, sondern etwa „20 000“.
    groups = [group for group in re.split(r"[\s/-]+", text) if group]
    spelled = ", ".join(" ".join(_DIGITS[int(char)] for char in group if char.isdigit()) for group in groups)
    return ("plus " if text.startswith("+") else "") + spelled


def _clock(match: re.Match[str]) -> str:
    """Piper liest „14:30 Uhr“ sonst als „vierzehn Uhr dreißig Uhr“."""
    hour, minute = int(match[1]), int(match[2])
    return f"{hour} Uhr {minute or ''}".strip()


def speakable(text: str) -> str:
    """Was die Stimme bekommt. Leer heisst: nichts zu sagen."""
    text = _LINK.sub(r"\1", text.replace("\u2212", "-"))  # Das echte Minuszeichen
    text = _URL.sub(r"\1", text)
    text = _BULLET.sub("", text)
    text = _LINE_END.sub(r"\1. ", text)
    text = re.sub(r"[*_`#~|<>^\\]+", "", text)
    text = _FOREIGN.sub(" ", _EMOJI.sub(" ", text))
    text = _PHONE.sub(_spell_phone, _CLOCK.sub(_clock, text))
    text = re.sub(r"\s*[(\[{]\s*", ", ", text)
    text = re.sub(r"\s*[)\]}]", ",", text)
    text = re.sub(r"(?<=\d)\s*[–—]\s*(?=\d)", " bis ", text)
    text = re.sub(r"\s+[–—-](?:\s+|$)", ", ", text)  # Am Ende steht er, weil `Chunker` gern dort schneidet.
    text = text.replace("&", " und ").replace("„", "").replace("“", "").replace("”", "").replace('"', "")
    text = re.sub(r"\bmhm\b", "hm", text, flags=re.IGNORECASE)
    text = re.sub(r"[ \t\n]+", " ", text)
    text = re.sub(r"\s+([,.!?;:])", r"\1", text)
    text = re.sub(r",(?:\s*,)+", ",", text)
    text = re.sub(r",\s*([.!?;:])", r"\1", text)
    text = text.strip().lstrip(",;:. ")
    return text if re.search(r"[A-Za-zÄÖÜäöüß0-9]", text) else ""
