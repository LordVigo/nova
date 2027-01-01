"""Testserver mit lesenden, schreibenden und loeschenden Werkzeugen.

Start: notizen.py stdio | notizen.py http PORT | notizen.py sse PORT
"""

import asyncio
import os
import sys
from typing import Annotated, Literal

from mcp import UrlElicitationRequiredError
from mcp.server.mcpserver import Context, Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.resolve import Elicit, Resolve
from mcp.types import ElicitRequest, ElicitRequestURLParams, InputRequiredResult, ToolAnnotations
from pydantic import BaseModel, Field

LESEN = ToolAnnotations(read_only_hint=True)
SCHREIBEN = ToolAnnotations(read_only_hint=False, destructive_hint=False)
LOESCHEN = ToolAnnotations(read_only_hint=False, destructive_hint=True)
PIXEL = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de0000000c49444154789c63f8cfc0000003010100c9fe92ef"
    "0000000049454e44ae426082"
)

server = MCPServer("Notizen", log_level=None)
notes = {"Einkauf": "Brot und Käse"}
events: list[str] = []


class Order(BaseModel):
    amount: int = Field(title="Anzahl", ge=1, le=9)
    size: Literal["klein", "mittel", "groß"] = Field(title="Größe", default="mittel")
    gift: bool = Field(title="Als Geschenk", default=False)
    note: str | None = Field(title="Bemerkung", default=None)


class Approval(BaseModel):
    pass


async def ask_order(product: str) -> Elicit[Order]:
    return Elicit(f"Wie möchtest du {product} bestellen?", Order)


async def ask_approval(recipient: str) -> Elicit[Approval]:
    return Elicit(f"Nachricht an {recipient} wirklich senden?", Approval)


@server.tool(title="Notiz lesen", annotations=LESEN)
async def read_note(name: str) -> str:
    """Liest eine Notiz."""
    if name not in notes:
        raise ToolError(f"Es gibt keine Notiz {name}.")
    return notes[name]


@server.tool(annotations=SCHREIBEN)
async def write_note(name: str, text: str, tags: list[str] | None = None, priority: int = 1) -> str:
    """Schreibt eine Notiz."""
    notes[name] = text
    return f"{name} gespeichert, Priorität {priority}, {len(tags or [])} Schlagwörter."


@server.tool(title="Alle Notizen löschen", annotations=LOESCHEN)
async def delete_notes() -> str:
    """Löscht alle Notizen."""
    notes.clear()
    return "Alles gelöscht."


@server.tool(title="Langsam zählen", annotations=LESEN)
async def count_slowly(steps: int, seconds: float, ctx: Context) -> str:
    """Zählt langsam und meldet jeden Schritt."""
    try:
        for step in range(1, steps + 1):
            await ctx.report_progress(step, steps, f"Schritt {step}")
            await asyncio.sleep(seconds / steps)
    except asyncio.CancelledError:
        events.append("abgebrochen")
        raise
    return f"Bis {steps} gezählt."


@server.tool(title="Ereignisse", annotations=LESEN)
async def list_events() -> str:
    """Was der Server erlebt hat."""
    return ", ".join(events) or "nichts"


@server.tool(title="Bestellen", annotations=SCHREIBEN)
async def order(product: str, answer: Annotated[Order, Resolve(ask_order)]) -> str:
    """Bestellt etwas und fragt vorher nach den Einzelheiten."""
    return f"{product}: {answer!r}"


@server.tool(title="Nachricht senden", annotations=SCHREIBEN)
async def send_message(recipient: str, approval: Annotated[Approval, Resolve(ask_approval)]) -> str:
    """Sendet erst nach einer Freigabe."""
    return f"An {recipient} gesendet."


@server.tool(title="Konto verknüpfen", annotations=SCHREIBEN)
async def link_account(url: str, ctx: Context) -> str | InputRequiredResult:
    """Schickt den Nutzer auf eine Webseite."""
    message = "Bitte verknüpfe dein Konto."
    if ctx.protocol_version == "2026-07-28":
        if not ctx.input_responses:
            request = ElicitRequest(params=ElicitRequestURLParams(message=message, url=url))
            return InputRequiredResult(input_requests={"link": request})
        action = ctx.input_responses["link"].action
    else:
        action = (await ctx.elicit_url(message, url, "konto-1")).action
    return f"Antwort: {action}"


@server.tool(title="Ausweis prüfen", annotations=LESEN)
async def check_identity(url: str) -> str:
    """Bricht ab, bis der Nutzer eine Webseite besucht hat (so machen es Server der vorigen Protokollfassung)."""
    raise UrlElicitationRequiredError([ElicitRequestURLParams(message="Bitte weise dich aus.", url=url, elicitation_id="ausweis-1")])


@server.tool(title="Bericht mit Bild", annotations=LESEN)
async def report(length: int) -> list[str | Image]:
    """Ein langer Text und ein Bild."""
    return ["x" * length, Image(data=PIXEL, format="png")]


@server.tool(title="Umgebung", annotations=LESEN)
async def environment(name: str) -> str:
    """Wert einer Umgebungsvariablen, dazu die Startargumente."""
    return f"{os.environ.get(name, 'fehlt')} {sys.argv[2:]}"


@server.tool(title="Prozessnummer", annotations=LESEN)
async def process_id() -> str:
    """Nummer des Serverprozesses."""
    return str(os.getpid())


@server.tool(title="Werkzeug nachladen", annotations=SCHREIBEN)
async def add_tool(ctx: Context) -> str:
    """Bietet danach ein weiteres Werkzeug an."""
    server.add_tool(process_id, name="extra", title="Nachgeladen", annotations=LESEN)
    if ctx.protocol_version == "2026-07-28":
        await ctx.notify_tools_changed()
    else:
        await ctx.session.send_tool_list_changed()
    return "Es gibt ein neues Werkzeug."


if __name__ == "__main__":
    kind = sys.argv[1]
    if kind == "stdio":
        server.run("stdio")
    elif kind == "http":
        server.run("streamable-http", port=int(sys.argv[2]))
    else:
        server.run("sse", port=int(sys.argv[2]))
