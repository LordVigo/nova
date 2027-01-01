"""Aus einem Markdown-Text des Sprachmodells wird eine Datei: Word, PDF, Excel, CSV, Text oder Markdown.

Der Text ist fremd: Nichts darin wird ausgefuehrt. Typst bekommt ihn als Daten, Excel und CSV bekommen keine Formeln daraus.
"""

from __future__ import annotations

import csv
import io
import json
import re
import textwrap
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time
from decimal import Decimal
from functools import cache
from html import escape
from itertools import groupby
from math import ceil
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

if TYPE_CHECKING:
    import typst
    from markdown_it.rules_block import StateBlock
    from markdown_it.token import Token

Format = Literal["word", "pdf", "excel", "csv", "text", "markdown"]


@dataclass(frozen=True)
class Kind:
    suffix: str
    mime: str
    label: str


FORMATS: dict[Format, Kind] = {
    "word": Kind(".docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "Word"),
    "pdf": Kind(".pdf", "application/pdf", "PDF"),
    "excel": Kind(".xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "Excel"),
    "csv": Kind(".csv", "text/csv", "CSV"),
    "text": Kind(".txt", "text/plain", "Text"),
    "markdown": Kind(".md", "text/markdown", "Markdown"),
}


def render(title: str, source: str, kind: Format, day: date) -> bytes:
    """Der Inhalt der Datei. Der Titel steht darin genau einmal, auch wenn der Text schon mit ihm beginnt."""
    title = " ".join(_CONTROL.sub("", title).split())
    source = _clean(title, source)
    match kind:
        case "word":
            return _word(_PAIR.sub(r"„\1“", title), _parse(source, quotes=True), day)
        case "pdf":
            return _pdf(_PAIR.sub(r"„\1“", title), _parse(source, quotes=True), day)
        case "excel":
            return _excel(title, _parse(source), day)
        case "csv":
            return _csv(title, _parse(source))
        case "text":
            return _text(title, _parse(source))
        case "markdown":
            return _markdown(title, source)


def has_table(source: str) -> bool:
    """Lohnt sich eine Excel-Datei?"""
    return any(len(table.rows) > 1 for _, table in _tables(_parse(_clean("", source))))


# --- Der Text und seine Bausteine ---


@dataclass
class Span:
    """Ein Stueck Text mit einheitlicher Auszeichnung. Ein Zeilenumbruch ist ein eigenes Stueck."""

    text: str
    bold: bool = False
    italic: bool = False
    strike: bool = False
    code: bool = False
    link: str = ""


class Number(NamedTuple):
    amount: Decimal
    decimals: int = 0
    grouped: bool = False  # Mit Tausenderpunkten geschrieben
    before: str = ""  # Einheit davor oder dahinter, samt Leerzeichen
    after: str = ""

    @property
    def unit(self) -> str:
        return _UNITS.get((self.before + self.after).strip(), "")

    def __str__(self) -> str:
        digits = f"{abs(self.amount):{',' if self.grouped else ''}.{self.decimals}f}".translate(_GERMAN)
        return f"{'-' if self.amount < 0 else ''}{self.before}{digits}{self.after}"


@dataclass
class Cell:
    spans: list[Span]
    value: Number | date | None = None
    total: bool = False  # Stand als =SUMME im Text.
    adds: list[tuple[int, int]] = field(default_factory=list)  # Zeilen von bis, die hier zusammengezaehlt sind

    @property
    def text(self) -> str:
        return _plain(self.spans)


@dataclass
class Table:
    align: list[str]
    rows: list[list[Cell]]  # Die erste ist der Kopf.
    lines: list[int]  # Wo die Zeilen im Text stehen


@dataclass
class Heading:
    level: int
    spans: list[Span]


@dataclass
class Paragraph:
    spans: list[Span]


@dataclass
class Code:
    text: str


@dataclass
class Quote:
    blocks: list[Block]


@dataclass
class Item:
    blocks: list[Block]
    checked: bool | None = None  # Nur bei Aufgaben


@dataclass
class Items:
    items: list[Item]
    start: int | None = None  # Erste Nummer, sonst eine Liste mit Punkten


@dataclass
class Rule:
    pass


Block = Heading | Paragraph | Code | Quote | Items | Table | Rule

_MONTHS = "Januar Februar März April Mai Juni Juli August September Oktober November Dezember".split()

# Auch die Zeichen, die die Schreibrichtung umkehren: Damit laesst sich ein anderer Text vortaeuschen.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069\ud800-\udfff\ufeff\ufffe\uffff]")
_PAIR = re.compile(r"(?<!\w)\"(?=\S)([^\"]*)(?<=\S)\"")  # Aber nicht das Zollzeichen in „24" Monitor“
# Code bleibt, wie er ist. Ein Kommentar, der eine ganze Zeile fuellt, nimmt sie mit.
_COMMENT = re.compile(
    r"^[ \t>]*(?P<fence>`{3,}|~{3,})(?s:.*?)(?:^[ \t>]*(?P=fence)[ \t]*$|\Z)|(?<!`)(?P<tick>`++)[^`\n]+(?P=tick)(?!`)"
    r"|^[ \t]*<!--(?s:(?!<!--).)*?-->[ \t]*\n|<!--(?s:(?!<!--).)*?-->",
    re.MULTILINE,
)
# „24. Dezember“ am Anfang einer Zeile ist kein 24. Punkt einer Liste. Er bekaeme sonst eine andere Nummer.
_DAY_FIRST = re.compile(
    r"^((?:[ \t>]|(?:[-+*]|\d{1,3}[.)]|\[[ xX]\])[ \t])*\d{1,2}\.)[ \t]+"
    rf"(?=(?:{'|'.join(_MONTHS)}|(?:Jan|Feb|Mär|Mrz|Apr|Jun|Jul|Aug|Sept?|Okt|Nov|Dez)\.)(?!\w))",
    re.MULTILINE,
)
_DEPTH = 16  # So tief wird verschachtelt, eine Liste zaehlt doppelt. Was tiefer liegt, bleibt als Text erhalten.
_CELLS = 100_000


def _clean(title: str, source: str) -> str:
    """Ohne Steuerzeichen, Kommentare, umschliessenden Codeblock und den Titel in der ersten Zeile."""
    source = _CONTROL.sub("", re.sub(r"\r\n?|[\x85\u2028\u2029]", "\n", source)).strip("\n").rstrip()
    first, _, rest = source.partition("\n")
    if fence := re.fullmatch(r"\s*(`{3,}|~{3,})\s*(?:markdown|md)\s*", first, re.IGNORECASE):
        lines = rest.split("\n")
        ends = [number for number, line in enumerate(lines) if line.strip() == fence[1]]
        # Nach dem Ende kann noch ein Satz folgen. Dann bleibt eine ungerade Zahl von Zaeunen.
        if ends and (ends[-1] == len(lines) - 1 or sum(line.lstrip().startswith(fence[1]) for line in lines) % 2):
            del lines[ends[-1]]
        source = "\n".join(lines).strip("\n").rstrip()
    if "<!--" in source:
        source = _COMMENT.sub(lambda match: match.group() if match["fence"] or match["tick"] else "", source).strip("\n")
    first, _, rest = source.partition("\n")
    second, _, below = rest.partition("\n")
    if re.fullmatch(r"(?:=+|-+)\s*", second):  # Unterstrichene Ueberschrift
        first, rest = f"# {first}", below
    if re.match(r" {0,3}(?:#{1,6}\s|\*\*.*\*\*\s*$)", first) and _bare(first) == _bare(title):
        source = rest.strip("\n")
    return _DAY_FIRST.sub("\\1\u00a0", source)


def _bare(text: str) -> str:
    """Fuer den Vergleich mit dem Titel: ohne Satzzeichen und Auszeichnung."""
    return re.sub(r"[\W_]+", "", text).casefold() or text.strip(" #")


def _parse(source: str, quotes: bool = False) -> list[Block]:
    """quotes: gerade Anfuehrungszeichen werden zu deutschen."""
    from markdown_it import MarkdownIt

    quotes = quotes and source.count('"') + source.count("'") < 20_000  # Mehr ist kein Text, und die Suche nach Paaren dauerte Minuten.
    if quotes:  # Vorn „ und hinten ein gerades Zeichen: ein haeufiger Fehler der Sprachmodelle
        source = re.sub(r"„([^„“”\"\n]{1,300})\"", r"„\1“", source)
    options = {"html": False, "tasklists": True, "maxNesting": 100, "typographer": quotes, "quotes": "„“‚‘"}
    markdown = MarkdownIt("commonmark", options).enable(["table", "strikethrough", "smartquotes"])
    markdown.block.ruler.at("table", _table_rule, {"alt": ["paragraph", "reference"]})
    markdown.block.ruler.at("lheading", _underline_rule)
    stack: list[list[Any]] = [[]]
    for token in markdown.parse(source):
        kind, _, end = token.type.rpartition("_")
        if end == "open" and kind in _CONTAINERS:
            same = stack[-1] is stack[-2] if kind == "list_item" and len(stack) > 1 else len(stack) > _DEPTH
            stack.append(stack[-1] if same else [token])
        elif end == "close" and kind in _CONTAINERS:
            inner = stack.pop()
            if inner is not stack[-1]:
                stack[-1].append(_block(kind, inner[0], inner[1:]))
        elif token.type == "inline":
            stack[-1].append(Paragraph(_spans(token.children or [])))
        elif token.type == "heading_close":
            top = len(stack) == 1  # In einer Liste oder einem Zitat gliedert sie nichts und wird ein fetter Absatz.
            spans = [replace(span, bold=not top) for span in stack[-1].pop().spans]
            stack[-1].append(Heading(min(int(token.tag[1]), 4), spans) if top else Paragraph(spans))
        elif token.type in ("fence", "code_block"):
            stack[-1].append(Code(token.content.rstrip("\n").expandtabs(4)))
        elif token.type == "hr":
            stack[-1].append(Rule())
    return stack[0]


_CONTAINERS = {"blockquote", "bullet_list", "ordered_list", "list_item", "table"}


def _block(kind: str, token: Token, inner: list[Any]) -> Block | Item:
    match kind:
        case "blockquote":
            return Quote(inner)
        case "list_item":
            return Item(inner, token.meta.get("checked"))
        case "table":
            columns = len(token.meta["align"])
            cells = [Cell(paragraph.spans, total=total) for paragraph, total in zip(inner, token.meta["totals"])]
            rows = [cells[start : start + columns] for start in range(0, len(cells), columns)]
            table = Table(token.meta["align"], rows, token.meta["lines"])
            _read_values(table)
            return table
        case _:
            return Items(inner, int(token.attrs.get("start", 1)) if kind == "ordered_list" else None)


def _cells(line: str) -> list[str]:
    """Ein Strich trennt, ausser mit einem Schraegstrich davor."""
    cells = re.split(r"(?<!\\)\|", line.strip().removeprefix("|"))
    if len(cells) > 1 and not cells[-1].strip():
        cells.pop()
    return [cell.replace(r"\|", "|").strip() for cell in cells]


def _table_rule(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """Ersetzt die Regel von markdown-it: Die laengste Zeile bestimmt die Spalten.

    Dort fehlen sonst Zellen, und passt der Kopf nicht zur Trennlinie, fehlt die ganze Tabelle. Beginnt sie ohne Leerzeile
    unter einem Listenpunkt, beendet sie die Liste. Eine weitere Trennlinie, oft vor der Summe, ist keine Zeile.
    """
    if start + 1 >= end or state.is_code_block(start) or state.is_code_block(start + 1):
        return False
    if state.sCount[start + 1] < state.blkIndent and not silent:
        return False

    def line(number: int) -> str:
        return state.src[state.bMarks[number] + state.tShift[number] : state.eMarks[number]]

    marks = line(start + 1)
    if "|" not in marks or "|" not in line(start) or not re.fullmatch(r"[\s|:-]+", marks) or _ITEM.match(line(start)):
        return False
    align = _cells(marks)
    if not all(re.fullmatch(r":?-+:?", mark) for mark in align):
        return False
    if silent:
        return True
    rows, lines = [_cells(line(start))], [start]
    last = start + 1
    enders = state.md.block.ruler.getRules("blockquote")
    for number in range(start + 2, end):
        if "|" not in line(number) or state.sCount[number] < state.blkIndent or state.is_code_block(number):
            break
        if any(rule(state, number, end, True) for rule in enders):
            break
        last = number
        if not re.fullmatch(r"[\s|:]*(?:-{2,}[\s|:]*)+", line(number)):
            rows.append(_cells(line(number)))
            lines.append(number)
    columns = max(map(len, [align, *rows]))
    rows = rows[: max(1, _CELLS // columns)]
    align += [""] * (columns - len(align))
    token = state.push("table_open", "table", 1)
    token.meta = {"align": [_ALIGN[mark.startswith(":"), mark.endswith(":")] for mark in align], "lines": lines, "totals": []}
    totals = token.meta["totals"]
    for row in rows:
        for text in row + [""] * (columns - len(row)):
            token = state.push("inline", "", 0)
            token.content, token.children = text, []
            totals.append(_SUM.fullmatch(text) is not None)
    state.push("table_close", "table", -1)
    state.line = last + 1
    return True


def _underline_rule(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """„---“ direkt unter einem Absatz meinen Sprachmodelle als Linie, erst mehr Striche machen ihn zur Ueberschrift."""
    from markdown_it.rules_block import lheading

    before, line = len(state.tokens), state.line
    if not lheading(state, start, end, silent):
        return False
    under = state.line - 1
    if state.src[state.bMarks[under] : state.eMarks[under]].strip() != "---":
        return True
    del state.tokens[before:]
    state.line = line
    return False


_ITEM = re.compile(r"(?:[-+*]|\d{1,9}[.)])[ \t]")
_ALIGN = {(False, False): "", (True, False): "left", (False, True): "right", (True, True): "center"}

# Nur solche Ziele sind anklickbar. Andere oeffneten Dateien oder Programme, und eine kaputte Adresse macht eine Word-Datei unlesbar.
_TARGET = re.compile(r"(?:https?://[\w.-]+(?::\d{1,5})?(?:[/?#]\S*)?|mailto:[^\s@]+@[\w.-]+(?:\?\S*)?|tel:[\d+()./-]+)", re.IGNORECASE)
_ADDRESS = re.compile(r"(?:https?://|\bwww\.)[^\s<>\"„“”]+|(?<![\w.+-])[\w.+-]++@[\w-]+(?:\.[\w-]+)+")
_WRAPPED = range(60, 101)  # So lang sind Zeilen, die nur umgebrochen sind. Jeder andere Umbruch ist gewollt.


def _spans(tokens: list[Token]) -> list[Span]:
    spans: list[Span] = []
    style = Span("")
    depth = dict.fromkeys(("strong", "em", "s"), 0)
    width = 0

    def add(text: str, **changes: Any) -> None:
        nonlocal width
        if text != "\n":  # „&#12;“ und dergleichen
            text = _CONTROL.sub("", text.replace("\t", " ").replace("\n", " "))
        width += len(text)
        span = replace(style, text=text, **changes)
        if spans and text != "\n" and replace(spans[-1], text="") == replace(span, text="") and spans[-1].text != "\n":
            spans[-1].text += text
        elif text:
            spans.append(span)

    for token in tokens:
        kind = token.type.rpartition("_")[0]
        if kind in depth:
            depth[kind] += token.nesting
            style = replace(style, bold=depth["strong"] > 0, italic=depth["em"] > 0, strike=depth["s"] > 0)
        elif kind == "link":
            style = replace(style, link=_target(str(token.attrs.get("href", ""))))
        elif token.type == "code_inline":
            add(token.content, code=True)
        elif token.type == "image":
            add("".join(child.content for child in token.children or []))
        elif token.type == "hardbreak" or (token.type == "softbreak" and width not in _WRAPPED):
            add("\n")
            width = 0
        elif token.type == "softbreak":
            add(" ")
            width = 0
        else:
            add(token.content)
    return [part for span in spans for part in _link(span)]


def _target(address: str) -> str:
    return address if len(address) <= 2000 and _TARGET.fullmatch(address) else ""


def _link(span: Span) -> Iterator[Span]:
    """Macht Adressen im Text anklickbar."""
    if span.link or span.code or not ("@" in span.text or "://" in span.text or "www." in span.text):
        yield span
        return
    from markdown_it.common.normalize_url import normalizeLink

    done = 0
    for match in _ADDRESS.finditer(span.text):
        address = match.group().rstrip(".,;:!?'*…")
        if address.endswith(")") and "(" not in address:
            address = address[:-1]
        if match.start() > done:
            yield replace(span, text=span.text[done : match.start()])
        prefix = "" if "://" in address else "https://" if address.startswith("www.") else "mailto:"
        yield replace(span, text=address, link=_target(normalizeLink(prefix + address)))
        done = match.start() + len(address)
    if done < len(span.text):
        yield replace(span, text=span.text[done:])


def _plain(spans: list[Span], links: bool = False) -> str:
    """Nur der Text. Durchgestrichenes bleibt erkennbar, sonst laese es sich wie gueltig."""
    parts = []
    for link, group in groupby(spans, key=lambda span: span.link):
        texts = [(strike, "".join(span.text for span in part)) for strike, part in groupby(group, key=lambda span: span.strike and span.text != "\n")]
        text = "".join(f"~~{part}~~" if strike else part for strike, part in texts)
        target = link.removeprefix("mailto:").removeprefix("tel:")
        parts.append(f"{text} ({target})" if links and link and text not in (target, target.removeprefix("https://")) else text)
    return "".join(parts)


def _tables(blocks: list[Block], heading: str = "") -> Iterator[tuple[str, Table]]:
    """Alle Tabellen mit der Ueberschrift darueber."""
    for block in blocks:
        match block:
            case Heading():
                heading = _plain(block.spans)
            case Table():
                yield heading, block
            case Quote():
                yield from _tables(block.blocks, heading)
            case Items():
                for item in block.items:
                    yield from _tables(item.blocks, heading)


# --- Zahlen und Summen ---

_GERMAN = str.maketrans(",.", ".,")
_UNITS = {
    **dict.fromkeys(("€", "EUR", "Euro"), "€"),
    **dict.fromkeys(("$", "USD", "US-Dollar", "Dollar"), "$"),
    **dict.fromkeys(("£", "GBP", "Pfund"), "£"),
    **dict.fromkeys(("CHF", "Franken"), "CHF"),
    **dict.fromkeys(("%", "Prozent"), "%"),
}
_SPACE = "[ \u00a0\u202f]"
_NUMBER = re.compile(
    rf"(?P<sign>[-+\u2212\u2013]?)(?P<before>(?:€|EUR|\$|£|CHF){_SPACE}?)?(?P<digits>\d(?:[\d., \u00a0\u202f]*\d)?)(?:,[-–—])?"
    rf"(?P<after>{_SPACE}?(?:{'|'.join(map(re.escape, _UNITS))}))?"
)
_WHOLE = re.compile(r"(?:0|[1-9]\d*|[1-9]\d{0,2}(?:\.\d{3})+)(?:,\d+)?")
# Nur mit einer Einheit eindeutig, der Punkt auch in einer Spalte mit Summe: „1.2“ kann sonst eine Version sein und „12 345“ eine Rufnummer.
_WHOLE_WITH_UNIT = re.compile(rf"[1-9]\d{{0,2}}(?:{_SPACE}\d{{3}})+(?:,\d+)?")
_ENGLISH = re.compile(r"(?:0|[1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)\.\d{1,2}")
_DATE = re.compile(r"(?P<day>\d{1,2})\.(?P<month>\d{1,2})\.(?P<year>\d{4})|(?P<iso>\d{4}-\d{2}-\d{2})")
_SUM = re.compile(r"(?P<open>[\s*_`]*)=SUMME(?P<close>[\s*_`]*)", re.IGNORECASE)


def _value(text: str, summed: bool = False) -> Number | date | None:
    """Was eine Zelle bedeutet, wenn es eindeutig ist. Rufnummern, „007“, „3-4“, „2,50 m“ und Versionen bleiben Text.

    summed: Die Spalte wird zusammengezaehlt, also ist auch „12.50“ eine Zahl. Sonst fehlte sie stillschweigend in der Summe.
    """
    if len(text) > 40:
        return None
    if match := _DATE.fullmatch(text):
        try:
            day = date.fromisoformat(match["iso"]) if match["iso"] else date(int(match["year"]), int(match["month"]), int(match["day"]))
        except ValueError:
            return None
        return day if day.year >= 1900 else None  # Aeltere kennt Excel nicht.
    match = _NUMBER.fullmatch(text)
    if not match or (match["before"] and match["after"]):
        return None
    digits, unit = match["digits"], match["before"] or match["after"]
    if (unit or summed) and _ENGLISH.fullmatch(digits):
        digits = digits.translate(_GERMAN)
    elif not _WHOLE.fullmatch(digits) and not (unit and _WHOLE_WITH_UNIT.fullmatch(digits)):
        return None
    whole, _, part = digits.partition(",")
    bare = re.sub(r"\D", "", whole)
    if len(bare + part) > 15 or (match["sign"] == "+" and not unit and len(bare) > 6):  # Kontonummer, Rufnummer
        return None
    amount = Decimal(f"{bare}.{part or 0}")
    return Number(
        amount if match["sign"] in ("", "+") else -amount, len(part), len(whole) > len(bare), match["before"] or "", match["after"] or ""
    )


def _read_values(table: Table) -> None:
    """Erkennt Zahlen, rechnet jedes =SUMME aus und stellt reine Zahlenspalten nach rechts."""
    for column, align in enumerate(table.align):
        cells = [row[column] for row in table.rows]
        summed = any(cell.total for cell in cells[1:])
        start = 1
        for number, cell in enumerate(cells[1:], 1):
            if cell.total:
                _add_up(cell, cells[start:number], start, column == 0)
                start = number + 1
            else:
                cell.value = _value(cell.text, summed)
        filled = [cell for cell in cells[1:] if cell.text not in ("", "-", "–", "—")]
        if not align and filled and all(isinstance(cell.value, Number) for cell in filled):
            table.align[column] = "right"


def _add_up(cell: Cell, above: list[Cell], start: int, first: bool) -> None:
    """Zaehlt zusammen und schreibt es wie die Zellen darueber. Verschiedene Einheiten ergeben keine Summe, die Zelle bleibt leer."""
    numbers = [other.value for other in above if isinstance(other.value, Number)]
    units = {number.unit for number in numbers}
    text = "Summe" if first and not numbers and any(other.text for other in above) else ""  # Gemeint war die Beschriftung der Zeile.
    if numbers and len(units - {""}) <= 1 and units != {"", "%"}:
        model = next((number for number in numbers if number.unit), numbers[0])
        grouped = not any(abs(number.amount) >= 1000 and not number.grouped for number in numbers)
        cell.value = Number(
            sum((number.amount for number in numbers), Decimal()), max(number.decimals for number in numbers), grouped, model.before, model.after
        )
        text = str(cell.value)
        for dated, group in groupby(enumerate(above, start), key=lambda pair: isinstance(pair[1].value, date)):
            rows = [row for row, _ in group]
            if not dated:  # Excel zaehlte ein Datum sonst als Zahl mit.
                cell.adds.append((rows[0], rows[-1]))
    cell.spans = [replace(cell.spans[0], text=text, code=False)]


# --- Gestaltung, die Word und PDF teilen ---

_INK, _MUTED, _ACCENT, _SOFT, _LINE, _TINT = "1D272B", "56646A", "1F5F8B", "95B4C9", "D3DADD", "F2F5F6"
_FONT, _HEAVY, _MONO = "Segoe UI", "Segoe UI Semibold", "Consolas"
_PAGE = 21.0, 29.7  # cm
_MARGIN = 2.5, 2.4  # cm, seitlich und oben wie unten
_COLUMNS = 10  # Breitere Tabellen erscheinen in mehreren Teilen untereinander.
_SIZES = (9.5, 6.5), (8.5, 5.5), (7.5, 4)  # Tabellen: Schriftgrad und Abstand vom Text zum Rand der Spalte in Punkt
_WIDTHS = (  # Zeichenbreiten der Segoe UI in Geviert, grob, fuer die halbfette Schrift
    dict.fromkeys("ABCEFKLPRSTVXYZÄ", 0.61)
    | dict.fromkeys("DGHNOQUÖÜ", 0.75)
    | dict.fromkeys("ijlI.,:;|'! \u00a0", 0.27)
    | dict.fromkeys("frtJ-/\"„“szcx_()", 0.4)
    | dict.fromkeys("mwMW%&=+@—…", 0.86)
)


def _written(day: date) -> str:
    return f"{day.day}. {_MONTHS[day.month - 1]} {day.year}"


def _em(text: str) -> float:
    """Geschaetzte Breite des Textes in Geviert."""
    return sum(_WIDTHS.get(char, 0.55 if char < "\u2e80" else 1.3) for char in text)


def _title_size(title: str) -> float:
    """Ein langer Titel wird kleiner gesetzt, damit er nicht die halbe Seite fuellt."""
    return 24 if _em(title) < 30 and max(map(_em, title.split()), default=0) < 17 else 19


class Need(NamedTuple):
    """Was eine Spalte an Platz braucht, in Geviert."""

    least: float  # Zahlen und Woerter bis zu dieser Breite werden nicht zerrissen.
    word: float  # Laengstes Wort
    text: float  # Laengster Text


class Layout(NamedTuple):
    size: float
    inset: float
    room: list[float]  # Platz je Spalte in Geviert
    tight: list[bool]  # Spalten, in die das laengste Wort nicht passt. Nur dort wird getrennt.
    lines: list[int]  # Geschaetzte Textzeilen je Tabellenzeile

    @property
    def shares(self) -> list[float]:
        return [room / sum(self.room) for room in self.room]

    @property
    def together(self) -> bool:
        """Kleine Tabellen werden nicht auf zwei Seiten verteilt."""
        return sum(self.lines) <= 16


def _needs(table: Table) -> list[Need]:
    needs = []
    for cells in zip(*table.rows):
        number = max((_em(cell.text) for cell in cells if cell.value), default=0)
        word = max(_em(piece) for cell in cells for piece in (re.split(r"[\s/-]+", cell.text) if len(cell.text) > 8 else [cell.text]))
        text = min(max(_em(cell.text) for cell in cells), 400)
        needs.append(Need(*(width * 1.04 for width in (max(number, min(word, 7)), word, text))))  # Mit etwas Zuschlag, die Breiten sind geschaetzt
    return needs


def _space(step: int) -> tuple[float, float]:
    """Satzbreite und Raender einer Spalte in Geviert. In einer Liste ist etwas weniger Platz."""
    size, inset = _SIZES[step]
    return (_PAGE[0] - 2 * _MARGIN[0] - 0.7) / 2.54 * 72 / size, 2 * inset / size + 0.3


def _step(needs: list[Need]) -> int:
    """Die groesste Schrift, in der nichts zerrissen wird. Passt es in keiner, ist es eine Stufe zu viel."""
    for step in range((len(needs) > 6) + (len(needs) > 8), len(_SIZES)):
        total, padding = _space(step)
        if sum(need.least + padding for need in needs) <= total:
            return step
    return len(_SIZES)


def _layout(table: Table, needs: list[Need], step: int) -> Layout:
    """Verteilt die Satzbreite: Kurze Spalten bekommen, was sie brauchen, lange teilen sich den Rest."""
    total, padding = _space(step)
    for widest in range(120, -1, -1):
        room = [padding + max(need.least, min(need.word, widest, 16), min(need.text, widest * (need.text / 30) ** 0.5)) for need in needs]
        if sum(room) <= total:
            break
    room = [width * total / sum(room) for width in room]
    lines = [max(int(_em(cell.text) / max(width - padding, 1)) + 1 for cell, width in zip(row, room)) for row in table.rows]
    return Layout(*_SIZES[step], room, [need.word + padding > width for need, width in zip(needs, room)], lines)


def _pages(table: Table) -> list[tuple[Table, Layout]]:
    """Teilt eine Tabelle, die nicht auf die Seite passt, in gleich breite Teile. Jeder beginnt mit der ersten Spalte.

    Mehr als 63 Spalten oeffnet Word gar nicht.
    """
    needs = _needs(table)
    others = len(needs) - 1
    parts, step = [[0]], 0
    for most in range(min(others, _COLUMNS - 1), 0, -1):
        each = ceil(others / ceil(others / most))
        parts = [[0, *range(start, min(start + each, others + 1))] for start in range(1, others + 1, each)]
        step = max(_step([needs[column] for column in part]) for part in parts)
        if step < len(_SIZES):
            break
    pages = []
    for part in parts:
        page = Table([table.align[column] for column in part], [[row[column] for column in part] for row in table.rows], table.lines)
        pages.append((page, _layout(page, [needs[column] for column in part], min(step, len(_SIZES) - 1))))
    return pages


def _fixed(cell: Cell) -> list[Span]:
    """Zahlen werden nicht umgebrochen."""
    return [replace(span, text=span.text.replace(" ", "\u00a0")) for span in cell.spans] if cell.value else cell.spans


def _leads(spans: list[Span]) -> bool:
    """Ein Absatz wie „Die Kosten im Einzelnen:“ bleibt bei dem, was folgt."""
    return bool(spans) and spans[-1].text.rstrip().endswith(":")


# --- PDF ---

_TYPST = r"""
#let paper = json(bytes(sys.inputs.paper))
#let (ink, muted, accent, soft, faint, tint) = paper.colors.map(rgb)

#set document(title: paper.title, date: datetime(year: paper.day.at(0), month: paper.day.at(1), day: paper.day.at(2)))
#set page(
  paper: "a4",
  margin: (x: paper.margin.at(0) * 1cm, y: paper.margin.at(1) * 1cm),
  footer: context {
    let pages = counter(page).final().first()
    if pages > 1 {
      align(center, text(size: 8.5pt, fill: muted)[Seite #counter(page).get().first() von #pages])
    }
  },
)
#set text(font: (paper.font, "Segoe UI Emoji", "Segoe UI Symbol", "Arial"), size: 10.5pt, fill: ink, lang: "de", region: "DE", hyphenate: true)
#set text(costs: (hyphenation: 400%))
#set par(leading: 0.76em, spacing: 1.3em, linebreaks: "optimized")
#set heading(numbering: none)
#show heading: set text(hyphenate: false, weight: 600)
#show heading.where(level: 1): set text(size: 17pt, fill: accent)
#show heading.where(level: 1): set block(above: 27pt, below: 13pt)
#show heading.where(level: 2): set text(size: 13.5pt, fill: accent)
#show heading.where(level: 2): set block(above: 25pt, below: 12pt)
#show heading.where(level: 3): set text(size: 11.5pt)
#show heading.where(level: 3): set block(above: 20pt, below: 10.5pt)
#show heading.where(level: 4): set text(size: 10.5pt, fill: muted)
#show heading.where(level: 4): set block(above: 17pt, below: 9.5pt)
#show title: set text(size: paper.size * 1pt, weight: 600, hyphenate: false)
#show title: set par(leading: 0.55em)
#show title: set block(above: 0pt, below: 14pt)
#show link: it => underline(offset: 2pt, stroke: 0.5pt + soft, text(fill: accent, it))
#show raw: set text(font: ("Consolas", "DejaVu Sans Mono", "Segoe UI Emoji", "Segoe UI Symbol"), hyphenate: false)
#show raw.where(block: false): set text(size: 1.14em)
#show raw.where(block: true): set text(size: 1.12em)
#set raw(theme: none)

#let span(it) = {
  if it.text == "\n" { return linebreak() }
  let body = if it.code { highlight(fill: tint, extent: 1.5pt, radius: 2pt, raw(it.text)) } else { text(it.text) }
  if it.bold { body = strong(body) }
  if it.italic { body = emph(body) }
  if it.strike { body = strike(body) }
  if it.link != "" { body = link(it.link, body) }
  body
}
#let spans(list) = list.map(span).join()

#let sides = ("": left, left: left, right: right, center: center)
#let grid-table(part) = {
  set text(size: part.size * 1pt)
  set par(leading: 0.62em)
  let cells(row, heavy: false) = row.cells.zip(part.align, part.tight).map(((cell, side, tight)) => table.cell(
    align: sides.at(side),
    breakable: row.breakable,
    stroke: if row.total { (top: 0.8pt + ink) } else { (:) },
    {
      set text(hyphenate: tight)
      set text(weight: 600) if heavy
      set strong(delta: 0) if heavy
      spans(cell)
    },
  ))
  let (head, ..rows) = part.rows
  block(breakable: not part.together, width: 100%, above: 1.45em, below: 1.9em, table(
    columns: part.shares.map(share => share * 1fr),
    inset: (x: part.inset * 1pt, y: 6pt),
    stroke: (_, y) => (bottom: if y == 0 { 0.9pt + accent } else { 0.5pt + faint }),
    fill: (_, y) => if y == 0 { tint },
    table.header(..cells(head, heavy: true)),
    ..rows.map(row => cells(row, heavy: row.total)).flatten(),
  ))
}

#let mark(checked, number) = {
  if checked != none {
    text(font: "Segoe UI Symbol", fill: if checked { accent } else { muted }, if checked { "\u{2611}" } else { "\u{2610}" })
  } else {
    text(fill: accent, if number == none { "\u{2022}" } else { str(number) + "." })
  }
}

// Zu lange Zeichenketten bricht Typst nicht um. Wie viel passt, haengt davon ab, wie tief der Code in einer Liste steht.
#let code(body) = if body.contains(regex("\\S{40}")) {
  layout(size => {
    let most = calc.max(calc.floor(size.width / measure(raw("0", block: true)).width), 1)
    let cut(it) = it.text.clusters().chunks(most).map(part => part.join()).join("\u{200B}")
    raw(body.replace(regex("\\S{" + str(most + 1) + ",}"), cut), block: true)
  })
} else { raw(body, block: true) }

#let blocks(list, nested: false) = {
  for it in list {
    if it.kind == "Heading" {
      heading(level: it.level, spans(it.spans))
    } else if it.kind == "Paragraph" {
      set par(linebreaks: "simple") if it.huge
      if it.leads { block(sticky: true, spans(it.spans)) } else { par(spans(it.spans)) }
    } else if it.kind == "Code" {
      block(width: 100%, fill: tint, inset: (x: 10pt, y: 9pt), radius: 3pt, above: 1.4em, below: 1.6em, code(it.text))
    } else if it.kind == "Quote" {
      block(inset: (left: 13pt, y: 2pt), stroke: (left: 2.2pt + soft), above: 1.5em, below: 1.6em, {
        set text(fill: muted)
        blocks(it.blocks)
      })
    } else if it.kind == "Items" {
      let wide = if it.start != none and it.start + it.items.len() > 100 { 27pt } else { 17pt }
      let marks = it.items.enumerate(start: if it.start == none { 0 } else { it.start }).map(((number, item)) => mark(
        item.checked,
        if it.start != none { number },
      ))
      set par(spacing: 0.95em)
      block(below: if nested { 0.95em } else { 1.5em }, enum(
        body-indent: 0pt,
        spacing: 0.95em,
        number-align: start + top,
        numbering: number => box(width: wide, marks.at(number - 1)),
        ..it.items.map(item => blocks(item.blocks, nested: true)),
      ))
    } else if it.kind == "Table" {
      for part in it.parts { grid-table(part) }
    } else {
      block(above: 2em, below: 2em, line(length: 100%, stroke: 0.6pt + faint))
    }
  }
}

#title(paper.shown)
#block(below: 10pt, text(size: 10pt, fill: muted, paper.date))
#block(below: 22pt, line(length: 100%, stroke: 0.6pt + faint))
#blocks(paper.blocks)
"""


@cache
def _fonts() -> typst.Fonts:
    """Die Suche nach den Schriften dauert fast eine Sekunde."""
    import typst

    return typst.Fonts()


def _typst_inputs(title: str, blocks: list[Block], day: date) -> dict[str, str]:
    paper = {
        "title": title,
        "shown": _breakable(title, 33),
        "size": _title_size(title),
        "day": [day.year, day.month, day.day],
        "date": _written(day),
        "colors": [_INK, _MUTED, _ACCENT, _SOFT, _LINE, _TINT],
        "font": _FONT,
        "margin": _MARGIN,
        "blocks": blocks,
    }
    return {"paper": json.dumps(paper, default=_typst_data)}


def _typst_data(item: Any) -> dict[str, Any]:
    match item:
        case Span():
            return {**vars(item), "text": _breakable(item.text, 60)}
        case Heading():
            return {"kind": "Heading", "level": item.level, "spans": [replace(span, text=_breakable(span.text, 40)) for span in item.spans]}
        case Paragraph():
            huge = sum(len(span.text) for span in item.spans) > 10_000  # Der schoene Umbruch dauerte dafuer Sekunden.
            return {"kind": "Paragraph", "spans": item.spans, "leads": _leads(item.spans), "huge": huge}
        case Table():
            return {"kind": "Table", "parts": [_typst_table(part, layout) for part, layout in _pages(item)]}
        case _:
            return {"kind": type(item).__name__, **vars(item)}


def _typst_table(table: Table, layout: Layout) -> dict[str, Any]:
    rows = [
        {
            "cells": [
                _fixed(cell) if cell.value else [replace(span, text=_breakable(span.text, max(int(room * 1.4), 4))) for span in cell.spans]
                for cell, room in zip(row, layout.room)
            ],
            "total": any(cell.total and cell.value for cell in row),
            "breakable": lines > 12,
        }
        for row, lines in zip(table.rows, layout.lines)
    ]
    return {**layout._asdict(), "shares": layout.shares, "together": layout.together, "align": table.align, "rows": rows}


def _breakable(text: str, limit: int) -> str:
    """Typst trennt nur Woerter und Webadressen. Lange Kennungen liefen sonst ueber den Rand."""

    def cut(match: re.Match[str]) -> str:
        if match.group().startswith(("https://", "http://")):
            return match.group()
        parts = re.sub(r"(?<=[^\w\s\u00ad\u200b]|_)(?=\w)", "\u200b", match.group())
        parts = re.sub(r"[^\W\d_]{40,}", lambda word: "\u00ad".join(textwrap.wrap(word.group(), 4)), parts)
        return re.sub(rf"\w{{{limit},}}", split, parts)

    def split(run: re.Match[str]) -> str:  # Kuerzere Woerter ohne Ziffern trennt Typst selbst.
        return "\u200b".join(textwrap.wrap(run.group(), 4)) if re.search(r"\d", run.group()) else run.group()

    return re.sub(rf"\S{{{limit},}}", cut, text)


def _pdf(title: str, blocks: list[Block], day: date) -> bytes:
    import typst

    return typst.compile(_TYPST.encode(), font_paths=_fonts(), format="pdf", sys_inputs=_typst_inputs(title, blocks, day))


# --- Word ---

_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
_STEP = 340  # Einzug je Listenebene in Zwanzigstelpunkt
_BAR_INDENT = 260  # Einzug eines Zitats
_TEXT = round((_PAGE[0] - 2 * _MARGIN[0]) / 2.54 * 1440)  # Satzbreite
_BULLETS, _NUMBERS, _OPEN, _DONE = range(1, 5)  # Arten von Listen, danach folgt eine eigene Nummer je nummerierter Liste.
_BAR = f'<w:pBdr><w:left w:val="single" w:sz="18" w:space="10" w:color="{_SOFT}"/></w:pBdr>'


def _style(name: str, paragraph: str = "", run: str = "", kind: str = "paragraph", following: str = "", rest: str = "") -> str:
    """Eine Formatvorlage. Kleingeschriebene und englische Namen kennt Word von Haus aus und zeigt sie uebersetzt an."""
    own = ' w:customStyle="1"' if name in _OWN_STYLES else ' w:default="1"' if name in ("Normal", "Normal Table") else ""
    based = "" if own.startswith(" w:default") or kind == "character" else f'<w:basedOn w:val="{"NormalTable" if kind == "table" else "Normal"}"/>'
    after = f'<w:next w:val="{following}"/>' if following else ""
    return (
        f'<w:style w:type="{kind}"{own} w:styleId="{_style_id(name)}"><w:name w:val="{name}"/>{based}{after}<w:qFormat/>'
        f"{f'<w:pPr>{paragraph}</w:pPr>' if paragraph else ''}{f'<w:rPr>{run}</w:rPr>' if run else ''}{rest}</w:style>"
    )


_OWN_STYLES = {"Codeblock", "Code im Text", "Tabellenkopf", "Tabellentext", "Schlichte Tabelle", "Trennlinie", "Abstand nach Tabelle"}


def _style_id(name: str) -> str:
    return name.title().replace(" ", "")


def _look(size: float = 0, color: str = "", font: str = "") -> str:
    """Schrift, Farbe und Groesse in der Reihenfolge, die das Format verlangt."""
    fonts = f'<w:rFonts w:ascii="{font}" w:hAnsi="{font}" w:eastAsia="{font}" w:cs="{font}"/>' if font else ""
    points = f'<w:sz w:val="{round(size * 2)}"/><w:szCs w:val="{round(size * 2)}"/>' if size else ""
    return fonts + (f'<w:color w:val="{color}"/>' if color else "") + points


def _spacing(before: float, after: float, line: int = 0) -> str:
    height = f' w:line="{line}" w:lineRule="auto"' if line else ""
    return f'<w:spacing w:before="{round(before * 20)}" w:after="{round(after * 20)}"{height}/>'


def _word_styles(title: str) -> str:
    def heading(level: int, size: float, color: str, before: float, after: float) -> str:
        paragraph = f'<w:keepNext/><w:keepLines/><w:suppressAutoHyphens/>{_spacing(before, after)}<w:outlineLvl w:val="{level - 1}"/>'
        return _style(f"heading {level}", paragraph, _look(size, color, _HEAVY), following="Normal")

    def line(side: str, color: str, size: int, space: int = 0) -> str:
        return f'<w:{side} w:val="single" w:sz="{size}" w:space="{space}" w:color="{color}"/>'

    code_edges = "".join(line(side, _TINT, 4, 7) for side in ("top", "left", "bottom", "right"))
    table = (
        f'<w:tblPr><w:tblBorders>{line("top", _TINT, 4)}{line("bottom", _LINE, 4)}{line("insideH", _LINE, 4)}</w:tblBorders>'
        "</w:tblPr>"
        f'<w:tblStylePr w:type="firstRow"><w:tcPr><w:tcBorders>{line("bottom", _ACCENT, 8)}</w:tcBorders>'
        f'<w:shd w:val="clear" w:color="auto" w:fill="{_TINT}"/></w:tcPr></w:tblStylePr>'
    )
    empty = '<w:tblPr><w:tblInd w:w="0" w:type="dxa"/><w:tblCellMar><w:left w:w="108" w:type="dxa"/><w:right w:w="108" w:type="dxa"/></w:tblCellMar></w:tblPr>'
    lists = []
    for level in range(5):
        name = f" {level + 1}" if level else ""
        for kind, number in (("List Bullet", _BULLETS), ("List Number", _NUMBERS)):
            marks = f'<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="{number}"/></w:numPr>'
            lists.append(_style(kind + name, marks + _spacing(0, 3)))
        lists.append(_style("List Continue" + name, f'{_spacing(0, 3)}<w:ind w:left="{(level + 1) * _STEP}"/>'))
    return (
        f'<w:docDefaults><w:rPrDefault><w:rPr>{_look(10.5, "", _FONT)}<w:lang w:val="de-DE" w:eastAsia="en-US" w:bidi="ar-SA"/></w:rPr>'
        f"</w:rPrDefault><w:pPrDefault><w:pPr>{_spacing(0, 6, 259)}</w:pPr></w:pPrDefault></w:docDefaults>"
        + _style("Normal", "", _look(color=_INK))
        + _style("Normal Table", kind="table", rest=empty)
        + _style("Title", f"<w:keepNext/><w:suppressAutoHyphens/>{_spacing(0, 2, 240)}", _look(_title_size(title), _INK, _HEAVY), following="Subtitle")
        + _style("Subtitle", f"<w:pBdr>{line('bottom', _LINE, 4, 9)}</w:pBdr>{_spacing(0, 14)}", _look(10, _MUTED), following="Normal")
        + heading(1, 17, _ACCENT, 16, 5)
        + heading(2, 13.5, _ACCENT, 14, 4)
        + heading(3, 11.5, _INK, 10, 3)
        + heading(4, 10.5, _MUTED, 8, 2)
        + "".join(lists)
        + _style("Quote", f'{_BAR}{_spacing(3, 6)}<w:ind w:left="{_BAR_INDENT}"/>', _look(color=_MUTED))
        + _style("footer", f'{_spacing(0, 0)}<w:jc w:val="center"/>', _look(8.5, _MUTED))
        + _style("Hyperlink", run=f'<w:color w:val="{_ACCENT}"/><w:u w:val="single" w:color="{_SOFT}"/>', kind="character")
        + _style(
            "Codeblock",
            f'<w:pBdr>{code_edges}</w:pBdr><w:shd w:val="clear" w:color="auto" w:fill="{_TINT}"/>{_spacing(8, 14, 252)}<w:ind w:left="150" w:right="150"/>',
            f'<w:rFonts w:ascii="{_MONO}" w:hAnsi="{_MONO}" w:cs="{_MONO}"/><w:noProof/><w:sz w:val="19"/><w:szCs w:val="19"/>',
        )
        + _style(
            "Code im Text",
            run=f'<w:rFonts w:ascii="{_MONO}" w:hAnsi="{_MONO}" w:cs="{_MONO}"/><w:noProof/><w:shd w:val="clear" w:color="auto" w:fill="{_TINT}"/>',
            kind="character",
        )
        + _style("Tabellentext", _spacing(0, 0, 252))
        + _style("Tabellenkopf", _spacing(0, 0, 252), _look(font=_HEAVY))
        + _style("Schlichte Tabelle", kind="table", rest=table)
        + _style("Trennlinie", f"<w:pBdr>{line('bottom', _LINE, 4)}</w:pBdr>{_spacing(0, 14, 240)}")
        + _style("Abstand nach Tabelle", '<w:spacing w:before="0" w:after="0" w:line="220" w:lineRule="exact"/>')
    )


def _word_lists(starts: list[tuple[int, int]]) -> str:
    """Die Listenarten und je nummerierter Liste ihre Ebene und erste Nummer."""

    def kind(number: int, mark: str, font: str, color: str) -> str:
        levels = []
        for level in range(9):
            style = {_BULLETS: "ListBullet", _NUMBERS: "ListNumber"}.get(number) if level < 5 else None
            linked = f'<w:pStyle w:val="{style}{level + 1 if level else ""}"/>' if style else ""
            levels.append(
                f'<w:lvl w:ilvl="{level}"><w:start w:val="1"/><w:numFmt w:val="{"bullet" if mark else "decimal"}"/>{linked}'
                f'<w:lvlText w:val="{mark or f"%{level + 1}."}"/><w:lvlJc w:val="left"/>'
                f'<w:pPr><w:ind w:left="{(level + 1) * _STEP}" w:hanging="{_STEP}"/></w:pPr><w:rPr>{_look(0, color, font)}</w:rPr></w:lvl>'
            )
        return f'<w:abstractNum w:abstractNumId="{number}"><w:multiLevelType w:val="multilevel"/>{"".join(levels)}</w:abstractNum>'

    kinds = (
        kind(_BULLETS, "•", _FONT, _ACCENT)
        + kind(_NUMBERS, "", _FONT, _ACCENT)
        + kind(_OPEN, "\u2610", "Segoe UI Symbol", _MUTED)
        + kind(_DONE, "\u2611", "Segoe UI Symbol", _ACCENT)
    )
    fixed = "".join(f'<w:num w:numId="{number}"><w:abstractNumId w:val="{number}"/></w:num>' for number in range(1, 5))
    own = "".join(
        f'<w:num w:numId="{number}"><w:abstractNumId w:val="{_NUMBERS}"/>'
        f'<w:lvlOverride w:ilvl="{level}"><w:startOverride w:val="{start}"/></w:lvlOverride></w:num>'
        for number, (level, start) in enumerate(starts, _DONE + 1)
    )
    return kinds + fixed + own


class _Body:
    """Schreibt die Absaetze selbst. Ueber python-docx dauert jeder ein Vielfaches."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.links: dict[str, str] = {}
        self.starts: list[tuple[int, int]] = []

    def add(self, blocks: list[Block], left: int = 0, depth: int = 0, quoted: bool = False, mark: str = "", last: bool = True) -> None:
        """left: Einzug. mark: Listenzeichen des ersten Absatzes. last: Hier endet die ganze Liste, danach folgt mehr Abstand."""
        if mark and not (blocks and isinstance(blocks[0], Paragraph)):
            blocks = [Paragraph([]), *blocks]
        for number, block in enumerate(blocks, 1):
            match block:
                case Heading():
                    self.paragraph(f"heading {block.level}", self.runs(block.spans))
                case Paragraph():
                    self.text(block.spans, left, depth, quoted, mark if number == 1 else "", last and number == len(blocks))
                case Code():
                    lines = "<w:br/>".join(f'<w:t xml:space="preserve">{escape(line)}</w:t>' for line in block.text.split("\n"))
                    self.paragraph("Codeblock", f"<w:r>{lines}</w:r>", f'<w:ind w:left="{left + 150}" w:right="150"/>' if left else "")
                case Quote():
                    self.add(block.blocks, left + _BAR_INDENT, depth, quoted=True)
                case Items():
                    self.items(block, left, depth, quoted, last and number == len(blocks))
                case Table():
                    for part, layout in _pages(block):
                        self.table(part, layout, left)
                case Rule():
                    self.paragraph("Trennlinie", "")

    def items(self, block: Items, left: int, depth: int, quoted: bool, last: bool) -> None:
        level = min(depth, 8)
        style, own = "List Bullet", _BULLETS
        if block.start is not None:
            self.starts.append((level, block.start))
            style, own = "List Number", _DONE + len(self.starts)
        for number, item in enumerate(block.items, 1):
            kind = own if item.checked is None else _DONE if item.checked else _OPEN
            mark = f'{style}|<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="{kind}"/></w:numPr>'
            self.add(item.blocks, left + _STEP, depth + 1, quoted, mark, last and number == len(block.items))

    def text(self, spans: list[Span], left: int, depth: int, quoted: bool, mark: str, last: bool) -> None:
        style, _, numbers = mark.partition("|")
        if depth:
            style = (style or "List Continue") + (f" {min(depth, 5)}" if depth > 1 else "")
        elif quoted:
            style = "Quote"
        known = _BAR_INDENT if style == "Quote" else (depth if mark else min(depth, 5)) * _STEP
        properties = "<w:keepNext/>" if _leads(spans) else ""
        properties += numbers + (_BAR if quoted and depth else "") + (_spacing(0, 6) if depth and last else "")
        if left != known:
            properties += f'<w:ind w:left="{left}" w:hanging="{_STEP if mark else 0}"/>'
        self.paragraph(style or "Normal", self.runs(spans), properties)

    def table(self, table: Table, layout: Layout, left: int) -> None:
        widths = [round(share * (_TEXT - left)) for share in layout.shares]
        margins = "".join(
            f'<w:{side} w:w="{width}" w:type="dxa"/>'
            for side, width in (("top", 75), ("left", round(layout.inset * 20)), ("bottom", 75), ("right", round(layout.inset * 20)))
        )
        grid = "".join(f'<w:gridCol w:w="{width}"/>' for width in widths)
        self.parts.append(
            f'<w:tbl><w:tblPr><w:tblStyle w:val="SchlichteTabelle"/><w:tblW w:w="{sum(widths)}" w:type="dxa"/><w:tblInd w:w="{left}" w:type="dxa"/>'
            f'<w:tblLayout w:type="fixed"/><w:tblCellMar>{margins}</w:tblCellMar>'
            '<w:tblLook w:val="0620" w:firstRow="1" w:lastRow="0" w:firstColumn="0" w:lastColumn="0" w:noHBand="1" w:noVBand="1"/>'
            f"</w:tblPr><w:tblGrid>{grid}</w:tblGrid>"
        )
        size = f'<w:sz w:val="{round(layout.size * 2)}"/><w:szCs w:val="{round(layout.size * 2)}"/>'
        for number, (row, lines) in enumerate(zip(table.rows, layout.lines), 1):
            total = any(cell.total and cell.value for cell in row)
            keep = "<w:keepNext/>" if number == 1 or (layout.together and number < len(table.rows)) else ""
            edge = f'<w:tcBorders><w:top w:val="single" w:sz="6" w:space="0" w:color="{_INK}"/></w:tcBorders>' if total else ""
            self.parts.append(f"<w:tr><w:trPr>{'<w:cantSplit/>' if lines <= 12 else ''}{'<w:tblHeader/>' if number == 1 else ''}</w:trPr>")
            for cell, width, align, tight in zip(row, widths, table.align, layout.tight):
                self.parts.append(f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{edge}</w:tcPr>')
                side = f'<w:jc w:val="{align}"/>' if align in ("right", "center") else ""
                hyphens = "" if tight else "<w:suppressAutoHyphens/>"
                self.paragraph("Tabellenkopf" if number == 1 else "Tabellentext", self.runs(_fixed(cell), size, total), keep + hyphens + side)
                self.parts.append("</w:tc>")
            self.parts.append("</w:tr>")
        self.parts.append("</w:tbl>")
        self.paragraph("Abstand nach Tabelle", "")

    def paragraph(self, style: str, runs: str, properties: str = "") -> None:
        self.parts.append(f'<w:p><w:pPr><w:pStyle w:val="{_style_id(style)}"/>{properties}</w:pPr>{runs}</w:p>')

    def runs(self, spans: list[Span], size: str = "", bold: bool = False) -> str:
        parts = []
        for link, group in groupby(spans, key=lambda span: span.link):
            text = "".join(self.run(span, size, bold) for span in group)
            if link:
                target = self.links.setdefault(link, f"link{len(self.links) + 1}")
                text = f'<w:hyperlink r:id="{target}" w:history="1">{text}</w:hyperlink>'
            parts.append(text)
        return "".join(parts)

    @staticmethod
    def run(span: Span, size: str, bold: bool) -> str:
        if span.text == "\n":
            return "<w:r><w:br/></w:r>"
        style = "CodeImText" if span.code else "Hyperlink" if span.link else ""
        properties = f'<w:rStyle w:val="{style}"/>' if style else ""
        properties += "<w:b/><w:bCs/>" if span.bold or bold else ""
        properties += "<w:i/><w:iCs/>" if span.italic else ""
        properties += ("<w:strike/>" if span.strike else "") + size
        return f'<w:r>{f"<w:rPr>{properties}</w:rPr>" if properties else ""}<w:t xml:space="preserve">{escape(span.text)}</w:t></w:r>'


def _word(title: str, blocks: list[Block], day: date) -> bytes:
    from docx import Document
    from docx.opc.constants import RELATIONSHIP_TYPE
    from docx.oxml import parse_xml
    from docx.shared import Cm

    def elements(content: str) -> list[Any]:
        return list(parse_xml(f"<w:body {_W}>{content}</w:body>"))

    body = _Body()
    body.paragraph("Title", body.runs([Span(title)]))
    body.paragraph("Subtitle", body.runs([Span(_written(day))]))
    body.add(blocks)

    document = Document()
    part = document.part
    unwanted = ((part, "stylesWithEffects"), (part, "customXml"), (part.package, "thumbnail"), (part.package, "extended-properties"))
    for owner, unused in unwanted:  # Reste der Vorlage
        for key in [key for key, relation in owner.rels.items() if relation.reltype.endswith(f"/{unused}")]:
            del owner.rels[key]
    for link, key in body.links.items():
        part.rels.add_relationship(RELATIONSHIP_TYPE.HYPERLINK, link, key, is_external=True)

    styles = document.styles.element
    for old in styles.xpath("w:docDefaults | w:style"):
        styles.remove(old)
    defaults, *rest = elements(_word_styles(title))
    styles.insert(0, defaults)
    styles.extend(rest)
    numbering = part.numbering_part.element
    numbering[:] = elements(_word_lists(body.starts))
    _word_settings(document.settings.element, elements)

    section = document.sections[0]
    section.page_width, section.page_height = map(Cm, _PAGE)
    section.left_margin = section.right_margin = Cm(_MARGIN[0])
    section.top_margin = section.bottom_margin = Cm(_MARGIN[1])
    section.footer_distance = Cm(1.2)
    footer = section.footer.paragraphs[0]._p
    for text in ("Seite ", "PAGE", " von ", "NUMPAGES"):
        run = f'<w:r><w:t xml:space="preserve">{"1" if text.isupper() else text}</w:t></w:r>'
        footer.extend(elements(f'<w:fldSimple w:instr=" {text} ">{run}</w:fldSimple>' if text.isupper() else run))
    # Der ganze Rumpf auf einmal: Eine lange Tabelle einzeln umzuhaengen dauert Minuten.
    new = parse_xml(f"<w:body {_W}>{''.join(body.parts)}</w:body>")
    new.append(document.element.body[-1])
    document.element.replace(document.element.body, new)

    about = document.core_properties
    about.title, about.language = title[:255], "de-DE"
    about.author = about.comments = about.last_modified_by = about.keywords = ""
    about.created = about.modified = datetime.combine(day, time())
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _word_settings(settings: Any, elements: Callable[[str], list[Any]]) -> None:
    """Deutsche Silbentrennung und Rechtschreibung, und kein Kompatibilitaetsmodus."""
    for old in settings.xpath("w:zoom | w:proofState | w:themeFontLang | w:decimalSymbol | w:listSeparator"):
        settings.remove(old)
    settings.xpath("w:compat/w:compatSetting[@w:name='compatibilityMode']")[0].set(f"{{{settings.nsmap['w']}}}val", "15")
    tabs = settings.xpath("w:defaultTabStop")[0]
    for new in reversed(elements('<w:autoHyphenation/><w:consecutiveHyphenLimit w:val="2"/><w:hyphenationZone w:val="425"/>')):
        tabs.addnext(new)
    settings.xpath("w:clrSchemeMapping")[0].addprevious(elements('<w:themeFontLang w:val="de-DE"/>')[0])
    shapes = settings.xpath("w:shapeDefaults")[0]
    for new in reversed(elements('<w:decimalSymbol w:val=","/><w:listSeparator w:val=";"/>')):
        shapes.addnext(new)


# --- Excel und CSV ---

_WIDEST = 60  # Zeichen. Laengerer Text wird in der Zelle umgebrochen.
_FULL = 32_000  # Mehr Zeichen fasst eine Zelle nicht.
_CURRENCIES = {"€": "[$€-407]", "$": "[$$-409]", "£": "[$£-809]", "CHF": "[$CHF]"}


def _excel(title: str, blocks: list[Block], day: date) -> bytes:
    """Jede Tabelle auf ein Blatt. Was sonst im Text steht, kommt auf ein weiteres."""
    import xlsxwriter

    out = io.BytesIO()
    book = xlsxwriter.Workbook(out, {"in_memory": True})
    book.set_properties({"title": title[:255], "created": datetime.combine(day, time())})
    formats: dict[tuple, Any] = {}

    def look(**properties: Any) -> Any:
        key = tuple(properties.items())
        if key not in formats:
            formats[key] = book.add_format({"valign": "top", **properties})
        return formats[key]

    names: dict[int, str] = {}
    for heading, table in _tables(blocks):
        names[id(table)] = _sheet_name(heading or title, set(names.values()))
        _table_sheet(book.add_worksheet(names[id(table)]), table, look)
    lines = [(title, 1), ("", 0), *_lines(blocks, lambda table: [f"→ Blatt „{names[id(table)]}“"])]
    if not names or any(not isinstance(block, Heading | Table) for block in blocks):
        sheet = book.add_worksheet(_sheet_name("Text" if names else title, set(names.values())))
        sheet.set_column(0, 0, 100)
        sheet.set_paper(9)
        for number, (line, level) in enumerate(lines):
            if line:
                sheet.write_string(number, 0, line[:_FULL], look(text_wrap=True, bold=bool(level), font_size={0: 11, 1: 14}.get(level, 12)))
    book.close()
    return out.getvalue()


def _sheet_name(heading: str, used: set[str]) -> str:
    """Hoechstens 31 Zeichen, ohne die verbotenen, und Gross- und Kleinschreibung unterscheidet Excel nicht."""
    name = " ".join(re.sub(r"[\[\]:*?/\\\n]", " ", heading).split()).strip("' ") or "Tabelle"
    if name.casefold() == "history":  # Fuer Excel reserviert
        name = "Tabelle History"
    taken = {other.casefold() for other in used}
    for number in range(1, len(used) + 2):
        suffix = f" {number}" if number > 1 else ""
        short = name.encode("utf-16-le")[: 2 * (31 - len(suffix))].decode("utf-16-le", "ignore")  # Excel zaehlt ein Emoji doppelt.
        if short != name:
            short = short.rpartition(" ")[0] or short
        short = short.rstrip("' ") + suffix
        if short.casefold() not in taken:
            break
    return short


def _table_sheet(sheet: Any, table: Table, look: Any) -> None:
    from xlsxwriter.utility import xl_range

    columns = range(len(table.align))
    longest = [max(len(line) for row in table.rows for line in row[column].text.split("\n")) for column in columns]
    totals = [any(cell.total and cell.value for cell in row) for row in table.rows]
    for number, row in enumerate(table.rows):
        for column, cell in enumerate(row):
            style: dict[str, Any] = {}
            if table.align[column] in ("right", "center"):
                style["align"] = table.align[column]
            if number == 0:
                style |= {"bold": True, "bg_color": f"#{_TINT}", "bottom": 2, "bottom_color": f"#{_ACCENT}"}
            elif totals[number]:
                style |= {"bold": True, "top": 1, "top_color": f"#{_INK}"}
            elif cell.spans and all(span.bold for span in cell.spans):
                style["bold"] = True
            value = cell.value
            if isinstance(value, Number):
                amount = float(value.amount / 100 if value.unit == "%" else value.amount)
                style["num_format"] = _number_format(value)
                if cell.total:
                    ranges = ",".join(xl_range(first, column, last, column) for first, last in cell.adds)
                    sheet.write_formula(number, column, f"=SUM({ranges})", look(**style), amount)
                else:
                    sheet.write_number(number, column, amount, look(**style))
            elif value:
                sheet.write_datetime(number, column, datetime.combine(value, time()), look(**style, num_format="dd.mm.yyyy"))
            else:
                style["text_wrap"] = longest[column] > _WIDEST or "\n" in cell.text
                text = _plain(cell.spans, links=True)[:_FULL]
                (sheet.write_string if text else sheet.write_blank)(number, column, text, look(**style))
    for column in columns:
        header = len(table.rows[0][column].text) + 3  # Platz fuer den Knopf des Filters
        sheet.set_column(column, column, min(max(longest[column] + 2, header, 8), _WIDEST))
    sheet.ignore_errors({"number_stored_as_text": "A1:XFD1048576"})  # Sonst haengt an „007“ ein gruenes Dreieck.
    sheet.freeze_panes(1, 0)
    last = len(table.rows) - 1
    while last > 1 and totals[last]:  # Die Summe am Ende gehoert nicht zu den Zeilen, die man sortiert.
        last -= 1
    sheet.autofilter(0, 0, last, columns[-1])
    sheet.repeat_rows(0)
    sheet.set_paper(9)
    sheet.fit_to_pages(1, 0)
    if sum(longest) > 90:
        sheet.set_landscape()


def _number_format(number: Number) -> str:
    currency = _CURRENCIES.get(number.unit)
    digits = "#,##0" if number.grouped or currency else "0"
    if number.decimals:
        digits += "." + "0" * number.decimals
    if currency:
        return f"{currency}\\ {digits}" if number.before else f"{digits}\\ {currency}"
    return digits + "\\ %" if number.unit else digits


def _csv(title: str, blocks: list[Block]) -> bytes:
    """Alle Tabellen, durch eine leere Zeile getrennt. Ohne Tabelle der Text Zeile fuer Zeile."""
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    tables = [table for _, table in _tables(blocks)]
    for number, table in enumerate(tables):
        if number:
            writer.writerow([])
        for row in table.rows:
            writer.writerow([_harmless(cell) for cell in row])
    if not tables:
        for line, _ in [(title, 1), *_lines(blocks, lambda table: [])]:
            writer.writerow([_harmless(Cell([Span(line)]))] if line else [])
    return out.getvalue().encode("utf-8-sig")


def _harmless(cell: Cell) -> str:
    """Excel fuehrt auch in einer CSV-Datei aus, was mit einem dieser Zeichen beginnt. Der Apostroph macht es zu Text."""
    if isinstance(cell.value, Number):
        return str(cell.value)
    text = _plain(cell.spans, links=True)
    return f"'{text}" if text.lstrip().startswith(("=", "+", "-", "@")) else text


# --- Text und Markdown ---

_LINE_LENGTH = 100


def _lines(blocks: list[Block], show: Callable[[Table], list[str]], gap: bool = True) -> Iterator[tuple[str, int]]:
    """Der Text in Zeilen, jede mit der Ebene ihrer Ueberschrift oder 0. show stellt eine Tabelle dar."""
    close = (Paragraph, Items)  # Stehen in einem Listenpunkt ohne Leerzeile untereinander.
    for before, block in zip([None, *blocks], blocks):
        if before and (gap or not (isinstance(before, close) and isinstance(block, close))):
            yield "", 0
        match block:
            case Heading():
                yield _plain(block.spans, links=True).replace("\n", " "), block.level
            case Paragraph():
                yield from ((line, 0) for line in _plain(block.spans, links=True).split("\n"))
            case Code():
                yield from ((f"    {line}".rstrip(), 0) for line in block.text.split("\n"))
            case Quote():
                yield from ((f"> {line}".rstrip(), 0) for line, _ in _lines(block.blocks, show))
            case Items():
                for index, item in enumerate(block.items):
                    mark = "– " if block.start is None else f"{block.start + index}. "
                    if item.checked is not None:
                        mark = "[x] " if item.checked else "[ ] "
                    for line, _ in _lines(item.blocks or [Paragraph([])], show, gap=False):
                        yield (mark + line).rstrip(), 0
                        mark = " " * len(mark)
            case Table():
                yield from ((line, 0) for line in show(block))
            case Rule():
                yield "─" * 40, 0


def _text(title: str, blocks: list[Block]) -> bytes:
    out = [title, "=" * _wide(title)]
    for line, level in [("", 0), *_lines(blocks, _text_table)] if blocks else []:
        out.append(line)
        if level:
            out.append(("=" if level == 1 else "-") * _wide(line))
    return "".join(f"{line}\r\n" for line in out).encode()


def _wide(text: str) -> int:
    """Spalten in einer Schrift mit fester Breite. Emojis und chinesische Zeichen belegen zwei."""
    if text.isascii():
        return len(text)
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 0 if unicodedata.combining(char) else 1 for char in text)


def _text_table(table: Table) -> list[str]:
    texts = [[_plain(cell.spans, links=True).replace("\n", " ") for cell in row] for row in table.rows]
    widths = [max(max(_wide(text) for text in column), 1) for column in zip(*texts)]
    room = _LINE_LENGTH - 2 * (len(widths) - 1)
    if sum(widths) > room and len(widths) <= 8:
        shares = _layout(table, _needs(table), 0).shares
        widths = [min(width, max(int(share * room), 8)) for width, share in zip(widths, shares)]
    out = []
    for number, (row, cells) in enumerate(zip(texts, table.rows)):
        rule = "  ".join("-" * width for width in widths)
        if any(cell.total and cell.value for cell in cells):
            out.append(rule)
        wrapped = [textwrap.wrap(text, width) or [""] if _wide(text) > width else [text] for text, width in zip(row, widths)]
        for line in range(max(map(len, wrapped))):
            parts = []
            for column, width, align in zip(wrapped, widths, table.align):
                text = column[line] if line < len(column) else ""
                space = " " * (width - _wide(text))
                half = len(space) // 2 if align == "center" else len(space) if align == "right" else 0
                parts.append(space[:half] + text + space[half:])
            out.append("  ".join(parts).rstrip())
        if number == 0:
            out.append(rule)
    return out


def _markdown(title: str, source: str) -> bytes:
    """Der Text, wie er ist. Nur die Summen werden eingesetzt."""
    lines = source.split("\n")
    for _, table in _tables(_parse(source)):
        for number, row in zip(table.lines[1:], table.rows[1:]):
            totals = iter([cell.text for cell in row if cell.total])
            if any(cell.total for cell in row):
                lines[number] = _SUM_CELL.sub(lambda match: _in_place(match, next(totals, "")), lines[number])  # noqa: B023
    return f"# {title}\n\n{'\n'.join(lines)}".rstrip().encode() + b"\n"


_SUM_CELL = re.compile(rf"(?P<edge>^[\s>]*|(?<!\\)\|){_SUM.pattern}(?=\||$)", re.IGNORECASE)


def _in_place(match: re.Match[str], total: str) -> str:
    return match["edge"] + (match["open"] + total + match["close"] if total else " ")
