"""Das Notizbuch auf der Festplatte: ein Ordner je Thema mit Dateien, die auch ohne den Agenten lesbar sind.

    notizen/Werkstattumbau/Notizen.md      die Notizen, von Hand aenderbar
                           Mitschrift.md   der Wortlaut, solange der Agent mitschreibt
                           Dateien/        was der Agent geschrieben hat, dazu unter Quelle/ der Text, aus dem jedes Format entsteht
                           thema.json      Kennungen und Zeitpunkte
"""

from __future__ import annotations

import codecs
import contextlib
import itertools
import logging
import os
import re
import secrets
import shutil
import time
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from math import log as ln
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from . import papers
from .vault import write_atomic

log = logging.getLogger("agent.notebook")

SECTIONS = ("Kernpunkte", "Entscheidungen", "Aufgaben", "Offene Fragen")
USER, AGENT = "Du", "Agent"  # So heissen beide in der Mitschrift.
_TRASH = ".papierkorb"
_DAYS = "Montag Dienstag Mittwoch Donnerstag Freitag Samstag Sonntag".split()
_MONTHS = "Januar Februar März April Mai Juni Juli August September Oktober November Dezember".split()

# --- Namen und Woerter ----------------------------------------------------------

_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.IGNORECASE)
_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
_EMPTY = frozenset(
    """der die das den dem des ein eine einen einem einer eines und oder zu zum zur im in am an auf fuer mit von vom bei ist sind war was wie wir
    ich du mein meine meinen meinem meiner dein deine unser unsere es sich noch mal bitte haben hatten hast hat thema themen notiz notizen projekt
    notizbuch ueber""".split()
)


_ARTICLES = frozenset("der die das den dem des ein eine einen einem einer eines".split())


def clean_title(text: str) -> str:
    text = " ".join("".join(letter if letter.isprintable() else " " for letter in text).split()).strip(" .,;:„“\"'")[:70].strip()
    return text[:1].upper() + text[1:]


def file_name(title: str) -> str:
    """Aus einem Titel einen Namen machen, den Windows erlaubt."""
    name = " ".join(_FORBIDDEN.sub(" ", title).split())[:60].strip(" .")
    return f"_{name}" if not name or _RESERVED.match(name) else name


def _free(folder: Path, name: str, suffix: str = "") -> Path:
    """Ein Name, den es in diesem Ordner noch nicht gibt."""
    path, number = folder / f"{name}{suffix}", 2
    while path.exists():
        path, number = folder / f"{name} {number}{suffix}", number + 1
    return path


def _plain(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower().translate(_UMLAUTS))


def _telling(title: str) -> list[str]:
    """Die Woerter, auf die es ankommt"""
    return [word for word in _plain(title) if word not in _EMPTY]


def _key(title: str) -> str:
    return "".join(_telling(title) or _plain(title))


def _alike(name: str, known: str) -> float:
    """Meinen zwei Namen dasselbe Thema? „Werkstatt“ und „Werkstattumbau“ ja, „Auto“ und „Autobahn“ nicht."""
    wanted, title = _key(name), _key(known)
    if wanted == title:
        return 1.0
    mine, other = re.findall(r"\d+", wanted), re.findall(r"\d+", title)
    if mine and other and mine != other:  # „Urlaub 2026“ und „Urlaub 2027“
        return 0.0
    short, long = sorted((wanted, title), key=len)
    if (len(short) >= 5 and long.endswith(short)) or (len(short) >= 6 and long.startswith(short)):  # Eine Norwegenreise ist eine Reise.
        return 0.9
    if len(_telling(name)) == len(_telling(known)):  # „Geburtstag Mama“ und „Geburtstag Papa“ unterscheiden sich in einem ganzen Wort.
        return _same_title(name, known)
    likeness = SequenceMatcher(None, wanted, title, autojunk=False).ratio()
    return likeness if likeness >= 0.85 else 0.0


# So klingt die Bitte selbst: „Halte das fest“ meint nicht das „Sommerfest“.
_BIDDING = frozenset("alle alles auch aus bis eben fest halt halte schreib schreibe vor gespraech unterhaltung".split())


def named_in(title: str, sentence: str) -> bool:
    """Kommt das Thema in dem Satz vor? „Werkstattumbau“ steckt auch in „Umbau der Werkstatt“. Kurze Woerter wie „Bad“ zaehlen nur am Anfang."""
    words, said = ([word for word in _plain(text) if word not in _EMPTY or word == "projekt"] for text in (title, sentence))
    return any(
        word == other or (min(len(word), len(other)) > 3 and (word in other or other in word)) or (len(other) == 3 and word.startswith(other))  # Bad, Badsanierung
        for word in words for other in said if other not in _BIDDING or word == other
    )  # fmt: skip


def day_name(moment: datetime) -> str:
    return f"{_DAYS[moment.weekday()]}, {moment.day}. {_MONTHS[moment.month - 1]} {moment.year}"


_HEADED = re.compile(r"## \w+, (\d{1,2})\. (\w+) (\d{4})")


def headed_day(line: str) -> datetime | None:
    """Der Tag aus einer Ueberschrift der Mitschrift"""
    if (found := _HEADED.match(line)) and found[2] in _MONTHS:
        with contextlib.suppress(ValueError):
            return datetime(int(found[3]), _MONTHS.index(found[2]) + 1, int(found[1]))
    return None


# --- Notizen lesen und schreiben ------------------------------------------------


@dataclass
class Point:
    section: str
    text: str
    day: str = ""  # Seit wann es dasteht, 2026-12-28
    indent: str = ""
    listed: bool = True  # False: Fliesstext oder eine Tabelle, die der Nutzer selbst geschrieben hat


_ITEM = re.compile(r"(\s*)(?:[-*+]\s+|(?=\d{1,3}[.)]\s))(.*)")  # Eine Zahl bleibt stehen, sie kann ein Datum sein: „24. Dezember“
_HEADING = re.compile(r"(#{1,2})\s+(\S.*)")  # Tiefere bleiben Text, sonst ginge verloren, wozu sie gehoeren.
_STAMP = re.compile(r"\s*<!--\s*(\d{4}-\d\d-\d\d)\s*-->\s*$")


def parse(text: str) -> list[Point]:
    points: list[Point] = []
    section, fresh = SECTIONS[0], True

    def leave() -> None:
        if section not in SECTIONS and all(point.section != section for point in points):
            points.append(Point(section, "", listed=False))  # Eine Ueberschrift des Nutzers, unter der noch nichts steht

    lines = text.strip().splitlines()
    if lines and lines[0].startswith("# "):  # Der Titel
        del lines[0]
    for line in lines:
        if heading := _HEADING.match(line):
            leave()
            section, fresh = heading[2].strip(), True
        elif not line.strip():
            fresh = True
        elif item := _ITEM.match(line):
            stamp = _STAMP.search(item[2])
            points.append(Point(section, item[2][: stamp.start()] if stamp else item[2].strip(), stamp[1] if stamp else "", item[1]))
            fresh = False
        elif fresh or not points or line.startswith("###"):
            points.append(Point(section, line.rstrip(), listed=False))
            fresh = False
        elif not points[-1].listed:
            points[-1].text += "\n" + line.rstrip()
        else:  # Ein umgebrochener Punkt
            stamp = _STAMP.search(line)
            points[-1].text += " " + (line[: stamp.start()] if stamp else line).strip()
            points[-1].day = stamp[1] if stamp else points[-1].day
    leave()
    return points


def arrange(points: Iterable[Point]) -> list[Point]:
    """Nach Abschnitten geordnet: erst die ueblichen, dann eigene des Nutzers."""
    points = list(points)
    order = list(dict.fromkeys([*SECTIONS, *(point.section for point in points)]))
    return sorted(points, key=lambda point: order.index(point.section))


def compose(title: str, points: Iterable[Point], stamps: bool = True) -> str:
    lines, section, fresh = [f"# {title}"], None, True
    for point in arrange(points):
        if point.section != section:
            section, fresh = point.section, True
            lines += ["", f"## {section}"]
        if not point.text:
            continue
        if fresh or not point.listed:
            lines.append("")
        fresh = False
        stamp = f" <!-- {point.day} -->" if stamps and point.day else ""
        lines.append(f"{point.indent}- {point.text}{stamp}" if point.listed else point.text)
    return "\n".join(lines) + "\n"


def _words(note: str) -> list[str]:
    """Zum Vergleich zweier Notizen. Anders als bei Titeln zaehlt fast jedes Wort: „auf“ ist nicht „zu“, und „1,50 Euro“ sind nicht „150 Euro“."""
    note = re.sub(r"(?<=\d)\.(?=\d{3}\b)", "", note.lower())  # 8.000 und 8000
    return [word for word in re.findall(r"[+-]?\d+(?:[.,:]\d+)*|\w+", note) if word not in _ARTICLES]


# --- Themen und Dateien -----------------------------------------------------------


class Document(BaseModel):
    id: str
    title: str
    name: str  # Dateiname ohne Endung
    format: papers.Format
    updated: datetime
    tables: bool = False

    def describe(self) -> dict[str, Any]:
        """Fuer die Oberflaeche. Zuerst steht das Format, das sich der Nutzer gewuenscht hat."""
        formats = [kind for kind in papers.FORMATS if self.tables or kind not in ("excel", "csv")]
        formats.sort(key=lambda kind: kind != self.format)
        kinds = [{"format": kind, "label": papers.FORMATS[kind].label, "name": self.name + papers.FORMATS[kind].suffix} for kind in formats]
        return {"id": self.id, "title": self.title, "updated": self.updated.isoformat(timespec="seconds"), "formats": kinds}


@dataclass(frozen=True)
class Edit:
    """Eine Aenderung an den Notizen. Ohne `old` kommt der Punkt neu dazu, ohne `text` faellt er weg."""

    old: Point | None
    text: str = ""
    section: str = SECTIONS[0]


class _Saved(BaseModel):
    id: str
    title: str
    updated: datetime
    done: int = 0  # Bis zu diesem Zeichen ist die Mitschrift schon in die Notizen eingearbeitet.
    mixed: bool = False  # Hier steht nur der Wortlaut eines Gespraechs ueber mehreres. Die Notizen dazu stehen bei den einzelnen Themen.
    documents: list[Document] = []


def _state(file: Path) -> tuple[int, int]:
    """Zeitpunkt und Groesse"""
    try:
        found = file.stat()
    except OSError:
        return 0, 0
    return found.st_mtime_ns, found.st_size


def _content(file: Path) -> str:
    """Der Text einer Datei, leer nur, wenn es sie nicht gibt. Ist sie gesperrt, ist das ein Fehler. Sonst gaelte sie als leer und wuerde ueberschrieben."""
    try:
        return file.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return ""
    except UnicodeDecodeError:  # Ein anderes Programm hat etwas in seiner eigenen Zeichentabelle geschrieben, etwa Add-Content in der Windows PowerShell.
        data = file.read_bytes()
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "\n".join(data.decode("utf-16", errors="replace").splitlines()) + "\n"
    return "\n".join(map(_decoded, data.removeprefix(codecs.BOM_UTF8).splitlines())) + "\n"


def _wide(file: Path) -> bool:
    """Ist die Datei in UTF-16 gespeichert?"""
    with contextlib.suppress(FileNotFoundError), file.open("rb") as content:
        return content.read(2) in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)
    return False


def _decoded(line: bytes) -> str:
    try:
        return line.decode("utf-8")
    except UnicodeDecodeError:
        return line.decode("cp1252", errors="replace")


class Topic:
    def __init__(self, folder: Path, saved: _Saved) -> None:
        self.folder = folder
        self._saved = saved
        self._points: list[Point] = []
        self._seen: tuple[int, ...] = ()  # Der Stand der Datei, aus dem `_points` stammt
        self._writes = 0  # Windows stellt seine Uhr oft nur alle 16 ms weiter. Zwei eigene Fassungen koennen also denselben Zeitpunkt tragen.
        self._late: list[tuple[datetime, str, str]] = []  # Gesagtes, das sich noch nicht schreiben liess

    @classmethod
    def load(cls, folder: Path) -> Topic | None:
        file = folder / "thema.json"
        try:
            return cls(folder, _Saved.model_validate_json(_content(file)))
        except ValidationError:
            if not (folder / "Notizen.md").exists():
                return None
            if file.exists():
                os.replace(file, _free(folder, "thema", ".defekt"))
        topic = cls(folder, _Saved(id=secrets.token_hex(4), title=folder.name, updated=datetime.now()))  # Von Hand angelegt oder beschaedigt
        topic._save()
        return topic

    @property
    def id(self) -> str:
        return self._saved.id

    @property
    def title(self) -> str:
        return self._saved.title

    @property
    def updated(self) -> datetime:
        return self._saved.updated

    @property
    def documents(self) -> list[Document]:
        return self._saved.documents

    @property
    def mixed(self) -> bool:
        return self._saved.mixed

    @property
    def late(self) -> bool:
        """Fehlt in der Mitschrift noch etwas, das sich nicht schreiben liess?"""
        return bool(self._late)

    @property
    def done(self) -> int:
        return self._saved.done

    def mix(self) -> None:
        self._saved.mixed = True
        self._save()

    def _save(self) -> None:
        self._writes += 1
        write_atomic(self.folder / "thema.json", self._saved.model_dump_json(indent=1))

    def _touch(self) -> None:
        self._saved.updated = datetime.now()
        self._save()

    # --- Notizen

    @property
    def version(self) -> tuple[int, ...]:
        """Aendert sich mit jeder Aenderung am Thema, auch durch ein anderes Programm."""
        files = [self.folder / "Notizen.md", self.folder / "Mitschrift.md", *map(self._source, self.documents)]
        return self._writes, *(value for file in files for value in _state(file))

    @property
    def points(self) -> list[Point]:
        with contextlib.suppress(OSError):  # Gerade gesperrt: Zum Lesen genuegt, was zuletzt darin stand.
            self.current()
        return [point for point in self._points if point.text]

    def current(self) -> list[Point]:
        """Die Notizen, auf denen eine Aenderung aufbaut, samt den Ueberschriften ohne Inhalt. Lassen sie sich nicht lesen, ist das ein Fehler."""
        file = self.folder / "Notizen.md"
        if (state := (self._writes, *_state(file))) != self._seen:
            text = _content(file)
            self._seen, self._points = state if text else (), arrange(parse(text))
        return self._points

    @property
    def locked(self) -> bool:
        """Haelt ein anderes Programm etwas fest, das fuer neue Notizen gebraucht wird? Dann waere umsonst, was das Modell jetzt ausrechnet."""
        try:
            for file in (self.folder / name for name in ("Notizen.md", "Änderungen.md", "thema.json")):
                if file.exists():
                    os.rename(file, file)  # Das verweigert Windows, solange sich die Datei nicht ersetzen laesst.
                    if not os.access(file, os.W_OK):
                        return True
            self.wording()
        except OSError:
            return True
        return False

    @property
    def text(self) -> str:
        try:
            return (self.folder / "Notizen.md").read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            return ""

    def put(self, points: list[Point]) -> None:
        write_atomic(self.folder / "Notizen.md", compose(self.title, points))
        self._touch()

    def rewrite(self, text: str, before: str) -> None:
        """Vom Nutzer in der Oberflaeche bearbeitet, dort ohne Titel und Tage. Was der Agent seit `before` geaendert hat, bleibt erhalten."""
        known = self.current()
        days = {point.text: point.day for point in known}
        seen, new = ({point.text for point in parse(f"# {self.title}\n{before}")}, parse(f"# {self.title}\n{text}"))
        points = [point for point in new if point.text in days or point.text not in seen]  # Sonst hat ihn der Agent inzwischen ersetzt.
        for point in points:
            point.day = point.day or days.get(point.text, f"{datetime.now():%Y-%m-%d}")
        written = {point.text for point in points}
        self.put([*points, *(point for point in known if point.text not in seen | written)])

    def change(self, edits: Iterable[Edit]) -> int:
        """Aenderungen eintragen. Was dabei wegfaellt, steht danach in Aenderungen.md. Liefert, wie viele es waren."""
        points, gone, count = list(self.current()), [], 0
        now = datetime.now()
        # Erst streichen, zuletzt ergaenzen. Sonst gaelte ein Punkt, der nur in einen anderen Abschnitt soll, als doppelt und waere danach ganz weg.
        for edit in sorted(edits, key=lambda edit: (edit.old is None, bool(edit.text.strip()))):
            text = " ".join(edit.text.split())
            old = next((point for point in points if edit.old and point.text == edit.old.text), None)  # Vielleicht hat ihn der Nutzer inzwischen geaendert.
            if text and any(_words(point.text) == _words(text) for point in points if point is not old):
                text = ""
            if not text and not old:
                continue
            if old:
                gone.append(f"{now:%d.%m.%Y %H:%M} {f'„{old.text}“ wurde zu „{text}“' if text else f'gestrichen: „{old.text}“'}\n")
            if old and text:
                points[points.index(old)] = Point(old.section, text, f"{now:%Y-%m-%d}", old.indent)
            elif old:
                points.remove(old)
            else:
                points.append(Point(edit.old.section if edit.old else edit.section, text, f"{now:%Y-%m-%d}"))
            count += 1
        if gone:  # Das zuerst: Laesst sich das Alte nicht festhalten, bleibt alles, wie es ist.
            with (self.folder / "Änderungen.md").open("a", encoding="utf-8", newline="\n") as file:
                file.write("\n".join(gone) + "\n")
        if count:
            self.put(points)
        return count

    # --- Mitschrift

    @property
    def record(self) -> str:
        with contextlib.suppress(OSError):
            return self.wording()
        return ""

    def wording(self) -> str:
        """Der Wortlaut, aus dem Notizen werden. Laesst er sich nicht lesen, ist das ein Fehler. Sonst gaelte er als leer und damit als ausgewertet."""
        return _content(self.folder / "Mitschrift.md")

    def keep(self, lines: Iterable[tuple[datetime, str, str]]) -> None:
        """Gesagtes anhaengen, unter einer Ueberschrift je Tag. Geht es gerade nicht, kommt es beim naechsten Mal mit."""
        self._late += lines
        text, before = self.wording(), ""
        for moment, who, said in self._late:
            head = f"## {day_name(moment)}\n\n"
            if head not in text + before:
                before += head
            before += f"{moment:%H:%M} {who}: {' '.join(said.split())}\n\n"
        if before:
            file = self.folder / "Mitschrift.md"
            if _wide(file):  # Vom Nutzer in einem anderen Programm gespeichert. UTF-8 dahinter waere unlesbar.
                write_atomic(file, text)
            with file.open("a", encoding="utf-8", newline="\n") as record:
                record.write(before)
                record.flush()
                os.fsync(record.fileno())  # Geht der Laptop hart aus, soll das Gesagte schon auf der Platte sein.
            self._late.clear()
            self._saved.done = min(self._saved.done, len(text))  # Kleiner nur, wenn der Nutzer etwas aus der Mitschrift geloescht hat.
            with contextlib.suppress(OSError):  # Das Wichtige steht schon da, es fehlt nur der Zeitpunkt.
                self._touch()

    def waiting(self, most: int = 0) -> tuple[str, int]:
        """Was noch nicht in die Notizen eingearbeitet ist, auf Wunsch nur der Anfang davon, und wo es endet"""
        record, begin = self.wording(), self._saved.done
        end = len(record)
        if most and end - begin > most:
            end = record.rfind("\n\n", begin, begin + most) + 2
            end = end if end > begin + 1 else begin + most
        return record[begin:end].strip(), max(begin, end)

    @property
    def behind(self) -> bool:
        """Fehlt in den Notizen noch etwas aus der Mitschrift? Ist sie gerade gesperrt, vielleicht."""
        try:
            return bool(self.waiting()[0])
        except OSError:
            return True

    def settle(self, upto: int) -> None:
        self._saved.done = upto
        self._save()

    # --- Dateien

    def paper(self, title: str) -> Document | None:
        """Die Datei mit diesem Titel. Schreibfehler zaehlen nicht, ein anderer Tag oder eine andere Zahl schon."""
        best = max(self.documents, key=lambda document: _same_title(title, document.title), default=None)
        return best if best and _same_title(title, best.title) else None

    def _source(self, document: Document) -> Path:
        return self.folder / "Dateien" / "Quelle" / f"{document.name}.md"

    def source(self, document: Document) -> str:
        return _content(self._source(document))

    def _finished(self, document: Document, kind: papers.Format) -> Path:
        return self.folder / "Dateien" / f"{document.name}{papers.FORMATS[kind].suffix}"

    def edited(self, document: Document, kind: papers.Format) -> bool:
        """Hat der Nutzer in der fertigen Datei selbst weitergeschrieben? In `source` steht das nicht."""
        moment, _ = _state(self._finished(document, kind))
        return moment / 1e9 > document.updated.timestamp() + 5  # Frueher trug sie den Zeitpunkt, zu dem der Agent sie hingelegt hat.

    def store(self, title: str, kind: papers.Format, source: str, known: Document | None = None) -> Document:
        """Datei ablegen, eine vorhandene ersetzen. Deren alte Fassung bleibt unter Quelle/ erhalten."""
        folder = self.folder / "Dateien"
        (folder / "Quelle").mkdir(parents=True, exist_ok=True)
        now = datetime.now()
        if known and known in self.documents:  # Sonst hat der Nutzer sie inzwischen geloescht.
            old = self.source(known)
            if old and old != source:
                write_atomic(_free(folder / "Quelle", _until(known.name), ".md"), old)
            document = known
            document.format, document.updated, document.tables = kind, now, papers.has_table(source)
        else:
            taken = {path.stem.lower() for path in [*folder.iterdir(), *(folder / "Quelle").iterdir()]}  # Auch, was der Nutzer selbst dort abgelegt hat
            wanted = file_name(title)
            name = next(name for number in itertools.count(1) if (name := f"{wanted} {number}" if number > 1 else wanted).lower() not in taken)
            document = Document(id=secrets.token_hex(4), title=title, name=name, format=kind, updated=now, tables=papers.has_table(source))
        write_atomic(self._source(document), source)
        if document not in self.documents:
            self.documents.append(document)
        self._touch()
        return document

    def export(self, document: Document) -> None:
        """Die fertige Datei auch in den Ordner legen. Die vorige kommt zu den alten Fassungen, vielleicht hat der Nutzer darin weitergeschrieben.
        Ist sie gerade in Word offen, bekommt die neue einen anderen Namen."""
        data = papers.render(document.title, self.source(document), document.format, document.updated.date())
        path, moment = self._finished(document, document.format), document.updated.timestamp()
        try:
            if path.exists():
                os.rename(path, _free(path.parent / "Quelle", _until(document.name), path.suffix))
            path.write_bytes(data)
            os.utime(path, (moment, moment))  # Daran ist spaeter zu erkennen, ob der Nutzer sie geaendert hat.
        except PermissionError:
            _free(path.parent, document.name, path.suffix).write_bytes(data)

    def drop(self, document: Document, trash: Path) -> None:
        trash.mkdir(parents=True, exist_ok=True)
        folder = self.folder / "Dateien"
        try:
            for path in [*(folder / f"{document.name}{kind.suffix}" for kind in papers.FORMATS.values()), self._source(document)]:
                if path.exists():
                    os.rename(path, _free(trash, path.stem, path.suffix))
        except PermissionError as error:
            raise ValueError("Diese Datei ist gerade in einem anderen Programm offen. Schließe es und versuche es noch einmal.") from error
        self.documents.remove(document)
        self._save()


def _until(name: str) -> str:
    """So heisst eine Datei, sobald es eine neuere gibt."""
    return f"{name} (bis {datetime.now():%Y-%m-%d %H.%M})"


def _similar(one: str, other: str) -> float:
    """Zwei Woerter. „Anna“ und „Hanna“ oder „11“ und „12“ sind verschieden, „Idee“ und „Ideen“ kaum."""
    if one == other:
        return 1.0
    if one.isdigit() or other.isdigit() or one[0] != other[0]:
        return 0.0
    return SequenceMatcher(None, one, other, autojunk=False).ratio()


def _same_title(one: str, other: str) -> float:
    if _key(one) == _key(other):
        return 1.0
    mine, theirs = _telling(one), _telling(other)  # „Kosten des Umbaus“ und „Kosten Umbau“
    pairs = list(zip(mine, theirs)) if len(mine) == len(theirs) else []
    likeness = min((_similar(a, b) for a, b in pairs), default=0.0)
    return likeness if likeness >= 0.85 else 0.0


class Notebook:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._topics: dict[str, Topic] = {}
        self._index: dict[str, tuple[tuple[str, tuple[int, ...]], list[Passage]]] = {}  # Je Thema der Stand und was dabei darin stand
        root.mkdir(parents=True, exist_ok=True)
        for folder in self._folders():
            if topic := self._load(folder):
                known = self._topics.setdefault(topic.id, topic)
                if known is not topic:  # Eine Kopie aus dem Explorer. Sonst stuende Neues mal hier, mal dort.
                    if folder.name == file_name(topic.title):
                        self._topics[topic.id] = topic
                    log.warning("Zwei Ordner gehoeren zum Thema „%s“. Benutzt wird „%s“.", topic.title, self._topics[topic.id].folder.name)

    @staticmethod
    def _load(folder: Path) -> Topic | None:
        """Eine gesperrte Datei darf nicht das ganze Notizbuch aufhalten. Meist haelt sie nur kurz ein Virenscanner oder ein Abgleich fest."""
        for pause in (0.05, 0.1, 0.2, 0):
            try:
                return Topic.load(folder)
            except OSError:
                time.sleep(pause)
        log.warning("„%s“ laesst sich gerade nicht lesen und fehlt bis zum naechsten Start.", folder.name)
        return None

    def _folders(self) -> list[Path]:
        self.root.mkdir(parents=True, exist_ok=True)  # Vielleicht hat der Nutzer den ganzen Ordner geloescht.
        return sorted(folder for folder in self.root.iterdir() if folder.is_dir() and not folder.name.startswith("."))

    @property
    def topics(self) -> list[Topic]:
        """Das zuletzt benutzte zuerst. Ordner, die der Nutzer umbenannt oder geloescht hat, fallen hier schon auf."""
        found = [topic for number in list(self._topics) if (topic := self.by_id(number))]
        return sorted(found, key=lambda topic: topic.updated, reverse=True)

    def by_id(self, number: str) -> Topic | None:
        """Hat der Nutzer den Ordner im Explorer umbenannt, wird er wiedergefunden. Hat er ihn geloescht, gibt es das Thema nicht mehr."""
        topic = self._topics.get(number)
        if topic and not topic.folder.exists():
            taken = {other.folder for other in self._topics.values()}
            found = next((folder for folder in self._folders() if folder not in taken and (moved := self._load(folder)) and moved.id == number), None)
            if found is None:
                del self._topics[number]
                return None
            topic.folder = found
        return topic

    def find(self, name: str) -> Topic | None:
        rated = [(_alike(name, topic.title), topic) for topic in self.topics] if _key(name) else []
        rated = [entry for entry in rated if entry[0]]
        best = max(rated, key=lambda entry: entry[0], default=None)
        if best is None or (best[0] < 1 and sum(value == best[0] for value, _ in rated) > 1):  # „Garten“ kann Gartenhaus und Gartenzaun meinen.
            return None
        return self.by_id(best[1].id)

    def open(self, name: str) -> tuple[Topic, bool]:
        """Vorhandenes Thema oder ein neues. Der zweite Wert sagt, ob es neu ist."""
        if topic := self.find(name):
            return topic, False
        title = clean_title(name) or "Allgemein"
        folder = _free(self.root, file_name(title))
        folder.mkdir(parents=True)
        topic = Topic(folder, _Saved(id=secrets.token_hex(4), title=title, updated=datetime.now()))
        topic.put([])
        self._topics[topic.id] = topic
        return topic, True

    def rename(self, topic: Topic, title: str) -> None:
        if not (title := clean_title(title)) or title == topic.title:
            return
        if any(other is not topic and _key(other.title) == _key(title) for other in self._topics.values()):
            raise ValueError(f"Ein Thema „{title}“ gibt es schon.")
        name = file_name(title)
        folder = self.root / name if name.lower() == topic.folder.name.lower() else _free(self.root, name)
        points = topic.current()
        try:
            os.rename(topic.folder, folder)
        except OSError as error:
            raise ValueError("Der Ordner dieses Themas ist gerade in einem anderen Programm offen. Schließe es und versuche es noch einmal.") from error
        topic.folder = folder
        topic._saved.title = title
        topic.put(points)

    def remove(self, topic: Topic) -> None:
        """In den Papierkorb des Notizbuchs. Endgueltig loescht nur der Nutzer selbst."""
        trash = self.root / _TRASH
        trash.mkdir(exist_ok=True)
        try:
            if topic.folder.exists():
                os.rename(topic.folder, _free(trash, f"{topic.folder.name} {datetime.now():%Y-%m-%d}"))
        except OSError as error:
            raise ValueError("Dieses Thema ist gerade in einem anderen Programm offen. Schließe es und versuche es noch einmal.") from error
        del self._topics[topic.id]

    def tidy(self, topic: Topic) -> None:
        """Ein Thema ohne jeden Inhalt wieder entfernen. Steht in den Notizen mehr als der Titel, liegt noch eine Datei im Ordner oder laesst er sich
        nicht lesen, bleibt es."""
        with contextlib.suppress(OSError):
            files = {file.name for file in topic.folder.rglob("*") if file.is_file()}
            if files <= {"Notizen.md", "thema.json"} and _content(topic.folder / "Notizen.md").strip() in ("", f"# {topic.title}"):
                shutil.rmtree(topic.folder, ignore_errors=True)
                del self._topics[topic.id]

    def paper(self, number: str) -> tuple[Topic, Document] | None:
        found = next(((topic, document) for topic in self._topics.values() for document in topic.documents if document.id == number), None)
        return found if found and self.by_id(found[0].id) else None

    def remove_paper(self, number: str) -> None:
        if found := self.paper(number):
            found[0].drop(found[1], self.root / _TRASH)

    # --- Suchen

    def passages(self) -> list[Passage]:
        """Alles Durchsuchbare in kurzen Stuecken. Nur Geaendertes wird neu gelesen."""
        index = {}
        for topic in self.topics:
            state, known = (topic.title, topic.version), self._index.get(topic.id)
            if not known or known[0] != state:
                with contextlib.suppress(OSError):  # Gerade gesperrt: Es bleibt bei dem, was zuletzt darin stand. Beim naechsten Mal sieht er wieder nach.
                    known = state, _read(topic)
            if known:
                index[topic.id] = known
        self._index = index
        return [passage for _, passages in index.values() for passage in passages]


# --- Suche ------------------------------------------------------------------------


@dataclass(frozen=True)
class Passage:
    topic: str  # Titel, leer beim Gespraechsverlauf
    source: str  # „Notizen“, „Mitschrift“, „Verlauf“ oder der Titel einer Datei
    day: str
    text: str
    words: frozenset[str]

    @classmethod
    def of(cls, topic: str, source: str, day: str, text: str) -> Passage:
        return cls(topic, source, day, text, frozenset(_plain(text)))


_WEIGHT = {"Notizen": 1.0, "Mitschrift": 0.7, "Verlauf": 0.6}


def _read(topic: Topic) -> list[Passage]:
    found = [Passage.of(topic.title, "Notizen", point.day, f"{point.section}: {point.text}") for point in topic.current() if point.text]
    day = ""
    for line in topic.wording().splitlines():
        if line.startswith("## "):
            date = headed_day(line)
            day = f"{date:%Y-%m-%d}" if date else ""
        elif line.strip():
            found.append(Passage.of(topic.title, "Mitschrift", day, line[6:]))
    for document in topic.documents:
        for part in re.split(r"\n\s*\n", topic.source(document)):
            if part.strip() and not part.lstrip().startswith("#"):
                found.append(Passage.of(topic.title, document.title, f"{document.updated:%Y-%m-%d}", " ".join(part.split())))
    return found


def _threes(word: str) -> set[str]:
    return {word[i : i + 3] for i in range(len(word) - 2)}


def _stem(word: str) -> str:
    return re.sub(r"(ern|en|er|es|em|e|n|s)$", "", word) if len(word) > 5 else word


def _match(wanted: str, word: str) -> float:
    """Wie gut passt ein Wort zum gesuchten? Gebeugte und zusammengesetzte Woerter zaehlen, ebenso kleine Hoerfehler."""
    if wanted == word:
        return 1.0
    if _stem(wanted) == _stem(word):
        return 0.95
    if len(wanted) >= 4 and _stem(wanted) in word:
        return 0.85
    if len(word) >= 4 and _stem(word) in wanted:
        return 0.8 * len(word) / len(wanted)
    if min(len(wanted), len(word)) < 5:
        return 0.0
    start = max(6, round(0.6 * min(len(wanted), len(word))))
    if len(word) >= 6 and wanted[:start] == word[:start]:  # „Absaugung“ und „Absauganlage“
        return 0.6
    mine, other = _threes(wanted), _threes(word)
    shared = 2 * len(mine & other) / (len(mine) + len(other))
    return 0.75 * shared if shared >= 0.5 else 0.0


def search(passages: list[Passage], query: str, most: int = 6) -> list[Passage]:
    """Die besten Stellen. Leer, wenn kein gesuchtes Wort auch nur aehnlich vorkommt."""
    wanted = [word for word in dict.fromkeys(_plain(query)) if word not in _EMPTY and len(word) > 1]
    if not wanted or not passages:
        return []
    holders: dict[str, list[int]] = defaultdict(list)
    for index, passage in enumerate(passages):
        for word in passage.words | frozenset(_plain(passage.topic)):
            holders[word].append(index)
    scores: dict[int, float] = defaultdict(float)
    for word in wanted:
        best: dict[int, float] = {}
        for other, places in holders.items():
            if value := _match(word, other):
                for index in places:
                    best[index] = max(best.get(index, 0.0), value * (1.0 if other in passages[index].words else 0.6))
        rare = ln(1 + len(passages) / (1 + len(best)))
        for index, value in best.items():
            scores[index] += value * value * (0.3 + rare)
    ranked = sorted(scores, key=lambda index: (scores[index] * _WEIGHT.get(passages[index].source, 0.9), passages[index].day), reverse=True)
    if not ranked:
        return []
    top = scores[ranked[0]]
    return [passages[index] for index in ranked[:most] if scores[index] > 0.35 * top]
