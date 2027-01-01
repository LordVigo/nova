"""
Zugang vom Smartphone im eigenen Netzwerk: ein zweiter, verschluesselter Zugang neben dem am PC.

Mikrofon und Kamera gibt Chrome nur ueber https frei. Das Zertifikat stellt der Agent selbst aus, deshalb warnt der Browser beim ersten Mal.
Die Nova-App warnt nicht: Sie erkennt den PC am Fingerabdruck seines Schluessels, und den bekommt sie mit dem QR-Code.
Herein kommt nur, wer mit einem Code gekoppelt wurde, der am PC angezeigt wird.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import ipaddress
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import time
import winreg
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, NamedTuple
from urllib.parse import quote

import segno
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from pydantic import BaseModel
from starlette.types import ASGIApp
from uvicorn.protocols.http.h11_impl import H11Protocol

from .nameplate import Nameplate
from .paths import CONFIG
from .vault import write_atomic

log = logging.getLogger("agent.phone")

PORT_OFFSET = 23  # 8420 am PC, 8443 im Netzwerk
_LOOK_EVERY, _FIREWALL_EVERY = 2.0, 10.0
_CODE_SECONDS, _CODE_TRIES = 600, 5
UNLOCK_SECONDS, _UNLOCK_TRIES = 600, 5
_CERTIFICATE_DAYS = 5 * 365
_KEY = "handy-schluessel.pem"
_MOST_CONNECTIONS, _MOST_EACH = 512, 20  # Im Ganzen und je Adresse. Ein Handy kommt mit weniger als zehn aus.
_FIRST_BYTE = 10  # Sekunden: Wer nach dem Verbinden so lange nichts schickt, belegt nur einen Platz.
_PING_EVERY = 300  # Sekunden. Jedes Lebenszeichen weckt ein schlafendes Handy. Im Gespraech meldet sich die App von selbst viel oefter (clients.py).
_LOCKED = "Wer gekoppelt ist, lässt sich gerade nicht lesen. Schließe das Programm, in dem config/handy.json offen ist. Dann geht es von selbst weiter."
_RULES = r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules"

Firewall = Literal["open", "blocked", "missing", "unknown"]


class Device(BaseModel):
    """Ein gekoppeltes Geraet. Neue Felder brauchen eine Vorgabe, sonst waeren alte Dateien ungueltig und alle Geraete weg."""

    id: str
    name: str
    token: str  # Nur der Hash. Den Schluessel selbst kennt allein das Smartphone.
    since: date
    kind: str = "browser"  # Oder „app“
    install: str = ""  # Kennzeichnet dieselbe App auf demselben Handy.
    unlock: str = ""  # Hash des zweiten Schluessels. Die App gibt ihn erst nach Fingerabdruck oder PIN heraus.
    seen: datetime | None = None  # So war es zuletzt verbunden.


class Paired(NamedTuple):
    """Was ein Geraet beim Koppeln bekommt. `unlock` hat nur die App."""

    id: str
    token: str
    unlock: str


@dataclass
class _Lock:
    """Das Schloss vor den MCP-Servern, fuer jedes Geraet eines. Es steht nur im Arbeitsspeicher, nach einem Neustart ist also wieder zu."""

    open_until: float = 0.0
    wrong: int = 0  # Falsche Schluessel hintereinander
    barred_until: float = 0.0  # Bis dahin hilft auch der richtige nicht.


class _Saved(BaseModel):
    on: bool = False
    devices: list[Device] = []


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def find_address() -> str | None:
    """Adresse des PCs im Netzwerk. Windows nennt sie, ohne dass dafuer etwas verschickt wird."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
        except OSError:
            return None
        address = ipaddress.ip_address(probe.getsockname()[0])
    return str(address) if address.is_private and not address.is_link_local and not address.is_loopback else None


def _own_key(folder: Path, address: str = "") -> ec.EllipticCurvePrivateKey:
    """Der eine Schluessel des PCs fuer alle Adressen. Daran erkennen ihn die Apps, deshalb wird er nie erneuert.

    Frueher hatte jede Adresse ihren eigenen, zu finden in ihrem Zertifikat. Dann bleibt der von `address`, sonst der juengste.
    """
    file = folder / _KEY
    older = sorted(folder.glob("handy-*.pem"), key=lambda path: (path.name == f"handy-{address}.pem", path.stat().st_mtime), reverse=True)
    for path in (file, *(path for path in older if path != file)):
        try:
            key = serialization.load_pem_private_key(path.read_bytes(), None)
        except FileNotFoundError:  # Jeder andere Lesefehler bricht ab. Sonst entstuende ein neuer Schluessel, und jede App muesste neu gekoppelt werden.
            continue
        except ValueError:
            log.warning("%s ist beschaedigt und wird uebergangen.", path.name)
            continue
        break
    else:
        key = ec.generate_private_key(ec.SECP256R1())
        path = None
    if path != file:
        write_atomic(file, _pem(key))
    return key


def _pem(key: ec.EllipticCurvePrivateKey) -> str:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()


def _spki(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def fingerprint(folder: Path) -> str:
    """Woran die App den PC erkennt: SHA-256 ueber den oeffentlichen Schluessel (SPKI), als 43 Zeichen, die in eine Adresse passen"""
    return base64.urlsafe_b64encode(hashlib.sha256(_spki(_own_key(folder).public_key())).digest()).decode().rstrip("=")


def certificate(address: str, folder: Path) -> Path:
    """Zertifikat fuer diese Adresse, samt dem Schluessel des PCs. Es bleibt immer dasselbe, sonst warnt der Browser jedes Mal neu."""
    file, key = folder / f"handy-{address}.pem", _own_key(folder, address)
    now = datetime.now(UTC)
    with contextlib.suppress(OSError, ValueError):
        known = x509.load_pem_x509_certificate(file.read_bytes())
        if known.not_valid_after_utc > now + timedelta(days=30) and _spki(known.public_key()) == _spki(key.public_key()):
            return file
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Sprachagent")])
    signed = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=_CERTIFICATE_DAYS))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(address))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    write_atomic(file, _pem(key) + signed.public_bytes(serialization.Encoding.PEM).decode())
    return file


def judge(rules: Iterable[str], program: str, port: int, profile: str) -> Firewall:
    """Liest aus den Firewall-Regeln, ob Windows Verbindungen zu diesem Programm durchlaesst. Ein Verbot geht immer vor."""
    verdict: Firewall = "missing"
    for rule in rules:
        fields: dict[str, set[str]] = {}
        for part in rule.split("|"):
            name, _, value = part.partition("=")
            fields.setdefault(name, set()).add(value)
        apps = {os.path.normcase(os.path.expandvars(app)) for app in fields.get("App", ())}
        if (
            fields.get("Active") != {"TRUE"}
            or fields.get("Dir") != {"In"}
            or not fields.get("Protocol", {"6"}) & {"6", "256"}
            or (apps and os.path.normcase(program) not in apps)
            or not _covers(fields.get("LPort"), port)
            or profile not in fields.get("Profile", {profile})
            or fields.keys() & {"Svc", "AppPkgId", "LUAuth", "IFType"}  # Gilt nur fuer Dienste, Apps oder bestimmte Verbindungen
        ):
            continue
        if fields.get("Action") == {"Block"}:
            if not fields.keys() & {"RA4", "RA6"}:
                return "blocked"
        elif fields.get("Action") == {"Allow"} and (apps or "LPort" in fields) and fields.get("RA4", {"LocalSubnet"}) & {"LocalSubnet", "LocalSubnet4"}:
            verdict = "open"
    return verdict


def _covers(ports: set[str] | None, port: int) -> bool:
    if ports is None:
        return True
    for entry in ports:
        first, _, last = entry.partition("-")
        if first.isdigit() and int(first) <= port <= int(last or first):
            return True
    return False


def firewall(address: str, port: int) -> Firewall:
    """Laesst Windows das Smartphone durch? Nur gelesen, geaendert wird hier nichts."""
    query = f"(Get-NetIPAddress -IPAddress {ipaddress.ip_address(address)} | Get-NetConnectionProfile).NetworkCategory"
    try:
        answer = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", query],
            capture_output=True, timeout=30, encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
        )  # fmt: skip
        profile = {"Public": "Public", "Private": "Private", "DomainAuthenticated": "Domain"}[answer.stdout.strip()]
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _RULES) as key:
            rules = [str(winreg.EnumValue(key, index)[1]) for index in range(winreg.QueryInfoKey(key)[1])]
    except (OSError, KeyError, subprocess.SubprocessError):
        return "unknown"
    # In der virtuellen Umgebung lauscht das eigentliche Python, nicht dessen Starter.
    return judge(rules, getattr(sys, "_base_executable", sys.executable), port, profile)


class _Guest(H11Protocol):
    """Eine Verbindung aus dem Netzwerk. Dort darf jeder anklopfen, auch wer nur Verbindungen sammelt, bis fuer das Handy keine mehr uebrig ist."""

    def connection_made(self, transport: asyncio.Transport) -> None:
        super().connection_made(transport)
        self.timeout_keep_alive_task = self.loop.call_later(_FIRST_BYTE, transport.abort)  # Beim ersten Byte loescht uvicorn diese Frist selbst.
        address = self.client and self.client[0]
        if sum(guest.client is not None and guest.client[0] == address for guest in self.connections) > _MOST_EACH:
            transport.abort()  # `close` wartete darauf, dass sich auch die Gegenseite verabschiedet.


class _Server(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self):
        yield  # Strg+C behandelt der Server fuer den PC.


class _Door:
    """Der offene Zugang: ein Server auf einer Adresse, dazu das Namensschild, unter dem die App ihn nach einem Wechsel der Adresse wiederfindet"""

    def __init__(self, server: _Server, listener: socket.socket, address: tuple[str, int]) -> None:
        self._server, self._listener, self._address = server, listener, address
        self._plate: Nameplate | None = None
        self._task = asyncio.create_task(server.serve(sockets=[listener]))

    @classmethod
    async def open(cls, app: ASGIApp, address: str, port: int, file: Path) -> _Door:
        server = _Server(uvicorn.Config(
            app, http=_Guest, log_config=None, access_log=False, lifespan="off", proxy_headers=False, server_header=False, ws_max_size=8_000_000,
            ssl_certfile=file, limit_concurrency=_MOST_CONNECTIONS, timeout_graceful_shutdown=2,
            ws_ping_interval=_PING_EVERY, ws_ping_timeout=60, ws_per_message_deflate=False,  # Ton laesst sich nicht packen, es kostet nur Rechenzeit.
        ))  # fmt: skip
        door = cls(server, _listen(address, port), (address, port))
        while not server.started:
            if door._task.done():
                door._listener.close()
                await door._task
                raise OSError("Der Server ist gleich wieder ausgegangen.")
            await asyncio.sleep(0.02)
        if not ipaddress.ip_address(address).is_loopback:  # 127.0.0.1 gibt es nur bei Versuchen ueber USB, dort sucht niemand nach dem PC.
            try:
                door._plate = Nameplate(socket.gethostname(), address)
            except OSError as error:
                log.warning("Unter seinem Namen ist der PC gerade nicht zu finden, nur unter seiner Adresse: %s", error)
        return door

    async def repair(self) -> None:
        """Python 3.12 schliesst den Zugang fuer Neue, wenn ein Geraet im falschen Moment abbricht. Wer schon verbunden ist, redet weiter."""
        if self._listener.fileno() != -1:
            return
        config, state = self._server.config, self._server.server_state
        self._listener = _listen(*self._address)
        again = await asyncio.get_running_loop().create_server(
            lambda: config.http_protocol_class(config=config, server_state=state, app_state={}), sock=self._listener, ssl=config.ssl, backlog=config.backlog
        )
        self._server.servers = [again]
        log.info("Zugang fuer Smartphones wieder geoeffnet")

    async def close(self) -> None:
        if self._plate:
            self._plate.close()
        self._server.should_exit = True
        await self._task
        self._listener.close()


def _listen(address: str, port: int) -> socket.socket:
    listener = socket.socket()
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((address, port))
    except OSError:
        listener.close()
        raise
    return listener


class Phones:
    """Schaltet den Zugang ein und aus, haelt ihn bei einem Netzwechsel am Laufen und kennt die gekoppelten Geraete."""

    def __init__(self, port: int, on_change: Callable[[], None], on_removed: Callable[[str], None], *, address: str | None = None, folder: Path = CONFIG) -> None:
        self.port = port
        self.address: str | None = None  # Nur gesetzt, solange der Zugang wirklich offen ist
        self._on_change, self._on_removed = on_change, on_removed
        self._find: Callable[[], str | None] = (lambda: address) if address else find_address
        self._folder, self._file = folder, folder / "handy.json"
        self._saved, self._detail, self._firewall = _Saved(), "", "unknown"
        self._unread, self._unsaved = True, False  # Das holt `run` nach, sobald kein anderes Programm mehr die Datei festhaelt.
        self._load()
        self._code, self._code_until, self._tries = "", 0.0, 0
        self._locks: defaultdict[str, _Lock] = defaultdict(_Lock)
        self._wake = asyncio.Event()

    def _load(self) -> None:
        """Laesst sich nicht lesen, wer gekoppelt ist, kommt so lange niemand herein, und gespeichert wird nichts. Sonst waeren danach alle vergessen."""
        try:
            self._saved = self._read()
        except OSError as error:
            if not self._detail:
                log.warning("%s lässt sich nicht lesen: %s", self._file, error)
            self._detail = _LOCKED
        else:
            self._unread, self._detail = False, ""

    def _read(self) -> _Saved:
        try:
            return _Saved.model_validate_json(self._file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return _Saved()
        except ValueError:
            damaged = self._file.with_name(f"{self._file.name}.defekt")
            os.replace(self._file, damaged)
            log.error("%s war beschädigt und heißt jetzt %s. Handys müssen neu gekoppelt werden.", self._file, damaged.name)
            return _Saved()

    def _save(self) -> None:
        if self._unread:
            raise ValueError(_LOCKED)
        self._unsaved = True
        write_atomic(self._file, json.dumps(self._saved.model_dump(mode="json"), indent=1, ensure_ascii=False))
        self._unsaved = False

    # --- Zustand

    @property
    def on(self) -> bool:
        """Will der Nutzer Handys hereinlassen? Offen ist der Zugang auch dann nur, solange es ein passendes Netz gibt."""
        return self._saved.on

    @property
    def host(self) -> str:
        return f"{self.address}:{self.port}"

    def describe(self) -> dict[str, Any]:
        return {
            "on": self._saved.on, "open": self.address is not None, "url": f"https://{self.host}/" if self.address else "", "detail": self._detail,
            "firewall": self._firewall, "pairing": self.pairing,
            "devices": [device.model_dump(mode="json", exclude={"token", "install", "unlock"}) for device in self._saved.devices],
        }  # fmt: skip

    async def switch(self, on: bool) -> None:
        """Ein- oder ausschalten und kurz abwarten, bis es so weit ist."""
        if self._unread:
            raise ValueError(_LOCKED)
        if on != self._saved.on:
            self._saved.on, self._code = on, ""
            self._detail = "Der Zugang wird geöffnet" if on else ""
            self._save()
        self._wake.set()
        for _ in range(100):
            if (self.address is not None) == self._saved.on:
                break
            await asyncio.sleep(0.05)

    # --- Koppeln

    def new_code(self) -> dict[str, Any]:
        if not self.address:
            raise ValueError("Der Zugang ist noch nicht offen.")
        pin = fingerprint(self._folder)
        self._code, self._code_until, self._tries = f"{secrets.randbelow(1_000_000):06}", time.monotonic() + _CODE_SECONDS, 0
        # Was hinter # steht, schickt ein Browser nicht mit. Fingerabdruck und Rechnername braucht nur die App.
        link = f"https://{self.host}/#v=2&c={self._code}&k={pin}&n={quote(socket.gethostname(), safe='')}"
        picture = segno.make_qr(link, error="m").svg_data_uri(border=4, dark="#000", light="#fff", omitsize=True)
        return {"code": self._code, "link": link, "check": pin[:12], "qr": picture, "seconds": _CODE_SECONDS}

    def pair(self, code: str, name: str, *, kind: str = "browser", install: str = "", known: str = "") -> Paired:
        """Prueft den Code und liefert die Schluessel fuer das Geraet. Jeder Code gilt nur einmal.

        Kennt der PC das Geraet schon, ersetzt der neue Eintrag den alten: die App an `install`, einen Browser an seinem bisherigen Schluessel `known`.
        """
        if not self._code or time.monotonic() > self._code_until:
            raise ValueError("Gerade gilt kein Code. Drücke am PC auf „Handy verbinden“ und dann auf „Neuer Code“.")
        if not secrets.compare_digest(code.encode(), self._code.encode()):
            self._tries += 1
            if self._tries >= _CODE_TRIES:
                self._code = ""
                log.warning("Code nach %d falschen Versuchen verworfen", _CODE_TRIES)
                self._on_change()
            raise ValueError("Der Code stimmt nicht.")
        self._code = ""
        kind, install = "app" if kind == "app" else "browser", install.encode(errors="replace").decode()[:64]  # Ein halbes Zeichen liesse sich nicht speichern.
        token, unlock = secrets.token_urlsafe(32), secrets.token_urlsafe(32) if kind == "app" else ""
        cleaned = " ".join("".join(letter for letter in name if letter.isprintable()).split())[:40]
        former = self.who(known) if known and kind == "browser" else None
        places = [
            index for index, device in enumerate(self._saved.devices)
            if device.kind == kind and (device.id == former or (install and device.install == install))
        ]  # fmt: skip
        place = places[0] if places else len(self._saved.devices)
        device = Device(
            id=self._saved.devices[place].id if places else secrets.token_hex(4), name=cleaned or "Smartphone", token=_hash(token), since=date.today(),
            kind=kind, install=install, unlock=_hash(unlock) if unlock else "",
        )  # fmt: skip
        self._saved.devices[place : place + 1] = [device]
        self._locks.pop(device.id, None)
        self._save()
        log.info("Gerät gekoppelt: %s", cleaned)
        self._on_change()
        return Paired(device.id, token, unlock)

    def unlock(self, device_id: str, secret: str) -> bool:
        """Stimmt der zweite Schluessel der App, darf sie zehn Minuten lang die MCP-Server einrichten. Benutzen verlaengert die Zeit nicht."""
        device = self.find(device_id)
        if device is None or self.barred(device_id):
            return False
        lock = self._locks[device_id]
        if device.unlock and secrets.compare_digest(device.unlock, _hash(secret)):
            lock.open_until, lock.wrong = time.monotonic() + UNLOCK_SECONDS, 0
            log.info("MCP-Server freigeschaltet für %s", device.name)
            return True
        lock.wrong += 1
        if lock.wrong >= _UNLOCK_TRIES:
            lock.barred_until, lock.wrong = time.monotonic() + UNLOCK_SECONDS, 0
            log.warning("%d falsche Versuche, die MCP-Server freizuschalten: %s", _UNLOCK_TRIES, device.name)
        return False

    def unlocked(self, device_id: str) -> bool:
        return time.monotonic() < self._locks[device_id].open_until

    def barred(self, device_id: str) -> bool:
        """Nach zu vielen falschen Schluesseln wartet dieses Geraet genauso lange."""
        return time.monotonic() < self._locks[device_id].barred_until

    @property
    def devices(self) -> list[Device]:
        return self._saved.devices

    def find(self, device_id: str) -> Device | None:
        return next((device for device in self._saved.devices if device.id == device_id), None)

    def saw(self, device_id: str) -> None:
        """Dieses Geraet ist gerade gekommen oder gegangen."""
        if device := self.find(device_id):
            device.seen = datetime.now().astimezone().replace(microsecond=0)
            with contextlib.suppress(OSError):  # Nur eine Angabe fuer die Liste. Deshalb soll keine Verbindung scheitern.
                self._save()
            self._on_change()

    @property
    def pairing(self) -> bool:
        return bool(self._code) and time.monotonic() < self._code_until

    def who(self, token: str) -> str | None:
        """Kennung des Geraets zu diesem Schluessel"""
        wanted = _hash(token)
        return next((device.id for device in self._saved.devices if secrets.compare_digest(device.token, wanted)), None)

    def remove(self, device_id: str) -> None:
        """Getrennt wird sofort, auch wenn sich das gerade nicht speichern laesst."""
        self._saved.devices = [device for device in self._saved.devices if device.id != device_id]
        self._locks.pop(device_id, None)
        self._on_removed(device_id)
        try:
            self._save()
        except PermissionError as error:
            log.warning("%s lässt sich nicht speichern: %s", self._file, error)
            raise ValueError(
                "Das Gerät ist getrennt. Schließe das Programm, in dem config/handy.json offen ist, sonst ist es nach dem nächsten Start wieder gekoppelt."
            ) from None
        finally:
            self._on_change()

    # --- Zugang

    async def run(self, app: ASGIApp) -> None:
        """Laeuft neben dem Agenten her und oeffnet oder schliesst den Zugang, wie es gerade passt."""
        door: _Door | None = None
        check: asyncio.Task[None] | None = None
        before: str | None = None
        try:
            while True:
                self._wake.clear()
                if self._unread:
                    self._load()
                    if not self._unread:
                        self._on_change()
                if self._unsaved:
                    with contextlib.suppress(OSError):
                        self._save()
                found = await asyncio.to_thread(self._find) if self._saved.on else None
                moved = found != self.address and (found == before or not self._saved.on)  # Erst beim zweiten Mal glauben
                before = found
                if door and moved:
                    self.address = None
                    if check:
                        check.cancel()
                    await door.close()
                    door = None
                    self._on_change()
                if door:
                    try:
                        await door.repair()
                    except OSError as error:  # Beim naechsten Mal klappt es.
                        log.warning("Zugang laesst sich nicht wieder oeffnen: %s", error)
                elif self._saved.on:
                    detail = self._detail
                    if found:
                        try:
                            door = await _Door.open(app, found, self.port, await asyncio.to_thread(certificate, found, self._folder))
                            self.address, self._detail = found, ""
                            log.info("Zugang fuer Smartphones offen auf %s", self.host)
                            self._on_change()
                            check = asyncio.create_task(self._watch_firewall(found))
                        except Exception as error:  # Der Agent am PC muss weiterlaufen, egal was hier schiefgeht.
                            log.warning("Zugang laesst sich nicht oeffnen: %s", error)
                            self._detail = f"Der Zugang lässt sich gerade nicht öffnen: {error}"
                    else:
                        self._detail = "Der PC ist gerade in keinem Netzwerk."
                    if self._detail != detail and not door:
                        self._on_change()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), _LOOK_EVERY)
        finally:
            self.address = None
            if check:
                check.cancel()
            if door:
                await door.close()

    async def _watch_firewall(self, address: str) -> None:
        """Nachsehen, bis Windows das Smartphone durchlaesst. So verschwindet der Hinweis, sobald er erledigt ist."""
        while True:
            found = await asyncio.to_thread(firewall, address, self.port)
            if found != self._firewall:
                self._firewall = found
                self._on_change()
            if found in ("open", "unknown"):
                return
            await asyncio.sleep(_FIREWALL_EVERY)
