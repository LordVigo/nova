"""Zugangsdaten verschluesselt ablegen (Windows DPAPI).

Die Werte kann nur derselbe Windows-Benutzer auf diesem Geraet entschluesseln.
"""

from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
import secrets
import time
from ctypes import wintypes
from pathlib import Path

from .paths import CONFIG

log = logging.getLogger("agent.vault")

_FILE = CONFIG / "secrets.json"
_NO_UI = 0x1


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


_crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.LocalFree.argtypes = [ctypes.c_void_p]


def _dpapi(function, raw: bytes) -> bytes:
    source_buffer = ctypes.create_string_buffer(raw, len(raw))
    source = _Blob(len(raw), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_char)))
    target = _Blob()
    if not function(ctypes.byref(source), None, None, None, None, _NO_UI, ctypes.byref(target)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        _kernel32.LocalFree(target.data)


def write_atomic(path: Path, text: str) -> None:
    """Erst vollstaendig schreiben, dann austauschen, damit nie eine halbe Datei entsteht."""
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())  # Sonst kann die Datei nach einem Stromausfall leer sein.
    for pause in (0.02, 0.05, 0.1):
        try:
            return os.replace(temporary, path)
        except PermissionError:  # Meist haelt sie nur kurz ein Virenscanner oder ein Abgleich fest.
            time.sleep(pause)
    os.replace(temporary, path)


class Vault:
    def __init__(self, file: Path = _FILE) -> None:
        self._file = file
        self._items: dict[str, str] = {}
        if not file.exists():
            return
        try:
            items = json.loads(file.read_text(encoding="utf-8"))
        except ValueError:
            items = None
        if isinstance(items, dict):
            self._items = items
        else:
            damaged = file.with_name(f"{file.name}.defekt")
            os.replace(file, damaged)
            log.error("%s war beschädigt und heißt jetzt %s. Zugangsdaten müssen neu eingegeben werden.", file, damaged.name)

    def get(self, key: str) -> str | None:
        item = self._items.get(key)
        if item is None:
            return None
        try:
            return _dpapi(_crypt32.CryptUnprotectData, base64.b64decode(item)).decode("utf-8")
        except OSError:
            return None  # Von einem anderen Benutzer oder Geraet: gilt als nicht vorhanden.

    def set(self, key: str, value: str) -> None:
        self._items[key] = base64.b64encode(_dpapi(_crypt32.CryptProtectData, value.encode("utf-8"))).decode("ascii")
        self._save()

    def delete_prefix(self, prefix: str) -> None:
        stale = [key for key in self._items if key.startswith(prefix)]
        for key in stale:
            del self._items[key]
        if stale:
            self._save()

    def get_or_create_key(self, key: str) -> str:
        value = self.get(key)
        if value is None:
            value = secrets.token_hex(32)
            self.set(key, value)
        return value

    def _save(self) -> None:
        write_atomic(self._file, json.dumps(self._items, indent=1, sort_keys=True))
