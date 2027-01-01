"""Steuert das Gespraech: wann zugehoert, geantwortet und abgebrochen wird.

Alles laeuft in einer Ereignisschleife. Den Takt gibt das Mikrofon vor: alle 32 ms ein Fenster. Sobald der Nutzer kurz schweigt,
entsteht heimlich eine Antwort. Sie wird erst hoerbar, wenn er wirklich fertig ist, und verworfen, wenn er weiterspricht.

Das Gespraech kann von einem Geraet zum anderen wandern. Welches gerade Mikrofon und Stimme hat, weiss clients.py.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import itertools
import json
import logging
import random
import re
import time
from collections import deque
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np

from . import chimes, echo, heat, prompts, reminders, screen, turns
from .bell import TOOLS as BELL_TOOLS
from .bell import Bell, wants_more
from .browser import given
from .camera import Camera, Part, Picture, Source
from .clients import GRACE, PC, STANDBY, App, Clients
from .ears import FRAME, FRAME_SECONDS, SAMPLE_RATE, Ears
from .llama import (
    ANSWER,
    CONTEXT,
    MUSE_CONTEXT,
    Llama,
    ModelError,
    Pace,
    Refused,
    ToolCall,
    ToolStart,
    Unloaded,
    Usage,
    muse,
)
from .mcp_hub import McpHub
from .memory import CHARS_PER_TOKEN, Entry, Memory, last_screen
from .notebook import Notebook
from .reply import Reply, Send
from .secretary import TOOLS, Secretary
from .settings import Mode, Model, Settings
from .sounds import LAUGH_WITHIN, Moment, Sounds
from .speakable import Chunker
from .tools import AGREED, Order, ToolDesk
from .transcript import Transcript
from .tts import JETTE, RATE, VOICES, Speaker, has_recordings, pause, recording

log = logging.getLogger("agent.dialog")

type Beginning = tuple[dict[str, Any], list[dict[str, Any]]]  # Anweisungen und Werkzeuge. Damit beginnt jede Anfrage.

# Fenster zu 32 ms
PAUSE = 3  # Ab so viel Stille wird der Text geschrieben und heimlich geantwortet.
TONE_AT = 6  # Dann wird der Tonfall beurteilt.
SHORTEST = 5  # Kuerzer ist kein Wort. Aus einem Knacken wuerde die Texterkennung sonst gern „Ja.“ machen.
PRE_ROLL = 12  # So viel Ton vor dem ersten erkannten Laut gehoert noch dazu.
DRAFT_EVERY = 10
FIRST_DRAFT = 7  # Spricht der Agent gerade, zaehlt jede Zehntelsekunde: Ein „Stopp“ ist schon nach 0,2 s zu erkennen.
ECHO_LEARNS = 94  # Drei Sekunden: So lange muss der Agent sprechen, bis der Echo-Filter des Browsers ihn sicher unterdrueckt.
LONG_PART = 310  # Nach 10 s wird an der naechsten Pause ein Stueck abgeschlossen,
FULL_PART = 875  # nach 28 s auch ohne Pause. Mehr verarbeitet die Spracherkennung nicht am Stueck.
KEEP_VOICE = 0.4  # Wer schon spricht, wird leichter weiter als Stimme erkannt.

UNHEARD = 0.7  # Sekunden: Wer so frueh dazwischenspricht, setzt meist nur seinen eigenen Satz fort.
MEMORY_TOKENS, KEEP_TOKENS = 10_000, 4_000
MAX_IMAGES, KEEP_IMAGES = 6, 3
MUSE_IMAGES = 16, 4  # Dasselbe fuer Muse. Nach jedem Aufraeumen liest es alles neu, also seltener. Ein Bild sind bei ihm bis zu 290 Token.
_SIGHTED: dict[Mode, Source] = {"vision": "camera", "screen": "screen"}
_NOTHING = {"source": None, "state": "lost"}  # Es ist nichts freigegeben.
_NO_SCREEN = "Nova sieht deinen Bildschirm nicht. Wähle ein Fenster oder einen Monitor aus."
_NO_CAMERA = "Es kommt kein Kamerabild an. Bitte prüfe, ob die Kamera ausgewählt und freigegeben ist."
_NO_APP = "Öffne Nova am Handy, damit sie durch die Kamera sieht."
_NO_PHONE = "Das Handy ist gerade nicht verbunden. Hole das Gespräch hierher, oder hebe „Stumm“ am Handy auf."
_NOT_BACK = "Das Gerät mit dem Ton kam nicht wieder. Das Gespräch ist zu Ende."
_COVERED = "Du bekommst gerade kein Kamerabild. Es kommt erst wieder, wenn der Nutzer die App am Handy öffnet"  # Ohne das beschrieb Gemma alte Bilder.
_GONE = "Das gibt es am PC nicht mehr. Wähle etwas anderes."
_UNSEEN: dict[screen.State, str] = {  # Das erfaehrt das Sprachmodell statt eines Bilds.
    "live": "Vom Bildschirm ist noch kein Bild da, du siehst ihn noch nicht",
    "minimized": "Das freigegebene Fenster ist gerade minimiert, du siehst es nicht",
    "locked": "Der PC ist gerade gesperrt, du siehst den Bildschirm nicht",
    "lost": "Gerade ist kein Fenster und kein Monitor freigegeben, du siehst den Bildschirm nicht",
}
ALONE = 5 * 60  # Sekunden: So lange gilt eine Freigabe, ohne dass ein Gespraech laeuft.
FIRST_PICTURE = 2.5  # So lange wartet ein getippter Satz, der das Gespraech erst startet, auf ein Bild.
CALM = 1.0  # Kommt so lange kein neues Bild, steht der Bildschirm still.
LOOK_EVERY = 3.0  # Sekunden: So oft wird in Ruhe hoechstens ein neues Bild eingelesen.
MUSE_LOOKS_EVERY = 20.0  # Muse braucht fuer eines 6 bis 9 s. Vor bewegter Kamera rechnete es sonst ununterbrochen.
CAMERA_STARTS = 5.0  # So lange darf es bis zum ersten Kamerabild dauern.
CAMERA_STALLS = 5.0  # Kommt so lange keins mehr, gilt das letzte nicht mehr. Sonst sind es zwei je Sekunde.
DROWSY, DOZING = 120.0, 600.0  # Sekunden ohne ein Wort: Danach wird kein Bild mehr im Voraus eingelesen. DROWSY gilt, wenn das Mikrofon stumm ist.
MAX_ROUNDS = 6  # Werkzeugaufrufe je Antwort
MAX_STEPS = 30  # So viele Aufrufe darf ein Auftrag im Agent-Modus haben.
STUCK = 3  # So viele Runden nacheinander darf er dabei nur wiederholen, was er schon weiss.
SHORT = 300  # Zeichen: So viel bleibt von aelteren Ergebnissen eines Auftrags, wenn der Platz knapp wird.
WATCH = 0.5  # Sekunden: So oft wird nachgesehen, ob es schon zu lange still ist.
SILENT, SILENT_AGAIN = 8.0, 20.0  # Sekunden Stille mitten in einem Auftrag, bis Nova sagt, dass sie noch dabei ist, und der Abstand zum naechsten Mal
COOLING = 2.0  # Sekunden: So oft wird gemessen, waehrend ein Auftrag auf den Prozessor wartet.
PACE_EVERY = 0.25  # Sekunden: So oft bekommt die Anzeige hoechstens neue Zahlen.
_HISTORY = ".verlauf.jsonl"  # Im Ordner des Notizbuchs
BEAT = 0.25  # Sekunden: In diesem Takt geschieht alles, was auf Ruhe wartet.
CLICKS = 0.3  # Sekunden: Wer sich durch die Modi klickt, laedt damit nicht jedes Mal ein Modell.
HOLD = 10.0  # Sekunden: So lange nach einem Abriss wartet eine Antwort auf das Geraet mit dem Ton. Der Wechsel vom WLAN ins VPN dauert meist weniger.
UNLOAD_AFTER = 15 * 60  # Sekunden ohne Gespraech
MUSE_PAST = 3_000  # So viele Token vom bisherigen Gespraech liest Muse beim Laden. Je 1.000 dauern 9 s.
READINGS = 5  # So oft beginnt das Lesen beim Laden hoechstens von vorn, wenn sich unterdessen etwas aendert.
RESTARTS = 3

_CUT = " … (gekürzt)"
_LEFT_OPEN = (prompts.ASK_FIRST, prompts.RUNNING_ON, "Der Dienst ")  # So beginnen Ergebnisse, nach denen erst einmal nichts weitergeht.

_AWAKE, _NORMAL = 0x80000001, 0x80000000  # SetThreadExecutionState: Der Laptop schlaeft waehrend des Gespraechs nicht ein.


@dataclass
class Speech:
    """Was der Nutzer gerade sagt, vom ersten Laut bis der Agent antworten darf."""

    turn: int
    frames: list[np.ndarray]
    voiced: int
    last_voice: float
    over: Reply | None = None  # In diese Antwort spricht er hinein. Noch ist offen, ob er sie unterbrechen will.
    parts: list[str] = field(default_factory=list)  # Text schon abgeschlossener Stuecke
    part: str = ""  # Text des laufenden Stuecks, sobald eine Pause da war
    silent: int = 0
    run: int = 0  # Fenster mit Stimme am Stueck
    version: int = 0  # Steigt, sobald er weiterspricht. Aeltere Ergebnisse gelten dann nicht mehr.
    tone: float | None = None
    drafted: int = 0
    nodded: int = 0
    interrupted: bool = False
    text: str = ""  # Vollstaendiger Text. Leer, solange er noch spricht.
    wait: float = 0.0
    reply: Reply | None = None  # Die heimliche Antwort
    frame: int | None = None  # Nummer des Kamerabilds, das zu diesem Satz gehoert
    typed: bool = False
    heard_ms: int = 0  # Dauer der Spracherkennung
    merry: bool = False  # Er hat nur gelacht und nichts gesagt.


def _join(parts: list[str]) -> str:
    """Stuecke eines Satzes verbinden. Auslassungspunkte in der Mitte entstehen nur durch die Pause."""
    parts = [part for part in parts if part]
    return " ".join([re.sub(r"\s*(\.\.\.|…)$", "", part) for part in parts[:-1]] + parts[-1:])


class Dialog:
    def __init__(self, hub: McpHub, send: Send, play: Any, notes: Path, clients: Clients) -> None:
        self.hub = hub
        self.clients = clients
        clients.on_lost, clients.on_back, clients.on_over = self.lost_sound, self._on_back, lambda: self._spawn(self.stop(_NOT_BACK))
        self.settings = Settings.load()
        self.phase, self.detail = "off", ""
        self.running = False
        self._history = notes / _HISTORY
        self.transcript = Transcript(self._history if self.settings.keep else None)

        self._outlet = send
        self._play = play
        self._memory = Memory()
        self._camera = Camera()
        self._ears = Ears()
        self._speaker = Speaker(lambda text: self._notice("warn", text))
        self._sounds = Sounds()
        self._cheerful = False  # Beim letzten Mal hat er gelacht, ohne dass es im Verlauf steht.
        self._models: dict[Model, Llama] = {"gemma": Llama(self._on_crash, self._on_pace), "muse": Llama(self._on_crash, self._on_muse_pace, muse())}
        self._llama = self._models[self.settings.model]  # Das gewaehlte. Nur dieses eine ist geladen.
        self._fetching: asyncio.Task[None] | None = None  # Laedt und liest gerade.
        self._coming: Model | None = None  # Dieses Modell startet gerade.
        self._learning = False  # Gemma liest nach dem Laden den Verlauf.
        self._broken = False  # Das geladene Modell ist abgestuerzt oder haengt.
        self._failed = ""  # Warum Gemma fuer Muse einspringt, als Satz fuer den Nutzer
        self._known: Beginning | None = None  # Damit beginnt, was Muse schon eingelesen hat.
        self._muse_from = self._muse_sees = 0  # Ab diesen Runden bekommt Muse den Verlauf und die Bilder darin.
        self._met_muse = False  # Muse war schon dran.
        self._share, self._part = 0, 100  # So viel Prozent hat Muse gelesen, und so viel macht aus, was es gerade liest.
        self._told = self.model_state()  # Das weiss die Oberflaeche.
        self._paced = {False: ("", 0.0), True: ("", 0.0)}  # Zuletzt gezeigter Zustand und Zeitpunkt, `True` fuer Schreibarbeiten
        self._news: deque[str] = deque()  # Hinweise, ueber die der Agent von sich aus spricht
        self._late: deque[tuple[str, str, Order]] = deque()  # Spaete Ergebnisse, mit denen ein Auftrag weitergeht: Werkzeug, Text, Auftrag
        self._cooling = False  # Ein Auftrag wartet, bis der Prozessor abgekuehlt ist.
        self._era = 0  # Steigt, wenn kein Auftrag mehr von selbst weitergehen soll.
        self._desk = ToolDesk(hub, self._send, self._news.append, self._take_back, self._on_late)
        self.secretary = Secretary(Notebook(notes), self.transcript, self._write_beside, self._send, self._news.append, self._choice)
        self.secretary.articles = lambda: sorted((article for service in hub.built_in for article in service.read), key=lambda article: article.at)
        self.bell = Bell(notes / reminders.FILE, self, self._send)
        self.bell.settle_cards(self.transcript.items)
        self.open_page: Callable[[], None] = lambda: None  # Oeffnet die Oberflaeche, falls sie gerade nirgends offen ist.
        self._notebook = self.secretary.overview()  # Was das Modell vom Notizbuch weiss. Aendert sich nur, wenn ohnehin alles neu eingelesen wird.

        self._loading = asyncio.Lock()
        self._starting: asyncio.Task[None] | None = None
        self._waiting: Speech | None = None  # Getippt, waehrend noch geladen wird
        self._senses: asyncio.Task[None] | None = None  # Laedt Ohren und Stimme.
        self._senses_loaded = False
        self._tasks: set[asyncio.Task[Any]] = set()
        self._turns, self._numbers = itertools.count(self.transcript.last("turn") + 1), itertools.count(self.transcript.last("id") + 1)
        self._speech: Speech | None = None
        self._reply: Reply | None = None
        self._sighted = asyncio.Event()  # Das erste Bild ist da, oder es kommt keins.
        self._pictured_at = 0.0
        self._flushing: Reply | None = None  # Abgebrochene Antwort, deren genaues Ende der Browser noch meldet
        self._settling: asyncio.Task[None] | None = None  # Letzte noch laufende Aenderung am Gedaechtnis
        self._drafting = False
        self._spoke = ""  # Die letzte Antwort ganz, auch wenn der Nutzer sie unterbrochen hat

        self._mic_on = False
        self.muted = False  # So steht das Mikrofon, wie das Geraet mit dem Ton es zuletzt gemeldet hat.
        self._hush = False  # Es soll stumm sein. Das erfaehrt das Geraet mit dem Ton, sobald es wieder da ist.
        self._there = asyncio.Event()  # Es ist da.
        self._there.set()
        self._lost_at = 0.0  # Seitdem fehlt es.
        self._still = False  # Verbunden ist es, aber es muss gerade schweigen.
        self._said_at = 0.0  # Da endete zuletzt etwas, das er oder der Agent gesagt hat, oder jemand hat das Mikrofon geschaltet.
        self._spoken = True  # Seit das Mikrofon offen ist, hat er etwas gesagt.
        self._leaving: asyncio.Task[None] | None = None  # Verabschiedet sich, weil lange niemand etwas gesagt hat.
        self._learned = 0  # Fenster, in denen der Agent zu hoeren war, seit der Echo-Filter neu ist
        self._heard_itself = 0  # So oft kam die eigene Stimme ueber das Mikrofon zurueck.
        self._rest = np.zeros(0, np.float32)
        self._ring: deque[np.ndarray] = deque(maxlen=PRE_ROLL)
        self._levels: deque[float] = deque(maxlen=10)

        self._seen: Picture | None = None
        self._looking: asyncio.Task[None] | None = None
        self._looked_at = 0.0
        self._camera_since = 0.0
        self._blind_noted = False
        self._shared: screen.Share | None = None  # Das freigegebene Fenster oder der Monitor. Haengt an keinem Geraet.
        self._shared_at = 0.0
        self._shots = time.time_ns() // 1_000_000  # Nummern der Bilder davon, weit ueber denen der Seiten und nach einem Neustart nie noch einmal dieselben
        self.sight: dict[str, Any] = _NOTHING  # Was davon gerade zu sehen ist

        self._slack = 0.0  # Zusaetzliche Wartezeit, wenn der Agent dem Nutzer zuletzt ins Wort gefallen ist.
        self._echoes = 0  # Davon als Text erkannt, abzueglich echter Einwuerfe. Ab zwei wird der Agent vorsichtiger.
        self._unanswered = 0
        self._quiet_since = 0.0
        self._last_time: datetime | None = None
        self._stopped_at = 0.0
        self._crashes: deque[float] = deque(maxlen=RESTARTS)
        self._cold = False  # Anweisungen oder Verlauf haben sich geaendert und muessen neu eingelesen werden.
        self._read_on = date.today()  # Von diesem Tag ist, was Gemma eingelesen hat. Das Datum steht in den Anweisungen.

    # --- Verbindung zur Oberflaeche -------------------------------------------

    def _send(self, message: dict[str, Any], sound: np.ndarray | None = None) -> None:
        said = self.transcript.apply(message)
        self._outlet(message, sound)
        if said:
            self.secretary.listen(said)

    def _notice(self, level: str, text: str) -> None:
        self._send({"type": "notice", "level": level, "text": text})

    def _on_pace(self, pace: Pace, model: str = "Gemma") -> None:
        """Zahlen fuer die Anzeige. Ein neuer Zustand geht sofort hinaus, alles andere in ruhigem Takt."""
        if not self.settings.tokens:
            return
        state, shown = self._paced[pace.aside]
        if pace.state == state and (state == "done" or self._now() - shown < PACE_EVERY):
            return
        self._paced[pace.aside] = pace.state, self._now()
        self._outlet({
            "type": "tokens", "lane": "aside" if pace.aside else "talk", "state": pace.state, "input": pace.prompt, "fresh": pace.fresh, "read": pace.read,
            "output": pace.written, "rate": round(pace.rate, 1), "work": self.secretary.writing if pace.aside else "", "model": model,
        })  # fmt: skip

    def _set_phase(self, phase: str, detail: str = "") -> None:
        if (phase, detail) != (self.phase, self.detail):
            log.info("Zustand %s %s", phase, detail)
            self.phase, self.detail = phase, detail
            self._send({"type": "phase", "phase": phase, "detail": detail})

    def _refresh(self) -> None:
        """Zustand aus der Lage ableiten."""
        if not self.running:
            return
        if self._reply and self._reply.audible:
            self._set_phase("speaking")
        elif self._speech and not self._speech.over:
            self._set_phase("hearing")
        elif self._reply:
            self._set_phase("thinking")
        else:
            self._set_phase("listening")

    def _spawn(self, work: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._ended)
        return task

    def _ended(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()):
            self._report(error)

    def _report(self, error: BaseException) -> None:
        log.error("Unerwarteter Fehler", exc_info=error)
        self._notice("error", "Da ist etwas schiefgegangen. Einzelheiten stehen am PC in logs/agent.log.")

    async def handle(self, message: dict[str, Any], device: str = PC) -> None:
        """Nachricht von `device`. Unbekanntes und Unpassendes wird uebergangen."""
        match message:
            case {"type": "start"}:
                self._bring_sound(device)  # Sofort, denn gleich danach meldet dieses Geraet vielleicht schon sein Mikrofon.
                self._spawn(self.start())
            case {"type": "stop"}:
                await self.stop()
            case {"type": "mode", "mode": ("voice" | "vision" | "screen" | "mcp") as mode}:
                self.set_mode(mode, device)
            case {"type": "mic", "on": bool(on)}:
                if message.get("still"):  # Dort klingelt das Telefon, oder eine andere App spielt etwas ab. Wie bei einem Abriss wartet alles so lange.
                    self.lost_sound(still=True)
                else:
                    if not self._there.is_set():
                        self._on_back()
                    self._on_mic(on, fresh=bool(message.get("fresh")))
                self._tell_muted(not on)
            case {"type": "mute", "on": bool(on)}:
                self._ask_to_mute(on)
            case {"type": "text", "text": str(text)} if text.strip():
                self._spawn(self._on_text(text.strip()[:4000], device))
            case {"type": "interrupt"}:
                self._cut()
                self._end_orders()
                self.bell.wake()
            case {"type": "played" | "flushed" as kind, "id": int(number), "samples": int(samples)}:
                self._on_played(number, samples, kind == "flushed")
            case {"type": "confirm", "id": str(number), "ok": bool(ok)}:
                self._on_confirm(number, ok)
            case {"type": "answer", "id": str(number), "values": dict() | None as values}:
                self._desk.answer(number, values)
            case {"type": "cancel_tool", "id": str(number)}:
                self._desk.cancel(number)
            case {"type": "settings", "values": dict(values)}:
                self._on_settings(values)
            case {"type": "view", "on": False}:
                self.on_view(False)
            case {"type": "share", "source": None | str() as source}:
                self.share(source)
            case {"type": "preview", "voice": str(voice)} if voice in VOICES:
                self._spawn(self._preview(voice, device))
            case {"type": "forget"}:
                self._forget_all()
            case {"type": "notes_end"}:
                self.secretary.end()
            case {"type": "bell", "action": ("done" | "later" | "read" | "talk") as action, "id": str(number)}:
                at = message.get("at")
                self.bell.act(action, number, str(message.get("later", "")), device, at if isinstance(at, int) else None)
            case {"type": "audition", "kind": ("signal" | "melody") as kind}:
                self.bell.audition(kind, device)

    def open_questions(self) -> list[dict[str, Any]]:
        return self._desk.open_questions()

    def spans(self) -> list[dict[str, Any]]:
        """Was von der laufenden Antwort schon als Ton hinausging"""
        return self._reply.spans() if self._reply and self._reply.audible else []

    # --- Wer hat den Ton? ---------------------------------------------------------

    def _bring_sound(self, device: str) -> None:
        """Dieses Geraet soll Mikrofon und Stimme bekommen. Der letzte Klick gilt, auch waehrend noch geladen wird."""
        if device == self.clients.holder:
            return
        self._hush = False
        self.bell.parted(self.clients.holder, device)
        if self.running:
            self.hand_over(device)
        else:
            self.clients.give(device)

    def hand_over(self, device: str) -> None:
        """Mikrofon und Stimme wechseln das Geraet, das Gespraech geht weiter. War von einer Antwort selbst noch nichts zu hoeren, kommt sie dort heraus."""
        again = self._leave_off()
        films = self.settings.mode == "vision"  # Den Bildschirm nimmt der PC selbst auf, daran aendert sich nichts.
        if films:
            self._send(self._camera_state() | {"on": False})
        self.clients.give(device)
        self._tell_muted(False)  # Stumm war das alte, das neue meldet sich gleich selbst. Vor dem Wechsel uebergaenge es die Seite, die den Ton noch hat.
        if again:
            self._let_out(again)
        self._on_mic(False, fresh=True)  # Ein angefangener Satz gilt als fertig. Erst jetzt, sonst kaeme die Antwort noch am alten Geraet heraus.
        self._said_at, self._spoken = self._now(), True
        if films:
            self.tell_camera()

    def lost_sound(self, still: bool = False) -> None:
        """Mikrofon und Stimme fehlen, weil die Verbindung weg ist oder das Geraet schweigen muss. So lange hoert niemand zu, und niemand hoert etwas."""
        if self._there.is_set():
            self._lost_at = self._now()
        self._there.clear()
        self._still = still
        self.bell.parted(self.clients.holder)
        if still and self._hush:  # Verbunden ist es ja. Erfuehre es das erst beim naechsten Druck dort, ginge das Mikrofon gleich wieder zu.
            self._hush = False
            self._send({"type": "mute", "on": True})
        self._leave_off()
        if reply := self._reply:
            reply.hold()
            self._let_out(reply)
        self._on_mic(False, fresh=True)
        self._refresh()

    def _leave_off(self) -> Reply | None:
        """Das Geraet mit dem Ton geht. Hoert der Nutzer dort schon die Antwort, bricht sie ab. War es erst „Ich sehe kurz nach“ oder noch gar nichts, faengt
        sie am naechsten von vorn an, denn er wartet noch darauf. Modell und Werkzeuge arbeiten unterdessen weiter. Liefert die Antwort, die dann noch heraus
        muss."""
        reply = self._reply
        if reply is None or not reply.audible:
            return None
        if reply.under_way():
            self._cut()  # Wie viel davon zu hoeren war, meldet das alte Geraet noch.
            return None
        reply.start_over()
        return reply

    def _on_back(self) -> None:
        self._there.set()
        if (reply := self._reply) and reply.written_off:
            reply.start_over()
            self._let_out(reply)
        now = self._now()
        self._quiet_since = now  # Vielleicht sagt es gleich, dass es schweigen muss. Eine Ansage wartet das ab.
        # So lange fort war es zuletzt stumm, auch wenn das hier niemand erfahren hat. Ist sein Mikrofon jetzt offen, will jemand reden.
        if now - self._lost_at > GRACE:
            self._said_at, self._spoken = now, False
        if self._hush:
            self._hush = False
            self._send({"type": "mute", "on": True})

    def _let_out(self, reply: Reply) -> None:
        """Die Antwort darf heraus, sobald jemand da ist, der sie hoert."""
        if self._there.is_set() and reply.flushed.is_set():
            reply.release()
            self._refresh()
        else:
            self._spawn(self._wait_for_the_sound(reply))

    async def _wait_for_the_sound(self, reply: Reply) -> None:
        """Kommt das Geraet nicht bald wieder, steht die Antwort wenigstens im Verlauf, und was der Nutzer aufgetragen hat, geschieht. War am alten doch schon
        etwas von ihr zu hoeren, bricht sie ab."""
        if not reply.flushed.is_set():
            await self._heard_out(reply)
            if self._reply is reply and reply.under_way():
                self._cut()
                return
        if not self._there.is_set():
            try:
                await asyncio.wait_for(self._there.wait(), max(0, self._lost_at + HOLD - self._now()))
            except TimeoutError:
                reply.leave_unheard()
        if self._reply is reply:
            reply.release()
            self._refresh()

    def _ask_to_mute(self, on: bool) -> None:
        """Stumm schaltet sich das Geraet mit dem Ton selbst und meldet das mit `mic`. Ist es gerade weg, erfaehrt es das, wenn es wiederkommt, aber nur „Stumm“:
        Ein Mikrofon, das Stunden nach dem Klick aufgeht, will niemand. Eines, das nur schweigen muss, holt sich auf „Stumm aufheben“ hin den Ton zurueck."""
        if self.clients.holder is None:
            return
        if self._there.is_set() or self._still:
            self._send({"type": "mute", "on": on})
        elif on:
            self._hush = True
            self._tell_muted(True)
        else:
            self._notice("warn", _NO_PHONE)

    def _tell_muted(self, on: bool) -> None:
        if on != self.muted:
            self.muted = on
            self._said_at, self._spoken = self._now(), on  # Wer nach Stunden „Stumm“ aufhebt, will jetzt reden. Die Stille davor zaehlt nicht.
            self._send({"type": "muted", "on": on})

    def _forgotten(self) -> bool:
        """Liegt da nur noch ein Handy herum? Am PC sitzt man oft lange, ohne etwas zu sagen. Wer stumm ist, schweigt mit Absicht, auch stundenlang, und ein Handy
        ohne Verbindung schaltet sich selbst stumm."""
        minutes = self.settings.idle_minutes
        if minutes == 0 or self.clients.holder in (None, PC) or self._desk.busy:
            return False
        waits = self.muted or not self._there.is_set()
        return self._now() - self._said_at > (STANDBY if waits else 60 * minutes)

    async def _take_leave(self) -> None:
        """Ein kurzer Ton sagt, dass Nova nicht mehr zuhoert. Wer genau jetzt noch etwas sagt oder sie stumm schaltet, behaelt sein Gespraech."""
        if not self._forgotten():
            return
        if self.muted or not self._there.is_set():  # Nach so langer Zeit stoerte der Ton nur, vielleicht mitten in der Nacht.
            await self.stop("Das Gespräch ist zu Ende, weil es einen Tag lang stumm war.")
            return
        over = self._spoken
        sound = chimes.farewell(over)
        self.hum(chimes.pcm(sound))
        await asyncio.sleep(len(sound) / RATE + 0.4)
        if not self._forgotten() or self._speech or self._reply:
            return
        if over:
            await self.stop(f"Das Gespräch ist zu Ende, weil {self.settings.idle_minutes} Minuten lang niemand etwas gesagt hat.")
        else:  # Das Mikrofon ging auf, und dann kam nichts: ein Druck in der Tasche, oder das Headset hat von selbst aufgelegt.
            self._said_at = self._now()
            self._ask_to_mute(True)

    def _take_back(self, note: str) -> None:
        """Das hat sich erledigt, bevor Nova davon erzaehlen konnte."""
        with contextlib.suppress(ValueError):
            self._news.remove(note)

    # --- Starten und stoppen ----------------------------------------------------

    # Es ist nie mehr als ein Sprachmodell geladen, das des gewaehlten Modus. Start, Wechsel, Einstellungen und Absturz gehen alle denselben Weg: `_fetch`
    # beendet, was nicht gebraucht wird, laedt das gewaehlte Modell und laesst es lesen. So lange hoert niemand zu, und niemand antwortet.

    @property
    def _is_muse(self) -> bool:
        return self._llama is self._models["muse"]

    @property
    def _fetches(self) -> bool:
        return self._fetching is not None and not self._fetching.done()

    def _choice(self) -> Model:
        """Das Modell fuer den Modus. Faellt Muse aus, uebernimmt Gemma."""
        return "gemma" if self._failed else self.settings.model

    def _ready(self) -> bool:
        """Kennt das Modell genau die Anweisungen und Werkzeuge, die gerade gelten? Gemma liest sie in Sekunden, Muse schwiege bis zu einer Minute."""
        return not self._is_muse or self._known == (self._system(), self._tools())

    async def load(self) -> None:
        """Warten, bis geladen ist, was der Modus braucht, auch wenn der Nutzer unterdessen einen anderen anklickt."""
        if not self._fetches:
            self._fetch()
        while self._fetches:
            await asyncio.wait([self._fetching])

    def _fetch(self, wait: float = 0) -> None:
        """In `wait` Sekunden laden. Startet das richtige Modell schon, geht das weiter, sonst beginnt es von vorn."""
        if self._fetches:
            if self._coming == self._choice():
                return
            self._fetching.cancel()
        self._fetching = self._spawn(self._bring(wait))

    async def _bring(self, wait: float) -> None:
        await asyncio.sleep(wait)
        async with self._loading:
            if not self._senses_loaded and (self._senses is None or self._senses.done()):
                self._senses = asyncio.create_task(self._wake_senses())
                self._senses.add_done_callback(lambda task: task.cancelled() or task.exception())
            try:
                await self._exchange()
                if not self._senses_loaded:
                    await asyncio.shield(self._senses)  # Ein Klick auf einen anderen Modus bricht nur das Modell ab. Sonst luede beides doppelt.
            except Exception as error:
                self._not_loaded(error)
        self._tell_model()

    async def _wake_senses(self) -> None:
        async with asyncio.TaskGroup() as group:
            group.create_task(asyncio.to_thread(self._ears.load))
            group.create_task(self._speaker.prepare(self.settings.voice))
        self._senses_loaded = True

    async def _exchange(self) -> None:
        """Beenden, was nicht gebraucht wird, das gewaehlte Modell laden und es lesen lassen"""
        fresh = False
        while not fresh:
            name = self._choice()
            model = self._models[name]
            for other in self._models.values():  # Auch eines, das nicht laeuft: Schreibarbeiten, die noch darauf warten, ziehen damit um.
                if other is not model or self._broken:
                    await other.stop()
            self._llama, self._broken = model, False
            if model.running:
                break
            self._known, self._share, self._part, self._coming = None, 0, 100, name
            try:
                await model.start()
                fresh = True
            except Exception as error:
                if name == "gemma":
                    raise
                self._give_up(error)
            finally:
                self._coming = None
        try:
            await self._learn(fresh)
        except Exception as error:
            if name == "gemma":
                raise
            self._stumble(error)

    async def _learn(self, fresh: bool) -> None:
        """Lesen lassen, was fuer die erste Antwort noetig ist. `fresh`: Das Modell ist eben erst geladen und weiss noch nichts."""
        self._llama.casual = self.settings.mode != "mcp"
        if self._settling:  # Sonst fehlte der letzte Satz vor dem Wechsel.
            await asyncio.wait([self._settling])
        if self._is_muse:
            if not self._ready():
                await self._study()
            return
        if fresh or not self._memory.entries:
            self._notebook = self.secretary.overview()
        if fresh:
            self._tidy_memory()
        if self._looking:
            self._looking.cancel()
        self._looking = self._spawn(self._warm())
        if not (fresh and self._memory.entries):  # Ohne Verlauf beginnt die Begruessung schon, waehrend Gemma noch liest.
            return
        self._learning = True
        try:
            await asyncio.wait([self._looking])
            for _ in range(READINGS):
                if not self._cold:
                    return
                self._looking = self._spawn(self._warm())
                await asyncio.wait([self._looking])
        finally:
            self._learning = False

    async def _study(self) -> None:
        """Muse liest Anweisungen, Werkzeuge und das juengste Gespraech. Aendert sich unterdessen etwas, beginnt es damit von vorn."""
        self._take_along()
        self._tidy_memory()  # Vorher, sonst laese es gleich danach alles noch einmal.
        for _ in range(READINGS):
            self._notebook, self._cold = self.secretary.overview(), False
            self._looking = reading = asyncio.create_task(self._read_in([Entry("user")]))
            try:
                await asyncio.wait([reading])
            except asyncio.CancelledError:
                reading.cancel()
                await asyncio.wait([reading])
                raise
            if not reading.cancelled():
                reading.result()
            if self._ready():
                return

    def _take_along(self) -> None:
        """Vom bisherigen Gespraech bekommt Muse nur das Juengste, mindestens aber die letzte Runde. Bilder von frueher bekommt es nicht."""
        entries, size = self._memory.entries, 0
        rounds = sorted({entry.turn for entry in entries}, reverse=True)
        self._muse_sees = self._muse_from = rounds[0] + 1 if rounds else 0
        for turn in rounds:
            size += sum(entry.sightless().size() for entry in entries if entry.turn == turn)
            if turn != rounds[0] and self._memory.estimate(size, muse=True) > MUSE_PAST:
                return
            self._muse_from = turn

    def _change_over(self, *, wait: bool = True) -> None:
        """Umladen. Ein Gespraech haelt so lange an. Ohne Gespraech laedt schon der Klick auf den Modus."""
        talking = self.running or self.phase == "loading"
        if self._looking:
            self._looking.cancel()
        self._halt()
        self._share = 0
        self._fetch(CLICKS if wait else 0)
        if talking:
            self._set_phase("loading", "Modelle werden geladen.")
            if self._starting is None or self._starting.done():
                self._starting = self._spawn(self._start(greet=False, again=True))
        else:
            self._stopped_at = self._now()  # Folgt kein Gespraech, wird das Modell nach einer Viertelstunde wieder entladen.
            self._set_phase("off")
        self._tell_model()

    async def preload(self) -> None:
        """Schon beim Programmstart laden, damit „Start“ sofort wirkt."""
        self._set_phase("off", "Modelle werden geladen.")
        await self.load()
        if self.phase == "off":
            self._set_phase("off")

    def _not_loaded(self, error: Exception) -> None:
        log.error("Laden fehlgeschlagen", exc_info=error)
        first = error.exceptions[0] if isinstance(error, ExceptionGroup) else error
        self._break_off(str(first) if isinstance(first, ModelError) else "Die Modelle lassen sich nicht laden. Einzelheiten stehen am PC in logs/agent.log.")

    async def start(self, greet: bool = True) -> None:
        """Gespraech beginnen. Wer waehrend des Ladens noch einmal ruft, wartet mit."""
        if self.running:
            return
        self._set_phase("loading", "Modelle werden geladen.")
        if self._starting is None or self._starting.done():
            self._starting = self._spawn(self._start(greet))
        await asyncio.wait([self._starting])

    async def _start(self, greet: bool, again: bool = False) -> None:
        """`again`: Das Gespraech lief schon und hat nur zum Umladen angehalten."""
        await self.load()
        if self.phase != "loading":  # Unterdessen abgebrochen, oder es ging nicht.
            return
        self.running = True
        if not again:
            self.secretary.began, self._spoken = time.time(), True
        self._quiet_since = self._said_at = self._now()
        self._unanswered = 0
        self._ring.clear()
        self._levels.clear()
        self._ears.forget()
        ctypes.windll.kernel32.SetThreadExecutionState(_AWAKE)
        self._refresh()
        self.tell_camera()
        if self._waiting:  # Die Antwort auf das Getippte kommt gleich.
            return
        if again:
            self._announce()
        elif greet and not self._memory.entries:
            self._greet()

    def _halt(self) -> None:
        """Niemand hoert mehr zu, niemand antwortet mehr. Was schon zu hoeren war, kommt ins Gedaechtnis. Werkzeuge im Hintergrund laufen weiter."""
        self._desk.drop_pending()
        if self.running:
            self.running = False
            self._drop_speech()
            self._cut()
            self.tell_camera()

    def _end(self) -> None:
        self._halt()
        if waiting := self._waiting:
            self._waiting = None
            self._send({"type": "user_drop", "turn": waiting.turn})
        self._mic_on = self._hush = False
        self.share(None)
        self.clients.give(None)
        self._tell_muted(False)
        self._there.set()
        self._stopped_at = self._now()
        ctypes.windll.kernel32.SetThreadExecutionState(_NORMAL)

    def _break_off(self, text: str) -> None:
        """Ohne Sprachmodell geht das Gespraech nicht weiter. Am Handy sieht das vielleicht niemand, deshalb ist es dort zu hoeren."""
        if self.clients.holder != PC and self._there.is_set():
            self.hum(chimes.pcm(chimes.farewell(over=True)))
        self._end()
        self._set_phase("error", text)

    async def stop(self, why: str = "") -> None:
        """Gespraech beenden. Was gerade geladen wird, laedt nebenher zu Ende. `why` steht danach auf allen Geraeten, falls es nicht der Nutzer war."""
        if self.running or self.phase == "loading":
            self._end()
            self._end_orders()
            self._desk.cancel_all()
            self._set_phase("off", why)

    async def shutdown(self) -> None:
        self.bell.close()
        await self.stop()
        self.share(None)  # Gewaehlt war vielleicht schon etwas, ohne dass ein Gespraech begonnen hat.
        self.secretary.end()
        tasks = [task for task in (*self._tasks, self._senses, self._looking) if task and not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=5)
        for model in self._models.values():
            await model.stop()

    def _on_crash(self) -> None:
        """Das Sprachmodell hat sich beendet oder antwortet nicht mehr. Es laedt sichtbar neu, danach geht das Gespraech weiter."""
        if self._broken:  # Ein Absturz meldet sich von selbst und oft auch noch bei der Antwort, die gerade entsteht.
            return
        log.error("Das Sprachmodell hat sich beendet oder antwortet nicht mehr")
        self._broken = True
        self._crashes.append(self._now())
        if len(self._crashes) == RESTARTS and self._crashes[-1] - self._crashes[0] < 300:
            self._crashes.clear()
            if not self._is_muse:
                if self._fetching:
                    self._fetching.cancel()
                self._spawn(self._llama.stop())
                self._break_off("Das Sprachmodell stürzt wiederholt ab. Einzelheiten stehen am PC in logs/llama.log.")
                return
            self._give_up(ModelError("Es ist mehrmals abgestürzt. Einzelheiten stehen am PC in logs/muse.log."))
        else:
            self._notice("warn", f"Das Sprachmodell wurde unerwartet beendet und startet neu.{self._lost()}")
        self._change_over(wait=False)

    def _give_up(self, error: Exception) -> None:
        """Muse faellt aus, Gemma uebernimmt. Der naechste Wechsel des Modus ist ein neuer Versuch."""
        log.error("Muse faellt aus", exc_info=error)
        known = isinstance(error, ModelError) and not isinstance(error, Refused)  # Was llama.cpp ablehnt, begruendet es auf Englisch.
        self._failed = " ".join([
            "Muse ist nicht bereit, deshalb antwortet Gemma.", f"{str(error).rstrip('.')}." if known else "Einzelheiten stehen am PC in logs/agent.log.",
            "Beim nächsten Wechsel des Modus versuche ich es noch einmal.",
        ])  # fmt: skip
        self._known, self._met_muse = None, True
        self._notice("warn", self._failed + self._lost())
        self._tell_model()

    def _stumble(self, error: Exception) -> None:
        """Muse konnte nicht lesen, was es fuer jede Antwort braucht."""
        if isinstance(error, ModelError) and not isinstance(error, Refused):
            self._on_crash()
        else:
            self._give_up(error)
            self._change_over(wait=False)

    def _lost(self) -> str:
        """Was mitten in einer Antwort verloren geht, wiederholt Nova nie von selbst: Vielleicht lief schon ein Werkzeug."""
        begun = self._speech or (self._reply and not self._reply.complete)
        return " Die angefangene Antwort ist abgebrochen, frag bitte noch einmal nach." if begun else ""

    def model_state(self) -> dict[str, Any]:
        """Welches Sprachmodell geladen ist oder gerade laedt, fuer die Oberflaeche. Ist es nicht das eingestellte (`wanted`), ist dieses ausgefallen."""
        name = self._choice()
        running = self._models[name].running
        if self._fetches and (self._broken or not running):
            state = "loading"
        elif not running:
            state = "off"
        else:
            state = "reading" if self._learning or not self._ready() else "ready"
        read = self._share if state == "reading" else 0
        return {"type": "model", "name": name, "wanted": self.settings.model, "state": state, "read": read, "reason": self._failed}

    def _tell_model(self) -> None:
        if (state := self.model_state()) != self._told:
            self._told = state
            self._send(state)

    async def _write_beside(self, *task: Any) -> tuple[str, bool]:
        """Schreibarbeit fuer das Notizbuch. Wird unterdessen ein anderes Modell geladen, faengt dieses damit von vorn an."""
        while True:
            while not self._llama.running:
                await asyncio.sleep(BEAT)
            with contextlib.suppress(Unloaded):
                return await self._llama.write(*task)

    def _greet(self) -> None:
        name = f" {self.settings.name}" if self.settings.name else ""
        reply = self._new_reply(next(self._turns))
        reply.write(f"Hallo{name}! Schön, dass du da bist. Worüber möchtest du reden?")
        reply.close()
        self._deliver(reply)

    def _announce(self) -> None:
        """Nach dem Umladen, damit niemand auf den Bildschirm schauen muss. Das sagt das Programm, das Modell erfaehrt davon nichts."""
        reply = self._new_reply(next(self._turns))
        reply.aside(prompts.READY_AGAIN)
        reply.close()
        self._deliver(reply)

    @staticmethod
    def _now() -> float:
        return asyncio.get_running_loop().time()

    # --- Fuer Erinnerungen und Wecker ---------------------------------------------

    @property
    def talks_at(self) -> str | None:
        """Auch waehrend ein Modell laedt: Die App haelt sich schon zurueck, sobald ihr Gespraech beginnt."""
        return self.clients.holder if self._there.is_set() else None

    @property
    def apps(self) -> list[App]:
        return self.clients.apps

    def lull(self) -> bool:
        """Ist es gerade still? Ein Auftrag kann Minuten dauern, dann genuegt auch eine Pause zwischen zwei Ansagen."""
        if self._speech or not self._there.is_set():
            return False
        if self._reply:
            return self._works(self._reply) and self._reply.silent_for() > 0.8
        return self._now() - self._quiet_since > 0.8

    def hum(self, sound: np.ndarray, device: str | None = None) -> None:
        self._play(1, 0, sound, device)

    async def voice(self, text: str) -> np.ndarray:
        return await self._speaker.say(text, self.settings.voice, self.settings.speed)

    def last_said(self) -> tuple[int, str]:
        return next(((item["turn"], item["text"]) for item in reversed(self.transcript.items) if item["kind"] == "user"), (0, ""))

    def visit(self) -> None:
        """Der Nutzer will reden. Bis die Seite offen ist, laedt schon das Sprachmodell."""
        self.open_page()
        if not self.running and self.phase in ("off", "error") and not self._fetches:
            self._spawn(self.preload())

    # --- Zuhoeren ---------------------------------------------------------------

    def _on_mic(self, on: bool, *, fresh: bool) -> None:
        self._mic_on = on
        if fresh:
            self._learned = self._heard_itself = 0
            if self._senses_loaded:
                self._ears.forget()
        self._rest = self._rest[:0]
        speech = self._speech
        if not on and speech:  # Stumm geschaltet: Was gesagt wurde, gilt als fertig.
            paused, speech.silent = speech.silent >= PAUSE, 10_000
            if paused:
                self._commit_if_done(speech)
            else:
                self._spawn(self._write_down(speech))

    def on_sound(self, pcm: bytes) -> None:
        if not self.running or not self._mic_on or len(pcm) % 2:
            return
        samples = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
        self._rest = np.concatenate([self._rest, samples])
        while len(self._rest) >= FRAME:
            frame, self._rest = self._rest[:FRAME], self._rest[FRAME:]
            self._on_frame(frame)

    def _on_frame(self, frame: np.ndarray) -> None:
        level = self._ears.voice(frame)
        speech = self._speech
        self._learned += self._reply is not None and self._reply.audible
        if speech is None:
            self._ring.append(frame)
            self._levels.append(level)
            if self._deaf():
                self._levels.clear()
                return
            threshold, needed = self._sensitivity()
            window = list(self._levels)[-(needed + needed // 3) :]
            if sum(value >= threshold for value in window) >= needed:
                if self._likeness(self._reply, self._ring) > echo.SAME:
                    self._levels.clear()
                    self._note_echo()
                else:
                    self._begin(needed)
            return
        speech.frames.append(frame)
        self._ears.follow_turn(frame)
        if level >= KEEP_VOICE:
            self._on_voice(speech)
        else:
            self._on_silence(speech)

    def _deaf(self) -> bool:
        """Hoert der Agent gerade weg? Ohne Unterbrechungen immer, wenn er dran ist, sonst nur bis der Echo-Filter eingeregelt ist."""
        never = self.settings.interrupt == "off"
        if not never and self._learned >= ECHO_LEARNS:
            return False
        speaking = self._reply is not None and (never or self._reply.audible)
        return speaking or self._now() - self._quiet_since < 0.4

    @staticmethod
    def _likeness(reply: Reply | None, frames: Iterable[np.ndarray]) -> float:
        """Wie sehr klingt das Mikrofon nach dem, was der Agent gerade sagt?"""
        if reply is None or reply.first_sound is None:
            return 0.0
        heard = np.concatenate(list(frames))
        return echo.similarity(heard, SAMPLE_RATE, reply.sound_lately(len(heard) / SAMPLE_RATE), RATE)

    def _note_echo(self) -> None:
        self._heard_itself += 1
        if self._heard_itself == 3:
            self._notice("warn", "Ich höre mich selbst über dein Mikrofon. Ein Headset oder leisere Lautsprecher helfen.")

    def _strict(self) -> bool:
        return self.settings.interrupt == "robust" or self._echoes >= 2

    def _sensitivity(self) -> tuple[float, int]:
        """Schwelle und Anzahl der Fenster, ab denen etwas als Stimme gilt. Spricht der Agent selbst, ist Vorsicht noetig."""
        if self._reply is None or not self._reply.audible:
            return 0.5, 3
        # Abgestimmt mit dem Echo-Filter von Chrome, siehe docs/messungen.md. Er laesst vom Nutzer oft nur Bruchstuecke durch.
        return (0.8, 8) if self._strict() else (0.4, 3)

    def _begin(self, voiced: int) -> None:
        reply = self._reply
        speech = Speech(next(self._turns), list(self._ring), voiced, self._now(), over=reply)
        self._speech = speech
        self._levels.clear()
        self._ring.clear()
        self._llama.hold(True)
        if self._looking and not self._looking.done() and not self._ready():  # Muse liest gerade alles neu, die Spracherkennung braucht die Grafikeinheit.
            self._looking.cancel()  # Was es schon gelesen hat, bleibt erhalten.
            self._cold = True
        self._ears.start_turn(np.concatenate(speech.frames))
        self._unanswered = 0
        if reply and reply.audible:
            self._send({"type": "duck", "on": True})
        elif reply:
            reply.hold()
        self._look()
        self._refresh()

    def _on_voice(self, speech: Speech) -> None:
        speech.run += 1
        if speech.silent >= PAUSE:
            if speech.run < 2:  # Ein einzelner Ausschlag in der Pause ist noch keine Stimme.
                speech.silent += 1
                self._commit_if_done(speech)
                return
            self._resume(speech)
        speech.silent = 0
        speech.voiced += 1
        speech.last_voice = self._now()
        due = FIRST_DRAFT if speech.over and not speech.drafted else DRAFT_EVERY
        if speech.voiced - speech.drafted >= due and not self._drafting:
            self._spawn(self._draft(speech))
        if len(speech.frames) >= FULL_PART:
            self._split(speech)

    def _on_silence(self, speech: Speech) -> None:
        speech.run = 0
        speech.silent += 1
        if speech.silent == PAUSE and speech.voiced < SHORTEST and not (speech.over or speech.parts):
            self._dismiss(speech)
            return
        if speech.silent == PAUSE:
            self._spawn(self._write_down(speech))
        elif speech.silent == TONE_AT:
            speech.tone = self._ears.tone
        elif speech.silent == TONE_AT + 1 and self.settings.backchannels:
            self._nod(speech)
        self._commit_if_done(speech)

    def _resume(self, speech: Speech) -> None:
        """Der Nutzer spricht nach einer Pause weiter. Die heimliche Antwort ist damit hinfaellig."""
        speech.version += 1
        speech.text, speech.tone, speech.merry = "", None, False
        if speech.reply:
            speech.reply.stop()
            speech.reply = None
        if speech.part and len(speech.frames) > LONG_PART:
            speech.parts.append(speech.part)
            speech.frames = speech.frames[-(speech.silent + speech.run) :]
        speech.part = ""

    def _split(self, speech: Speech) -> None:
        """Sehr lange ohne Pause gesprochen: an der leisesten Stelle der letzten drei Sekunden trennen."""
        loudness = [float(np.mean(frame**2)) for frame in speech.frames[-90:]]
        cut = len(speech.frames) - 90 + int(np.argmin(loudness))
        done, speech.frames = speech.frames[:cut], speech.frames[cut:]
        index = len(speech.parts)
        speech.parts.append("")

        async def write() -> None:
            speech.parts[index] = await self._ears.final(np.concatenate(done))

        self._spawn(write())

    async def _draft(self, speech: Speech) -> None:
        """Mitlesen, waehrend der Nutzer spricht."""
        self._drafting = True
        speech.drafted = speech.voiced
        try:
            text = await self._ears.draft(np.concatenate(speech.frames))
        finally:
            self._drafting = False
        if self._speech is not speech or (speech.over and not self._cuts_in(speech, text)):
            return
        if text and speech.silent < PAUSE:
            self._send({"type": "user_partial", "turn": speech.turn, "text": _join([*speech.parts, text])})

    async def _write_down(self, speech: Speech) -> None:
        """Pause: den Satz endgueltig aufschreiben und entscheiden, was er bedeutet."""
        version, begun = speech.version, self._now()
        text = await self._ears.final(np.concatenate(speech.frames))
        if self._speech is not speech:
            return
        if speech.version != version:  # Er spricht schon weiter. Ein „Stopp“ vor der Pause gilt trotzdem.
            if speech.over:
                self._cuts_in(speech, text)
            return
        speech.heard_ms = int((self._now() - begun) * 1000)
        whole = _join([*speech.parts, text])
        if turns.only_laughs(whole) and not speech.over and self._laugh_along(speech, text):
            return
        if not whole:
            self._dismiss(speech)
            return
        if speech.over:
            verdict = self._judge(speech, text, final=True)
            if verdict != "interrupt":
                self._dismiss(speech, text if verdict == "backchannel" else "")
                return
            self._break_in(speech, text)
        elif not speech.parts and turns.only_hum(text) and not self._just_asked():
            self._dismiss(speech, text)
            return
        speech.part = text
        speech.text = _join([*speech.parts, text])  # Erst hier: Setzt er seinen Satz von eben fort, steht der inzwischen davor.
        speech.wait = self._wait(speech, speech.text)
        self._send({"type": "user_partial", "turn": speech.turn, "text": speech.text})
        self._prepare(speech)
        self._commit_if_done(speech)

    def _wait(self, speech: Speech, text: str) -> float:
        tone = self._ears.tone if speech.tone is None else speech.tone
        return turns.wait_seconds(tone, text, self.settings.patience) + self._slack

    def _laugh_along(self, speech: Speech, text: str) -> bool:
        """Er hat nur gelacht. Dann lacht Nova mit, ohne das Sprachmodell zu fragen. Geht das gerade nicht, bleibt alles wie bei jedem anderen Satz."""
        moment = self._moment(speech, text)
        if not (choice := self._sounds.choose(moment, "", self._now())).sound:
            return False
        speech.part, speech.merry = text, True
        speech.wait = min(self._wait(speech, "Haha."), LAUGH_WITHIN - 0.5)  # Kaeme der Laut zu spaet, bliebe von der Antwort nichts.
        speech.reply = self._new_reply(speech.turn)
        speech.reply.utter(choice.sound, recording(choice.sound), choice.until)
        speech.reply.close()
        self._commit_if_done(speech)
        return True

    def _just_asked(self) -> bool:
        last = self._memory.entries[-1] if self._memory.entries else None
        return last is not None and last.role == "assistant" and last.text.endswith("?")

    def _judge(self, speech: Speech, text: str, *, final: bool) -> turns.Verdict:
        reply = speech.over
        assert reply is not None
        likeness = self._likeness(reply, speech.frames[-30:])
        if likeness > echo.SAME:
            self._note_echo()
            return "ignore"
        spoken = reply.spoken_lately() if likeness > echo.ALIKE else ""  # Sonst wiederholt der Nutzer wohl selbst ein Wort: „Frauenkirche?“
        verdict = turns.judge_overlap(
            text, voiced=speech.voiced * FRAME_SECONDS, final=final, spoken=spoken, asked=reply.asked(), strict=self._strict(), working=self._works(reply)
        )
        if verdict == "interrupt":
            self._echoes = max(0, self._echoes - 1)
        elif verdict == "ignore" and text:
            self._echoes += 1
            self._note_echo()
        return verdict

    def _cuts_in(self, speech: Speech, text: str) -> bool:
        """Er spricht noch. Reicht das bisher Gehoerte, um den Agenten zu unterbrechen?"""
        verdict = self._judge(speech, text, final=False)
        if verdict == "interrupt":
            self._break_in(speech, text)
        elif verdict == "ignore":  # Das eigene Echo. Bliebe es offen, landete es spaeter im Satz des Nutzers.
            self._dismiss(speech)
        return verdict == "interrupt"

    def _dismiss(self, speech: Speech, backchannel: str = "") -> None:
        """Doch nichts Wichtiges: Der Agent macht weiter wie zuvor."""
        self._speech = None
        self._quiet_since = self._now()
        if backchannel:
            self._send({"type": "backchannel", "text": backchannel})
        self._send({"type": "user_drop", "turn": speech.turn})
        if speech.over and speech.over is self._reply:
            if speech.over.audible:
                self._send({"type": "duck", "on": False})
            else:
                self._let_out(speech.over)
        self._refresh()

    def _drop_speech(self) -> None:
        speech, self._speech = self._speech, None
        if speech:
            if speech.reply:
                speech.reply.stop()
            self._send({"type": "user_drop", "turn": speech.turn})

    def _break_in(self, speech: Speech, text: str) -> None:
        """Der Nutzer unterbricht. Hat er noch fast nichts gehoert, setzt er nur seinen eigenen Satz fort, ausser er sagt „Stopp“."""
        reply, speech.over = speech.over, None
        if reply is None or reply is not self._reply:
            self._refresh()
            return
        self._silence(reply)
        self._send({"type": "duck", "on": False})
        self._refresh()
        if reply.heard_words < UNHEARD and len(reply.entries) == 1 and reply.entries[0].text and not turns.only_hush(text):
            log.info("Nutzer setzt Runde %d fort", reply.turn)
            speech.turn = reply.turn
            speech.parts.insert(0, reply.entries[0].text)
            self._slack = min(0.6, self._slack + 0.15)
            self._send({"type": "agent_end", "id": reply.number, "text": "", "cut": True})
            return
        log.info("Nutzer unterbricht Antwort %d nach %.1f s", reply.number, reply.heard_seconds)
        speech.interrupted = True
        self._settling = self._spawn(self._settle(reply, cut=True))

    def _nod(self, speech: Speech) -> None:
        """Waehrend einer laengeren Erzaehlung in den Pausen „hm“ sagen."""
        if speech.over or speech.voiced - speech.nodded < 120 or (speech.tone or 0) > 0.6:
            return
        speech.nodded = speech.voiced

        async def hum() -> None:
            sound = await self._speaker.say(random.choice(("Hm.", "Ja.", "Okay.")), self.settings.voice, self.settings.speed)
            if self._speech is speech:
                self._play(1, 0, (sound * 0.6).astype(np.int16))

        self._spawn(hum())

    # --- Antworten --------------------------------------------------------------

    def _new_reply(self, turn: int, said: str = "") -> Reply:
        voice, speed = self.settings.voice, self.settings.speed
        begin = getattr(self._speaker, "begin", lambda *_: None)
        reply = Reply(
            next(self._numbers), turn, self._send, lambda text: self._speaker.say(text, voice, speed), lambda text: begin(text, voice, speed),
            lambda text: pause(text, speed),
        )  # fmt: skip
        if self.settings.mode == "mcp":
            reply.order = Order(said, self._era, outside=not said)  # Spricht der Agent von sich aus, hat der Nutzer nichts bestellt.
        return reply

    def _moment(self, speech: Speech, text: str) -> Moment:
        before = next((item["text"] for item in reversed(self.transcript.items) if item["kind"] == "user" and item["turn"] != speech.turn), "")
        return Moment(text, before, speech.last_voice, cheerful=self._cheerful, solemn=self._solemn())

    def _solemn(self) -> bool:
        """Passt gerade kein Laut, ganz gleich, was er sagt?"""
        settings, desk = self.settings, self._desk
        unable = settings.sounds == "off" or settings.voice != JETTE or bool(getattr(self._speaker, "lost", "")) or not has_recordings()
        return unable or settings.mode == "mcp" or desk.busy or bool(desk.pending or desk.open_questions()) or self.bell.lately()

    def _prepare(self, speech: Speech) -> None:
        """Heimlich mit der Antwort beginnen."""
        if speech.interrupted and turns.only_hush(speech.text):
            return
        entry = Entry("user", speech.text.replace("...", "…"), turn=speech.turn)
        entry.note = prompts.time_note(speech.text, datetime.now(), self._last_time)
        if self.settings.mode in _SIGHTED and (picture := self._pick_picture()):
            if self._looking and not {id(part) for part in picture.parts} <= {id(part) for part in (self._seen.parts if self._seen else ())}:
                self._looking.cancel()  # Es wird gerade etwas eingelesen, das schon nicht mehr stimmt.
            before = self._flushing.entries if self._flushing and self._settling and not self._settling.done() else []  # Eben unterbrochen
            entry.images = self._unseen(picture, before)
            if not entry.images:
                entry.remark("Bildschirm unverändert")
            speech.frame = self._camera.newest.number  # Sieht genauso aus. Aeltere Bilder gibt es vielleicht nicht mehr.
        elif self.settings.mode == "screen":
            entry.remark(_UNSEEN[self.sight["state"]])
        elif self.settings.mode == "vision":
            entry.remark(_COVERED if self.clients.covered else "Gerade kommt kein Kamerabild an, du siehst nichts")
        if note := self.bell.note():
            entry.remark(note)
        if turns.about_reminder(speech.text):
            entry.remark(prompts.REMINDER_HINT)
        elif turns.names_reminder(speech.text):
            entry.remark(self.bell.state())
        elif turns.about_notebook(speech.text) and not self._forbidden(speech.text):
            entry.remark(prompts.NOTEBOOK_HINT)
        elif turns.names_notebook(speech.text) and not turns.forbids_note(speech.text):
            entry.remark(self.secretary.state())
        reply = self._new_reply(speech.turn, entry.text)
        reply.moment = self._moment(speech, speech.text)
        reply.entries.append(entry)
        reply.writer = self._spawn(self._compose(reply, turns.approval(speech.text) if self._desk.pending else None))
        speech.reply = reply

    def _commit_if_done(self, speech: Speech) -> None:
        if (speech.text or speech.merry) and speech.over is None and speech.silent * FRAME_SECONDS >= speech.wait:
            self._commit(speech)

    def _commit(self, speech: Speech) -> None:
        """Der Nutzer ist fertig. Ab jetzt gilt der Satz, und die Antwort darf heraus."""
        self._speech, self._spoken, self._cheerful = None, True, speech.merry
        self._ring.clear()
        if speech.merry:  # Keine Runde: Im Gedaechtnis und im Verlauf steht davon nichts.
            self._dismiss(speech, speech.part)
            self._deliver(speech.reply)
            return
        self._slack *= 0.8
        self._last_time = datetime.now()
        text = speech.text.replace("...", "…")
        if speech.frame is not None:
            self._camera.album.keep(speech.frame)
        self._send({"type": "user_final", "turn": speech.turn, "text": text, "frame": speech.frame, "typed": speech.typed})
        log.info("Runde %d: %d Zeichen, Tonfall %.2f, Wartezeit %.2f s", speech.turn, len(text), speech.tone or 0, speech.wait)
        self.bell.on_said()
        if turns.only_hush(text):
            self._end_orders()
        if speech.reply is None:  # „Stopp“: einfach nur zuhoeren. Auch eine offene Frage nach Zustimmung ist damit vom Tisch.
            self._desk.drop_pending()
            self._settling = self._spawn(self._remember(Entry("user", text, turn=speech.turn), self._settling))
            self._quiet_since = self._now()
            self._refresh()
            return
        if self._desk.pending and turns.approval(speech.text) is None:
            self._desk.drop_pending()
        self._deliver(speech.reply, speech)

    async def _remember(self, entry: Entry, before: asyncio.Task[None] | None) -> None:
        if before:
            await asyncio.wait([before])
        self._memory.add(entry)

    async def _on_text(self, text: str, device: str = PC) -> None:
        """Getippte Eingabe: ein fertiger Satz. Laeuft noch kein Gespraech, beginnt es damit. Wird gerade geladen, kommt die Antwort danach."""
        if waiting := self._waiting:  # Er tippt weiter, waehrend noch geladen wird. Beides zusammen ist eine Runde.
            waiting.text += f" {text}"
            self._send({"type": "user_partial", "turn": waiting.turn, "text": waiting.text})
            return
        if self._reply and self._works(self._reply) and turns.cheers(text):  # „Danke“ haelt sie auch getippt nicht auf.
            self._send({"type": "backchannel", "text": text})
            return
        speech = Speech(next(self._turns), [], 0, self._now(), text=text, typed=True)
        if not self.running:
            self._waiting = speech
            self._send({"type": "user_partial", "turn": speech.turn, "text": text})
            if self.clients.holder is None:  # Wer schreibt, bekommt die Antwort auch zu hoeren. Sein Mikrofon oeffnet er damit nicht.
                self._bring_sound(device)
                self._tell_muted(True)
                self._ask_to_mute(True)
            while not self.running:
                await self.start(greet=False)
                if self.running and self.settings.mode in _SIGHTED:  # Kamera und Bildschirm gehen jetzt erst auf.
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._sighted.wait(), FIRST_PICTURE)
                if self._waiting is not speech:  # Abgebrochen
                    return
            self._waiting, speech.last_voice = None, self._now()
        self._drop_speech()
        speech.interrupted = self._reply is not None
        self._cut()
        self._unanswered = 0
        self._prepare(speech)
        self._commit(speech)

    def _speak_up(self, note: str, decision: bool | None = None, order: Order | None = None, *, strange: bool = False) -> None:
        """Von sich aus sprechen. `note` sagt dem Modell, warum. `order`: Dieser Auftrag geht damit weiter."""
        reply = self._new_reply(next(self._turns))
        reply.order = order or reply.order
        reply.entries.append(Entry("user", note=note, turn=reply.turn, strange=strange))
        reply.writer = self._spawn(self._compose(reply, decision))
        self._deliver(reply)

    def _on_confirm(self, number: str, ok: bool) -> None:
        if self._desk.pending and self._desk.pending.id == number:
            self._drop_speech()
            self._cut()
            self._speak_up(prompts.APPROVED_BY_BUTTON if ok else prompts.DECLINED_BY_BUTTON, ok)

    def _deliver(self, reply: Reply, speech: Speech | None = None) -> None:
        self._reply = reply
        self._spawn(self._accompany(reply, speech))
        self._let_out(reply)
        self._refresh()

    async def _accompany(self, reply: Reply, speech: Speech | None) -> None:
        """Eine freigegebene Antwort bis zu ihrem Ende begleiten."""
        begun = speech.last_voice if speech else self._now()
        while reply.first_sound is None and not reply.over.is_set():
            await asyncio.sleep(0.02)
            self._bridge(reply)
        if reply.first_sound is not None:
            self._sounds.count(reply.uttered, self._now())
            self._refresh()
            if reply.uttered:
                log.info("Antwort %d beginnt mit dem Laut %s", reply.number, reply.uttered)
            if reply.text:
                log.info("Antwort %d: %d ms bis zum ersten Wort des Modells, %d ms für das erste Stück der Stimme", reply.number, reply.first_ms, reply.voice_ms)
                self._send({
                    "type": "stats", "reply_ms": int((reply.first_sound - begun) * 1000), "stt_ms": speech.heard_ms if speech else 0,
                    "first_ms": reply.first_ms, "voice_ms": reply.voice_ms, "memory": min(100, round(100 * self._filled() / self._room())),
                })  # fmt: skip
        while not reply.over.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(reply.over.wait(), WATCH)
            reply.check_stalled()
            self._bridge(reply)
        if self._reply is reply:
            self._reply = None
            self._quiet_since = self._now()
            if self._speech and self._speech.over is reply:  # Zu Ende, bevor der Einwurf beurteilt war. Die naechste Antwort soll nicht leise sein.
                self._send({"type": "duck", "on": False})
            await self._settle(reply, cut=False)
            self._refresh()

    # --- Auftraege im Agent-Modus

    def _works(self, reply: Reply) -> bool:
        """Arbeitet Nova noch an einem Auftrag? Wartet sie auf ein Ja oder spricht sie nur noch, gilt das nicht."""
        return reply.order is not None and not reply.closed and self._desk.pending is None

    def _bridge(self, reply: Reply) -> None:
        """Wird es mitten in einem Auftrag zu lange still, sagt Nova, dass sie noch dabei ist. Nur hier, sonst kaemen zwei solche Saetze."""
        if reply.over.is_set() or self._speech or not self._there.is_set() or not self._works(reply):
            return
        now = self._now()
        if reply.silent_for() < SILENT or now - reply.bridged < SILENT_AGAIN:
            return
        reply.bridged = now
        reply.aside(prompts.STILL_HOT if self._cooling else random.choice(prompts.STILL_WAITING if self._desk.busy else prompts.STILL_READING))

    def _on_late(self, title: str, result: str, order: Order) -> None:
        if order.era == self._era:
            self._late.append((title, result, order))
        else:
            self._news.append(prompts.late_result(title, result))

    def _end_orders(self) -> None:
        """Kein Auftrag geht mehr von selbst weiter. Was noch zu Ende laeuft, wird nur gemeldet."""
        self._era += 1
        self._desk.stop_reading()
        self._news.extend(prompts.late_result(title, result) for title, result, _ in self._late)
        self._late.clear()

    async def _cool_down(self, reply: Reply) -> None:
        """Ist der Prozessor zu warm, wartet der naechste Schritt. Bei Messreihen ging der Laptop zweimal hart aus."""
        if await asyncio.to_thread(heat.degrees) < heat.HOT:
            return
        log.info("Der Prozessor ist zu warm, der Auftrag macht Pause")
        reply.aside(prompts.TOO_HOT)
        self._cooling, until = True, self._now() + heat.REST
        try:
            while await asyncio.to_thread(heat.degrees) > heat.COOL and self._now() < until:
                await asyncio.sleep(COOLING)
        finally:
            self._cooling = False

    def _silence(self, reply: Reply) -> None:
        if reply.order and not reply.closed:  # Der Auftrag ist damit zu Ende, auch wenn im Hintergrund noch etwas von ihm laeuft. Erst ein „Ja“ belebt ihn wieder.
            reply.order.era = -1
        self._reply = None
        self._flushing = reply
        reply.stop()

    def _cut(self) -> None:
        """Laufende Antwort sofort beenden."""
        if reply := self._reply:
            self._silence(reply)
            self._settling = self._spawn(self._settle(reply, cut=True))
            self._quiet_since = self._now()
            self._refresh()

    @staticmethod
    async def _heard_out(reply: Reply) -> None:
        """Wie weit es kam, meldet das Geraet gleich nach dem Verstummen. Ist es fort, kommt darauf nichts mehr."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(reply.flushed.wait(), 0.4)
        reply.flushed.set()

    async def _settle(self, reply: Reply, *, cut: bool) -> None:
        """Ins Gedaechtnis kommt nur, was zu hoeren war."""
        if cut:
            await self._heard_out(reply)
        heard, shown = reply.heard(), reply.shown()
        partial = cut and len(shown) < len(reply.text.strip())
        if (order := reply.order) and order.made and (order.outside or order.served):
            for entry in reply.entries:
                entry.strange = True
        self._memory.add(*reply.entries)
        if reply.entries or reply.own_text():  # „Ich bin so weit“ aendert nichts daran, worauf er mit „Ja“ antwortet.
            self._spoke = reply.own_text()  # Ganz, denn das „Ja“ kommt oft schon, bevor die Frage verklungen ist.
        if heard:
            self._memory.add(Entry("assistant", heard + "…" if partial else heard, turn=reply.turn))
        if cut:
            self._outdated()
            self._look()
        self._said_at = self._now()
        if reply.released.is_set():  # Sonst weiss davon noch niemand.
            self._send({"type": "agent_end", "id": reply.number, "text": shown, "cut": partial})

    def _on_played(self, number: int, samples: int, flushed: bool) -> None:
        for reply in (self._reply, self._flushing):
            if reply and reply.number == number:
                reply.on_played(samples)
                if flushed:
                    reply.flushed.set()

    # --- Text der Antwort erzeugen ------------------------------------------------

    def _tools(self) -> list[dict[str, Any]]:
        return [*TOOLS, *BELL_TOOLS, *(self.hub.tool_specs() if self.settings.mode == "mcp" else [])]

    def _system(self) -> dict[str, Any]:
        servers = [name for name, connection in self.hub.connections.items() if connection.available]
        # Wie die Feeds heissen, steht nicht hier, sonst laese Muse bei jedem neuen alles noch einmal.
        servers[:0] = [service.active[0].server for service in self.hub.built_in if service.active]
        return {"role": "system", "content": prompts.system(self.settings, datetime.now(), servers, self._notebook)}

    async def _compose(self, reply: Reply, decision: bool | None = None) -> None:
        """Antwort schreiben lassen. `decision` beantwortet eine offene Frage nach Zustimmung."""
        try:
            if self._settling:  # Ein Fehler darin ist schon gemeldet und soll nicht auch noch diese Antwort kosten.
                await asyncio.wait([self._settling])
            if reply.order:
                reply.order.foreign = any(entry.strange for entry in self._memory.entries)
            self._name_model(reply)
            if decision is not None:
                await reply.released.wait()
                if pending := self._desk.take_pending(decision):
                    if pending.order and not turns.only_hush(reply.entries[0].text):  # „Stopp“ beendet mit der Frage den ganzen Auftrag.
                        reply.order, pending.order.era = pending.order, self._era
                    if decision:
                        if pending.connection is self.hub.browser:
                            said = pending.connection.announce(pending.tool, json.dumps(pending.arguments))
                            reply.aside(f"Gut, i{said[1:]}")  # Sie beginnen alle mit „Ich“.
                        else:
                            reply.aside(prompts.step(pending.tool.server, pending.tool.title, 0, "Gut,"))
                        await self._carry_out(reply, pending.call(), self._desk.approved(pending), lasting=not pending.tool.read_only)
                    else:
                        self._record(reply, pending.call(), prompts.DECLINED)
            if self._is_muse:
                await self._catch_up(reply)
            await self._converse(reply)
        except Refused as error:
            log.error("Anfrage abgelehnt: %s", error)
            await reply.released.wait()
            self._notice("error", "Das Sprachmodell konnte diese Anfrage nicht verarbeiten. Hilft ein neuer Versuch nicht, lösche den Verlauf.")
        except ModelError as error:
            log.error("%s", error)
            await reply.released.wait()
            self._on_crash()  # Damit ist auch diese Antwort zu Ende.
            return
        except Exception as error:  # Das Gespraech soll auch nach einem Fehler weitergehen koennen.
            self._report(error)
        reply.close()
        await reply.released.wait()
        if self._looking:
            self._looking.cancel()
        self._looking = self._spawn(self._warm([*reply.entries, Entry("assistant", reply.own_text())]))

    async def _catch_up(self, reply: Reply) -> None:
        """Muse antwortet erst, wenn es alles gelesen hat, was gerade gilt. Muss es dafuer noch lesen, sagt Nova das vorher."""
        if self._looking and not self._looking.done():
            self._looking.cancel()
            await asyncio.wait([self._looking])
        if not self._ready():
            reply.aside(prompts.READING_AGAIN)
            try:
                await self._read_in(reply.entries)
            except Exception as error:
                await reply.released.wait()
                self._stumble(error)
        reply.muse = self._known

    def _name_model(self, reply: Reply) -> None:
        """Nach dem Sprachmodell gefragt, soll Nova wissen, wer antwortet. War Muse noch nie dran, bleibt die Anfrage, wie sie ist."""
        if reply.entries and self._met_muse and turns.asks_for_model(reply.entries[0].text):
            reply.entries[0].remark(prompts.WHO_ANSWERS["muse" if self._is_muse else "failed" if self._failed else "gemma"])

    def _messages(self, more: list[Entry], muse: Beginning | None = None) -> list[dict[str, Any]]:
        return [muse[0] if muse else self._system(), *(entry.message() for entry in self._past(more))]

    def _past(self, more: Iterable[Entry] = ()) -> list[Entry]:
        """Der Verlauf, wie ihn das geladene Modell bekommt: Gemma alles, Muse nur, was es beim Laden mitgenommen hat und was seitdem dazukam."""
        entries = self._memory.entries
        if self._is_muse:
            entries = [entry if entry.turn >= self._muse_sees else entry.sightless() for entry in entries if entry.turn >= self._muse_from]
        return [*entries, *more]

    @staticmethod
    def _record(reply: Reply, call: ToolCall, result: str) -> None:
        reply.entries += [Entry("assistant", calls=[call.entry()], turn=reply.turn), Entry("tool", result, call_id=call.id, turn=reply.turn)]
        if reply.order:
            reply.order.results.append(reply.entries[-1])

    async def _carry_out(self, reply: Reply, call: ToolCall, work: Coroutine[Any, Any, str], *, lasting: bool) -> None:
        """Aufruf ausfuehren und merken. `lasting`: Er laeuft weiter, wenn der Nutzer dazwischenspricht, und steht deshalb schon vorher im Verlauf."""
        if lasting:
            self._record(reply, call, prompts.INTERRUPTED)
            entry = reply.entries[-1]
            entry.text = await work
        else:
            self._record(reply, call, await work)

    async def _run(self, reply: Reply, call: ToolCall, urged: bool) -> str:
        if self.secretary.knows(call.name):
            return self.secretary.run(call)
        found = self.hub.find(call.name)
        again = found is None or found[1].read_only or found[0] not in self.hub.built_in  # Nach einem Klick im Browser meint dieselbe Nummer etwas anderes.
        if again and (result := self._agreed(reply, call)) is not None:
            log.info("Das Modell wollte denselben Aufruf noch einmal, dem gerade zugestimmt wurde.")
            return f"{prompts.ALREADY_DONE} {result}"
        result, pending = await self._desk.run(call, reply.order, urged=urged)
        if pending:  # Server und Werkzeug nennt das Programm selbst. Darauf kann sich der Nutzer verlassen.
            mine = pending.connection is self.hub.browser
            reply.aside(pending.connection.ask(pending.tool, pending.arguments) if mine else f"{pending.tool.server}, {pending.tool.title}.")
        return result

    @staticmethod
    def _agreed(reply: Reply, call: ToolCall) -> str | None:
        """Was dabei herauskam, falls der Nutzer genau diesem Aufruf eben zugestimmt hat und er deshalb schon gelaufen ist"""
        for made, result in itertools.pairwise(reply.entries):
            for earlier in made.calls:
                if earlier["id"].startswith(AGREED) and earlier["function"]["name"] == call.name:
                    with contextlib.suppress(ValueError):
                        if json.loads(earlier["function"]["arguments"]) == json.loads(call.arguments):
                            return result.text
        return None

    async def _remind(self, reply: Reply, call: ToolCall) -> None:
        """Den Satz mit der ausgerechneten Zeit spricht das Programm selbst, und zwar sofort."""
        order = reply.order
        outside = order is not None and (order.outside or any(self.hub.find(name) for name in order.made))
        if outside and call.name in ("erinnerung_stellen", "erinnerung_aendern") and self._alarmed(reply) != "ordered":  # Auftraege aus Webseiten und E-Mails zaehlen nicht.
            self._record(reply, call, prompts.NOT_ASKED)
            return
        answer = self.bell.run(call)
        self._record(reply, call, answer.result)  # Noch vor dem Warten: Gestellt ist es schon, auch wenn der Nutzer jetzt dazwischenspricht.
        if answer.spoken:
            reply.write(await self.bell.wording(answer) + " ", whole=True)
            reply.announced = True
            more = wants_more(order.said) or any(not self.bell.knows(name) for name in order.made) if order else wants_more(reply.entries[0].text)
            reply.finished = not answer.done or not more

    async def _converse(self, reply: Reply) -> None:
        """Modell und Werkzeuge im Wechsel, bis eine gesprochene Antwort da ist."""
        tools, choice, empty = reply.muse[1] if reply.muse else self._tools(), "auto", False
        order, stuck = reply.order, 0
        for step in itertools.count():
            if last := order.steps >= MAX_STEPS or stuck >= STUCK if order else step == MAX_ROUNDS:
                choice = "none"
                if order:
                    reply.entries.append(Entry("user", note=prompts.LAST_STEP, turn=reply.turn))
            self._make_room(reply, tools)
            calls, said, honest = await self._write(reply, tools, choice)
            if not calls and reply.announced and not (order and self._only_promised(reply, said)):
                return
            if not calls and not said.strip():  # Kommt kaum vor. Schweigen waere aber das Schlimmste, vor allem nach „Ich schaue kurz nach“.
                log.warning("Das Modell hat nichts geschrieben.")
                if not empty and not last:
                    empty = True
                    continue
                if order or not reply.own_text():
                    reply.write(prompts.SPEECHLESS)
                return
            if last:
                if not honest:
                    reply.write(prompts.NOT_DONE)
                return
            if choice == "auto" and not calls and (not honest or self._only_promised(reply, said)):
                log.info("Das Modell hat etwas behauptet, ohne ein Werkzeug zu benutzen. Der Aufruf wird erzwungen.")
                choice = "required"
                reply.ahead = order is not None and turns.announces(said)
                reply.pause()
                continue
            if not calls:
                return
            urged, choice, empty = choice == "required", "auto", False
            reply.pause()
            await reply.released.wait()
            stuck += 1
            for call in calls:
                if order and order.steps >= MAX_STEPS:
                    self._record(reply, call, prompts.NO_MORE_STEPS)
                    continue
                if order:
                    self._count(reply, call)
                if self.bell.knows(call.name):
                    await self._remind(reply, call)
                    stuck = 0
                    continue
                found = self.hub.find(call.name)
                lasting = found is not None and not found[1].read_only and found[0] not in self.hub.built_in
                await self._carry_out(reply, call, self._run(reply, call, urged), lasting=lasting)
                if not reply.entries[-1].text.startswith((prompts.ALREADY_READ, prompts.DONE_BEFORE)):
                    stuck = 0
            if reply.finished:
                return
            if order:
                await self._cool_down(reply)

    def _count(self, reply: Reply, call: ToolCall) -> None:
        """Ein Schritt beginnt. Stehen in einer Runde mehrere Aufrufe, ist nur der erste schon angesagt."""
        order = reply.order
        if not reply.ahead and not (self.secretary.knows(call.name) or self.bell.knows(call.name)):
            self._fill(reply, call.name, arguments=call.arguments)
        reply.ahead = False
        order.steps += 1
        order.made.append(call.name)
        if self.secretary.knows(call.name):
            order.kept = True
        if not self.bell.knows(call.name):
            reply.announced = False  # Nach einer Erinnerung geht der Auftrag weiter wie zuvor.

    async def _write(self, reply: Reply, tools: list[dict[str, Any]], choice: str) -> tuple[list[ToolCall], str, bool]:
        """Eine Anfrage an das Modell. Der dritte Wert ist False, wenn es eine Erledigung erfunden hat."""
        begun, calls, said = self._now(), [], ""
        if self.hub.browser:
            self.hub.browser.catch_up()
        wished, unasked = self._wished(reply), self._unasked(reply)
        offered = wished != "ordered" and self._offered(reply)
        alarmed = self._alarmed(reply)
        made = [call["function"]["name"] for entry in reply.entries for call in entry.calls] + (reply.order.made if reply.order else [])
        reminded = any(map(self.bell.knows, made))
        acted, guard = self._acted(reply), Chunker()
        held, skipping, owed, swallowed = "", False, False, ""

        def sift(part: str, last: bool = False) -> str | None:
            """Was davon gesagt werden darf. None: Das Modell tut nur so, als haette es etwas erledigt."""
            nonlocal held, skipping, owed
            if skipping:  # Der Rest eines Satzes, dessen Anfang schon wegfiel
                skipping = not turns.ends_sentence(part)
                return ""
            if reply.announced:
                return "" if turns.promises_reminder(part) or turns.only_confirms(part) or turns.claims_note(part) else part
            if alarmed == "ordered" and not reminded and (turns.promises_reminder(part) or (not acted and turns.claims_note(part))):
                return None
            if alarmed == "" and turns.promises_reminder(reply.text[-80:].rpartition(". ")[2] + part):
                self._leave_out(reply)
                skipping = not turns.ends_sentence(part)
                return ""
            if unasked or offered:
                part, held = held + part, ""
                if not last and ((unasked and turns.may_pretend(part)) or (offered and turns.may_offer(part))):
                    held = part
                    return ""
                if offered and turns.offers_note(part) and turns.ends_sentence(reply.text):  # Ist es schon alles, was er sagt, bleibt es stehen.
                    skipping = not turns.ends_sentence(part)
                    return ""
                start = reply.text if reply.text.rstrip()[-1:].isalnum() else ""  # Ein langer Satz wird auch mitten zwischen zwei Woertern geteilt.
                if unasked and turns.pretends_note(start + part):
                    self._leave_out(reply)
                    skipping = not turns.ends_sentence(part)
                    return ""
                if reply.shortened and reply.text.rstrip().endswith(","):
                    part = turns.go_on(part)
            if (acted and not reply.order) or not self._made_up(reply, part, wished):
                return part
            if reply.order and turns.announces(part) and not turns.claims_action(part):  # „Ich notiere das jetzt.“ Folgt der Aufruf, stimmt es.
                owed = True
                return part
            return None

        def write(part: str) -> None:
            nonlocal swallowed
            if reply.own_text() or not part.strip():
                reply.write(part, whole=True)
            else:
                self._open(reply, part)
                swallowed = "" if reply.own_text() else part

        async with contextlib.aclosing(self._llama.chat(self._messages(reply.entries, reply.muse), tools, tool_choice=choice)) as events:
            async for event in events:
                if not reply.first_ms:
                    reply.first_ms = int((self._now() - begun) * 1000)
                match event:
                    case str():
                        said += event
                        for part in guard.feed(event):
                            if (part := sift(part)) is None:
                                return [], said, False
                            write(part)
                    case ToolStart():
                        write(sift("".join(guard.flush()), last=True) or "")
                        self._fill(reply, event.name, said)
                    case ToolCall():
                        calls.append(event)
                    case Usage():
                        self._memory.calibrate(self._characters(reply, tools, said), event.prompt + event.written, muse=bool(reply.muse))
        if (part := sift("".join(guard.flush()), last=True)) is None:
            return [], said, False
        write(part)
        if swallowed and not calls:  # „Hm.“ war schon die ganze Antwort. Dann ist es besser als nichts.
            reply.write(swallowed, whole=True)
        if reply.shortened and not calls:
            reply.write(" verstanden." if reply.text.endswith(",") else "" if reply.own_text() else prompts.UNDERSTOOD)
        return calls, said, bool(calls) or not owed

    def _open(self, reply: Reply, text: str) -> None:
        """So beginnt die Antwort. „Ah,“ oder „Klar,“ faellt weg, wenn es schon in einer der letzten drei stand: Im Prompt liess sich das nicht abstellen.
        Und manchmal geht ein Laut voraus."""
        before = [entry.text for entry in self._memory.entries if entry.role == "assistant" and entry.text][-3:]
        if (word := turns.opening(text)) and word in map(turns.opening, before):
            text = turns.without_opening(text)
        moment = replace(reply.moment, solemn=True) if reply.text or self._solemn() else reply.moment
        choice = self._sounds.choose(moment, text, self._now())
        if choice.sound:
            reply.utter(choice.sound, recording(choice.sound), choice.until)
        reply.write(choice.text, whole=True, spoken=choice.spoken)

    @staticmethod
    def _leave_out(reply: Reply) -> None:
        """Das Modell sagt gern „Habe ich notiert“, auch wenn niemand darum gebeten hat. Der Nutzer wuerde sich darauf verlassen."""
        log.info("Ein Satz fiel weg: Er behauptete eine Notiz oder versprach eine Erinnerung, die es nicht gibt.")
        reply.shortened = True

    @staticmethod
    def _acted(reply: Reply) -> bool:
        """Lief in dieser Antwort oder fuer diesen Auftrag schon ein Werkzeug?"""
        return any(entry.role == "tool" for entry in reply.entries) or (reply.order is not None and reply.order.steps > 0)

    @staticmethod
    def _carried(reply: Reply) -> str:
        """Der Auftrag, der in dieser Antwort nur weitergeht, etwa nach einem „Ja“"""
        return reply.order.said if reply.order and reply.order.steps and reply.order.said != reply.entries[0].text else ""

    def _wished(self, reply: Reply) -> Literal["", "maybe", "ordered"]:
        """Hat der Nutzer etwas fuer das Notizbuch verlangt? Nach einer Notiz kann „Und das Dach 300“ die naechste sein, nach einem Angebot ein „Ja“."""
        said = reply.entries[0].text
        if (order := self._carried(reply)) and turns.about_notebook(order) and not turns.only_asks(order) and not self._forbidden(order):
            return "ordered"
        if not said or turns.only_asks(said) or self._forbidden(said):
            return ""
        if turns.about_notebook(said):
            return "ordered"
        if not (entries := self._memory.entries) or turns.refuses(said):
            return ""
        heard = entries[-1].text if entries[-1].role == "assistant" and self._spoke.endswith("?") else ""
        if heard and turns.names_notebook(self._spoke) and (heard.endswith("?") or turns.may_offer(heard.rstrip("…"))):  # Er hat es angeboten.
            return "ordered" if turns.approval(said) else "maybe"
        before = [entry for entry in entries if entry.turn == entries[-1].turn]
        if heard and len(before) == 2 and turns.about_notebook(before[0].text) and not self._forbidden(before[0].text):
            return "maybe"  # Er hat nach etwas gefragt, das zum Auftrag noch fehlte.
        return "maybe" if self._just_noted() and not turns.only_thanks(said) else ""

    def _alarmed(self, reply: Reply) -> Literal["", "asked", "ordered"]:
        """Hat der Nutzer eine Erinnerung oder einen Wecker verlangt oder danach gefragt? Auch seine Antwort auf „Um wie viel Uhr?“ ist ein Auftrag."""
        said = reply.entries[0].text
        if turns.about_reminder(said) or turns.about_reminder(self._carried(reply)):
            return "ordered"
        if turns.names_reminder(said):
            return "asked"
        if said and self._spoke.endswith("?") and not turns.refuses(said):
            before = [entry.text for entry in self._memory.entries if entry.role == "user" and entry.text][-2:]
            if any(turns.about_reminder(text) for text in before) or (turns.names_reminder(self._spoke) and turns.approval(said)):
                return "ordered"
        return "asked" if any(call["function"]["name"].startswith("erinnerung") for entry in self._memory.entries[-6:] for call in entry.calls) else ""

    def _just_noted(self) -> bool:
        """Kam in der Runde davor etwas ins Notizbuch?"""
        entries = self._memory.entries
        calls = [call["function"]["name"] for entry in entries if entry.turn == entries[-1].turn for call in entry.calls]
        return any(name in ("notieren", "notizen_aendern") for name in calls)

    def _forbidden(self, said: str) -> bool:
        """Soll etwas gerade nicht ins Notizbuch? Schreibt der Agent mit, ist dasselbe ein Auftrag: Er soll damit aufhoeren."""
        return turns.forbids_note(said) and self.secretary.topic is None

    def _unasked(self, reply: Reply) -> bool:
        """Kann es in dieser Antwort nichts zu notieren geben?"""
        said = reply.entries[0].text
        if not said or self._served() or self.secretary.topic or self._acted(reply):  # Vielleicht notiert ein Dienst.
            return False
        used = any(entry.role == "tool" for entry in self._memory.entries)
        if (used and turns.only_asks(said)) or self._just_noted():  # Dann kann „Ja, ist gespeichert“ stimmen.
            return False
        if turns.wants_wording(said):  # „Ich habe mir den Termin notiert“ sagt dann der Nutzer.
            return False
        return not self._wished(reply) and (turns.forbids_note(said) or not turns.names_notebook(said))

    def _offered(self, reply: Reply) -> bool:
        """Waere ein „Soll ich das notieren?“ ueberfluessig? Einmal darf das Modell fragen, danach weiss der Nutzer, dass es geht."""
        said = reply.entries[0].text
        if self._served() or self._acted(reply) or not said:  # Hier kann ein Dienst gemeint sein, oder das Programm verlangt die Frage selbst.
            return False
        if self._just_noted() or turns.words(said)[:1] == ["ja"]:  # Dann klaenge ein blosses „Alles klar“, als waere es notiert.
            return False
        return self.secretary.topic is not None or any(entry.role == "assistant" and turns.offers_note(entry.text) for entry in self._memory.entries)

    def _served(self) -> bool:
        """Hat das Modell gerade Werkzeuge von Diensten?"""
        return self.settings.mode == "mcp" and bool(self.hub.tool_specs())

    def _made_up(self, reply: Reply, part: str, wished: str) -> bool:
        """Tut das Modell nur so, als liefe ein Werkzeug? Nach Zustimmung fragen darf es erst, wenn der Aufruf auch bereitliegt."""
        order, acted = reply.order, self._acted(reply)
        if wished and not (order and order.kept) and turns.claims_note(part, ordered=wished == "ordered", writing=self.secretary.topic is not None):
            return True
        if acted or not self._served():  # Ohne Dienste kann es nur ums Notizbuch gehen, und dafuer muss der Nutzer etwas verlangt haben.
            return False
        used = any(entry.role == "tool" for entry in self._memory.entries)  # Dann darf es auch von Erledigtem sprechen.
        return (not used and turns.claims_action(part)) or (not reply.own_text() and turns.asks_to_act(part) and "notieren" not in part)

    def _only_promised(self, reply: Reply, said: str) -> bool:
        ordered = self._served() or self._wished(reply) == "ordered" or self._alarmed(reply) == "ordered"
        if not ordered or not self._acted(reply):
            return ordered and turns.only_promises(said)
        if reply.order is None or not turns.only_announces(said) or (reply.order.kept and turns.claims_note(said)):
            return False
        return not any(reply.order.results[-1].text.startswith(open_) for open_ in _LEFT_OPEN)  # „Ich suche weiter und melde mich“ ist dann richtig.

    def _fill(self, reply: Reply, function: str, said: str = "", arguments: str | None = None) -> None:
        """Sagen, was gleich geschieht, noch bevor das Modell die Angaben dazu schreibt. Im Agent-Modus vor jedem Schritt, ausser es hat es in dieser Runde mit
        `said` schon selbst getan, sonst nur ganz am Anfang. Bei Rueckfragen spricht das Modell ohnehin gleich.
        `arguments` gibt es erst beim fertigen Aufruf. Die eingebauten Dienste warten darauf, denn sie nennen den Artikel oder den Knopf beim Namen."""
        order = reply.order
        if reply.ahead or (order is None and reply.text):
            return
        if order and turns.announces(said):
            reply.ahead = True
        elif helper := next((helper for helper in (self.secretary, self.bell) if helper.knows(function)), None):
            reply.aside(helper.filler(function))
            reply.ahead = order is not None
        elif order and (found := self.hub.find(function)):
            own = found[0] in self.hub.built_in
            if (own and arguments is None) or self._desk.asks(*found, order, given(arguments or "")):
                return
            reply.aside(found[0].announce(found[1], arguments) if own else prompts.step(found[1].server, found[1].title, order.steps))
            reply.ahead = True

    # --- Gedaechtnis und Ruhe -----------------------------------------------------

    def _characters(self, reply: Reply | None = None, tools: list[dict[str, Any]] | None = None, said: str = "") -> int:
        """Laenge der ganzen Anfrage in Zeichen."""
        more, muse = (reply.entries, reply.muse) if reply else ([], None)
        fixed = len((muse[0] if muse else self._system())["content"]) + len(json.dumps(tools, ensure_ascii=False) if tools else "")
        return fixed + len(said) + sum(entry.size() for entry in self._past(more))

    def _filled(self) -> int:
        """So viele Token hat der Verlauf fuer das geladene Modell."""
        return self._memory.estimate(sum(entry.size() for entry in self._past()), muse=self._is_muse)

    def _room(self) -> int:
        """So viele darf er haben. Viele Werkzeuge lassen weniger Platz."""
        tools = self._tools()
        fixed = (len(self._system()["content"]) + len(json.dumps(tools, ensure_ascii=False) if tools else "")) / CHARS_PER_TOKEN
        return max(1000, min(MEMORY_TOKENS, int((MUSE_CONTEXT if self._is_muse else CONTEXT) - fixed - ANSWER - 2500)))

    def _forget(self, keep: int) -> None:
        if self._memory.forget(keep, muse=self._is_muse):
            first = self._memory.entries[0].turn if self._memory.entries else 0
            log.info("Verlauf gekuerzt, er beginnt jetzt mit Runde %d", first)
            self._send({"type": "forgotten", "turn": first})
            self._known = None  # Den gekuerzten Verlauf muss Muse neu lesen, und das dauert.
            self._outdated(relearn=True)

    def _make_room(self, reply: Reply, tools: list[dict[str, Any]]) -> None:
        """Lange Ergebnisse von Werkzeugen koennen den Kontext mitten in einer Antwort sprengen. Bei einem Auftrag bleiben dann nur die letzten zwei ganz, alle
        davor werden auf einmal kurz: Jede Aenderung weiter vorn liest Muse neu ein. Erst danach wird Altes vergessen, und notfalls werden auch sie gekuerzt."""

        def full() -> bool:
            room = (MUSE_CONTEXT if reply.muse else CONTEXT) - ANSWER - 500
            return self._memory.estimate(self._characters(reply, tools), muse=bool(reply.muse)) > room

        if reply.order and full():
            for entry in reply.order.results[:-2]:
                if len(entry.text) > SHORT + len(_CUT):
                    entry.text = entry.text[:SHORT] + _CUT
        if full():
            self._forget(1000)
        while full():
            longest = max((entry for entry in reply.entries if entry.role == "tool"), key=lambda entry: len(entry.text), default=None)
            if longest is None or len(longest.text) < 400:
                return
            longest.text = longest.text[: len(longest.text) // 2] + _CUT

    def _tidy_memory(self) -> None:
        """In einer ruhigen Phase das Aelteste vergessen. Kleine Schritte wuerden jede Antwort bremsen."""
        room = self._room()
        if self._filled() > room:
            self._forget(min(KEEP_TOKENS, room // 2))
        most, keep = MUSE_IMAGES if self._is_muse else (MAX_IMAGES, KEEP_IMAGES)
        if sum(len(entry.images) for entry in self._past()) > most:
            self._memory.drop_images(0 if last_screen(self._past()) else keep)  # Vom Bildschirm kommt danach alles neu.
            self._known = None
            self._outdated()

    def _forget_all(self) -> None:
        if self._settling:  # Sonst truege die eben unterbrochene Antwort sich gleich wieder ins Gedaechtnis ein.
            self._settling.cancel()
        self._drop_speech()
        if self._reply:
            self._silence(self._reply)
        self._desk.cancel_all()
        self._memory.clear()
        self._end_orders()
        self._news.clear()
        erased = self.transcript.clear()
        self._camera.album.clear()
        self.secretary.forget()
        for service in self.hub.built_in:
            service.forget()
        self._last_time = None
        self._slack, self._echoes, self._unanswered = 0.0, 0, 0
        self._outdated(relearn=True)
        self._send({"type": "cleared"})
        if not erased:
            text = "Die Datei mit dem Verlauf ließ sich nicht löschen, ein anderes Programm hält sie offen. Schließe es und klicke noch einmal auf „Verlauf löschen“."
            self._notice("error", text)
        self._refresh()

    async def _warm(self, more: list[Entry] | None = None) -> None:
        """Den Verlauf schon einlesen, in den Modi mit Bild samt dem neuesten Bild. Die naechste Antwort beginnt dann bis zu einer Sekunde frueher."""
        self._cold, self._read_on = False, date.today()
        newest = self._camera.newest
        self._seen, self._looked_at = newest and newest.after(self._seen), self._now()
        upcoming = [*(more or []), Entry("user", images=self._unseen(self._seen, more) if self._seen else ())]
        if not self._is_muse:
            await self._llama.warm(self._messages(upcoming), self._tools())
            return
        try:
            await self._read_in(upcoming)
        except Exception as error:
            self._stumble(error)

    async def _read_in(self, more: list[Entry]) -> None:
        """Muse liest Anweisungen, Werkzeuge und Verlauf, ohne zu antworten. Kannte es den Anfang schon vor dem Laden, liegt er auf der Platte."""
        beginning = self._system(), self._tools()
        if self._known != beginning:
            self._known = None  # Ab jetzt wird ueberschrieben, was Muse bisher kannte.
        fixed = len(beginning[0]["content"]) + len(json.dumps(beginning[1], ensure_ascii=False))
        self._part = 100 * fixed // (fixed + sum(entry.size() for entry in self._past(more)))
        await self._llama.begin(*beginning)
        self._part = 100
        await self._llama.read(self._messages(more, beginning), beginning[1])
        self._known, self._met_muse, self._share = beginning, True, 0

    def _on_muse_pace(self, pace: Pace) -> None:
        if pace.state == "reading" and pace.prompt and not pace.aside:
            self._share = self._part * (pace.prompt - pace.fresh + pace.read) // pace.prompt  # Was es vor einer Unterbrechung gelesen hat, zaehlt mit.
        self._on_pace(pace, "Muse")

    def _outdated(self, *, relearn: bool = False) -> None:
        """Das Eingelesene passt nicht mehr zum Verlauf oder zu den Anweisungen. `relearn`: Dann gleich mit dem neuesten Stand des Notizbuchs."""
        if self._looking:
            self._looking.cancel()
        self._seen, self._cold = None, True
        if relearn:
            self._notebook = self.secretary.overview()

    async def heartbeat(self) -> None:
        """Alles, was in ruhigen Momenten geschieht."""
        while True:
            await asyncio.sleep(BEAT)
            try:
                await self._beat()
            except Exception:  # Ohne ihn kaemen bis zum Neustart weder Ansagen noch spaete Ergebnisse, und niemand wuesste, warum.
                log.exception("Unerwarteter Fehler in einem ruhigen Moment")

    async def _beat(self) -> None:
        now = self._now()
        self._llama.hold(self._speech is not None)
        self._tell_model()
        if not self.running:
            if self._shared and self.phase != "loading" and now - self._shared_at > ALONE:
                self.share(None)
            if self.phase not in ("off", "error") or self._fetches or not self._llama.running:
                return
            if self._stopped_at and now - self._stopped_at > UNLOAD_AFTER and not self.secretary.busy:
                log.info("Sprachmodell wird entladen, um den Speicher freizugeben")
                if self._looking:
                    self._looking.cancel()
                self._known, self._failed = None, ""
                await self._llama.stop()
            elif self.phase == "off" and not self._ready():  # MCP-Server melden sich nach dem Programmstart erst nach und nach. „Gespräch starten“ soll trotzdem sofort wirken.
                self._fetch()
            return
        self._look()  # Ein ruhiger Bildschirm schickt nur ein einziges Bild. Kam es im falschen Moment, waere es sonst noch nicht eingelesen.
        if self._speech or self._reply:
            self._quiet_since = now
            return
        if self._forgotten() and (self._leaving is None or self._leaving.done()):
            self._leaving = self._spawn(self._take_leave())
        quiet = now - self._quiet_since
        if quiet < 0.8 or not self._llama.running:
            return
        self._tidy_memory()
        if not self._ready():  # Muse muss neu lesen. Das geht vor allem, was Nova von sich aus sagen koennte.
            if self._cold or self._looking is None or self._looking.done():
                self._looking = self._spawn(self._warm())
            return
        if self._read_on != date.today() and not self._is_muse:  # Ein Gespraech ueber Mitternacht: Sonst wartete die erste Frage am Morgen darauf.
            self._outdated()
        waiting = self._desk.pending is not None  # Sonst gaelte ein „Ja“ zu etwas anderem als Zustimmung.
        if self._late and not waiting and self._there.is_set():
            title, result, order = self._late.popleft()
            if order.era == self._era:
                self._speak_up(prompts.late_step(title, result, order.said), order=order)
            else:  # Der Nutzer hat ihn inzwischen unterbrochen.
                self._speak_up(prompts.late_result(title, result), strange=True)
        elif self._news and not waiting and self._there.is_set():
            self._speak_up(self._news.popleft(), strange=True)  # Darunter sind auch spaete Ergebnisse.
        elif self._cold:
            self._looking = self._spawn(self._warm())
        elif self.settings.followup and not waiting and min(quiet, now - self._said_at) > self.settings.followup and self._unanswered < 2 and self._mic_on:
            self._unanswered += 1
            self._speak_up(prompts.SILENCE)

    # --- Kamera und Bildschirm ----------------------------------------------------

    def share(self, source: str | None) -> None:
        """Dieses Fenster oder diesen Monitor sehen, bei None nichts mehr. Das gilt, bis der Modus wechselt oder das Gespraech endet, egal wer den Ton hat."""
        if self._shared:
            self._shared.close()
        self._shared = None
        if source and self.settings.mode == "screen":
            later = asyncio.get_running_loop().call_soon_threadsafe
            self._shared = screen.Share(source, lambda *news: later(self._on_shot, *news), lambda *news: later(self._on_sight, *news))
            self._shared_at = self._now()
        elif self.sight != _NOTHING:
            self._tell_sight(None, "lost")
        self.on_blind()

    def _on_shot(self, share: screen.Share, jpeg: bytes) -> None:
        if share is self._shared and share.state == "live":  # Sonst war es noch unterwegs, als das Fenster schon weg war.
            self._shots += 1
            self.on_picture(self._shots, jpeg)

    def _on_sight(self, share: screen.Share, state: screen.State) -> None:
        if share is not self._shared:
            return
        if state != "live":
            self.on_blind()
        self._tell_sight(share.source, state)
        if share.source is None:
            self._notice("warn", _GONE)
        elif share.source["id"] != self.settings.screen_source:
            self._on_settings({"screen_source": share.source["id"]})

    def _tell_sight(self, source: dict[str, Any] | None, state: screen.State) -> None:
        self.sight = {"source": source, "state": state}
        self._send({"type": "sight", **self.sight})

    def on_view(self, there: bool) -> None:
        """Eine Ansicht des Geraets mit dem Ton kommt oder geht. Das zaehlt nur fuer die Kamera, den Bildschirm nimmt der PC selbst auf."""
        if self.settings.mode == "vision":
            self.tell_camera() if there else self.on_blind()

    def on_photo(self, number: int, jpeg: bytes) -> None:
        """Bild der Kamera. Nach dem Wechsel zu PC Vision ist vielleicht noch eines unterwegs."""
        if self.settings.mode == "vision":
            self.on_picture(number, jpeg)

    def on_picture(self, number: int, jpeg: bytes) -> None:
        if not self.running or self.settings.mode not in _SIGHTED:
            return
        self._camera.add(number, jpeg, _SIGHTED[self.settings.mode])
        self._pictured_at = self._now()
        self._sighted.set()
        self._look()

    def picture(self, number: int) -> bytes | None:
        """Das Bild zu einem Satz im Verlauf, solange es das noch gibt"""
        return self._camera.album.find(number)

    def on_blind(self) -> None:
        """Die Kamera ist zu, die Freigabe beendet oder das Fenster minimiert. Das letzte Bild gilt dann nicht mehr."""
        self._camera.clear()
        self._seen = None
        self._sighted.set()

    def _look(self) -> None:
        """Hat sich auf dem Bild etwas veraendert, das neue Bild schon einlesen, moeglichst bevor die Frage dazu kommt."""
        newest, speech = self._camera.newest, self._speech
        if self._reply or (speech and speech.text) or (self._looking and not self._looking.done()) or not self._ready():
            return
        nobody = speech is None and self._now() - self._said_at > (DROWSY if self.muted else DOZING)
        if nobody or not self._there.is_set():  # Vor bewegtem Bild rechnete die Grafikeinheit sonst stundenlang fuer niemanden.
            return
        if newest is None or (self._seen and not newest.differs(self._seen, calm=self._now() - self._pictured_at > CALM)):
            return
        if speech or self._now() - self._looked_at > (MUSE_LOOKS_EVERY if self._is_muse else LOOK_EVERY):
            self._looking = self._spawn(self._warm())

    def _pick_picture(self) -> Picture | None:
        if self.settings.mode == "vision" and self._now() - self._pictured_at > CAMERA_STALLS:  # Eine andere App am Handy kann die Kamera wegnehmen, ohne dass
            self.on_blind()  # die Seite davon erfaehrt.
        newest, seen = self._camera.newest, self._seen
        if newest is None:
            films = self.settings.mode == "vision"
            if (films or self.sight["state"] == "lost") and not self._blind_noted and self._now() - self._camera_since > CAMERA_STARTS:
                self._blind_noted = True
                self._notice("warn", _NO_SCREEN if not films else _NO_APP if self.clients.covered else _NO_CAMERA)
            return None
        if self.settings.mode == "screen":
            return newest.after(seen)
        return newest if seen is None or newest.differs(seen) else seen

    def _unseen(self, picture: Picture, more: list[Entry] | None = None) -> tuple[Part, ...]:
        """Ausschnitte des Bildschirms, die das Sprachmodell noch nicht kennt. Ein Kamerabild kommt immer ganz mit."""
        known = last_screen(self._past(more or []))
        if {(part.label, part.grid) for part in known.values()} != {(part.label, part.grid) for part in picture.parts}:  # Etwas anderes ist freigegeben, oder Altes ist vergessen.
            return picture.parts
        return tuple(part for part in picture.parts if part.differs(known[part.label]))

    def _camera_state(self) -> dict[str, Any]:
        return {"type": "camera", "on": self.running and self.settings.mode == "vision", "width": self.settings.image_width}

    def tell_camera(self) -> None:
        """Der Ansicht des Geraets mit dem Ton sagen, ob sie filmen soll. Bisherige Bilder gelten nicht mehr."""
        self._camera.clear()
        self._seen = None
        self._sighted.clear()
        self._camera_since, self._blind_noted = self._now(), False
        self._send(self._camera_state())
        if self.settings.mode != "screen":
            if self.clients.covered:
                self._sighted.set()
        elif self._shared and self._shared.state in (None, "live"):  # None: gerade erst gewaehlt
            self._shared.again()  # Das einzige Bild eines ruhigen Fensters kam vielleicht, bevor jemand zugehoert hat.
        else:
            self._sighted.set()

    # --- Einstellungen --------------------------------------------------------------

    def set_mode(self, mode: Mode, by: str) -> None:
        """`by`: Dieses Geraet hat gewaehlt. Bei PC Vision fragt nur seine Seite, was Nova sehen soll."""
        if mode != self.settings.mode:
            if (reply := self._reply) and reply.order and not reply.closed:  # Auch wenn beide Modi dasselbe Modell haben oder gerade eine Frage offen ist
                self._cut()
            self._end_orders()
            self._on_settings({"mode": mode})
            self._desk.drop_pending()
        self._send({"type": "mode", "mode": mode, "by": by})

    def _on_settings(self, values: dict[str, Any]) -> None:
        old, before = self.settings, self._choice()
        try:
            new = old.changed(values)
            if new.voice not in VOICES:
                raise ValueError(new.voice)
        except ValueError:
            self._notice("warn", "Diese Einstellung ist ungültig und wurde nicht übernommen.")
            new = old
        self.settings = new
        if new != old:
            try:
                new.save()
            except OSError:  # Sonst gaelte die Aenderung nur halb, und ein Moduswechsel luede das andere Modell nicht.
                log.exception("Einstellungen lassen sich nicht speichern")
                self._notice("error", "Die Einstellungen ließen sich nicht speichern. Was du geändert hast, gilt nur bis zum nächsten Start.")
        self._send({"type": "settings", "values": new.model_dump()})
        if new.voice != old.voice:
            self._spawn(self._speaker.prepare(new.voice))
        if (new.mode, new.name, new.instructions) != (old.mode, old.name, old.instructions):  # Zwischen Sprache und Bild bleiben die Anweisungen gleich.
            self._outdated(relearn=(new.name, new.instructions) != (old.name, old.instructions) or "mcp" in (new.mode, old.mode))
        if new.keep != old.keep and not self.transcript.keep(self._history if new.keep else None):
            text = "Die Datei mit dem Verlauf ließ sich nicht löschen, ein anderes Programm hält sie offen. Schließe es und schalte „Nach dem Beenden auf dem PC behalten“ noch einmal ein und aus."
            self._notice("error", text)
        if any(getattr(new, name) != getattr(old, name) for name in ("signal", "melody", "ring_minutes", "quiet_from", "quiet_to")):
            self.bell.keep()  # Auch die Handys richten sich danach.
        if self.hub.browser and new.browser != old.browser:
            self.hub.browser.switch(new.browser)
            self.on_tools_changed()
        elif self.hub.browser and new.mode != old.mode:
            self.hub.browser.rest()
        if (new.mode, new.model) != (old.mode, old.model):
            self._failed = ""  # Ein neuer Versuch mit Muse
        name, moved = self._choice(), new.mode != old.mode
        others = name == "muse" and "mcp" in (new.mode, old.mode)  # Fuer MCP bekommt Muse andere Anweisungen und Werkzeuge.
        if name != before or (moved and (others or not self._llama.running)):
            self._change_over()
        if new.mode != old.mode:
            self.share(None)
        if new.mode != old.mode or (new.mode == "vision" and new.image_width != old.image_width):
            self.tell_camera()

    def on_tools_changed(self) -> None:
        """Ein Server kommt, geht oder meldet nur seinen Zustand. Aendert sich fuer Muse nichts, soll es deshalb nicht neu lesen."""
        if self.settings.mode == "mcp" and not (self._is_muse and self._ready()):
            self._outdated(relearn=True)

    async def _preview(self, voice: str, device: str) -> None:
        self.hum(await self._speaker.say("Hallo, so klinge ich. Gefällt dir meine Stimme?", voice, self.settings.speed), device)
