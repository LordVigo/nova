"""Alle Ordner. Programm und Daten sind getrennt: Was dem Nutzer gehoert, und alles Grosse, liegt im Datenordner und nie zwischen Dateien, die unter Git stehen.

Der Datenordner ist `windows/daten`, ausser die Umgebungsvariable NOVA_DATEN nennt einen anderen. start.cmd und stop.cmd lesen sie aus `lokal.cmd`, falls es die gibt.
"""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # Der Ordner `windows`
REPO = ROOT.parent
WEB = ROOT / "web"

DATA = Path(os.environ.get("NOVA_DATEN") or ROOT / "daten").resolve()
CONFIG = DATA / "config"  # Gehoert dem Nutzer. `--config` setzt einen anderen, bevor der Rest des Programms geladen wird.
NOTES = DATA / "notizen"  # Gehoert dem Nutzer.
LOGS = DATA / "logs"
MODELS = DATA / "models"
RUNTIME = DATA / "runtime"
BEGINNINGS = RUNTIME / "muse-anfang"  # Was Muse schon eingelesen hat, samt den Anweisungen des Nutzers. Jederzeit entbehrlich

for _folder in (CONFIG, LOGS, NOTES):
    _folder.mkdir(parents=True, exist_ok=True)
