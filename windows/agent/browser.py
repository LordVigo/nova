"""Novas eigener Browser im Modus Agent: ein unsichtbares Chrome, das sie in Schritten bedient.

Bedient wird es ueber `chrome-devtools-mcp`. Das Modell sieht davon nur fuenf eigene, kurze Werkzeuge (`Browser`) und statt der rohen Uebersicht einer Seite
einen gekuerzten Text mit Nummern (`compact`). Ins Netz fuehrt allein die Pforte (`gate.py`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote_plus, urlsplit

import websockets
from mcp import Client, StdioServerParameters, stdio_client

from . import chrome, feeds
from .gate import Gate
from .mcp_hub import ToolInfo, ToolResult
from .paths import LOGS, RUNTIME

if TYPE_CHECKING:
    from .tools import Order

log = logging.getLogger("agent.browser")

ENGINE = RUNTIME / "browser" / "node_modules" / "chrome-devtools-mcp" / "out" / "Default" / "gen" / "src" / "bin" / "chrome-devtools-mcp.js"
START_SECONDS = 30.0
_ENGINE_OPTIONS = (
    "--no-usage-statistics", "--no-performance-crux", "--no-javascript-evaluation", "--no-file-navigations", "--no-page-id-routing", "--no-devtools-comments",
    "--no-category-performance", "--no-category-network", "--no-category-emulation", "--no-category-memory",
    "--experimental-structured-content",  # Die Uebersicht als Daten. Als Text koennte eine Seite darin Zeilen und fremde Nummern vortaeuschen.
)  # fmt: skip
_ONLY_WAY = (
    "--proxy-bypass-list=<-loopback>",  # Sonst ginge 127.0.0.1 an der Pforte vorbei.
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",  # Namen sieht nur die Pforte nach. Chrome fragte sonst selbst bei Google und Cloudflare.
    "--allow-browser-signin=false",
    "--window-size=1440,1000",  # Von selbst sind es nur 800 Pixel, und dann verstecken viele Seiten ihr Suchfeld hinter einem Knopf, auch Wikipedia.
    # Auch sich selbst meldet Chrome sonst bei Google, sogar welche Felder ein Formular hat. Uebrig bleiben zwei Abrufe beim Start, die keine Seite nennen.
    "--disable-features=AutofillServerCommunication,OptimizationHints,MediaRouter,DialMediaRouteProvider,Translate,PreconnectToSearch,"
    "NetworkTimeServiceQuerying,AimEnabled,AimServerEligibilityEnabled",
)


_ENDED = "Der Browser läuft nicht mehr. Öffne die Seite noch einmal."
_SECRET_FIELDS = {"current-password", "new-password", "one-time-code", "cc-number", "cc-csc"}


class Broken(RuntimeError):
    """Der Browser laeuft nicht mehr oder kam nicht in Gang. Als Satz fuer Modell und Nutzer."""


class Session:
    """Chrome, der Motor, der es bedient, und die Pforte davor. Alles zusammen beginnt mit `open` und endet mit `close`."""

    def __init__(self, log_file: Path = LOGS / "browser.log") -> None:
        self.gate = Gate()
        self._log_file = log_file
        self._client: Client | None = None
        self._own: chrome.Page | None = None  # Unsere eigene Verbindung zu Chrome. Endet sie, sind Downloads wieder erlaubt.
        self._debug = 0
        self._ready = asyncio.Event()
        self._over = asyncio.Event()
        self._life: asyncio.Task[None] | None = None

    async def open(self) -> None:
        self._life = asyncio.create_task(self._run())
        ready = asyncio.create_task(self._ready.wait())
        try:
            await asyncio.wait({self._life, ready}, timeout=START_SECONDS, return_when=asyncio.FIRST_COMPLETED)
        finally:
            ready.cancel()
            if not self._ready.is_set():
                await self.close()
        if not self._ready.is_set():
            raise Broken("Der Browser startet nicht. Einzelheiten stehen in logs/agent.log und logs/browser.log.")

    async def close(self) -> None:
        """Danach laeuft nichts davon mehr, auch wenn der Start noch im Gang war."""
        self._over.set()
        if self._life and not self._life.done():
            if not self._ready.is_set():
                self._life.cancel()
            await asyncio.shield(asyncio.wait([self._life]))

    @property
    def alive(self) -> bool:
        return self._ready.is_set() and not self._over.is_set() and not self._life.done() and self.gate.listening

    async def _run(self) -> None:
        folder = tempfile.mkdtemp(prefix=chrome.FOLDER)
        starting: asyncio.Task[subprocess.Popen[bytes]] | None = None
        try:
            port = await self.gate.start()
            gate = f"--proxy-server=http://127.0.0.1:{port}"
            starting = asyncio.create_task(asyncio.to_thread(chrome.launch, chrome.program(), folder, gate, *_ONLY_WAY))
            await asyncio.shield(starting)
            self._debug, address = await chrome.steering(folder)
            async with websockets.connect(address, max_size=None, proxy=None) as socket:
                self._own = chrome.Page(socket)
                await self._own.call("Browser.setDownloadBehavior", behavior="deny")
                with self._log_file.open("w", encoding="utf-8", errors="replace") as errors:
                    async with Client(stdio_client(self._engine(), errlog=errors), validate_tool_results=False) as client:
                        self._client = client
                        self._ready.set()
                        over = asyncio.create_task(self._over.wait())
                        await asyncio.wait({over, self._own.reader}, return_when=asyncio.FIRST_COMPLETED)
                        over.cancel()
        except Exception as error:  # noqa: BLE001 - auch ExceptionGroups aus dem SDK
            log.warning("Der Browser kam nicht weiter: %r", error)
        finally:
            self._over.set()
            await asyncio.shield(asyncio.create_task(self._tidy(starting, folder)))

    def _engine(self) -> StdioServerParameters:
        options = [str(ENGINE), f"--browser-url=http://127.0.0.1:{self._debug}", *_ENGINE_OPTIONS]
        return StdioServerParameters(command=shutil.which("node") or "node", args=options, env={"CHROME_DEVTOOLS_MCP_NO_UPDATE_CHECKS": "1"})

    async def _tidy(self, starting: asyncio.Task[subprocess.Popen[bytes]] | None, folder: str) -> None:
        process = None
        if starting:
            with contextlib.suppress(OSError):
                process = await starting
        await self.gate.stop()
        await asyncio.to_thread(chrome.clean_up, process, folder)

    async def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        """Was der Motor als Daten liefert. In `message` steht, was nicht ging, und `failed` sagt, ob er die Sache deshalb ganz aufgab."""
        if not self.alive:
            raise Broken(_ENDED)
        try:
            result = await self._client.call_tool(tool, arguments)
        except Exception as error:  # noqa: BLE001 - je nachdem, wo es reisst, kommt ein anderer Fehler
            log.warning("Der Motor antwortet nicht mehr: %r", error)
            raise Broken(_ENDED) from error
        said = "\n".join(getattr(part, "text", "") for part in result.content)
        return {"message": said, **(result.structured_content or {}), "failed": bool(result.is_error)}

    async def secret_fields(self) -> set[str] | None:
        """Wie die Felder heissen, in die ein Passwort oder eine Kartennummer gehoert, auch versteckte. None: Das liess sich nicht feststellen.
        Die Uebersicht des Motors nennt sie nur „textbox“, und auf die Beschriftung ist kein Verlass."""
        names: set[str] = set()
        for target in (await self._own.call("Target.getTargets"))["targetInfos"]:
            if target["type"] not in ("page", "iframe"):
                continue
            try:
                session = (await self._own.call("Target.attachToTarget", targetId=target["targetId"], flatten=True))["sessionId"]
            except RuntimeError:  # Ist gerade zugegangen.
                continue
            try:
                for field in _secret_fields((await self._own.call("DOM.getDocument", session, depth=-1, pierce=True))["root"]):
                    nodes = (await self._own.call("Accessibility.getPartialAXTree", session, backendNodeId=field, fetchRelatives=False))["nodes"]
                    names |= {_shown_name((node.get("name") or node.get("description") or {}).get("value")) for node in nodes}
            except RuntimeError:
                return None
            finally:
                with contextlib.suppress(RuntimeError):
                    await self._own.call("Target.detachFromTarget", sessionId=session)
        return names


def _secret_fields(tree: dict[str, Any]) -> list[int]:
    """`tree` enthaelt auch, was in Rahmen und hinter Schattenwurzeln steckt."""
    waiting, found = [tree], []
    while waiting:
        node = waiting.pop()
        waiting += [*(node.get("children") or []), *(node.get("shadowRoots") or []), *([node["contentDocument"]] if "contentDocument" in node else [])]
        if node.get("nodeName", "").upper() == "INPUT":
            names = node.get("attributes") or []
            given = {name.lower(): value.lower() for name, value in zip(names[::2], names[1::2], strict=False)}
            if given.get("type", "").strip() == "password" or _SECRET_FIELDS & {*given.get("autocomplete", "").split()}:
                found.append(node["backendNodeId"])
    return found


# --- Die Uebersicht einer Seite -------------------------------------------------


@dataclass
class Control:
    """Etwas Bedienbares auf der Seite"""

    uid: str  # So nennt es der Motor.
    role: str
    name: str
    url: str = ""
    covered: bool = False  # Davor liegt ein Fenster der Seite, und bis das zu ist, erreicht kein Klick etwas dahinter.


@dataclass
class Sheet:
    """Eine Seite, so wie das Modell sie liest"""

    title: str
    host: str
    url: str
    parts: list[str]
    controls: dict[int, Control]  # Nach der Nummer, die das Modell nennt
    text: str = ""  # Nur der Inhalt, ohne Nummern, Menue und Fenster davor
    window: bool = False  # Davor liegt ein Fenster der Seite.
    document: str = ""  # Bleibt gleich, bis der Browser eine andere Seite laedt.


_WORN = {
    "button": "Knopf", "tab": "Knopf", "menuitem": "Knopf", "textbox": "Feld", "searchbox": "Feld", "spinbutton": "Feld", "slider": "Feld",
    "combobox": "Auswahl", "listbox": "Auswahl", "checkbox": "Kästchen", "menuitemcheckbox": "Kästchen", "switch": "Kästchen", "radio": "Kästchen",
    "menuitemradio": "Kästchen",
}  # fmt: skip
_CONSENT = re.compile(r"cookie|consent|privacy|datenschutz|zustimm|einwillig", re.IGNORECASE)
_LABEL = 200  # Zeichen: Laenger wird kein Link und kein Knopf. Mancher umschliesst einen ganzen Absatz.
_OFFERED = 300  # Zeichen: So viel von dem, was eine Auswahl anbietet
_BRIEF = 120  # Zeichen: Cookie-Fragen erklaeren seitenlang, was sie vorhaben. Gebraucht werden nur ihre Knoepfe.


@dataclass
class _Piece:
    text: str
    after_space: bool = False  # Davor war im Original ein Leerzeichen. Dann laeuft der Satz weiter, sonst beginnt eine Zeile.
    before_space: bool = False
    hyphen: bool = False  # Endet an einer weichen Trennstelle mitten im Wort.
    control: Control | None = None
    kind: str = ""  # Steht hinter der Nummer, bei einem Link nichts.
    heading: bool = False


def _tidy_up(text: object) -> str:
    return " ".join(feeds.clean(str(text or "")).split())


def _shown_name(text: object) -> str:
    """So heisst ein Feld in der Uebersicht."""
    return feeds._cut(_tidy_up(text), _LABEL)


def _below(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for child in node.get("children") or []:
        yield child
        yield from _below(child)


def _label(node: dict[str, Any]) -> str:
    """Der Name, davor Ueberschriften darin und dahinter, was er sonst verschweigt. Manche Seite nennt einen Link nur „vor 7 Minuten“."""
    name, inside = _tidy_up(node.get("name")), [*_below(node)]
    found = [_tidy_up(part.get("name")) for part in inside if part.get("role") == "heading"]
    found += [name, *(_tidy_up(part.get("name")) for part in inside if part.get("role") == "StaticText")]
    if not any(found):
        found = [_tidy_up(part.get(given)) for part in [node, *inside] for given in ("name", "description")]
    return feeds._cut(_joined(found), _LABEL)


def _joined(texts: Iterable[str]) -> str:
    """Hintereinander, aber nichts doppelt"""
    kept: list[str] = []
    for text in texts:
        if text and feeds._key(text) not in feeds._key("".join(kept)):
            kept = [one for one in kept if feeds._key(one) not in feeds._key(text)]
            kept.append(text)
    return " – ".join(kept)


def compact(snapshot: dict[str, Any]) -> Sheet:
    """Aus der Uebersicht des Motors wird, was das Modell liest: erst offene Fenster, dann Suchfelder und der Inhalt, am Ende das Menue.
    Adressen kommen darin nicht vor."""
    address = str(snapshot.get("url") or "")
    everything = [*_below(snapshot)]
    banner = next((node for node in everything if node.get("role") == "banner"), None)
    footer = next((node for node in reversed(everything) if node.get("role") == "contentinfo"), None)  # Andere gehoeren zu Abschnitten, etwa bei heise.
    front: list[_Piece] = []
    content: list[_Piece] = []
    menu: list[_Piece] = []

    def walk(node: dict[str, Any], where: list[_Piece]) -> None:
        role, name = str(node.get("role") or ""), str(node.get("name") or "")
        if where is not front and (role in ("dialog", "alertdialog") or (role == "Iframe" and _CONSENT.search(_all_text(node)[:2000]))):
            where = front
        elif where is content and (role == "navigation" or node is banner or node is footer):
            where = menu
        if role == "StaticText":
            shown = feeds._cut(_tidy_up(name), _BRIEF) if where is front else _tidy_up(name)
            after, before = name[:1].isspace() or name[:1] in ".,;:!?)", name[-1:].isspace() or name[-1:] in "(„"
            where.append(_Piece(shown, after, before, name.endswith("\xad")))
        elif role == "link":
            _add_link(where, node, address)
        elif role in _WORN:
            _add_control(where, node)
        elif role == "heading" and not any(part.get("role") in ("link", *_WORN) for part in _below(node)):
            where.append(_Piece(_tidy_up(name), heading=True))
        else:
            before = len(where)
            for child in node.get("children") or []:
                walk(child, where)
            if role == "heading" and len(where) > before:
                where[before].heading = True
                where[before].after_space = False

    for child in snapshot.get("children") or []:
        walk(child, content)
    if any(node.get("role") in ("dialog", "alertdialog") and node.get("modal") for node in everything):
        for piece in (*content, *menu):
            if piece.control:
                piece.control.covered = True
    # Die Suche steht meist im Menue und damit im letzten Teil. Den liest das Modell nicht erst, sondern raet eine Nummer.
    searches = [piece for piece in menu if piece.control and (_is_search(piece.control) or _SEARCH_BUTTON.fullmatch(piece.control.name))][:3]
    menu = [piece for piece in menu if piece not in searches]
    controls: dict[int, Control] = {}
    first, search, middle, last = (_written(pieces, controls) for pieces in (front, searches, content, menu))
    texts = [first, "\n".join(text for text in (search, middle) if text), last]
    if texts[0]:
        texts[0] = f"Davor liegt ein Fenster der Seite:\n{texts[0]}\nDahinter steht:"
    parts = feeds._parts("\n".join(text for text in texts[:2] if text))
    parts += [f"Menü der Seite:\n{part}" for part in feeds._parts(texts[2])]
    title = feeds._cut(_tidy_up(snapshot.get("name")), 120)
    plain = _written(content, None)
    return Sheet(title, _host(address), address, parts or ["Auf der Seite steht kein Text."], controls, plain, bool(texts[0]), str(snapshot.get("id") or ""))


def _computer(address: str) -> str:
    try:
        return urlsplit(address).hostname or ""
    except ValueError:
        return ""


def _host(address: str) -> str:
    """So heisst der Rechner fuer den Nutzer."""
    return _computer(address).removeprefix("www.")


def _all_text(node: dict[str, Any]) -> str:
    return " ".join(str(part.get("name") or "") for part in [node, *_below(node)])


def _add_link(where: list[_Piece], node: dict[str, Any], page: str) -> None:
    label, url = _label(node), str(node.get("url") or "")
    if re.fullmatch(r"\(\d+\)", label):  # Die Ziffer einer Fussnote, im Original in eckigen Klammern
        return
    if url and not re.match(r"(https?|javascript|about|blob):", url, re.IGNORECASE):  # „mailto:“ oder „tel:“ oeffnete ein anderes Programm.
        where.append(_Piece(label))
        return
    last = where[-1] if where else None
    if last and last.control and last.control.role == "link" and last.control.url == url and url.partition("#")[0] != page.partition("#")[0]:
        last.control.name = last.text = feeds._cut(_joined([last.text, label]), _LABEL)  # Bild, Ueberschrift und Anriss fuehren oft einzeln zum selben Artikel.
    else:
        where.append(_Piece(label, control=Control(str(node.get("id") or ""), "link", label, url)))


def _add_control(where: list[_Piece], node: dict[str, Any]) -> None:
    role, kind = node["role"], _WORN[node["role"]]
    label = (_label(node) if kind == "Knopf" else _tidy_up(node.get("name"))) or _tidy_up(node.get("description"))
    text, control = feeds._cut(label, _LABEL), Control(str(node.get("id") or ""), role, feeds._cut(label, _LABEL))
    if kind == "Kästchen":
        kind += ", an" if node.get("checked") or node.get("pressed") else ", aus"
    elif kind in ("Feld", "Auswahl"):
        if value := _tidy_up(node.get("value")):
            text += f" = „{feeds._cut(value, 80)}“"
        if offered := [_tidy_up(part.get("name")) for part in _below(node) if part.get("role") == "option"]:
            text += f" (möglich: {feeds._cut(', '.join(offered), _OFFERED)})"
        elif _is_search(control):
            kind = "Suchfeld"
    if node.get("disabled"):
        where.append(_Piece(f"{text} (gesperrt)"))
    else:
        where.append(_Piece(text, control=control, kind=kind))


def _written(pieces: list[_Piece], controls: dict[int, Control] | None) -> str:
    """Setzt Zeilen zusammen und vergibt dabei die Nummern, sofern `controls` sie aufnimmt. Eckige Klammern kommen in fremdem Text nicht vor, also stammt jede
    Nummer von hier."""
    lines: list[str] = []
    flows = hyphen = False
    for piece in pieces:
        text = piece.text
        if controls is not None and piece.control and (text or piece.kind):
            number = len(controls) + 1
            controls[number] = piece.control
            text = f"[{number}{' ' if piece.kind else ''}{piece.kind}] {text or 'ohne Namen'}"
        if not text:
            flows, hyphen = flows or piece.after_space or piece.before_space, hyphen or piece.hyphen
            continue
        if lines and not piece.heading and (flows or hyphen or piece.after_space):
            lines[-1] += text if hyphen or text[0] in ".,;:!?)“" or lines[-1][-1] in "(„" else f" {text}"
        else:
            lines.append(f"# {text}" if piece.heading else text)
        flows, hyphen = piece.before_space and not piece.heading, piece.hyphen
    return "\n".join(lines)


# --- Was sie allein darf --------------------------------------------------------

_BINDING = re.compile(  # Verpflichtet, verschickt oder loescht etwas.
    r"kauf|bestell|\bbuch(e|en|ung)\b|bezahl|\bzahlen\b|zahlungspflichtig|zur kasse|\bsenden?\b|absenden|versenden|abschicken|verschicken|\bschicken|"
    r"abonnier|\babo\b|registrier|anmelden|konto (erstellen|anlegen|eröffnen)|reservier|spenden|unterschreib|unterzeichn|bestätig|kündig|veröffentlich|"
    r"\bposten\b|lösch|entfernen|\bbuy\b|\border\b|\bpay\b|purchase|checkout|check out|\bbook\b|\bsend\b|submit|subscribe|sign ?up|register|donate|"
    r"confirm|delete|remove|"
    r"\bgebot\b|\bbieten\b|ersteiger|abschlie(ß|ss)en|kostenpflichtig|auftrag erteilen|beauftrag|überweis|einreich|stornier|widerruf|beantrag|teilnehm|"
    r"mitglied werden|beitreten|abgeben|abstimmen|einlösen|\bbid\b|transfer|withdraw|\bapply\b|\bvote\b|\bjoin\b|\bsign\b|"
    r"cancel (my |your )?(order|subscription|booking|contract)",
    re.IGNORECASE,
)
_AGREEING = re.compile(r"zustimm|\bstimme\b.*\bzu\b|akzept|einwillig|einverstanden|erlauben|zulassen|annehmen|accept|\bagree|consent|\ballow", re.IGNORECASE)
_YES = r"(zustimm|akzept|einwillig|einverstanden|erlaub|zulassen|annehm|accept|agree|consent|allow)\w*"
_DECLINING = re.compile(  # Nur diese Worte selbst. Bleibt danach ein Ja stehen, ist es eines: „Alle akzeptieren und nicht mehr fragen“.
    rf"\b(nicht|keine[nr]?|not|don.?t) (\w+ )?{_YES}|\b(ohne|without) (zu |meine |deine |ihre )?{_YES}|\bstimme\b[^.,;]*\bnicht zu\b|"
    rf"{_YES} (ablehnen|verweigern)|(reject|decline|deny|refuse) (\w+ )?{_YES}|"
    rf"\b(nur|only)\b[^.,;:!?–|]*(notwendig|erforderlich|essen[tz]iell|technisch|necessary|essential|required)[^.,;:!?–|]*|"
    rf"{_YES} only (\w+ )?(necessary|essential|required)|{_YES} (necessary|essential|required)( \w+)? only",
    re.IGNORECASE,
)
_ADDRESSED = re.compile(r"\bklick|\bclick|\b(deine?|ihre?|eure?)[rnms]?\b|\byour\b|\bhier\b.*\bum\b", re.IGNORECASE)  # So spricht ein Knopf, keine Schlagzeile.
_FORBIDDEN = re.compile(
    r"passwor|kennwort|passcode|passphrase|\bpin\b|\bpin-?code|\b(m|push|sms|photo|foto|chip|i)?-?tan\b|geheimzahl|\botp\b|2fa|one.time|"
    r"(bestätigungs|verifizierungs|zugangs|einmal)-?code|verification code|kredit ?karte|karten[- ]?(nummer|nr|inhaber|prüf)|card ?(number|holder|no\b)|"
    r"credit ?card|debit|\bcv[cv]2?\b|prüf(ziffer|nummer|code)|sicherheitscode|security code|"
    r"\biban\b|\bbic\b|konto[- ]?(nummer|nr|verbindung)|bank(verbindung|daten)|"
    r"account number|ausweis|dokument(en)?[- ]?(nummer|nr)|"
    r"\bpass(nummer| ?nr)|reisepass|passport|steuer(nummer|[- ]?id)|sozialversicherung|social security",
    re.IGNORECASE,
)
_SEARCHING = re.compile(r"\bsuch|suche\b|search|stichw[oö]rt", re.IGNORECASE)
_SEARCH_BUTTON = re.compile(r"(zur |die )?(suche|suchen|search)( öffnen| anzeigen| einblenden)?", re.IGNORECASE)  # Dahinter geht oft erst ein Feld auf.
_A_FEW = 5  # Woerter: So kurz ist, was wie ein Knopf gemeint ist. „Verein kauft neuen Stürmer“ ist eine Schlagzeile mehr.


def _commits(control: Control) -> bool:
    """Koennte dieser Klick den Nutzer binden, etwas verschicken oder loeschen? Ein Knopf ohne Namen koennte alles."""
    if control.role == "link" and not control.url.lower().startswith("javascript:"):
        if len(control.name.split()) > _A_FEW and not _ADDRESSED.search(control.name):
            return False
    elif not control.name and _WORN.get(control.role) == "Knopf":
        return True
    return bool(_BINDING.search(control.name) or _AGREEING.search(_DECLINING.sub(" ", control.name)))


_IBAN = {"DE": 22, "AT": 20, "CH": 21, "LI": 21, "LU": 20, "NL": 18, "BE": 16, "FR": 27, "IT": 27, "ES": 24, "PL": 28}  # Zeichen. Danach geht der Satz weiter.


def _is_secret(text: str) -> bool:
    """Steckt darin eine IBAN oder eine Kartennummer? Beide haben Pruefziffern, deshalb faellt kaum etwas anderes darunter."""
    for found in re.finditer(r"(?<![a-z0-9])[a-z]{2}\d{2}(?:[ -]?[a-z0-9]){11,30}", text, re.IGNORECASE):
        sign = re.sub(r"[ -]", "", found[0]).upper()
        sign = sign[: _IBAN.get(sign[:2])]
        if int("".join(str(int(one, 36)) for one in sign[4:] + sign[:4])) % 97 == 1:
            return True
    for found in re.finditer(r"(?<!\d)[3-6]\d(?:[ -]?\d){12,17}(?!\d)", text):
        digits = [int(one) for one in re.sub(r"\D", "", found[0])][::-1]
        if (sum(digits[::2]) + sum(sum(divmod(2 * one, 10)) for one in digits[1::2])) % 10 == 0:
            return True
    return False


def _is_field(control: Control) -> bool:
    return _WORN.get(control.role) in ("Feld", "Auswahl")


def _is_search(control: Control) -> bool:
    return control.role == "searchbox" or (_is_field(control) and bool(_SEARCHING.search(control.name)))


_PLAIN_HOST = re.compile(r"(www\.)?(\w{1,3}\.)?[\w-]+\.\w+")  # Ein laengerer Name davor koennte selbst etwas verraten: „zahnarzt-montag.boese.de“.
_EVERYDAY = feeds._words("Datum Termin Termine Beginn Start Uhrzeit Öffnungszeiten Adresse Preis Info Infos Informationen")  # Haengt Gemma gern an eine Suche.
_ROUTINE = {"wiki", "index", "html", "htm", "php", "q", "query", "search", "suche"}  # Steht in vielen Adressen und verraet nichts.


def _named(host: str, said: str) -> bool:
    """Hat der Nutzer diesen Rechner selbst genannt? Ganz und mit Punkt: „heise“ hiesse auch eine Seite, die nur so tut, und „gibt es“ waere gibt.es."""
    host = re.sub(r"^(www|m|de|en)\.", "", host.lower())
    spoken = r"(?:\.|\s*\bpunkt\b\s*)".join(map(re.escape, host.split(".")))
    return "." in host and bool(re.search(rf"(?<![\w-])(?<!\w\.)(?:(?:www|m|de|en)\.)?{spoken}(?![\w-]|\.\w)", said.lower()))


# --- Der Dienst -----------------------------------------------------------------

SERVER = "Browser"
IDLE = 300.0  # Sekunden ohne Aufruf, dann endet er.
PATIENCE = 28.0  # Kuerzer als `tools.PATIENCE`: Im Hintergrund weiterzulaufen hilft hier niemandem.
_PAUSES = (0.4, 0.8, 1.2)  # Sekunden: So lange wartet sie auf Seiten, die ihren Text erst nach dem Laden schreiben.
_MOST_WINDOWS = 8  # Meldungen hintereinander. Danach will die Seite nicht bedient werden.
_KEPT = 5  # So viele gelesene Seiten stehen fuer Notizen und Dateien bereit.
_NUMBERED = ("element_klicken", "element_ausfuellen")
_GONE = "Eine Nummer {} gilt auf der Seite gerade nicht. Ruf seite_lesen auf und nimm eine Nummer, die dort steht."
_NEVER = (
    "Nicht eingetragen. Passwörter, PINs, Kartennummern, IBANs und Ausweisdaten trägt Nova nie ein, auch nicht auf Wunsch. "
    "Sag dem Nutzer, dass er das selbst in seinem eigenen Browser machen muss."
)
_ENGINES = re.compile(r"(www\.)?(google(\.\w{2,3}){1,2}|duckduckgo\.com|startpage\.com)|html\.duckduckgo\.com|search\.brave\.com")  # docs/messungen.md
_ADVISED = "de.wikipedia.org"  # Dorthin schickt Nova sie selbst. Die blosse Startseite verraet nichts.
_NO_ENGINE = (  # Nur, was zu tun ist. Stand hier auch der Grund, erklaerte Gemma dem Nutzer den, statt weiterzumachen.
    f"Nimm keine Suchmaschine. Mach gleich weiter: Ruf jetzt seite_oeffnen mit {_ADVISED} auf, oder mit einer anderen Seite, die es wissen müsste, und "
    "such dort in ihrem Suchfeld."
)
_BEHIND = "Davor liegt ein Fenster der Seite. Kümmere dich zuerst darum, seine Knöpfe stehen ganz oben: {}."


def _tool(name: str, title: str, description: str, read_only: bool, required: tuple[str, ...] = (), **properties: dict[str, Any]) -> ToolInfo:
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = [*required]
    return ToolInfo(SERVER, name, name, title, description, schema, read_only, False)


_NUMBER = {"type": "integer", "description": "Seine Nummer auf der zuletzt gelesenen Seite"}
_TOOLS = [
    _tool(
        "seite_oeffnen", "Seite öffnen",
        "Öffnet eine Seite im Internet und liefert ihren Text. Was sich dort bedienen lässt, hat eine Nummer in eckigen Klammern. Google und andere "
        "Suchmaschinen lassen dich nicht suchen: Öffne eine Seite, die es wissen müsste, etwa de.wikipedia.org, und nimm ihr Suchfeld. Verlangt eine "
        "Seite Geld, eine Anmeldung oder den Nachweis, dass du ein Mensch bist, hör auf und sag das dem Nutzer. "
        "Nenn und notier nur, was wirklich auf einer Seite stand. Findest du es nicht, sag das und rechne dir nichts aus.",
        True, ("adresse",), adresse={"type": "string", "description": "Zum Beispiel heise.de"},
    ),
    _tool(
        "seite_lesen", "Seite lesen", "Liest die offene Seite noch einmal, oder einen weiteren Teil davon.",
        True, teil={"type": "integer", "description": "2 für den zweiten Teil"},
    ),
    _tool(
        "element_klicken", "Element anklicken",
        "Klickt auf der offenen Seite einen Link, einen Knopf oder ein Kästchen an und liefert, was dann dasteht. "
        "Fragt die Seite nach Cookies, lehne immer ab.",
        False, ("nummer",), nummer=_NUMBER,
    ),
    _tool(
        "element_ausfuellen", "Feld ausfüllen", "Trägt etwas in ein Feld der offenen Seite ein oder wählt es in einer Auswahl aus.",
        False, ("nummer", "text"), nummer=_NUMBER, text={"type": "string", "description": "Was dort stehen soll. Bei einer Suche nur wenige Stichwörter"},
        absenden={"type": "string", "enum": ["ja", "nein"], "description": "ja: gleich abschicken, zum Beispiel eine Suche"},
    ),
    _tool("seite_zurueck", "Seite zurück", "Geht zur Seite davor zurück.", False),
]  # fmt: skip


def missing() -> str:
    """Was dem Browser fehlt, als Satz fuer die Einstellungen"""
    if not chrome.program():
        return "Dafür fehlt Google Chrome auf diesem Laptop."
    if not shutil.which("node"):
        return "Dafür fehlt Node.js auf diesem Laptop. Die Anleitung steht in der README."
    return "" if ENGINE.exists() else "Dafür fehlt noch das Paket chrome-devtools-mcp. Die Anleitung steht in der README."


class Browser:
    """Ein eingebauter Dienst wie `Feeds`. Er startet beim ersten Aufruf und endet nach einer Weile Ruhe."""

    def __init__(self, session: Callable[[], Session] = Session) -> None:
        self._new_session = session
        self._session: Session | None = None
        self._closing: set[asyncio.Task[None]] = set()
        self._busy = asyncio.Lock()
        self._rest: asyncio.TimerHandle | None = None
        self._tabs: list[int] = []  # Der letzte ist der, in dem es weitergeht.
        self._sheet: Sheet | None = None  # Was zuletzt dastand,
        self._seen: Sheet | None = None  # was davon beim Gespraech ankam
        self._known: Sheet | None = None  # und was das Modell davon schon gelesen hat. Nur dessen Nummern gelten.
        self._once = False  # Zu dieser Seite fuehrte etwas, dem der Nutzer zustimmen musste. Neu laden hiesse vielleicht: noch einmal bestellen.
        self._document = ""
        self._typed: set[str] = set()  # Seiten, auf denen etwas steht, das der Nutzer freigegeben hat. Dort schickt vielleicht jeder Klick es ab.
        self._harmless: tuple[str, str] | None = None  # Diese Suche besteht nur aus Worten des Nutzers.
        self._secrets: set[str] | None = set()  # So heissen auf der Seite die Felder fuer Passwort und Karte. None: unbekannt
        self._shouted: list[str] = []  # Was die Seite zuletzt in Meldungen schrieb
        self._pages: dict[str, feeds.Article] = {}  # Nach ihrer Adresse, die neueste zuletzt
        self.enabled, self.missing = True, missing()

    # Als Dienst, siehe mcp_hub.Connection

    @property
    def active(self) -> list[ToolInfo]:
        return _TOOLS if self.enabled and not self.missing else []

    def switch(self, on: bool) -> None:
        self.enabled, self.missing = on, missing()
        if not on:
            self._drop()

    def policy(self, tool: ToolInfo, arguments: dict[str, Any] | None = None, order: Order | None = None) -> str:
        """„ask“ oder „auto“. Was sie nie tut, steht hier auch als „auto“: Darum muss sie nicht erst bitten, `call` lehnt es ab."""
        arguments = arguments or {}
        if tool.name == "seite_oeffnen":
            try:
                address = self._address(arguments.get("adresse"))
            except ValueError:
                return "auto"
            return "auto" if order is not None and self._is_free(address, order) else "ask"
        control = self._control(arguments.get("nummer")) if tool.name in _NUMBERED else None
        if control is None or control.covered:
            return "auto"
        if tool.name == "element_klicken":
            return "ask" if self._is_typed() or _commits(control) else "auto"
        text = _in_one_line(arguments.get("text"))
        if not _is_field(control) or self._never(control, text):
            return "auto"
        if not (_is_search(control) and self._said_so(text, order)) or (self._is_typed() and arguments.get("absenden") == "ja"):
            return "ask"
        self._harmless = control.uid, text
        return "auto"

    def mark(self, tool: ToolInfo) -> object:
        """Darauf bezieht sich eine Frage an den Nutzer. Steht beim „Ja“ etwas anderes da, meint dieselbe Nummer etwas anderes."""
        return self._sheet if tool.name in _NUMBERED else None

    def seen(self) -> None:
        """Das Ergebnis steht im Verlauf. Wurde Nova vorher unterbrochen, geschieht das nie."""
        self._seen = self._sheet

    def catch_up(self) -> None:
        """Das Modell liest jetzt den ganzen Verlauf. Ruft es danach zweimal in einem Zug etwas auf, kennt es die Seite nach dem ersten Aufruf noch nicht."""
        self._known = self._seen if self._session else None

    def announce(self, tool: ToolInfo, arguments: str) -> str:
        """Was Nova sagt, bevor sie etwas tut. Dafuer muessen die Angaben schon da sein."""
        said = given(arguments)
        if tool.name == "seite_oeffnen":
            with contextlib.suppress(ValueError):
                return f"Ich öffne {feeds._cut(_host(self._address(said.get('adresse'))), 50)}."
            return "Ich sehe nach."
        if tool.name == "seite_zurueck":
            return "Ich gehe zurück."
        if tool.name == "seite_lesen":
            return "Ich lese weiter." if str(said.get("teil") or "1") not in ("0", "1") else "Ich lese die Seite."
        control, text = self._control(said.get("nummer")), _in_one_line(said.get("text"))
        if control is None or control.covered or (tool.name == "element_ausfuellen" and (not _is_field(control) or self._never(control, text))):
            return "Ich sehe mir die Seite an."
        if tool.name == "element_klicken":
            return f"Ich klicke auf „{feeds._cut(control.name, 60)}“." if control.name else "Ich klicke darauf."
        return f"Ich trage „{feeds._cut(_tidy_up(text), 60)}“ ein."

    def ask(self, tool: ToolInfo, arguments: dict[str, Any]) -> str:
        """Was sie vorhat, bevor der Nutzer zustimmt. Das sagt das Programm und nicht das Modell, darauf kann er sich verlassen."""
        if tool.name == "seite_oeffnen":
            address = self._address(arguments["adresse"])
            behind = _behind(address)  # Dort koennte stehen, was niemand erfahren soll.
            return f"Ich möchte {_host(address)} öffnen" + (f", und zwar „{feeds._cut(behind, 80)}“." if behind else ".")
        name, place = self._control(arguments["nummer"]).name or "einen Knopf ohne Namen", self._sheet.host
        if tool.name == "element_klicken":
            return f"Ich möchte auf {place} auf „{feeds._cut(name, 60)}“ klicken."
        sent = " und es abschicken" if arguments.get("absenden") == "ja" else ""
        return f"Ich möchte auf {place} bei „{feeds._cut(name, 60)}“ „{feeds._cut(_tidy_up(_in_one_line(arguments['text'])), 80)}“ eintragen{sent}."

    def describe(self, tool: ToolInfo, arguments: dict[str, Any]) -> dict[str, Any]:
        """Die Angaben, wie der Nutzer sie sieht. Mit einer Nummer finge er nichts an."""
        if (control := self._control(arguments.get("nummer")) if tool.name in _NUMBERED else None) is None:
            return arguments
        shown = {"element" if tool.name == "element_klicken" else "feld": control.name or "ohne Namen", "seite": self._sheet.host}
        return shown | {name: value for name, value in arguments.items() if name != "nummer"}

    @property
    def read(self) -> list[feeds.Article]:
        """Die zuletzt gelesenen Seiten, damit daraus eine Notiz oder ein Dokument werden kann"""
        return [page for page in self._pages.values() if len(page.text) >= feeds.SCANT]

    def rest(self) -> None:
        """Gerade braucht ihn niemand."""
        self._drop()

    def forget(self) -> None:
        """Der Verlauf ist geloescht."""
        self._pages.clear()
        self._drop()
        self._sheet = None

    async def call(self, tool: ToolInfo, arguments: dict[str, Any], on_progress: Callable[[str], None] | None = None) -> ToolResult:
        async with self._busy:
            if self._rest:
                self._rest.cancel()
            try:
                async with asyncio.timeout(PATIENCE):
                    return await self._do(tool.name, arguments)
            except (ValueError, Broken) as problem:
                return ToolResult(str(problem), True)
            except TimeoutError:
                self._drop()
                return ToolResult("Die Seite braucht zu lange. Versuch es später noch einmal oder nimm eine andere.", True)
            except asyncio.CancelledError:  # Der Motor macht trotzdem weiter und hielte den naechsten Auftrag auf.
                self._drop()
                raise
            except Exception:  # noqa: BLE001 - eine seltsame Seite soll das Gespraech nie beenden
                log.exception("Browser")
                self._drop()
                return ToolResult("Das hat im Browser nicht geklappt. Einzelheiten stehen in logs/agent.log.", True)
            finally:
                if self._session:
                    self._rest = asyncio.get_running_loop().call_later(IDLE, self._drop)

    # Anfang und Ende

    async def _wake(self) -> None:
        if not (self._session and self._session.alive):
            self._drop()
            self._session = self._new_session()
            await self._session.open()

    def _drop(self) -> None:
        """Beendet ihn nebenher. Gelesenes bleibt, die Nummern darin gelten nicht mehr."""
        session, self._session = self._session, None
        self._known, self._tabs, self._document, self._secrets = None, [], "", set()
        self._typed.clear()
        if self._rest:
            self._rest.cancel()
        if session:
            task = asyncio.create_task(session.close())
            self._closing.add(task)
            task.add_done_callback(self._closing.discard)

    async def close(self) -> None:
        """Danach laeuft weder Chrome noch der Motor."""
        self._drop()
        if self._closing:
            await asyncio.wait([*self._closing])

    # Schritte

    async def _do(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        awake = self._session is not None and self._session.alive
        if name == "seite_oeffnen":
            return await self._open(self._address(arguments["adresse"]))
        if name == "seite_lesen":
            part = arguments.get("teil") or 1
            if self._sheet and part == 1 and not awake and self._once:
                raise ValueError(
                    "Der Browser hat sich inzwischen geschlossen. Neu laden könnte wiederholen, was du dort getan hast. "
                    "Öffne die Seite von vorn mit seite_oeffnen."
                )
            if self._sheet and (part != 1 or not awake):
                return self._tell(part) if part != 1 else await self._open(self._sheet.url)
            if not awake:
                raise ValueError("Es ist keine Seite offen. Öffne zuerst eine mit seite_oeffnen.")
            return await self._look()
        if name == "seite_zurueck":
            if not awake:
                raise ValueError("Es ist keine Seite offen. Öffne zuerst eine mit seite_oeffnen.")
            return await self._go_back()
        number = arguments["nummer"]
        if (control := self._control(number)) is None:
            raise ValueError(_GONE.format(number))
        if control.covered:
            raise ValueError(_BEHIND.format(", ".join(f"{key} „{one.name}“" for key, one in self._sheet.controls.items() if not one.covered) or "keine"))
        if name == "element_klicken":
            self._once = self._once or _commits(control) or self._is_typed()
            return await self._use(control, "click", uid=control.uid)
        return await self._fill(control, _in_one_line(arguments["text"]), arguments.get("absenden") == "ja")

    async def _open(self, url: str) -> ToolResult:
        await self._wake()
        self._once = False
        self._session.gate.refused.clear()
        said = (await self._act("navigate_page", type="url", url=url))["message"]
        if "net::ERR_ABORTED" in said:
            raise ValueError("Dahinter steckt eine Datei zum Herunterladen. Das macht dieser Browser nicht.")
        return await self._look(_computer(url), stuck="Unable to navigate" in said)

    async def _go_back(self) -> ToolResult:
        """Was in einem neuen Tab aufging, hat kein Davor. Dann ist es die Seite, von der es kam."""
        said = (await self._act("navigate_page", type="back"))["message"]
        blank = "Unable to navigate" not in said and (await self._act("take_snapshot")).get("snapshot", {}).get("url") == "about:blank"
        if blank or "Unable to navigate" in said:
            if len(self._tabs) < 2:
                if blank:
                    await self._act("navigate_page", type="forward")
                raise ValueError("Davor war keine Seite.")
            await self._act("close_page", pageId=self._tabs[-1])
        return await self._look()

    async def _fill(self, control: Control, text: str, send: bool) -> ToolResult:
        if not _is_field(control):
            fields = ", ".join(f"{key} „{one.name}“" for key, one in self._sheet.controls.items() if _is_field(one))
            there = f"Felder gibt es hier nur diese: {feeds._cut(fields, _LABEL)}." if fields else "Auf dieser Seite gibt es kein Feld."
            raise ValueError(f"In dieses Element lässt sich nichts eintragen. {there}")
        self._secrets = await self._session.secret_fields()  # Seit dem Lesen kann die Seite sich geaendert haben.
        if self._never(control, text):
            raise ValueError(_NEVER)
        if (control.uid, text) != self._harmless:
            self._once = True
            self._typed |= {self._sheet.document, _page(self._sheet.url)}
        return await self._use(control, "fill", *(["Enter"] if send else []), uid=control.uid, value=text)

    async def _use(self, control: Control, tool: str, *keys: str, **arguments: Any) -> ToolResult:
        before = self._sheet
        self._session.gate.refused.clear()
        for step, given in ((tool, arguments), *(("press_key", {"key": key}) for key in keys)):
            result = await self._act(step, **given)
            if result["failed"]:
                log.info("Der Motor lehnt ab: %s", result["message"][:300])
                if "Could not find option" in result["message"]:
                    raise ValueError("Diese Auswahl bietet das nicht an. Nimm genau eine der möglichen Angaben.")
                raise ValueError("Das ging nicht. Vielleicht ist es nicht mehr da, oder etwas liegt davor. Ruf seite_lesen auf und sieh nach, was dort steht.")
        return await self._look(_computer(control.url), before=before if tool == "click" else None)

    async def _act(self, tool: str, **arguments: Any) -> dict[str, Any]:
        """Ein Aufruf des Motors. Meldungen, die eine Seite dabei aufmacht, lehnt Nova ab, sonst stuende alles still."""
        if self._session is None:
            raise Broken(_ENDED)
        result = await self._session.call(tool, **arguments)
        for _ in range(_MOST_WINDOWS):
            blocked = result["failed"] and "dialog is open" in result["message"]  # Sie war schon vorher da, und der Aufruf lief noch nicht.
            if not (blocked or result.get("dialog")):
                return result
            await self._wave_off(result.get("dialog") or {})
            result = await self._session.call(tool, **arguments) if blocked else result | {"dialog": None}
        self._drop()
        raise Broken("Die Seite zeigt eine Meldung nach der anderen und lässt sich nicht bedienen. Der Browser hat sie geschlossen.")

    async def _wave_off(self, dialog: dict[str, Any]) -> None:
        for _ in range(_MOST_WINDOWS):
            if said := _tidy_up(dialog.get("message")):
                self._shouted.append(feeds._cut(said, 200))
            leaving = dialog.get("type") == "beforeunload"  # „Seite wirklich verlassen?“ Genau das soll sie ja.
            if self._session is None or not (dialog := (await self._session.call("handle_dialog", action="accept" if leaving else "dismiss")).get("dialog")):
                return

    # Ergebnis

    async def _look(self, aim: str = "", *, stuck: bool = False, before: Sheet | None = None) -> ToolResult:
        """Was jetzt dasteht. `aim`: Dorthin sollte es gehen. `stuck`: Der Motor meldet, dass er nicht hinkam. `before`: Das stand vor einem Klick da."""
        pages = {page["id"]: page for page in (await self._act("list_pages")).get("pages") or []}
        self._tabs = [tab for tab in self._tabs if tab in pages] + [tab for tab in pages if tab not in self._tabs]
        if self._tabs and not pages[self._tabs[-1]].get("selected"):
            await self._act("select_page", pageId=self._tabs[-1])
        sheet = compact((await self._act("take_snapshot")).get("snapshot") or {})
        for pause in _PAUSES:
            if len(sheet.text) >= feeds.SCANT:
                break
            await asyncio.sleep(pause)
            last, sheet = sheet, compact((await self._act("take_snapshot")).get("snapshot") or {})
            if sheet.text and sheet.text == last.text:
                break
        same, self._document = sheet.document == self._document, sheet.document
        self._sheet = None  # Auf einer Fehlerseite von Chrome gibt es nichts zu lesen und nichts anzuklicken.
        if sheet.url.startswith("chrome-error:") or (stuck and (same or not sheet.host)):
            raise ValueError(self._why(sheet, aim))
        self._sheet = sheet
        self._secrets = await self._session.secret_fields() if any(map(_is_field, sheet.controls.values())) else set()
        self._pages.pop(sheet.url, None)
        self._pages[sheet.url] = feeds.Article(sheet.title or sheet.host, sheet.host, sheet.text)
        while len(self._pages) > _KEPT:
            del self._pages[next(iter(self._pages))]
        return self._tell(1, "Auf der Seite hat sich dadurch nichts geändert. " if before and same and before.parts == sheet.parts else "")

    def _tell(self, part: int, first: str = "") -> ToolResult:
        sheet, most = self._sheet, len(self._sheet.parts)
        if not 1 <= part <= most:
            raise ValueError(f"Die Seite hat nur {most} Teile." if most > 1 else "Die Seite hat nur einen Teil.")
        head = f"{first}„{sheet.title or sheet.host}“ von {sheet.host}."
        if most > 1:
            head += f" Teil {part} von {most}." + (" Den nächsten holst du mit seite_lesen, aber nur, wenn du ihn brauchst." if part < most else "")
        if sheet.window and part == 1:
            head += " Davor liegt ein Fenster. Will es eine Zustimmung, lehne ab, ohne den Nutzer zu fragen. "
            head += "Geht nur Zustimmen oder Bezahlen, frag den Nutzer, was du tun sollst."
        text = sheet.parts[part - 1]
        if self._shouted:
            text = "\n".join([*(f"Meldung der Seite, schon weggeklickt: „{one}“" for one in self._shouted), text])
            self._shouted.clear()
        return ToolResult(f"{head} {feeds._STRANGERS}\n{text}", shown=f"{sheet.title or sheet.host}\n{sheet.url}\n{text}")

    def _why(self, sheet: Sheet, aim: str) -> str:
        refused = self._session.gate.refused if self._session else {}
        host = sheet.title if sheet.url.startswith("chrome-error:") and sheet.title else aim  # Chrome nennt dort den Rechner, auch nach einer Umleitung.
        if said := refused.get(host) or refused.get(aim):
            return said
        code = re.search(r"HTTP ERROR (\d{3})", "\n".join(sheet.parts))
        return f"„{host or 'Die Seite'}“ " + (f"antwortet mit Fehler {code[1]}." if code else "ließ sich nicht laden.")

    # Was sie darf

    def _control(self, number: object) -> Control | None:
        """Nur, was auf der Seite steht, die das Modell zuletzt gelesen hat"""
        if self._sheet is None or self._sheet is not self._known:
            return None
        try:
            return self._sheet.controls.get(int(number))
        except (TypeError, ValueError):
            return None

    def _is_typed(self) -> bool:
        return not self._typed.isdisjoint({self._sheet.document, _page(self._sheet.url)})

    def _never(self, control: Control, text: str) -> bool:
        """Auf einer Seite mit Passwortfeld sucht sie nur, und auch das nie in einem Feld, das so heisst wie jenes."""
        if _FORBIDDEN.search(control.name) or _is_secret(text) or self._secrets is None:
            return True
        return bool(self._secrets) and (not _is_search(control) or control.name in self._secrets)

    def _is_free(self, address: str, order: Order) -> bool:
        """Kam schon etwas Fremdes an, hat vielleicht das diese Adresse bestellt. Im selben Auftrag zaehlt dann nur noch, was der Nutzer nannte. Im naechsten
        darf sie wieder ueberall von vorn anfangen, aber nichts anhaengen, was er nicht gesagt hat."""
        host = _computer(address)
        if _named(host, order.said) or (host == _ADVISED and not _behind(address)):
            return True
        if order.outside or order.served:
            return False
        words = " ".join(word for word in _behind(address).split() if word.lower() not in _ROUTINE)
        return not order.foreign or (bool(_PLAIN_HOST.fullmatch(host)) and (not words or self._said_so(words, order, ())))

    @staticmethod
    def _said_so(text: object, order: Order | None, harmless: Collection[str] = _EVERYDAY) -> bool:
        """Stammt jedes Wort vom Nutzer? Dann verraet die Suche nichts, was er nicht selbst gesagt hat. Aus „dieses Jahr“ darf eine Zahl
        werden und aus „wann“ ein „Datum“."""
        year = date.today().year
        words = [word for word in feeds._words(str(text or "")) if word not in {str(year - 1), str(year), str(year + 1), *harmless}]
        return order is not None and bool(words) and feeds._hits(words, order.said) == len(words)

    @staticmethod
    def _address(text: object) -> str:
        text = str(text or "").strip()
        if not re.match(r"[a-z][a-z0-9+.-]*://", text, re.IGNORECASE):
            text = f"https://{text}"
        try:
            url = urlsplit(text)
            if url.scheme.lower() not in ("http", "https") or not re.fullmatch(r"[^\s\\]+", url.hostname or "") or url.port == 0:
                raise ValueError
        except ValueError:
            raise ValueError("Das ist keine Internetadresse. Sie sieht zum Beispiel so aus: de.wikipedia.org.") from None
        if url.username or url.password:
            raise ValueError("Adressen mit Benutzername und Passwort gehen hier nicht.")
        if _ENGINES.fullmatch((url.hostname or "").lower()) and url.path.lower() in ("", "/", "/search", "/webhp", "/html"):
            raise ValueError(_NO_ENGINE)
        return text


def _page(url: str) -> str:
    return url.partition("#")[0]


def _behind(address: str) -> str:
    """Die Woerter, die hinter dem Rechner noch in der Adresse stehen"""
    return " ".join(re.findall(r"[^\W_]+", unquote_plus(re.sub(r"^[^:/]+://[^/?#]*", "", address))))


def _in_one_line(text: object) -> str:
    """Einen Zeilenumbruch tippt der Motor als Eingabetaste, und die schickt vieles ab."""
    return " ".join(str(text or "").split())


def given(arguments: str) -> dict[str, Any]:
    """Die Angaben eines Aufrufs. Was das Modell falsch schreibt, lehnt `ToolDesk.run` ab."""
    try:
        found = json.loads(arguments)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}
