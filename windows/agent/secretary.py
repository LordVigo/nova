"""Der Schriftfuehrer: haelt fest, was der Nutzer behalten will, sucht darin und schreibt Dateien.

Im Gespraech ruft das Modell nur kurze Werkzeuge auf, die sofort antworten. Alles Laengere schreibt es nebenher auf seinem zweiten Platz,
immer dann, wenn das Gespraech es gerade nicht braucht. Der Wortlaut steht schon vorher in der Mitschrift, deshalb geht dabei nichts verloren.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import re
import secrets
import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from . import papers, prompts
from .llama import CONTEXT, ModelError, ToolCall
from .notebook import (
    AGENT,
    SECTIONS,
    USER,
    Document,
    Edit,
    Notebook,
    Passage,
    Point,
    Topic,
    day_name,
    headed_day,
    named_in,
    search,
)
from .settings import Model
from .transcript import Transcript

if TYPE_CHECKING:
    from .feeds import Article

log = logging.getLogger("agent.secretary")

ENOUGH = 900  # Ab so vielen neuen Zeichen werden die Notizen fortgeschrieben,
QUIET = 15.0  # sonst nach so vielen Sekunden Ruhe.
WINDOW = 6000  # Zeichen: So viel Gespraech kommt auf einmal dran.
LOOK_BACK = 12 * 3600  # „Halte fest, was wir besprochen haben“ meint so viele Sekunden, in einem langen Gespraech hoechstens doppelt so viele,
_BACK_CHARS = 30_000  # und so viele Zeichen.
_NOTES_CHARS, _TALK_CHARS, _OLD_CHARS = 16_000, 12_000, 14_000  # Hoechstens so viel davon bekommt ein Dokument zu lesen.
_JUST_SAID = 4000
_ARTICLE_CHARS = 6000  # So viel von jedem gelesenen Artikel
_SHOWN = 4000  # Laenger darf ein Ergebnis im Gespraech nicht sein.
_PAPER_TOKENS, _NOTES_TOKENS = 6000, 1500
_RETRY = 30.0
_PATIENCE = 5  # So oft sieht er im Sekundentakt nach einer gesperrten Datei, ehe er den Nutzer darauf hinweist.

_KINDS = {"kernpunkt": SECTIONS[0], "entscheidung": SECTIONS[1], "aufgabe": SECTIONS[2], "offene_frage": SECTIONS[3]}
_ARTICLES = re.compile(r"artikel|beitr[aä]g|meldung|nachricht|bericht|schlagzeile|feed|gelesen|vorgelesen|\bseiten?\b|web|internet", re.IGNORECASE)
_FORMATS: tuple[papers.Format, ...] = ("word", "pdf", "excel", "text", "markdown")


def tool(name: str, description: str, optional: tuple[str, ...] = (), **properties: str | dict[str, Any]) -> dict[str, Any]:
    fields = {key: {"type": "string", "description": value} if isinstance(value, str) else {"type": "string"} | value for key, value in properties.items()}
    schema = {"type": "object", "properties": fields, "required": [key for key in fields if key not in optional]}
    return {"type": "function", "function": {"name": name, "description": description, "parameters": schema}}


TOOLS = [
    tool(
        "notieren", "Schreibt eine einzelne Angabe sofort ins Notizbuch. Soll festgehalten werden, was ihr besprochen habt, nimm mitschreiben.",
        thema="Thema in ein bis drei Wörtern", text="Die Angabe als ganzer Satz, der auch später noch verständlich ist", art={"enum": list(_KINDS), "description": "kernpunkt, wenn nichts anderes genau passt"},
    ),
    tool(
        "mitschreiben", "Dokumentiert euer Gespräch im Notizbuch, nebenher, während ihr weiterredet. Das schon Besprochene wird immer mit erfasst.",
        thema="Ein Thema in ein bis drei Wörtern, oder das Wort alle, wenn der Nutzer kein bestimmtes meint oder es um mehrere ging",
        weiter={"enum": ["ja", "nein"], "description": "nein: Es geht nur um das, was ihr schon besprochen habt. ja: Du sollst ab jetzt mitschreiben"},
    ),
    tool("mitschreiben_beenden", "Hört auf, das Gespräch zu dokumentieren."),
    tool(
        "notizbuch_lesen", "Sieht im Notizbuch und in früheren Gesprächen nach. Ohne Angaben kommen alle Themen, mit Thema dessen Notizen, mit Suchwörtern die passenden Stellen.",
        ("thema", "suchwoerter"), thema="Thema oder Titel einer Datei, falls bekannt", suchwoerter="Zwei bis fünf Suchwörter, auch verwandte Begriffe",
    ),
    tool("notizen_aendern", "Berichtigt oder streicht etwas, das schon im Notizbuch steht.", thema="Thema der Notizen", auftrag="Was sich ändern soll, mit allen Angaben"),
    tool(
        "datei_erstellen", "Schreibt nebenher eine Datei, die der Nutzer herunterladen kann, oder ändert eine vorhandene mit demselben Titel. Notizen und Gespräch liegen dabei vor.",
        ("thema",), titel="Titel der Datei", format={"enum": list(_FORMATS), "description": "word, wenn der Nutzer nichts anderes sagt"},
        auftrag="Was darin stehen soll, mit allen Wünschen des Nutzers", thema="Thema im Notizbuch, zu dem sie gehört",
    ),
]  # fmt: skip
_NAMES = {entry["function"]["name"]: entry["function"]["parameters"] for entry in TOOLS}

# Was der Agent sagt, waehrend er zum Notizbuch greift. Es darf noch nicht nach Erledigung klingen.
_FILLERS = {
    "notieren": ("Das schreibe ich auf.", "Ich notiere das."),
    "mitschreiben": ("Gern.", "Mache ich."),
    "mitschreiben_beenden": ("In Ordnung.", "Alles klar."),
    "notizbuch_lesen": ("Moment, ich sehe nach.", "Ich schaue kurz ins Notizbuch."),
    "notizen_aendern": ("Alles klar.", "Mache ich."),
    "datei_erstellen": ("Gern.", "Mache ich."),
}

type Write = Callable[[list[dict[str, Any]], int, Callable[[int], None] | None], Awaitable[tuple[str, bool]]]
type Job = Callable[[], Awaitable[None]]


class _Gone(ValueError):
    """Der Nutzer hat das Thema inzwischen geloescht. Damit hat sich auch die Arbeit daran erledigt."""


def _spoken(item: dict[str, Any]) -> bool:
    return item["kind"] in ("user", "agent") and bool(item["text"])


def _lines(items: list[dict[str, Any]]) -> str:
    """Gespraech fuer das Modell"""
    return "\n".join(f"{'Nutzer' if item['kind'] == 'user' else 'Agent'}: {item['text']}{_days(item)}" for item in items)


def _windows(items: list[dict[str, Any]]) -> list[str]:
    """Ein laengeres Gespraech in Abschnitten, die das Modell auf einmal lesen kann"""
    talks, window = [], []
    for item in items:
        if window and len(_lines([*window, item])) > WINDOW:
            talks.append(_lines(window))
            window = []
        window.append(item)
    return [*talks, _lines(window)] if window else talks


def _days(item: dict[str, Any]) -> str:
    return _named_days(item["text"], datetime.fromtimestamp(item["time"])) if item["kind"] == "user" else ""


def _named_days(text: str, day: datetime) -> str:
    """Genannte Tage mit Datum, etwa „ (morgen = Dienstag 29.12.2026)“"""
    named = re.sub(r"(\d{4})-(\d\d)-(\d\d)", r"\3.\2.\1", prompts.named_days(text, day))
    return f" ({named[2:]})" if named else ""


class Secretary:
    def __init__(
        self, book: Notebook, transcript: Transcript, write: Write, send: Callable[[dict[str, Any]], None], on_news: Callable[[str], None],
        writer: Callable[[], Model] = lambda: "gemma",
    ) -> None:  # fmt: skip
        self.book = book
        self.topic: Topic | None = None  # Zu diesem Thema schreibt er gerade mit.
        self._transcript = transcript
        self._write = write
        self._writer = writer  # Welches Modell dabei schreibt
        self._send = send
        self._on_news = on_news
        self._jobs: deque[Job] = deque()
        self._running = ""  # Woran er gerade schreibt, in Worten
        self._wake = asyncio.Event()
        self._last_user: dict[str, Any] | None = None  # Noch nicht mitgeschrieben: Vielleicht spricht der Nutzer den Satz noch weiter.
        self._heard_at = 0.0
        self._behind = {topic.id for topic in book.topics if topic.behind}  # Hier fehlt in den Notizen noch etwas aus der Mitschrift.
        self._blocked: dict[str, int] = {}  # Themen, an denen ihn gerade ein anderes Programm hindert, und wie oft er schon nachgesehen hat
        self._not_before = 0.0
        self._stuck = False  # Die Mitschrift laesst sich gerade nicht schreiben, und der Nutzer weiss es schon.
        self._begun = self._sorted = 0  # In dieser Runde hat er begonnen mitzuschreiben oder das Gespraech zu ordnen.
        self.articles: Callable[[], list[Article]] = list  # Was der Agent zuletzt im Internet gelesen hat
        self.began = 0.0  # Da begann das laufende Gespraech. Stumm darf es laenger dauern als einen halben Tag.

    @property
    def busy(self) -> bool:
        return bool(self._running or self._jobs or self._behind - self._blocked.keys())

    @property
    def writing(self) -> str:
        """Woran er gerade nebenher schreibt, in Worten"""
        return self._running

    # --- Fuer die Oberflaeche

    def describe(self) -> dict[str, Any]:
        topics = [
            {
                "id": topic.id, "title": topic.title, "updated": topic.updated.isoformat(timespec="seconds"), "points": len(topic.points),
                "files": [document.describe() for document in sorted(topic.documents, key=lambda document: document.updated, reverse=True)],
            }
            for topic in self.book.topics
        ]  # fmt: skip
        return {"active": self.topic.id if self.topic else None, "topics": topics}

    def changed(self) -> None:
        self._send({"type": "notebook", **self.describe()})

    def _report(self, number: str, action: str, topic: Topic | None, text: str, state: str = "done", document: Document | None = None) -> None:
        """Zeile im Gespraechsverlauf"""
        file, about = document.describe() if document else None, {"id": topic.id, "title": topic.title} if topic else None
        self._send({"type": "note", "id": number, "action": action, "state": state, "text": text, "topic": about, "file": file})
        self.changed()

    # --- Mitschreiben

    def listen(self, item: dict[str, Any]) -> None:
        """Etwas ist zu Ende gesagt."""
        if not self.topic or not _spoken(item):
            return
        self._heard_at = time.monotonic()
        if item["kind"] == "user":
            if self._last_user and self._last_user["turn"] != item["turn"]:
                self._keep_user()
            self._last_user = item
        else:
            self._keep_user()
            self._keep(AGENT, item)

    def _keep_user(self) -> None:
        if item := self._last_user:
            self._last_user = None
            self._keep(USER, item)

    def _keep(self, who: str, item: dict[str, Any]) -> None:
        """In die Mitschrift. Ein Fehler darf das Gespraech nicht stoeren."""
        if not (topic := self.topic):
            return
        if self.book.by_id(topic.id) is None:
            self.topic = self._last_user = None
            self._warn(f"Den Ordner zum Thema „{topic.title}“ gibt es nicht mehr. Der Agent schreibt deshalb nicht mehr mit.")
            self.changed()
            return
        try:
            topic.keep([(datetime.now(), who, item["text"])])
            self._stuck = False
        except OSError:
            log.exception("Mitschrift")
            if not self._stuck:
                self._warn(f"Die Mitschrift zu „{topic.title}“ lässt sich gerade nicht schreiben. Ist sie in einem anderen Programm offen? Der Agent merkt sich das Gesagte und trägt es nach.")
            self._stuck = True
        self._behind.add(topic.id)

    def _warn(self, text: str) -> None:
        self._send({"type": "notice", "level": "warn", "text": text})

    def begin(self, topic: Topic) -> None:
        self.end()
        self.topic = topic
        self.changed()

    def end(self) -> Topic | None:
        """Nicht mehr mitschreiben. Was noch fehlt, kommt gleich in die Notizen."""
        self._keep_user()
        topic, self.topic = self.topic, None
        if topic:
            with contextlib.suppress(OSError):
                topic.keep([])  # Was sich vorhin nicht schreiben liess. Beendet der Nutzer das Programm, ist dies die letzte Gelegenheit.
            self._wake.set()
            self.changed()
        return topic

    def remove(self, topic: Topic) -> None:
        """Vom Nutzer in der Oberflaeche geloescht"""
        self.book.remove(topic)  # Zuerst: Ist der Ordner gerade offen, geht es nicht, und alles bleibt, wie es war.
        self._behind.discard(topic.id)
        if topic is self.topic:
            self.topic = self._last_user = None
        self.changed()

    def forget(self) -> None:
        """Der Verlauf ist geloescht. Die Notizen bleiben."""
        self._last_user = None
        self.end()

    # --- Werkzeuge

    @staticmethod
    def knows(name: str) -> bool:
        return name in _NAMES

    @staticmethod
    def filler(name: str) -> str:
        return random.choice(_FILLERS[name])

    def run(self, call: ToolCall) -> str:
        """Aufruf des Modells. Antwortet sofort, auch wenn die Arbeit erst beginnt."""
        try:
            arguments = json.loads(call.arguments)
        except ValueError:
            return "Die Angaben waren kein gültiges JSON. Fass dich kürzer und versuche es noch einmal."
        schema = _NAMES[call.name]
        values = {key: " ".join(str(value).split()) for key, value in arguments.items() if key in schema["properties"]} if isinstance(arguments, dict) else {}
        for key in schema["required"]:
            if not values.get(key):
                return f"Die Angabe „{key}“ fehlt. Versuche es noch einmal oder frag den Nutzer danach."
        for key, value in values.items():
            allowed = schema["properties"][key].get("enum")
            if allowed and value not in allowed:
                return f"„{value}“ geht bei „{key}“ nicht. Erlaubt sind: {', '.join(allowed)}. Versuche es noch einmal."
        try:
            return getattr(self, f"_{call.name}")(**values)
        except OSError as error:
            log.exception("Notizbuch")
            return f"Eine Datei im Notizbuch lässt sich gerade nicht öffnen: {error.strerror}. Vielleicht ist sie in einem anderen Programm offen. Sag das dem Nutzer."

    def _notieren(self, thema: str, text: str, art: str) -> str:
        if len(self._said_lately()) > 1 and _TALK.search(self._request()) and not _dictated(text, thema, self._request()):
            return self._mitschreiben(thema, "nein")  # Das Modell fasst dann gern alles in einem Satz zusammen. Dabei ginge das meiste verloren.
        topic, new = self.book.open(thema)
        if not topic.change([Edit(None, text, _KINDS[art])]):
            return f"Das steht schon unter „{topic.title}“. Sag das kurz."
        self._report(_number(), "note", topic, text)
        return f"Notiert unter „{topic.title}“{', einem neuen Thema' if new else ''}. Bestätige das in höchstens einem kurzen Satz."

    def _mitschreiben(self, thema: str, weiter: str) -> str:
        said = self._said_lately()
        earlier, request, turn = len(said) > 1, self._request(), self._transcript.last("turn")
        past = _PAST.search(request) and not _ONWARD.search(request)  # Das Modell sagt fast immer ja.
        on = not earlier or (weiter == "ja" and not past)  # Ist noch nichts besprochen, kann er nur das Weitere meinen.
        # Hat der Nutzer kein Thema genannt, hat sich das Modell eines ausgedacht. Oft ging es aber um mehrere.
        if everything := _names_all(thema) or not (on or named_in(thema, request)):
            running = self.topic is not None and self.topic.mixed
            if earlier and not running and self._sorted != turn:
                self._sorted = turn
                self._sort_out(said)
            if not on and running and self._sorted != turn:
                return "Du schreibst das ganze Gespräch schon mit und ordnest es nach Themen. Sag das kurz."
            if not on:
                return "Das bisher Besprochene wird gerade nach Themen geordnet und festgehalten. Sag in höchstens einem kurzen Satz, dass du das jetzt machst. Sobald es fertig ist, meldest du dich von selbst."
        topic, new = (self._day(), False) if everything else self.book.open(thema)
        if topic is self.topic:
            return f"Unter „{topic.title}“ schreibst du schon mit. Sag das kurz."
        if on:
            several = self.topic is not None and self._begun == turn  # In einem Satz mehrere Themen genannt
            self.begin(self._day() if several else topic)
            self._begun = turn
            if said and not earlier:  # Im Satz mit der Bitte steckt oft schon etwas zum Thema.
                self._last_user = said[0]
        if earlier and not everything:
            self._review(topic, said, on)
        if self.topic and self.topic.mixed and on:
            return "Ab jetzt schreibst du alles mit und ordnest es nach Themen, ohne weiteren Aufruf. Bestätige das in höchstens einem kurzen Satz."
        self.changed()
        done = f"Ab jetzt schreibst du unter „{topic.title}“ mit, ohne weiteren Aufruf." if on else f"Das bisher Besprochene wird gerade unter „{topic.title}“ festgehalten."
        known = "" if new or not topic.points else f" Dort steht schon:\n{_cut(self._notes(topic), 2500)}"
        return f"{done} Bestätige das in höchstens einem kurzen Satz.{known}"

    def _day(self) -> Topic:
        """Der Wortlaut eines Gespraechs ueber mehrere Themen. Was davon wohin gehoert, entscheidet sich beim Auswerten."""
        topic, _ = self.book.open(f"Gespräch vom {datetime.now():%d.%m.%Y}")
        topic.mix()
        return topic

    def _request(self) -> str:
        """Was der Nutzer zuletzt gesagt hat"""
        return next((item["text"] for item in reversed(self._transcript.items) if item["kind"] == "user"), "")

    def _mitschreiben_beenden(self) -> str:
        topic = self.end()
        if topic is None:
            return "Du hast gerade gar nicht mitgeschrieben. Sag das kurz."
        place = "bei den einzelnen Themen" if topic.mixed else f"unter „{topic.title}“"
        return f"Du schreibst nicht mehr mit. Die Notizen stehen {place}. Bestätige das in höchstens einem kurzen Satz."

    def _notizen_aendern(self, thema: str, auftrag: str) -> str:
        topic = self.book.find(thema)
        if topic is None:
            return f"Ein Thema „{thema}“ gibt es nicht. {self._topics()}"
        number = _number()

        async def work() -> None:
            await self._catch_up(topic)
            count = await self._minute(topic, order=auftrag)
            self._report(number, "change", topic, f"{_count(count)} geändert" if count else "Nichts Passendes gefunden", "done" if count else "error")
            if not count:
                self._on_news(prompts.nothing_changed(topic.title))

        self._add(work, number, "change", topic, "Notizen ändern")
        return f"Die Notizen unter „{topic.title}“ werden gerade geändert. Bestätige das in höchstens einem kurzen Satz."

    def _datei_erstellen(self, titel: str, format: papers.Format, auftrag: str, thema: str = "") -> str:
        title = _title(titel)
        about = self.book.find(thema) if thema else None
        # Nennt der Auftrag ein Thema, darf er keine gleichnamige Datei eines anderen ueberschreiben.
        places = ([about] if about else []) if thema else sorted(self.book.topics, key=lambda topic: topic is not self.topic)
        vague, revises = _VAGUE.fullmatch(title), _REVISES.search(auftrag)  # Eine „Zusammenfassung“ kann es zu jedem Thema geben.
        if thema and revises and not (about and about.paper(title)):  # Sie kann ohne Thema entstanden sein. Dann heisst ihres wie sie.
            own = self.book.find(title)
            places = [topic for topic in self.book.topics if not vague or topic.mixed or topic is own]
        elif vague and not thema and not revises and self.topic and not self.topic.mixed:
            places = [self.topic]
        known = next(((topic, document) for topic in places if (document := topic.paper(title))), None)
        if known:
            topic, document = known
        else:
            topic, document = about or (None if thema else self.topic) or self.book.open(thema or title)[0], None
        number = _number()
        if document and document.format != format and _same_content(auftrag):
            if not (source := topic.source(document)).strip():
                return f"Den Text der Datei „{document.title}“ gibt es nicht mehr. Sag das dem Nutzer und biete an, sie neu zu schreiben."
            topic.store(document.title, format, source, document)

            async def export() -> None:
                if document in topic.documents:  # Vielleicht hat der Nutzer sie inzwischen geloescht.
                    await asyncio.to_thread(topic.export, document)

            self._jobs.append(self._safely(export, f"„{document.title}“"))
            self._wake.set()
            self._report(number, "file", topic, document.title, document=document)
            return f"Die Datei „{document.title}“ liegt jetzt auch als {papers.FORMATS[format].label} im Gesprächsverlauf zum Herunterladen. Sag das in einem kurzen Satz."

        read = "\n\n".join(self._read_lately())

        async def work() -> None:
            if not topic.locked:  # Sonst muss genuegen, was schon dasteht. Der Wortlaut kommt ohnehin mit.
                await self._catch_up(topic)
            known = topic.paper(title)  # Erst jetzt nachsehen: Vielleicht ist sie eben erst entstanden.
            source, complete = await self._write(self._paper_task(topic, title, format, auftrag, known, read), _PAPER_TOKENS, self._progress(number))
            if not source.strip():
                raise ModelError("Das Modell hat nichts geschrieben.")
            self._check(topic)
            edited = known is not None and topic.edited(known, format)
            stored = topic.store(title, format, source, known)
            await asyncio.to_thread(topic.export, stored)
            self._report(number, "file", topic, stored.title, document=stored)
            if edited:
                self._warn(f"„{stored.title}“ hattest du selbst geändert. In der neuen Fassung fehlt das. Deine liegt noch im Ordner „{topic.folder.name}“ unter Dateien/Quelle.")
            self._on_news(prompts.file_ready(stored.title, complete))

        self._add(work, number, "file", topic, title)
        return (
            f"Die Datei „{title}“ wird jetzt nebenher geschrieben, das dauert meist {prompts.WRITING_TAKES[self._writer()]}. Sie erscheint im Gesprächsverlauf zum Herunterladen, "
            "und du meldest dich dann von selbst. Sag dem Nutzer nur in einem kurzen Satz, dass du sie jetzt schreibst."
        )

    def _notizbuch_lesen(self, thema: str = "", suchwoerter: str = "") -> str:
        busy = f"\nGerade in Arbeit: {self._running}." if self._running else ""
        if not thema and not suchwoerter:
            return self._topics() + busy
        topic = self.book.find(thema) if thema else None
        if topic and not topic.points:
            topic.current()  # Gesperrt ist nicht leer: Dann kommt hier der Fehler.
        if topic and not suchwoerter:
            return self._read(topic) + busy
        if not topic and thema and (found := next(((t, d) for t in self.book.topics if (d := t.paper(thema))), None)):
            return f"Datei „{found[1].title}“ zum Thema „{found[0].title}“:\n{_cut(found[0].source(found[1]), _SHOWN)}"
        passages = [passage for passage in self.book.passages() if topic is None or passage.topic == topic.title]
        if topic is None:
            passages += [
                Passage.of("", "Verlauf", f"{datetime.fromtimestamp(item['time']):%Y-%m-%d}", f"{USER if item['kind'] == 'user' else AGENT}: {item['text']}")
                for item in self._transcript.items if _spoken(item) and item["turn"] < self._transcript.last("turn")
            ]  # fmt: skip
        hits = search(passages, f"{'' if topic else thema} {suchwoerter}")
        lines = [f"- {_where(hit)}: {_cut(hit.text, 500)}" for hit in hits]
        if topic:
            return self._read(topic) + ("\nPassende Stellen:\n" + "\n".join(lines) if lines else "") + busy
        head = f"Ein Thema „{thema}“ gibt es nicht. " if thema else ""
        if not lines:
            return f"{head}Zu den Suchwörtern steht nichts im Notizbuch und nichts in früheren Gesprächen. {self._topics()}{busy}"
        return f"{head}Ähnlichste Stellen, sie können auch etwas anderes meinen:\n" + "\n".join(lines) + f"\n{self._topics()}{busy}"

    def _read(self, topic: Topic) -> str:
        waiting = " Das zuletzt Gesagte wird noch eingearbeitet." if topic.id in self._behind else ""
        files = "".join(f"\nDatei: „{document.title}“ ({papers.FORMATS[document.format].label}, {document.updated:%d.%m.%Y})" for document in topic.documents)
        return f"Notizen zu „{topic.title}“, zuletzt geändert am {topic.updated:%d.%m.%Y}.{waiting}\n{_cut(self._notes(topic), _SHOWN)}{files}"

    @staticmethod
    def _notes(topic: Topic) -> str:
        return "\n".join(f"{point.section}: {point.text}" for point in topic.points) or "Noch keine Notizen."

    def _topics(self) -> str:
        found = [f"„{topic.title}“ ({topic.updated:%d.%m.%Y})" for topic in self.book.topics[:25]]
        return f"Themen im Notizbuch: {', '.join(found)}." if found else "Das Notizbuch ist noch leer."

    def overview(self) -> str:
        """Was das Modell von Anfang an weiss. Beim aktuellen Thema auch die Notizen: So uebersteht es, dass aeltere Runden vergessen werden."""
        text = self._topics()
        if self.topic and self.topic.mixed:
            text += "\nGerade schreibst du das ganze Gespräch mit und ordnest es nach Themen."
        elif self.topic:
            text += f"\nGerade schreibst du zum Thema „{self.topic.title}“ mit. Bisher steht dort:\n{_cut(self._notes(self.topic), 3000)}"
        return text

    def state(self) -> str:
        """Was stimmt, wenn der Nutzer fragt, ob etwas notiert ist"""
        today = [f"„{topic.title}“" for topic in self.book.topics if topic.updated.date() == datetime.now().date() and topic.points]
        noted = f"Heute hast du im Notizbuch etwas festgehalten unter {', '.join(today[:8])}" if today else "Heute hast du noch nichts ins Notizbuch geschrieben"
        where = "nicht" if self.topic is None else "das ganze Gespräch" if self.topic.mixed else f"unter „{self.topic.title}“"
        return f"{noted}. Du schreibst gerade {where} mit"

    # --- Arbeiten nebenher

    def _add(self, work: Job, number: str, action: str, topic: Topic | None, what: str) -> None:
        async def named() -> None:
            if topic:
                self._check(topic)
                self._running = f"{what} ({topic.title})"
            await work()

        self._report(number, action, topic, what, "running")
        self._jobs.append(self._safely(named, f"„{what}“", lambda error: self._report(number, action, topic, f"{what}: {error}", "error")))
        self._wake.set()

    def _safely(self, work: Job, what: str, on_error: Callable[[Exception], None] | None = None) -> Job:
        async def tell() -> None:
            self._running = what
            try:
                await work()
            except _Gone as error:
                if on_error:
                    on_error(error)
            except Exception as error:  # Die naechste Arbeit soll trotzdem drankommen.
                log.exception("%s ist gescheitert", what)
                if isinstance(error, PermissionError):
                    error = OSError("Eine Datei davon ist gerade in einem anderen Programm offen.")
                elif not isinstance(error, (ModelError, ValueError)):
                    error = OSError("Einzelheiten stehen am PC in logs/agent.log.")
                if on_error:
                    on_error(error)
                self._on_news(prompts.work_failed(what))

        return tell

    async def work(self) -> None:
        """Eine Arbeit nach der anderen. Zuerst Auftraege, sonst die Notizen fortschreiben."""
        while True:
            self._running = ""
            self._wake.clear()
            try:
                if self._jobs:
                    await self._jobs.popleft()()
                elif topic := self._due():
                    self._running = f"Notizen ({topic.title})"
                    with contextlib.suppress(_Gone):
                        await self._catch_up(topic)
                else:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._wake.wait(), 1)
            except Exception:  # Die Mitschrift ist noch da, also spaeter noch einmal.
                log.exception("Die Notizen lassen sich gerade nicht fortschreiben")
                self._not_before = time.monotonic() + _RETRY

    def _due(self) -> Topic | None:
        if time.monotonic() < self._not_before:
            return None
        for number in list(self._behind):
            topic = self.book.by_id(number)
            if topic is None:
                self._behind.discard(number)
            elif (topic is not self.topic or time.monotonic() - self._heard_at > QUIET or len(topic.record) - topic.done > ENOUGH) and not self._held_up(topic):
                return topic
        return None

    def _held_up(self, topic: Topic) -> bool:
        """Hindert ihn gerade ein anderes Programm? Dann rechnet das Modell nicht vergeblich, und der Nutzer erfaehrt es, wenn es laenger dauert."""
        places = self.book.topics if topic.mixed else [topic]  # Was aus einem gemischten Gespraech wohin kommt, entscheidet sich erst spaeter.
        if not (held := next((place for place in places if place.locked), None)):
            self._blocked.pop(topic.id, None)
            return False
        self._blocked[topic.id] = self._blocked.get(topic.id, 0) + 1
        if self._blocked[topic.id] == _PATIENCE:
            self._warn(f"Die Notizen zu „{held.title}“ lassen sich gerade nicht fortschreiben. Ist eine Datei davon in einem anderen Programm offen? Der Agent holt es nach.")
        return True

    async def _catch_up(self, topic: Topic) -> None:
        """Die Mitschrift bis zum Ende in die Notizen einarbeiten."""
        if topic is self.topic:
            self._keep_user()
        with contextlib.suppress(OSError):
            topic.keep([])
        while True:
            begin, (_, end) = topic.done, topic.waiting(WINDOW)
            text = _from_record(topic.wording(), begin, end)
            if text and topic.mixed:
                await self._spread([text])
            elif text:
                await self._minute(topic, talk=text)
            topic.settle(end)
            if not topic.waiting()[0]:
                if topic.late:  # Die Mitschrift ist immer noch gesperrt.
                    self._not_before = time.monotonic() + _RETRY
                else:
                    self._behind.discard(topic.id)
                self.changed()
                return

    def _said_lately(self) -> list[dict[str, Any]]:
        now = time.time()
        since, size, items = min(now - LOOK_BACK, max(self.began or now, now - 2 * LOOK_BACK)), 0, []
        for item in reversed([item for item in self._transcript.items if _spoken(item)]):
            size += len(item["text"])
            if item["time"] < since or size > _BACK_CHARS:
                break
            items.insert(0, item)
        return items

    def _read_lately(self) -> list[str]:
        """Die gelesenen Artikel, wenn der Nutzer sie meint: Er nennt sie, oder sie gehoeren zu seinem letzten Satz. Gesprochen hat der Agent davon nur wenig."""
        asked = next((item["time"] for item in reversed(self._transcript.items) if item["kind"] == "user"), 0)
        named = _ARTICLES.search(self._request())
        return [prompts.read_article(article.title, article.source, _cut(article.text, _ARTICLE_CHARS)) for article in self.articles() if named or article.at >= asked][-3:]

    def _review(self, topic: Topic, said: list[dict[str, Any]], on: bool) -> None:
        """Das schon Besprochene nach Punkten zum Thema durchsehen."""
        number, read = _number(), self._read_lately()

        async def work() -> None:
            count = await self._gather(topic, [*_windows(said), *read])
            if topic is not self.topic and not self._jobs:  # Vielleicht schreibt er inzwischen darunter mit, oder es kommt noch eine Datei hinein.
                self.book.tidy(topic)
            kept = self.book.by_id(topic.id)
            nothing = "Nichts Neues zu diesem Thema gefunden" if kept else f"Nichts zu „{topic.title}“ gefunden"
            found = f"{_count(count)} aus dem Gespräch notiert" if count else "" if on else nothing
            self._report(number, "review", kept, ", ".join(part for part in ("Schreibt mit" if on else "", found) if part))

        self._add(work, number, "review", topic, "Schreibt mit und sieht das bisher Gesagte durch" if on else "Sieht das Gespräch durch")

    def _sort_out(self, said: list[dict[str, Any]]) -> None:
        """Das schon Besprochene nach Themen getrennt festhalten."""
        number, read = _number(), self._read_lately()

        async def work() -> None:
            kept = await self._spread([*_windows(said), *read])
            self._report(number, "review", None, f"In {len(kept)} {'Thema' if len(kept) == 1 else 'Themen'} festgehalten" if kept else "Nichts zum Festhalten gefunden")
            self._on_news(prompts.all_kept(kept) if kept else prompts.nothing_kept())

        self._add(work, number, "review", None, "Ordnet das Gespräch nach Themen")

    async def _spread(self, talks: list[str]) -> list[str]:
        """Erst herausfinden, um welche Themen es ging, dann zu jedem das Seine notieren. Liefert die Themen, bei denen etwas dazukam."""
        known = [topic.title for topic in self.book.topics if topic.points or not topic.mixed]
        text, _ = await self._write(prompts.split(known, "\n".join(talks)), 100, None)
        names = [name for line in text.splitlines() if (name := line.strip(" -*•.\t")) and name != "KEINS"][:8]
        kept = []
        for name in dict.fromkeys(names):
            topic, _ = self.book.open(name)
            if count := await self._gather(topic, talks):
                kept.append(topic.title)
                self._report(_number(), "review", topic, f"{_count(count)} aus dem Gespräch notiert")
            elif topic is not self.topic and not self._jobs:
                self.book.tidy(topic)
        return kept

    async def _gather(self, topic: Topic, talks: list[str]) -> int:
        return sum([await self._minute(topic, talk=talk) for talk in talks])

    async def _minute(self, topic: Topic, talk: str = "", order: str = "") -> int:
        """Die Notizen eines Themas fortschreiben. Liefert die Anzahl der Aenderungen."""
        if topic.locked:
            raise PermissionError(f"„{topic.title}“ ist gesperrt")  # Lieber gleich, als erst das Modell rechnen zu lassen.
        points = [point for point in topic.current() if point.text]
        numbered = [f"{number}. [{point.section}] {_cut(point.text, 600)}" for number, point in enumerate(points, 1)]
        while sum(map(len, numbered)) > _NOTES_CHARS:  # Bei sehr vielen Notizen kennt das Modell nur die neueren.
            del numbered[: len(numbered) // 4 or 1]
        text, _ = await self._write(prompts.minutes(topic.title, "\n".join(numbered), talk, order), _NOTES_TOKENS, None)
        self._check(topic)
        count = topic.change(parse_edits(text, points))
        if count:
            self.changed()
        return count

    def _check(self, topic: Topic) -> None:
        if self.book.by_id(topic.id) is not topic:
            raise _Gone("Das Thema ist gelöscht.")

    def _paper_task(self, topic: Topic, title: str, kind: papers.Format, order: str, document: Document | None, read: str) -> list[dict[str, Any]]:
        notes = _cut(self._notes(topic), _NOTES_CHARS) if topic.points else ""
        record, items = topic.record, [item for item in self._transcript.items if _spoken(item)]
        if record:
            talk = _from_record(record, len(record) - len(_tail(record, _TALK_CHARS)))
        else:
            talk = _tail(_lines(items), _JUST_SAID if notes else _TALK_CHARS)
        if record and topic is not self.topic:  # Was eben gesagt wurde, steht dann nicht in dieser Mitschrift.
            talk += "\n" + _tail(_lines(items), _JUST_SAID)
        talk = f"{talk}\n\n{read}" if read else talk  # Am Ende, denn wird der Platz knapp, faellt der Anfang weg.
        old = _cut(topic.source(document), _OLD_CHARS) if document else ""
        task = prompts.paper(title, order, datetime.now(), notes, talk, old, kind in ("excel", "csv"))
        spare = int((CONTEXT - _PAPER_TOKENS - 500) * 3) - sum(len(message["content"]) for message in task)
        return task if spare > 0 else prompts.paper(title, order, datetime.now(), notes, _tail(talk, max(1000, len(talk) + spare)), old, kind in ("excel", "csv"))

    def _progress(self, number: str) -> Callable[[int], None]:
        last = 0.0

        def tell(characters: int) -> None:
            nonlocal last
            if time.monotonic() - last > 1:
                last = time.monotonic()
                self._send({"type": "note_progress", "id": number, "characters": characters})

        return tell


# --- Helfer ---------------------------------------------------------------------


def _number() -> str:
    return f"n{secrets.token_hex(4)}"


_ALL = re.compile(r"(alle?s?|alle\w* themen|mehrere themen|themen|verschiedenes|besprochene\w*|(das |unser |euer |dieses |heutiges )?(gespräch|unterhaltung)\b.*)", re.IGNORECASE)


# „Dokumentiere, was wir besprochen haben“, „… unser Gespräch“, „… und schreib weiter mit“
# Gemeint ist nur, was der Nutzer mit dem Agenten geredet hat, nicht „Ich habe mit Frau Weber gesprochen“ oder „Das Gespräch mit dem Chef ist um zehn“.
_SPOKE = (
    r"\b(?:(wir|uns)\b(?:(?!\bmit\b)[^.!?:])*|"
    # Hinter „über“ oder „zum“ gehoert ein „mit“ zum Thema: „… was wir zum Gespräch mit dem Chef besprochen haben“
    r"(was|wo(?:mit|von|zu|r(?:an|auf|um|über)))\b[^.!?:]*\b(mit dir|du\b[^.!?:]*\bmit mir|wir\b(?:(?!\bmit\b)[^.!?:])*\b(über|zu|zu[mr]|wegen))\b[^.!?:]*)"
    r"\b(besprochen|gesprochen|geredet|diskutiert|unterhalten)\b(?! (müssen|sollten|wollen|werden))|\bbesprochene[ns]?\b"
)
_TALK = re.compile(
    _SPOKE + r"|\b(unser\w*|euer|dies\w*|bisherige\w*|heutige\w*|ganzen?) (bisherige\w* |heutige\w* |ganzen? )?(gespräch\w*|unterhaltung)\b|"
    r"\b(das|dem|die|der) (gespräch|unterhaltung)\b(?! (mit (?!und\b)\w|am|um|ist|war|wird|hat|soll|findet|dauert|bei|beim|vom|morgen|gestern|zwischen))",
    re.IGNORECASE,
)
_PAST = re.compile(
    _SPOKE + r"|\bwas ich\b[^.!?:]{0,40}\b(erzählt|gesagt|berichtet) habe\b|\b(wir hatten|hatten wir|bisher\w*|bis (jetzt|hierhin|hierher|eben))\b", re.IGNORECASE
)
_ONWARD = re.compile(
    r"\b(was ich\b[^.!?]{0,40}\b(erzähle?|sage?|berichte|diktiere)|weiter\w*|ab (jetzt|sofort|hier)|von nun an|künftig|laufend|dabei|mitschreib\w*|mitzuschreiben|"
    r"schreib\w*\b[^.!?]*\bmit(?! (dir|mir|de[mnr]|ein\w*|mein\w*|unser\w*)\b))\b",
    re.IGNORECASE,
)


_ABOUT_TALK = re.compile(r"besproch|gesproch|geredet|diskutiert|unterhalt|gespräch|haben|wurde|worden|nutzer|thema")


def _dictated(text: str, topic: str, request: str) -> bool:
    """Steht die Angabe selbst schon in der Bitte? „Notier, das Gespräch wurde auf Freitag verschoben“, aber nicht „Notier, was wir besprochen haben“"""
    words = [word for word in dict.fromkeys(re.findall(r"\w{4,}|\d+", text.lower())) if word not in topic.lower() and not _ABOUT_TALK.match(word)]
    said = {word[:5] for word in re.findall(r"\w+", request.lower())}
    return 2 * sum(word[:5] in said for word in words) > len(words)


def _names_all(topic: str) -> bool:
    """Ist kein einzelnes Thema gemeint? Manchmal zaehlt das Modell auch alle auf."""
    return bool(_ALL.fullmatch(topic)) or len(re.split(r",| und ", topic)) > 2


def _count(number: int) -> str:
    return "Ein Punkt" if number == 1 else f"{number} Punkte"


def _cut(text: str, most: int) -> str:
    return text if len(text) <= most else text[:most].rsplit(" ", 1)[0] + " … (gekürzt)"


def _tail(text: str, most: int) -> str:
    return text if len(text) <= most else text[-most:].partition("\n")[2]


def _where(hit: Passage) -> str:
    day = ".".join(reversed(hit.day.split("-")))
    place = "früheres Gespräch" if hit.source == "Verlauf" else f"„{hit.topic}“, {hit.source}"
    return f"{place}, {day}" if day else place


def _title(text: str) -> str:
    """Aus „umbau_plan.docx“ wird „umbau plan“."""
    text = re.sub(r"\.(docx?|pdf|xlsx?|csv|txt|md)$", "", text.strip(), flags=re.IGNORECASE).replace("_", " ")
    return " ".join(text.split())[:100] or "Dokument"


_REVISES = re.compile(  # So klingt ein Auftrag, eine vorhandene Datei zu aendern.
    r"\b(änder\w*|ergänz\w*|überarbeit\w*|korrigier\w*|berichtig\w*|aktualisier\w*|kürz\w*|länger|ausführlicher|erweiter\w*|füge?|hinzu\w*|aufnehmen|streich\w*|"
    r"entfern\w*|ersetz\w*|umformulier\w*|anpass\w*|dasselbe|dieselben?|gleiche\w*|auch als|umwandeln|konvertier\w*)\b",
    re.IGNORECASE,
)
# So ein Titel sagt nicht, worum es geht.
_VAGUE = re.compile(r"(zusammenfassung|bericht|protokoll|übersicht|dokument|notizen|liste|tabelle|plan|kosten\w*)", re.IGNORECASE)
_SAME = frozenset(
    """bitte die das den der dieselbe dieselben denselben derselbe dasselbe gleiche gleichen gleicher selbe selben inhalt datei dokument text vorhandene vorhandenen
    bestehende bestehenden existierende als in im ins ein eine einem einer format pdf word excel markdown docx txt umwandeln konvertieren exportieren ausgeben erstellen
    speichern bereitstellen unverändert unveränderter unverändertem version fassung auch noch mal nochmal wie mit von zusätzlich nur und wandle um konvertiere
    zusammenfassung""".split()
)


def _same_content(order: str) -> bool:
    """Will der Nutzer nur ein anderes Format? Dann muss nichts neu geschrieben werden."""
    return all(word in _SAME for word in re.findall(r"[a-zäöüß]+", order.lower()))


_SAID = re.compile(rf"^(\d\d:\d\d) ({USER}|{AGENT}): ")


def _from_record(record: str, begin: int = 0, end: int | None = None) -> str:
    """Ein Teil der Mitschrift fuer das Modell: ohne Uhrzeiten, genannte Tage mit Datum"""
    lines = []
    day = next((day for line in reversed(record[:begin].splitlines()) if (day := headed_day(line))), None)  # Die Ueberschrift kann vor dem Teil stehen.
    shown = None
    for line in record[begin:end].splitlines():
        if line.startswith("## "):
            day = headed_day(line)
        elif line.strip():
            if day and day != shown:
                lines.append(f"[{day_name(day)}]")
                shown = day
            said = _SAID.match(line)
            rest = line[said.end() :] if said else line
            named = _named_days(rest, day) if day and said and said[2] == USER else ""
            lines.append(f"{'Nutzer' if said[2] == USER else 'Agent'}: {rest}{named}" if said else line)
    return "\n".join(lines)


_LINE = re.compile(r"^[\s*•–-]*(NEU|ERSETZE|STREICHE|ANDERES|NICHTS)\b[\s*:]*(.*)$")
_SECTION = "Kernpunkte?|Entscheidung(?:en)?|Aufgaben?|Offene Fragen?"
_TITLED = re.compile(rf"^[\s*\[#]*({_SECTION})[\s*\]]*(?::[\s*]*(.*))?$", re.IGNORECASE)
_NAMED = re.compile(rf"[\s*\[]*({_SECTION})[\s*]*(?:[:\]]|\s[–-]\s)[\s*:]*(.*)", re.IGNORECASE)
_NOTHING = re.compile(r"\W*(keine?|nichts)\b.{0,40}\b(neue[ns]?|offenen?|weiteren?|bekannt|vorhanden)\b", re.IGNORECASE)
_REPLACED = re.compile(r"(\d+)\s*(?:\[[^\]]*\])?\s*[:.)][\s*]*(?:\[[^\]]*\]\s*)?(.+)")

# Nur die Nummern am Anfang. Haengt das Modell den Wortlaut an, steht darin vielleicht „am 24.12.“.
_NUMBERS = re.compile(r"(?:(?:Nr\.?|Nummern?|Punkte?)\s*)?\d+\.?(?:\s*(?:,|und|&)\s*(?:(?:Nr\.?|Nummer|Punkt)\s*)?\d+\.?)*", re.IGNORECASE)


def parse_edits(text: str, points: list[Point]) -> list[Edit]:
    """Aenderungen aus der Antwort des Modells lesen. Es haelt sich nicht immer genau an die Form."""
    edits, section = [], ""
    for line in text.splitlines():
        if order := _LINE.match(line):
            word, rest, section = order[1], order[2].strip("* "), ""
            if word == "NEU":
                named = _NAMED.match(rest)  # Fehlt der Abschnitt, gehoert alles zum Punkt, auch was vor einem Doppelpunkt steht: „um 10:30 Uhr“
                wording = (named[2] if named else rest).strip("* ")
                if wording and not _NOTHING.match(wording):
                    edits.append(Edit(None, wording, _section(named[1]) if named else SECTIONS[0]))
            elif word == "ERSETZE" and (replaced := _REPLACED.match(rest)) and 0 < int(replaced[1]) <= len(points):
                edits.append(Edit(points[int(replaced[1]) - 1], replaced[2]))
            elif word == "STREICHE":
                numbers = [int(number) for number in re.findall(r"\d+", named[0])] if (named := _NUMBERS.match(rest)) else []
                edits += [Edit(points[number - 1]) for number in numbers if 0 < number <= len(points)]
        elif titled := _TITLED.match(line):
            section = _section(titled[1])
            if titled[2]:
                edits.append(Edit(None, titled[2], section))
        elif section and (item := re.match(r"\s*[-*•–]\s+(.+)", line)):
            edits.append(Edit(None, item[1], section))
    return edits


def _section(name: str) -> str:
    return next(section for section in SECTIONS if section.lower().startswith(name.lower()))
