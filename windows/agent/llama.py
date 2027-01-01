"""Startet, ueberwacht und befragt ein Sprachmodell. Es laeuft als eigener Prozess (llama-server) auf der Grafikeinheit."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import hashlib
import json
import logging
import os
import secrets
import socket
import subprocess
import time
from collections.abc import AsyncIterator, Callable
from ctypes import wintypes
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

import httpx

from . import heat, prompts, winjob
from .paths import BEGINNINGS, LOGS, MODELS, RUNTIME

log = logging.getLogger(__name__)

CONTEXT = 16384  # je Platz
MUSE_CONTEXT = 20480  # Muse zerlegt denselben Text in rund 9 % mehr Token.
NEEDED_GB = 24  # Belegt gemessen 22,4 GB, Muse 21,8 GB: Modell, Bildteil, zwei Kontexte und Rechenpuffer
ANSWER = 1500  # Laengste Antwort in Token: gut fuenf Minuten Sprache oder ein ausfuehrlicher Text fuer ein Werkzeug
FIRST_TOKEN = 90.0  # So lange darf das Einlesen eines sehr langen Verlaufs hoechstens dauern.
NEXT_TOKEN = 20.0
_TALK, _DESK = 0, 1  # Platz fuer das Gespraech und Platz fuer Schreibarbeiten
_CALM = 0.3  # Sekunden Ruhe im Gespraech, bevor eine Schreibarbeit weitergeht
_DISK = 30.0  # So lange darf es hoechstens dauern, Eingelesenes abzulegen oder zurueckzuholen. Gemessen 0,1 s fuer 180 MB.
_KEPT = 3  # So viele eingelesene Anfaenge bleiben liegen: fuers Reden, fuer MCP und fuer MCP mit einem Server, der erst spaeter dazukommt.
_SAME = 64  # Token: Hoechstens so viel liest llama.cpp neu, obwohl es alles schon kennt.
_DRAFT = "unfertig.tmp"
_STEP = 1000  # Zeichen: In so kleinen Schritten liest eine Schreibarbeit ein. Mitten im Schritt laesst sie sich nur schwer anhalten.
_HOT, _COOL, _REST = heat.HOT, heat.COOL, heat.REST  # Ab da macht eine Schreibarbeit Pause.
_SECOND = 1.0  # In diesem Abstand wird dabei gemessen.
_LOOP = 200  # Zeichen: Steht so viel vom Ende eines Textes wortgleich schon weiter vorn, dreht sich das Modell im Kreis (geprueft an 256 fertigen Texten).

_CHAT = "/v1/chat/completions"
_EXE = RUNTIME / "llama-vulkan" / "llama-server.exe"
_FOLDER = MODELS / "gemma-4-26b-a4b-qat"
_LOG = LOGS / "llama.log"
_ARGUMENTS = [
    "-m", str(_FOLDER / "gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf"),
    "--mmproj", str(_FOLDER / "mmproj-BF16.gguf"),
    "--image-max-tokens", "280",
    "-ngl", "99", "-fa", "on", "--load-mode", "none", "--fit", "off",
    # Zwei Plaetze mit eigenem Zwischenspeicher. Mit --swa-full genuegt es, nur neuen Text einzulesen.
    # Kleine Stapel lesen 10 % langsamer, dafuer wirkt ein Abbruch nach 1,4 statt 2,9 s. Ein Bild (280 Token) muss hineinpassen.
    "-np", "2", "-c", str(2 * CONTEXT), "-b", "384", "-ub", "384", "--swa-full", "--cache-ram", "0",
    "--chat-template-file", str(Path(__file__).with_name("gemma.jinja")),
    "--reasoning", "off", "-t", "4", "--poll", "0", "--no-ui", "--no-slots", "--offline",
]  # fmt: skip
_SAMPLING = {"temperature": 1.0, "top_p": 0.95, "top_k": 64}  # Empfehlung des Herstellers
_SOBER = {"temperature": 0.3}  # Beim Schreiben zaehlt Genauigkeit.
# Token „<|channel>“. Damit begann das Modell bei jedem sechsten Auftrag heimlich zu denken und schrieb dann endlos Ziffern. Die Vorlage schliesst den
# Kanal deshalb schon vor jeder Antwort, auch nach dem Ergebnis eines Werkzeugs. Im Original fehlt das dort.
_THINKING = 100
_UNSEEN = 60  # So viele Token ohne sichtbaren Text oder Aufruf, und die Antwort wird abgebrochen
_SELF = 19669  # Token „=self“. Damit beginnt Muse einen eigenen Gedanken. In deutschem Text kommt es nicht vor.


@dataclass(frozen=True)
class Profile:
    """Worin sich die Sprachmodelle unterscheiden. Alles andere macht `Llama` fuer jedes gleich."""

    name: str  # fuer die Anzeige
    files: tuple[Path, ...]
    arguments: list[str]
    log: Path
    context: int  # Token je Platz
    needed_gb: int  # So viel Arbeitsspeicher muss vor dem Laden frei sein.
    extras: dict[str, Any]  # Zusaetze jeder Anfrage. Sie regeln, ob das Modell vorher nachdenkt.
    casual: dict[str, Any] | None = None  # Dasselbe, wenn nur geredet wird (`Llama.casual`). None: Das macht keinen Unterschied.
    desk: dict[str, Any] | None = None  # Dasselbe fuer Schreibarbeiten nebenher. None: ebenso
    thinking: int = 0  # So viele Token darf es dabei vorher nachdenken.
    shelf: Path | None = None  # Ordner, in dem der eingelesene Anfang bis zum naechsten Laden liegen bleibt


def gemma() -> Profile:
    """Fuers Gespraech und fuers Notizbuch. Erst beim Anlegen zusammengesetzt, damit Tests und Messungen die Werte oben vorher austauschen koennen."""
    files = (_FOLDER / "gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf", _FOLDER / "mmproj-BF16.gguf")
    extras = {"chat_template_kwargs": {"enable_thinking": False}, "logit_bias": [[_THINKING, False]]}
    return Profile("Gemma", files, _ARGUMENTS, _LOG, CONTEXT, NEEDED_GB, extras)


def muse() -> Profile:
    """Gruendlicher, aber viel langsamer. Woher die Werte kommen, steht in docs/messungen.md."""
    here, folder = Path(__file__).parent, MODELS / "muse"
    model, helper = folder / "Muse-Glimmer-1.5-30B-UD-Q4_K_XL.gguf", folder / "dflash-Muse-Glimmer-1.5-30B-Q4_K_M.gguf"
    eyes = folder / "mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf"
    arguments = [
        # Der kleine Helfer raet drei Token voraus, das grosse Modell prueft sie nur noch. So schreibt es bis zu doppelt so schnell.
        "-m", str(model), "-md", str(helper), "-ngld", "99",
        "--spec-type", "draft-dflash2", "--spec-draft-n-max", "3", "--spec-draft-sampling", "probabilistic",
        "--mmproj", str(eyes), "--image-max-tokens", "280",
        "-ngl", "99", "-fa", "on", "--load-mode", "none", "--fit", "off",
        # In Stapeln zu 64 liest es mit Helfer am schnellsten ein, und ein Abbruch wirkt nach 0,6 s.
        "-np", "2", "-c", str(2 * MUSE_CONTEXT), "-b", "64", "-ub", "64", "--swa-full", "--cache-ram", "0",
        "--chat-template-file", str(here / "muse.jinja"), "-t", "4", "--poll", "0", "--no-ui", "--offline",
    ]  # fmt: skip
    files = (model, helper, eyes, here / "muse.jinja")
    orders, casual, desk = (_how_muse_thinks(thought) for thought in (prompts.THOUGHT, prompts.TALK_THOUGHT, ""))
    return Profile("Muse", files, arguments, LOGS / "muse.log", MUSE_CONTEXT, NEEDED_GB, orders, casual, desk, thinking=1500, shelf=BEGINNINGS)


def _how_muse_thinks(thought: str) -> dict[str, Any]:
    """Wie viel Muse nachdenkt. Das steht nur hier. `thought`: ein fertiger Gedanke, leer: Es denkt selbst kurz nach.

    Muse hat gelernt, vor jeder Antwort zu denken. Ganz ohne Gedanken trifft es nur 7 von 20 Aufrufen, deshalb setzt ihm die Vorlage im Gespraech einen fertigen
    vor. Damit loeste es 11 von 12 Auftraegen, im Mittel nach 35 s. Mit eigenem kurzem Nachdenken waren es genauso viele nach 37 s (docs/messungen.md).

    Zum Schreiben genuegt der fertige nicht, da denkt es selbst. In 40 Texten waren das hoechstens 570 Token. Im Gespraech geht das so nicht: `chat` bricht
    nach `_UNSEEN` Token ohne sichtbaren Text ab, und Muse bekaeme seine Gedanken beim naechsten Schritt nicht zurueck.
    """
    if not thought:
        return {"reasoning_effort": "low"}
    # Token mit einer Leerzeile sind gesperrt: Waehlt Muse nach der Antwort eines davon, muss es weiterreden und erfindet Selbstgespraeche auf Englisch.
    blank = json.loads((Path(__file__).parent / "muse_blank.json").read_text(encoding="utf-8"))
    banned = [[token, False] for token in (_SELF, *blank)]
    return {"reasoning_effort": "low", "chat_template_kwargs": {"thought": thought}, "logit_bias": banned}


class ModelError(Exception):
    """Das Sprachmodell fehlt, startet nicht oder antwortet nicht. Der Text ist fuer den Nutzer gedacht."""


class Refused(ModelError):
    """Das Sprachmodell laeuft, nimmt aber diese eine Anfrage nicht an."""


class Unloaded(ModelError):
    """Das Sprachmodell wurde absichtlich beendet. Was es nebenher schreiben sollte, beginnt mit dem naechsten von vorn."""


class _Circling(Exception):
    """Das Sprachmodell schreibt immer wieder dasselbe oder findet aus seinen Gedanken nicht heraus."""


_TROUBLE = (ModelError, httpx.HTTPError, OSError, ValueError, KeyError)  # Was beim Ablegen und Zurueckholen schiefgehen kann


class _Shelf:
    """Was ein Modell schon eingelesen hat, auf der Platte. Nach dem naechsten Laden ist es in 0,1 s zurueck, statt gut eine Minute lang neu gelesen zu werden.

    llama.cpp vergleicht beim Weiterlesen nur den Text. Ob auch Modell, Vorlage und Startoptionen dieselben sind, steckt deshalb im Dateinamen.
    """

    def __init__(self, folder: Path, profile: Profile) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        self.drop_draft()
        found = [(path.name, path.stat()) for path in (_EXE, *sorted(_EXE.parent.glob("*.dll")), *profile.files)]
        self._made_with = [[(name, facts.st_size, facts.st_mtime_ns) for name, facts in found], profile.arguments, profile.extras]

    def place(self, system: dict[str, Any], tools: list[dict[str, Any]]) -> Path:
        return self.folder / f"{hashlib.sha256(json.dumps([self._made_with, system, tools]).encode()).hexdigest()[:32]}.bin"

    def drop_draft(self) -> None:
        """Einen halb geschriebenen Rest wegraeumen. Ist die Platte voll, belegt er den letzten freien Platz."""
        with contextlib.suppress(OSError):
            (self.folder / _DRAFT).unlink(missing_ok=True)

    def put(self, place: Path, size: int) -> None:
        """Erst wenn alles sicher auf der Platte liegt, bekommt die Datei ihren Namen. Geht der Laptop vorher aus, fehlt sie nur."""
        draft = self.folder / _DRAFT
        with draft.open("r+b") as file:
            if not size or file.seek(0, os.SEEK_END) != size:
                raise OSError("Die Datei ist unvollstaendig.")
            os.fsync(file.fileno())
        for wait in (0.05, 0.2, 0.5, None):
            try:
                os.replace(draft, place)
                break
            except PermissionError:  # Ein Virenscanner schaut gerade hinein.
                if wait is None:
                    raise
                time.sleep(wait)
        for path in sorted(self.folder.glob("*.bin"), key=lambda path: path.stat().st_mtime_ns, reverse=True)[_KEPT:]:
            path.unlink()


@dataclass(frozen=True)
class ToolStart:
    """Das Modell beginnt gerade, einen Aufruf zu schreiben."""

    name: str


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str

    def entry(self) -> dict[str, Any]:
        """Fuer den Verlauf. Kaputtes JSON darf nicht hinein, sonst scheitert daran jede weitere Anfrage."""
        try:
            sound = isinstance(json.loads(self.arguments), dict)
        except ValueError:
            sound = False
        return {"id": self.id, "type": "function", "function": {"name": self.name, "arguments": self.arguments if sound else "{}"}}


@dataclass(frozen=True)
class Usage:
    prompt: int  # Token im Prompt
    fresh: int  # davon neu eingelesen
    written: int
    rate: float  # geschriebene Token je Sekunde
    complete: bool  # False: an der Laengengrenze abgeschnitten


type Event = str | ToolStart | ToolCall | Usage


@dataclass(frozen=True)
class Pace:
    """Woran das Modell gerade arbeitet, in Token. Fuer die Anzeige."""

    aside: bool  # Schreibarbeit nebenher
    state: Literal["reading", "writing", "done"]
    prompt: int = 0  # Eingabe im Ganzen
    fresh: int = 0  # davon neu einzulesen
    read: int = 0  # davon schon eingelesen
    written: int = 0
    rate: float = 0.0  # geschriebene Token je Sekunde, 0: noch zu wenige fuer eine Aussage


_LIVE = {"stream": True, "timings_per_token": True, "return_progress": True}
_FEW = 4  # Token: Vorher ist die gemessene Geschwindigkeit nur Zufall.


def _pace(data: dict[str, Any], *, aside: bool, before: int = 0) -> Pace | None:
    """Zahlen aus einem Stueck der Antwort. `before`: Token, die vor einer Unterbrechung schon geschrieben waren"""
    if progress := data.get("prompt_progress"):
        total, cached, processed = progress["total"], progress["cache"], progress["processed"]
        return Pace(aside, "reading", total, total - cached, max(0, processed - cached), before)
    if not (timings := data.get("timings")) or not (written := timings.get("predicted_n", 0)):
        return None
    fresh, cached = max(0, timings.get("prompt_n", 0)), max(0, timings.get("cache_n", 0))
    return Pace(aside, "writing", fresh + cached, fresh, fresh, before + written, timings.get("predicted_per_second", 0.0) if written >= _FEW else 0.0)


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD), ("total", ctypes.c_uint64), ("free", ctypes.c_uint64)] + [
        (name, ctypes.c_uint64) for name in ("page_total", "page_free", "virtual_total", "virtual_free", "extended")
    ]


def free_memory_gb() -> float:
    status = _MemoryStatus(length=ctypes.sizeof(_MemoryStatus))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return status.free / 2**30


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Llama:
    def __init__(
        self, on_crash: Callable[[], None] | None = None, on_pace: Callable[[Pace], None] | None = None, profile: Profile | None = None
    ) -> None:
        self.profile = profile or gemma()
        self.casual = False  # Es wird nur geredet. Dann bekommt Muse einen anderen fertigen Gedanken als fuer Auftraege.
        self._on_crash = on_crash
        self._on_pace = on_pace or (lambda _: None)
        self._process: asyncio.subprocess.Process | None = None
        self._client: httpx.AsyncClient | None = None
        self._watcher: asyncio.Task[None] | None = None
        self._turnover = asyncio.Lock()  # Beenden und Starten ueberschneiden sich nie, sonst liefe das Modell doppelt.
        self._stops = 0  # So oft wurde es absichtlich beendet.
        self._asking = 0  # Laufende Anfragen des Gespraechs
        self._held = False
        self._hot = False
        self._quiet = asyncio.Event()  # Das Gespraech braucht das Modell gerade nicht.
        self._quiet.set()
        self._aside: asyncio.Task[bool] | None = None  # Der laufende Schritt einer Schreibarbeit
        self._shelf: _Shelf | None = None
        self._begun: Path | None = None  # Mit diesem Anfang beginnt, was im Modell steht.

    @property
    def running(self) -> bool:
        return self._client is not None

    async def start(self) -> None:
        async with self._turnover:
            if not self.running:
                await self._start()

    async def _start(self) -> None:
        profile = self.profile
        for path in (_EXE, *profile.files):
            if not path.exists():
                raise ModelError(f"Es fehlt eine Datei des Sprachmodells: {path}")
        if (free := free_memory_gb()) < profile.needed_gb:
            raise ModelError(f"Zu wenig freier Arbeitsspeicher: {free:.0f} GB frei, {profile.needed_gb} GB nötig. Bitte schließe andere Programme.")
        self._begun, self._shelf = None, await asyncio.to_thread(self._open_shelf)
        keeping = ["--slot-save-path", str(self._shelf.folder)] if self._shelf else []
        port, key = _free_port(), secrets.token_urlsafe(24)
        # Der Schluessel steht nicht in der Befehlszeile, damit ihn andere Programme nicht im Taskmanager sehen.
        environment = {name: value for name, value in os.environ.items() if not name.startswith("LLAMA_")}
        environment |= {"LLAMA_API_KEY": key, "DISABLE_VULKAN_OBS_CAPTURE": "1"}
        with profile.log.open("wb") as log:
            self._process = await asyncio.create_subprocess_exec(
                str(_EXE), "--host", "127.0.0.1", "--port", str(port), *profile.arguments, *keeping,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=environment, creationflags=subprocess.CREATE_NO_WINDOW,
            )  # fmt: skip
        winjob.bind(self._process.pid)
        client = httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", headers={"Authorization": f"Bearer {key}"}, timeout=httpx.Timeout(None, connect=5), trust_env=False
        )
        try:
            async with asyncio.timeout(180):
                while not await self._healthy(client):
                    if self._process.returncode is not None:
                        raise ModelError(f"Das Sprachmodell ist beim Start abgebrochen. Einzelheiten stehen am PC in logs/{profile.log.name}.")
                    await asyncio.sleep(0.2)
        except TimeoutError:
            await self._end(client)
            raise ModelError(f"Das Sprachmodell ist nach drei Minuten noch nicht bereit. Einzelheiten stehen am PC in logs/{profile.log.name}.") from None
        except BaseException:
            await self._end(client)
            raise
        self._client = client
        self._watcher = asyncio.create_task(self._watch(self._process))

    @staticmethod
    async def _healthy(client: httpx.AsyncClient) -> bool:
        try:
            return (await client.get("/health", timeout=2)).status_code == 200
        except httpx.HTTPError:
            return False

    async def _watch(self, process: asyncio.subprocess.Process) -> None:
        await process.wait()
        client, self._client = self._client, None
        if client:
            await client.aclose()
        if self._on_crash:
            self._on_crash()

    async def stop(self) -> None:
        """Absichtlich beenden. Danach ist der Speicher wieder frei. Auch Schreibarbeiten, die noch auf dieses Modell warten, geben auf."""
        self._stops += 1
        async with self._turnover:
            if self._watcher:
                self._watcher.cancel()
                self._watcher = None
            client, self._client = self._client, None
            self._held = False
            self._quiet.set()
            if self._aside:
                self._aside.cancel()
            await self._end(client)

    async def _end(self, client: httpx.AsyncClient | None) -> None:
        """Den Prozess beenden und warten, bis er weg ist, auch wenn der Aufrufer dabei abgebrochen wird. Sonst liefe gleich ein zweites Modell daneben."""
        cancelled = False
        if self._process and self._process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._process.terminate()
            ended = asyncio.ensure_future(self._process.wait())
            while not ended.done():
                try:
                    await asyncio.wait([ended])
                except asyncio.CancelledError:
                    cancelled = True
        self._process = None
        if client:
            await client.aclose()
        if cancelled:
            raise asyncio.CancelledError

    async def warm(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> None:
        """Verlauf schon einlesen, ohne zu antworten. Die naechste Antwort beginnt dann schneller."""
        if self._client is None:
            return
        async with self._first():
            with contextlib.suppress(TimeoutError, httpx.HTTPError):  # Nur eine Beschleunigung. Fehler zeigt die naechste echte Anfrage.
                async with asyncio.timeout(FIRST_TOKEN):
                    await self._client.post(_CHAT, json=self._body(messages, tools, "none" if not tools else "auto", 0))

    async def read(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> None:
        """Wie `warm`, aber fuer langes Einlesen: meldet den Stand, darf dauern und verschweigt keinen Fehler. Nach einem Abbruch geht es dort weiter."""
        async with contextlib.aclosing(self.chat(messages, tools, max_tokens=0)) as events:
            async for _ in events:
                pass

    # --- Eingelesenes auf der Platte

    async def begin(self, system: dict[str, Any], tools: list[dict[str, Any]]) -> None:
        """Den Anfang aller Anfragen bereitlegen, also Anweisungen und Werkzeuge: von der Platte, sonst eingelesen wie bei `read` und dort abgelegt.

        Vom Gespraech kommt nie etwas auf die Platte. Was mit ihr schiefgeht, kostet nur Zeit, denn dann wird neu eingelesen.
        """
        if self._shelf is None or self._begun == (place := self._shelf.place(system, tools)):
            return
        self._begun = None  # Wird es unterbrochen, ist offen, was im Modell steht.
        known = place.exists() and await self._recall(place)
        async with contextlib.aclosing(self.chat([system], tools, max_tokens=0, lead_in=False)) as events:
            usage = [event async for event in events][-1]
        if not known or usage.fresh > _SAME:
            await self._keep(place)
        self._begun = place

    def _open_shelf(self) -> _Shelf | None:
        try:
            return _Shelf(self.profile.shelf, self.profile) if self.profile.shelf else None
        except OSError as error:
            log.warning("Eingelesenes laesst sich nicht ablegen, nach jedem Laden wird alles neu gelesen: %s", error)
            return None

    async def _recall(self, place: Path) -> bool:
        """Zurueckholen, was schon einmal eingelesen war. False: Es muss neu gelesen werden."""
        try:
            read = (await self._slot("restore", place.name))["n_read"]
            if read != place.stat().st_size:  # Fehlt nur das Ende, meldet llama.cpp Erfolg. Der Helfer weiss dann aber nichts, und Muse schriebe langsamer.
                raise ValueError("Die Datei ist unvollstaendig.")
            os.utime(place)  # Zuletzt benutzt
            return True
        except _TROUBLE as error:
            log.warning("Eingelesenes liess sich nicht zurueckholen und wird neu gelesen: %r", error)
        try:
            await self._slot("erase")  # Die Datei bleibt so lange liegen: Wird es hier unterbrochen, faengt alles noch einmal damit an.
        except _TROUBLE as error:
            log.warning("Bis zum naechsten Laden wird nichts mehr abgelegt: %r", error)
            self._shelf = None  # Sonst laege womoeglich ein Stand ohne den Helfer auf der Platte.
        with contextlib.suppress(OSError):
            place.unlink(missing_ok=True)
        return False

    async def _keep(self, place: Path) -> None:
        if (shelf := self._shelf) is None:
            return
        try:
            written = (await self._slot("save", _DRAFT))["n_written"]
            await asyncio.to_thread(shelf.put, place, written)
        except _TROUBLE as error:
            log.warning("Eingelesenes liess sich nicht ablegen: %r", error)
            shelf.drop_draft()

    async def _slot(self, action: Literal["save", "restore", "erase"], name: str = "") -> dict[str, Any]:
        """Was im Platz fuers Gespraech steht, auf die Platte legen, von dort holen oder vergessen"""
        if self._client is None:
            raise ModelError("Das Sprachmodell läuft nicht.")
        async with self._first():
            response = await self._client.post(f"/slots/{_TALK}?action={action}", json={"filename": name}, timeout=_DISK)
        _check(response)
        return response.json()

    async def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None, *, tool_choice: str = "auto", max_tokens: int = ANSWER,
        lead_in: bool = True,
    ) -> AsyncIterator[Event]:  # fmt: skip
        """Antwort Stueck fuer Stueck. Wer nicht weiterliest oder abbricht, beendet auch das Schreiben. `lead_in=False`: Es folgt noch keine Antwort."""
        if self._client is None:
            raise ModelError("Das Sprachmodell läuft nicht.")
        body = self._body(messages, tools, tool_choice, max_tokens) | _LIVE | ({} if lead_in else {"add_generation_prompt": False})
        calls: dict[int, dict[str, str]] = {}
        usage: dict[str, Any] = {}
        finish, unseen = "", 0
        pace = Pace(False, "done")
        try:
            async with self._first(), asyncio.timeout(FIRST_TOKEN) as patience, self._client.stream("POST", _CHAT, json=body) as response:
                if response.status_code != 200:
                    raise Refused(_message(await response.aread()))
                async for line in response.aiter_lines():
                    patience.reschedule(asyncio.get_running_loop().time() + NEXT_TOKEN)
                    if not line.startswith("data: ") or line == "data: [DONE]":
                        continue
                    data = json.loads(line[6:])
                    if "error" in data:
                        raise Refused(_message(line[6:]))
                    usage = data.get("timings") or usage
                    if (now := _pace(data, aside=False)) and (max_tokens or now.state == "reading"):  # Auch beim blossen Einlesen zaehlt llama.cpp ein Token.
                        pace = now
                        self._on_pace(pace)
                    if "prompt_progress" in data:  # Er liest noch.
                        patience.reschedule(asyncio.get_running_loop().time() + FIRST_TOKEN)
                        continue
                    for choice in data.get("choices", []):
                        finish = choice.get("finish_reason") or finish
                        delta = choice["delta"]
                        unseen = 0 if (delta.get("content") or "").strip() or delta.get("tool_calls") else unseen + 1
                        if text := delta.get("content"):
                            yield text
                        for part in delta.get("tool_calls") or []:
                            call = calls.get(part["index"])
                            if call is None:
                                call = calls[part["index"]] = {"id": "", "name": "", "arguments": ""}
                            call["id"] = part.get("id") or call["id"]
                            function = part.get("function") or {}
                            call["arguments"] += function.get("arguments") or ""
                            if function.get("name"):
                                call["name"] += function["name"]
                                yield ToolStart(call["name"])
                    if unseen > _UNSEEN:
                        log.warning("Das Modell schreibt nur noch Unsichtbares. Die Antwort wird abgebrochen.")
                        finish = "length"
                        break
        except TimeoutError:
            raise ModelError("Das Sprachmodell antwortet nicht mehr.") from None
        except httpx.HTTPError as error:
            raise ModelError("Die Verbindung zum Sprachmodell ist abgebrochen.") from error
        finally:
            self._on_pace(replace(pace, state="done"))
        for call in calls.values():
            yield ToolCall(call["id"] or secrets.token_hex(6), call["name"], call["arguments"] or "{}")
        fresh, cached = usage.get("prompt_n", 0), usage.get("cache_n", 0)
        yield Usage(fresh + cached, fresh, usage.get("predicted_n", 0), usage.get("predicted_per_second", 0.0), finish != "length")

    # --- Schreibarbeiten nebenher

    @contextlib.asynccontextmanager
    async def _first(self) -> AsyncIterator[None]:
        """Das Gespraech hat Vorrang: Eine Schreibarbeit haelt an, bevor seine Anfrage hinausgeht. Zwei zugleich waeren beide halb so schnell."""
        self._asking += 1
        self._make_way()
        try:
            if self._aside:
                await asyncio.wait([self._aside])
            yield
        finally:
            self._asking -= 1
            self._make_way()

    def hold(self, on: bool) -> None:
        """Schreibarbeiten anhalten, etwa solange der Nutzer spricht: Auch die Spracherkennung rechnet auf der Grafikeinheit."""
        if on != self._held:
            self._held = on
            self._make_way()

    def _make_way(self) -> None:
        if not (self._held or self._asking or self._hot):
            self._quiet.set()
            return
        self._quiet.clear()
        if self._aside:
            self._aside.cancel()

    async def write(self, messages: list[dict[str, Any]], max_tokens: int, on_text: Callable[[int], None] | None = None) -> tuple[str, bool]:
        """Einen laengeren Text schreiben, ohne das Gespraech zu bremsen. Nach jeder Unterbrechung geht es an derselben Stelle weiter.

        Der zweite Wert ist False, wenn das Ende fehlt. `on_text` erfaehrt, wie viele Zeichen es schon sind.
        Wird das Modell absichtlich beendet, endet es mit `Unloaded`.
        """
        brake = asyncio.create_task(self._brake())
        try:
            return await self._write(messages, max_tokens, on_text)
        finally:
            brake.cancel()
            self._hot = False
            self._make_way()

    async def _brake(self) -> None:
        """Wird der Prozessor zu warm, ruht die Schreibarbeit, bis er abgekuehlt ist. Das Gespraech geht weiter, denn seine Antworten sind kurz."""
        while True:
            hot = 0
            while hot < 3:  # Einzelne Spitzen sind normal.
                await asyncio.sleep(_SECOND)
                hot = hot + 1 if (degrees := await asyncio.to_thread(heat.degrees)) >= _HOT else 0
            log.info("%.0f Grad, die Schreibarbeit macht Pause", degrees)
            self._hot = True
            self._make_way()
            for _ in range(_REST):
                await asyncio.sleep(_SECOND)
                if (degrees := await asyncio.to_thread(heat.degrees)) <= _COOL:
                    break
            log.info("%.0f Grad, die Schreibarbeit geht weiter", degrees)
            self._hot = False
            self._make_way()

    async def _write(self, messages: list[dict[str, Any]], max_tokens: int, on_text: Callable[[int], None] | None) -> tuple[str, bool]:
        thought: list[str] = []
        text: list[str] = []
        steps = _steps(messages)
        failures, stops, circled = 0, self._stops, False
        while True:
            await self._quiet.wait()
            await asyncio.sleep(_CALM)
            if self._stops != stops:
                raise Unloaded("Das Sprachmodell wurde gewechselt.")
            if not self._quiet.is_set() or self._client is None:  # Nach einem Absturz startet das Modell von selbst neu.
                continue
            before = len(thought) + len(text)
            self._aside = asyncio.create_task(self._go_on(messages, steps, thought, text, max_tokens, on_text))
            try:
                complete = await self._aside
                return "".join(text), complete
            except _Circling:
                log.warning("Das Modell dreht sich beim Schreiben im Kreis. %s", "Der Text endet dort." if circled else "Es beginnt noch einmal von vorn.")
                if circled:  # Ein dritter Versuch wuerde wieder Minuten kosten. Besser ein Text, dem das Ende fehlt.
                    return "".join(text)[:-_LOOP], False
                circled = True
                thought.clear()
                text.clear()
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():  # Die Arbeit selbst ist abgebrochen, nicht nur dieser Schritt.
                    raise
            except (TimeoutError, httpx.HTTPError) as error:
                failures = 0 if len(thought) + len(text) > before else failures + 1
                steps = _steps(messages)
                if failures == 3:
                    raise ModelError("Das Sprachmodell antwortet beim Schreiben nicht.") from error
                await asyncio.sleep(1)
            finally:
                self._aside = None
                self._on_pace(Pace(True, "done"))

    async def _go_on(
        self, messages: list[dict[str, Any]], steps: list[list[dict[str, Any]]], thought: list[str], text: list[str], max_tokens: int,
        on_text: Callable[[int], None] | None,
    ) -> bool:  # fmt: skip
        """Weiterlesen und weiterschreiben, bis fertig oder unterbrochen. True: vollstaendig"""
        assert self._client is not None
        if thought or text:  # Diese Nachricht setzt das Modell fort. Ohne den Gedanken, der davor kam, muesste es alles neu lesen.
            known = {"reasoning_content": "".join(thought)} if thought else {}
            messages = [*messages, {"role": "assistant"} | known | {"content": "".join(text)}]
        while steps:  # Einen erledigten Schritt nie wiederholen: Eine kuerzere Anfrage wirft alles spaeter Eingelesene weg.
            async with asyncio.timeout(FIRST_TOKEN):
                _check(await self._client.post(_CHAT, json=self._body(steps[0], None, "none", 0, desk=True)))
            del steps[0]
        thinking, before = self.profile.thinking, len(thought) + len(text)
        if (left := thinking + max_tokens - before) <= 0:
            return False
        body = self._body(messages, None, "none", left, desk=True) | _LIVE
        finish = ""
        async with asyncio.timeout(FIRST_TOKEN) as patience, self._client.stream("POST", _CHAT, json=body) as response:
            if response.status_code != 200:
                raise Refused(_message(await response.aread()))
            async for line in response.aiter_lines():
                patience.reschedule(asyncio.get_running_loop().time() + NEXT_TOKEN)
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                data = json.loads(line[6:])
                if "error" in data:
                    raise Refused(_message(line[6:]))
                if pace := _pace(data, aside=True, before=before):
                    self._on_pace(pace)
                if "prompt_progress" in data:
                    patience.reschedule(asyncio.get_running_loop().time() + FIRST_TOKEN)
                    continue
                for choice in data.get("choices", []):
                    finish = choice.get("finish_reason") or finish
                    if thinking and (piece := choice["delta"].get("reasoning_content")):
                        thought.append(piece)
                    if piece := choice["delta"].get("content"):
                        text.append(piece)
                        if on_text:
                            on_text(sum(map(len, text)))
                if len(thought) > thinking or _circling("".join(text)):
                    raise _Circling
        if not finish:
            raise httpx.ReadError("Die Antwort endete mittendrin.")
        return finish != "length"

    def _body(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None, tool_choice: str, max_tokens: int, *, desk: bool = False
    ) -> dict[str, Any]:
        extras = (self.profile.desk if desk else self.casual and self.profile.casual) or self.profile.extras
        body = {"messages": messages, "max_tokens": max_tokens, "cache_prompt": True, "id_slot": _DESK if desk else _TALK} | extras
        if tools:
            body |= {"tools": tools, "tool_choice": tool_choice, "parallel_tool_calls": False}
        return body | _SAMPLING | (_SOBER if desk else {})


def _steps(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Dieselbe Anfrage, von vorn her immer laenger. Jede liest nur ein, was seit der vorigen dazukam."""
    steps, waiting = [], 0
    for index, message in enumerate(messages):
        text, begin = message["content"], 0
        if message["role"] == "user":
            while (end := begin + max(1, _STEP - waiting)) < len(text):
                steps.append([*messages[:index], message | {"content": text[:end]}])
                begin, waiting = end, 0
        waiting += len(text) - begin
    return steps


def _circling(text: str) -> bool:
    """Dreht sich das Modell im Kreis? In seinen Gedanken darf es das, dort entwirft Muse manches zweimal. Leere Zeilen zum Ausfuellen sind keine Schleife."""
    end = text[-_LOOP:]
    return len(text) > _LOOP and text.find(end) < len(text) - _LOOP and any(map(str.isalnum, end))


def _check(response: httpx.Response) -> None:
    if response.status_code != 200:
        raise Refused(_message(response.content))


def _message(raw: bytes | str) -> str:
    try:
        return str(json.loads(raw)["error"]["message"])[:300]
    except (ValueError, KeyError, TypeError):
        return "unbekannter Fehler"
