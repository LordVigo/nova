"""Nova, ein lokaler Sprachagent fuer Windows mit AMD-Hardware."""

from hashlib import sha256
from pathlib import Path

__version__ = "1.0.0"

HOST, PORT = "127.0.0.1", 8420
COOKIE = "agent_session"


def build() -> str:
    """Kennung des Programms, wie es gerade auf der Platte liegt."""
    return sha256(b"".join(file.read_bytes() for file in sorted(Path(__file__).parent.glob("*.py")))).hexdigest()[:12]


BUILD = build()  # Kennung des Programms, wie es laeuft. Nach einem Update sind beide verschieden, bis der Agent neu startet.
