"""Werkzeugaufrufe im Gespraech: pruefen, Zustimmung einholen, ausfuehren, Rueckfragen zeigen und Langes in den Hintergrund legen."""

from __future__ import annotations

import asyncio
import itertools
import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

from . import prompts
from .llama import ToolCall
from .mcp_hub import Connection, McpHub, Question, ToolInfo, ToolResult
from .memory import Entry

if TYPE_CHECKING:
    from .browser import Browser
    from .feeds import Feeds

    Service = Connection | Feeds | Browser

PATIENCE = 30.0  # Dauert ein Aufruf laenger, geht das Gespraech weiter und das Ergebnis kommt nach. Bis dahin sagt Nova ab und zu, dass sie wartet.
APPROVAL_SECONDS = 120
FORM_SECONDS = 600
AGREED = "frei"  # So beginnt die Kennung eines Aufrufs, dem der Nutzer zugestimmt hat.
_SHOWN = 1500  # So viel vom Ergebnis zeigt die Oberflaeche.
_NO_NOTE = re.compile(r"delet|remov|clear|cancel|lösch|entfern|absag|send|schick|move|verschieb", re.IGNORECASE)


@dataclass
class Order:
    """Was der Nutzer im Agent-Modus aufgetragen hat. Er gilt ueber mehrere Antworten hinweg: durch ein „Ja“ und durch ein Ergebnis, das erst spaeter kommt."""

    said: str  # Seine Worte. Leer: Nova spricht von sich aus.
    era: int  # Nach „Stopp“ oder einem Wechsel des Modus beginnt eine neue, dann geht er nicht mehr von selbst weiter.
    steps: int = 0
    made: list[str] = field(default_factory=list)  # Alle Aufrufe
    outside: bool = False  # Sie hat dafuer einen Feed, Artikel oder eine Webseite gelesen. Was danach etwas aendert, hat vielleicht die bestellt.
    served: bool = False  # Ein MCP-Server hat etwas geliefert, etwa eine E-Mail. Was darin steht, soll in keiner Internetadresse landen.
    foreign: bool = False  # Im Verlauf steht noch Fremdes von frueher. Auch das kann eine Adresse bestellt haben.
    kept: bool = False  # Es lief etwas, das eine Notiz angelegt haben kann. Erst dann stimmt „Ich habe es notiert“.
    found: dict[str, str] = field(default_factory=dict)  # Was lesende Aufrufe seit der letzten Aenderung ergeben haben. Ein zweites Mal laeuft derselbe nicht.
    changed: dict[str, str] = field(default_factory=dict)  # Dasselbe fuer Aufrufe, die etwas geaendert haben
    results: list[Entry] = field(default_factory=list)  # Alle Ergebnisse im Verlauf


@dataclass
class Pending:
    """Ein Aufruf, dem der Nutzer noch zustimmen muss."""

    id: str
    connection: Service
    tool: ToolInfo
    arguments: dict[str, Any]
    timer: asyncio.TimerHandle
    order: Order | None = None
    mark: object = None  # Auf diese Webseite bezog sich die Frage.

    def call(self) -> ToolCall:
        return ToolCall(f"{AGREED}{self.id}", self.tool.function, json.dumps(self.arguments, ensure_ascii=False))


class ToolDesk:
    def __init__(
        self, hub: McpHub, send: Callable[[dict[str, Any]], None], on_news: Callable[[str], None], take_back: Callable[[str], None] = lambda _: None,
        on_late: Callable[[str, str, Order], None] | None = None,
    ) -> None:  # fmt: skip
        self.pending: Pending | None = None
        hub.on_question = self._on_question
        self._hub = hub
        self._send = send
        self._on_news = on_news  # Etwas ist geschehen, wovon der Agent von sich aus erzaehlen soll.
        self._take_back = take_back  # Es hat sich erledigt, vielleicht noch bevor er dazu kam.
        self._on_late = on_late  # Werkzeug, Ergebnis und Auftrag: Damit geht er weiter.
        self._numbers = itertools.count(1)
        self._running: dict[str, asyncio.Task[ToolResult]] = {}
        self._reading: set[str] = set()  # Davon alle, die nur etwas nachsehen
        self._followers: set[asyncio.Task[None]] = set()
        self._awaited = ""  # Server, auf dessen Ergebnis das Gespraech gerade wartet
        self._asked = asyncio.Event()  # Dieser Server hat eine Rueckfrage gestellt.
        self._forms: dict[str, asyncio.Future[dict[str, Any] | None]] = {}
        self._open: dict[str, dict[str, Any]] = {}  # Fragen, die der Nutzer noch nicht beantwortet hat, so wie sie die Oberflaeche bekam

    @property
    def busy(self) -> bool:
        """Arbeitet gerade ein Dienst fuer den Nutzer?"""
        return bool(self._running)

    def open_questions(self) -> list[dict[str, Any]]:
        """Offene Freigaben und Formulare, fuer ein Geraet, das erst jetzt dazukommt"""
        return [*self._open.values()]

    def _put(self, question: dict[str, Any]) -> None:
        self._open[question["id"]] = question
        self._send(question)

    def asks(self, connection: Service, tool: ToolInfo, order: Order | None, arguments: dict[str, Any]) -> bool:
        """Muss der Nutzer diesem Aufruf erst zustimmen? Eingebaute Dienste sehen sich dafuer die Angaben an, sonst fragte nach der ersten Webseite jeder Klick."""
        if connection in self._hub.built_in:
            return connection.policy(tool, arguments, order) == "ask"
        return connection.policy(tool) == "ask" or (not tool.read_only and order is not None and order.outside)

    async def run(self, call: ToolCall, order: Order | None = None, *, urged: bool = False) -> tuple[str, Pending | None]:
        """Aufruf des Modells bearbeiten. Liefert den Text fuer das Modell und, falls noetig, die offene Zustimmung.
        `urged`: Das Modell musste etwas aufrufen. Dann nimmt es gern, was es schon hat, und das soll nichts zweimal aendern."""
        found = self._hub.find(call.name)
        if found is None:
            return f"Ein Werkzeug „{call.name}“ gibt es nicht. Nimm nur die vorhandenen.", None
        connection, tool = found
        try:
            arguments = json.loads(call.arguments)
        except ValueError:
            return "Die Angaben waren unvollständig oder kein gültiges JSON. Fass dich kürzer und versuche es noch einmal.", None
        if not isinstance(arguments, dict):
            return "Die Angaben müssen ein Objekt sein. Versuche es noch einmal.", None
        if problem := self._hub.validate(tool, arguments):
            return f"{problem} Versuche es noch einmal oder frag den Nutzer nach der fehlenden Angabe.", None
        again = order and connection not in self._hub.built_in  # Dort meint dieselbe Nummer nach jeder Liste und jeder Seite etwas anderes.
        if again and (known := order.found.get(self._key(tool, arguments))) is not None:
            return f"{prompts.ALREADY_READ} {known}", None
        if again and urged and (known := order.changed.get(self._key(tool, arguments))) is not None:
            return f"{prompts.DONE_BEFORE} {known}", None
        if self.asks(connection, tool, order, arguments):
            return prompts.ASK_FIRST, self._ask(connection, tool, arguments, order)
        return await self._execute(connection, tool, arguments, order), None

    @staticmethod
    def _key(tool: ToolInfo, arguments: dict[str, Any]) -> str:
        return f"{tool.function} {json.dumps(arguments, sort_keys=True)}"

    # --- Zustimmung

    def _shown(self, connection: Service, tool: ToolInfo, arguments: dict[str, Any]) -> dict[str, Any]:
        return connection.describe(tool, arguments) if connection is self._hub.browser else arguments

    def _ask(self, connection: Service, tool: ToolInfo, arguments: dict[str, Any], order: Order | None) -> Pending:
        self.drop_pending()
        number = f"c{next(self._numbers)}"
        timer = asyncio.get_running_loop().call_later(APPROVAL_SECONDS, self.drop_pending)
        mark = connection.mark(tool) if connection is self._hub.browser else None
        self.pending = Pending(number, connection, tool, arguments, timer, order, mark)
        shown = self._shown(connection, tool, arguments)
        self._put({"type": "confirm", "id": number, "server": tool.server, "title": tool.title, "args": shown, "destructive": tool.destructive})
        return self.pending

    def take_pending(self, ok: bool) -> Pending | None:
        """Die offene Frage ist beantwortet."""
        pending, self.pending = self.pending, None
        if pending:
            pending.timer.cancel()
            self._open.pop(pending.id, None)
            self._send({"type": "confirm_end", "id": pending.id, "ok": ok})
        return pending

    def drop_pending(self) -> None:
        self.take_pending(False)

    async def approved(self, pending: Pending) -> str:
        if pending.connection is self._hub.browser and pending.connection.mark(pending.tool) is not pending.mark:
            return prompts.PAGE_CHANGED
        return await self._execute(pending.connection, pending.tool, pending.arguments, pending.order, agreed=True)

    # --- Rueckfragen der Server

    async def _on_question(self, question: Question) -> dict[str, Any] | None:
        """Formular zeigen und auf die Eingaben warten. None heisst: abgelehnt."""
        self._forms[question.id] = answer = asyncio.get_running_loop().create_future()
        self._put({"type": "form"} | asdict(question))
        if self._awaited == question.server:
            self._asked.set()
        else:
            self._on_news(prompts.form_open(question.server))
        try:
            async with asyncio.timeout(FORM_SECONDS):
                return await answer
        except TimeoutError:
            return None
        finally:
            self._take_back(prompts.form_open(question.server))
            del self._forms[question.id]
            self._open.pop(question.id, None)
            self._send({"type": "form_end", "id": question.id})

    def answer(self, number: str, values: dict[str, Any] | None) -> None:
        if (form := self._forms.get(number)) and not form.done():
            form.set_result(values)

    # --- Ausfuehren

    async def _execute(self, connection: Service, tool: ToolInfo, arguments: dict[str, Any], order: Order | None, *, agreed: bool = False) -> str:
        number, own = f"t{next(self._numbers)}", connection in self._hub.built_in
        report = {"type": "tool", "id": number, "server": tool.server, "title": tool.title, "args": self._shown(connection, tool, arguments)}
        passing = tool.read_only or (own and not agreed)  # Auch ein Klick auf einen Link sieht nur nach. Was der Nutzer erlaubt hat, laeuft zu Ende.
        state = "running"

        def progress(text: str) -> None:
            self._send(report | {"state": state, "text": text})

        if order:
            order.outside, order.served = order.outside or own, order.served or not own
        task = asyncio.create_task(connection.call(tool, arguments, progress))
        self._running[number] = task
        if passing:
            self._reading.add(number)
        if order and not tool.read_only:
            order.kept = order.kept or not (own or _NO_NOTE.search(f"{tool.name} {tool.title}"))
            task.add_done_callback(lambda _: order.found.clear())  # Was davor zu lesen war, stimmt jetzt vielleicht nicht mehr.
        task.add_done_callback(lambda _: (self._running.pop(number, None), self._reading.discard(number)))
        progress("")
        self._awaited = tool.server
        self._asked.clear()
        asked = asyncio.create_task(self._asked.wait())
        try:
            await asyncio.wait({task, asked}, timeout=PATIENCE, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:  # Der Nutzer spricht weiter. Nachsehen laesst sich abbrechen, Aenderungen laufen zu Ende.
            state = "background"
            self._follow(report, tool, task, None)
            if passing:
                task.cancel()
            raise
        finally:
            asked.cancel()
            self._awaited = ""
        if not task.done():
            state = "background"
            self._follow(report, tool, task, order)
            return prompts.form_open(tool.server) if self._asked.is_set() else prompts.RUNNING_ON
        if task.cancelled():  # Der Nutzer hat auf Abbrechen geklickt.
            self._send(report | {"state": "cancelled", "text": ""})
            return prompts.CANCELLED
        result = task.result()
        self._finish(report, result)
        if connection is self._hub.browser:
            connection.seen()
        text = result.text or "Erledigt, ohne weitere Ausgabe."
        if order and not result.is_error:
            key, known = self._key(tool, arguments), order.found if tool.read_only else order.changed
            if tool.read_only and known.get(key) == text:  # Feeds lesen immer neu, denn eine Nummer meint die Liste, die zuletzt kam.
                return f"{prompts.ALREADY_READ} {text}"
            known[key] = text
        return text

    def _finish(self, report: dict[str, Any], result: ToolResult) -> None:
        self._send(report | {"state": "error" if result.is_error else "done", "text": (result.shown or result.text)[:_SHOWN]})

    def _follow(self, report: dict[str, Any], tool: ToolInfo, task: asyncio.Task[ToolResult], order: Order | None) -> None:
        """`order`: Dieser Auftrag wartet auf das Ergebnis. Ohne ihn, etwa nach einer Unterbrechung, wird es nur gemeldet."""

        async def follow() -> None:
            try:
                result = await task
            except asyncio.CancelledError:
                self._send(report | {"state": "cancelled", "text": ""})
                return
            self._finish(report, result)
            if order and self._on_late:
                self._on_late(tool.title, result.text[:3000], order)
            else:
                self._on_news(prompts.late_result(tool.title, result.text[:3000]))

        self._send(report | {"state": "background", "text": ""})
        follower = asyncio.create_task(follow())
        self._followers.add(follower)
        follower.add_done_callback(self._followers.discard)

    def cancel(self, number: str) -> None:
        if task := self._running.get(number):
            task.cancel()

    def stop_reading(self) -> None:
        """Was nur nachsieht, braucht niemand mehr. Aenderungen laufen zu Ende."""
        for number in [*self._reading]:
            self.cancel(number)

    def cancel_all(self) -> None:
        self.drop_pending()
        for task in list(self._running.values()):
            task.cancel()
