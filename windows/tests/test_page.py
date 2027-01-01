"""Die Oberflaeche in unsichtbarem Chrome. Dahinter steht der echte Agent, nur Sprachmodell, Ohren und Stimme sind ersetzt.

    .venv/Scripts/python.exe -m unittest tests.test_page

Mikrofon und Kamera liefern ein Testsignal, zu hoeren ist nichts. Fehlt Chrome, werden die Tests uebersprungen.
"""

import asyncio
import io
import json
import os
import socket
import subprocess
import tempfile
import time
import unittest
import unittest.mock
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import numpy as np
import uvicorn
import websockets
from PIL import Image

from agent import __version__, mcp_hub, screen, server, vault, web
from agent.mcp_hub import McpHub, ToolInfo, read_config
from agent.phone import Phones
from agent.settings import Settings
from agent.vault import Vault

from .browser import CHROME, MOBILE, Page, film
from .fake_llama import FakeLlama
from .test_devices import NOTHING, Wire
from .test_screen import EDITOR, Desk

SOUND, PICTURE = 1, 2
# Vor der Seite geladen: merkt sich jedes geoeffnete Mikrofon und jede Verbindung.
SPY = """{
  window.microphones = [];
  const media = navigator.mediaDevices, real = media.getUserMedia.bind(media);
  media.getUserMedia = async (wanted) => {
    const stream = await real(wanted);
    window.microphones.push(...stream.getAudioTracks());
    return stream;
  };
  window.sockets = [];
  window.WebSocket = class extends WebSocket {
    constructor(...all) {
      super(...all);
      sockets.push(this);
    }
  };
}"""
# Die Bruecke, wie die Android-App sie in die Seite legt. `told` ist, was die Seite ihr sagt, `says` spricht fuer die App.
APP = """{
  window.told = [];
  window.NovaApp = { postMessage: (text) => told.push(JSON.parse(text)) };
  window.says = (message) => NovaApp.onmessage({ data: JSON.stringify(message) });
}"""
# Merkt sich jeden Abruf der Seite und wie er ausging.
CALLS = """{
  window.calls = [];
  const real = window.fetch;
  window.fetch = async (path, options) => {
    const answer = await real(path, options);
    calls.push(`${options?.method ?? "GET"} ${path} ${answer.status}`);
    return answer;
  };
}"""
# Die Kameras des Fold7: Ohne Angabe kommt hinten das Ultraweitwinkel, und Namen gibt es erst, waehrend eine offen ist. `filmed` merkt sich, was auf und zu ging.
# Mit `refuse` scheitert das Oeffnen, mit `dry` kommt aus der offenen Kamera nichts mehr, und niemand sagt es. Mit `shy` fehlen die Namen wieder. Jede Kamera
# zeigt hochkant ihre Kennung.
CAMERAS = """{
  const cameras = { a1: 'camera 1, facing front', a3: 'camera 3, facing front', a2: 'camera 2, facing back', a0: 'camera 0, facing back' };
  const media = navigator.mediaDevices, other = media.getUserMedia.bind(media);
  let known = false;
  window.filmed = [];
  window.refuse = "";
  window.dry = false;
  window.shy = false;
  media.enumerateDevices = async () =>
    (known && !shy ? Object.entries(cameras) : [["", ""]]).map(([deviceId, label]) => ({ kind: "videoinput", groupId: "", deviceId, label }));
  media.getUserMedia = async (wanted) => {
    if (!wanted.video) return other(wanted);
    if (refuse) throw new DOMException("", refuse);
    const { deviceId, facingMode } = wanted.video, id = deviceId?.exact ?? (facingMode?.ideal === "user" ? "a1" : "a2");
    const canvas = Object.assign(document.createElement("canvas"), { width: 720, height: 1280 }), pen = canvas.getContext("2d");
    let shade = 0;
    const paint = () => {
      if (dry) return;
      pen.fillStyle = `hsl(200 60% ${30 + (shade++ % 2)}%)`;
      pen.fillRect(0, 0, 720, 1280);
      pen.fillStyle = "white";
      pen.font = "300px sans-serif";
      pen.fillText(id, 200, 700);
      pen.fillRect(0, 0, 720, 40);
      pen.fillRect(0, 1240, 720, 40);
    };
    paint();
    const painting = setInterval(paint, 60), stream = canvas.captureStream(15), [track] = stream.getVideoTracks(), stop = track.stop.bind(track);
    track.getSettings = () => ({ deviceId: id, facingMode: cameras[id].endsWith("back") ? "environment" : "user" });
    track.stop = () => {
      clearInterval(painting);
      if (track.readyState === "live") filmed.push(`${id} zu`);
      stop();
    };
    filmed.push(id);
    known = true;
    return stream;
  };
}"""
# Die Fristen der Seite vergehen zehnmal so schnell. Mit `dead` bekommt kein Abruf mehr eine Antwort, er haengt, bis die Seite ihn aufgibt. Eine Verbindung
# mit `lost` gilt weiter als offen, nur kommt darauf nichts mehr an. `asked` zaehlt, wie oft die Seite fragt, ob am Laptop noch jemand da ist.
DEADLINES = """{
  const later = setTimeout, limit = AbortSignal.timeout.bind(AbortSignal), reach = fetch, { send, addEventListener } = WebSocket.prototype;
  const hang = (signal) => new Promise((_, reject) => signal?.addEventListener("abort", () => reject(signal.reason)));
  window.dead = false;
  window.asked = 0;
  window.setTimeout = (action, delay, ...more) => later(action, delay / 10, ...more);
  AbortSignal.timeout = (delay) => limit(delay / 10);
  window.fetch = (path, options) => (dead ? hang(options?.signal) : reach(path, options));
  WebSocket.prototype.addEventListener = function (type, action) {
    addEventListener.call(this, type, (event) => this.lost || action(event));
  };
  WebSocket.prototype.send = function (data) {
    if (data === '{"type":"alive"}') asked++;
    send.call(this, data);
  };
}"""
STATE = "document.querySelector('#state').value"
FILM = "document.querySelector('#view video')"
OPEN = "(microphones.at(-1)?.readyState === 'live' ? microphones.at(-1).enabled : null)"  # Nimmt es auf? Ohne offenes Mikrofon: null
BAR = "(({ hidden, position }) => (hidden ? null : position))(document.querySelector('#progress'))"  # -1, solange niemand weiss, wie weit es ist
WAIT = "Das Mikrofon ist so lange stumm."
TON = "((line) => (line.checkVisibility() ? line.innerText.replace(/\\s+/g, ' ') : null))(document.querySelector('#sound'))"  # Wer hat den Ton? None: Es steht nicht da.
ALL = ["Sprache", "Vision", "PC Vision", "Agent"]
MODES = [f"#modes label:nth-of-type({number})" for number in (1, 2, 3, 4)]
MENU = "[...document.querySelectorAll('#menu button')].filter((button) => button.checkVisibility()).map((button) => button.innerText)"
LONG = "Das ist wirklich ein schöner Name für einen Hund. Wie alt ist er denn inzwischen?"
CHOICE = "[...document.querySelectorAll('#screens[open] .source')].map((one) => one.innerText.replace(/\\s+/g, ' '))"  # Was zur Auswahl steht
EYES = "((line) => (line.checkVisibility() ? line.textContent : null))(document.querySelector('#eyes'))"  # Durch wessen Kamera Nova sieht. None: Es steht nicht da.
SIGHT = "((line) => (line.checkVisibility() ? line.querySelector('p').textContent : null))(document.querySelector('#sight'))"  # Was Nova sieht. None: Es steht nicht da.
UNSEEN = "Nova sieht deinen Bildschirm noch nicht."
GONE = "Der Laptop ist gerade nicht erreichbar. Das Gespräch wartet so lange. Stumm schalten kannst du in Novas Benachrichtigung."
# Der erste Eintrag, der im Verlauf zu sehen ist, und sein Abstand zum oberen Rand
TOP = """((edge) => {
  const line = [...document.querySelectorAll('#talk > li')].find((one) => one.getBoundingClientRect().bottom > edge);
  return [line.innerText, Math.round(line.getBoundingClientRect().top - edge)];
})(document.querySelector('#scroll').getBoundingClientRect().top)"""
SAID = "[...document.querySelectorAll('#talk .agent:last-child p span')].map((part) => part.textContent)"  # Schon gesprochen, noch nicht gesprochen

# Was im Fenster „MCP-Server“ steht, von einem Server nur der Name
SERVERS = """[...document.querySelectorAll('#server-list :is(h3, .empty p, .empty button), #paste > label, #editor h3')]
  .filter((part) => part.checkVisibility()).map((part) => part.firstChild.data.trim())"""
LOCKED, REFUSED = "Bestätige zuerst mit Fingerabdruck oder PIN.", "Ohne Bestätigung lassen sich MCP-Server am Handy nicht einrichten."
ADD = "Server hinzufügen"
AWAY = "Der Agent antwortet nicht. Versuche es gleich noch einmal."


def photo() -> bytes:
    file = io.BytesIO()
    Image.new("RGB", (320, 180), "teal").save(file, "JPEG")
    return file.getvalue()


def listening_on(entry: Path) -> str:
    """Den Anschluss schreibt Chrome kurz nach dem Start auf. Solange es schreibt, laesst Windows niemanden lesen."""
    try:
        return entry.read_text().partition("\n")[0].strip()
    except OSError:
        return ""


@unittest.skipUnless(Path(CHROME).exists(), "Chrome fehlt")
class Showing(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        folder = cls.enterClassContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        film(video := Path(folder, "kamera.mjpeg"))
        chrome = subprocess.Popen(
            [
                CHROME, "--headless=new", "--mute-audio", "--no-first-run", "--window-size=1280,760", "--remote-debugging-port=0",
                f"--user-data-dir={folder}", "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                f"--use-file-for-fake-video-capture={video}", "about:blank",
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        cls.addClassCleanup(chrome.wait, 10)
        cls.addClassCleanup(chrome.terminate)
        late = time.monotonic() + 20
        while not (port := listening_on(Path(folder, "DevToolsActivePort"))):
            if time.monotonic() > late:
                raise TimeoutError("Chrome startet nicht.")
            time.sleep(0.05)
        cls.debug = f"http://127.0.0.1:{port}/json"

    async def asyncSetUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.enterContext(unittest.mock.patch.object(vault, "write_atomic"))
        self.enterContext(unittest.mock.patch.object(Settings, "save"))
        self.enterContext(unittest.mock.patch.object(mcp_hub, "LOGS", self.folder))  # Ein gleichnamiger Server des Nutzers haette sonst ein leeres Protokoll.
        self.enterContext(unittest.mock.patch("agent.dialog.CLICKS", 0.01))
        self.enterContext(unittest.mock.patch("agent.heat.degrees", lambda: 0.0))  # Sonst wartet ein Auftrag, wenn der Laptop gerade warm ist.
        self.lacks = "Dafür fehlt Node.js auf diesem Laptop."  # Sonst hinge es am Rechner, ob es Novas eigenen Browser gibt.
        self.enterContext(unittest.mock.patch("agent.browser.missing", lambda: self.lacks))
        self.model = FakeLlama(self)
        self.received: list[int] = []  # Art jeder Ton- und Bildnachricht der Seite

    async def show(self, *, phone: tuple[int, int] | None = None, app: bool = False, before=None, spies: str = "", **settings) -> None:
        """Der Agent mit diesen Einstellungen und die Seite dazu, mit `phone` als Seite eines gekoppelten Handys, mit `app` in dessen App.
        `before` geschieht, bevor sie offen ist, `spies` ist JavaScript, das vor ihr laeuft."""
        wire = socket.create_server(("127.0.0.1", 0))
        port = wire.getsockname()[1]
        secret, servers = self.folder / "secrets.json", self.folder / "mcp.json"
        with (
            unittest.mock.patch.object(Settings, "load", lambda: Settings(**settings)),
            unittest.mock.patch.object(server, "Vault", lambda: Vault(secret)),
            unittest.mock.patch.object(server, "McpHub", lambda keys, changed: McpHub(keys, changed, servers)),
            unittest.mock.patch.object(server, "Phones", lambda *values, **more: Phones(*values, **more, folder=self.folder)),  # Sonst laese er die echten.
        ):
            self.agent = agent = server.Agent(port, notes=self.folder / "notizen")
        agent.phones.address = "127.0.0.1"
        with unittest.mock.patch.object(server, "Agent", lambda *_: agent):
            host_app = inside = server.create_app(port)
        if phone:
            device = self.pair("Testhandy", "app" if app else "browser")

            async def host_app(scope, receive, send):
                await inside(scope | {"device": device}, receive, send)

        async def say(text, voice, speed=1.0):
            return np.zeros(480, np.int16)

        self.dialog = dialog = agent.dialog
        self.model.carry(dialog)
        dialog._ears, dialog._speaker, dialog._senses_loaded = unittest.mock.Mock(**{"voice.return_value": 0.0}), SimpleNamespace(say=say), True
        on_binary = agent._on_binary
        agent._on_binary = lambda client, data: (isinstance(client.socket, Wire) or self.received.append(data[0]), on_binary(client, data))
        host = uvicorn.Server(uvicorn.Config(host_app, log_level="error", lifespan="off", ws_per_message_deflate=False))
        serving, beating = asyncio.create_task(host.serve([wire])), asyncio.create_task(dialog.heartbeat())

        async def close():
            beating.cancel()
            await dialog.shutdown()
            for listener in host.servers:
                listener.close()
            serving.cancel()  # Nicht abwarten: Riss eine Verbindung ab, wird asyncio damit unter Windows nie fertig.
            await asyncio.wait([serving])

        self.addAsyncCleanup(close)
        if before:
            await before()
        async with httpx.AsyncClient(trust_env=False, transport=httpx.AsyncHTTPTransport()) as client:
            tab = (await client.put(f"{self.debug}/new?about:blank")).json()
        self.addCleanup(httpx.get, f"{self.debug}/close/{tab['id']}", trust_env=False)
        wire = await websockets.connect(tab["webSocketDebuggerUrl"], max_size=None)
        self.addAsyncCleanup(wire.close)
        self.page = Page(wire)
        for domain in ("Runtime", "Log", "Page"):
            await self.page.call(f"{domain}.enable")
        await self.page.call("Page.addScriptToEvaluateOnNewDocument", source=SPY + (APP if app else "") + spies)
        if phone:
            agent = {"platform": "Android", "platformVersion": "16", "architecture": "", "model": "Testhandy", "mobile": True}
            await self.page.call("Emulation.setUserAgentOverride", userAgent=MOBILE, userAgentMetadata=agent)
            await self.size(*phone)
        self.address = f"http://127.0.0.1:{port}/"
        await self.page.call("Page.navigate", url=self.address)
        await self.see("document.querySelector('[name=voice]')?.options.length > 0")  # Die Stimmen kommen erst mit der Verbindung.

    def pair(self, name: str = "Fold7", kind: str = "app") -> str:
        phones = self.agent.phones
        return phones.pair(phones.new_code()["code"], name, kind=kind, install=name if kind == "app" else "").id

    async def join(self, device: str | None, role: str = "core") -> Wire:
        """Noch ein Geraet ist mit dem Gespraech verbunden. None: der Laptop"""
        wire = Wire(device, role)
        joined = asyncio.create_task(self.agent.connect(wire))

        async def leave() -> None:
            joined.cancel()
            await asyncio.wait([joined])

        self.addAsyncCleanup(leave)
        async with asyncio.timeout(5):
            while not wire.got:
                await asyncio.sleep(0.01)
        return wire

    async def see(self, condition: str) -> None:
        """Warten, bis das auf der Seite gilt"""
        if not await self.page.until(condition, 8):
            shown = await self.page.run("[document.body.dataset.phase, document.querySelector('#state').value, document.querySelector('#detail').textContent, document.querySelector('#notices').innerText]")
            self.fail(f"{condition}\nZu sehen war {shown}")

    async def line(self, text: str) -> None:
        await self.see(f"document.querySelector('#detail').textContent === {json.dumps(text)}")

    async def click(self, selector: str) -> None:
        await self.page.run(f"document.querySelector({json.dumps(selector)}).click()")

    async def mode(self, mode: str) -> None:
        await self.click(f"[name=mode][value={mode}]")

    async def type(self, text: str) -> None:
        await self.page.run(f"document.querySelector('#compose textarea').value = {json.dumps(text)}; document.querySelector('#compose').requestSubmit()")

    async def talk(self) -> None:
        """Das Gespraech laeuft, und der Agent bekommt den Ton des Mikrofons."""
        await self.see("document.body.dataset.phase === 'listening'")
        before = self.received.count(SOUND)
        async with asyncio.timeout(8):
            while self.received.count(SOUND) < before + 5:
                await asyncio.sleep(0.02)
        self.assertTrue(await self.page.run(OPEN))

    async def silence(self, microphone: bool | None = False) -> None:
        """Ab jetzt schickt die Seite weder Ton noch Bilder. `microphone`: offen und stumm, oder bei None zu"""
        before = len(self.received)
        await asyncio.sleep(0.6)
        self.assertEqual((len(self.received) - before, await self.page.run(OPEN)), (0, microphone))

    async def elsewhere(self) -> Wire:
        """Das Gespraech laeuft, und das Fold7 hat den Ton. Die Begruessung ist vorbei."""
        core = await self.join(self.pair())
        core.send("start")
        core.send("mic", on=True, fresh=True)
        await self.see("document.body.dataset.phase === 'listening'")
        return core

    def tool(self, number: str, state: str, text: str = "") -> None:
        """Ein Werkzeug laeuft an und ist gleich darauf in diesem Zustand."""
        call = {"type": "tool", "id": number, "turn": 98, "server": "Feeds", "title": "Artikel lesen", "args": {"beitrag": "1"}}
        self.dialog._send(call | {"state": "running", "text": ""})
        self.dialog._send(call | {"state": state, "text": text})

    async def quiet(self) -> None:
        """Das Modell hat fertig geschrieben, und alles ist beim Geraet mit dem Ton."""
        async with asyncio.timeout(5):
            while not self.dialog._reply.complete:
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)

    async def picture(self, name: str) -> None:
        """Zum Ansehen, nur auf Wunsch: BILDER=ordner"""
        if folder := os.environ.get("BILDER"):
            await self.page.picture(Path(folder, f"{name}.png"))

    # --- Handys

    async def test_the_pairing_page_reads_old_and_new_links(self):
        await self.show()
        for link in ("123456", f"v=2&c=123456&k={'k' * 43}&n=PC"):
            await self.page.call("Page.navigate", url="about:blank")
            await self.page.call("Page.navigate", url=f"{self.address}pair.html#{link}")
            await self.see_on("document.forms[0]?.code.value === '123456' && location.hash === ''")
            await self.see_on("document.querySelector('.problem').textContent !== ''")  # Sie schickt ihn auch gleich ab. Am PC lehnt das der Agent ab.
        await self.page.call("Page.navigate", url="about:blank")
        await self.page.call("Page.navigate", url=f"{self.address}pair.html#v=2&c=12a")
        await self.see_on("document.activeElement === document.forms[0]?.code && document.forms[0].code.value === ''")

    async def see_on(self, condition: str) -> None:
        """Wie `see`, fuer Seiten ohne Zustand"""
        self.assertTrue(await self.page.until(condition, 8), condition)

    async def test_the_list_of_phones_tells_them_apart(self):
        async def before() -> None:
            await self.join(self.pair("Fold7"))
            self.pair("Chrome neu", "browser")
            self.pair("Chrome alt", "browser")
            _, new, old = self.agent.phones.devices
            new.seen, new.since, old.since = datetime(2026, 12, 29, 8, 5), date(2026, 12, 29), date(2026, 12, 28)

        await self.show(before=before)
        await self.click("#open-phones")
        lines = "[...document.querySelectorAll('#phones-list li span')].map((line) => line.textContent)"
        await self.see(f"{lines}.length === 3")
        self.assertEqual(await self.page.run(lines), ["Fold7 App, online", "Chrome neu Browser, zuletzt am 29.12.2026, 08:05", "Chrome alt Browser, gekoppelt am 28.12.2026"])
        await self.click("#forget-browsers")
        self.assertEqual(len(self.agent.phones.devices), 3)  # Erst nachfragen
        await self.click("#forget-browsers")
        await self.see(f"{lines}.length === 1")
        self.assertEqual([device.name for device in self.agent.phones.devices], ["Fold7"])
        self.assertEqual(self.page.problems, [])

    async def test_without_browsers_there_is_nothing_to_forget(self):
        async def before() -> None:
            self.pair("Fold7")

        await self.show(before=before)
        await self.click("#open-phones")
        await self.see("document.querySelectorAll('#phones-list li').length === 1 && document.querySelector('#forget-browsers').hidden")

    async def test_the_page_says_when_a_phone_rings_on_its_own(self):
        """Dann braucht ein Wecker den Laptop nicht mehr. Das steht da, wo er gestellt wird, und beim Beenden. Genannt wird nur, wer es bestaetigt hat und wem
        nichts im Weg steht."""
        await self.show()
        self.dialog.bell._speakers = unittest.mock.AsyncMock(**{"silent.return_value": False})
        core, tablet = await self.join(self.pair()), await self.join(self.pair("Tablet"))
        core.arm({})
        self.dialog.bell.save({"art": "wecker", "text": "", "day": f"{date.today() + timedelta(days=3)}", "time": "07:00"})
        await self.click("#open-reminders")
        await self.click("#reminder-new")
        form = "document.querySelector('#reminders form')"
        await self.page.run(f"{form}.elements.art.value = 'wecker'; {form}.dispatchEvent(new Event('change'))")
        shown = """[document.querySelector('#reminder-hint').checkVisibility(), document.querySelector('#reminder-hint').textContent,
          document.querySelector('#phones-list li span').textContent]"""
        alone = [True, "Damit er klingelt, müssen der Laptop und dieses Programm anbleiben. Der Browser darf zu sein.", "Fold7 App, online"]
        self.assertEqual(await self.page.run(shown), alone)
        core.arm(core.last("plan"))
        await self.see("document.querySelector('#phones-list li span').textContent === 'Fold7 App, online, Wecker gestellt'")
        self.assertEqual((await self.page.run(shown))[:2], [True, "Er klingelt am Laptop und an „Fold7“, dort auch ohne Laptop."])
        core.arm(core.last("plan"), "Die Weckerlautstärke am Handy steht auf 0.")
        await self.see("document.querySelector('#phones-list li span').textContent === 'Fold7 App, online'")
        self.assertEqual(await self.page.run(shown), alone)
        core.arm(core.last("plan"))
        tablet.arm({})
        while not tablet.last("plan"):
            await asyncio.sleep(0.02)
        tablet.arm(tablet.last("plan"))
        await self.see("document.querySelector('#reminder-hint').textContent === 'Er klingelt am Laptop und an „Fold7“ und „Tablet“, dort auch ohne Laptop.'")
        await self.picture("wecker-ueberall")
        await self.click("#quit")
        said = "Solange das Programm aus ist, meldet sich hier nichts, nur an „Fold7“ und „Tablet“. Gestellt ist noch eine Erinnerung."
        await self.see(f"document.querySelector('#notices').innerText.includes({json.dumps(said)})")
        tablet.tear()
        core.tear()
        await self.see("!document.querySelector('#phones-list li span').textContent.includes('online')")
        self.assertEqual((await self.page.run(shown))[:2], alone[:2])
        self.assertEqual(self.page.problems, [])

    # --- In der App

    async def test_the_back_gesture_closes_what_is_open(self):
        await self.show(phone=(400, 900), app=True)
        await self.see("told[0]?.type === 'ready'")
        backs = "told.filter(({ type }) => type === 'back').map(({ open }) => open)"
        self.assertEqual(await self.page.run(backs), [])  # Nichts ist offen: Die Geste gehoert dem System.
        await self.page.run("document.querySelector('#settings').showModal()")
        await self.see(f"{backs}.join() === 'true'")
        await self.page.run("document.querySelector('#picture').showModal()")
        await self.page.run("says({ type: 'back' })")
        self.assertEqual(await self.page.run("[...document.querySelectorAll('dialog[open]')].map(({ id }) => id)"), ["settings"])  # Erst der oberste
        await self.page.run("says({ type: 'back' })")
        await self.see(f"{backs}.join() === 'true,false'")
        await self.page.run("says({ type: 'back' })")  # Kam sie zu spaet, geschieht nichts.
        await self.click("#open-menu")
        await self.see(f"{backs}.join() === 'true,false,true'")
        await self.page.run("says({ type: 'back' })")
        await self.see(f"{backs}.join() === 'true,false,true,false' && document.querySelector(':popover-open') === null")
        self.assertEqual(self.page.problems, [])

    async def test_the_page_says_when_the_app_does_not_fit(self):
        await self.show(phone=(400, 900), app=True)
        said = "document.querySelector('#notices').innerText"
        await self.page.run("says({ type: 'app', api: 2, version: '1.0.0' })")
        self.assertEqual(await self.page.run(said), "")
        await self.page.run("says({ type: 'app', api: 1, version: '0.9.0' })")
        self.assertIn("Installiere die neue Fassung der App.", await self.page.run(said))
        self.assertEqual(await self.page.run("document.querySelector('#notices p').childNodes.length"), 2)  # Nur der Satz und „Schließen“
        await self.page.run("document.querySelector('#notices button').click(); says({ type: 'app', api: 3, version: '2.0.0' })")
        self.assertIn("start.cmd", await self.page.run(said))

    async def test_the_page_says_what_the_phone_took_away(self):
        """Zum Beispiel stellt Android den Akku von selbst zurueck. Die App merkt das, die Seite zeigt es, und ein Tipp fuehrt hin."""
        await self.in_the_app(400, 900)
        said = "[...document.querySelectorAll('#notices span')].map((text) => text.textContent)"
        await self.page.run("says({ type: 'hint', text: '' })")
        self.assertEqual(await self.page.run(said), [])
        await self.page.run("says({ type: 'hint', text: 'Nova fehlt wieder etwas: Akku.' })")
        self.assertEqual(await self.page.run(said), ["Nova fehlt wieder etwas: Akku."])
        self.assertEqual(await self.page.run("[...document.querySelectorAll('#notices button')].map((button) => button.textContent)"), ["Ansehen", "Schließen"])
        self.assertEqual(await self.missed("#notices button", "#notices button + button"), [])
        for name, width, height in (("aussen", 400, 900), ("innen", 750, 830), ("innen-tastatur", 750, 440), ("aussen-quer", 960, 400)):
            await self.size(width, height)
            places = await self.page.run("['#notices p', '#scroll', '#status'].map((name) => document.querySelector(name).getBoundingClientRect()).map(({ top, bottom }) => [top, bottom])")
            self.assertLessEqual(places[0][1], places[1][0], name)  # Ueber dem Gespraech, denn darunter ist Platz fuer die Hand.
            self.assertEqual(await self.missed("#notices button", "#notices button + button"), [])
            await self.fits()
            await self.picture(f"hinweis-{name}")
        await self.size(400, 900)
        await self.page.run("says({ type: 'hint', text: 'Nova fehlt wieder etwas: Mikrofon, Akku.' })")
        self.assertEqual(await self.page.run(said), ["Nova fehlt wieder etwas: Mikrofon, Akku."])  # Der neue ersetzt den alten.
        await self.click("#notices button")
        self.assertEqual(await self.page.run("told.filter(({ type }) => type === 'openSetup')"), [{"type": "openSetup", "reason": "checks"}])
        await self.page.run("says({ type: 'hint', text: '' })")
        self.assertEqual(await self.page.run(said), [])
        self.assertEqual(self.page.problems, [])

    async def test_the_app_knows_it_is_a_phone_even_when_unfolded(self):
        await self.show(app=True)  # Aufgeklappt gestartet, nennt der WebView sich selbst keinen mobilen Browser.
        self.assertEqual(await self.page.run("document.body.dataset.phone"), "")

    async def test_in_the_app_only_the_app_pairs(self):
        """Tippte jemand den Code in diese Seite, stuende das Handy ein zweites Mal in der Liste, als Browser."""
        await self.show(app=True)
        await self.page.call("Page.navigate", url="about:blank")
        await self.page.call("Page.navigate", url=f"{self.address}pair.html#123456")
        await self.see_on("window.told?.length > 0")
        self.assertEqual(await self.page.run("told"), [{"type": "openSetup", "reason": "pairing"}])
        self.assertEqual(await self.page.run("[document.forms[0].code.value, document.forms[0].checkVisibility()]"), ["", False])

    # --- Oberflaeche am Handy

    async def in_the_app(self, width: int, height: int, **settings) -> Wire:
        """In der App auf diesem Handy laeuft ein Gespraech. Den Ton hat ihr Kern."""
        await self.show(phone=(width, height), app=True, **settings)
        core = await self.join(self.agent.phones.devices[0].id)
        core.send("start")
        core.send("mic", on=True, fresh=True)
        await self.see("document.body.dataset.phase === 'listening'")
        return core

    async def cover(self, on: bool) -> None:
        """Etwas anderes liegt vor der App, oder sie kommt wieder nach vorn."""
        hidden = f"Object.defineProperty(document, 'hidden', {{ configurable: true, get: () => {json.dumps(on)} }})"
        await self.page.run(f"{hidden}; document.dispatchEvent(new Event('visibilitychange'))")

    async def look_elsewhere(self, news: int = 1) -> None:
        """Kurz in eine andere App und zurueck. Was unterdessen dazukam, steht da, sobald sich die Ansicht neu aufgebaut hat."""
        nods = "document.querySelectorAll('#talk .nod').length"
        before = await self.page.run(nods)
        await self.cover(True)
        for _ in range(news):
            self.dialog._send({"type": "backchannel", "text": "Mhm."})
        await self.cover(False)
        await self.see(f"{nods} === {before + news}")

    async def missed(self, *selectors: str, least: int = 48) -> list:
        """Was davon ein Finger nicht trifft: verdeckt, abgeschnitten, ueber den Rand hinaus oder kleiner als `least` Pixel"""
        return await self.page.run(f"""{json.dumps(selectors)}.map((selector) => [selector, document.querySelector(selector)]).filter(([, item]) => {{
          const {{ left, top, right, bottom, width, height }} = item.getBoundingClientRect(), spot = document.elementFromPoint(left + width / 2, top + height / 2);
          return !width || Math.min(width, height) < {least} || left < 0 || top < 0 || right > innerWidth || bottom > innerHeight || !(spot === item || item.contains(spot));
        }}).map(([selector, item]) => [selector, JSON.stringify(item.getBoundingClientRect())])""")

    async def size(self, width: int, height: int) -> None:
        await self.page.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=2, mobile=True)

    async def fits(self) -> None:
        self.assertEqual(await self.page.run("[document.documentElement.scrollWidth - innerWidth, document.documentElement.scrollHeight - innerHeight]"), [0, 0])

    async def test_every_mode_is_one_tap_away_on_a_phone(self):
        for name, width, height in (("aussen", 400, 900), ("innen", 750, 830), ("innen-quer", 830, 750), ("schmal", 360, 740)):
            with self.subTest(name):
                await self.in_the_app(width, height, tokens=True)
                self.assertEqual(await self.missed(*MODES, "#mute", "#hush", "#toggle", "#compose textarea", "#compose button"), [])
                self.assertEqual(await self.page.run("[...document.querySelectorAll('#modes b')].map((name) => name.innerText)"), ALL)
                self.assertEqual(await self.page.run("['#mute', '#hush', '#toggle'].map((name) => document.querySelector(name).innerText)"), ["Stumm", "Stopp", "Beenden"])
                await self.fits()
                await self.picture(f"handy-{name}")
                await self.mode("vision")
                await self.see("document.body.dataset.mode === 'vision'")
                self.assertEqual(self.dialog.settings.mode, "vision")
                await self.click("#toggle")
                await self.see("document.body.dataset.phase === 'off'")
                self.assertEqual(await self.missed("#toggle", *MODES), [])
                self.assertEqual(await self.page.run("[document.querySelector('#toggle').innerText, document.querySelector('#mute').checkVisibility()]"), ["Gespräch starten", False])
                self.assertEqual(self.page.problems, [])

    async def test_the_menu_leads_everywhere(self):
        ours = ["Notizbuch", "Erinnerungen", "Feeds", "MCP-Server", "Einstellungen", "App und Ton", "Verlauf löschen"]
        for name, width, height in (("aussen", 400, 900), ("innen", 750, 830)):
            with self.subTest(name):
                await self.in_the_app(width, height)
                self.unlock()
                if name == "aussen":
                    self.assertEqual((await self.page.run(MENU), await self.missed("#open-menu")), ([], []))
                    await self.click("#open-menu")
                else:
                    self.assertFalse(await self.page.run("document.querySelector('#open-menu').checkVisibility()"))
                await self.see(f"{MENU}.length > 0")
                self.assertEqual(await self.page.run(MENU), ours)
                self.assertEqual(await self.missed(*("#" + item for item in ("open-notes", "open-reminders", "open-feeds", "open-servers", "open-settings", "open-app", "forget"))), [])
                await self.picture(f"menue-{name}")
                for button, window in (("open-notes", "notes"), ("open-reminders", "reminders"), ("open-feeds", "feeds"), ("open-servers", "servers"), ("open-settings", "settings")):
                    await self.click(f"#{button}")
                    self.assertEqual(await self.page.run("[...document.querySelectorAll('dialog[open]')].map(({ id }) => id)"), [window])
                    await self.fits()
                    await self.page.run("says({ type: 'back' })")
                    self.assertEqual(await self.page.run("[document.querySelectorAll('dialog[open]').length, document.querySelectorAll(':popover-open').length]"), [0, 0])
                    if name == "aussen":
                        await self.click("#open-menu")
                await self.click("#open-app")
                self.assertTrue(await self.page.run("told.some(({ type }) => type === 'openApp')"))
                if name == "aussen":
                    await self.click("#open-menu")
                await self.click("#forget")
                self.assertEqual(await self.page.run(MENU), [*ours[:-1], "Wirklich löschen?"])
                with unittest.mock.patch.object(self.dialog, "_forget_all", wraps=self.dialog._forget_all) as forget:
                    await self.click("#forget")
                    async with asyncio.timeout(5):
                        while not forget.called:
                            await asyncio.sleep(0.02)
                self.assertEqual(self.page.problems, [])

    async def test_a_browser_on_the_phone_sets_up_neither_servers_nor_the_app(self):
        await self.show(phone=(400, 900))
        await self.click("#open-menu")
        self.assertEqual(await self.page.run(MENU), ["Notizbuch", "Erinnerungen", "Feeds", "Einstellungen", "Verlauf löschen"])
        self.assertEqual(await self.page.run("['microphone', 'speaker', 'camera'].map((name) => document.getElementById(name).checkVisibility())"), [True, False, True])

    async def test_the_page_for_the_pc_stays_as_it_is(self):
        await self.show()
        await self.page.call("Emulation.setDeviceMetricsOverride", width=1280, height=760, deviceScaleFactor=1, mobile=False)
        await self.click("#toggle")
        await self.talk()
        parts = ["#modes", "#notebook", "#bells", "#devices", "#side footer", "#scroll", "#compose", "#track", "#controls"]
        boxes = await self.page.run(f"{json.dumps(parts)}.map((part) => {{ const {{ x, y, width, height }} = document.querySelector(part).getBoundingClientRect(); return [x, y, width, height].map(Math.round); }})")
        for part, (left, top, width, height) in zip(parts, boxes, strict=True):
            self.assertTrue(width and height, part)
            if part in ("#track", "#controls"):
                self.assertGreater(top, 580, part)  # Unten ueber die ganze Breite: links die Spur, rechts der Zustand
                self.assertEqual(left, 0 if part == "#track" else 995, part)
            elif part in ("#scroll", "#compose"):
                self.assertEqual(left, 285, part)
            else:
                self.assertLess(left + width, 286, part)  # Linke Spalte
        self.assertEqual(await self.missed(*MODES, "#open-notes", "#open-settings", "#forget", "#open-phones", "#quit", "#compose textarea", "#state", "#toggle", "#mute", "#hush", least=10), [])
        self.assertEqual(await self.page.run(MENU), ["Notizbuch öffnen", "Erinnerungen öffnen", "Einstellungen", "Verlauf löschen", "Handy verbinden", "Programm beenden"])
        self.assertEqual(await self.page.run("['#toggle', '#mute', '#hush'].map((name) => document.querySelector(name).innerText)"), ["Gespräch beenden", "Stummschalten", "Antwort stoppen"])
        self.assertEqual(await self.page.run("['#open-menu', '#open-app', '#muted'].map((name) => document.querySelector(name).checkVisibility())"), [False, False, False])
        await self.fits()

    async def test_the_version_is_shown(self):
        """Am PC unter den Knoepfen, im Menue kleiner Fenster als letzte Zeile, in der App samt deren eigener"""
        line = "((line) => (line.checkVisibility() ? line.innerText : null))(document.querySelector('#release'))"
        buttons = ("#open-settings", "#forget", "#open-phones", "#quit")
        await self.show()
        for height in (760, 420):
            await self.page.call("Emulation.setDeviceMetricsOverride", width=1280, height=height, deviceScaleFactor=1, mobile=False)
            if height == 760:
                self.assertEqual(await self.page.run(line), f"Nova {__version__}")
                self.assertEqual(await self.missed(*buttons, "#release", least=10), [])
                await self.picture("version-pc")
            await self.fits()
        for name, width, height in (("aussen", 400, 900), ("innen", 750, 830)):
            with self.subTest(name):
                await self.in_the_app(width, height)
                if name == "aussen":
                    self.assertIsNone(await self.page.run(line))
                    await self.click("#open-menu")
                await self.see(f"{line} === 'Nova {__version__}'")
                await self.page.run("says({ type: 'app', api: 2, version: '1.2.3' })")
                self.assertEqual(await self.page.run(line), f"Nova {__version__} · App 1.2.3")
                self.assertEqual(await self.missed("#forget", "#open-app"), [])
                self.assertEqual(await self.missed("#release", least=10), [])
                below = "Math.round(document.querySelector('#release').getBoundingClientRect().top - document.querySelector('#forget').getBoundingClientRect().bottom)"
                self.assertGreaterEqual(await self.page.run(below), 0)
                await self.picture(f"version-{name}")

    async def test_an_older_agent_names_no_version(self):
        hello = server.Agent._hello

        def older(agent, client):
            return {name: value for name, value in hello(agent, client).items() if name != "release"}

        with unittest.mock.patch.object(server.Agent, "_hello", older):
            await self.show(phone=(400, 900), app=True)
            await self.page.run("says({ type: 'app', api: 2, version: '1.2.3' })")
            self.assertEqual(await self.page.run("document.querySelector('#release').textContent"), "")
        self.assertEqual(self.page.problems, [])

    async def test_mute_is_not_to_be_missed_on_a_phone(self):
        core = await self.in_the_app(400, 900)
        sign, color = "document.querySelector('#muted').checkVisibility()", "getComputedStyle(document.querySelector('#mute')).backgroundColor"
        before = await self.page.run(color)
        self.assertFalse(await self.page.run(sign))
        await self.click("#mute")
        async with asyncio.timeout(5):
            while core.last("mute") != {"type": "mute", "on": True}:
                await asyncio.sleep(0.02)
        core.send("mic", on=False)
        await self.see(sign)
        self.assertEqual((await self.page.run("document.querySelector('#muted').innerText"), await self.missed("#muted", least=10)), ("Stumm", []))
        self.assertNotEqual(await self.page.run(color), before)
        await self.picture("handy-stumm")
        core.send("mic", on=True)
        await self.see(f"!{sign} && {color} === {json.dumps(before)}")

    async def test_the_text_of_the_talk_is_large_enough_on_a_phone(self):
        core = await self.in_the_app(400, 900)
        self.model.answers = [LONG]
        core.send("text", text="Mein Hund heißt Bodo.")
        self.dialog._desk._put({"type": "confirm", "id": "c1", "server": "Kalender", "title": "Löschen", "args": {"tag": "morgen"}, "destructive": True})
        self.tool("t1", "background")
        self.dialog._send({"type": "backchannel", "text": "Mhm."})
        self.dialog._send({"type": "note", "id": "n1", "state": "done", "text": "Zwei Punkte notiert", "topic": {"id": "umbau", "title": "Umbau"}, "file": None})
        await self.see("['.ask button.main', '.nod', '.note', '.tool', '.you'].every((part) => document.querySelector(`#talk ${part}`))")
        small = """[...document.querySelectorAll('#talk *')].filter((item) => item.checkVisibility() && [...item.childNodes].some((node) => node.nodeType === 3 && node.data.trim())
          && parseFloat(getComputedStyle(item).fontSize) < 16).map((item) => item.outerHTML.slice(0, 80))"""
        self.assertEqual(await self.page.run(small), [])
        await self.picture("handy-freigabe")
        self.assertEqual(await self.missed("#talk .ask button.main", "#talk .ask button:not(.main)", "#talk .tool button"), [])
        await self.fits()

    async def test_the_dialogs_are_made_for_fingers_as_well(self):
        for width in (400, 360):
            await self.in_the_app(width, 760)
            self.unlock()
            for name in ("notes", "reminders", "servers", "settings"):
                with self.subTest(name, width=width):
                    await self.click("#open-menu")
                    await self.click(f"#open-{name}")
                    await self.see(f"document.querySelector('#{name}').open")
                    if name == "reminders":
                        await self.click("#reminder-new")
                    await self.picture(f"dialog-{name}-{width}")
                    small = f"""[...document.querySelectorAll('#{name} :is(button, select, textarea, summary, label.check, input:not([type="checkbox"]))')]
                      .filter((item) => item.checkVisibility() && item.offsetHeight < 48).map((item) => `${{item.name || item.innerText}}: ${{item.offsetHeight}}`)"""
                    self.assertEqual(await self.page.run(small), [])
                    self.assertEqual(await self.page.run(f"document.querySelector('#{name}').scrollWidth - document.querySelector('#{name}').clientWidth"), 0)
                    await self.click(f"#{name} [data-close]")

    async def test_the_speakers_at_the_pc_can_be_chosen_on_a_phone(self):
        await self.show(phone=(400, 900), app=True)
        self.dialog.bell._speakers = unittest.mock.AsyncMock(**{"names.return_value": ["Lautsprecher (Realtek)"]})
        await self.click("#open-settings")
        names = "((list) => (list.checkVisibility() ? [...list.options].map((option) => option.text) : []))(document.querySelector('[name=bell_device]'))"
        await self.see(f"{names}.length > 0")
        self.assertEqual(await self.page.run(names), ["Standardgerät von Windows", "Lautsprecher (Realtek)"])
        await self.page.run("document.querySelector('[name=bell_device]').scrollIntoView({ block: 'center' })")
        await self.picture("handy-lautsprecher")

    async def test_the_keyboard_leaves_room_for_the_talk(self):
        for name, width, height in (("aussen", 400, 520), ("innen", 750, 500), ("innen-quer", 830, 420), ("aussen-quer", 920, 190)):
            with self.subTest(name):
                await self.in_the_app(width, height, tokens=True)
                self.assertEqual(await self.missed("#compose textarea", "#compose button", "#mute", "#toggle"), [])
                self.assertGreater(await self.page.run("document.querySelector('#scroll').clientHeight"), 100)
                await self.fits()
                await self.picture(f"tastatur-{name}")

    async def test_the_end_of_the_talk_stays_in_view_when_the_keyboard_opens(self):
        await self.in_the_app(400, 900)
        for _ in range(9):
            self.dialog._send({"type": "backchannel", "text": "Mhm."})
        await self.see("document.querySelectorAll('#talk .nod').length === 9")
        rest = "(({ scrollHeight, scrollTop, clientHeight }) => Math.round(scrollHeight - scrollTop - clientHeight))(document.querySelector('#scroll'))"
        smaller = """document.querySelector('#scroll').style.maxHeight = '%dpx';
          sockets.at(-1).dispatchEvent(new MessageEvent('message', { data: '{"type":"level"}' }))"""  # Im Gespraech kommt fast immer gerade eine Nachricht an.
        await self.page.run(smaller % 200)
        await self.see(f"{rest} < 2 && document.querySelector('#latest').hidden")
        await self.page.run("document.querySelector('#scroll').scrollTop = 0")
        await self.see("!document.querySelector('#latest').hidden")
        await self.page.run(smaller % 150)
        await asyncio.sleep(0.3)
        self.assertEqual(await self.page.run("document.querySelector('#scroll').scrollTop"), 0, "Wer nachliest, bleibt dort.")

    async def test_an_open_menu_does_not_get_in_the_way_when_the_phone_unfolds(self):
        await self.in_the_app(400, 900)
        await self.click("#open-menu")
        await self.see(f"{MENU}.length === 7")
        await self.size(750, 830)
        await self.see("document.querySelector(':popover-open') === null")
        self.assertEqual((await self.page.run(MENU + ".length"), await self.missed(*MODES, "#open-notes")), (7, []))

    async def test_the_app_rests_while_it_is_covered(self):
        core = await self.in_the_app(400, 900)
        device = self.agent.phones.devices[0].id
        self.assertIsNotNone(self.agent.clients.find(device, "view"))
        await self.cover(True)
        async with asyncio.timeout(5):
            while self.agent.clients.find(device, "view"):
                await asyncio.sleep(0.02)
        self.model.answers = ["Rom."]
        core.send("text", text="Was ist die Hauptstadt von Italien?")
        async with asyncio.timeout(5):
            while core.last("agent_end") is None or core.last("agent_end")["text"] != "Rom.":
                await asyncio.sleep(0.02)
        await asyncio.sleep(2)  # Von selbst kommt sie nicht wieder.
        self.assertEqual((self.agent.clients.find(device, "view"), self.dialog.running), (None, True))
        self.assertIsNone(await self.page.run("document.querySelector('#talk .you')"))
        await self.cover(False)
        await self.see("document.querySelector('#talk .you')?.innerText === 'Was ist die Hauptstadt von Italien?' && document.querySelector('#talk .agent:last-child').innerText === 'Rom.'")
        self.assertEqual(self.page.problems, [])

    async def test_a_dead_line_is_noticed(self):
        """Der Laptop ist eingeschlafen oder ohne Netz, und das sagt niemand. Sonst staende hier weiter „Hört zu“, und jeder Knopf ginge ins Leere."""
        await self.in_the_app(400, 900, spies=DEADLINES)
        await self.page.run("dead = sockets.at(-1).lost = true")
        await self.line(GONE)
        self.assertEqual(await self.page.run("[document.body.dataset.phase, document.querySelector('#toggle').innerText]"), ["offline", "Neu verbinden"])
        await self.page.run("dead = false")
        await self.see("document.body.dataset.phase === 'listening'")
        self.assertEqual((await self.page.run("sockets.length"), self.page.problems), (2, []))

    async def test_a_quiet_line_is_not_a_dead_one(self):
        """Ohne Gespraech kommt oft lange nichts. Dann fragt die App nach, aber nur, solange sie zu sehen ist. Ein Browser fragt nie."""
        for app in (True, False):
            with self.subTest(app=app):
                await self.show(phone=(400, 900), app=app, spies=DEADLINES)
                await asyncio.sleep(2.5)
                asked = await self.page.run("asked")
                self.assertEqual((asked > 1, await self.page.run("[sockets.length, document.body.dataset.phase]")), (app, [1, "off"]))
                if app:
                    await self.cover(True)
                    asked = await self.page.run("asked")
                    await asyncio.sleep(2)
                    self.assertEqual(await self.page.run("[asked, sockets.length]"), [asked, 1])

    async def test_a_short_silence_is_waited_out(self):
        """Nova steht manchmal selbst einige Sekunden. Dafuer muss sich niemand neu verbinden."""
        await self.in_the_app(400, 900, spies=DEADLINES)
        await self.page.run("""(async (line) => {
          const pause = (time) => new Promise((go) => setTimeout(go, time));
          line.lost = true;
          asked = 0;
          while (!asked) await pause(100);
          await pause(5000);
          line.lost = false;
        })(sockets.at(-1))""")
        self.dialog._send({"type": "backchannel", "text": "Mhm."})
        await self.see("document.querySelectorAll('#talk .nod').length === 1")
        self.assertEqual(await self.page.run("[sockets.length, document.body.dataset.phase]"), [1, "listening"])

    async def test_a_slow_line_is_not_a_dead_one(self):
        """Der erste Stand ist eine einzige grosse Nachricht, und erst ihr letztes Byte zaehlt. Neu verbunden finge sie immer wieder von vorn an."""
        async def before() -> None:
            deliver = self.agent._deliver

            async def late(client) -> None:
                await asyncio.sleep(3)
                await deliver(client)

            self.agent._deliver = late

        await self.show(phone=(400, 900), app=True, before=before, spies=DEADLINES)
        self.assertEqual(await self.page.run("[sockets.length, document.body.dataset.phase]"), [1, "off"])

    async def test_a_large_topic_gets_through_a_slow_line(self):
        """Solange etwas ankommt oder hinausgeht, bricht es niemand ab. Hier sind es fuer die Seite rund 3 kB in der Sekunde."""
        await self.show(phone=(400, 900), app=True, spies=DEADLINES)
        topic = self.dialog.secretary.book.open("Umbau")[0]
        topic.rewrite("\n".join(f"- Punkt {number}: Holz bestellen und die Rechnung ablegen" for number in range(400)), "")
        self.dialog.secretary.changed()
        await self.click("#open-notes")
        await self.see("document.querySelectorAll('.topics button').length === 1")
        await self.page.call("Network.enable")
        await self.page.call("Network.emulateNetworkConditions", offline=False, latency=0, downloadThroughput=30000, uploadThroughput=30000)
        await self.click(".topics button")
        problem = "document.querySelector('#notes .problem').textContent"
        await self.see(f"document.querySelectorAll('.points li').length === 400 || {problem}")
        self.assertEqual(await self.page.run(problem), "")
        await self.click("#notes-body .row button")
        await self.page.run("document.querySelector('#notes textarea').value += '\\n- Fertig'")
        await self.click("#notes .main")
        await self.see(f"document.querySelectorAll('.points li').length === 401 || {problem}")
        self.assertEqual((await self.page.run(problem), topic.current()[-1].text), ("", "Fertig"))

    async def test_a_screen_reader_hears_whether_the_microphone_is_open(self):
        """Am Handy steht auf dem Knopf immer nur „Stumm“, den Unterschied macht dort allein die Farbe."""
        core = await self.in_the_app(400, 900)
        for on, name in ((False, "Stumm aufheben"), (True, "Stummschalten")):
            core.send("mic", on=on)
            await self.see(f"document.querySelector('#mute').ariaLabel === '{name}'")

    async def test_the_app_says_when_its_microphone_stays_shut(self):
        """Eine andere App nimmt gerade auf, oder das Recht fehlt. Dann bleibt der Kern stumm, und am Knopf bewegte sich beim Druecken nichts."""
        stuck = "document.querySelector('#notices').innerText.includes('Das Mikrofon geht gerade nicht auf. Warum, steht in Novas Benachrichtigung.')"
        core = await self.in_the_app(400, 900, spies=DEADLINES)
        core.send("mic", on=False)
        await self.see("'muted' in document.body.dataset")
        await self.click("#mute")
        await self.see(stuck)
        core.send("mic", on=True)
        await self.see(f"!{stuck}")
        core.send("mic", on=False)
        await self.see("'muted' in document.body.dataset")
        await self.click("#mute")
        core.send("mic", on=True)
        await self.see("!('muted' in document.body.dataset)")
        core.send("mic", on=False)  # Es ging auf, und der Nutzer schaltete gleich wieder stumm.
        await asyncio.sleep(0.8)
        self.assertFalse(await self.page.run(stuck))

        await self.show(spies=DEADLINES)
        core = await self.elsewhere()
        core.send("mic", on=False)
        await self.see("'muted' in document.body.dataset")
        await self.click("#mute")
        await asyncio.sleep(0.8)
        self.assertFalse(await self.page.run(stuck))  # Am PC gibt es diese Benachrichtigung nicht.

    async def test_a_waiting_talk_ends_without_the_laptop(self):
        """Ohne diesen Knopf wartete es bis zu einem Tag, und so lange gehoerte die Taste am Headset Nova."""
        await self.in_the_app(411, 900, spies=DEADLINES)
        end = "document.querySelector('#end').checkVisibility()"
        self.assertFalse(await self.page.run(end))
        await self.page.run("window.fetch = () => Promise.reject(new TypeError('weg')); sockets.at(-1).close()")
        await self.line(GONE)
        self.assertEqual(await self.page.run("['#toggle', '#end'].map((name) => document.querySelector(name).innerText)"), ["Neu verbinden", "Beenden"])
        for width, height in ((411, 900), (360, 740), (411, 520), (750, 830), (900, 1000), (960, 411)):
            with self.subTest(width=width, height=height):
                await self.size(width, height)
                self.assertEqual(await self.missed("#toggle", "#end", *MODES, "#compose textarea"), [])
                await self.fits()
                await self.picture(f"wartet-{width}-{height}")
        refuse = "window.fetch = async () => new Response(); window.WebSocket = class extends WebSocket { constructor() { super('ws://127.0.0.1:1/'); } }"
        await self.page.run(refuse)
        await self.see("sockets.length > 2")
        await self.line(GONE)  # Der erste Versuch kam weiter und scheiterte dann doch. Das Gespraech wartet noch immer.
        self.assertEqual(await self.page.run(f"[{end}, told.filter(({{ type }}) => type === 'end')]"), [True, []])
        await self.click("#end")
        await self.line("Der Laptop ist nicht erreichbar. Ist er an, und läuft Nova?")
        self.assertEqual(await self.page.run(f"[{end}, told.filter(({{ type }}) => type === 'end')]"), [False, [{"type": "end"}]])

    async def test_what_did_not_get_out_stays_in_the_field(self):
        """Kommt die App wieder nach vorn, steht dort noch der Stand von vorhin, waehrend sie sich erst verbindet."""
        await self.in_the_app(400, 900)
        await self.page.run("{ const reach = fetch; window.fetch = (...all) => new Promise((go) => setTimeout(() => go(reach(...all)), 700)); }")
        await self.cover(True)
        await self.cover(False)
        question, field = "Was ist die Hauptstadt von Italien?", "document.querySelector('#compose textarea').value"
        await self.type(question)
        self.assertEqual(await self.page.run(f"[document.body.dataset.phase, sockets.length, {field}]"), ["listening", 1, question])
        await self.see("sockets.at(-1).readyState === WebSocket.OPEN")
        self.model.answers = ["Rom."]
        await self.page.run("document.querySelector('#compose').requestSubmit()")
        await self.see("document.querySelector('#talk .agent:last-child')?.innerText === 'Rom.'")
        said = "[...document.querySelectorAll('#talk .you')].map((line) => line.innerText)"
        self.assertEqual((await self.page.run(f"[{said}, {field}]"), len(self.model.asked)), ([[question], ""], 1))

    async def test_a_half_filled_form_outlives_a_look_elsewhere(self):
        """Nach einem Neustart zaehlt Nova ihre Fragen wieder von vorn. Unter einer anderen duerfen die Angaben nie stehen."""
        await self.in_the_app(400, 900)
        fields = [{"name": "anlass", "label": "Anlass", "kind": "text", "required": True}]
        question = {"type": "form", "id": "f1", "server": "Kalender", "message": "Welcher Termin?", "fields": fields, "url": ""}
        form = "((form) => form && [form.querySelector('p').textContent, form.elements.anlass.value])(document.querySelector('#talk form'))"
        fill = "document.querySelector('#talk form').elements.anlass.value = 'Zahnarzt'"
        self.dialog._desk._put(question)
        await self.see(form)
        await self.page.run(fill)
        await self.look_elsewhere()
        self.assertEqual(await self.page.run(form), ["Kalender fragt: Welcher Termin?", "Zahnarzt"])
        question["message"] = "Welcher Gast?"
        await self.look_elsewhere()
        self.assertEqual(await self.page.run(form), ["Kalender fragt: Welcher Gast?", ""])
        await self.page.run(fill)
        await self.look_elsewhere()
        self.assertEqual(await self.page.run(form), ["Kalender fragt: Welcher Gast?", "Zahnarzt"])
        self.dialog._send({"type": "form_end", "id": "f1"})
        await self.see(f"{form} === null")

    async def test_who_reads_further_up_is_still_there_afterwards(self):
        """Die Seite bekommt nur die letzten 400 Eintraege. Bei jedem, der Nova taeglich benutzt, fallen deshalb oben welche weg."""
        async def before() -> None:
            for turn in range(450):
                self.dialog._send({"type": "user_final", "turn": turn, "text": f"Satz {turn}", "frame": None, "typed": False})

        await self.in_the_app(400, 900, before=before)
        shown = "[document.querySelector('#scroll').scrollTop, document.querySelector('#latest').hidden]"
        rest = "((scroll) => scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight)(document.querySelector('#scroll'))"
        await self.page.run("document.querySelector('#scroll').scrollTop = 9000")
        await self.see("!document.querySelector('#latest').hidden")
        place = await self.page.run(TOP)
        await self.look_elsewhere(30)
        self.assertEqual((await self.page.run(TOP), (await self.page.run(shown))[1]), (place, False))
        await self.click("#latest")
        await self.look_elsewhere()
        self.assertLess(await self.page.run(rest), 2)  # Wer am Ende war, sieht gleich, was dazukam.
        self.assertTrue((await self.page.run(shown))[1])
        await self.page.run("document.querySelector('#scroll').scrollTop = 0")
        await self.see("!document.querySelector('#latest').hidden")
        await self.look_elsewhere()
        self.assertEqual(await self.page.run(shown), [0, False])  # Was dort stand, gibt es nicht mehr.

    async def test_after_forgetting_there_is_nothing_to_catch_up_on(self):
        """Von ganz oben aus rollt beim Loeschen nichts. „Zum Neuesten“ blieb stehen, und neue Saetze entstanden unter dem Rand."""
        await self.in_the_app(400, 900)
        for place in (120, 0):
            with self.subTest(place=place):
                for _ in range(40):
                    self.dialog._send({"type": "backchannel", "text": "Mhm."})
                await self.see("document.querySelectorAll('#talk .nod').length === 40")
                await self.page.run(f"document.querySelector('#scroll').scrollTop = {place}")
                await self.see("!document.querySelector('#latest').hidden")
                self.dialog._send({"type": "cleared"})
                await self.see("document.querySelector('#latest').hidden && !document.querySelector('#talk .nod')")

    async def test_no_window_waits_for_an_answer_forever(self):
        """„Speichern“ stand sonst ohne ein Wort da."""
        self.windows()
        await self.show(phone=(400, 900), app=True, spies=DEADLINES)
        self.dialog.secretary.book.open("Umbau")
        self.dialog.secretary.changed()
        await self.click("#open-reminders")
        await self.click("#reminder-new")
        write = "dead = true; (({ form }) => form.requestSubmit(form.querySelector('.main')))(Object.assign(document.querySelector('%s'), { value: '%s' }))"
        await self.page.run(write % ("#reminders [name=text]", "Tee"))
        await self.see("document.querySelector('#reminders .problem').textContent === 'Der Agent antwortet nicht.'")
        self.assertEqual(await self.page.run("document.querySelector('#reminders [name=text]').value"), "Tee")  # Noch einmal tippen muss es niemand.
        await self.page.run("dead = false; document.querySelector('#reminders').close()")
        await self.click("#open-notes")
        await self.click(".topics button")
        await self.see("document.querySelector('#notes-body .row button')?.innerText === 'Bearbeiten'")
        await self.click("#notes-body .row button")
        await self.page.run(write % ("#notes textarea", "- Holz bestellen"))
        await self.see("document.querySelector('#notes .problem').textContent === 'Der Agent antwortet nicht.'")
        self.assertEqual(await self.page.run("document.querySelector('#notes textarea').value"), "- Holz bestellen")
        await self.page.run("document.querySelector('#notes').close()")
        await self.mode("screen")
        await self.see("document.querySelector('#sources .problem')?.textContent.startsWith('Vom PC kommt gerade keine Antwort.')")
        self.assertEqual(self.page.problems, [])

    async def test_no_window_answers_in_english(self):
        """Chrome sagt zu einem beendeten Nova nur „Failed to fetch“."""
        await self.show()
        await self.page.run("window.fetch = () => Promise.reject(new TypeError('Failed to fetch'))")
        await self.page.run("{ const form = document.querySelector('#paste'); form.elements.text.value = 'npx -y paket'; form.requestSubmit(); }")
        await self.click("#open-phones")
        for window in ("#paste", "#phones"):
            with self.subTest(window):
                await self.see(problem := f"document.querySelector('{window} .problem').textContent")
                self.assertRegex(await self.page.run(problem), r"^Der Agent antwortet nicht\.")

    async def test_a_covered_app_says_so_when_the_laptop_is_gone_meanwhile(self):
        await self.in_the_app(400, 900)
        await self.cover(True)
        await self.page.run("window.fetch = () => Promise.reject(new TypeError('weg'))")
        await self.cover(False)
        await self.line(GONE)
        self.assertEqual(await self.page.run("[document.body.dataset.phase, document.querySelector('#toggle').innerText]"), ["offline", "Neu verbinden"])

    async def test_without_a_talk_the_app_asks_to_look_after_the_laptop(self):
        await self.show(phone=(400, 900), app=True)
        await self.page.run("window.fetch = () => Promise.reject(new TypeError('weg')); sockets.at(-1).close()")
        await self.line("Der Laptop ist nicht erreichbar. Ist er an, und läuft Nova?")

    # --- MCP-Server und Dateien in der App. Fingerabdruck und Dateien des Handys gibt es hier nicht, `says` antwortet an deren Stelle.

    def unlock(self, on: bool = True) -> None:
        """Dieses Handy hat sich gerade ausgewiesen, oder die zehn Minuten sind um."""
        phones = self.agent.phones
        phones._locks[phones.devices[0].id].open_until = time.monotonic() + 600 if on else 0

    async def asked(self, kind: str, times: int = 1) -> dict:
        """Genau so oft hat die Seite die App darum gebeten. Liefert die letzte Bitte."""
        wishes = f"told.filter(({{ type }}) => type === {json.dumps(kind)})"
        await self.see(f"{wishes}.length >= {times}")
        found = await self.page.run(wishes)
        self.assertEqual(len(found), times, found)
        return found[-1]

    async def says(self, kind: str, **fields) -> None:
        await self.page.run(f"says({json.dumps({'type': kind, **fields})})")

    async def called(self, *calls: str) -> None:
        """Genau das hat die Seite seit dem letzten Mal ueber MCP-Server erfragt."""
        since = "calls.filter((call) => call.includes('/api/mcp'))"
        await self.see(f"{since}.length >= {len(calls)}")
        self.assertEqual(await self.page.run(since), list(calls))
        await self.page.run("calls.length = 0")

    async def with_servers(self, *entries: dict, app: bool = True) -> None:
        """Am PC sind diese MCP-Server eingerichtet, laufen aber nicht. Offen ist die Seite der App am aeusseren Display oder die am PC."""
        (self.folder / "mcp.json").unlink(missing_ok=True)
        await self.show(phone=(360, 780) if app else None, app=app, spies=CALLS)
        for entry in entries or ({},):
            entry = {"name": "Kalender", "transport": "stdio", "command": "C:/geheim/server.exe", "enabled": False} | entry
            await self.agent.hub.save_server(read_config(entry))
        await self.see(f"document.querySelectorAll('#services li').length === {len(entries) or 1}")

    async def press(self, label: str, where: str = "#servers") -> None:
        button = f"[...document.querySelectorAll('{where} button')].find((button) => button.checkVisibility() && button.innerText === {json.dumps(label)})"
        await self.see(f"{button} !== undefined")
        await self.page.run(f"{button}.click()")

    async def shows(self, *parts: str) -> None:
        """Genau das steht im Fenster „MCP-Server“."""
        if not await self.page.until(f"JSON.stringify({SERVERS}) === JSON.stringify({json.dumps(parts)})", 8):
            self.assertEqual(await self.page.run(SERVERS), list(parts))

    async def form(self) -> list[str]:
        return await self.page.run("(({ elements }) => [elements.name.value, elements.command.value])(document.querySelector('#editor'))")

    async def shut(self) -> None:
        """Chrome meldet der Seite erst ein wenig spaeter, dass das Fenster zu ist. Erst dann hat es alles vergessen."""
        await self.click("#servers [data-close]")
        await self.see("document.querySelector('#server-list').childNodes.length === 0")

    async def hold(self, which: str) -> None:
        """Antworten auf solche Abrufe bleiben liegen, bis `late[0]()` sie weiterreicht."""
        await self.page.run(f"""window.reach = fetch; window.late = [];
          window.fetch = async (path, options) => {{
            const answer = await reach(path, options);
            if ({which}) await new Promise((go) => late.push(go));
            return answer;
          }}""")

    def surprises(self) -> list[str]:
        """Was in der Konsole nicht stehen soll. Dass etwas verschlossen war, meldet Chrome dort jedes Mal von selbst."""
        return [problem for problem in self.page.problems if "423" not in problem]

    async def test_the_app_asks_before_it_shows_the_servers(self):
        await self.with_servers()
        await self.click("#open-servers")
        wish = await self.asked("unlock")
        self.assertEqual(wish, {"type": "unlock", "n": wish["n"]})
        await self.shows(LOCKED, "Freischalten")
        self.assertEqual(await self.missed("#server-list button"), [])
        await self.picture("server-verschlossen")
        await self.says("unlocked", n=wish["n"], ok=False, error=REFUSED)
        await self.shows(LOCKED, REFUSED, "Freischalten")
        await self.picture("server-abgelehnt")
        await self.called("GET /api/mcp 423")
        self.agent._on_mcp()  # Am PC aendert sich etwas. Deshalb wird niemand noch einmal gefragt, und der Satz bleibt stehen.
        await self.called("GET /api/mcp 423")
        await self.shows(LOCKED, REFUSED, "Freischalten")
        await self.asked("unlock")
        await self.press("Freischalten")
        again = await self.asked("unlock", 2)
        await self.shows(LOCKED, "Freischalten")
        self.assertNotEqual(again["n"], wish["n"])
        await self.says("unlocked", n=wish["n"], ok=True)  # Auf die alte Frage ist die Antwort laengst da.
        await self.shows(LOCKED, "Freischalten")
        self.unlock()
        await self.says("unlocked", n=again["n"], ok=True)
        await self.shows("Kalender", ADD)
        await self.called("GET /api/mcp 200")
        self.assertEqual(self.surprises(), [])

    async def test_a_closed_window_forgets_the_servers(self):
        await self.with_servers()
        self.unlock()
        await self.click("#open-servers")
        await self.shows("Kalender", ADD)
        await self.press("Bearbeiten")
        await self.shows("„Kalender“ bearbeiten")
        await self.shut()
        kept = "document.querySelector('#servers').innerHTML + [...document.querySelectorAll('#servers :is(input, textarea)')].map(({ value }) => value)"
        self.assertNotRegex(await self.page.run(kept), "Kalender|geheim")
        await self.called("GET /api/mcp 200")
        self.agent.hub.connections["Kalender"]._set("error", "C:/geheim/server.exe fehlt")
        await self.see("document.querySelector('#services li').dataset.state === 'error'")
        self.assertNotRegex(await self.page.run("document.body.innerHTML"), "geheim")  # Auch die linke Spalte kennt nur die gekuerzte Liste.
        await self.click("#open-servers")
        await self.shows("Kalender", ADD)
        await self.called("GET /api/mcp 200")  # Solange das Fenster zu war, hat die Seite nichts geholt.
        self.unlock(False)
        await self.shut()
        await self.click("#open-servers")
        await self.asked("unlock")
        await self.shows(LOCKED, "Freischalten")
        self.assertEqual(self.surprises(), [])

    async def test_the_pin_covers_the_app_and_the_list_comes_nevertheless(self):
        """Die Abfrage der PIN liegt vor der App. Danach verbindet sich die Seite neu und bekommt zuerst wieder die gekuerzte Liste."""
        for name in ("vorher", "nachher"):
            with self.subTest(antwort=name):
                await self.with_servers()
                await self.click("#open-servers")
                wish = await self.asked("unlock")
                await self.cover(True)
                if name == "vorher":
                    self.unlock()
                    await self.says("unlocked", n=wish["n"], ok=True)
                await self.cover(False)
                await self.see("sockets.length === 2 && document.body.dataset.phase === 'off'")
                if name == "nachher":
                    await self.shows(LOCKED, "Freischalten")
                    self.unlock()
                    await self.says("unlocked", n=wish["n"], ok=True)
                await self.shows("Kalender", ADD)
                await self.asked("unlock")
                self.assertEqual(self.surprises(), [])

    async def test_the_short_list_never_replaces_the_whole_one(self):
        """Ueber die Verbindung kommt am Handy nur eine gekuerzte Liste. Damit liesse sich nichts bearbeiten, und die Einzelheiten waeren weg."""
        await self.with_servers()
        self.unlock()
        await self.click("#open-servers")
        await self.shows("Kalender", ADD)
        await self.press("Protokoll")
        await self.see("document.querySelector('#server-list pre') !== null")
        await self.page.run("calls.length = 0")
        self.agent.hub.connections["Kalender"]._set("error", "C:/geheim/server.exe fehlt")
        await self.see("document.querySelector('#server-list .summary').innerText === 'C:/geheim/server.exe fehlt'")
        self.assertEqual(await self.page.run("document.querySelector('#server-list pre').innerText"), "Das Protokoll ist leer.")
        self.assertEqual(await self.page.run("document.querySelector('#services li span').title"), "Einzelheiten stehen am PC.")
        await self.called("GET /api/mcp 200")
        await self.press("Bearbeiten")
        self.assertEqual(await self.form(), ["Kalender", "C:/geheim/server.exe"])
        self.assertIn("mit deinen Rechten auf dem PC läuft", await self.page.run("document.querySelector('#editor .warning').innerText"))
        await self.page.run("document.querySelector('#editor').elements.name.value = 'Termine'")
        self.agent._on_mcp()
        await self.called("GET /api/mcp 200")
        await self.shows("„Kalender“ bearbeiten")
        self.assertEqual(await self.form(), ["Termine", "C:/geheim/server.exe"])  # Das offene Formular bleibt, wie es ist.
        await self.press("Speichern und verbinden")
        await self.shows("Termine", ADD)
        self.assertEqual(self.agent.hub.connections["Termine"].config.command, "C:/geheim/server.exe")
        self.assertEqual(await self.page.run("told.filter(({ type }) => type === 'unlock')"), [])
        self.assertEqual(self.page.problems, [])

    async def test_the_time_may_run_out_while_editing(self):
        await self.with_servers()
        self.unlock()
        await self.click("#open-servers")
        await self.press("Bearbeiten")
        await self.page.run("document.querySelector('#editor').elements.name.value = 'Termine'; calls.length = 0")
        self.unlock(False)
        self.agent._on_mcp()
        await self.called("GET /api/mcp 423")
        await self.shows("„Kalender“ bearbeiten")
        self.assertEqual(await self.page.run("told.filter(({ type }) => type === 'unlock')"), [])  # Still nachgeholt
        await self.press("Speichern und verbinden")
        wish = await self.asked("unlock")
        await self.says("unlocked", n=wish["n"], ok=False, error=REFUSED)
        await self.see(f"document.querySelector('#editor .problem').innerText === {json.dumps(REFUSED)}")
        self.assertEqual((await self.form(), list(self.agent.hub.connections)), (["Termine", "C:/geheim/server.exe"], ["Kalender"]))
        await self.called("POST /api/mcp 423")
        await self.page.run("""window.flash = false;
          new MutationObserver(() => (flash ||= document.querySelector('#server-list .empty')?.checkVisibility()))
            .observe(document.querySelector('#servers'), { subtree: true, childList: true, attributes: true })""")
        await self.press("Speichern und verbinden")
        wish = await self.asked("unlock", 2)
        self.unlock()
        await self.says("unlocked", n=wish["n"], ok=True)
        await self.shows("Termine", ADD)
        self.assertFalse(await self.page.run("flash"))  # Freigeschaltet ist laengst, der Knopf dafuer soll nicht noch einmal aufblitzen.
        self.assertEqual(list(self.agent.hub.connections), ["Termine"])
        posts = await self.page.run("calls.filter((call) => call.startsWith('POST'))")
        self.assertEqual(posts, ["POST /api/mcp 423", "POST /api/mcp 200"])  # Genau einmal wiederholt
        await self.press("Bearbeiten")
        self.unlock(False)
        self.agent._on_mcp()
        await self.see("calls.at(-1) === 'GET /api/mcp 423'")
        await self.press("Abbrechen")
        await self.shows(LOCKED, "Freischalten")
        self.assertEqual(self.surprises(), [])

    async def test_it_is_repeated_only_once(self):
        """Der Laptop startet gerade neu und hat die Freischaltung schon wieder vergessen."""
        await self.with_servers()
        self.unlock()
        await self.click("#open-servers")
        await self.shows("Kalender", ADD)
        self.unlock(False)
        await self.page.run("calls.length = 0")
        await self.press("Protokoll")
        wish = await self.asked("unlock")
        await self.says("unlocked", n=wish["n"], ok=True)
        await self.see(f"document.querySelector('#server-list .problem').innerText === {json.dumps(LOCKED)}")
        await self.called(*["GET /api/mcp/Kalender/log 423"] * 2)
        await self.asked("unlock")

    async def test_every_button_unlocks_the_whole_window(self):
        """Waehrend der Abfrage kommt eine neue Liste, und das Fenster ist zu. Wer sich dann ausweist, soll es nicht gleich noch einmal muessen."""
        await self.with_servers()
        self.unlock()
        await self.click("#open-servers")
        await self.shows("Kalender", ADD)
        await self.page.run("document.querySelector('#paste textarea').value = 'npx -y paket'")
        for times, (button, after) in enumerate((("Protokoll", ("Kalender", ADD)), ("Weiter", ("Neuer Server",))), 1):
            with self.subTest(button):
                self.unlock(False)
                await self.press(button)
                wish = await self.asked("unlock", times)
                self.agent._on_mcp()
                await self.shows(LOCKED, "Freischalten")
                self.unlock()
                await self.says("unlocked", n=wish["n"], ok=True)
                await self.shows(*after)
        await self.press("Abbrechen")
        await self.shows("Kalender", ADD)
        await self.asked("unlock", 2)
        self.assertEqual(self.surprises(), [])

    async def test_the_laptop_may_be_out_of_reach(self):
        await self.with_servers()
        await self.page.run("window.reach = fetch; window.lost = 0; window.fetch = () => Promise.reject(new TypeError(`Failed to fetch ${++lost}`))")
        await self.click("#open-servers")
        await self.shows(AWAY, "Freischalten")
        await self.page.run("[window.fetch, window.reach] = [reach, fetch]")
        self.agent._on_mcp()  # Er ist wieder da. Von allein fragt die Seite jetzt nicht mehr.
        await self.shows(LOCKED, "Freischalten")
        self.assertEqual(await self.page.run("told.filter(({ type }) => type === 'unlock')"), [])
        self.unlock()
        self.agent._on_mcp()
        await self.shows("Kalender", ADD)
        await self.page.run("[window.fetch, window.reach] = [reach, fetch]")
        self.agent._on_mcp()
        await self.see("lost === 2")
        await self.press("Protokoll")
        await self.see(f"document.querySelector('#server-list .problem').innerText === {json.dumps(AWAY)}")
        await self.shows("Kalender", ADD)  # Was schon dasteht, bleibt.

    async def test_the_laptop_may_fall_silent(self):
        """Schlaeft der Laptop ein, scheitert kein Abruf, es kommt nur nie eine Antwort. Hier vergeht jede Frist zwanzigmal so schnell."""
        await self.with_servers()
        await self.page.run("""window.patience = new Set();
          const real = setTimeout;
          window.setTimeout = (action, time, ...more) => real(action, (patience.add(time), time / 20), ...more)""")
        silence = {"patterns": [{"urlPattern": "*/api/mcp*"}]}
        await self.page.call("Fetch.enable", **silence)
        self.assertFalse(await self.page.run("document.querySelector('#open-servers').click(); document.querySelector('#paste').checkVisibility()"))
        await self.shows(AWAY, "Freischalten")
        await self.page.call("Fetch.disable")
        self.unlock()
        self.agent._on_mcp()
        await self.shows("Kalender", ADD)
        await self.page.call("Fetch.enable", **silence)
        await self.press("Protokoll")
        await self.see(f"document.querySelector('#server-list .problem').innerText === {json.dumps(AWAY)}")
        await self.press("Bearbeiten")
        await self.press("Speichern und verbinden")
        await self.see(f"document.querySelector('#editor .problem').innerText === {json.dumps(AWAY)}")
        self.assertEqual(await self.form(), ["Kalender", "C:/geheim/server.exe"])
        patience = await self.page.run("[...patience]")
        self.assertIn(5000, patience)
        self.assertGreaterEqual(max(patience), 30000)  # Eine Aenderung wartet am Laptop oft noch darauf, dass ein Server anhaelt.

    async def test_a_long_list_gets_through_a_slow_line(self):
        """Unterwegs kommen 45 Werkzeuge langsam an. Braeche die Seite ab, verlangte sie den Fingerabdruck jedes Mal von vorn. Hier vergeht jede Frist zehnmal so schnell."""
        await self.with_servers({"args": ["wort " * 12000]})
        self.unlock()
        await self.page.run("""const later = setTimeout, limit = AbortSignal.timeout.bind(AbortSignal);
          window.setTimeout = (action, delay, ...more) => later(action, delay / 10, ...more);
          AbortSignal.timeout = (delay) => limit(delay / 10)""")
        await self.page.call("Network.enable")
        await self.page.call("Network.emulateNetworkConditions", offline=False, latency=0, downloadThroughput=30000, uploadThroughput=30000)
        await self.click("#open-servers")
        await self.shows("Kalender", ADD)

    async def test_a_new_list_does_not_disturb_reading(self):
        """Ein Server, der nicht erreichbar ist, wird von allein immer wieder versucht. Jeder Versuch bringt eine neue Liste."""
        where = """['#servers', '[data-name=Kalender] pre', '[data-name=Notizen] pre'].map((part) => document.querySelector(part))
          .flatMap(({ scrollTop, scrollLeft }) => [Math.round(scrollTop), Math.round(scrollLeft)])"""
        button = "[...document.querySelectorAll('[data-name=Kalender] button')].find(({ innerText }) => innerText === 'Protokoll')"
        for app, focus in ((True, button), (False, "document.querySelector('[data-name=Kalender] pre')")):  # Am PC rollen es manche mit der Tastatur.
            with self.subTest(app=app):
                await self.with_servers({}, {"name": "Notizen"}, {"name": "Wetter"}, app=app)
                if app:
                    self.unlock()
                await self.click("#open-servers")
                await self.shows("Kalender", "Notizen", "Wetter", ADD)
                for name in ("Kalender", "Notizen"):
                    text = "Diese Zeile ist länger als jedes Fenster. " * 9 + "Zeile\n" * 150
                    self.agent.hub.connections[name].log_file.write_text(text, encoding="utf-8")
                    await self.press("Protokoll", f"[data-name={name}]")
                    await self.see(f"document.querySelector('[data-name={name}] pre') !== null")
                await self.page.run(f"{focus}.focus(); document.querySelectorAll('#servers, #server-list pre').forEach((part) => part.scrollTo(1e6, 1e6))")
                before = await self.page.run(where)
                self.assertEqual([spot > 200 for spot in before], [True, False, True, True, True, True], before)
                self.agent.hub.connections["Wetter"]._set("error", "Der Server ist nicht erreichbar.")
                await self.see("document.querySelector('[data-name=Wetter] .summary').innerText === 'Der Server ist nicht erreichbar.'")
                self.assertEqual(await self.page.run(where), before)
                self.assertTrue(await self.page.run(f"document.activeElement === {focus}"))

    async def test_a_new_list_during_the_question_loses_nothing(self):
        """Waehrend Android nach dem Finger fragt, wird ein Server von allein neu versucht. Danach ist das Fenster verschlossen, und es kommen neue Karten."""
        await self.with_servers()
        self.unlock()
        await self.click("#open-servers")
        await self.shows("Kalender", ADD)
        problem = "document.querySelector('%s .problem')?.checkVisibility() && document.querySelector('%s .problem').innerText"
        await self.page.run("document.querySelector('#paste textarea').value = '{'")

        async def answer(times: int, *, ok: bool) -> None:
            wish = await self.asked("unlock", times)
            self.agent._on_mcp()
            await self.shows(LOCKED, "Freischalten")
            self.unlock(ok)
            await self.says("unlocked", n=wish["n"], ok=ok, **({} if ok else {"error": REFUSED}))

        self.unlock(False)
        await self.press("Protokoll")
        await answer(1, ok=True)
        await self.see("document.querySelector('#server-list pre')?.innerText === 'Das Protokoll ist leer.'")
        self.unlock(False)
        with unittest.mock.patch.object(self.agent.hub, "set_enabled", side_effect=ValueError("Das ging nicht.")):
            await self.click("#server-list input")
            await answer(2, ok=True)
            await self.see(f"({problem % (('#server-list section',) * 2)}) === 'Das ging nicht.'")
        self.unlock(False)
        await self.press("Weiter")
        await answer(3, ok=True)
        await self.see(f"({problem % (('#paste',) * 2)}) === 'Kein gültiges JSON: Zeile 1, Spalte 2.'")
        for times, button in enumerate(("Weiter", "Protokoll"), 4):
            with self.subTest(button):
                self.unlock(False)
                await self.press(button)
                await answer(times, ok=False)
                await self.shows(LOCKED, REFUSED, "Freischalten")
                self.unlock()
                self.agent._on_mcp()
                await self.shows("Kalender", ADD)
        await self.asked("unlock", 5)
        self.assertEqual([problem for problem in self.surprises() if "400" not in problem], [])

    async def test_a_new_list_during_a_request_loses_nothing(self):
        await self.with_servers(app=False)
        await self.click("#open-servers")
        await self.shows("Kalender", ADD)
        await self.hold("path.endsWith('/log')")
        await self.press("Protokoll")
        await self.see("late.length === 1")
        self.agent.hub.connections["Kalender"]._set("error", "Den Befehl gibt es nicht.")
        await self.see("document.querySelector('#server-list .summary').innerText === 'Den Befehl gibt es nicht.'")
        await self.page.run("late[0]()")
        await self.see("document.querySelector('#server-list pre') !== null")

    async def test_a_late_answer_does_not_reach_another_form(self):
        await self.with_servers({}, {"name": "Notizen", "command": "C:/anderes.exe"})
        self.unlock()
        await self.click("#open-servers")
        await self.shows("Kalender", "Notizen", ADD)
        await self.hold("options?.method === 'POST'")
        for number, answer in enumerate((None, ValueError("Das ging nicht."))):
            with self.subTest(answer), unittest.mock.patch.object(self.agent.hub, "save_server", side_effect=answer):
                await self.press("Bearbeiten", "[data-name=Kalender]")
                await self.press("Speichern und verbinden")
                await self.see(f"late.length === {number + 1}")
                await self.press("Abbrechen")
                await self.press("Bearbeiten", "[data-name=Notizen]")
                await self.page.run("document.querySelector('#editor').elements.name.value = 'Merkzettel'")
                await self.page.run(f"late[{number}]()")
                await asyncio.sleep(0.3)
                await self.shows("„Notizen“ bearbeiten")
                self.assertEqual(await self.form(), ["Merkzettel", "C:/anderes.exe"])
                self.assertEqual(await self.page.run("document.querySelector('#editor .problem').innerText"), "")
                await self.press("Abbrechen")

    async def test_nothing_appears_in_a_closed_window(self):
        await self.with_servers()
        self.unlock()
        await self.click("#open-servers")
        await self.shows("Kalender", ADD)
        await self.page.run("document.querySelector('#paste textarea').value = 'npx -y paket --api-key geheim'")
        await self.hold("path.endsWith('/parse')")
        await self.press("Weiter")
        await self.see("late.length === 1")
        await self.shut()
        await self.page.run("late[0]()")
        await asyncio.sleep(0.1)
        self.assertEqual(await self.page.run("[...document.querySelectorAll('#editor input')].map(({ value }) => value)"), [])
        self.unlock(False)
        await self.click("#open-servers")
        await self.shows(LOCKED, "Freischalten")

    async def test_a_fault_at_the_pc_is_told_in_german(self):
        """Dann antwortet der Webserver selbst, und zwar auf Englisch und nicht als JSON."""
        await self.with_servers(app=False)
        await self.click("#open-servers")
        await self.shows("Kalender", ADD)
        with unittest.mock.patch.object(self.agent.hub, "set_enabled", side_effect=KeyError("Kalender")):  # Er wurde gerade entfernt.
            await self.click("#server-list input")
            told = "Das hat nicht geklappt. Versuche es gleich noch einmal. Einzelheiten stehen am PC in logs/agent.log."
            await self.see(f"document.querySelector('#server-list .problem').innerText === {json.dumps(told)}")

    async def test_a_late_answer_does_not_count(self):
        await self.with_servers()
        self.unlock()
        await self.hold("true")
        await self.click("#open-servers")
        await self.see("late.length === 1")
        hub = self.agent.hub
        known, hub.connections = hub.connections, {}  # Am PC wird er gerade entfernt.
        self.agent._on_mcp()
        await self.see("late.length === 2")
        await self.page.run("late[1]()")
        await self.shows(ADD)
        await self.page.run("late[0]()")  # Die aeltere Antwort kennt ihn noch.
        await asyncio.sleep(0.1)
        await self.shows(ADD)
        hub.connections = known
        self.agent._on_mcp()
        await self.see("late.length === 3")
        await self.shut()
        await self.page.run("late[2]()")
        await asyncio.sleep(0.1)
        self.assertEqual(await self.page.run("document.querySelector('#server-list').childNodes.length"), 0)

    async def test_what_was_refused_is_not_shown_as_changed(self):
        await self.with_servers()
        connection = self.agent.hub.connections["Kalender"]
        connection.tools = [ToolInfo("Kalender", "delete", "kalender_delete", "Termin löschen", "Löscht einen Termin.", {}, False, True)]
        self.unlock()
        await self.click("#open-servers")
        await self.shows("Kalender", ADD)
        self.unlock(False)
        switch, choice = "document.querySelector('#server-list input')", "document.querySelector('#server-list label.tool:last-child select')"
        allow = f"{choice}.value = 'auto'; {choice}.dispatchEvent(new Event('change'))"
        for times, (change, now) in enumerate(((f"{switch}.click()", f"{switch}.checked"), (allow, f"{choice}.value")), 1):
            with self.subTest(now):
                before = await self.page.run(now)
                await self.page.run(change)
                self.assertNotEqual(await self.page.run(now), before)
                await self.says("unlocked", n=(await self.asked("unlock", times))["n"], ok=False, error=REFUSED)
                await self.see(f"document.querySelector('#server-list .problem').innerText === {json.dumps(REFUSED)}")
                self.assertEqual(await self.page.run(now), before)
        self.assertEqual((connection.config.enabled, connection.config.policies), (False, {}))

    async def test_signing_in_opens_the_browser_on_the_pc_and_the_phone_says_so(self):
        question = "Öffnet den Browser am PC. Weiter?"
        for app in (True, False):
            with self.subTest(app=app):
                await self.with_servers({"transport": "http", "url": "https://beispiel.de/mcp"}, app=app)
                self.agent.hub.connections["Kalender"]._set("signin", "Dieser Server verlangt eine Anmeldung.")
                if app:
                    self.unlock()
                await self.click("#open-servers")
                await self.shows("Kalender", ADD)
                with unittest.mock.patch.object(self.agent.hub, "reconnect", AsyncMock()) as reconnect:
                    await self.press("Anmelden")
                    if app:
                        await self.see(f"document.querySelector('#server-list .main').innerText === {json.dumps(question)}")
                        self.assertEqual((reconnect.call_count, await self.missed("#server-list .main")), (0, []))
                        await self.picture("server-anmelden")
                        await self.press(question)
                    await self.until(lambda: reconnect.called)
                reconnect.assert_awaited_once_with("Kalender", sign_in=True)
                self.assertEqual(self.page.problems, [])

    async def test_the_pc_knows_no_lock(self):
        await self.with_servers(app=False)
        await self.click("#open-servers")
        await self.shows("Kalender", ADD)
        await self.press("Bearbeiten")
        self.assertEqual(await self.form(), ["Kalender", "C:/geheim/server.exe"])
        self.assertIn("mit deinen Rechten auf diesem Rechner läuft", await self.page.run("document.querySelector('#editor .warning').innerText"))
        await self.press("Abbrechen")
        await self.shows("Kalender", ADD)
        await self.called()

    async def test_servers_fit_on_the_smallest_display(self):
        name, path = "Terminverwaltung_der_Hausgemeinschaft_12", "C:/Benutzer/Hausverwaltung/AppData/Local/Programs/Terminverwaltung_der_Hausgemeinschaft.exe"
        local = {"name": name, "command": path, "args": ["--ordner", path], "cwd": path, "env": {"API_KEY": "x"}}
        await self.with_servers(local, {"transport": "http", "url": "https://beispiel.de/mcp"})
        connection = self.agent.hub.connections[name]
        connection.config.enabled = True
        connection._set("signin", f"Den Befehl „{path}“ gibt es auf dem PC nicht.")
        about = "Löscht einen Termin aus dem Kalender und sagt allen Bescheid, die eingeladen waren."
        tools = "Termin löschen", "Ein_langer_Name_ohne_eine_einzige_Trennstelle"
        connection.tools = [ToolInfo(name, title, title, title, about, {}, False, True) for title in tools]
        self.unlock()
        await self.click("#open-servers")
        await self.shows(name, "Kalender", ADD)
        await self.page.run("document.querySelector('#server-list summary').click()")
        await self.see("document.querySelector('#server-list details').open")
        await self.comfortable("server-liste")
        await self.press("Protokoll")
        await self.see("document.querySelector('#server-list pre') !== null")
        await self.comfortable("server-protokoll")
        await self.press("Bearbeiten")
        edges = "['#servers header', '#editor .warning'].map((part) => document.querySelector(part).getBoundingClientRect())"
        self.assertTrue(await self.page.run(f"(([header, warning]) => header.bottom <= warning.top)({edges})"))  # Die Liste war gerollt, das Formular nicht.
        await self.comfortable("server-programm")
        await self.press("Abbrechen")
        await self.press("Bearbeiten", "#server-list section:last-of-type")
        await self.press("Zeile hinzufügen")
        await self.page.run("document.querySelector('#editor details').open = true")
        await self.comfortable("server-adresse")
        self.assertEqual(self.page.problems, [])

    async def comfortable(self, name: str) -> None:
        """Im Fenster „MCP-Server“ steht nichts ueber den Rand, und ein Finger trifft alles auch 23 Pixel ueber und unter der Mitte."""
        await self.picture(name)
        outside = """[...document.querySelectorAll('#servers *')].filter((part) => part.checkVisibility() && !part.closest('pre'))
          .filter((part) => part.getBoundingClientRect().right > innerWidth).map((part) => part.outerHTML.slice(0, 90))"""
        small = """[...document.querySelectorAll('#servers :is(button, select, textarea, summary, label.check, input:not([type="checkbox"]))')]
          .filter((part) => part.checkVisibility()).filter((part) => {
            part.scrollIntoView({ block: 'center' });
            const { left, top, width, height } = part.getBoundingClientRect();
            return width < 48 || [-23, 0, 23].some((shift) => !part.contains(document.elementFromPoint(left + width / 2, top + height / 2 + shift)));
          }).map((part) => part.outerHTML.slice(0, 90))"""
        self.assertEqual((await self.page.run(outside), await self.page.run(small)), ([], []))
        self.assertEqual(await self.page.run("(({ scrollWidth, clientWidth }) => scrollWidth - clientWidth)(document.querySelector('#servers'))"), 0)

    async def with_a_file(self, title: str = "Angebot") -> str:
        """Nova hat eine Datei geschrieben, sie steht im Gespraech und im Notizbuch. Liefert ihre Kennung."""
        secretary = self.dialog.secretary
        topic, _ = secretary.book.open("Umbau")
        document = topic.store(title, "pdf", "| Posten | Euro |\n|---|---|\n| Holz | 600 |\n")
        secretary._report("n1", "file", topic, document.title, document=document)
        await self.see("document.querySelector('#talk .downloads') !== null")
        return document.id

    async def test_the_app_fetches_files_itself(self):
        await self.show(phone=(360, 780), app=True, spies=CALLS)
        file = await self.with_a_file()
        await self.click("#talk .downloads .main")
        wish = await self.asked("download")
        self.assertEqual(wish, {"type": "download", "n": wish["n"], "path": f"/api/files/{file}?format=pdf", "name": "Angebot.pdf"})
        await self.click("#talk .downloads .main")  # Zweimal getippt, sonst laege sie zweimal in „Downloads“.
        await self.asked("download")
        self.assertTrue(await self.page.run("document.querySelector('#talk .downloads .main').ariaBusy"))
        await self.says("downloaded", n=wish["n"], ok=False, error="Der Laptop antwortet nicht.")
        await self.see("document.querySelector('#notices').innerText.includes('Der Laptop antwortet nicht.')")
        self.assertEqual(await self.page.run("[document.querySelector('#talk .downloads .row'), document.querySelector('#talk [aria-busy]')]"), [None, None])
        await self.click("#talk .downloads .main")
        first = await self.asked("download", 2)
        await self.says("downloaded", n=first["n"], ok=True)
        place = "document.querySelector('#talk .downloads .row')?.innerText.replace(/\\s+/g, ' ')"
        await self.see(f"{place} === 'Liegt in „Downloads“. Öffnen'")
        self.assertEqual(await self.missed("#talk .downloads .row button", "#talk .downloads .main"), [])
        await self.fits()
        await self.picture("datei-geladen")
        await self.click("#talk .downloads .row button")
        wish = await self.asked("open")
        self.assertEqual(wish, {"type": "open", "n": wish["n"], "file": first["n"]})
        await self.says("opened", n=wish["n"], ok=False, error="Auf dem Handy gibt es keine App, die das öffnet.")
        await self.see("document.querySelector('#notices').innerText.includes('Auf dem Handy gibt es keine App, die das öffnet.')")
        await self.click("#talk .downloads a:nth-of-type(2)")  # Dieselbe Datei in einem anderen Format
        second = await self.asked("download", 3)
        self.assertNotEqual(second["path"], first["path"])
        await self.says("downloaded", n=second["n"], ok=True)
        await self.see("document.querySelector('#talk [aria-busy]') === null")
        self.assertEqual(await self.page.run("document.querySelectorAll('#talk .downloads .row').length"), 1)
        await self.click("#talk .downloads .row button")
        self.assertEqual((await self.asked("open", 2))["file"], second["n"])
        await self.says("opened", n=second["n"] + 1, ok=True)
        await self.cover(True)  # Die Datei liegt offen vor der App. Danach baut sich das Gespraech neu auf.
        await self.cover(False)
        await self.see("sockets.length === 2 && document.body.dataset.phase === 'off'")
        await self.click("#talk .downloads .row button")
        self.assertEqual((await self.asked("open", 3))["file"], second["n"])
        topic, _ = self.dialog.secretary.book.open("Umbau")
        document = topic.documents[0].model_copy(update={"updated": topic.documents[0].updated + timedelta(minutes=1)})
        self.dialog.secretary._report("n2", "file", topic, document.title, document=document)  # Neu geschrieben, am Handy liegt noch die alte.
        await self.see("document.querySelectorAll('#talk .downloads').length === 2")
        self.assertEqual(await self.page.run("[...document.querySelectorAll('#talk .downloads')].map((file) => file.querySelectorAll('.row').length)"), [1, 0])
        self.assertEqual((await self.page.run("calls.filter((call) => call.includes('/api/files'))"), self.page.problems), ([], []))

    async def test_files_from_the_notebook_fit_next_to_open(self):
        await self.show(phone=(360, 780), app=True)
        await self.with_a_file("Kostenvoranschlag_fuer_den_Umbau_der_Werkstatt_im_Hinterhof")
        await self.click("#open-notes")
        await self.page.run("document.querySelector('.topics button').click()")
        await self.see("document.querySelector('#notes .downloads') !== null")
        await self.click("#notes .downloads .main")
        await self.says("downloaded", n=(await self.asked("download"))["n"], ok=True)
        await self.see("document.querySelector('#notes .downloads .row') !== null")
        self.assertEqual(await self.missed("#notes .downloads .row button", "#notes .downloads .main", "#notes .files li > button"), [])
        self.assertEqual(await self.page.run("(({ scrollWidth, clientWidth }) => scrollWidth - clientWidth)(document.querySelector('#notes'))"), 0)
        await self.picture("datei-notizbuch")
        await self.click("#notes .downloads .row button")
        await self.says("opened", n=(await self.asked("open"))["n"], ok=False, error="Die Datei ist nicht mehr da. Lade sie noch einmal herunter.")
        await self.see("document.querySelector('#notes .problem').innerText === 'Die Datei ist nicht mehr da. Lade sie noch einmal herunter.'")

    async def test_a_file_may_arrive_when_the_buttons_are_new(self):
        """Wer waehrend des Ladens kurz in eine andere App geht, findet danach ein neu aufgebautes Gespraech vor. Auch im Notizbuch kommt derweil etwas dazu."""

        async def covered() -> None:
            await self.cover(True)
            await self.cover(False)

        async def noted() -> None:
            secretary = self.dialog.secretary
            topic, _ = secretary.book.open("Umbau")
            secretary._report("n2", "file", topic, "Zweites", document=topic.store("Zweites", "pdf", "Text\n"))

        for where, rebuild in (("#talk", covered), ("#notes", noted)):
            with self.subTest(where):
                await self.show(phone=(360, 780), app=True)
                await self.with_a_file()
                if where == "#notes":
                    await self.click("#open-notes")
                    await self.page.run("document.querySelector('.topics button').click()")
                    await self.see("document.querySelector('#notes .downloads') !== null")
                file = f"[...document.querySelectorAll('{where} .downloads')].find((file) => file.firstChild.title === 'Angebot.pdf')"
                await self.page.run(f"window.old = {file}; old.lastChild.click()")
                wish = await self.asked("download")
                await rebuild()
                await self.see(f"!old.isConnected && {file}?.querySelectorAll('[aria-busy=true]').length === 1")
                await self.page.run(f"{file}.querySelector('[aria-busy]').click()")
                await self.asked("download")  # Sonst laege sie danach zweimal in „Downloads“.
                await self.says("downloaded", n=wish["n"], ok=True)
                await self.see(f"{file}.lastChild.innerText.replace(/\\s+/g, ' ') === 'Liegt in „Downloads“. Öffnen'")
                self.assertIsNone(await self.page.run("document.querySelector('.downloads [aria-busy]')"))
                self.assertEqual(await self.missed(f"{where} .downloads .row button"), [])
                await self.click(f"{where} .downloads .row button")
                self.assertEqual((await self.asked("open"))["file"], wish["n"])
                self.assertEqual(self.page.problems, [])

    async def test_browsers_fetch_files_as_before(self):
        for phone in (None, (400, 900)):
            with self.subTest(phone):
                await self.show(phone=phone, spies=CALLS)
                file = await self.with_a_file()
                await self.click("#talk .downloads .main")
                await self.see(f"calls.some((call) => call.endsWith('/api/files/{file}?format=pdf 200'))")
                await self.see("document.querySelector('#talk [aria-busy]') === null")
                self.assertEqual((await self.page.run("document.querySelector('#talk .downloads .row')"), self.page.problems), (None, []))

    # --- Mehrere Geraete

    async def test_the_page_shows_who_has_the_sound(self):
        await self.show()
        await self.click("#toggle")
        await self.talk()
        self.assertIsNone(await self.page.run(TON))  # Der PC ist allein, da gibt es nichts zu sagen.
        core = await self.join(self.pair())
        await self.see(f"{TON} === 'Ton: hier'")
        core.send("start")
        core.send("mic", on=True, fresh=True)
        await self.see(f"{TON} === 'Ton: Fold7 Hierher holen'")
        await self.see(f"{OPEN} === null")
        await self.silence(None)
        await self.picture("ton-woanders")
        self.model.answers = ["Rom."]
        core.send("text", text="Was ist die Hauptstadt von Italien?")
        await self.see("document.querySelector('#talk .agent:last-child')?.innerText === 'Rom.' && document.querySelector('#talk .ahead:not(:empty)') === null")
        self.assertEqual(await self.page.run("[...document.querySelectorAll('#talk .you')].map((line) => line.innerText)"), ["Was ist die Hauptstadt von Italien?"])
        self.assertEqual((await self.page.run("document.querySelector('#toggle').innerText"), self.dialog.running), ("Gespräch beenden", True))
        self.assertEqual(self.page.problems, [])

    async def test_the_sound_comes_back_with_a_click(self):
        await self.show()
        core = await self.elsewhere()
        await self.see(f"{TON} === 'Ton: Fold7 Hierher holen'")
        await self.click("#bring")
        await self.talk()
        await self.see(f"{TON} === 'Ton: hier'")
        self.assertEqual(([message["on"] for message in core.all("sound")], self.agent.clients.holder, self.dialog.muted), ([True, False], "pc", False))
        self.assertEqual(self.page.problems, [])

    async def test_mute_works_from_afar(self):
        await self.show()
        core = await self.elsewhere()
        button = "document.querySelector('#mute').innerText"
        self.assertEqual(await self.page.run(button), "Stummschalten")
        await self.click("#mute")
        async with asyncio.timeout(5):
            while core.last("mute") != {"type": "mute", "on": True}:
                await asyncio.sleep(0.02)
        self.assertEqual(await self.page.run(button), "Stummschalten")  # Es gilt erst, wenn das Handy es bestaetigt.
        self.assertEqual(await self.page.run(STATE), "Hört zu")
        core.send("mic", on=False)
        await self.see(f"{button} === 'Stumm aufheben'")
        await self.line("Das Mikrofon ist stumm.")
        self.assertEqual(await self.page.run(f"[{STATE}, document.title]"), ["Wartet", "Wartet | Nova"])
        core.send("mic", on=True)  # Am Handy selbst wieder eingeschaltet
        await self.see(f"{button} === 'Stummschalten'")
        await self.line("")
        self.assertEqual(await self.page.run(STATE), "Hört zu")

    async def test_another_device_can_mute_this_page(self):
        await self.show()
        await self.click("#toggle")
        await self.talk()
        view = await self.join(self.pair(), "view")
        view.send("mute", on=True)
        await self.see("document.querySelector('#mute').innerText === 'Stumm aufheben'")
        await self.silence()
        self.assertTrue(self.dialog.muted)
        view.send("mute", on=False)
        await self.talk()
        self.assertFalse(self.dialog.muted)

    async def test_the_track_shows_both_voices_from_afar(self):
        await self.show()
        core = await self.elsewhere()
        shown = """((canvas) => {
          const { data, width, height } = canvas.getContext('2d').getImageData(canvas.width / 2, 0, canvas.width / 2, canvas.height), colors = new Set();
          for (let row = 0; row < height; row++) for (let x = 0; x < width; x++) { const i = 4 * (row * width + x); if (data[i + 3] > 200) colors.add(data.slice(i, i + 3).join()); }
          return colors.size;
        })(document.querySelector('#track canvas'))"""
        await asyncio.sleep(0.2)
        before = await self.page.run(shown)
        core.speak(3, level=0.3)
        await self.see(f"{shown} > {before}")

    async def test_a_running_answer_goes_on_after_loading(self):
        await self.show()
        core = await self.elsewhere()
        core.plays = False
        self.model.answers = [LONG]
        core.send("text", text="Mein Hund heißt Bodo.")
        await self.see(f"{SAID}.join('') === {json.dumps(LONG)}")
        await self.quiet()
        number = self.dialog._reply.number
        core.send("played", id=number, samples=480, level=0.1)  # Der erste Satz ist gesprochen.
        await self.see(f"{SAID}[0].startsWith('Das ist wirklich')")
        await self.page.call("Page.reload")
        await self.see(f"{SAID}.join('') === {json.dumps(LONG)}")
        core.send("played", id=number, samples=700, level=0.1)
        await self.see(f"{SAID}[0].startsWith('Das ist wirklich') && {SAID}[1] !== ''")
        core.send("played", id=number, samples=960, level=0.1)
        await self.see(f"document.querySelector('#talk .agent:last-child').innerText === {json.dumps(LONG)} && {SAID}.length === 0")
        self.assertEqual(await self.page.run("document.querySelectorAll('#talk .agent').length"), 2)  # Die Begruessung und diese
        self.assertEqual(self.page.problems, [])

    async def test_open_questions_are_there_after_loading(self):
        await self.show()
        await self.elsewhere()
        self.dialog._desk._put({"type": "confirm", "id": "c1", "server": "Kalender", "title": "Löschen", "args": {"tag": "morgen"}, "destructive": True})
        self.dialog._send({"type": "user_partial", "turn": 99, "text": "Was ist"})
        work = {"type": "tool", "id": "t1", "turn": 98, "server": "Kalender", "title": "Suchen", "args": {}, "state": "background", "text": ""}
        self.dialog._send(work | {"state": "running"})
        self.dialog._send(work)
        self.dialog.transcript.items[-1]["time"] -= 100
        await self.page.call("Page.reload")
        await self.see("document.querySelector('#talk .ask button.main')?.textContent === 'Erlauben'")
        await self.see("document.querySelector('#talk .you.partial')?.innerText === 'Was ist'")
        self.dialog._send(work | {"state": "done", "text": "Nichts gefunden"})
        await self.see("/fertig nach 10\\d(,\\d)? s/.test(document.querySelector('#talk .tool summary').textContent)")  # Nicht erst ab dem Neuladen gezaehlt

    async def test_a_long_order_keeps_its_answer_at_the_end(self):
        """Jeder Schritt ist eine Karte. Was Nova dazu sagt, steht darunter, live wie nach dem Neuladen."""
        for name, phone in (("pc", None), ("handy", (400, 900))):
            with self.subTest(name):
                await self.show(phone=phone, app=bool(phone), mode="mcp", mcp_model="gemma")
                await self.elsewhere()
                turn, answer = next(self.dialog._turns), next(self.dialog._numbers)
                self.dialog._send({"type": "user_final", "turn": turn, "text": "Vergleiche alle Meldungen von heute.", "frame": None, "typed": True})
                self.dialog._send({"type": "agent_begin", "turn": turn, "id": answer})
                for number in range(30):
                    self.dialog._send({"type": "agent_text", "id": answer, "text": "Jetzt Feeds, Artikel lesen. "})
                    self.tool(f"x{number}", "done", "Text")
                kinds = "[...document.querySelectorAll('#talk > li:not([hidden])')].slice(-32).map((line) => line.classList[0]).join()"
                expected = ",".join(["you", *["tool"] * 30, "agent"])
                await self.see(f"{kinds} === {json.dumps(expected)}")
                await self.fits()
                await self.picture(f"auftrag-{name}")
                await self.page.call("Page.reload")
                await self.see(f"{kinds} === {json.dumps(expected)}")
                self.assertEqual(self.page.problems, [])

    async def test_feeds_are_entered_and_removed(self):
        """Am PC und am aeusseren Display. Der Name kommt aus dem Feed, eintragen muss der Nutzer nur die Adresse."""
        pages = {
            "https://technikblatt.test/": ("text/html", '<link rel="alternate" type="application/rss+xml" href="/rss">'),
            "https://technikblatt.test/rss": ("text/xml", "<rss><channel><title>Technikblatt</title><item><title>Akkus</title></item></channel></rss>"),
            "https://landbote.test/nachrichten/aktuelles/alle-meldungen-aus-der-ganzen-region.rss": ("text/xml", "<rss><channel><title>Landbote</title><item><title>Markt</title></item></channel></rss>"),
        }  # fmt: skip

        async def fetch(url: str) -> web.Page:
            url = url if url.count("/") > 2 else f"{url}/"
            if url not in pages:
                raise web.Unreachable("„gibtsnicht.test“ antwortet nicht.")
            kind, text = pages[url]
            return web.Page(url, 200, kind, {}, text.encode())

        self.enterContext(unittest.mock.patch.object(web, "fetch", fetch))
        listed = "[...document.querySelectorAll('#feed-list li')].map((line) => line.querySelector('b').textContent)"
        problem = "document.querySelector('#feeds .problem').textContent"

        async def enter(address: str) -> None:
            await self.page.run(f"document.querySelector('#feeds [name=address]').value = {json.dumps(address)}; document.querySelector('#feeds form').requestSubmit()")

        for name, phone in (("pc", None), ("handy", (360, 780))):
            with self.subTest(name):
                (self.folder / "feeds.json").unlink(missing_ok=True)
                await self.show(phone=phone, app=bool(phone), mode="mcp", mcp_model="gemma")
                await self.see("document.querySelector('#invite').textContent.includes('MCP-Server oder einen Feed')")
                self.assertEqual(await self.page.run("document.querySelector('#open-feeds .long').textContent"), "Feeds einrichten")
                await self.click("#open-feeds")
                self.assertIn("noch kein Feed", await self.page.run("document.querySelector('#feed-list').innerText"))
                await enter("technikblatt.test")
                await self.see(f"{listed}.join() === 'Technikblatt'")
                self.assertEqual(await self.page.run("[document.querySelector('#feeds [name=address]').value, document.querySelector('#feeds form button').disabled]"), ["", False])
                await enter("gibtsnicht.test")
                await self.see(f"{problem} === '„gibtsnicht.test“ antwortet nicht.'")
                self.assertEqual(await self.page.run("document.querySelector('#feeds [name=address]').value"), "gibtsnicht.test")  # Vielleicht war es nur ein Tippfehler.
                await self.picture(f"feeds-{name}-fehler")
                await enter("https://landbote.test/nachrichten/aktuelles/alle-meldungen-aus-der-ganzen-region.rss")
                await self.see(f"{listed}.join() === 'Technikblatt,Landbote' && {problem} === ''")
                self.assertEqual(await self.page.run("(({ scrollWidth, clientWidth }) => scrollWidth - clientWidth)(document.querySelector('#feeds'))"), 0)
                self.assertEqual(await self.missed("#feeds form button", "#feeds [name=address]", "#feed-list li button", least=44 if phone else 10), [])
                await self.picture(f"feeds-{name}")
                self.assertNotIn("Feed", await self.page.run("document.querySelector('#invite').textContent"))
                await self.press("Entfernen", "#feed-list li:first-child")
                await self.press("Wirklich?", "#feed-list li:first-child")
                await self.see(f"{listed}.join() === 'Landbote'")
                await self.click("#feeds [data-close]")
                await self.page.call("Page.reload")
                await self.see(f"{listed}.join() === 'Landbote'")
                self.assertEqual(await self.page.run("document.querySelector('#open-feeds .long').textContent"), "Feeds verwalten")
                self.assertEqual([entry for entry in self.page.problems if "400" not in entry], [])

    async def test_the_own_browser_is_switched_in_the_settings(self):
        """Ab Werk an, am PC wie in der App. Abgeschaltet fehlen dem Modell die Werkzeuge, auch nach einem Neustart."""
        box = "document.querySelector('#settings [name=browser]')"
        invite = "document.querySelector('#invite').textContent"
        offered = lambda: [tool.name for tool in self.agent.hub.browser.active]  # noqa: E731
        self.lacks = ""
        for name, phone in (("pc", None), ("handy", (360, 780))):
            with self.subTest(name):
                await self.show(phone=phone, app=bool(phone), mode="mcp", mcp_model="gemma")
                await self.see(f"{invite}.includes('im Internet nachzusehen')")
                self.assertEqual((await self.page.run(f"[{box}.checked, {box}.disabled]"), len(offered())), ([True, False], 5))
                await self.click("#open-settings")
                await self.page.run(f"{box}.scrollIntoView({{ block: 'center' }})")
                self.assertEqual(await self.missed("#settings label:has([name=browser])", least=44 if phone else 10), [])
                self.assertEqual(await self.page.run("(({ scrollWidth, clientWidth }) => scrollWidth - clientWidth)(document.querySelector('#settings'))"), 0)
                await self.picture(f"browser-{name}")
                await self.click("#settings [name=browser]")
                await self.see(f"{invite}.includes('Richte zuerst')")
                self.assertEqual((self.agent.dialog.settings.browser, offered()), (False, []))
                await self.click("#settings [name=browser]")
                await self.see(f"{invite}.includes('im Internet nachzusehen')")
                self.assertEqual(len(offered()), 5)
                self.assertEqual(self.page.problems, [])
        await self.show(mode="mcp", mcp_model="gemma", browser=False)
        await self.see(f"{invite}.includes('Richte zuerst')")
        self.assertEqual((await self.page.run(f"{box}.checked"), offered()), (False, []))

    async def test_without_node_there_is_nothing_to_switch(self):
        box = "document.querySelector('#settings [name=browser]')"
        await self.show(mode="mcp", mcp_model="gemma")
        await self.see("document.querySelector('#invite').textContent.includes('Richte zuerst')")
        await self.click("#open-settings")
        await self.page.run(f"{box}.scrollIntoView({{ block: 'center' }})")
        self.assertEqual(await self.page.run(f"[{box}.disabled, document.querySelector('#browser-missing').innerText]"), [True, self.lacks])
        self.assertEqual(self.agent.hub.browser.active, [])
        await self.picture("browser-fehlt")

    async def test_an_address_in_a_card_is_a_link(self):
        """So kommt der Nutzer zum Artikel. Alles andere bleibt Text, auch was wie HTML aussieht."""
        await self.show(mode="mcp", mcp_model="gemma")
        await self.elsewhere()
        text = "Neuer Kernel <b>7.4</b>\nhttps://technikblatt.test/kernel?a=1&b=2\njavascript:alert(1) (https://landbote.test/x)."
        self.tool("x1", "done", text)
        await self.see("document.querySelector('#talk .tool a') !== null")
        links = "[...document.querySelectorAll('#talk .tool p a')].map((link) => [link.href, link.textContent, link.target, link.rel])"
        ways = ["https://technikblatt.test/kernel?a=1&b=2", "https://landbote.test/x"]
        self.assertEqual(await self.page.run(links), [[way, way, "_blank", "noopener noreferrer"] for way in ways])
        self.assertEqual(await self.page.run("[document.querySelector('#talk .tool p').textContent, document.querySelectorAll('#talk .tool p b').length]"), [text, 0])

    async def test_a_question_says_nothing_but_what_it_asks(self):
        """Vor den Knoepfen stand „null“, wenn sich der Aufruf rueckgaengig machen laesst."""
        await self.show()
        await self.elsewhere()
        self.dialog._desk._put({"type": "confirm", "id": "c1", "server": "Probe", "title": "Notiz schreiben", "args": {"text": "Brot"}, "destructive": False})
        await self.see("document.querySelector('#talk .ask button.main')?.textContent === 'Erlauben'")
        lines = ["Der Agent möchte „Notiz schreiben“ mit Probe ausführen.", "text", "Brot", "Erlauben", "Ablehnen", "Ja oder nein sagen geht auch."]
        self.assertEqual(await self.page.run("document.querySelector('#talk .ask').innerText.split(/\\n+/)"), lines)

    async def test_the_talk_goes_on_when_the_page_is_loaded_again(self):
        """Mikrofon und Ton gehen von selbst wieder an, nur einmal anklicken muss man die Seite: Vorher laesst Chrome sie weder hoeren noch sprechen."""
        await self.show()
        await self.click("#toggle")
        await self.talk()
        await self.page.call("Page.reload")
        shown = "document.querySelector('#notices').innerText"
        await self.quietly(f"{shown}.includes('Klicke einmal auf diese Seite')")
        before = self.received.count(SOUND)
        await asyncio.sleep(0.3)
        self.assertEqual((self.received.count(SOUND) - before, self.dialog.running, self.agent.clients.holder), (0, True, "pc"))
        await self.click("#talk")
        await self.talk()
        await self.see(f"!{shown}.includes('Klicke einmal')")
        self.assertEqual(self.page.problems, [])

    async def quietly(self, condition: str) -> None:
        """Wie `see`, zaehlt aber im Browser nicht als Klick des Nutzers"""
        async with asyncio.timeout(8):
            while not (await self.page.call("Runtime.evaluate", expression=condition, returnByValue=True))["result"].get("value"):
                await asyncio.sleep(0.05)

    async def test_the_page_says_when_the_other_device_is_gone(self):
        await self.show()
        core = await self.elsewhere()
        core.tear()
        await self.line("Fold7 ist gerade nicht verbunden. Das Gespräch wartet so lange.")
        self.assertEqual(await self.page.run(f"[{TON}, {STATE}]"), ["Ton: Fold7 Hierher holen", "Wartet"])
        await self.click("#mute")
        await self.line("Fold7 ist gerade nicht verbunden. Das Gespräch wartet so lange. Das Mikrofon ist stumm.")
        await self.click("#bring")
        await self.talk()
        await self.line("")
        self.assertEqual(await self.page.run(STATE), "Hört zu")

    async def test_a_browser_on_the_phone_is_not_waited_for_that_long(self):
        await self.show()
        phone = await self.join(self.pair("Handy", "browser"), "full")
        phone.send("start")
        phone.send("mic", on=True, fresh=True)
        await self.see("document.body.dataset.phase === 'listening'")
        phone.tear()
        await self.line("Handy ist gerade nicht verbunden. Das Gespräch wartet eine halbe Minute.")

    async def test_whoever_was_mute_stays_mute_when_the_page_is_loaded_again(self):
        await self.show()
        await self.click("#toggle")
        await self.talk()
        await self.click("#mute")
        await self.line("Das Mikrofon ist stumm.")
        await self.page.call("Page.reload")
        await self.see("document.querySelector('#mute').innerText === 'Stumm aufheben'")
        await self.silence(None)
        self.assertEqual((self.dialog.running, self.dialog.muted), (True, True))
        await self.click("#mute")
        await self.talk()

    async def test_pictures_come_from_the_agent(self):
        await self.show(mode="vision")
        core, view = await self.elsewhere(), await self.join(self.agent.phones.devices[0].id, "view")
        self.model.answers = ["Eine Tasse."]
        view.show(77, photo())
        async with asyncio.timeout(5):
            while self.dialog._camera.newest is None:
                await asyncio.sleep(0.02)
        core.send("text", text="Was ist das?")
        image = "document.querySelector('#talk .you:has(img) img')"
        await self.see(f"{image}?.naturalWidth === 320")
        await self.click("#talk .picture")
        await self.see("document.querySelector('#picture img').naturalWidth === 320")
        await self.page.call("Page.reload")
        await self.see(f"{image}?.naturalWidth === 320")
        self.dialog._camera.album.clear()  # Zu alt, oder Nova lief inzwischen neu.
        await self.page.call("Page.reload")
        await self.see("document.querySelector('#talk .you') !== null && document.querySelector('#talk .picture') === null")

    async def test_a_camera_that_fails_leaves_no_old_picture(self):
        """Zieht jemand den Stecker, spraeche Nova sonst weiter von dem, was zuletzt davor stand."""
        await self.show(mode="vision")
        await self.click("#toggle")
        await self.until(lambda: self.dialog._camera.newest)
        await self.page.run("document.querySelector('#view video').srcObject.getVideoTracks()[0].stop()")
        await self.see("document.querySelector('#view p').textContent === 'Die Kamera liefert keine Bilder mehr. Vielleicht benutzt sie gerade ein anderes Programm.'")
        self.assertFalse(await self.page.run(f"{FILM}.checkVisibility()"))  # Sonst stuende dort ein leeres Feld.
        await self.until(lambda: self.dialog._camera.newest is None)
        await self.mode("voice")
        await self.mode("vision")
        await self.until(lambda: self.dialog._camera.newest)
        self.assertTrue(await self.page.run(f"{FILM}.checkVisibility()"))

    async def test_a_camera_that_goes_dry_is_opened_once_more(self):
        """Nimmt eine andere App die Kamera, sagt Android der Seite nichts davon. Es kommt nur nichts mehr."""
        await self.in_the_app(400, 900, mode="vision", spies=CAMERAS)
        await self.see("filmed.at(-1) === 'a0'")
        await self.until(lambda: self.dialog._camera.newest)
        await self.page.run("dry = true")
        await self.see("filmed.at(-2) === 'a0 zu' && filmed.at(-1) === 'a0'")
        await self.see("document.querySelector('#view p').textContent.startsWith('Die Kamera liefert keine Bilder mehr.')")
        self.assertEqual(await self.page.run("filmed"), ["a2", "a2 zu", "a0", "a0 zu", "a0", "a0 zu"])  # Einmal, nicht immer wieder
        await self.page.run("dry = false")
        await self.click("#turn")
        await self.until(lambda: self.dialog._camera.newest)
        self.assertEqual(self.page.problems, [])

    async def test_pictures_do_not_queue_up(self):
        """Unterwegs ist die Leitung manchmal langsamer als die Kamera. Dann saehe Nova immer aeltere Bilder, und die Stimme wartete mit."""
        await self.in_the_app(400, 900, mode="vision", spies=CAMERAS + "Object.defineProperty(WebSocket.prototype, 'bufferedAmount', { get: () => window.jam ?? 0 });")
        await self.until(lambda: PICTURE in self.received)
        await self.page.run("jam = 50000")
        await asyncio.sleep(0.3)
        before = len(self.received)
        await asyncio.sleep(1.2)
        self.assertEqual(len(self.received), before)
        await self.page.run("jam = 0")
        await self.until(lambda: len(self.received) > before)

    async def test_a_phone_left_lying_muted_may_go_dark(self):
        """Ein laufendes Kamerabild haelt den Bildschirm an, auch stundenlang. Steht es, geht er nach der ueblichen Zeit aus, und die App schliesst die Kamera."""
        hurry = "{ const later = setTimeout; window.setTimeout = (action, delay, ...more) => later(action, delay === 60000 ? 300 : delay, ...more); }"
        core = await self.in_the_app(400, 900, mode="vision", spies=CAMERAS + hurry)
        await self.until(lambda: self.dialog._camera.newest)
        await asyncio.sleep(0.6)
        self.assertFalse(await self.page.run(f"{FILM}.paused"))  # Wer redet, sieht sich dabei.
        core.send("mic", on=False)
        await self.see(f"{FILM}.paused")
        before = self.received.count(PICTURE)
        await self.until(lambda: self.received.count(PICTURE) > before + 1)  # Nova sieht weiter, was der Nutzer zu einer getippten Frage zeigt.
        await self.page.run("document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }))")
        await self.see(f"!{FILM}.paused")
        await self.see(f"{FILM}.paused")
        core.send("mic", on=True)
        await self.see(f"!{FILM}.paused")
        await asyncio.sleep(0.6)
        self.assertFalse(await self.page.run(f"{FILM}.paused"))
        self.assertEqual(self.page.problems, [])

    async def test_the_app_films_with_the_main_camera(self):
        """Ohne Zutun naehme Android am Fold7 das Ultraweitwinkel. Alles, was man Nova zeigt, waere nur halb so gross."""
        await self.in_the_app(400, 900, mode="vision", spies=CAMERAS)
        await self.see("filmed.at(-1) === 'a0'")
        await self.until(lambda: self.dialog._camera.newest)
        self.assertEqual(await self.page.run("filmed"), ["a2", "a2 zu", "a0"])
        self.assertEqual(await self.page.run("[document.querySelector('#view p').textContent, 'mirror' in document.querySelector('#view').dataset]"), ["Der Agent sieht dieses Bild.", False])
        self.assertEqual(Image.open(io.BytesIO(self.dialog._camera.newest.parts[0].jpeg)).size, (360, 640))
        self.assertEqual(self.page.problems, [])

    async def test_one_tap_turns_the_camera_around(self):
        await self.in_the_app(400, 900, mode="vision", spies=CAMERAS)
        await self.see("filmed.at(-1) === 'a0' && document.querySelector('#view video').videoWidth === 720")
        for name, width, height in (("aussen", 400, 900), ("schmal", 360, 740), ("innen", 750, 830), ("innen-quer", 830, 750), ("aussen-quer", 960, 400)):
            with self.subTest(name):
                await self.size(width, height)
                self.assertEqual(await self.missed("#turn", *MODES, "#mute", "#hush", "#toggle", "#compose textarea"), [])
                await self.fits()
                shown = await self.page.run("(({ width, height }) => [width, height])(document.querySelector('#view video').getBoundingClientRect())")
                self.assertAlmostEqual(shown[0] / shown[1], 9 / 16, delta=0.02)  # Das ganze Bild, denn darunter steht: Der Agent sieht dieses Bild.
                await self.picture(f"kamera-{name}")
        await self.size(400, 900)
        for lens, mirror in (("a1", "true"), ("a2", "false"), ("a3", "true")):  # Eine Frontkamera sitzt innen, eine aussen. Der Nutzer braucht beide.
            await self.click("#turn")
            await self.see(f"filmed.at(-1) === '{lens}' && 'mirror' in document.querySelector('#view').dataset === {mirror}")
        self.assertEqual(await self.page.run("filmed"), ["a2", "a2 zu", "a0", "a0 zu", "a1", "a1 zu", "a2", "a2 zu", "a3"])  # Nie zwei zugleich
        await self.page.call("Page.reload")
        await self.see("window.filmed?.at(-1) === 'a3'")  # Dabei bleibt es.
        await self.click("#turn")
        await self.see("filmed.at(-1) === 'a0' && !('mirror' in document.querySelector('#view').dataset)")
        self.assertEqual(self.page.problems, [])

    async def test_a_covered_app_closes_its_camera(self):
        """Verdeckt bekommt Nova keine Bilder mehr. Dann darf die Kamera auch nicht weiterlaufen."""
        await self.in_the_app(400, 900, mode="vision", spies=CAMERAS)
        await self.see("filmed.at(-1) === 'a0'")
        await self.until(lambda: self.dialog._camera.newest)
        await self.cover(True)
        await self.see("filmed.at(-1) === 'a0 zu'")
        await self.until(lambda: self.dialog._camera.newest is None)
        await self.cover(False)
        await self.see("filmed.at(-1) === 'a0'")
        await self.until(lambda: self.dialog._camera.newest)
        self.assertEqual(self.page.problems, [])

    async def test_a_covered_app_remembers_its_camera(self):
        """Ist keine Kamera offen, verschweigt der WebView ihre Namen vielleicht wieder. Gewaehlt bleibt trotzdem die zweite vorn."""
        await self.in_the_app(400, 900, mode="vision", spies=CAMERAS)
        await self.see("filmed.at(-1) === 'a0'")
        for lens in ("a1", "a2", "a3"):
            await self.click("#turn")
            await self.see(f"filmed.at(-1) === '{lens}'")
        await self.cover(True)
        await self.see("filmed.at(-1) === 'a3 zu' && document.querySelector('#camera').options.length > 1")
        await self.page.run("shy = true; navigator.mediaDevices.dispatchEvent(new Event('devicechange'))")
        await self.see("document.querySelector('#camera').options.length === 1")
        await self.page.run("filmed = []")
        await self.cover(False)
        await self.see("filmed.length")
        self.assertEqual(await self.page.run("filmed"), ["a3"])

    async def test_a_refused_camera_shows_the_way_out(self):
        await self.in_the_app(400, 900, spies=CAMERAS)
        await self.page.run("refuse = 'NotAllowedError'")
        await self.mode("vision")
        await self.see("document.querySelector('#view p').textContent === 'Nova darf die Kamera nicht benutzen. Erlaube sie in den Einstellungen des Handys unter „Berechtigungen“.'")
        self.assertEqual(await self.missed("#allow", *MODES), [])
        self.assertFalse(await self.page.run("document.querySelector('#turn').checkVisibility()"))
        await self.picture("kamera-verweigert")
        await self.click("#allow")
        self.assertEqual(await self.page.run("told.filter(({ type }) => type === 'openSetup')"), [{"type": "openSetup", "reason": "camera"}])
        await self.cover(True)  # Davor liegen jetzt die Einstellungen.
        await self.page.run("refuse = ''")
        await self.cover(False)
        await self.see("filmed.at(-1) === 'a0' && document.querySelector('#turn').checkVisibility() && !document.querySelector('#allow').checkVisibility()")
        self.assertEqual(self.page.problems, [])

    async def test_only_the_device_with_the_sound_films(self):
        await self.show(mode="vision")
        core = await self.elsewhere()
        view = await self.join(core.scope["device"], "view")
        await self.until(lambda: view.last("camera"))
        self.assertTrue(view.last("camera")["on"])
        await asyncio.sleep(0.3)
        self.assertEqual(await self.page.run("[document.querySelector('#view').hidden, document.querySelector('#view video').srcObject]"), [True, None])
        self.assertEqual(await self.page.run(EYES), "Nova benutzt die Kamera an „Fold7“. Hol den Ton hierher, dann nimmt sie diese.")
        await self.mode("voice")
        await self.see(f"{EYES} === null")
        await self.mode("vision")
        await self.see(f"{EYES} !== null")
        await self.click("#bring")
        await self.until(lambda: self.dialog._camera.newest)
        self.assertIsNone(await self.page.run(EYES))
        self.assertFalse(view.last("camera")["on"])
        self.assertFalse(await self.page.run("document.querySelector('#turn').checkVisibility() || document.querySelector('#allow').checkVisibility()"))  # Am PC gibt es die Auswahl.

    async def test_the_phone_says_that_the_laptop_films(self):
        await self.show(phone=(400, 900), app=True, mode="vision")
        laptop = await self.join(None, "full")
        laptop.send("start")
        laptop.send("mic", on=True, fresh=True)
        await self.see(f"{EYES} === 'Nova benutzt die Kamera am Laptop. Hol den Ton hierher, dann nimmt sie diese.'")
        for name, width, height in (("aussen", 400, 900), ("innen", 750, 830), ("aussen-quer", 960, 400)):
            with self.subTest(name):
                await self.size(width, height)
                await self.fits()
                self.assertEqual(await self.missed("#bring", *MODES, "#mute", "#toggle", "#compose textarea"), [])
                await self.picture(f"kamera-am-laptop-{name}")
        laptop.send("stop")
        await self.see(f"{EYES} === null")

    async def test_a_quiet_phone_ends_the_talk_after_a_time_of_choice(self):
        await self.show()
        await self.page.run("(({ form }) => { form.idle_minutes.value = '30'; form.idle_minutes.dispatchEvent(new Event('change', { bubbles: true })); })(document.querySelector('#settings [name=idle_minutes]'))")
        async with asyncio.timeout(5):
            while self.dialog.settings.idle_minutes != 30:
                await asyncio.sleep(0.02)

    # --- Auswahl

    async def test_every_mode_names_its_model_and_has_its_own_choice(self):
        await self.show(vision_model="muse")
        names = "[...document.querySelectorAll('#modes label')].map((label) => label.querySelector('small').textContent).join()"
        await self.see(f"{names} === 'Gemma,Muse,Gemma,Muse'")
        for field, value in (("voice_model", "gemma"), ("vision_model", "muse"), ("screen_model", "gemma"), ("mcp_model", "muse")):
            found = await self.page.run(f"(({{ value, options }}) => [value, [...options].map((option) => option.value).sort().join()])(document.querySelector('#settings [name={field}]'))")
            self.assertEqual(found, [value, "gemma,muse"])
        await self.page.run("(({ form }) => { form.screen_model.value = 'muse'; form.screen_model.dispatchEvent(new Event('change', { bubbles: true })); })(document.querySelector('#settings [name=screen_model]'))")
        await self.see(f"{names} === 'Gemma,Muse,Muse,Muse'")
        self.assertEqual((self.dialog.settings.screen_model, self.model.commands), ("muse", []))  # Fuer andere Modi merkt Nova es sich nur.
        self.assertEqual(self.page.problems, [])

    # --- Laden

    async def test_while_it_loads_neither_sound_nor_pictures_leave_the_page(self):
        await self.show(mode="vision")
        await self.click("#toggle")
        await self.talk()
        await self.see("document.querySelector('#view video').videoWidth > 0")
        self.assertEqual((await self.page.run(BAR), await self.page.run("document.querySelector('#detail').textContent")), (None, ""))
        self.model.loaded.clear()
        await self.mode("mcp")
        await self.line(f"Muse wird geladen. {WAIT}")
        self.assertEqual((await self.page.run("document.querySelector('#state').value"), await self.page.run(BAR)), ("Lädt", -1))
        await self.silence()
        await self.picture("laedt")
        self.model.pause = 0.05
        self.model.loaded.set()
        await self.see(f"/^Muse liest sich ein, \\d+ %\\. {WAIT}$/.test(document.querySelector('#detail').textContent) && {BAR} > 0")
        await self.silence()
        await self.picture("liest")
        self.model.pause = 0
        await self.talk()
        await self.line("")
        self.assertIsNone(await self.page.run(BAR))
        self.assertEqual(self.page.problems, [])

    async def test_a_microphone_that_opens_while_it_loads_stays_mute(self):
        self.model.loaded.clear()
        await self.show()
        await self.click("#toggle")
        await self.line(f"Gemma wird geladen. {WAIT}")
        await self.see(f"{OPEN} !== null")
        await self.silence()
        self.model.loaded.set()
        await self.talk()

    async def test_whoever_was_mute_before_stays_mute(self):
        await self.show()
        await self.click("#toggle")
        await self.talk()
        await self.click("#mute")
        await self.line("Das Mikrofon ist stumm.")
        await self.mode("mcp")
        await self.see("document.body.dataset.phase === 'loading'")
        await self.see("document.body.dataset.phase === 'listening'")
        await self.line("Das Mikrofon ist stumm.")
        await self.silence()

    async def test_without_a_talk_the_click_loads_visibly(self):
        await self.show()
        self.model.loaded.clear()
        await self.mode("mcp")
        await self.line("Muse wird geladen.")
        self.assertEqual((await self.page.run("[document.querySelector('#state').value, document.querySelector('#toggle').textContent]"), await self.page.run(BAR)), (["Aus", "Gespräch starten"], -1))
        self.model.loaded.set()
        await self.line("")
        self.assertIsNone(await self.page.run(BAR))
        await self.click("#toggle")
        await self.talk()
        self.assertEqual(self.model.log.count("Muse startet"), 1)

    async def test_cancel_ends_the_talk_but_not_the_loading(self):
        self.model.loaded.clear()
        await self.show(mode="mcp")
        await self.click("#toggle")
        await self.line(f"Muse wird geladen. {WAIT}")
        await self.type("Wie spät ist es?")
        await self.see("document.querySelector('#talk .you.partial')?.innerText === 'Wie spät ist es?'")
        self.assertEqual(await self.page.run("document.querySelector('#toggle').textContent"), "Abbrechen")
        await self.click("#toggle")
        await self.line("Muse wird geladen.")
        await self.see(f"document.querySelector('#talk .you') === null && {OPEN} === null")
        self.model.loaded.set()
        await self.line("")
        self.assertEqual((self.dialog.phase, self.dialog.model_state()["state"], self.model.asked), ("off", "ready", []))

    async def test_what_was_typed_while_it_loads_is_answered_once(self):
        await self.show()
        await self.click("#toggle")
        await self.talk()
        self.model.loaded.clear()
        self.model.answers = ["Halb neun."]
        await self.mode("mcp")
        await self.line(f"Muse wird geladen. {WAIT}")
        await self.type("Wie spät ist es?")
        await self.see("document.querySelector('#talk .you.partial') !== null")
        self.model.loaded.set()
        await self.see("document.querySelector('#talk .agent:last-child')?.innerText === 'Halb neun.' && document.querySelector('#talk .partial') === null")
        self.assertEqual((len(self.model.asked), await self.page.run("document.querySelectorAll('#talk .you').length")), (1, 1))

    # --- PC Vision

    def windows(self, *windows) -> Desk:
        """Ein PC mit erfundenen Fenstern, hier „notiz.txt“ und „Rechnung“"""
        for name, value in (("_TICK", 0.01), ("_CHECK", 0.02)):
            self.enterContext(unittest.mock.patch.object(screen, name, value))
        return Desk(self, *(windows or (EDITOR, replace(EDITOR, handle=8, process=5, title="Rechnung"))))

    async def pick(self, title: str) -> None:
        await self.see(f"{CHOICE}.some((one) => one.includes({json.dumps(title)}))")
        await self.page.run(f"[...document.querySelectorAll('#screens .source')].find((one) => one.innerText.includes({json.dumps(title)})).click()")
        self.assertFalse(await self.page.run("document.querySelector('#screens').open"))

    async def until(self, condition) -> None:
        async with asyncio.timeout(8):
            while not condition():
                await asyncio.sleep(0.02)

    async def test_the_choice_shows_what_there_is(self):
        self.windows(EDITOR, replace(EDITOR, handle=8, process=5, title="Rechnung", minimized=True))
        await self.show(screen_source="window:7")
        self.assertIsNone(await self.page.run(SIGHT))
        await self.mode("screen")
        await self.see(f"{CHOICE}.length === 3")
        self.assertEqual(await self.page.run(CHOICE), ["notiz.txt Programm 4711", "Ganzer Bildschirm", "Minimiert Rechnung Programm 5"])  # Oben, was zuletzt zu sehen war
        await self.see("[...document.querySelectorAll('#screens img')].map(({ naturalWidth }) => naturalWidth).join() === '320,320'")
        self.assertTrue(await self.page.run("[...document.querySelectorAll('#screens img')].every((picture) => picture.offsetHeight <= picture.parentElement.offsetHeight)"))
        await self.picture("auswahl")
        await self.click("#screens [data-close]")
        await self.see(f"{SIGHT} === {json.dumps(UNSEEN)}")
        self.assertEqual((self.dialog.sight, self.page.problems), (NOTHING, []))

    async def test_the_page_tells_what_nova_sees(self):
        desk = self.windows()
        await self.show()
        await self.click("#toggle")
        await self.talk()
        view = await self.join(self.pair(), "view")
        await self.mode("screen")
        await self.pick("notiz.txt")
        await self.see(f"{SIGHT} === 'Nova sieht: notiz.txt'")
        await self.until(lambda: self.dialog._camera.newest)
        self.assertNotIn(PICTURE, self.received)  # Aufgenommen wird nicht mehr im Browser.
        await self.picture("sieht")
        self.assertEqual(await self.missed("#share", "#unshare", least=10), [])
        for name, line in (("hidden", "Nova sieht gerade nichts: notiz.txt ist minimiert."), ("locked", "Nova sieht gerade nichts: Der PC ist gesperrt.")):
            setattr(desk, name, True)
            await self.see(f"{SIGHT} === {json.dumps(line)}")
            await self.picture(f"sieht-{name}")
            setattr(desk, name, False)
            await self.see(f"{SIGHT} === 'Nova sieht: notiz.txt'")
        await self.click("#share")  # Andere Auswahl
        await self.pick("Rechnung")
        await self.see(f"{SIGHT} === 'Nova sieht: Rechnung'")
        await self.page.call("Page.reload")
        await self.see(f"{SIGHT} === 'Nova sieht: Rechnung'")
        desk.windows.clear()
        await self.see(f"{SIGHT} === 'Rechnung ist nicht mehr da. Wähle etwas anderes.'")
        self.assertFalse(await self.page.run("document.querySelector('#unshare').checkVisibility()"))
        await self.picture("sieht-nicht-mehr")
        view.send("share", source="monitor:1")  # Vom Handy aus
        await self.see(f"{SIGHT} === 'Nova sieht: Ganzer Bildschirm'")
        await self.click("#unshare")
        await self.see(f"{SIGHT} === {json.dumps(UNSEEN)}")
        self.assertEqual((self.dialog.sight, view.last("sight"), self.page.problems), (NOTHING, {"type": "sight", **NOTHING}, []))
        await self.mode("voice")
        await self.see(f"{SIGHT} === null")

    async def test_a_window_that_is_gone_can_not_be_chosen(self):
        desk = self.windows()
        await self.show(mode="screen")
        await self.click("#share")
        await self.see(f"{CHOICE}.length === 3")
        desk.windows.clear()
        await self.pick("Rechnung")
        await self.see("document.querySelector('#notices').innerText.includes('Das gibt es am PC nicht mehr. Wähle etwas anderes.')")
        self.assertEqual(await self.page.run(SIGHT), UNSEEN)

    async def test_the_window_is_chosen_while_it_loads(self):
        self.windows()
        await self.show(screen_model="muse")
        await self.click("#toggle")
        await self.talk()
        self.model.loaded.clear()
        await self.mode("screen")
        await self.line(f"Muse wird geladen. {WAIT}")
        await self.pick("notiz.txt")
        await self.silence()
        self.assertIsNone(self.dialog._camera.newest)
        self.model.loaded.set()
        await self.talk()
        await self.until(lambda: self.dialog._camera.newest)

    async def test_the_talk_begins_while_the_choice_is_open(self):
        self.windows()
        await self.show(mode="screen")
        await self.see(f"{SIGHT} === {json.dumps(UNSEEN)}")
        self.assertEqual(await self.page.run(CHOICE), [])  # Von allein fragt die Seite nicht danach.
        await self.click("#toggle")
        await self.talk()
        await self.pick("notiz.txt")
        await self.until(lambda: self.dialog._camera.newest)
        await self.click("#toggle")
        await self.see("document.body.dataset.phase === 'off'")
        await self.click("#share")
        await self.pick("notiz.txt")
        await self.see(f"{SIGHT} === 'Nova sieht: notiz.txt'")
        await self.click("#toggle")
        await self.talk()
        self.assertEqual(await self.page.run(CHOICE), [])  # Gewaehlt ist schon.
        await self.until(lambda: self.dialog._camera.newest)

    async def test_whoever_types_first_chooses_first(self):
        self.windows()
        for wanted in ("notiz.txt", None):
            with self.subTest(wanted):
                await self.show(mode="screen")
                self.model.answers = ["Eine Notiz."]
                before = len(self.model.asked)
                await self.type("Was siehst du?")
                await self.see(f"{CHOICE}.length === 3")
                await asyncio.sleep(0.2)
                self.assertFalse(self.dialog.running)
                if wanted:
                    await self.pick(wanted)
                else:
                    await self.click("#screens [data-close]")
                await self.until(lambda: len(self.model.asked) > before)
                self.assertEqual("image_url" in str(self.model.asked[before]), bool(wanted))

    async def test_a_change_of_mode_elsewhere_closes_the_choice(self):
        self.windows()
        await self.show()
        core = await self.elsewhere()
        await self.mode("screen")
        await self.see(f"{CHOICE}.length === 3")
        core.send("mode", mode="voice")
        await self.see("!document.querySelector('#screens').open")
        core.send("mode", mode="screen")
        await self.see(f"{SIGHT} === {json.dumps(UNSEEN)}")
        self.assertFalse(await self.page.run("document.querySelector('#screens').open"))  # Gewaehlt wird dort, wo jemand den Modus gewechselt hat.

    async def test_the_app_asks_at_once_while_it_is_in_sight(self):
        """Liegt die Leiste nur ueber einem Teil der App, verbindet diese sich danach nicht neu. Waehlt jemand am PC, fragt nur der PC."""
        self.windows()
        core = await self.in_the_app(400, 900)
        for device, count in (("pc", 0), (core.scope["device"], 3)):
            with self.subTest(device):
                self.dialog._send({"type": "mode", "mode": "screen", "by": device})
                await self.see(f"{SIGHT} === {json.dumps(UNSEEN)}")
                await asyncio.sleep(0.3)
                self.assertEqual(len(await self.page.run(CHOICE)), count)
                self.dialog._send({"type": "mode", "mode": "voice", "by": device})
                await self.see(f"{SIGHT} === null && !document.querySelector('#screens').open")
        await self.mode("screen")
        await self.see(f"{CHOICE}.length === 3")
        await self.page.run("says({ type: 'back' })")
        self.dialog._send({"type": "mode", "mode": "screen", "by": core.scope["device"]})  # Kommt zurueck, wenn die Auswahl vielleicht schon wieder zu ist.
        await asyncio.sleep(0.3)
        self.assertEqual(await self.page.run(CHOICE), [])

    async def test_the_app_asks_for_what_its_bar_can_not(self):
        """Die Leiste des Assistenten kennt nur den Modus. Ausgewaehlt wird in der Seite, sobald sie sich danach verbindet."""
        self.windows()
        core = await self.in_the_app(400, 900)
        await self.cover(True)
        core.send("mode", mode="screen")
        await self.until(lambda: self.dialog.settings.mode == "screen")
        await self.cover(False)
        await self.see(f"{CHOICE}.length === 3")
        await self.see("[...document.querySelectorAll('#screens img')].filter(({ naturalWidth }) => naturalWidth === 320).length === 3")
        small = "[...document.querySelectorAll('#screens button')].filter((item) => item.offsetHeight < 48 || item.offsetWidth < 48).length"
        self.assertEqual((await self.page.run(small), await self.page.run("(({ scrollWidth, clientWidth }) => scrollWidth - clientWidth)(document.querySelector('#screens'))")), (0, 0))
        await self.picture("handy-auswahl")
        await self.page.run("says({ type: 'back' })")
        await self.see("!document.querySelector('#screens').open")
        await self.cover(True)
        await self.cover(False)
        await self.see("document.body.dataset.phase === 'listening'")
        self.assertEqual(await self.page.run(CHOICE), [])  # Einmal gefragt genuegt.
        await self.click("#share")
        await self.pick("notiz.txt")
        await self.see(f"{SIGHT} === 'Nova sieht: notiz.txt'")
        self.assertEqual(await self.missed("#share", "#unshare", *MODES, "#compose textarea", "#mute", "#toggle"), [])
        await self.fits()
        await self.picture("handy-sieht")

    async def test_after_a_new_start_the_app_asks_again(self):
        """Mit dem Modus und mit dem Gespraech endet auch die Freigabe. Ist die App dabei verdeckt, erfaehrt ihre Seite nur, dass Nova nichts mehr sieht."""
        self.windows()
        core = await self.in_the_app(400, 900, mode="screen")
        await self.click("#share")
        await self.pick("notiz.txt")
        await self.see(f"{SIGHT} === 'Nova sieht: notiz.txt'")
        await self.cover(True)
        for mode in ("voice", "screen"):
            core.send("mode", mode=mode)
            await self.until(lambda mode=mode: self.dialog.settings.mode == mode)
        await self.cover(False)
        await self.pick("notiz.txt")
        await self.see(f"{SIGHT} === 'Nova sieht: notiz.txt'")
        await self.click("#unshare")  # Wer die Freigabe selbst beendet, will nicht gefragt werden.
        await self.see(f"{SIGHT} === 'Nova sieht deinen Bildschirm noch nicht.'")
        await self.cover(True)
        await self.cover(False)
        await self.see("document.body.dataset.phase === 'listening'")
        self.assertEqual(await self.page.run(CHOICE), [])

    async def test_what_nova_sees_fits_on_every_display(self):
        desk = self.windows(replace(EDITOR, title="Ein sehr langer Titel, wie ihn manche Webseiten haben, weil sie alles auf einmal sagen wollen - Google Chrome"))
        for name, width, height in (("aussen", 400, 900), ("innen", 750, 830), ("schmal", 360, 740), ("tastatur", 400, 520), ("quer", 830, 420)):
            with self.subTest(name):
                await self.in_the_app(width, height, mode="screen")
                await self.click("#share")
                await self.pick("Ein sehr langer Titel")
                await self.see(f"{SIGHT}?.startsWith('Nova sieht: Ein')")
                desk.hidden = True
                await self.see(f"{SIGHT}?.endsWith('ist minimiert.')")
                self.assertEqual(await self.missed("#share", "#unshare", *MODES, "#compose textarea", "#mute", "#toggle"), [])
                self.assertLess(await self.page.run("document.querySelector('#sight').offsetHeight"), 90)
                await self.fits()
                await self.picture(f"sieht-nichts-{name}")
                desk.hidden = False

    # --- Mitten im Gespraech und bei einem Ausfall

    async def test_reading_anew_leaves_the_microphone_on(self):
        await self.show(mode="mcp")
        await self.click("#toggle")
        await self.talk()
        self.model.pause = 0.03
        self.dialog._on_settings({"name": "Mia"})
        self.dialog._quiet_since = -10.0
        await self.see(f"/^Muse liest sich neu ein, \\d+ %\\.$/.test(document.querySelector('#detail').textContent) && {BAR} > 0")
        self.assertEqual(await self.page.run("document.querySelector('#state').value"), "Hört zu")
        await self.talk()
        self.model.pause = 0
        await self.line("")

    async def test_the_page_says_why_muse_is_missing(self):
        """Auch wenn noch keine Seite offen war, als es schiefging, wie beim Programmstart"""
        self.model.model.unlink()
        with self.assertLogs("agent.dialog", "ERROR"):
            await self.show(mode="mcp", before=lambda: self.dialog.preload())
        await self.line("Muse ist ausgefallen, es antwortet Gemma.")
        await self.see("/muse.gguf/.test(document.querySelector('#notices').innerText)")
        self.assertIsNone(await self.page.run(BAR))

    async def test_loading_is_visible_on_a_phone(self):
        await self.on_a_phone("hoch", 412, 840)

    async def test_loading_is_visible_on_a_phone_held_sideways(self):
        await self.on_a_phone("quer", 840, 390)

    async def on_a_phone(self, name: str, width: int, height: int) -> None:
        self.model.loaded.clear()
        await self.show(phone=(width, height), mode="mcp")
        await self.click("#toggle")
        await self.line(f"Muse wird geladen. {WAIT}")
        await self.picture(f"handy-{name}")
        self.assertEqual(await self.missed("#state", "#detail", "#progress", "#toggle", "#compose textarea", "#modes label:last-child small", least=1), [])
        await self.fits()

    # --- Zur falschen Zeit: zu schnell geklickt, zu langsam geladen, gerade nicht hingesehen

    async def test_who_gave_the_sound_away_no_longer_ends_the_talk(self):
        await self.show(phone=(400, 900), spies=DEADLINES)
        await self.click("#toggle")
        await self.talk()
        await self.cover(True)
        pc = await self.join(None, "full")
        pc.send("start")
        pc.send("mic", on=True, fresh=True)
        await asyncio.sleep(5)  # Nach 45 Sekunden im Hintergrund beendet die Seite ihr Gespraech. Hier laeuft es laengst am PC.
        self.assertEqual((self.agent.clients.holder, self.dialog.running), ("pc", True))

    async def test_the_sound_gets_a_second_chance(self):
        broken = """{ const real = AudioWorklet.prototype.addModule; window.broken = true;
          AudioWorklet.prototype.addModule = function (path) { return real.call(this, broken ? "js/fehlt.js" : path); }; }"""
        await self.show(spies=broken)
        await self.click("#toggle")
        await self.see("document.querySelector('#notices').innerText.includes('Der Ton lässt sich nicht abspielen.')")
        await self.see("document.body.dataset.phase === 'off'")
        await self.page.run("broken = false")
        await self.click("#toggle")
        await self.talk()
        self.page.problems.clear()  # Die fehlende Datei war Absicht.

    async def test_stopping_and_starting_in_one_breath(self):
        """Der Ton der Seite ruht eine Sekunde nach dem Ende. Da hatte das naechste Gespraech schon begonnen, und Nova war taub und stumm."""
        slow = """{ const real = AudioContext; window.contexts = []; window.AudioContext = class extends real { constructor(...all) { super(...all); contexts.push(this); } };
          const media = navigator.mediaDevices, get = media.getUserMedia.bind(media);
          media.getUserMedia = async (wanted) => { await new Promise((go) => setTimeout(go, 400)); return get(wanted); }; }"""
        await self.show(phone=(400, 900), spies=slow)
        await self.click("#toggle")
        await self.talk()
        await self.click("#toggle")
        await asyncio.sleep(0.3)
        await self.click("#toggle")
        await asyncio.sleep(2.5)
        self.assertEqual(await self.page.run("contexts.map((context) => context.state)"), ["running"])
        await self.talk()

    async def test_another_microphone_chosen_while_muted(self):
        await self.show()
        await self.click("#toggle")
        await self.talk()
        await self.see("document.querySelector('#microphone').options.length > 2")
        for number in (2, 1):
            await self.click("#mute")
            await self.page.run(f"((list) => {{ list.selectedIndex = {number}; list.dispatchEvent(new Event('change', {{ bubbles: true }})); }})(document.querySelector('#microphone'))")
            await self.see("microphones.at(-1).readyState === 'live' && microphones.at(-1).label === document.querySelector('#microphone').selectedOptions[0].textContent")
            self.assertFalse(await self.page.run(OPEN))  # Stumm bleibt stumm.
            await self.click("#mute")
            await self.talk()

    async def test_saving_twice_sets_one_reminder(self):
        slow = "{ const real = fetch; window.fetch = async (...all) => { await new Promise((go) => setTimeout(go, 500)); return real(...all); }; }"
        await self.show(spies=slow)
        await self.click("#open-reminders")
        await self.click("#reminder-new")
        await self.page.run("document.querySelector('#reminders [name=text]').value = 'Zahnarzt'")
        for _ in range(2):
            await self.click("#reminders form button.main")
            await asyncio.sleep(0.2)
        await self.see("document.querySelector('#reminders form').hidden")
        await asyncio.sleep(0.5)
        self.assertEqual([plan.text for plan in self.dialog.bell.shelf.plans], ["Zahnarzt"])
        await self.click("#reminder-new")
        self.assertFalse(await self.page.run("document.querySelector('#reminders form button.main').disabled"))

    async def test_one_key_does_not_free_all_tools(self):
        """Chrome waehlt bei geschlossener Liste mit dem Pfeil sofort aus. Das Erste darf deshalb nicht „Frei“ sein."""
        await self.show()
        config = read_config({"name": "Kalender", "transport": "http", "url": "https://beispiel.de/mcp", "enabled": False})
        self.agent.hub.connections["Kalender"] = connection = mcp_hub.Connection(self.agent.hub, config)
        connection.tools = [ToolInfo("Kalender", "weg", "weg", "Löschen", "", {}, False, True)]
        self.agent._on_mcp()
        await self.click("#open-servers")
        await self.see("document.querySelector('#server-list summary') !== null")
        choices = "[...document.querySelectorAll('#server-list select')].map((list) => [...list.options].map((one) => one.textContent))"
        self.assertEqual(await self.page.run(choices), [["Ändern auf", "Nachfragen", "Aus", "Frei"], ["Frei", "Nachfragen", "Aus"]])

    async def test_the_numbers_of_the_model_do_not_stand_still(self):
        """Das „Fertig“ kam, waehrend die App verdeckt war."""
        await self.show(phone=(400, 900), app=True)
        for lane, work in (("talk", ""), ("aside", "PDF")):
            self.dialog._outlet({"type": "tokens", "lane": lane, "state": "writing", "input": 5000, "fresh": 300, "read": 300, "output": 120, "rate": 9.1, "work": work, "model": "Muse"})
        await self.see("document.querySelectorAll('#tokens strong').length === 2")
        await self.cover(True)
        await asyncio.sleep(0.3)
        await self.cover(False)
        await self.see("document.querySelectorAll('#tokens strong').length === 0 && document.querySelector('#tokens [data-lane=aside]').hidden")

    async def test_the_pace_has_a_name_for_screen_readers(self):
        await self.show()
        self.assertEqual(await self.page.run("[...document.querySelector('[name=speed]').labels].map((label) => label.firstChild.data)"), ["Tempo"])

    async def test_the_microphone_is_not_left_open_for_a_talk_elsewhere(self):
        """Chrome fragt am PC noch nach dem Mikrofon, da beginnt das Gespraech am Handy."""
        slow = """{ const media = navigator.mediaDevices, get = media.getUserMedia.bind(media);
          media.getUserMedia = async (wanted) => { await new Promise((go) => setTimeout(go, 1500)); return get(wanted); }; }"""
        await self.show(spies=slow)
        await self.click("#toggle")
        await asyncio.sleep(0.5)
        await self.elsewhere()
        await self.see("microphones.length > 0")
        await asyncio.sleep(0.5)
        self.assertEqual(await self.page.run("microphones.map((one) => one.readyState)"), ["ended"])


if __name__ == "__main__":
    unittest.main()
