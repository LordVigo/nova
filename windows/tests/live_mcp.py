"""Prueft die MCP-Anbindung gegen echte, frei zugaengliche Server. Braucht Internet, aber keine Anmeldung.

    .venv/Scripts/python.exe -m tests.live_mcp
"""

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import httpx2

from agent import mcp_hub
from agent.mcp_hub import McpHub, Question, parse_servers
from agent.vault import Vault

SERVERS = {
    "mcpServers": {
        "everything": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-everything"], "env": {"TEST_KEY": "geheim-123"}},
        "zeit": {"command": "uvx", "args": ["mcp-server-time", "--local-timezone", "Europe/Berlin"]},
        "deepwiki": {"url": "https://mcp.deepwiki.com/mcp"},
        "microsoft-learn": {"type": "http", "url": "https://learn.microsoft.com/api/mcp"},
        "gmail": {"url": "https://gmailmcp.googleapis.com/mcp/v1"},
        "kaputt": {"command": "gibt-es-nicht-123"},
    }
}
CALLS = (  # Server, Werkzeug, Angaben und ein Stueck der erwarteten Antwort
    ("everything", "echo", {"message": "Grüße aus Hamburg"}, "Grüße aus Hamburg"),
    ("everything", "get-sum", {"a": "2", "b": 3}, "is 5"),
    ("everything", "get-sum", {"a": 2}, "Es fehlt: „b“."),
    ("everything", "trigger-long-running-operation", {"duration": 3, "steps": 3}, "completed"),
    ("everything", "trigger-elicitation-request", {}, "Birthdate: 2026-12-24"),
    ("everything", "simulate-research-query", {"topic": "Java", "ambiguous": True}, "Java (historical)"),
    ("zeit", "get_current_time", {"timezone": "Europe/Berlin"}, "Europe/Berlin"),
    ("zeit", "get_current_time", {"timezone": "Quatsch/Nirgendwo"}, "Invalid timezone"),
    ("deepwiki", "read_wiki_structure", {"repoName": "ggml-org/llama.cpp"}, "Getting Started"),
    ("microsoft-learn", "microsoft_docs_search", {"query": "DPAPI CryptProtectData"}, "CryptProtectData"),
    ("gmail", "list_labels", {}, "verlangt eine Anmeldung"),
)
ANSWERS = {"name": "Mia", "email": "mia@example.org", "birthdate": "24.12.2026", "interpretation": "Historical perspective"}


async def fill_in(question: Question) -> dict:
    print(f"Rückfrage {question.id} von {question.server}: {question.message}")
    return {field["name"]: ANSWERS.get(field["name"], field["default"]) for field in question.fields}


async def main(folder: Path, browser: mock.Mock) -> int:
    failures = 0

    def report(ok: bool, text: str) -> None:
        nonlocal failures
        failures += not ok
        print("ok    " if ok else "FEHLER", text)

    async def settled(name: str, state: str, hint: str = "") -> None:
        connection = hub.connections[name]
        while connection.state == "connecting" and time.perf_counter() - started < 80:
            await asyncio.sleep(0.05)
        view = next(server for server in hub.describe() if server["name"] == name)
        numbers = f"{len(view['tools'])} Werkzeuge, {view['size']} Zeichen"
        seconds = time.perf_counter() - started
        ok = view["state"] == state and hint in view["error"]
        report(ok, f"{seconds:4.1f} s  {name}: {view['state']}, {numbers}  {view['error']}")

    async def call(server: str, name: str, arguments: dict, expected: str) -> None:
        connection = hub.connections[server]
        tool = next((tool for tool in connection.tools if tool.name == name), None)
        if tool is None:
            report(False, f"{server}/{name} fehlt")
            return
        begin = time.perf_counter()
        steps: list[str] = []
        text = hub.validate(tool, arguments) or (await connection.call(tool, arguments, steps.append)).text
        report(expected in text, f"{time.perf_counter() - begin:4.1f} s  {server}/{name}: {text[:120]!r} {steps or ''}")

    hub = McpHub(Vault(folder / "secrets.json"), file=folder / "mcp.json", on_question=fill_in)
    started = time.perf_counter()
    for config in parse_servers(json.dumps(SERVERS)):
        await hub.save_server(config)
    working = [settled(name, "ready") for name in hub.connections if name != "kaputt"]
    await asyncio.gather(*working, settled("kaputt", "error", "gibt es auf dem PC nicht"))
    report("geheim-123" not in (folder / "mcp.json").read_text(encoding="utf-8"), "Geheimnisse stehen nicht im Klartext")
    await asyncio.gather(*(call(*entry) for entry in CALLS))

    # Google verlangt eine eigene Client-ID. Ohne sie kommt eine Anleitung, mit ihr ginge die Zustimmungsseite auf.
    await hub.reconnect("gmail", sign_in=True)
    await settled("gmail", "signin", "Lege bei https://accounts.google.com einen OAuth-Client")
    entry = SERVERS["mcpServers"]["gmail"] | {"oauth": {"issuer": "https://accounts.google.com", "clientId": "beispiel"}}
    await hub.save_server(parse_servers(json.dumps({"gmail": entry}))[0])
    await settled("gmail", "signin", "verlangt eine Anmeldung")
    await hub.reconnect("gmail", sign_in=True)
    give_up = time.perf_counter() + 20
    while not browser.called and hub.connections["gmail"].state == "connecting" and time.perf_counter() < give_up:
        await asyncio.sleep(0.05)
    if browser.called:  # Die erste Seite liegt auf diesem Rechner und verweist nur weiter. Der Verweis wird nicht verfolgt.
        async with httpx2.AsyncClient() as http:
            page = urlsplit((await http.get(browser.call_args.args[0])).headers["location"])
        resource = parse_qs(page.query)["resource"]
        report(resource == [entry["url"]], f"Zustimmungsseite {page.hostname}{page.path} für {resource}")
    else:
        report(False, f"Keine Zustimmungsseite: {hub.connections['gmail'].error}")
    await hub.stop_all()
    print("Alles in Ordnung." if not failures else f"{failures} Fehler.")
    return min(failures, 1)


if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as place,
        mock.patch.object(mcp_hub, "LOGS", Path(place)),
        mock.patch.object(mcp_hub.webbrowser, "open") as nobody,  # Hier meldet sich niemand an.
    ):
        sys.exit(asyncio.run(main(Path(place), nobody)))
