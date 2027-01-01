"""Externe MCP-Server verbinden und ihre Werkzeuge fuer das Sprachmodell bereitstellen.

Jeder Server laeuft in einem eigenen Task. Faellt einer aus, arbeiten die
anderen weiter. Umgebungsvariablen und HTTP-Header gelten als geheim: In
`config/mcp.json` stehen nur ihre Namen, die Werte liegen verschluesselt im Vault.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import hashlib
import itertools
import json
import logging
import math
import os
import re
import shutil
import ssl
import webbrowser
from collections.abc import AsyncIterator, Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import unquote, urlsplit

import httpx2
from mcp import (
    Client,
    ConnectionClosedError,
    InputRequiredRoundsExceededError,
    MCPError,
    Method,
    RequestTimeoutError,
    SessionNotFoundError,
    StdioServerParameters,
    UrlElicitationRequiredError,
    stdio_client,
    types,
)
from mcp.client import ClaimContext, ClientExtension, ResultClaim
from mcp.client.oauth import (
    AuthorizationRequiredError,
    Challenge,
    FileOAuthStore,
    OAuthApp,
    OAuthError,
    OAuthUnavailableError,
    PreRegistrationRequiredError,
    RegisteredClient,
    ServerSettings,
    UserAuth,
    authorize_in_browser,
)
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.client.subscriptions import SubscriptionLost
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from . import __version__
from .paths import CONFIG, LOGS
from .vault import Vault, write_atomic

if TYPE_CHECKING:
    from .browser import Browser
    from .feeds import Feeds

log = logging.getLogger("agent.mcp")
logging.getLogger("httpx2").setLevel(logging.WARNING)  # Sonst stuende jede Adresse samt Schluessel im Protokoll.
logging.getLogger("mcp").setLevel(logging.CRITICAL)  # Ebenso Sitzungsnummern. Was schiefging, schreibt Nova selbst, unter „agent.mcp“.

Policy = Literal["auto", "ask", "off"]
State = Literal["off", "connecting", "ready", "signin", "error"]

CONNECT_SECONDS = 120  # npx und uvx laden beim ersten Start erst Pakete.
SIGNIN_SECONDS = 330
RETRY_SECONDS = (1, 5, 15, 60, 300)
STABLE_SECONDS = 60  # Hat eine Verbindung so lange gehalten, wird sie nach einem Abbruch sofort neu aufgebaut.
SUBSCRIBE_AGAIN_SECONDS = 60
STOP_SECONDS = 3
OUTAGE_SECONDS = 120  # So lange darf der Server waehrend einer langen Aufgabe unerreichbar sein.
MAX_TIMEOUT = 7200
QUESTION_TRIES = 3
IN_VAULT = "${vault}"
MAX_DESCRIPTION = 400
MAX_PARAMETER_DESCRIPTION = 160
SIGN_IN_NEEDED = "Dieser Server verlangt eine Anmeldung."
_NOT_MCP = "Unter dieser Adresse antwortet kein MCP-Server. Vielleicht stimmt die Verbindungsart (HTTP oder SSE) nicht."

# Programme, die nur ein anderes starten. Als Name fuer einen Server taugen sie nicht.
_LAUNCHERS = frozenset("npx npm uvx uv python python3 pythonw py node bunx bun deno docker podman pnpm yarn cmd run exec tool dlx x".split())

# ${NAME}, ${env:NAME}, ${input:NAME} und ${NAME:-Vorgabe}
_PLACEHOLDER = re.compile(r"\$\{(?:(?P<kind>env|input):)?(?P<name>[^{}:=]+)(?::-(?P<default>[^{}]*))?\}")

# Namen von Angaben, deren Wert geheim ist: --api-key, tavilyApiKey, access_token, aber nicht --max-tokens
_SECRET_NAME = r"(?:key|[\w.-]*(?:(?:api|access|secret|private|auth|license)[-_.]?key|token|secret|password))"
_SECRET_PARAMETER = re.compile(rf"(?P<before>[?&](?P<name>{_SECRET_NAME})=)(?P<value>[^&#\s]+)", re.IGNORECASE)
_SECRET_OPTION = re.compile(rf"(?P<before>-{{0,2}}(?P<name>{_SECRET_NAME})=)(?P<value>.+)", re.IGNORECASE)
_SECRET_HEADER = re.compile(rf"(?P<before>(?P<name>Authorization|{_SECRET_NAME}):\s*(?:(?:Bearer|Basic)\s+)?)(?P<value>\S+)", re.IGNORECASE)
_SECRET_FLAG = re.compile(rf"--?(?P<name>{_SECRET_NAME})", re.IGNORECASE)
_SECRET_LOGIN = re.compile(r"(?<=://)(?P<before>[^\s/?#:@]*:)(?P<value>[^\s/?#]+)(?=@)")  # postgresql://name:kennwort@rechner


def _is_web_address(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname)


class OAuthClient(BaseModel):
    """Fest registrierter OAuth-Client, falls ein Anbieter keine automatische Registrierung erlaubt."""

    issuer: str
    client_id: str
    client_secret: str = ""
    scopes: list[str] = Field(default_factory=list)
    redirect_uri: str = "http://127.0.0.1:8788/callback"

    @field_validator("issuer")
    @classmethod
    def _issuer(cls, value: str) -> str:
        if not _is_web_address(value):
            raise ValueError("Die Adresse des Anmeldeservers muss mit https:// beginnen.")
        return value

    @field_validator("redirect_uri")
    @classmethod
    def _redirect_uri(cls, value: str) -> str:
        if not re.match(r"http://(127\.0\.0\.1|localhost):\d+(/|$)", value):
            raise ValueError("Die Rückadresse muss mit http://127.0.0.1: und einer Portnummer beginnen.")
        return value

    @field_validator("scopes", mode="before")
    @classmethod
    def _scopes(cls, value: Any) -> Any:
        return value.split() if isinstance(value, str) else value


class ServerConfig(BaseModel):
    name: str
    transport: Literal["stdio", "http", "sse"]
    command: str = ""
    args: list[str] = Field(default_factory=list)
    cwd: str = ""
    env: dict[str, str] = Field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    oauth: OAuthClient | None = None
    enabled: bool = True
    timeout: int = Field(default=600, ge=5, le=MAX_TIMEOUT)
    policies: dict[str, Policy] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"[\w .\-]{1,40}", value):
            raise ValueError("Der Name darf nur Buchstaben, Ziffern, Leerzeichen, Punkt und Bindestrich enthalten (max. 40).")
        return value

    @model_validator(mode="after")
    def _target(self) -> ServerConfig:
        if self.transport == "stdio":
            if not self.command.strip():
                raise ValueError("Für einen lokalen Server fehlt der Befehl.")
        elif not (_PLACEHOLDER.match(self.url) or _is_web_address(self.url)):
            raise ValueError("Die Adresse muss mit http:// oder https:// beginnen.")
        return self

    @property
    def missing(self) -> list[str]:
        """Namen der Werte, die der Nutzer noch eintragen muss."""
        values = self.headers | self.env
        texts = (self.command, *self.args, self.cwd, self.url, *values.values())
        names = [*values, *(found["name"] for text in texts for found in _PLACEHOLDER.finditer(text))]
        if self.oauth and not self.oauth.client_id:
            names.append("client_id")
        return [name for name in dict.fromkeys(names) if not values.get(name)]

    def filled(self) -> ServerConfig:
        """Fassung mit eingesetzten Platzhaltern. Sie dient nur dem Start und wird weder gespeichert noch angezeigt."""
        if self.missing:
            raise ValueError(f"Es fehlt noch ein Wert für {_listed(self.missing)}.")
        values = self.headers | self.env

        def fill(text: str) -> str:
            return _PLACEHOLDER.sub(lambda found: values[found["name"]], text)

        values |= {name: fill(value) for name, value in self.env.items()}
        return read_config(
            self.model_dump()
            | {name: fill(getattr(self, name)) for name in ("command", "cwd", "url")}
            | {"args": [fill(value) for value in self.args]}
            | {"env": {name: values[name] for name in self.env}}
            | {"headers": {name: fill(value).strip() for name, value in self.headers.items()}}
        )


@dataclass
class ToolInfo:
    server: str
    name: str
    function: str
    title: str  # Lesbar und vorlesbar, zum Beispiel „Read wiki page“
    description: str
    schema: dict[str, Any]
    read_only: bool
    destructive: bool

    def spec(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {"name": self.function, "description": self.description, "parameters": self.schema},
        }

    @property
    def size(self) -> int:
        """So viele Zeichen kostet das Werkzeug im Prompt."""
        return len(json.dumps(self.spec(), ensure_ascii=False))


@dataclass
class ToolResult:
    text: str
    is_error: bool = False
    shown: str = ""  # Steht in der Karte, wenn dort etwas anderes stehen soll als beim Modell.


@dataclass
class Question:
    """Rueckfrage eines Servers waehrend eines Aufrufs. Ohne Felder und Adresse ist es eine einfache Freigabe."""

    id: str
    server: str
    message: str
    fields: list[dict[str, Any]] = field(default_factory=list)
    url: str = ""


# --- Konfiguration einlesen -------------------------------------------------


def read_config(data: Any) -> ServerConfig:
    """Wie ServerConfig.model_validate, aber jeder Fehler ist ein einzelner deutscher Satz."""
    try:
        return ServerConfig.model_validate(data)
    except ValidationError as error:
        problem = error.errors()[0]
        cause = problem.get("ctx", {}).get("error")
        place = ".".join(str(part) for part in problem["loc"])
        raise ValueError(str(cause or f"Das Feld „{place}“ fehlt oder hat keinen gültigen Wert.")) from error


def parse_servers(text: str, fallback_name: str = "") -> list[ServerConfig]:
    """Uebliche Schreibweisen verstehen: Claude Desktop, Cursor, VS Code, Gemini CLI, nur eine Adresse oder nur ein Startbefehl."""
    text = text.strip()
    if re.fullmatch(r"\w+://\S+", text):
        host = urlsplit(text).hostname if _is_web_address(text) else ""
        return [_from_entry(fallback_name or host or "server", {"url": text})]
    if text and "\n" not in text and not re.match(r'[{\[]|"[^"]*"\s*:', text):
        words = _split_command(text.removeprefix("$ "))
        return [_from_entry(fallback_name or _name_of(words), {"command": words[0], "args": words[1:]})]
    if text.startswith('"'):
        text = f"{{{text.rstrip(',')}}}"  # In Anleitungen fehlen oft die aeusseren Klammern.
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"Kein gültiges JSON: Zeile {error.lineno}, Spalte {error.colno}.") from error
    if not isinstance(data, dict):
        raise ValueError("Erwartet wird ein JSON-Objekt.")
    if isinstance(data.get("mcp"), dict):
        data = data["mcp"]
    for key in ("mcpServers", "servers", "mcp_servers", "context_servers"):
        if isinstance(data.get(key), dict):
            data = data[key]
            break
    if _is_entry(data):
        return [_from_entry(fallback_name or str(data.get("name") or "server"), data)]
    entries = {name: entry for name, entry in data.items() if isinstance(entry, dict) and _is_entry(entry)}
    if not entries:
        raise ValueError("Keinen Server gefunden. Erwartet wird ein Eintrag mit „command“ oder „url“.")
    return [_from_entry(name, entry) for name, entry in entries.items()]


def _split_command(text: str) -> list[str]:
    """Befehlszeile so zerlegen, wie Windows es tut. Die Schraegstriche in Pfaden bleiben dabei erhalten."""
    split = ctypes.WinDLL("shell32").CommandLineToArgvW
    split.argtypes, split.restype = (ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)), ctypes.POINTER(ctypes.c_wchar_p)
    free = ctypes.WinDLL("kernel32").LocalFree
    free.argtypes, free.restype = (ctypes.c_void_p,), ctypes.c_void_p
    count = ctypes.c_int()
    parts = split(text, ctypes.byref(count))
    try:
        return parts[: count.value]
    finally:
        free(parts)


def _name_of(command: list[str]) -> str:
    """Rufname aus einem Startbefehl: „npx -y @firma/server-notizen@1.2“ wird zu „server-notizen“."""
    for word in command:
        name = re.sub(r"(?<=.)@.*|\.(exe|cmd|bat|ps1|py|m?js|ts)$", "", re.split(r"[\\/]", word)[-1], flags=re.IGNORECASE)
        if name and word[0] not in "-/" and name.lower() not in _LAUNCHERS:
            return name
    return "server"


def _is_entry(entry: dict[str, Any]) -> bool:
    return any(isinstance(entry.get(key), str) for key in ("command", "url", "httpUrl", "serverUrl"))


def _from_entry(name: str, entry: dict[str, Any]) -> ServerConfig:
    env: dict[str, str] = {}
    env |= _secrets(_part(entry, "env", dict), env)
    headers = _secrets(_part(entry, "headers", dict), env)
    url = str(entry.get("url") or entry.get("httpUrl") or entry.get("serverUrl") or "")
    kind = str(entry.get("type") or entry.get("transport") or "").lower()
    if not url:
        transport = "stdio"
    else:
        transport = "sse" if kind == "sse" or (not kind and url.partition("?")[0].rstrip("/").endswith("/sse")) else "http"
    args, url = _hide_keys([_as_text(value) for value in _part(entry, "args", list)], url, env)
    config = {
        "name": re.sub(r"[^\w .\-]+", "-", name).strip("- ")[:40] or "server",
        "transport": transport,
        "command": _keep_open(str(entry.get("command") or ""), env),
        "args": [_keep_open(value, env) for value in args],
        "cwd": _keep_open(str(entry.get("cwd") or ""), env),
        "env": env,
        "url": _keep_open(url, env),
        "headers": headers,
        "oauth": _oauth_client(entry.get("oauth") or entry.get("auth")),
        "enabled": bool(entry.get("enabled", not entry.get("disabled", False))),
        "policies": _part(entry, "policies", dict),
    }
    seconds = entry.get("timeout")
    if isinstance(seconds, int | float) and seconds > 0:
        seconds = seconds / 1000 if seconds > MAX_TIMEOUT else seconds  # Manche Programme rechnen in Millisekunden.
        config["timeout"] = round(min(max(seconds, 5), MAX_TIMEOUT))
    return read_config(config)


def _part(entry: dict[str, Any], key: str, kind: type) -> Any:
    value = entry.get(key) or kind()
    if not isinstance(value, kind):
        raise ValueError(f"„{key}“ muss {'eine Liste' if kind is list else 'ein Objekt'} sein.")
    return value


def _as_text(value: Any) -> str:
    return value if isinstance(value, str) else "" if value is None else json.dumps(value)


def _known_value(found: re.Match[str]) -> str | None:
    """Wert eines Platzhalters aus der Umgebung oder der Vorgabe. None heisst: Den kennt nur der Nutzer."""
    return None if found["kind"] == "input" else os.environ.get(found["name"]) or found["default"]


def _secrets(entries: dict[str, Any], env: dict[str, str]) -> dict[str, str]:
    """Geheime Werte einlesen. Bekannte Platzhalter werden gleich ersetzt, denn das Ergebnis kommt in den Vault."""
    result: dict[str, str] = {}
    for name, value in entries.items():
        text = "" if value == IN_VAULT else _as_text(value)
        known = [_known_value(found) for found in _PLACEHOLDER.finditer(text)]
        if None not in known:
            result[name] = _PLACEHOLDER.sub(lambda found: _known_value(found) or "", text)
            if known and not result[name]:
                del result[name]  # ${NAME:-} heisst: Der Wert darf fehlen.
        elif _PLACEHOLDER.fullmatch(text):
            result[name] = ""
        else:
            result[name] = _keep_open(text, env)
    return result


def _keep_open(text: str, env: dict[str, str]) -> str:
    """Platzhalter stehen lassen und ihren Wert als Geheimnis zu `env` legen. Eingesetzt wird er erst beim Start."""

    def note(found: re.Match[str]) -> str:
        value = _known_value(found)
        if value == "":
            return ""
        env.setdefault(found["name"], value or "")
        return f"${{{found['name']}}}"

    return _PLACEHOLDER.sub(note, text)


def _hide_keys(args: list[str], url: str, env: dict[str, str]) -> tuple[list[str], str]:
    """Schluessel, die offen in Adresse oder Startbefehl stehen, durch Platzhalter ersetzen. Ihr Wert kommt als Geheimnis zu `env`."""

    def store(name: str, value: str) -> str:
        if "${" in value or value.isdigit():
            return value
        base = re.sub(r"\W+", "_", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)).strip("_").upper()
        names = itertools.chain([base], (f"{base}_{number}" for number in itertools.count(2)))
        free = next(name for name in names if env.get(name, value) == value)
        env[free] = value
        return f"${{{free}}}"

    def hide(found: re.Match[str]) -> str:
        return found["before"] + store(found["name"], found["value"])

    def hide_in_address(text: str) -> str:
        return _SECRET_PARAMETER.sub(hide, _SECRET_LOGIN.sub(lambda found: found["before"] + store("password", found["value"]), text))

    hidden: list[str] = []
    for value in args:
        flag = _SECRET_FLAG.fullmatch(hidden[-1]) if hidden else None
        if flag and value and not value.startswith("-"):
            hidden.append(store(flag["name"], value))
            continue
        for pattern in (_SECRET_OPTION, _SECRET_HEADER):
            if found := pattern.fullmatch(value):
                hidden.append(hide(found))
                break
        else:
            hidden.append(hide_in_address(value))
    return hidden, hide_in_address(url)


def _oauth_client(data: Any) -> dict[str, Any] | None:
    """Angaben zu einem festen OAuth-Client. Andere Programme schreiben clientId oder CLIENT_ID."""
    if not isinstance(data, dict):
        return None
    given = {re.sub(r"[^a-z]", "", key.lower()): value for key, value in data.items() if value}
    if "clientid" not in given:
        return None
    if "issuer" not in given:
        raise ValueError("Für den OAuth-Client fehlt „issuer“, die Adresse des Anmeldeservers.")
    if "callbackport" in given:
        given.setdefault("redirecturi", f"http://localhost:{given['callbackport']}/callback")
    client = {name: given[key] for name in OAuthClient.model_fields if (key := name.replace("_", "")) in given}
    secrets = _secrets({name: client.pop(name, "") for name in ("client_id", "client_secret")}, {})
    return {"client_id": ""} | client | secrets


# --- Werkzeugbeschreibungen fuer das Modell ---------------------------------


def _shorten(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _listed(names: list[str]) -> str:
    return ", ".join(f"„{name}“" for name in names)


def _readable(title: str) -> str:
    """Aus Bezeichnern wie read_wiki_page, resolve-library-id oder listAllFiles Worte machen."""
    if " " not in title:
        if re.fullmatch(r"[a-z0-9]+([A-Z][a-z0-9]*)+", title):
            title = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", title).lower()
        elif "_" in title and title.isupper():
            title = title.lower()
        title = re.sub(r"[./]+|-(?=[a-z0-9])", " ", title)
    title = " ".join(title.replace("_", " ").split())
    return title[:1].upper() + title[1:]


def _resolve(root: Any, reference: str) -> Any:
    """Ziel eines Verweises wie „#/$defs/Datum“ oder „#/properties/start“."""
    if not reference.startswith("#"):
        return None
    target = root
    for part in reference[1:].split("/")[1:]:
        part = unquote(part).replace("~1", "/").replace("~0", "~")
        if isinstance(target, list) and part.isdigit() and int(part) < len(target):
            target = target[int(part)]
        elif isinstance(target, dict):
            target = target.get(part)
        else:
            return None
    return target


def compact_schema(schema: Any, root: dict[str, Any] | None = None, depth: int = 0) -> Any:
    """Schema auf das Noetige kuerzen. Jedes Zeichen kostet beim Einlesen des Prompts Zeit."""
    if not isinstance(schema, dict):
        return schema
    if root is None:
        root = schema
    if depth > 6:  # Tiefer beschreiben wir nichts mehr, die Art der Angabe muss aber stimmen.
        return {"type": schema["type"]} if "type" in schema else {}
    reference = schema.get("$ref")
    if isinstance(reference, str):
        target = _resolve(root, reference)
        merged = {**(target if isinstance(target, dict) else {}), **{k: v for k, v in schema.items() if k != "$ref"}}
        return compact_schema(merged, root, depth + 1)
    result: dict[str, Any] = {}
    for key in ("type", "enum", "const", "minimum", "maximum", "format", "default"):
        if key in schema:
            result[key] = schema[key]
    if isinstance(schema.get("required"), list):
        result["required"] = schema["required"]
    if depth and isinstance(schema.get("description"), str):  # Ganz oben steht nur, was das Werkzeug schon selbst sagt.
        result["description"] = _shorten(schema["description"], MAX_PARAMETER_DESCRIPTION)
    if isinstance(schema.get("properties"), dict):
        result["properties"] = {
            name: compact_schema(value, root, depth + 1) for name, value in schema["properties"].items()
        }
    if schema.get("additionalProperties", False) is not False:
        result["additionalProperties"] = compact_schema(schema["additionalProperties"], root, depth + 1)
    if "items" in schema:
        result["items"] = compact_schema(schema["items"], root, depth + 1)
    for key in ("anyOf", "oneOf", "allOf"):
        if isinstance(schema.get(key), list):
            result[key] = [compact_schema(option, root, depth + 1) for option in schema[key]]
    if depth == 0:
        result.setdefault("type", "object")
        result.setdefault("properties", {})
    return result


def function_name(server: str, tool: str, taken: set[str]) -> str:
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", f"{server}__{tool}").strip("_")
    if len(name) > 64 or name in taken:
        digest = hashlib.sha256(f"{server}\0{tool}".encode()).hexdigest()[:6]
        name = f"{name[:57]}_{digest}"
    return name


def render_result(result: types.CallToolResult, limit: int) -> str:
    parts: list[str] = []
    for block in result.content:
        if isinstance(block, types.TextContent):
            parts.append(block.text)
        elif isinstance(block, types.EmbeddedResource):
            resource = block.resource
            parts.append(getattr(resource, "text", None) or f"[Datei {resource.uri}]")
        elif isinstance(block, types.ResourceLink):
            parts.append(f"[Verweis: {block.name} {block.uri}]")
        else:
            kind = {"image": "Bild", "audio": "Tonaufnahme"}.get(block.type, block.type)
            parts.append(f"[{kind}: {getattr(block, 'mime_type', 'unbekannt')}]")
    text = "\n".join(part for part in parts if part).strip()
    if not text and result.structured_content is not None:
        text = json.dumps(result.structured_content, ensure_ascii=False)
    if not text:
        text = "(Das Werkzeug hat nichts zurückgegeben.)"
    if len(text) > limit:
        text = f"{text[:limit]}\n[gekürzt, {len(text) - limit} weitere Zeichen]"
    return text


# --- Angaben pruefen --------------------------------------------------------


def validate(tool: ToolInfo, arguments: dict[str, Any]) -> str | None:
    """Angaben des Modells pruefen. Harmloses wird in `arguments` berichtigt, sonst kommt ein deutscher Hinweis zurueck."""
    try:
        fitted = _fit_object(arguments, tool.schema)
    except ValueError as problem:
        return str(problem)
    arguments.clear()
    arguments.update(fitted)
    return None


def _fit_object(values: dict[str, Any], schema: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    properties = schema.get("properties")
    if not properties:
        return dict(values)
    similar = {_loosely(name): name for name in properties}
    fitted: dict[str, Any] = {}
    problems: dict[str, str] = {}
    unknown: list[str] = []
    for given, value in values.items():
        name = given if given in properties else similar.get(_loosely(given))
        if name is None:
            if "additionalProperties" in schema:
                fitted[given] = value
            else:
                unknown.append(prefix + given)
            continue
        try:
            fitted[name] = _fit(value, properties[name], prefix + name)
        except ValueError as problem:
            if value is not None:  # null steht fuer „keine Angabe“.
                problems[name] = str(problem)
    missing = [prefix + name for name in schema.get("required", []) if name not in fitted and name not in problems]
    hints = [f"Es fehlt: {_listed(missing)}."] if missing else []
    if unknown:
        hints.append(f"Unbekannt: {_listed(unknown)}. Möglich sind: {_listed(list(properties))}.")
    hints += problems.values()
    if hints:
        raise ValueError(" ".join(hints))
    return fitted


def _loosely(name: str) -> str:
    return re.sub(r"[\W_]+", "", name).casefold()


def _fit(value: Any, schema: Any, label: str) -> Any:
    """Wert an das Schema anpassen, zum Beispiel "5" zu 5. Was sich nicht harmlos umwandeln laesst, ist ein ValueError."""
    if not isinstance(schema, dict):
        return value
    if choices := _choices(schema):
        return _pick(value, choices, label)
    kind = schema.get("type")
    options = [schema | {"type": one} for one in kind] if isinstance(kind, list) else schema.get("anyOf") or schema.get("oneOf")
    if options:
        return _fit_any(value, options, label)
    match kind:
        case "string":
            text = str(value) if isinstance(value, int | float) and not isinstance(value, bool) else value
            if not isinstance(text, str):
                raise ValueError(f"„{label}“ muss ein Text sein.")
            _check_limits(len(text), schema.get("minLength"), schema.get("maxLength"), label, " Zeichen")
            return text
        case "integer" | "number":
            number = _as_number(value)
            if number is None or (kind == "integer" and not isinstance(number, int)):
                raise ValueError(f"„{label}“ muss eine {'ganze ' if kind == 'integer' else ''}Zahl sein.")
            _check_limits(number, schema.get("minimum"), schema.get("maximum"), label)
            return number
        case "boolean":
            answer = {"true": True, "ja": True, "1": True, "false": False, "nein": False, "0": False}.get(
                str(value).strip().lower()
            )
            if answer is None:
                raise ValueError(f"„{label}“ muss wahr oder falsch sein.")
            return answer
        case "null":
            if value not in (None, "null"):
                raise ValueError(f"„{label}“ muss leer bleiben.")
            return None
        case "array":
            value = _from_json(value, "[")
            items = [_fit(item, schema.get("items"), label) for item in (value if isinstance(value, list) else [value])]
            _check_limits(len(items), schema.get("minItems"), schema.get("maxItems"), label, " Angaben")
            return items
        case "object":
            value = _from_json(value, "{")
            if not isinstance(value, dict):
                raise ValueError(f"„{label}“ muss ein Objekt sein.")
            return _fit_object(value, schema, f"{label}.")
    return value


def _fit_any(value: Any, options: list[Any], label: str) -> Any:
    """Unter mehreren erlaubten Typen den genau passenden waehlen, sonst den ersten, in den sich der Wert umwandeln laesst."""
    fitted: list[Any] = []
    problems: list[ValueError] = []
    for option in sorted(options, key=lambda option: isinstance(option, dict) and option.get("type") == "null"):
        try:
            result = _fit(value, option, label)
        except ValueError as problem:
            problems.append(problem)
            continue
        if result == value and type(result) is type(value):
            return value
        fitted.append(result)
    if not fitted:
        raise problems[0]
    return fitted[0]


def _choices(schema: dict[str, Any]) -> list[tuple[Any, str]]:
    """Feste Auswahl als Paare aus Wert und Beschriftung. Leer, wenn es keine gibt."""
    if isinstance(values := schema.get("enum"), list):
        names = schema.get("enumNames")
        names = names if isinstance(names, list) and len(names) == len(values) else values
        return [(value, str(name)) for value, name in zip(values, names, strict=True)]
    if "const" in schema:
        return [(schema["const"], str(schema.get("title") or schema["const"]))]
    options = schema.get("oneOf") or schema.get("anyOf") or []
    if all(isinstance(option, dict) and "const" in option for option in options):
        return [pair for option in options for pair in _choices(option)]
    return []


def _pick(value: Any, choices: list[tuple[Any, str]], label: str) -> Any:
    if value in [choice for choice, _ in choices]:
        return value
    word = str(value).strip().casefold()
    for choice, name in choices:
        if value is not None and word in (str(choice).casefold(), name.casefold()):
            return choice
    raise ValueError(f"„{label}“ muss einer dieser Werte sein: {_shorten(', '.join(str(choice) for choice, _ in choices), 300)}.")


def _as_number(value: Any) -> int | float | None:
    if isinstance(value, str):
        text = value.strip().replace(",", ".")
        if not re.fullmatch(r"[+-]?\d+(\.\d+)?", text):
            return None
        value = float(text) if "." in text else int(text)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return int(value) if isinstance(value, float) and value.is_integer() else value


def _from_json(value: Any, opening: str) -> Any:
    """Kleine Modelle schreiben Listen und Objekte manchmal als Text."""
    if isinstance(value, str) and value.lstrip().startswith(opening):
        with contextlib.suppress(ValueError):
            return json.loads(value)
    return value


def _check_limits(amount: float, low: Any, high: Any, label: str, unit: str = "") -> None:
    low, high = (limit if isinstance(limit, int | float) else None for limit in (low, high))
    limits = [f"{word} {limit}" for word, limit in (("mindestens", low), ("höchstens", high)) if limit is not None]
    if (low is not None and amount < low) or (high is not None and amount > high):
        raise ValueError(f"Bei „{label}“ sind {' und '.join(limits)}{unit} erlaubt.")


# --- Rueckfragen als Formular -----------------------------------------------


def form_fields(schema: dict[str, Any]) -> list[dict[str, Any]]:
    """Formular eines Servers (flaches JSON-Schema) in Eingabefelder uebersetzen."""
    fields = []
    for name, part in schema.get("properties", {}).items():
        real = [option for option in part.get("anyOf") or [] if option != {"type": "null"}]
        part = part | real[0] if len(real) == 1 else part  # „Text oder nichts“ ist einfach ein freiwilliger Text.
        kind = part.get("type")
        choices = _choices(part.get("items", {}) if kind == "array" else part)
        fields.append(
            {
                "name": name,
                "label": part.get("title") or _readable(name),
                "description": part.get("description") or "",
                "kind": "choice" if choices else kind if kind in ("number", "integer", "boolean") else "text",
                "format": part.get("format") or "",
                "options": [{"value": value, "label": label} for value, label in choices],
                "multiple": kind == "array",
                "required": name in schema.get("required", []),
                "default": part.get("default"),
            }
        )
    return fields


def form_answers(schema: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """Eingaben pruefen und in die verlangten Typen wandeln. Leere freiwillige Felder entfallen."""
    answers: dict[str, Any] = {}
    problems: list[str] = []
    for item in form_fields(schema):
        name, label, value = item["name"], item["label"], values.get(item["name"])
        value = value.strip() if isinstance(value, str) else value
        if value in (None, "", []):
            if item["required"] and item["kind"] == "boolean":
                answers[name] = False
            elif item["required"]:
                problems.append(f"Bitte fülle „{label}“ aus.")
            continue
        try:
            value = _fit(value, schema["properties"][name], label)
            answers[name] = _fit_format(value, item["format"], label) if isinstance(value, str) else value
        except ValueError as problem:
            problems.append(str(problem))
    if problems:
        raise ValueError(" ".join(problems))
    return answers


def _fit_format(text: str, wanted: str, label: str) -> str:
    match wanted:
        case "date":
            for pattern in ("%Y-%m-%d", "%d.%m.%Y"):
                with contextlib.suppress(ValueError):
                    return datetime.strptime(text, pattern).date().isoformat()
            raise ValueError(f"„{label}“ muss ein Datum sein, zum Beispiel 24.12.2026.")
        case "date-time":
            try:
                return datetime.fromisoformat(text).astimezone().isoformat()
            except ValueError:
                raise ValueError(f"„{label}“ muss Datum und Uhrzeit enthalten, zum Beispiel 2026-12-24 18:00.") from None
        case "email" if not re.fullmatch(r"[^@\s]+@[^@\s]+", text):
            raise ValueError(f"„{label}“ muss eine E-Mail-Adresse sein.")
        case "uri" if not re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", text):
            raise ValueError(f"„{label}“ muss eine vollständige Adresse sein, zum Beispiel https://example.org.")
    return text


# --- Lange Aufgaben (Erweiterung io.modelcontextprotocol/tasks) -------------


class _TaskCreated(types.Result):
    result_type: Literal["task"] = "task"
    task_id: str
    status_message: str | None = None
    poll_interval_ms: int | None = None


class _TaskState(types.Result):
    status: str
    status_message: str | None = None
    poll_interval_ms: int | None = None
    input_requests: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


class _TaskReference(types.RequestParams):
    task_id: str


class _TaskAnswers(_TaskReference):
    input_responses: dict[str, Any]


_GET = Method("tasks/get", _TaskReference, _TaskState, name_param="taskId")
_UPDATE = Method("tasks/update", _TaskAnswers, types.Result, name_param="taskId")
_CANCEL = Method("tasks/cancel", _TaskReference, types.Result, name_param="taskId")

# Nach diesen Fehlern lohnt es sich, noch einmal nach dem Stand zu fragen.
_TEMPORARY = (types.CONNECTION_CLOSED, types.REQUEST_TIMEOUT, types.INTERNAL_ERROR)

_report: ContextVar[Callable[[str], None]] = ContextVar("report")  # Fortschritt des laufenden Aufrufs


class _Tasks(ClientExtension):
    identifier = "io.modelcontextprotocol/tasks"

    def __init__(self, finish: Callable[[_TaskCreated, ClaimContext], Awaitable[types.CallToolResult]]) -> None:
        self._finish = finish

    def claims(self) -> list[ResultClaim[_TaskCreated]]:
        return [ResultClaim(result_type="task", model=_TaskCreated, resolve=self._finish)]


def _refusal(text: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(text=text)], is_error=True)


# --- Verbindung zu einem Server ---------------------------------------------


def _leaves(error: BaseException) -> list[BaseException]:
    if isinstance(error, BaseExceptionGroup):
        return [leaf for inner in error.exceptions for leaf in _leaves(inner)]
    if isinstance(error.__cause__, OAuthError | httpx2.HTTPError):
        return [error.__cause__]  # Das SDK verpackt Anmelde- und Netzwerkfehler.
    return [error]


def _needs_user(error: BaseException) -> bool:
    return isinstance(error, OAuthError) and not isinstance(error, OAuthUnavailableError)


def explain(error: BaseException, config: ServerConfig, status: int = 0) -> str:
    """Fehler in einen Satz uebersetzen, mit dem man etwas anfangen kann. `status` ist der letzte HTTP-Status."""
    match leaf := _leaves(error)[0]:
        case OAuthError():
            return _explain_sign_in(leaf)
        case NotADirectoryError():
            return f"Den Ordner „{config.cwd}“ gibt es nicht."
        case FileNotFoundError():
            return f"Den Befehl „{config.command}“ gibt es auf dem PC nicht."
        case TimeoutError() | RequestTimeoutError() | httpx2.TimeoutException():
            return "Der Server hat nicht rechtzeitig geantwortet."
        case httpx2.ConnectError():
            cause = leaf
            while cause and not isinstance(cause, ssl.SSLCertVerificationError):
                cause = cause.__cause__ or cause.__context__
            return "Der Server hat kein gültiges Zertifikat." if cause else "Der Server ist nicht erreichbar."
        case ConnectionClosedError() if config.transport == "stdio":
            return "Der Server hat sich beendet. Details stehen im Protokoll."
        case httpx2.SSEError():
            return _NOT_MCP
        case ConnectionClosedError() | httpx2.TransportError():
            return "Der Server hat die Verbindung getrennt."
        case InputRequiredRoundsExceededError():
            return "Der Server fragt immer wieder nach, ohne fertig zu werden."
        case ValidationError():
            return "Der Server hat eine unverständliche Antwort geschickt."
        case MCPError() if found := re.match(r"Redirect to ([^\s?]+)", leaf.message):
            return f"Der Server verweist auf eine andere Adresse: {found[1]}"
        case MCPError() if leaf.message == "Not Found" or leaf.message.startswith("Unexpected content type"):
            return _NOT_MCP
        case httpx2.HTTPStatusError():
            return _explain_status(leaf.response.status_code)
        case MCPError() if leaf.message == "Server returned an error response":
            return _explain_status(status)
    return _shorten(str(leaf) or type(leaf).__name__, 240)


def _explain_status(status: int) -> str:
    if status in (404, 405):
        return _NOT_MCP
    known = {401: "Der Server lehnt den Schlüssel ab", 403: "Der Server verweigert den Zugriff"}
    return f"{known.get(status, 'Der Server meldet einen Fehler')} (HTTP {status})."


def _explain_sign_in(error: OAuthError) -> str:
    if isinstance(error, OAuthUnavailableError):
        return "Der Anmeldeserver ist gerade nicht erreichbar."
    # Nennt ein Server keinen Anmeldeserver, raet das SDK dessen Adressen. Lehnt er sie ab, gibt es wohl keinen.
    needs_client = isinstance(error, PreRegistrationRequiredError)
    guessed = needs_client and error.response and error.context.server_url.startswith(error.issuer)
    if guessed or error.reason == "metadata_not_found":
        return "Dieser Server bietet keine Anmeldung im Browser an. Vermutlich braucht er einen Schlüssel als Header."
    if needs_client:
        address = OAuthClient.model_fields["redirect_uri"].default
        return f"Lege bei {error.issuer} einen OAuth-Client mit der Rückadresse {address} an und trage ihn hier ein."
    known = {
        "access_denied": "Die Anmeldung wurde abgelehnt.",
        "expired": "Die Anmeldung wurde nicht rechtzeitig abgeschlossen.",
        "insufficient_scope": "Der Server verlangt weitere Berechtigungen.",
        "port_unavailable": "Die Rückadresse der Anmeldung ist schon belegt. Bitte beende das andere Programm.",
        "issuer_not_listed": "Der eingetragene Anmeldeserver gehört nicht zu diesem Server.",
    }
    return known.get(error.reason) or f"Die Anmeldung ist fehlgeschlagen: {_shorten(error.description or str(error), 200)}"


async def _show(url: str) -> None:
    await asyncio.to_thread(webbrowser.open, url)


def _launch(command: str, args: list[str]) -> tuple[str, list[str]]:
    """Stapeldateien wie npx.cmd umgehen: Sie verstehen Zeichen wie & in den Argumenten als neuen Befehl."""
    found = Path(shutil.which(command) or command)
    kind, name = found.suffix.lower(), found.stem.lower()
    if name == "cmd" and len(args) > 1 and args[0].lower() == "/c" and shutil.which(args[1]):
        return _launch(args[1], args[2:])
    if kind not in (".cmd", ".bat") and name != "cmd":
        return command, args
    node, script = found.with_name("node.exe"), found.parent / "node_modules" / "npm" / "bin" / f"{name}-cli.js"
    if name in ("npx", "npm") and node.exists() and script.exists():
        return str(node), [str(script), *args]
    if any(re.search(r'[&|<>^"]', value) for value in args):
        raise ValueError(f"„{command}“ ist eine Stapeldatei und verträgt in den Argumenten keines der Zeichen & | < > ^ und Anführungszeichen.")
    return command, args


class _WatchedStream:
    """Lesestrom, der sein Ende meldet. Das SDK sagt sonst nicht Bescheid, wenn ein Serverprozess stirbt."""

    def __init__(self, stream: Any, lost: asyncio.Event) -> None:
        self._stream, self._lost = stream, lost

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)

    async def __aenter__(self) -> _WatchedStream:
        await self._stream.__aenter__()
        return self

    async def __aexit__(self, *error: Any) -> bool | None:
        return await self._stream.__aexit__(*error)

    def __aiter__(self) -> _WatchedStream:
        return self

    async def __anext__(self) -> Any:
        try:
            return await self._stream.__anext__()
        except StopAsyncIteration:
            self._lost.set()
            raise


@contextlib.asynccontextmanager
async def _watched(transport: Any, lost: asyncio.Event) -> AsyncIterator[tuple[Any, Any]]:
    async with transport as (read, write):
        yield _WatchedStream(read, lost), write


class Connection:
    def __init__(self, hub: McpHub, config: ServerConfig) -> None:
        self.hub = hub
        self.config = config
        self.state: State = "off"
        self.error = ""
        self.tools: list[ToolInfo] = []
        self._client: Client | None = None
        self._task: asyncio.Task[None] | None = None
        self._calls: set[asyncio.Task[ToolResult]] = set()
        self._questions: set[asyncio.Task[types.ElicitResult]] = set()
        self._lost = asyncio.Event()
        self._outdated = asyncio.Event()  # Die Werkzeugliste hat sich geaendert.
        self._resuming = False  # Nur kurz unterbrochen, gleich kommt der erste neue Versuch.
        self._rejected = ""
        self._challenge: Challenge | None = None
        self._status = 0

    @property
    def log_file(self) -> Path:
        return LOGS / f"mcp-{re.sub(r'[^A-Za-z0-9_-]+', '_', self.config.name)}.log"

    @property
    def available(self) -> bool:
        """Kennt das Sprachmodell seine Werkzeuge? Auch bei einer kurzen Unterbrechung. Fehlten sie so lange, muesste Muse danach alles neu lesen."""
        return bool(self.tools) and (self.state == "ready" or self._resuming)

    @property
    def active(self) -> list[ToolInfo]:
        """Werkzeuge, die das Sprachmodell gerade benutzen darf."""
        return [tool for tool in self.tools if self.policy(tool) != "off"] if self.available else []

    @property
    def lacks_permission(self) -> bool:
        """Der letzte Aufruf scheiterte an einer Berechtigung, die erst eine neue Anmeldung bringt."""
        return self._challenge is not None and self._challenge.insufficient_scope

    def start(self, *, sign_in: bool = False) -> None:
        if self._task and not self._task.done():
            return
        try:
            config = self.config.filled()
        except ValueError as problem:
            self._set("error", str(problem))
            return
        self._set("connecting")
        self._task = asyncio.create_task(self._run(config, sign_in), name=f"mcp:{config.name}")

    async def stop(self) -> None:
        for call in self._calls:
            call.cancel()
        if self._calls:
            await asyncio.wait(self._calls, timeout=STOP_SECONDS)
        task, self._task = self._task, None
        if task:
            self._lost.set()
            task.cancel()
            await asyncio.wait({task})
        self._set("off")

    def _stopping(self) -> bool:
        """Ein Abbruch genuegt nicht als Zeichen, denn anyio verschluckt ihn manchmal, waehrend die Verbindung schliesst."""
        task = asyncio.current_task()
        return self._task is not task or task.cancelling() > 0

    def _set(self, state: State, error: str = "", *, resuming: bool = False) -> None:
        self.state, self.error, self._resuming = state, error, resuming
        if state != "ready":
            self._client = None
        if state in ("off", "signin", "error"):
            self.tools = []
        self.hub.changed()

    async def _run(self, config: ServerConfig, sign_in: bool) -> None:
        clock = asyncio.get_running_loop().time
        attempt, first = 0, True

        def stable() -> bool:
            return clock() - ready_since > STABLE_SECONDS

        while True:
            self._lost, self._outdated, self._rejected, self._status = asyncio.Event(), asyncio.Event(), "", 0
            ready_since = math.inf
            try:
                async with asyncio.timeout(SIGNIN_SECONDS if sign_in else CONNECT_SECONDS) as limit:
                    async with self._open(config, sign_in, first) as client:
                        await self._load_tools(client)
                        limit.reschedule(None)
                        ready_since = clock()
                        self._client = client
                        self._set("ready")
                        await self._stay(client)
                        if self._rejected:
                            self._set("signin", self._rejected)
                            return
                        self._set("connecting", resuming=stable())
            except BaseException as error:  # noqa: BLE001 - auch ExceptionGroups aus dem SDK
                if self._stopping():
                    raise asyncio.CancelledError from error
                leaves = _leaves(error)
                if refused := next((leaf for leaf in leaves if _needs_user(leaf)), None):
                    self._set("signin", self._reject(refused, sign_in))
                    return
                reason = explain(error, config, self._status)
                self._set(*(("connecting", "") if stable() else ("error", reason)), resuming=stable())
                log.warning("MCP-Server %s: %s (%s)", config.name, reason, type(leaves[0]).__name__)
                if isinstance(leaves[0], FileNotFoundError | NotADirectoryError):
                    return
            if self._stopping():
                return
            if stable():
                attempt = 0
            else:
                await asyncio.sleep(RETRY_SECONDS[min(attempt, len(RETRY_SECONDS) - 1)])
                attempt += 1
            first = sign_in = False
            self._set("connecting", resuming=stable())

    def _reject(self, error: OAuthError, tried: bool = False) -> str:
        """Merkt sich, welche Anmeldung der Server verlangt, und liefert den Satz fuer die Oberflaeche."""
        self._challenge = getattr(error, "challenge", None) or self._challenge
        return explain(error, self.config) if tried or error.reason == "insufficient_scope" else SIGN_IN_NEEDED

    @contextlib.asynccontextmanager
    async def _open(self, config: ServerConfig, sign_in: bool, first: bool) -> AsyncIterator[Client]:
        options: dict[str, Any] = {
            "client_info": types.Implementation(name="lokaler-sprachagent", version=__version__),
            "message_handler": self._on_message,
            "elicitation_callback": self._on_question,
            "extensions": [_Tasks(self._finish_task)],
            "validate_tool_results": False,
        }
        if config.transport == "stdio":
            command, args = _launch(config.command, config.args)
            with self.log_file.open("w" if first else "a", encoding="utf-8", errors="replace") as errors:
                parameters = StdioServerParameters(
                    command=command, args=args, env=config.env or None, cwd=config.cwd or None
                )
                async with Client(_watched(stdio_client(parameters, errlog=errors), self._lost), **options) as client:
                    yield client
            return
        has_token = any(name.lower() == "authorization" for name in config.headers)
        auth = None if has_token else self.hub.user_auth(config)
        if auth and sign_in:
            await self._sign_in(auth)
        elif auth and config.oauth and await auth.get_tokens() is None:
            raise AuthorizationRequiredError  # Google listet Werkzeuge auch ohne Anmeldung auf, aber kein Aufruf ginge.
        silence = max(300.0, float(config.timeout))
        if config.transport == "sse":
            transport = sse_client(config.url, headers=config.headers, sse_read_timeout=silence, auth=auth)
            async with Client(_watched(transport, self._lost), **options) as client:
                yield client
            return
        async with httpx2.AsyncClient(
            headers=config.headers,
            auth=auth,
            timeout=httpx2.Timeout(30.0, read=silence),
            event_hooks={"response": [self._on_response]},
        ) as http:
            transport = streamable_http_client(config.url, http_client=http, keep_open_on_network_error=True)
            async with Client(transport, **options) as client:
                try:
                    yield client
                finally:
                    http.timeout = STOP_SECONDS  # Fuer das Abmelden beim Server.

    async def _sign_in(self, auth: UserAuth) -> None:
        """Anmeldung im Browser. Eine zuvor abgelehnte Anfrage verraet, was der Server verlangt."""
        challenge, self._challenge = self._challenge, None
        try:
            await authorize_in_browser(auth, challenge, open_url=_show)
        except OAuthError as error:
            if error.reason != "resource_mismatch" or challenge is None:
                raise
            # Google verweist bei jedem Werkzeug auf andere Angaben. Richtig sind die fuer den ganzen Server.
            params = {name: value for name, value in challenge.params.items() if name != "resource_metadata"}
            await authorize_in_browser(auth, Challenge(server_url=challenge.server_url, params=params), open_url=_show)

    async def _on_response(self, response: httpx2.Response) -> None:
        self._status = response.status_code

    # Werkzeugliste

    async def _load_tools(self, client: Client) -> None:
        found: list[types.Tool] = []
        cursor: str | None = None
        while True:
            page = await client.list_tools(cursor=cursor, cache_mode="refresh")
            found.extend(page.tools)
            cursor = page.next_cursor
            if not cursor:
                break
        others = (connection for connection in self.hub.connections.values() if connection is not self)
        taken = {tool.function for connection in others for tool in connection.tools}
        tools: list[ToolInfo] = []
        for tool in found:
            notes = tool.annotations
            name = function_name(self.config.name, tool.name, taken)
            taken.add(name)
            title = _readable(tool.title or (notes.title if notes else None) or tool.name)
            tools.append(
                ToolInfo(
                    server=self.config.name,
                    name=tool.name,
                    function=name,
                    title=title,
                    description=_shorten(tool.description or title, MAX_DESCRIPTION),
                    schema=compact_schema(tool.input_schema),
                    read_only=bool(notes and notes.read_only_hint),
                    destructive=bool(notes and notes.destructive_hint and not notes.read_only_hint),
                )
            )
        self.tools = tools

    async def _stay(self, client: Client) -> None:
        """Verbindung offen halten, bis sie abreisst, und dabei die Werkzeugliste aktuell halten."""
        async with asyncio.TaskGroup() as group:
            helpers = [group.create_task(self._keep_current()), group.create_task(self._subscribe(client))]
            await self._lost.wait()
            for helper in helpers:
                helper.cancel()

    async def _keep_current(self) -> None:
        while True:
            await self._outdated.wait()
            self._outdated.clear()
            await self.refresh()
            await asyncio.sleep(1)  # Falls ein Server nach jeder Abfrage wieder eine Aenderung meldet.

    async def _subscribe(self, client: Client) -> None:
        """Neuere Server melden Aenderungen nur, solange ein Abo offen ist. Die Meldung selbst kommt bei _on_message an."""
        tools = client.server_capabilities.tools
        missed = False
        while tools and tools.list_changed:
            try:
                async with client.listen(tools_list_changed=True) as changes:
                    if missed:
                        self._outdated.set()
                    async for _ in changes:
                        pass
            except (ConnectionClosedError, SubscriptionLost, OAuthUnavailableError):
                pass
            except Exception as error:  # noqa: BLE001 - ohne Abo gilt einfach die Liste vom Anfang weiter
                self._on_failure(error)
                return
            missed = True
            await asyncio.sleep(SUBSCRIBE_AGAIN_SECONDS)

    async def _on_message(self, message: Any) -> None:
        if isinstance(message, types.ToolListChangedNotification):
            self._outdated.set()

    async def refresh(self) -> None:
        if self._client is None:
            return
        before = self.tools
        try:
            await self._load_tools(self._client)
        except Exception as error:  # noqa: BLE001 - die alte Liste gilt dann weiter
            log.warning("MCP-Server %s, Werkzeugliste: %s", self.config.name, self._on_failure(error))
        if self.tools != before:
            self.hub.changed()

    def policy(self, tool: ToolInfo) -> Policy:
        # Hinweise des Servers sind nur Hinweise. Ohne „nur lesend“ wird vor dem ersten Aufruf gefragt.
        return self.config.policies.get(tool.name) or ("auto" if tool.read_only else "ask")

    # Aufrufe

    async def call(
        self, tool: ToolInfo, arguments: dict[str, Any], on_progress: Callable[[str], None] | None = None
    ) -> ToolResult:
        """Werkzeug ausfuehren. Wird der wartende Task abgebrochen, erfaehrt das auch der Server."""
        if self._client is None:
            return ToolResult(f"Der Server „{self.config.name}“ ist gerade nicht verbunden.", True)
        call = asyncio.create_task(self._perform(self._client, tool, arguments, on_progress))
        self._calls.add(call)
        call.add_done_callback(self._on_call_ended)
        try:
            await asyncio.wait({call}, timeout=self.config.timeout)
            if not call.done():
                return ToolResult(f"Zeitüberschreitung nach {self.config.timeout} Sekunden.", True)
        finally:
            call.cancel()
        if call.cancelled():
            return ToolResult(f"Der Server „{self.config.name}“ wurde währenddessen getrennt.", True)
        return call.result()

    def _on_call_ended(self, call: asyncio.Task[ToolResult]) -> None:
        self._calls.discard(call)
        if not self._calls:  # Aeltere Server ziehen ihre Rueckfrage nicht zurueck, wenn der Aufruf abgebrochen wurde.
            for question in self._questions:
                question.cancel()

    async def _perform(
        self, client: Client, tool: ToolInfo, arguments: dict[str, Any], on_progress: Callable[[str], None] | None
    ) -> ToolResult:
        report = on_progress or (lambda _: None)
        _report.set(report)

        async def progress(done: float, total: float | None, message: str | None) -> None:
            report(message or (f"{done:g} von {total:g}" if total else f"{done:g}"))

        try:
            try:
                result = await client.call_tool(tool.name, arguments, progress_callback=progress)
            except SessionNotFoundError:
                # Der Server hat die Sitzung nach langer Ruhe vergessen. Ausgefuehrt hat er deshalb noch nichts.
                if self._client is client:
                    self._lost.set()
                    self._client = None
                client = await self._reconnected(CONNECT_SECONDS)
                result = await client.call_tool(tool.name, arguments, progress_callback=progress)
            except MCPError as error:
                if error.code != types.URL_ELICITATION_REQUIRED:
                    raise
                return await self._send_to_browser(error)
            return ToolResult(render_result(result, self.hub.result_limit), bool(result.is_error))
        except Exception as error:  # noqa: BLE001 - ein Aufruf soll das Gespraech nie beenden
            return ToolResult(self._on_failure(error), True)

    async def _reconnected(self, seconds: float) -> Client:
        async with asyncio.timeout(seconds):
            while self._client is None:
                if self.state == "signin":
                    raise AuthorizationRequiredError
                await asyncio.sleep(0.1)
        return self._client

    def _on_failure(self, error: Exception) -> str:
        """Folgen eines Fehlers fuer die Verbindung ziehen und ihn in einem Satz erklaeren."""
        leaf = _leaves(error)[0]
        if _needs_user(leaf):
            reason = self._reject(leaf)
            if leaf.reason == "insufficient_scope":  # Die anderen Werkzeuge gehen weiterhin.
                return (
                    "Dafür fehlt eine Berechtigung. In der Web-Oberfläche lässt sie sich unter „MCP-Server“ mit „Neu verbinden“ erteilen."
                )
            self._rejected = reason
            self._lost.set()
        if self._rejected:  # Vielleicht wurde auch ein anderer Aufruf zuerst abgelehnt.
            return f"Der Server „{self.config.name}“ verlangt eine Anmeldung. Sie ist in der Web-Oberfläche unter „MCP-Server“ möglich."
        if self._lost.is_set() or isinstance(leaf, ConnectionClosedError | SessionNotFoundError | httpx2.TransportError):
            self._lost.set()
            return (
                "Die Verbindung zum Server ist abgebrochen und wird neu aufgebaut. "
                "Ob der Auftrag noch ausgeführt wurde, ist unklar."
            )
        return f"Der Aufruf ist fehlgeschlagen: {explain(error, self.config, self._status)}"

    # Rueckfragen des Servers

    async def _on_question(self, _context: Any, params: types.ElicitRequestParams) -> types.ElicitResult:
        question = asyncio.create_task(self._ask(params))
        self._questions.add(question)
        try:
            await asyncio.wait({question})
        finally:
            question.cancel()
            self._questions.discard(question)
        return types.ElicitResult(action="cancel") if question.cancelled() else question.result()

    async def _ask(self, params: types.ElicitRequestParams) -> types.ElicitResult:
        """Frage an die App weitergeben. Unpassende Antworten werden mit einem Hinweis noch einmal erfragt."""
        ask = self.hub.on_question
        declined = types.ElicitResult(action="decline")
        url, schema = (params.url, {}) if params.mode == "url" else ("", params.requested_schema)
        if ask is None or (params.mode == "url" and not _is_web_address(url)):
            return declined
        try:
            question = Question("", self.config.name, params.message, form_fields(schema), url)
            async with self.hub.asking:
                for _ in range(QUESTION_TRIES):
                    question.id = f"f{next(self.hub.numbers)}"
                    answers = await ask(question)
                    if answers is None:
                        return declined
                    if url:
                        return types.ElicitResult(action="accept")
                    try:
                        return types.ElicitResult(action="accept", content=form_answers(schema, answers))
                    except ValueError as problem:
                        fields = [item | {"default": answers.get(item["name"], item["default"])} for item in question.fields]
                        question = replace(question, message=f"{params.message}\n\n{problem}", fields=fields)
        except Exception:
            log.exception("Rückfrage von %s fehlgeschlagen", self.config.name)
        return declined

    async def _send_to_browser(self, error: MCPError) -> ToolResult:
        """Aeltere Server brechen den Aufruf ab, bis der Nutzer etwas im Browser erledigt hat."""
        for page in UrlElicitationRequiredError.from_error(error.error).elicitations:
            if (await self._on_question(None, page)).action != "accept":
                return ToolResult("Dafür ist ein Schritt im Browser nötig. Der Nutzer hat ihn abgelehnt.", True)
        return ToolResult("Der Nutzer muss erst etwas im Browser erledigen. Wiederhole den Aufruf, wenn er fertig ist.", True)

    # Lange Aufgaben

    async def _finish_task(self, created: _TaskCreated, _context: ClaimContext) -> types.CallToolResult:
        """Aufgabe verfolgen, bis sie fertig ist. Kurze Ausfaelle von Netz oder Server werden dabei ausgesessen."""
        reference = _TaskReference(task_id=created.task_id)
        state = _TaskState(status="working", status_message=created.status_message, poll_interval_ms=created.poll_interval_ms)
        said: str | None = None
        answered: set[str] = set()
        try:
            while True:
                if state.status_message and state.status_message != said:
                    said = state.status_message
                    _report.get()(said)
                match state.status:
                    case "completed":
                        return types.CallToolResult.model_validate(state.result)
                    case "failed":
                        reason = (state.error or {}).get("message") or said or "ohne Angabe von Gründen"
                        return _refusal(f"Die Aufgabe ist fehlgeschlagen: {reason}")
                    case "cancelled":
                        return _refusal("Der Server hat die Aufgabe abgebrochen.")
                requests = {key: value for key, value in (state.input_requests or {}).items() if key not in answered}
                if requests:
                    answered |= requests.keys()
                    responses = {key: await self._answer(request) for key, request in requests.items()}
                    await self._ask_about_task(_UPDATE, _TaskAnswers(task_id=created.task_id, input_responses=responses))
                await asyncio.sleep(max(state.poll_interval_ms or 1000, 200) / 1000)
                state = await self._ask_about_task(_GET, reference)
        except BaseException as error:  # auch bei Abbruch und Zeitueberschreitung
            if isinstance(error, MCPError) and error.code == types.INVALID_PARAMS:
                return _refusal("Der Server kennt diese Aufgabe nicht mehr.")
            if self._client:
                with contextlib.suppress(Exception):
                    await self._client.request(_CANCEL, reference, read_timeout_seconds=STOP_SECONDS)
            raise

    async def _ask_about_task(self, method: Method[Any, Any], params: _TaskReference) -> Any:
        clock = asyncio.get_running_loop().time
        give_up = clock() + OUTAGE_SECONDS
        while True:
            client = await self._reconnected(give_up - clock())
            try:
                return await client.request(method, params, read_timeout_seconds=30)
            except (MCPError, OAuthUnavailableError) as error:
                lasting = isinstance(error, MCPError) and error.code not in _TEMPORARY
                if lasting or clock() > give_up:
                    raise
            await asyncio.sleep(1)

    async def _answer(self, request: dict[str, Any]) -> dict[str, Any]:
        result = await self._on_question(None, types.ElicitRequest.model_validate(request).params)
        return result.model_dump(by_alias=True, mode="json", exclude_none=True)


# --- Alle Server zusammen ---------------------------------------------------


class McpHub:
    validate = staticmethod(validate)

    def __init__(
        self,
        vault: Vault,
        on_change: Callable[[], None] | None = None,
        file: Path = CONFIG / "mcp.json",
        on_question: Callable[[Question], Awaitable[dict[str, Any] | None]] | None = None,
    ) -> None:
        self._vault = vault
        self._file = file
        self._on_change = on_change
        self.on_question = on_question  # Liefert die Antworten oder None, wenn der Nutzer ablehnt.
        self.asking = asyncio.Lock()  # Es ist immer nur eine Rueckfrage offen.
        self.numbers = itertools.count(1)
        self.result_limit = 6000
        self.connections: dict[str, Connection] = {}
        self.feeds: Feeds | None = None  # Diese beiden sind eingebaut und keine Server, deshalb stehen sie nicht bei den Verbindungen.
        self.browser: Browser | None = None
        self._changing = asyncio.Lock()  # Doppelklicks in der Oberflaeche sollen sich nicht in die Quere kommen.
        self._unreadable: dict[str, Any] = {}
        self._store = FileOAuthStore(file.parent / "oauth", encryption_key=vault.get_or_create_key("mcp/oauth-store"))
        self._load()

    def changed(self) -> None:
        if self._on_change:
            self._on_change()

    @property
    def folder(self) -> Path:
        return self._file.parent

    # Speichern und laden

    def _load(self) -> None:
        if not self._file.exists():
            return
        try:
            servers = json.loads(self._file.read_text(encoding="utf-8-sig")).get("mcpServers", {}).items()
        except (ValueError, AttributeError):
            damaged = self._file.with_name(f"{self._file.name}.defekt")
            os.replace(self._file, damaged)
            log.error("%s ist kein gültiges JSON und heißt jetzt %s.", self._file, damaged.name)
            return
        for name, entry in servers:
            try:
                config = _from_entry(name, entry)
            except (ValueError, AttributeError) as error:
                log.error("MCP-Server %s wird ignoriert: %s", name, error)
                self._unreadable[name] = entry  # Bleibt in der Datei stehen, damit man es berichtigen kann.
                continue
            for kind in ("env", "headers"):
                values = getattr(config, kind)
                for key, value in values.items():
                    values[key] = value or self._vault.get(f"mcp/{config.name}/{kind}/{key}") or ""
            if config.oauth and not config.oauth.client_secret:
                config.oauth.client_secret = self._vault.get(f"mcp/{config.name}/oauth") or ""
            self.connections[config.name] = Connection(self, config)
        self._save()  # Von Hand eingetragene Klartext-Werte wandern dabei in den Vault.

    def _save(self) -> None:
        servers = dict(self._unreadable)
        for name, connection in self.connections.items():
            config = connection.config
            entry: dict[str, Any]
            if config.transport == "stdio":
                entry = {"command": config.command, "args": config.args}
                if config.cwd:
                    entry["cwd"] = config.cwd
            else:
                entry = {"type": config.transport, "url": config.url}
            for kind in ("env", "headers"):
                values = getattr(config, kind)
                for key, value in values.items():
                    self._keep_secret(f"mcp/{name}/{kind}/{key}", value)
                if values:
                    entry[kind] = dict.fromkeys(values, IN_VAULT)
            if config.oauth:
                self._keep_secret(f"mcp/{name}/oauth", config.oauth.client_secret)
                entry["oauth"] = config.oauth.model_dump() | {"client_secret": IN_VAULT if config.oauth.client_secret else ""}
            entry |= {"enabled": config.enabled, "timeout": config.timeout}
            if config.policies:
                entry["policies"] = config.policies
            servers[name] = entry
        write_atomic(self._file, json.dumps({"mcpServers": servers}, indent=2, ensure_ascii=False))

    def _keep_secret(self, key: str, value: str) -> None:
        if value and self._vault.get(key) != value:
            self._vault.set(key, value)

    # Anmeldung

    def user_auth(self, config: ServerConfig) -> UserAuth:
        """Haengt gespeicherte Zugangstoken an. Fehlen sie, scheitert die Anfrage, statt ein Browserfenster zu oeffnen."""
        extra: dict[str, Any] = {}
        if oauth := config.oauth:
            extra = {
                "client": RegisteredClient(
                    issuer=oauth.issuer, client_id=oauth.client_id, client_secret=oauth.client_secret or None
                ),
                "redirect_uri": oauth.redirect_uri,
                "allow_fixed_redirect_uri": "{issuer_hash}" not in oauth.redirect_uri,
                "scopes": oauth.scopes or None,
                # Nur so gibt Google bei jeder Anmeldung ein Token heraus, das laenger als eine Stunde gilt.
                "authorization_params": {"access_type": "offline", "prompt": "consent"} if "google" in oauth.issuer else {},
            }
        settings = ServerSettings(allow_insecure_http=config.url.startswith("http://"), **extra)
        app = OAuthApp("Lokaler Sprachagent", store=self._store, server_settings={config.url: settings})
        return app.auth(config.url, user_id="local")

    async def _forget_sign_in(self, config: ServerConfig) -> None:
        """Zugangstoken loeschen, sobald kein Server mehr diese Adresse benutzt."""
        if config.transport == "stdio" or config.url in [entry.config.url for entry in self.connections.values()]:
            return
        # Lokal ist das Token sofort weg. Nur der Widerruf beim Anbieter braucht das Netz.
        with contextlib.suppress(ValueError, OAuthError, TimeoutError):
            async with asyncio.timeout(STOP_SECONDS):
                await self.user_auth(config.filled()).delete_tokens()

    # Verwaltung ueber die Web-UI

    def start_all(self) -> None:
        for connection in self.connections.values():
            if connection.config.enabled:
                connection.start()

    async def stop_all(self) -> None:
        await asyncio.gather(*(connection.stop() for connection in self.connections.values()))

    async def save_server(self, config: ServerConfig, previous: str | None = None) -> None:
        """Server anlegen oder aendern. Leere Geheimnisse behalten ihren alten Wert."""
        async with self._changing:
            old = self.connections.get(previous) if previous else None
            config.args, config.url = _hide_keys(config.args, config.url, config.env)
            if config.name in self.connections and self.connections[config.name] is not old:
                raise ValueError(f"Es gibt schon einen Server mit dem Namen „{config.name}“.")
            if old:
                for kind in ("env", "headers"):
                    known = getattr(old.config, kind)
                    values = getattr(config, kind)
                    for key in values:
                        values[key] = values[key] or known.get(key, "")
                # Werte von Platzhaltern in Adresse oder Argumenten gelten auch dann weiter, wenn sie nicht genannt wurden.
                config.env |= {key: old.config.env[key] for key in config.missing if old.config.env.get(key)}
                if config.oauth and old.config.oauth and not config.oauth.client_secret:
                    config.oauth.client_secret = old.config.oauth.client_secret
                config.policies = config.policies or old.config.policies
                await old.stop()
                self._vault.delete_prefix(f"mcp/{old.config.name}/")
            connection = Connection(self, config)
            if old and old.config.name != config.name:
                self.connections = {
                    (config.name if name == old.config.name else name): (connection if name == old.config.name else entry)
                    for name, entry in self.connections.items()
                }
            else:
                self.connections[config.name] = connection
            self._unreadable.pop(config.name, None)
            self._save()
            if config.enabled:
                connection.start()
            self.changed()
            if old:
                await self._forget_sign_in(old.config)

    async def remove_server(self, name: str) -> None:
        async with self._changing:
            connection = self.connections.pop(name)
            await connection.stop()
            self._vault.delete_prefix(f"mcp/{name}/")
            self._save()
            self.changed()
            await self._forget_sign_in(connection.config)

    async def set_enabled(self, name: str, enabled: bool) -> None:
        async with self._changing:
            connection = self.connections[name]
            connection.config.enabled = enabled
            self._save()
            await connection.stop()
            if enabled:
                connection.start()

    async def reconnect(self, name: str, *, sign_in: bool = False) -> None:
        async with self._changing:
            connection = self.connections[name]
            await connection.stop()
            connection.start(sign_in=sign_in or connection.lacks_permission)

    def set_policy(self, name: str, tool: str | None, policy: Policy) -> None:
        connection = self.connections[name]
        names = [tool] if tool else [item.name for item in connection.tools]
        for item in names:
            connection.config.policies[item] = policy
        self._save()
        self.changed()

    # Sicht des Sprachmodells

    @property
    def built_in(self) -> list[Feeds | Browser]:
        """Novas eigene Dienste. Was sie duerfen, entscheiden sie selbst, und was sie liefern, ist fremder Text."""
        return [service for service in (self.feeds, self.browser) if service]

    def _active(self) -> list[tuple[Connection | Feeds | Browser, ToolInfo]]:
        return [(service, tool) for service in (*self.built_in, *self.connections.values()) for tool in service.active]

    def tool_specs(self) -> list[dict[str, Any]]:
        return [tool.spec() for _, tool in self._active()]

    def find(self, function: str) -> tuple[Connection | Feeds | Browser, ToolInfo] | None:
        return next(((c, t) for c, t in self._active() if t.function == function), None)

    def describe(self) -> list[dict[str, Any]]:
        """Zustand fuer die Web-UI. Geheime Werte sind nie enthalten."""
        view = []
        for name, connection in self.connections.items():
            config = connection.config
            view.append(
                {
                    "name": name,
                    "transport": config.transport,
                    "command": config.command,
                    "args": config.args,
                    "cwd": config.cwd,
                    "url": config.url,
                    "env": sorted(config.env),
                    "headers": sorted(config.headers),
                    "missing": config.missing,
                    "oauth": config.oauth.model_dump(exclude={"client_secret"}) if config.oauth else None,
                    "enabled": config.enabled,
                    "timeout": config.timeout,
                    "state": connection.state,
                    "error": connection.error,
                    "size": sum(tool.size for tool in connection.active),
                    "tools": [
                        {
                            "name": tool.name,
                            "title": tool.title,
                            "description": tool.description,
                            "readOnly": tool.read_only,
                            "destructive": tool.destructive,
                            "policy": connection.policy(tool),
                            "size": tool.size,
                        }
                        for tool in connection.tools
                    ],
                }
            )
        return view
