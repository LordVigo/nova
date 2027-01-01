"""Was Windows ueber Fenster und Monitore weiss, und laufende Aufnahmen davon ueber Windows Graphics Capture.

Alles geht ueber ctypes. Das fertige Paket `windows-capture` braechte OpenCV mit, und nach einer Groessenaenderung bliebe ein ruhiges Fenster ohne Bild.
Diese Datei entscheidet nichts: Was zur Auswahl steht und wann Nova etwas sieht, steht in screen.py.
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys
import threading
import uuid
from collections.abc import Callable
from contextlib import suppress
from ctypes import byref, c_int, c_uint, c_void_p, wintypes
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from PIL import Image


@dataclass(frozen=True)
class Monitor:
    number: int  # 1 ist der Hauptbildschirm, dann von links nach rechts. In den Windows-Einstellungen kann es eine andere sein.
    width: int
    height: int
    handle: int = 0


@dataclass(frozen=True)
class Window:
    handle: int
    process: int
    title: str
    frame: str = ""  # Klasse des Fensters
    visible: bool = True
    minimized: bool = False
    cloaked: bool = False  # Offen, aber von Windows verborgen: auf einem anderen Desktop, oder eine App, die schlaeft
    tool: bool = False  # Kleine Hilfsfenster, die auch Alt+Tab auslaesst
    owned: bool = False  # Gehoert zu einem anderen Fenster.
    width: int = 0
    height: int = 0


type Target = Monitor | Window


# --- Aufrufe von Windows ----------------------------------------------------------


class _Size(ctypes.Structure):
    _fields_ = [("width", c_int), ("height", c_int)]


# Kuerzel fuer die Angaben unten: erst das Ergebnis, dann die Werte. Bei „h“ macht ctypes aus jedem Fehler einen OSError.
_TYPES = {"p": c_void_p, "i": c_int, "u": c_uint, "l": ctypes.c_int64, "b": ctypes.c_ubyte, "s": _Size, "h": ctypes.HRESULT, "v": None}
_EACH, _EACH_MONITOR = ctypes.WINFUNCTYPE(c_int, *[c_void_p] * 2), ctypes.WINFUNCTYPE(c_int, *[c_void_p] * 4)


def _load(name: str, **functions: str) -> ctypes.WinDLL:
    """Eigene Instanz, denn `ctypes.windll` teilt sich das ganze Programm, auch desktop.py."""
    library = ctypes.WinDLL(name)
    for function, (result, *values) in functions.items():
        getattr(library, function).restype, getattr(library, function).argtypes = _TYPES[result], [_TYPES[value] for value in values]
    return library


_user = _load(
    "user32", SetThreadDpiAwarenessContext="pp", EnumWindows="ipp", EnumChildWindows="ippp", EnumDisplayMonitors="ipppp", GetMonitorInfoW="ipp", IsWindow="ip",
    IsIconic="ip", IsWindowVisible="ip", GetWindow="ppu", GetAncestor="ppu", GetWindowLongW="ipi", GetWindowTextW="ippi", GetClassNameW="ippi",
    GetWindowThreadProcessId="upp",
)  # fmt: skip
_kernel = _load("kernel32", OpenProcess="puiu", CloseHandle="ip", QueryFullProcessImageNameW="ipupp", GetConsoleWindow="p", SetThreadExecutionState="uu")
_version = _load("version", GetFileVersionInfoSizeW="upp", GetFileVersionInfoW="ipuup", VerQueryValueW="ipppp")
_dwm = _load("dwmapi", DwmGetWindowAttribute="ipupu")
_wts = _load("wtsapi32", WTSQuerySessionInformationW="ipuipp", WTSFreeMemory="vp")
_base = _load("combase", CoIncrementMTAUsage="hp", WindowsCreateString="hpup", WindowsDeleteString="hp", RoGetActivationFactory="hppp")
_d3d = _load("d3d11", D3D11CreateDevice="hpipupuuppp", CreateDirect3D11DeviceFromDXGIDevice="hpp")


def _collect(function: Any, *before: Any, kind: Any = _EACH) -> list[int]:
    """Erst nur sammeln: Ein Fehler im Rueckruf selbst schnitte die Liste still ab."""
    handles: list[int] = []
    function(*before, kind(lambda handle, *_: handles.append(handle) or 1), None)
    return handles


def _text(function: Any, handle: int) -> str:
    function(handle, text := ctypes.create_unicode_buffer(512), 512)
    return text.value.strip()


def _process(handle: int) -> int:
    _user.GetWindowThreadProcessId(handle, byref(number := c_uint()))
    return number.value


def _attribute(handle: int, number: int, value: Any) -> Any:
    _dwm.DwmGetWindowAttribute(handle, number, byref(value), ctypes.sizeof(value))
    return value


def _cloaked(handle: int) -> bool:
    return bool(_attribute(handle, 14, c_int()).value)  # DWMWA_CLOAKED


# --- Fenster und Monitore ---------------------------------------------------------


def windows() -> list[Window]:
    """Alle, das vorderste zuerst"""
    found = []
    for handle in _collect(_user.EnumWindows):
        process, style = _process(handle), _user.GetWindowLongW(handle, -20)  # GWL_EXSTYLE
        edges = _attribute(handle, 9, wintypes.RECT())  # DWMWA_EXTENDED_FRAME_BOUNDS, ohne die unsichtbaren Raender
        found.append(Window(
            handle, process,
            title="" if process == os.getpid() else _text(_user.GetWindowTextW, handle),  # Die eigenen zu fragen kann das Programm mit sich selbst verklemmen.
            frame=_text(_user.GetClassNameW, handle),
            visible=bool(_user.IsWindowVisible(handle)),
            minimized=bool(_user.IsIconic(handle)),
            cloaked=_cloaked(handle),
            tool=bool(style & 0x80),  # WS_EX_TOOLWINDOW
            owned=bool(_user.GetWindow(handle, 4)) and not style & 0x40000,  # GW_OWNER. Mit WS_EX_APPWINDOW steht es trotzdem fuer sich.
            width=edges.right - edges.left,
            height=edges.bottom - edges.top,
        ))  # fmt: skip
    return found


def monitors() -> list[Monitor]:
    found = []
    for handle in _collect(_user.EnumDisplayMonitors, None, None, kind=_EACH_MONITOR):
        if _user.GetMonitorInfoW(handle, about := ctypes.create_string_buffer(struct.pack("<I", 40), 40)):  # MONITORINFO
            left, top, right, bottom, flags = struct.unpack_from("<4i16xI", about, 4)
            found.append((not flags & 1, left, top, right - left, bottom - top, handle))  # MONITORINFOF_PRIMARY
    return [Monitor(number, width, height, handle) for number, (_, _, _, width, height, handle) in enumerate(sorted(found), 1)]


def console() -> int:
    """Das Fenster, in dem dieses Programm selbst laeuft, sonst 0"""
    mine = _kernel.GetConsoleWindow()
    return mine and _user.GetAncestor(mine, 3) or 0  # GA_ROOTOWNER: Im Windows Terminal ist das eigene nur eine Attrappe, zu sehen ist ihr Besitzer.


def exists(target: Target) -> bool:
    """Windows vergibt die Nummern geschlossener Fenster neu, deshalb zaehlt auch das Programm dahinter."""
    if isinstance(target, Monitor):
        return any(monitor.handle == target.handle for monitor in monitors())
    return bool(_user.IsWindow(target.handle)) and _process(target.handle) == target.process


def hidden(target: Target) -> bool:
    """Minimiert oder sonst nicht zu sehen. Davon gibt es kein Bild, und Windows meldet es auch nicht."""
    if isinstance(target, Monitor):
        return False
    return bool(_user.IsIconic(target.handle)) or not _user.IsWindowVisible(target.handle) or _cloaked(target.handle)


def program(window: Window) -> str:
    """Name des Programms, etwa „Google Chrome“"""
    process, path = window.process, ctypes.create_unicode_buffer(32768)
    if window.frame == "ApplicationFrameWindow":  # App aus dem Store: Der Rahmen gehoert Windows. Minimiert steckt kein Fenster der App mehr darin.
        process = next((inner for handle in _collect(_user.EnumChildWindows, window.handle) if (inner := _process(handle)) != window.process), 0)
    if process and (handle := _kernel.OpenProcess(0x1000, False, process)):  # PROCESS_QUERY_LIMITED_INFORMATION reicht auch bei Programmen mit Adminrechten.
        _kernel.QueryFullProcessImageNameW(handle, 0, path, byref(c_uint(len(path))))
        _kernel.CloseHandle(handle)
    return _described(path.value) if path.value else window.title


@lru_cache(maxsize=256)
def _described(path: str) -> str:
    """Wie sich das Programm in den Angaben zur Datei nennt, sonst der Name der Datei"""
    data, at, size = ctypes.create_string_buffer(_version.GetFileVersionInfoSizeW(path, None) or 1), c_void_p(), c_uint()
    _version.GetFileVersionInfoW(path, 0, len(data), data)
    if _version.VerQueryValueW(data, r"\VarFileInfo\Translation", byref(at), byref(size)) and size.value:
        key = r"\StringFileInfo\{:04x}{:04x}\FileDescription".format(*struct.unpack("<HH", ctypes.string_at(at, 4)))
        if _version.VerQueryValueW(data, key, byref(at), byref(size)) and size.value and (name := ctypes.wstring_at(at).strip()):
            return name
    return os.path.splitext(os.path.basename(path))[0]


# --- Zustand des PCs --------------------------------------------------------------


def locked() -> bool:
    answer = c_void_p()
    if not _wts.WTSQuerySessionInformationW(None, 0xFFFFFFFF, 25, byref(answer), byref(c_uint())):  # diese Sitzung, WTSSessionInfoEx
        return False
    level, _, _, flags = struct.unpack("<I4xIIi", ctypes.string_at(answer, 20))
    _wts.WTSFreeMemory(answer)
    return level == 1 and flags == 0  # 0 gesperrt, 1 offen, -1 unbekannt


def real_pixels() -> None:
    """Dieser Faden rechnet mit echten Bildpunkten, auch bei einer Skalierung ueber 100 %. Der Rest des Programms merkt davon nichts."""
    _user.SetThreadDpiAwarenessContext(-4)  # PER_MONITOR_AWARE_V2


def stay_on() -> None:
    """Solange dieser Faden lebt, geht der Bildschirm nicht aus. Dafuer sorgte bisher Chrome."""
    _kernel.SetThreadExecutionState(0x80000002)  # ES_CONTINUOUS | ES_DISPLAY_REQUIRED


# --- Aufnahme ---------------------------------------------------------------------


class _Com(c_void_p):
    """Zeiger auf eine COM-Schnittstelle, gibt sich selbst frei. Die Nummern der Methoden stehen in windows.graphics.capture.h und d3d11.h."""

    def call(self, number: int, types: str = "", *values: Any, result: str = "h") -> None:
        table = c_void_p.from_address(self.value).value  # Nicht mit `ctypes.cast`: Danach haelt sich das Objekt selbst fest, und Windows stuerzt spaeter ab.
        method = ctypes.WINFUNCTYPE(_TYPES[result], c_void_p, *(_TYPES[letter] for letter in types))
        method(c_void_p.from_address(table + 8 * number).value)(self, *values)

    def ask(self, kind: str) -> _Com:
        """Dasselbe Ding unter einer anderen Schnittstelle"""
        self.call(0, "pp", _guid(kind), byref(found := _Com()))
        return found

    def __del__(self, over: Callable[[], bool] = sys.is_finalizing) -> None:
        if self and not over():
            self.call(2, result="u")


def _guid(text: str) -> ctypes.Array:
    return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


def _factory(name: str, kind: str) -> _Com:
    _base.WindowsCreateString(name, len(name), byref(text := c_void_p()))
    try:
        _base.RoGetActivationFactory(text, _guid(kind), byref(found := _Com()))
    finally:
        _base.WindowsDeleteString(text)
    return found


_base.CoIncrementMTAUsage(byref(c_void_p()))  # COM bleibt an, bis das Programm endet. Sonst baut Windows es mit dem letzten Faden ab, der es benutzt.
_own = threading.local()  # Direct3D vertraegt nur einen Faden zugleich, also hat jeder sein eigenes Geraet. Eins zu oeffnen dauert rund 150 ms.


def _graphics() -> tuple[_Com, _Com, _Com]:
    """Grafikgeraet, sein Kontext und das Geraet noch einmal so, wie Windows Graphics Capture es haben will"""
    try:
        _own.graphics[0].call(39)  # GetDeviceRemovedReason: Nach einem Neustart des Grafiktreibers muss ein neues her.
    except (AttributeError, OSError):
        _d3d.D3D11CreateDevice(None, 1, None, 0x20, None, 0, 7, byref(device := _Com()), None, byref(context := _Com()))  # D3D11_CREATE_DEVICE_BGRA_SUPPORT
        _d3d.CreateDirect3D11DeviceFromDXGIDevice(device.ask("54ec77fa-1377-44e6-8c32-88fd5f44c84c"), byref(shared := _Com()))
        _own.graphics = device, context, shared.ask("a37624ab-8d5f-4650-9d3e-9eae3d9bc670")
    return _own.graphics


class Eye:
    """Eine laufende Aufnahme. Sie wird gefragt statt zu rufen, so genuegt ein Faden. Jeder Fehler ist ein OSError.

    `border`: Windows zeichnet einen Rahmen um die Quelle. `pause`: Sekunden, die zwischen zwei Bildern mindestens liegen. Der Mauszeiger ist mit im Bild.
    """

    def __init__(self, target: Target, border: bool, pause: float) -> None:
        self.stale = False  # Die Groesse stimmt nicht mehr. Dann braucht es eine neue Aufnahme, denn Groesseres schneidet diese ab.
        self._size, (self._device, self._context, shared) = _Size(), _graphics()
        item, self._pool, self._session = _Com(), _Com(), _Com()
        items = _factory("Windows.Graphics.Capture.GraphicsCaptureItem", "3628e81b-3cac-4c60-b7f4-23ce0e0c3356")
        items.call(4 if isinstance(target, Monitor) else 3, "ppp", target.handle, _guid("79c3f95b-31f7-4ec2-a464-632ef5d30760"), byref(item))
        item.call(7, "p", byref(self._size))
        pools = _factory("Windows.Graphics.Capture.Direct3D11CaptureFramePool", "589b103f-6bbc-5df5-a991-02e28b3b66d5")
        pools.call(6, "piisp", shared, 87, 1, self._size, byref(self._pool))  # CreateFreeThreaded, 87 = BGRA8, ein Puffer
        self._pool.call(10, "pp", item, byref(self._session))
        self._session.ask("f2cdd966-22ae-5ea1-9596-3a289344c3be").call(7, "b", border)  # IsBorderRequired
        self._session.ask("67c0ea62-1f85-5061-925a-239be0ac09cb").call(7, "l", int(pause * 10_000_000))  # MinUpdateInterval
        self._session.call(6)  # StartCapture

    def take(self) -> Image.Image | None:
        """Das neueste Bild. None, wenn sich seit dem letzten nichts geaendert hat oder die Groesse nicht mehr stimmt."""
        self._device.call(39)  # Ist das Geraet weg, soll es ein Fehler sein und nicht bloss still bleiben.
        self._pool.call(7, "p", byref(frame := _Com()))  # TryGetNextFrame
        if not frame:
            return None
        try:
            frame.call(8, "p", byref(size := _Size()))  # ContentSize
            self.stale = (size.width, size.height) != (self._size.width, self._size.height)
            return None if self.stale else self._read(frame)
        finally:
            _shut(frame)  # Erst danach ist der Puffer wieder frei.

    def _read(self, frame: _Com) -> Image.Image:
        """Aus dem Speicher der Grafikeinheit holen"""
        surface, texture, copy, mapped, about = _Com(), _Com(), _Com(), (c_void_p * 2)(), (c_uint * 11)()
        frame.call(6, "p", byref(surface))
        surface.ask("a9b3d012-3df2-4ee3-b8d1-8695f457d3c1").call(3, "pp", _guid("6f15aaf2-d208-4e89-9ab4-489535d34f9c"), byref(texture))
        texture.call(10, "p", about, result="v")  # GetDesc: Breite, Hoehe, ...
        about[7:] = 3, 0, 0x20000, 0  # D3D11_USAGE_STAGING, ohne Bindung, vom Prozessor lesbar
        self._device.call(5, "ppp", about, None, byref(copy))  # CreateTexture2D
        self._context.call(47, "pp", copy, texture, result="v")  # CopyResource
        self._context.call(14, "puuup", copy, 0, 1, 0, mapped)  # Map
        width, height, row = about[0], about[1], c_uint.from_buffer(mapped, 8).value  # Eine Zeile ist im Speicher laenger, als das Bild breit ist.
        image = Image.frombytes("RGB", (width, height), (ctypes.c_ubyte * (row * height)).from_address(mapped[0]), "raw", "BGRX", row, 1)
        self._context.call(15, "pu", copy, 0, result="v")  # Unmap
        return image

    def close(self) -> None:
        for part in (self._session, self._pool):
            with suppress(OSError):
                _shut(part)


def _shut(thing: _Com) -> None:
    thing.ask("30d5a829-7fa4-4026-83bb-d75bae4ea99e").call(6)  # IClosable
