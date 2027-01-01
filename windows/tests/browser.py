"""Prueft die Oberflaeche in echtem Chrome mit simuliertem Mikrofon und simulierter Kamera, ohne Ton auf den Lautsprechern.

    .venv/Scripts/python.exe -m tests.browser [sprache|vision|tippen|pc|notizen|handy|handy-notizen …] [--port 8420] [--bilder ordner]

Der Agent muss laufen, am besten mit --notizen und einem leeren Ordner: Jeder Durchgang beginnt mit einem leeren Verlauf. „pc“ zeigt kurz ein
eigenes Fenster und gibt nur dieses frei. „notizen“ laesst etwas notieren, eine Datei schreiben und laedt sie herunter. „handy“ stellt ein
Smartphone nach, koppelt es und entfernt es wieder. Der Agent braucht dafuer --handy-adresse 127.0.0.2, damit nichts ins Netzwerk geht.
Chrome bekommt ein eigenes, leeres Profil im Temp-Ordner.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import wave
import zipfile
from pathlib import Path

import httpx
import numpy as np
import soxr
import websockets
from PIL import Image, ImageOps

from agent import chrome
from agent.tts import RATE, Speaker

from .partner import HAS_HISTORY

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
PHOTO = Path(__file__).parent / "images" / "coffee.png"

MODES = {"vision": "vision", "handy": "vision", "pc": "screen"}
# Sekunden Stille und Saetze im Wechsel, gezaehlt ab dem Oeffnen des Mikrofons
SPOKEN = {
    "sprache": [6.0, "Wie heißt der längste Fluss in Deutschland?", 5.0, "Erzähl mir bitte etwas über Hamburg und den Hafen.", 4.5, "Stopp, das reicht.", 6.0],
    "vision": [7.0, "Was siehst du gerade auf dem Bild?", 12.0],
    "tippen": [30.0],
    "pc": [9.0, "Welchen Fehlercode siehst du auf dem Bildschirm?", 9.0, "Wie heißt der Kunde im Code?", 9.0],
    "handy": [8.0, "Was siehst du gerade auf dem Bild?", 12.0],
    "notizen": [1.0],
    "handy-notizen": [1.0],
}


async def speech(script: list[float | str], file: Path) -> None:
    speaker, parts = Speaker(), []
    for item in script:
        if isinstance(item, str):
            sound = await speaker.say(item, "piper:thorsten")
            parts.append(soxr.resample(sound.astype(np.float32) / 32768, RATE, 48000))
        else:
            parts.append(np.zeros(int(item * 48000), np.float32))
    samples = np.concatenate(parts) + np.random.default_rng(1).normal(0, 0.0003, sum(map(len, parts)))
    with wave.open(str(file), "wb") as target:
        target.setparams((1, 2, 48000, 0, "NONE", ""))
        target.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())


def film(file: Path) -> None:
    """Ein Foto als kurzer Film, wie ihn Chrome als Kamera annimmt: aneinandergehaengte JPEG-Bilder."""
    frame = io.BytesIO()
    ImageOps.fit(Image.open(PHOTO).convert("RGB"), (1280, 720)).save(frame, "JPEG", quality=90)
    file.write_bytes(frame.getvalue() * 10)


WINDOW = "Sprachagent Testfenster"
SHOW = f"""
import tkinter
window = tkinter.Tk()
window.title({WINDOW!r})
window.geometry("1920x1080+40+40")
picture = tkinter.PhotoImage(file=r"{Path(__file__).parent / 'images' / 'bildschirm.png'}")
tkinter.Label(window, image=picture, borderwidth=0).pack()
window.after(90000, window.destroy)
window.mainloop()
"""
MOBILE = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Mobile Safari/537.36"


class Desk:
    """Was am PC im Fenster „Handy verbinden“ geschieht"""

    def __init__(self, port: int) -> None:
        home = f"http://127.0.0.1:{port}"
        self._client = httpx.Client(base_url=home, headers={"Origin": home}, trust_env=False)
        self._client.get("/")

    def call(self, method: str, path: str = "", **body: object) -> dict:
        return self._client.request(method, f"/api/phones{path}", json=body).raise_for_status().json()

    async def invite(self) -> str:
        """Zugang oeffnen und einen Code holen. Liefert die Adresse aus dem QR-Code."""
        self.call("POST", on=True)
        for _ in range(50):
            if (state := self.call("POST", on=True))["open"]:
                return f"{state['url']}#{self.call('POST', '/code')['code']}"
            await asyncio.sleep(0.2)
        raise RuntimeError(state["detail"])


class Page(chrome.Page):
    """Dazu, was nur Tests brauchen: Fehler der Seite, warten und Bilder"""

    def __init__(self, socket: websockets.ClientConnection) -> None:
        super().__init__(socket, self._note)
        self.problems: list[str] = []

    def _note(self, method: str, params: dict) -> None:
        if method == "Runtime.exceptionThrown":
            details = params["exceptionDetails"]
            self.problems.append(details.get("exception", {}).get("description") or details["text"])
        elif method == "Log.entryAdded" and params["entry"]["level"] == "error":
            self.problems.append(params["entry"]["text"] + " " + params["entry"].get("url", ""))

    async def until(self, script: str, seconds: float) -> bool:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while not await self.run(script):
                    await asyncio.sleep(0.1)
                return True
        return False

    async def picture(self, file: Path) -> None:
        file.write_bytes(base64.b64decode((await self.call("Page.captureScreenshot", format="png"))["data"]))


LINES = """[...document.querySelectorAll('#talk > li')].filter(l => !l.hidden).map(l => l.classList[0] + ': ' + l.innerText.replace(/\\n+/g, ' / ') + (l.querySelector('img') ? ' [Bild]' : ''))"""


async def scenario(name: str, port: int, pictures: Path, may_forget: bool) -> bool:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        sound, video = Path(folder, "nutzer.wav"), Path(folder, "kamera.mjpeg")
        await speech(SPOKEN[name], sound)
        film(video)
        desk = Desk(port) if name.startswith("handy") else None
        home = await desk.invite() if desk else f"http://127.0.0.1:{port}/"
        window = subprocess.Popen([sys.executable, "-c", SHOW]) if name == "pc" else None
        chrome = subprocess.Popen(
            [
                CHROME, "--headless=new", "--mute-audio", "--no-first-run", "--window-size=1280,760", "--remote-debugging-port=0",
                f"--user-data-dir={folder}\\profil", "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                f"--use-file-for-fake-audio-capture={sound}%noloop", f"--use-file-for-fake-video-capture={video}",
                "--screen-info={5120x1440}", "about:blank",
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        try:
            entry = Path(folder, "profil", "DevToolsActivePort")
            while not entry.exists() or not entry.read_text().strip():
                await asyncio.sleep(0.1)
            debug = entry.read_text().split()[0]
            pages = httpx.get(f"http://127.0.0.1:{debug}/json/list", trust_env=False).json()
            address = next(page["webSocketDebuggerUrl"] for page in pages if page["type"] == "page")
            async with websockets.connect(address, max_size=None) as socket:
                page = Page(socket)
                await page.call("Runtime.enable")
                await page.call("Log.enable")
                await page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "dark"}])
                if desk:
                    agent = {"platform": "Android", "platformVersion": "16", "architecture": "", "model": "Testhandy", "mobile": True}
                    await page.call("Emulation.setUserAgentOverride", userAgent=MOBILE, userAgentMetadata=agent)
                    await page.call("Emulation.setDeviceMetricsOverride", width=412, height=840, deviceScaleFactor=2, mobile=True)
                await page.call("Page.navigate", url=home)
                await asyncio.sleep(2)
                if desk:  # Die Warnung vor dem selbst ausgestellten Zertifikat. Statt „Weiter zu …“ nimmt Chrome auch dieses Wort an.
                    for letter in "thisisunsafe":
                        await page.call("Input.dispatchKeyEvent", type="char", text=letter)
                    await asyncio.sleep(2)
                    page.problems.clear()
                await page.until("document.body.dataset.phase === 'off' && !document.querySelector('#detail').textContent", 60)
                if await page.run("document.querySelector('#talk > li') !== null") and not may_forget:
                    raise SystemExit(HAS_HISTORY)
                await page.run("document.querySelector('#forget').click(); document.querySelector('#forget').click()")
                if name.endswith("notizen"):
                    return await noting(page, name, pictures, Path(folder, "geladen"))
                return await converse(page, name, pictures)
        finally:
            if window:
                window.terminate()
            if desk:
                for device in desk.call("POST", on=False)["devices"]:
                    if device["name"] == "Testhandy":
                        desk.call("DELETE", f"/{device['id']}")
            chrome.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                chrome.wait(5)


async def noting(page: Page, name: str, pictures: Path, folder: Path) -> bool:
    """Etwas notieren, eine Datei schreiben lassen, sie herunterladen und das Thema wieder loeschen"""

    async def write(text: str) -> None:
        await page.run(f"document.querySelector('#compose textarea').value = {json.dumps(text)}; document.querySelector('#compose').requestSubmit()")

    async def press(selector: str, label: str) -> None:
        await page.run(f"[...document.querySelectorAll({json.dumps(selector)})].find((item) => item.textContent.includes({json.dumps(label)})).click()")

    folder.mkdir()
    await page.call("Browser.setDownloadBehavior", behavior="allow", downloadPath=str(folder))
    problems = []
    await write("Notier dir bitte zum Thema Probestück, dass die Bretter 40 Euro kosten.")
    if not await page.until("document.querySelector('#talk .note[data-state=done]') !== null", 60):
        problems.append("Es wurde nichts notiert.")
    await asyncio.sleep(3)
    await write("Schreib mir daraus bitte eine Excel-Tabelle mit den Kosten vom Probestück.")
    if await page.until("document.querySelector('#talk .note .downloads') !== null", 120):
        await page.run("document.querySelector('#talk .note .downloads .main').click()")
        await press("#talk .note .downloads a", "PDF")
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(10):
                while len([file for file in folder.iterdir() if file.suffix in (".xlsx", ".pdf")]) < 2:
                    await asyncio.sleep(0.1)
        files = {file.suffix: file for file in folder.iterdir()}
        print(f"--- {name}", *(f"geladen: {file.name}, {file.stat().st_size} Bytes" for file in files.values()), sep="\n")
        if ".xlsx" not in files or "xl/workbook.xml" not in zipfile.ZipFile(files[".xlsx"]).namelist():
            problems.append("Die Excel-Datei kam nicht an.")
        if ".pdf" not in files or not files[".pdf"].read_bytes().startswith(b"%PDF"):
            problems.append("Die PDF-Datei kam nicht an.")
    else:
        problems.append("Es entstand keine Datei.")
    await page.picture(pictures / f"{name}-1.png")
    print(*await page.run(LINES), sep="\n")
    await page.run("document.querySelector('#talk .note .link').click()")
    await asyncio.sleep(1)
    await page.picture(pictures / f"{name}-2.png")
    await press("#notes-body button", "Thema löschen")
    await press("#notes-body button", "Mit allen Dateien löschen?")
    if not await page.until("![...document.querySelectorAll('.topics b')].some((item) => item.textContent.includes('Probest'))", 5):
        problems.append("Das Thema ließ sich nicht löschen.")
    await page.run("document.querySelector('#notes').close(); document.querySelector('#toggle').click()")
    problems += page.problems
    print(*(f"PROBLEM {text}" for text in problems), sep="\n")
    return not problems


async def converse(page: Page, name: str, pictures: Path) -> bool:
    await page.run(f"document.querySelector('[name=mode][value={MODES.get(name, 'voice')}]').click()")
    await asyncio.sleep(0.5)
    if name == "pc":
        ours = f"[...document.querySelectorAll('#screens .source')].find((one) => one.title === {json.dumps(WINDOW)})"
        if not await page.until(f"{ours} !== undefined", 10):
            print("PROBLEM Das Testfenster steht nicht zur Auswahl.")
            return False
        await page.run(f"{ours}.click()")
    if name == "tippen":
        await page.run("document.querySelector('#compose textarea').value = 'Nenne mir drei Städte in Bayern.'; document.querySelector('#compose').requestSubmit()")
    else:
        await page.run("document.querySelector('#toggle').click()")
    length = sum(item if isinstance(item, float) else 2.5 for item in SPOKEN[name]) if name != "tippen" else 8
    shots = {"sprache": (8.5, 16.5, 19.5), "vision": (5, 14), "tippen": (3,), "pc": (4, 18), "handy": (1, 5, 16)}[name]
    begun = asyncio.get_running_loop().time()
    for index, moment in enumerate(shots):
        await asyncio.sleep(max(0, begun + moment - asyncio.get_running_loop().time()))
        await page.picture(pictures / f"{name}-{index + 1}.png")
    await asyncio.sleep(max(0, begun + length - asyncio.get_running_loop().time()))
    lines = await page.run(LINES)
    state = await page.run("({geraete: [...document.querySelectorAll('#devices select')].map(s => s.title), hinweise: document.querySelector('#notices').innerText, zustand: document.body.dataset.phase, messung: document.querySelector('#stats').textContent})")
    await page.run("document.querySelector('#toggle').click()")
    print(f"--- {name}", *lines, json.dumps(state, ensure_ascii=False), *(f"PROBLEM {text}" for text in page.problems), sep="\n")
    return not page.problems


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("scenarios", nargs="*", default=["sprache", "vision", "tippen"])
    parser.add_argument("--port", type=int, default=8420)
    parser.add_argument("--bilder", type=Path, default=Path("logs/bilder"))
    parser.add_argument("--verlauf-loeschen", action="store_true", help="auch einen vorhandenen Verlauf löschen")
    options = parser.parse_args()
    options.bilder.mkdir(parents=True, exist_ok=True)
    results = [await scenario(name, options.port, options.bilder, options.verlauf_loeschen) for name in options.scenarios]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
