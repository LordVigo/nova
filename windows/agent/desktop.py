"""Was der Agent von Windows braucht: Benachrichtigungen mit Knoepfen, die Lautstaerke und ob gerade etwas im Vollbild laeuft.

Damit Windows die Benachrichtigungen anzeigt, meldet sich der Agent einmal mit Namen und Symbol im Konto des Nutzers an. Mehr schreibt er dort nicht.
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import uuid
from collections.abc import Callable
from ctypes import wintypes
from typing import Any, Literal
from xml.sax.saxutils import quoteattr

from .paths import WEB

log = logging.getLogger("agent.desktop")

APP = "Lokal.Sprachagent.Nova"  # Unter dieser Kennung fuehrt Windows die Benachrichtigungen.
KEY = rf"Software\Classes\AppUserModelId\{APP}"
_NAME = "Nova"
_GROUP = "erinnerungen"


# --- Benachrichtigungen -----------------------------------------------------------


def _xml(title: str, lines: list[str], buttons: list[tuple[str, str]], later: list[tuple[str, str]], scenario: str) -> str:
    text = "".join(f"<text>{_escape(line)}</text>" for line in [title, *lines][:3])
    choice = ""
    if later:
        options = "".join(f"<selection id={quoteattr(value)} content={quoteattr(label)}/>" for value, label in later)
        choice = f'<input id="spaeter" type="selection" defaultInput={quoteattr(later[0][0])}>{options}</input>'
    actions = "".join(
        f"<action content={quoteattr(label)} arguments={quoteattr(value)}{' hint-inputId=\"spaeter\"' if later and value.startswith('later') else ''}/>"
        for value, label in buttons
    )
    # Der Ton kommt vom Agenten selbst. Eigene Tondateien nimmt Windows hier nicht an.
    return (
        f'<toast launch="open" scenario="{scenario}"><visual><binding template="ToastGeneric">{text}</binding></visual>'
        f'<actions>{choice}{actions}</actions><audio silent="true"/></toast>'
    )


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class Toasts:
    """Windows-Benachrichtigungen. `on_action` bekommt die Angabe des gedrueckten Knopfs und die Auswahl bei „Später“."""

    def __init__(self, on_action: Callable[[str, str], None], on_dismissed: Callable[[str], None]) -> None:
        self._on_action, self._on_dismissed = on_action, on_dismissed
        self._shown: dict[str, Any] = {}  # Ohne Verweis darauf kaemen die Knopfdruecke nicht mehr an.
        self._notifier: Any = None

    def _register(self) -> None:
        import winreg

        icon = str(WEB / "nova.png")
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, KEY) as key:
            for name, value in (("DisplayName", _NAME), ("IconUri", icon)):
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)

    def show(
        self, tag: str, title: str, lines: list[str], buttons: list[tuple[str, str]], *, later: list[tuple[str, str]] | None = None,
        scenario: Literal["default", "reminder", "alarm"] = "reminder",
    ) -> bool:  # fmt: skip
        """Anzeigen oder ersetzen. False: Windows zeigt gerade keine."""
        try:
            from winrt.windows.data.xml.dom import XmlDocument
            from winrt.windows.ui.notifications import NotificationSetting, ToastNotification, ToastNotificationManager

            if self._notifier is None:
                self._register()
                self._notifier = ToastNotificationManager.create_toast_notifier_with_id(APP)
            document = XmlDocument()
            document.load_xml(_xml(title, lines, buttons, later or [], scenario))
            toast = ToastNotification(document)
            toast.tag, toast.group = tag, _GROUP
            loop = asyncio.get_running_loop()
            toast.add_activated(lambda _, event: loop.call_soon_threadsafe(self._activated, *_pressed(event)))
            toast.add_dismissed(lambda _, event: loop.call_soon_threadsafe(self._dismissed, tag, toast, int(event.reason)))
            toast.add_failed(lambda _, event: log.warning("Windows zeigt die Benachrichtigung nicht: %s", event.error_code))
            self._shown[tag] = toast
            self._notifier.show(toast)
            return self._notifier.setting == NotificationSetting.ENABLED
        except Exception:  # Eine Erinnerung ohne Fenster ist besser als gar keine.
            log.exception("Die Windows-Benachrichtigung ist gescheitert")
            return False

    def hide(self, tag: str) -> None:
        if self._shown.pop(tag, None) is None:
            return
        try:
            from winrt.windows.ui.notifications import ToastNotificationManager

            ToastNotificationManager.history.remove_grouped_tag_with_id(tag, _GROUP, APP)
        except Exception:
            log.exception("Die Windows-Benachrichtigung lässt sich nicht entfernen")

    def _activated(self, action: str, later: str) -> None:
        self._on_action(action, later)

    def _dismissed(self, tag: str, toast: Any, reason: int) -> None:
        """Nur das Kreuz zaehlt. Verschwindet sie von selbst, liegt sie noch im Info-Center."""
        if reason == 0 and self._shown.get(tag) is toast:
            self._on_dismissed(tag)


def _pressed(event: Any) -> tuple[str, str]:
    from winrt.system import unbox_string
    from winrt.windows.ui.notifications import ToastActivatedEventArgs

    pressed = event.as_(ToastActivatedEventArgs)
    chosen = pressed.user_input
    return pressed.arguments, unbox_string(chosen["spaeter"]) if "spaeter" in chosen else ""


# --- Vollbild ------------------------------------------------------------------------


def undisturbed() -> bool:
    """Laeuft gerade ein Spiel, ein Film im Vollbild oder eine Praesentation? Dann soll nichts anklopfen."""
    state = ctypes.c_int(0)
    if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)):
        return False
    return state.value in (2, 3, 4)  # QUNS_BUSY, QUNS_RUNNING_D3D_FULL_SCREEN, QUNS_PRESENTATION_MODE


# --- Lautstaerke, nur lesend -----------------------------------------------------------


class _Guid(ctypes.Structure):
    _fields_ = [("data", ctypes.c_ubyte * 16)]


class _Key(ctypes.Structure):
    _fields_ = [("format", _Guid), ("number", wintypes.DWORD)]


class _Variant(ctypes.Structure):
    _fields_ = [("kind", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3), ("text", ctypes.c_wchar_p), ("more", ctypes.c_void_p)]


def _guid(text: str) -> _Guid:
    return _Guid.from_buffer_copy(uuid.UUID(text).bytes_le)


def _ask(thing: ctypes.c_void_p, number: int, *values: Any) -> None:
    """Methode Nummer `number` einer COM-Schnittstelle aufrufen"""
    table = ctypes.cast(thing, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    result = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(table[number]) if not values else ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, *(type(value) if not isinstance(value, int) else ctypes.c_uint for value in values)
    )(table[number])
    if (code := result(thing, *values)) < 0:
        raise OSError(f"0x{code & 0xFFFFFFFF:08x}")


def _release(*things: ctypes.c_void_p) -> None:
    for thing in things:
        if thing:
            table = ctypes.cast(thing, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(thing)


def volumes() -> dict[str, float]:
    """Lautstaerke jedes Lautsprechers von 0 bis 1, stumm geschaltet zaehlt als 0. Leer, wenn Windows nicht antwortet."""
    ole = ctypes.windll.ole32
    ole.CoInitializeEx(None, 0)
    enumerator, devices = ctypes.c_void_p(), ctypes.c_void_p()
    found: dict[str, float] = {}
    try:
        kind, wanted = _guid("BCDE0395-E52F-467C-8E3D-C4579291692E"), _guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
        if ole.CoCreateInstance(ctypes.byref(kind), None, 23, ctypes.byref(wanted), ctypes.byref(enumerator)) < 0:
            return {}
        _ask(enumerator, 3, 0, 1, ctypes.pointer(devices))  # Ausgaenge, die gerade da sind
        count = ctypes.c_uint()
        _ask(devices, 3, ctypes.pointer(count))
        for index in range(count.value):
            device, store, volume = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
            try:
                _ask(devices, 4, index, ctypes.pointer(device))
                _ask(device, 4, 0, ctypes.pointer(store))
                name, key = _Variant(), _Key(_guid("A45C254E-DF1C-4EFD-8020-67D146A850E0"), 14)
                _ask(store, 5, ctypes.pointer(key), ctypes.pointer(name))
                _ask(device, 3, ctypes.pointer(_guid("5CDF2C82-841E-4546-9722-0CF74078229A")), 23, ctypes.c_void_p(), ctypes.pointer(volume))
                level, muted = ctypes.c_float(), ctypes.c_int()
                _ask(volume, 9, ctypes.pointer(level))
                _ask(volume, 15, ctypes.pointer(muted))
                found[name.text or ""] = 0.0 if muted.value else level.value
                ole.PropVariantClear(ctypes.byref(name))
            finally:
                _release(volume, store, device)
    except OSError as error:
        log.warning("Die Lautstärke lässt sich nicht lesen: %s", error)
    finally:
        _release(devices, enumerator)
    return found
