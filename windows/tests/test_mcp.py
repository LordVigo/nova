"""MCP-Anbindung gegen eigene kleine Testserver. Braucht kein Internet und dauert etwa eine halbe Minute.

    .venv/Scripts/python.exe -m unittest tests.test_mcp
"""

import asyncio
import contextlib
import functools
import http.server
import json
import logging
import os
import re
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx2
from mcp import Client

from agent import mcp_hub, winjob
from agent.mcp_hub import (
    Connection,
    McpHub,
    OAuthClient,
    Question,
    ServerConfig,
    ToolInfo,
    form_answers,
    form_fields,
    parse_servers,
    validate,
)
from agent.vault import Vault

SERVERS = Path(__file__).parent / "mcp_servers"
ports: dict[str, int] = {}


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def setUpModule():
    """Alle Netzwerkserver gleichzeitig starten, denn jeder braucht etwa zwei Sekunden."""
    logging.disable(logging.CRITICAL)
    unittest.addModuleCleanup(logging.disable, logging.NOTSET)
    for name, script, before, after in (
        ("notizen", "notizen.py", ["http"], []),
        ("sse", "notizen.py", ["sse"], []),
        ("aufgaben", "aufgaben.py", [], []),
        ("anmeldung", "anmeldung.py", [], ["alles"]),
        ("halb", "anmeldung.py", [], ["aufrufe"]),
    ):
        ports[name] = free_port()
        command = [sys.executable, str(SERVERS / script), *before, str(ports[name]), *after]
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        winjob.bind(process.pid)
        unittest.addModuleCleanup(process.wait)
        unittest.addModuleCleanup(process.kill)
    give_up = time.monotonic() + 30
    for name, port in ports.items():
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                if time.monotonic() > give_up:
                    raise TimeoutError(f"Der Testserver „{name}“ startet nicht.") from None
                time.sleep(0.05)


def address(server: str, path: str = "mcp") -> str:
    return f"http://127.0.0.1:{ports[server]}/{path}"


def local_server(**more) -> ServerConfig:
    return ServerConfig(name="Notizen", transport="stdio", command=sys.executable, args=[str(SERVERS / "notizen.py"), "stdio"], **more)


def user(answer: str):
    """Spielt Browser und Nutzer: folgt allen Weiterleitungen und beantwortet die Zustimmungsseite."""

    def open_url(url: str) -> bool:
        with httpx2.Client(follow_redirects=True) as browser:
            page = browser.get(url)
            browser.get(page.url.copy_merge_params({"allow": answer}))
        return True

    return mock.patch.object(mcp_hub.webbrowser, "open", open_url)


class HubTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)  # unittest schaltet das ein. Es kostet mehr Rechenzeit als alle Tests.
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.enterContext(mock.patch.object(mcp_hub, "LOGS", self.folder))
        self.enterContext(mock.patch.object(mcp_hub, "RETRY_SECONDS", (0.1, 0.5)))
        self.enterContext(mock.patch.object(mcp_hub.webbrowser, "open", side_effect=AssertionError("Hier darf kein Browser aufgehen.")))
        self.steps: list[str] = []
        self.asked: list[Question] = []
        self.answers: list = []
        self.hub = self.new_hub()

    def new_hub(self) -> McpHub:
        """Wie nach einem Neustart der App: gleicher Ordner, sonst nichts."""
        hub = McpHub(Vault(self.folder / "secrets.json"), file=self.folder / "mcp.json", on_question=self.on_question)
        self.addAsyncCleanup(hub.stop_all)
        return hub

    async def on_question(self, question: Question):
        self.asked.append(question)
        return self.answers.pop(0)

    async def until(self, condition, seconds: float = 15):
        async with asyncio.timeout(seconds):
            while not condition():
                await asyncio.sleep(0.02)

    async def settled(self, name: str, state: str = "ready") -> Connection:
        connection = self.hub.connections[name]
        await self.until(lambda: connection.state != "connecting")
        self.assertEqual(connection.state, state, connection.error)
        return connection

    async def add(self, config: ServerConfig, state: str = "ready") -> Connection:
        await self.hub.save_server(config, config.name)
        return await self.settled(config.name, state)

    async def use(self, connection: Connection, wanted: str, /, **arguments):
        tool = next(tool for tool in connection.tools if tool.name == wanted)
        return await connection.call(tool, arguments, self.steps.append)

    async def changed(self, connection: Connection, wanted: str, before: str) -> str:
        """Fragt so lange nach, bis das Werkzeug etwas Neues antwortet."""
        async with asyncio.timeout(10):
            while (now := (await self.use(connection, wanted)).text) == before:
                await asyncio.sleep(0.02)
        return now

    def saved(self) -> dict:
        return json.loads((self.folder / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]

    def on_disk(self) -> str:
        """Alles, was der Hub gespeichert hat. Geheimnisse duerfen darin nirgends lesbar sein."""
        return "".join(file.read_text(encoding="utf-8", errors="replace") for file in self.folder.rglob("*") if file.is_file())


class Imports(HubTest):
    def test_common_notations(self):
        entry = {"command": "npx", "args": ["-y", "paket", 8080]}
        for text in (
            json.dumps({"mcpServers": {"paket": entry}}),
            json.dumps({"servers": {"paket": {"type": "stdio"} | entry}}),
            json.dumps({"mcp": {"servers": {"paket": entry}}}),
            json.dumps({"paket": entry}),
            f'"paket": {json.dumps(entry)},',
            json.dumps({"name": "paket"} | entry),
        ):
            config = parse_servers(text)[0]
            self.assertEqual((config.name, config.transport, config.command), ("paket", "stdio", "npx"), text)
            self.assertEqual(config.args, ["-y", "paket", "8080"])

    def test_web_servers(self):
        for text, transport in (
            ("https://example.org/mcp", "http"),
            ('{"url": "https://example.org/sse"}', "sse"),
            ('{"url": "https://example.org/sse", "type": "http"}', "http"),
            ('{"httpUrl": "https://example.org/mcp", "timeout": 30000}', "http"),
        ):
            self.assertEqual(parse_servers(text)[0].transport, transport, text)
        self.assertEqual(parse_servers("https://example.org/mcp")[0].name, "example.org")
        self.assertEqual(parse_servers('{"httpUrl": "https://example.org/mcp", "timeout": 30000}')[0].timeout, 30)

    def test_start_commands(self):
        for text, name, command, args in (
            ("npx -y @modelcontextprotocol/server-everything@1.2", "server-everything", "npx", ["-y", "@modelcontextprotocol/server-everything@1.2"]),
            ("$ uvx mcp-server-time --zone Europe/Berlin", "mcp-server-time", "uvx", ["mcp-server-time", "--zone", "Europe/Berlin"]),
            (r"C:\tools\python.exe C:\server\notizen.py stdio", "notizen", r"C:\tools\python.exe", [r"C:\server\notizen.py", "stdio"]),
            (r'"C:\Program Files\Mein Server\start.cmd" "zwei Worte"', "start", r"C:\Program Files\Mein Server\start.cmd", ["zwei Worte"]),
        ):
            config = parse_servers(text)[0]
            self.assertEqual((config.name, config.transport, config.command, config.args), (name, "stdio", command, args))
        self.assertEqual(parse_servers("server --key ${SCHLUESSEL_123}")[0].missing, ["SCHLUESSEL_123"])

    def test_problems_are_explained(self):
        for text, hint in (
            ("{", "Kein gültiges JSON: Zeile 1, Spalte 2."),
            ("[]", "JSON-Objekt"),
            ("{}", "Keinen Server gefunden"),
            ('{"url": "ftp://example.org"}', "http:// oder https://"),
            ("ftp://example.org", "http:// oder https://"),
            ("", "Kein gültiges JSON"),
            ('{"command": "npx", "args": "-y"}', "„args“ muss eine Liste sein."),
            ('{"url": "https://example.org", "oauth": {"clientId": "a"}}', "„issuer“"),
        ):
            with self.assertRaisesRegex(ValueError, re.escape(hint)):
                parse_servers(text)

    def test_placeholders(self):
        entry = {
            "command": "npx",
            "args": ["--key=${API_KEY}", "${MODE:-schnell}", "${HOST}"],
            "env": {"TOKEN": "${env:SECRET}", "ORT": "${input:ort}", "LEER": "${NICHTS:-}", "REGION": "${REGION:-eu}"},
        }
        with mock.patch.dict(os.environ, {"SECRET": "geheim-1", "HOST": "localhost"}):
            config = parse_servers(json.dumps(entry), "platz")[0]
        self.assertEqual(config.args, ["--key=${API_KEY}", "${MODE}", "${HOST}"])
        values = {"TOKEN": "geheim-1", "ORT": "", "REGION": "eu", "API_KEY": "", "MODE": "schnell", "HOST": "localhost"}
        self.assertEqual(config.env, values)
        self.assertEqual(config.missing, ["ORT", "API_KEY"])
        with self.assertRaisesRegex(ValueError, "Es fehlt noch ein Wert für „ORT“, „API_KEY“."):
            config.filled()
        config.env |= {"ORT": "Hamburg", "API_KEY": "geheim-2"}
        self.assertEqual(config.filled().args, ["--key=geheim-2", "schnell", "localhost"])
        self.assertEqual(config.args, ["--key=${API_KEY}", "${MODE}", "${HOST}"])

    def test_placeholders_of_web_servers(self):
        text = '{"url": "https://${HOST}/mcp?key=${KEY}", "headers": {"Authorization": "Bearer ${TOKEN}", "X-Key": "${input:key}"}}'
        config = parse_servers(text, "netz")[0]
        self.assertEqual(config.missing, ["X-Key", "TOKEN", "HOST", "KEY"])
        config.headers["X-Key"] = "x"
        config.env |= {"HOST": "example.org", "KEY": "k", "TOKEN": "t"}
        filled = config.filled()
        self.assertEqual(filled.url, "https://example.org/mcp?key=k")
        self.assertEqual(filled.headers, {"Authorization": "Bearer t", "X-Key": "x"})

    async def test_missing_value_keeps_the_server_from_starting(self):
        entry = {"command": sys.executable, "args": [str(SERVERS / "notizen.py"), "stdio", "${KENNWORT}"], "env": {"ORT": "${input:ort}"}}
        connection = await self.add(parse_servers(json.dumps(entry), "Notizen")[0], "error")
        self.assertEqual(connection.error, "Es fehlt noch ein Wert für „ORT“, „KENNWORT“.")
        self.assertEqual(self.hub.describe()[0]["missing"], ["ORT", "KENNWORT"])

        config = connection.config.model_copy(deep=True)
        config.env = {"ORT": "geheim-Hamburg", "KENNWORT": "geheim-123"}
        connection = await self.add(config)
        self.assertEqual(self.hub.describe()[0]["missing"], [])
        self.assertEqual((await self.use(connection, "environment", name="ORT")).text, "geheim-Hamburg ['geheim-123']")
        self.assertNotIn("geheim", self.on_disk() + json.dumps(self.hub.describe()))
        self.assertEqual(self.new_hub().connections["Notizen"].config, config)

    async def test_values_of_placeholders_survive_editing(self):
        config = parse_servers('{"url": "https://${HOST}/mcp", "headers": {"X-Key": "a"}, "enabled": false}', "netz")[0]
        config.env["HOST"] = "example.org"
        await self.hub.save_server(config)
        await self.hub.save_server(config.model_copy(update={"env": {}, "headers": {"X-Key": ""}}), "netz")
        filled = self.new_hub().connections["netz"].config.filled()
        self.assertEqual((filled.url, filled.headers), ("https://example.org/mcp", {"X-Key": "a"}))

    async def test_plain_secrets_move_into_the_vault(self):
        entry = {"command": "npx", "env": {"TOKEN": "geheim-1"}, "enabled": False}
        (self.folder / "mcp.json").write_text(json.dumps({"mcpServers": {"a": entry, "b": {"url": 5}}}), encoding="utf-8")
        hub = self.new_hub()
        self.assertEqual(hub.connections["a"].config.env, {"TOKEN": "geheim-1"})
        self.assertNotIn("geheim-1", self.on_disk())
        self.assertEqual(self.saved()["b"], {"url": 5})  # Unlesbares bleibt zum Berichtigen stehen.

    async def test_damaged_file_is_kept(self):
        (self.folder / "mcp.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.new_hub().connections, {})
        self.assertTrue((self.folder / "mcp.json.defekt").exists())


    async def test_taken_names_are_refused(self):
        first = ServerConfig(name="localhost", transport="http", url="http://localhost:1/mcp", enabled=False, headers={"Authorization": "a"}, policies={"x": "auto"})
        await self.hub.save_server(first)
        with self.assertRaisesRegex(ValueError, "schon einen Server"):
            await self.hub.save_server(ServerConfig(name="localhost", transport="http", url="http://localhost:2/mcp", headers={"Authorization": ""}))
        self.assertEqual(self.hub.connections["localhost"].config.url, "http://localhost:1/mcp")

    async def test_keys_in_plain_sight_are_hidden(self):
        for number, (text, filled) in enumerate((
            ("https://example.org/mcp?profile=a&tavilyApiKey=geheim%2F1", "https://example.org/mcp?profile=a&tavilyApiKey=geheim%2F1"),
            ("npx -y figma-mcp --api-key=geheim-2 --max-tokens=5", ["-y", "figma-mcp", "--api-key=geheim-2", "--max-tokens=5"]),
            ("npx tool --token geheim-3 --token -v", ["tool", "--token", "geheim-3", "--token", "-v"]),
            ('npx mcp-remote https://e.org --header "Authorization: Bearer geheim-4"', ["mcp-remote", "https://e.org", "--header", "Authorization: Bearer geheim-4"]),
            ("npx server-postgres postgresql://anna:geheim-5@localhost:5432/db", ["server-postgres", "postgresql://anna:geheim-5@localhost:5432/db"]),
            ("https://anna:geheim-6@example.org/mcp", "https://anna:geheim-6@example.org/mcp"),
        )):
            [config] = parse_servers(text, f"s{number}")
            config.enabled = False
            await self.hub.save_server(config)
            self.assertNotIn("geheim", self.on_disk() + json.dumps(self.hub.describe()), text)
            ready = self.new_hub().connections[f"s{number}"].config.filled()
            self.assertEqual(ready.url or ready.args, filled)

    def test_header_values_are_trimmed(self):
        config = ServerConfig(name="a", transport="http", url="https://example.org", headers={"X-Key": " geheim\t"})
        self.assertEqual(config.filled().headers, {"X-Key": "geheim"})

    def test_batch_files(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = folder / "node_modules/npm/bin/npx-cli.js"
        script.parent.mkdir(parents=True)
        for file in (script, folder / "npx.cmd", folder / "node.exe", folder / "eigen.cmd"):
            file.touch()
        npx, own = str(folder / "npx.cmd"), str(folder / "eigen.cmd")
        wanted = (str(folder / "node.exe"), [str(script), "https://e.org?a=1&b=2"])
        self.assertEqual(mcp_hub._launch(npx, ["https://e.org?a=1&b=2"]), wanted)
        self.assertEqual(mcp_hub._launch("cmd", ["/c", npx, "https://e.org?a=1&b=2"]), wanted)
        self.assertEqual(mcp_hub._launch(own, ["a"]), (own, ["a"]))
        with self.assertRaisesRegex(ValueError, "Stapeldatei"):
            mcp_hub._launch(own, ["a&b"])


class Schemas(unittest.TestCase):
    def check(self, schema: dict, arguments: dict) -> None:
        tool = ToolInfo("s", "t", "s__t", "T", "", mcp_hub.compact_schema(schema), True, False)
        self.assertIsNone(validate(tool, arguments))

    def test_references_to_other_parameters(self):
        self.check({"type": "object", "properties": {"start": {"type": "string"}, "end": {"$ref": "#/properties/start"}, "x": {"$ref": "#/nichts"}}}, {"start": "a", "end": "b", "x": 3})

    def test_deeply_nested_lists(self):
        schema, value = {"type": "array", "items": {"type": "string"}}, ["Hallo"]
        for name in "hgfedcba":
            schema, value = {"type": "object", "properties": {name: schema}}, {name: value}
        self.check(schema, value)

    def test_recursion_ends(self):
        self.check({"type": "object", "properties": {"kind": {"$ref": "#"}}}, {"kind": {"kind": {}}})


class Arguments(unittest.TestCase):
    TOOL = ToolInfo(
        server="Wetter",
        name="forecast",
        function="Wetter__forecast",
        title="Vorhersage",
        description="",
        schema={
            "type": "object",
            "properties": {
                "city": {"type": "string"},
                "daysAhead": {"type": "integer", "minimum": 1, "maximum": 14},
                "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]},
                "alarm": {"type": "boolean"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "note": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                "place": {"type": "object", "properties": {"lat": {"type": "number"}}, "required": ["lat"]},
            },
            "required": ["city"],
        },
        read_only=True,
        destructive=False,
    )

    def test_harmless_mismatches_are_corrected(self):
        for given, expected in (
            ({"city": "Hamburg", "daysAhead": "5"}, {"city": "Hamburg", "daysAhead": 5}),
            ({"City": "Hamburg", "days_ahead": 5.0}, {"city": "Hamburg", "daysAhead": 5}),
            ({"city": 1010, "unit": "Celsius"}, {"city": "1010", "unit": "celsius"}),
            ({"city": "Hamburg", "alarm": "true"}, {"city": "Hamburg", "alarm": True}),
            ({"city": "Hamburg", "tags": "Regen"}, {"city": "Hamburg", "tags": ["Regen"]}),
            ({"city": "Hamburg", "tags": '["Regen", "Wind"]'}, {"city": "Hamburg", "tags": ["Regen", "Wind"]}),
            ({"city": "Hamburg", "place": '{"lat": "53,55"}'}, {"city": "Hamburg", "place": {"lat": 53.55}}),
            ({"city": "Hamburg", "alarm": None, "note": None}, {"city": "Hamburg", "note": None}),
        ):
            self.assertIsNone(validate(self.TOOL, given))
            self.assertEqual(given, expected)

    def test_real_mistakes_are_explained(self):
        for given, hint in (
            ({}, "Es fehlt: „city“."),
            ({"city": None}, "Es fehlt: „city“."),
            ({"stadt": "Hamburg"}, "Es fehlt: „city“. Unbekannt: „stadt“. Möglich sind: „city“, „daysAhead“,"),
            ({"city": "Hamburg", "daysAhead": "morgen"}, "„daysAhead“ muss eine ganze Zahl sein."),
            ({"city": "Hamburg", "daysAhead": 2.5}, "„daysAhead“ muss eine ganze Zahl sein."),
            ({"city": "Hamburg", "daysAhead": 30}, "Bei „daysAhead“ sind mindestens 1 und höchstens 14 erlaubt."),
            ({"city": "Hamburg", "unit": "Kelvin"}, "„unit“ muss einer dieser Werte sein: celsius, fahrenheit."),
            ({"city": "Hamburg", "alarm": "vielleicht"}, "„alarm“ muss wahr oder falsch sein."),
            ({"city": ["Hamburg"]}, "„city“ muss ein Text sein."),
            ({"city": "Hamburg", "place": {}}, "Es fehlt: „place.lat“."),
        ):
            before = dict(given)
            self.assertIn(hint, validate(self.TOOL, given) or "")
            self.assertEqual(given, before)

    def test_titles_are_speakable(self):
        for title, spoken in (
            ("read_wiki_page", "Read wiki page"),
            ("resolve-library-id", "Resolve library id"),
            ("listAllFiles", "List all files"),
            ("GITHUB_CREATE_ISSUE", "Github create issue"),
            ("E-Mail senden", "E-Mail senden"),
            ("Notiz lesen", "Notiz lesen"),
        ):
            self.assertEqual(mcp_hub._readable(title), spoken)


class Forms(unittest.TestCase):
    SCHEMA = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "Name", "minLength": 2},
            "mail": {"type": "string", "format": "email"},
            "arrival_day": {"type": "string", "format": "date"},
            "nights": {"type": "integer", "title": "Nächte", "minimum": 1, "default": 2},
            "price": {"type": "number"},
            "breakfast": {"type": "boolean", "title": "Frühstück"},
            "room": {"type": "string", "oneOf": [{"const": "s", "title": "Einzelzimmer"}, {"const": "d", "title": "Doppelzimmer"}]},
            "board": {"type": "string", "enum": ["hp", "vp"], "enumNames": ["Halbpension", "Vollpension"]},
            "extras": {"type": "array", "items": {"type": "string", "enum": ["Sauna", "Parkplatz"]}, "maxItems": 1},
        },
        "required": ["name", "breakfast", "room"],
    }

    def test_fields(self):
        fields = {field["name"]: field for field in form_fields(self.SCHEMA)}
        kinds = {name: field["kind"] for name, field in fields.items()}
        self.assertEqual(kinds["name"], "text")
        self.assertEqual((kinds["nights"], kinds["price"], kinds["breakfast"]), ("integer", "number", "boolean"))
        self.assertEqual((kinds["room"], kinds["board"], kinds["extras"]), ("choice", "choice", "choice"))
        self.assertEqual(fields["arrival_day"]["label"], "Arrival day")
        self.assertEqual(fields["nights"]["default"], 2)
        self.assertEqual(fields["room"]["options"][1], {"value": "d", "label": "Doppelzimmer"})
        self.assertEqual(fields["board"]["options"][0], {"value": "hp", "label": "Halbpension"})
        self.assertTrue(fields["extras"]["multiple"])
        self.assertEqual([name for name, field in fields.items() if field["required"]], ["name", "breakfast", "room"])

    def test_answers_get_the_right_types(self):
        given = {"name": " Mia ", "mail": "", "arrival_day": "24.12.2026", "nights": "3", "price": "79,50", "room": "Doppelzimmer"}
        expected = {"name": "Mia", "arrival_day": "2026-12-24", "nights": 3, "price": 79.5, "breakfast": False, "room": "d"}
        self.assertEqual(form_answers(self.SCHEMA, given), expected)

    def test_unsuitable_answers_are_explained(self):
        given = {"name": "M", "mail": "mia", "arrival_day": "bald", "nights": 0, "extras": ["Sauna", "Parkplatz"]}
        with self.assertRaises(ValueError) as caught:
            form_answers(self.SCHEMA, given)
        for hint in (
            "Bei „Name“ sind mindestens 2 Zeichen erlaubt.",
            "„Mail“ muss eine E-Mail-Adresse sein.",
            "„Arrival day“ muss ein Datum sein",
            "Bei „Nächte“ sind mindestens 1 erlaubt.",
            "Bitte fülle „room“ aus.",
            "Bei „Extras“ sind höchstens 1 Angaben erlaubt.",
        ):
            self.assertIn(hint.casefold(), str(caught.exception).casefold())


class Calls(HubTest):
    """Was waehrend eines Aufrufs passieren kann, jeweils ueber die neue und die alte Protokollfassung."""

    async def connections(self) -> list[Connection]:
        result = [await self.add(ServerConfig(name="neu", transport="http", url=address("notizen")))]
        with mock.patch.object(mcp_hub, "Client", functools.partial(Client, mode="legacy")):
            result.append(await self.add(ServerConfig(name="alt", transport="http", url=address("notizen"))))
            result.append(await self.add(ServerConfig(name="sse", transport="sse", url=address("sse", "sse"))))
        return result

    async def test_tools_and_policies(self):
        for connection in await self.connections():
            with self.subTest(connection.config.name):
                tools = {tool.name: tool for tool in connection.tools}
                self.assertEqual(tools["read_note"].title, "Notiz lesen")
                self.assertEqual(tools["write_note"].title, "Write note")
                self.assertTrue(tools["delete_notes"].destructive)
                policies = [connection.policy(tools[name]) for name in ("read_note", "write_note", "delete_notes")]
                self.assertEqual(policies, ["auto", "ask", "ask"])
        specs = self.hub.tool_specs()
        self.assertEqual(len({spec["function"]["name"] for spec in specs}), len(specs))
        view = self.hub.describe()[0]
        self.assertEqual(view["size"], sum(len(json.dumps(spec, ensure_ascii=False)) for spec in specs if "neu__" in str(spec)))
        self.hub.set_policy("neu", "read_note", "off")
        self.assertIsNone(self.hub.find("neu__read_note"))
        self.assertLess(self.hub.describe()[0]["size"], view["size"])

    async def test_results_and_progress(self):
        for connection in await self.connections():
            with self.subTest(connection.config.name):
                self.steps.clear()
                self.assertEqual((await self.use(connection, "count_slowly", steps=3, seconds=0.1)).text, "Bis 3 gezählt.")
                self.assertEqual(self.steps, ["Schritt 1", "Schritt 2", "Schritt 3"])
                self.assertEqual((await self.use(connection, "report", length=5)).text, "xxxxx\n[Bild: image/png]")
                long = (await self.use(connection, "report", length=9000)).text
                self.assertLess(len(long), 6100)
                self.assertRegex(long, r"\[gekürzt, \d+ weitere Zeichen\]$")
                failed = await self.use(connection, "read_note", name="Urlaub")
                self.assertTrue(failed.is_error)
                self.assertIn("Es gibt keine Notiz Urlaub.", failed.text)

    async def test_cancelled_call_leaves_the_connection_usable(self):
        for connection in await self.connections():
            with self.subTest(connection.config.name):
                before = (await self.use(connection, "list_events")).text
                self.steps.clear()
                call = asyncio.create_task(self.use(connection, "count_slowly", steps=60, seconds=60))
                await self.until(lambda: self.steps)
                call.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    async with asyncio.timeout(1):
                        await call
                self.assertTrue((await self.changed(connection, "list_events", before)).endswith("abgebrochen"))
                self.assertEqual(connection.state, "ready")

    async def test_timeout(self):
        for connection in await self.connections():
            with self.subTest(connection.config.name):
                connection.config.timeout = 0.3
                result = await self.use(connection, "count_slowly", steps=60, seconds=60)
                self.assertEqual((result.text, result.is_error), ("Zeitüberschreitung nach 0.3 Sekunden.", True))
                self.assertEqual((await self.use(connection, "read_note", name="Einkauf")).text, "Brot und Käse")

    async def test_form(self):
        for connection in await self.connections():
            with self.subTest(connection.config.name):
                self.answers = [{"amount": "12", "size": "groß"}, {"amount": "3", "size": "groß", "gift": True, "note": ""}]
                result = await self.use(connection, "order", product="Tee")
                self.assertEqual(result.text, "Tee: Order(amount=3, size='groß', gift=True, note=None)")
                first, second = self.asked[-2:]
                self.assertEqual((first.server, first.message), (connection.config.name, "Wie möchtest du Tee bestellen?"))
                self.assertEqual([field["kind"] for field in first.fields], ["integer", "choice", "boolean", "text"])
                self.assertIn("Bei „Anzahl“ sind mindestens 1 und höchstens 9 erlaubt.", second.message)
                self.assertEqual([field["default"] for field in second.fields], ["12", "groß", False, None])
                self.assertNotEqual(first.id, second.id)

    async def test_approval(self):
        for connection in await self.connections():
            with self.subTest(connection.config.name):
                self.answers = [{}, None]
                self.assertEqual((await self.use(connection, "send_message", recipient="Mia")).text, "An Mia gesendet.")
                self.assertEqual((self.asked[-1].fields, self.asked[-1].url), ([], ""))
                self.assertTrue((await self.use(connection, "send_message", recipient="Mia")).is_error)
                for useless in (None, mock.AsyncMock(side_effect=RuntimeError)):
                    self.hub.on_question = useless
                    self.assertTrue((await self.use(connection, "send_message", recipient="Mia")).is_error)
                self.hub.on_question = self.on_question

    async def test_web_page(self):
        for connection in await self.connections():
            with self.subTest(connection.config.name):
                self.answers = [{}, None]
                self.assertEqual((await self.use(connection, "link_account", url="https://example.org/a")).text, "Antwort: accept")
                self.assertEqual(self.asked[-1].url, "https://example.org/a")
                self.assertEqual((await self.use(connection, "link_account", url="https://example.org/a")).text, "Antwort: decline")
                asked = len(self.asked)
                for url in ("javascript:alert(1)", "file:///C:/Windows/win.ini"):
                    self.assertEqual((await self.use(connection, "link_account", url=url)).text, "Antwort: decline")
                self.assertEqual(len(self.asked), asked)
                self.answers = [{}, None]
                self.assertIn("Wiederhole den Aufruf", (await self.use(connection, "check_identity", url="https://example.org/b")).text)
                self.assertIn("abgelehnt", (await self.use(connection, "check_identity", url="https://example.org/b")).text)

    async def test_cancelled_call_closes_its_question(self):
        opened, closed = [], []

        async def wait_forever(question: Question):
            opened.append(question.id)
            try:
                await asyncio.Event().wait()
            finally:
                closed.append(question.id)

        self.hub.on_question = wait_forever
        for connection in await self.connections():
            with self.subTest(connection.config.name):
                first = asyncio.create_task(self.use(connection, "send_message", recipient="Mia"))
                second = asyncio.create_task(self.use(connection, "send_message", recipient="Ben"))
                before = len(opened)
                await self.until(lambda: len(opened) > before)
                await asyncio.sleep(0.1)
                self.assertEqual(len(opened), before + 1)  # Es ist immer nur eine Frage offen.
                first.cancel()
                second.cancel()
                await asyncio.wait({first, second})
                await self.until(lambda: closed == opened)
                self.assertEqual((await self.use(connection, "read_note", name="Einkauf")).text, "Brot und Käse")

    async def test_new_tools_appear_by_themselves(self):
        for connection in await self.connections():
            with self.subTest(connection.config.name):
                await self.use(connection, "add_tool")
                await self.until(lambda: any(tool.title == "Nachgeladen" for tool in connection.tools), 5)

    async def test_forgotten_session(self):
        sessions = set()

        async def note(_connection, response):
            sessions.add(response.headers.get("mcp-session-id"))

        with (
            mock.patch.object(mcp_hub, "Client", functools.partial(Client, mode="legacy")),
            mock.patch.object(Connection, "_on_response", note),
        ):
            connection = await self.add(ServerConfig(name="alt", transport="http", url=address("notizen")))
            for session in filter(None, sessions):
                httpx2.delete(address("notizen"), headers={"mcp-session-id": session, "mcp-protocol-version": "2025-11-25"})
            self.assertEqual((await self.use(connection, "read_note", name="Einkauf")).text, "Brot und Käse")
            self.assertEqual(connection.state, "ready")


class LocalServer(HubTest):
    async def test_calls_over_pipes(self):
        connection = await self.add(local_server())
        result = await self.use(connection, "write_note", name="Idee", text="Balkon")
        self.assertEqual(result.text, "Idee gespeichert, Priorität 1, 0 Schlagwörter.")
        self.assertEqual((await self.use(connection, "read_note", name="Idee")).text, "Balkon")
        self.answers = [{"amount": 2}]
        self.assertIn("amount=2, size='mittel'", (await self.use(connection, "order", product="Tee")).text)
        self.assertEqual((await self.use(connection, "count_slowly", steps=2, seconds=0.1)).text, "Bis 2 gezählt.")
        self.assertEqual(self.steps, ["Schritt 1", "Schritt 2"])
        self.assertEqual((await self.use(connection, "report", length=5)).text, "xxxxx\n[Bild: image/png]")
        self.assertEqual((await self.use(connection, "delete_notes")).text, "Alles gelöscht.")
        self.assertTrue((await self.use(connection, "read_note", name="Idee")).is_error)

    async def test_killed_process_is_replaced(self):
        connection = await self.add(local_server())
        old = (await self.use(connection, "process_id")).text
        call = asyncio.create_task(self.use(connection, "count_slowly", steps=60, seconds=60))
        await self.until(lambda: self.steps)
        os.kill(int(old), signal.SIGTERM)
        result = await asyncio.wait_for(call, 2)
        self.assertTrue(result.is_error)
        self.assertIn("abgebrochen und wird neu aufgebaut", result.text)
        await self.until(lambda: connection.state == "ready")
        self.assertNotEqual((await self.use(connection, "process_id")).text, old)

    async def test_a_short_break_keeps_the_tools(self):
        """Verschwaenden sie auch nur fuer eine Sekunde, muesste Muse alles neu lesen, und danach gleich noch einmal."""
        connection = await self.add(local_server())
        tools, states, tell = self.hub.tool_specs(), [], self.hub.changed

        def changed() -> None:
            states.append((connection.state, self.hub.tool_specs() == tools, connection.available))
            tell()

        async def broken(*_):
            raise ConnectionError("weg")
            yield

        self.hub.changed = changed

        async def end() -> None:
            states.clear()
            os.kill(int((await self.use(connection, "process_id")).text), signal.SIGTERM)

        with mock.patch.object(mcp_hub, "STABLE_SECONDS", 0):
            await end()
            await self.until(lambda: states)
            self.assertEqual(states[0], ("connecting", True, True))
            self.assertIn("nicht verbunden", (await connection.call(connection.tools[0], {})).text)  # Aufrufen laesst er sich so lange nicht.
            await self.until(lambda: connection.state == "ready")
            self.assertEqual({(same, available) for _, same, available in states}, {(True, True)})
            with mock.patch.object(Connection, "_open", contextlib.asynccontextmanager(broken)):  # Kommt er nicht wieder, gilt das nicht.
                await end()
                await self.until(lambda: states[-1:] == [("error", False, False)])
                self.assertEqual({(same, available) for state, same, available in states if state == "connecting"}, {(True, True)})
            await self.until(lambda: connection.state == "ready")
        await end()  # Hielt die Verbindung nur kurz, gibt es wie bisher erst einmal keine Werkzeuge.
        await self.until(lambda: states)
        self.assertEqual(states[0][1:], (False, False))

    async def test_renaming_keeps_policies_and_secrets(self):
        connection = await self.add(local_server(env={"TOKEN": "geheim-1"}))
        self.hub.set_policy("Notizen", "write_note", "auto")
        self.assertIn("mcp/Notizen/env/TOKEN", self.on_disk())
        config = local_server(env={"TOKEN": ""}).model_copy(update={"name": "Zettel"})
        await self.hub.save_server(config, "Notizen")
        self.assertEqual(connection.state, "off")
        self.assertEqual(list(self.hub.connections), ["Zettel"])
        connection = await self.settled("Zettel")
        self.assertEqual((await self.use(connection, "environment", name="TOKEN")).text, "geheim-1 []")
        self.assertEqual(connection.config.policies, {"write_note": "auto"})
        self.assertNotIn("mcp/Notizen/", self.on_disk())
        with self.assertRaisesRegex(ValueError, "Es gibt schon einen Server mit dem Namen „Zettel“."):
            await self.hub.save_server(config.model_copy(deep=True), "Andere")

        await self.hub.remove_server("Zettel")
        self.assertEqual((self.hub.connections, self.saved()), ({}, {}))
        self.assertNotIn("mcp/Zettel/", self.on_disk())

    async def test_switching_off(self):
        connection = await self.add(local_server())
        call = asyncio.create_task(self.use(connection, "count_slowly", steps=60, seconds=60))
        await self.until(lambda: self.steps)
        await self.hub.set_enabled("Notizen", False)
        self.assertEqual((await call).text, "Der Server „Notizen“ wurde währenddessen getrennt.")
        self.assertEqual((connection.state, connection.tools, self.hub.tool_specs()), ("off", [], []))
        self.assertTrue((await connection.call(mock.Mock(), {})).is_error)


class SignIn(HubTest):
    async def tokens(self, server: str) -> int:
        async with httpx2.AsyncClient() as client:
            return (await client.get(address(server, "state"))).json()["tokens"]

    async def test_sign_in_restart_and_removal(self):
        connection = await self.add(ServerConfig(name="Tresor", transport="http", url=address("anmeldung")), "signin")
        self.assertEqual(connection.error, "Dieser Server verlangt eine Anmeldung.")
        with user("yes"):
            await self.hub.reconnect("Tresor", sign_in=True)
            connection = await self.settled("Tresor")
        self.assertEqual((await self.use(connection, "read_secret")).text, "Der Schatz liegt im Garten.")
        self.assertEqual(await self.tokens("anmeldung"), 1)
        self.assertNotIn("access-", self.on_disk())

        await self.hub.stop_all()
        self.hub = self.new_hub()
        self.hub.start_all()
        connection = await self.settled("Tresor")  # Der Browser geht dabei nicht noch einmal auf.
        self.assertEqual((await self.use(connection, "read_secret")).text, "Der Schatz liegt im Garten.")

        await self.hub.remove_server("Tresor")
        self.assertEqual(await self.tokens("anmeldung"), 0)
        await self.add(ServerConfig(name="Tresor", transport="http", url=address("anmeldung")), "signin")

    async def test_expired_sign_in(self):
        await self.add(ServerConfig(name="Tresor", transport="http", url=address("anmeldung")), "signin")
        with user("yes"):
            await self.hub.reconnect("Tresor", sign_in=True)
            connection = await self.settled("Tresor")
        httpx2.get(address("anmeldung", "forget"))
        self.assertIn("verlangt eine Anmeldung", (await self.use(connection, "read_secret")).text)
        await self.until(lambda: connection.state == "signin")
        with user("yes"):
            await self.hub.reconnect("Tresor", sign_in=True)
            connection = await self.settled("Tresor")
        self.assertEqual((await self.use(connection, "read_secret")).text, "Der Schatz liegt im Garten.")
        await self.hub.remove_server("Tresor")

    async def test_registered_client(self):
        """So laeuft es bei Google: eigene Client-ID, und der Server zeigt seine Werkzeuge schon ohne Anmeldung."""
        redirect = f"http://127.0.0.1:{free_port()}/callback"
        wish = {"redirect_uris": [redirect], "token_endpoint_auth_method": "client_secret_post", "scope": "lesen schreiben"}
        client = httpx2.post(address("halb", "register"), json=wish).json()
        secret = client["client_secret"]
        oauth = OAuthClient(issuer=address("halb", ""), client_id=client["client_id"], client_secret=secret, redirect_uri=redirect)
        await self.add(ServerConfig(name="Post", transport="http", url=address("halb"), oauth=oauth), "signin")
        self.assertNotIn(secret, self.on_disk() + json.dumps(self.hub.describe()))
        await self.hub.stop_all()
        self.hub = self.new_hub()
        with user("yes"):
            await self.hub.reconnect("Post", sign_in=True)
            connection = await self.settled("Post")
        self.assertEqual((await self.use(connection, "read_secret")).text, "Der Schatz liegt im Garten.")

        result = await self.use(connection, "write_secret", text="Dachboden")
        self.assertTrue(result.is_error)
        self.assertIn("fehlt eine Berechtigung", result.text)
        self.assertEqual((await self.use(connection, "read_secret")).text, "Der Schatz liegt im Garten.")
        with user("no"):
            await self.hub.reconnect("Post")
            self.assertEqual((await self.settled("Post", "signin")).error, "Die Anmeldung wurde abgelehnt.")
        await self.hub.reconnect("Post")
        connection = await self.settled("Post")  # Die bisherige Anmeldung gilt weiter.
        self.assertTrue((await self.use(connection, "write_secret", text="Dachboden")).is_error)
        with user("yes"):
            await self.hub.reconnect("Post")
            connection = await self.settled("Post")
        self.assertEqual((await self.use(connection, "write_secret", text="Dachboden")).text, "Neues Geheimnis: Dachboden")

    async def test_declined_sign_in(self):
        await self.add(ServerConfig(name="Tresor", transport="http", url=address("anmeldung")), "signin")
        with user("no"):
            await self.hub.reconnect("Tresor", sign_in=True)
            connection = await self.settled("Tresor", "signin")
        self.assertEqual(connection.error, "Die Anmeldung wurde abgelehnt.")

    async def test_server_that_only_rejects_calls(self):
        connection = await self.add(ServerConfig(name="Halb offen", transport="http", url=address("halb")))
        self.assertEqual(connection.tools[0].title, "Geheimnis lesen")
        result = await self.use(connection, "read_secret")
        self.assertTrue(result.is_error)
        self.assertIn("verlangt eine Anmeldung", result.text)
        await self.until(lambda: connection.state == "signin")
        with user("yes"):
            await self.hub.reconnect("Halb offen", sign_in=True)
            connection = await self.settled("Halb offen")
        self.assertEqual((await self.use(connection, "read_secret")).text, "Der Schatz liegt im Garten.")


class Wire:
    """Leitung zu einem Testserver, die sich unterbrechen laesst."""

    def __init__(self, target: int) -> None:
        self.target = target
        self.cut = False
        self.open: set[asyncio.StreamWriter] = set()

    async def __aenter__(self):
        self.server = await asyncio.start_server(self.connect, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_error):
        self.interrupt()
        self.server.close()

    def interrupt(self) -> None:
        self.cut = True
        for writer in self.open:
            writer.transport.abort()

    async def connect(self, reader, writer):
        if self.cut:
            writer.transport.abort()
            return
        far_reader, far_writer = await asyncio.open_connection("127.0.0.1", self.target)
        self.open |= {writer, far_writer}
        await asyncio.gather(self.pump(reader, far_writer), self.pump(far_reader, writer))
        self.open -= {writer, far_writer}

    async def pump(self, reader, writer):
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        except OSError:
            pass
        writer.close()


class LongTasks(HubTest):
    async def connect(self, port: int | None = None) -> Connection:
        return await self.add(ServerConfig(name="Aufgaben", transport="http", url=f"http://127.0.0.1:{port or ports['aufgaben']}/mcp"))

    async def test_success_and_failure(self):
        connection = await self.connect()
        result = await self.use(connection, "research", topic="Elbe", seconds=0.6)
        self.assertEqual((result.text, result.is_error), ("Bericht über Elbe, Antworten: {}", False))
        self.assertEqual(self.steps, ["Quellen suchen", "Quellen lesen"])
        for topic, hint in (("fehler", "Zu wenig Quellen"), ("weg", "kennt diese Aufgabe nicht mehr")):
            result = await self.use(connection, "research", topic=topic, seconds=0.1)
            self.assertTrue(result.is_error)
            self.assertIn(hint, result.text)

    async def test_question(self):
        connection = await self.connect()
        self.answers = [{"depth": "2"}]
        result = await self.use(connection, "research", topic="frage", seconds=0.1)
        self.assertIn("'content': {'depth': 2}", result.text)
        self.assertEqual([question.message for question in self.asked], ["Wie tief soll ich suchen?"])

    async def test_abandoned_tasks_are_cancelled_on_the_server(self):
        connection = await self.connect()
        for timeout in (600, 1):  # einmal bricht der Nutzer ab, einmal laeuft die Zeit ab
            with self.subTest(timeout=timeout):
                connection.config.timeout = timeout
                self.steps.clear()
                call = asyncio.create_task(self.use(connection, "research", topic="Elbe", seconds=60))
                await self.until(lambda: self.steps)
                running = (await self.use(connection, "list_tasks")).text
                self.assertTrue(running.endswith("=working"), running)
                if timeout == 600:
                    call.cancel()
                await asyncio.wait({call})
                self.assertEqual(call.cancelled(), timeout == 600)
                self.assertTrue((await self.changed(connection, "list_tasks", running)).endswith("=cancelled"))

    async def test_short_outage(self):
        async with Wire(ports["aufgaben"]) as wire:
            connection = await self.connect(wire.port)
            call = asyncio.create_task(self.use(connection, "research", topic="Elbe", seconds=1))
            await self.until(lambda: self.steps)
            wire.interrupt()
            await asyncio.sleep(0.5)
            self.assertFalse(call.done())
            wire.cut = False
            self.assertEqual((await asyncio.wait_for(call, 10)).text, "Bericht über Elbe, Antworten: {}")
            await self.hub.stop_all()


class Failures(HubTest):
    class Answer(http.server.BaseHTTPRequestHandler):
        """Antwortet auf alles mit dem Status aus der Adresse."""

        def do_POST(self):
            self.rfile.read(int(self.headers.get("content-length", 0)))
            self.send_response(int(self.path.rpartition("/")[2]) if self.path[1:].isdigit() else 404)
            self.send_header("Content-Type", "text/html")
            self.send_header("Location", "https://example.org/neu?key=geheim")
            self.send_header("Content-Length", "5")
            self.end_headers()
            self.wfile.write(b"Hallo")

        do_GET = do_POST

        def log_message(self, *_arguments):
            pass

    def serve(self, handler: type[http.server.BaseHTTPRequestHandler]) -> str:
        web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        return f"http://127.0.0.1:{web.server_port}"

    async def test_web_servers(self):
        web = self.serve(self.Answer)
        for transport, status, headers, state, hint in (
            ("http", 200, {}, "error", "Unter dieser Adresse antwortet kein MCP-Server."),
            ("http", 307, {}, "error", "Der Server verweist auf eine andere Adresse: https://example.org/neu"),
            ("http", 404, {}, "error", "Unter dieser Adresse antwortet kein MCP-Server."),
            ("http", 500, {}, "error", "Der Server meldet einen Fehler (HTTP 500)."),
            ("http", 401, {"Authorization": "Bearer falsch"}, "error", "Der Server lehnt den Schlüssel ab (HTTP 401)."),
            ("http", 401, {}, "signin", "Dieser Server verlangt eine Anmeldung."),
            ("sse", 200, {}, "error", "Unter dieser Adresse antwortet kein MCP-Server."),
            ("sse", 401, {}, "signin", "Dieser Server verlangt eine Anmeldung."),
            ("sse", 500, {}, "error", "Der Server meldet einen Fehler (HTTP 500)."),
        ):
            with self.subTest(transport=transport, status=status):
                config = ServerConfig(name="Web", transport=transport, url=f"{web}/{status}", headers=headers)
                connection = await self.add(config, state)
                self.assertIn(hint, connection.error)
                self.assertNotIn("geheim", connection.error)
                await self.hub.remove_server("Web")
        await self.add(ServerConfig(name="Web", transport="http", url=f"{web}/401"), "signin")
        await self.hub.reconnect("Web", sign_in=True)
        self.assertIn("bietet keine Anmeldung im Browser an", (await self.settled("Web", "signin")).error)

    def test_untrusted_certificate(self):
        error = httpx2.ConnectError("Windows beschreibt das Problem in der Sprache des Nutzers.")
        config = ServerConfig(name="Web", transport="http", url="https://example.org/mcp")
        self.assertEqual(mcp_hub.explain(error, config), "Der Server ist nicht erreichbar.")
        error.__cause__ = ssl.SSLCertVerificationError()
        self.assertEqual(mcp_hub.explain(error, config), "Der Server hat kein gültiges Zertifikat.")

    async def test_stopping_at_any_moment(self):
        """anyio verschluckt manchmal einen Abbruch, waehrend die Verbindung schliesst. Dann darf sie nicht neu entstehen."""

        async def start_and_stop(number: int):
            for pause in range(20):
                connection = Connection(self.hub, ServerConfig(name=f"n{number}", transport="http", url=address("notizen")))
                connection.start()
                await asyncio.sleep((pause * 5 + number) / 1000)
                await connection.stop()
                self.assertEqual(connection.state, "off")

        async with asyncio.timeout(20):
            await asyncio.gather(*(start_and_stop(number) for number in range(5)))

    async def test_stuck_server_does_not_delay_stopping(self):
        class Stuck(self.Answer):
            """Aeltere Protokollfassung. Auf das Abmelden antwortet der Server nie."""

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["content-length"])))
                server = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "Alt", "version": "1"}}
                result = {"initialize": server, "tools/list": {"tools": []}}.get(request["method"])
                answer = {"result": result} if result else {"error": {"code": -32601, "message": "Unbekannt"}}
                self.send_response(200 if "id" in request else 202)
                self.send_header("Content-Type", "application/json")
                self.send_header("Mcp-Session-Id", "1")
                self.end_headers()
                if "id" in request:
                    self.wfile.write(json.dumps({"jsonrpc": "2.0", "id": request["id"]} | answer).encode())

            def do_DELETE(self):
                released.wait()

        released = threading.Event()
        url = self.serve(Stuck)
        self.addCleanup(released.set)
        with mock.patch.object(mcp_hub, "STOP_SECONDS", 0.3):
            await self.add(ServerConfig(name="Alt", transport="http", url=url))
            await asyncio.wait_for(self.hub.set_enabled("Alt", False), 3)

    async def test_programs(self):
        for config, hint in (
            (ServerConfig(name="a", transport="stdio", command="gibt-es-nicht-123"), "Den Befehl „gibt-es-nicht-123“ gibt es"),
            (local_server(cwd="C:/gibt/es/nicht"), "Den Ordner „C:/gibt/es/nicht“ gibt es nicht."),
            (ServerConfig(name="c", transport="stdio", command=sys.executable, args=["-c", "raise SystemExit(3)"]), "hat sich beendet"),
        ):
            with self.subTest(hint):
                self.assertIn(hint, (await self.add(config, "error")).error)
                await self.hub.set_enabled(config.name, False)
