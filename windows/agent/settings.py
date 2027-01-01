"""Einstellungen der Oberflaeche, gespeichert in config/settings.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field

from .chimes import Melody, Signal
from .paths import CONFIG
from .turns import Patience
from .vault import write_atomic

Mode = Literal["voice", "vision", "screen", "mcp"]
Model = Literal["gemma", "muse"]
_FILE = CONFIG / "settings.json"
_CLOCK = r"^([01]\d|2[0-3]):[0-5]\d$"


class Settings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mode: Mode = "voice"
    voice: str = "phonon:Jette"
    speed: float = Field(1.1, ge=0.8, le=1.3)  # Bei 1,1 bleibt Jette unveraendert, und nur dann gibt es ihren schnellen Anfang (tts.EVEN).
    sounds: Literal["off", "soft"] = "soft"  # Nova lacht oder seufzt ab und zu, nur mit der Stimme Jette (sounds.py).
    patience: Patience = "balanced"
    interrupt: Literal["normal", "robust", "off"] = "normal"  # robust: Lautsprecher mit viel Echo, off: abwechselnd sprechen
    backchannels: bool = False  # Der Agent sagt „hm“, waehrend der Nutzer laenger erzaehlt.
    followup: int = Field(0, ge=0, le=600)  # Nach so vielen Sekunden Stille ergreift der Agent das Wort, 0 = nie.
    name: str = Field("", max_length=60)
    instructions: str = Field("", max_length=2000)
    image_width: Literal[640, 960] = 640
    voice_model: Model = "gemma"  # Wer in welchem Modus antwortet. Zum Reden und Zeigen ist Gemma schneller und besser (docs/messungen.md).
    vision_model: Model = "gemma"
    screen_model: Model = "gemma"
    mcp_model: Model = "muse"  # Bei Auftraegen mit mehreren Schritten ist Muse gruendlicher, aber viel langsamer.
    browser: bool = True  # Im Modus Agent darf Nova einen eigenen Browser benutzen (browser.py).
    tokens: bool = True  # Unter der Gespraechsspur steht, wie viel das Modell gerade liest und schreibt.
    signal: Signal = "glockenspiel"  # Damit meldet sich eine Erinnerung.
    melody: Melody = "morgenlicht"
    bell_device: str = Field("", max_length=200)  # Lautsprecher am PC fuer Erinnerungen und Wecker, leer: das Standardgeraet von Windows
    ring_minutes: int = Field(30, ge=5, le=30)  # So lange klingelt ein Wecker hoechstens.
    quiet_from: str = Field("22:00", pattern=_CLOCK)  # Ruhezeit: Nachgeholtes und ungefaehr Bestelltes wartet, bis sie vorbei ist.
    quiet_to: str = Field("08:00", pattern=_CLOCK)
    keep: bool = True  # Der Gespraechsverlauf uebersteht einen Neustart.
    screen_source: str = Field("", max_length=40)  # Zuletzt in PC Vision gewaehlt. Steht in der Auswahl oben, wird aber nie von selbst freigegeben.
    idle_minutes: int = Field(10, ge=0, le=120)  # Am Handy endet das Gespraech nach so vielen Minuten mit offenem Mikrofon ohne ein Wort, 0 = nie.

    @property
    def model(self) -> Model:
        """Das Sprachmodell fuer den Modus, der gerade gilt"""
        return getattr(self, f"{self.mode}_model")

    @classmethod
    def load(cls, file: Path = _FILE) -> Self:
        try:
            return cls.model_validate_json(file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return cls()

    def changed(self, values: dict[str, Any]) -> Self:
        """Gepruefte Kopie mit neuen Werten. Ungueltige Werte loesen ValueError aus."""
        return type(self).model_validate(self.model_dump() | values)

    def save(self, file: Path = _FILE) -> None:
        write_atomic(file, json.dumps(self.model_dump(), indent=1, ensure_ascii=False))
