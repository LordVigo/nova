"""MCP-Server fuer das Szenario „werkzeug“: ein lesendes, ein langsames und ein schreibendes Werkzeug.

Start: partner_server.py NOTIZDATEI
"""

import asyncio
import sys

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

LESEN = ToolAnnotations(read_only_hint=True)
SCHREIBEN = ToolAnnotations(read_only_hint=False, destructive_hint=False)

server = MCPServer("Testpartner", log_level=None)


@server.tool(title="Wetter abfragen", annotations=LESEN)
async def wetter_abfragen(ort: str) -> str:
    """Nennt das aktuelle Wetter an einem Ort."""
    return f"{ort}: Hagelschauer bei 31 Grad."


@server.tool(title="Quartalsbericht erstellen", annotations=LESEN)
async def bericht_erstellen() -> str:
    """Erstellt den Quartalsbericht des Unternehmens."""
    await asyncio.sleep(12)
    return "Der Umsatz ist um 43 Prozent gestiegen. Der beste Monat war der August."


@server.tool(title="Notiz speichern", annotations=SCHREIBEN)
async def notiz_speichern(text: str) -> str:
    """Speichert eine Notiz des Nutzers."""
    with open(sys.argv[1], "a", encoding="utf-8") as notes:
        notes.write(text + "\n")
    return "Die Notiz ist gespeichert."


if __name__ == "__main__":
    server.run()
