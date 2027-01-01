"""
Namensschild im Heimnetz: Hat der PC eine neue Adresse bekommen, fragt die Nova-App im WLAN nach seinem Namen, und hier kommt die Antwort her.

Das Verfahren heisst mDNS (RFC 6762). Windows beherrscht es auch, antwortet aber nicht, wenn das WLAN als „oeffentliches Netzwerk“ eingestellt ist.
Die Gegenseite ist NameSearch.kt. Fragen kann jeder im WLAN, deshalb traut es keinem Byte davon.
"""

from __future__ import annotations

import asyncio
import socket
import struct

GROUP, PORT = "224.0.0.251", 5353  # Dorthin gehen alle Fragen nach Namen auf „.local“, auch die nach anderen Geraeten.
_LARGEST = 9_000  # Byte. Mehr darf eine Nachricht nicht haben.
_PAUSE = 0.05  # Sekunden nach einem Fehler


def answer(query: bytes, name: str, address: str) -> bytes | None:
    """Antwort auf die Frage nach `<name>.local`. None: Danach hat niemand gefragt.

    Auf die Frage nach etwas anderem als der IPv4-Adresse ist sie leer. Ganz ohne wartete Android vergeblich auf eine Adresse nach IPv6.
    """
    label = name.encode().lower()  # Nur A bis Z gelten gross wie klein. Machte Python auch aus einem Ü ein ü, passte die Frage der App nicht mehr dazu.
    if not 0 < len(label) < 64:  # So kann kein Rechner heissen.
        return None
    wanted = bytes([len(label)]) + label + b"\x05local\0"
    end = 12 + len(wanted)
    if len(query) < end + 4 or query[12:end].lower() != wanted:
        return None
    flags, questions = struct.unpack_from("!2H", query, 2)
    kind, net = struct.unpack_from("!2H", query, end)
    if flags & 0xF80F or questions != 1 or net & 0x7FFF != 1:  # Selbst eine Antwort, ein anderer Auftrag, mehrere Fragen oder ein anderes Netz
        return None
    # Der Name steht schon in der Frage, hier genuegt ein Verweis darauf. Zehn Sekunden lang darf sich jemand die Adresse merken.
    record = struct.pack("!3HLH4s", 0xC00C, 1, 1, 10, 4, socket.inet_aton(address)) if kind in (1, 255) else b""
    return query[:2] + struct.pack("!5H", 0x8400, 1, bool(record), 0, 0) + query[12 : end + 4] + record


class Nameplate:
    """Haengt nur in dem Netz, zu dem `address` gehoert, und antwortet nur dem, der fragt."""

    def __init__(self, name: str, address: str, port: int = PORT) -> None:
        self._name, self._address, self._port = name, address, port
        self._door = _listen(address, port)
        self._task = asyncio.create_task(self._serve())

    async def _serve(self) -> None:
        """Eine eigene Schleife, denn der fertige Empfaenger von Python 3.12 hoert nach manchen Fehlern nie wieder zu."""
        loop = asyncio.get_running_loop()
        while True:
            try:
                query, sender = await loop.sock_recvfrom(self._door, _LARGEST)
                reply = answer(query, self._name, self._address)
                if reply and sender[1] != self._port:  # Von diesem Anschluss aus fragen andere Namensschilder. Sie erwarten einen Rundruf.
                    await loop.sock_sendto(self._door, reply, sender)
                await asyncio.sleep(0)  # Wartet schon die naechste Frage, kaeme sonst nichts anderes mehr dran, auch nicht das Gespraech.
            except OSError:  # Meist nur: Der Frager ist schon weg.
                await asyncio.sleep(_PAUSE)

    def close(self) -> None:
        self._task.cancel()
        self._door.close()


def _listen(address: str, port: int) -> socket.socket:
    door = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        door.setblocking(False)
        door.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # Auch Chrome und Windows hoeren hier zu.
        door.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, 1)  # Den Absender kann jeder faelschen. So endet eine Antwort spaetestens am ersten Router.
        door.bind((address, port))
        door.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(GROUP) + socket.inet_aton(address))
    except OSError:
        door.close()
        raise
    return door
