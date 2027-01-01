/** Schickt dem Agenten im Modus Vision zwei Kamerabilder je Sekunde. */

import { $ } from "./dom.js";

const PAUSE = 450; // Millisekunden zwischen zwei Bildern
const DRY = 3000; // So lange kein Bild, dann stimmt etwas nicht.
const GONE = "Die Kamera liefert keine Bilder mehr. Vielleicht benutzt sie gerade ein anderes Programm.";

export class Camera {
  /** `devices` weiss, welche Kamera es sein soll. `on`: picture(number, jpeg), blind(): Es kommen keine Bilder mehr, das letzte gilt nicht mehr,
      dry(): noch einmal oeffnen */
  constructor(devices, on) {
    this.devices = devices;
    this.on = on;
    this.panel = $("#view");
    this.video = $("video", this.panel);
    this.note = $("p", this.panel);
    this.renewed = -Infinity; // Zuletzt noch einmal geoeffnet
    // Unter dieser Nummer steht das Bild im Verlauf aller Geraete. Zwei Seiten sollen nicht dieselbe vergeben.
    this.count = Math.floor(Math.random() * 2 ** 31);
  }

  async openCamera(width) {
    this.close();
    const attempt = (this.attempt = Symbol());
    this.panel.hidden = false;
    this.note.textContent = "Kamera wird geöffnet";
    if (!(await this.#take(attempt))) return;
    await this.devices.refresh(); // Android nennt seine Kameras erst, waehrend eine offen ist. Vielleicht ist es gar nicht die richtige.
    const right = this.devices.idOf("camera");
    if (attempt === this.attempt && right && right !== this.track.getSettings().deviceId) {
      this.track.stop();
      await this.#take(attempt);
    }
    if (attempt !== this.attempt) return;
    const { track } = this;
    this.panel.toggleAttribute("data-mirror", track.getSettings().facingMode !== "environment");
    this.video.srcObject = new MediaStream([track]);
    this.video.play().catch(() => {}); // Wird die Kamera gleich wieder geschlossen, bricht der Browser das Abspielen ab.
    this.note.textContent = "Der Agent sieht dieses Bild.";
    const over = () => attempt === this.attempt && this.fail(GONE);
    this.#read(track, width, attempt).then(over, over);
    this.watch = setInterval(() => document.hidden || performance.now() - this.seen < DRY || this.#renew(), 1000);
  }

  /** Nimmt eine andere App die Kamera, sagt Android der Seite nichts davon. Einmal neu oeffnen hilft, wenn sie wieder frei ist, und sagt sonst, woran es
      liegt. */
  #renew() {
    if (performance.now() - this.renewed < 60000) return this.fail(GONE);
    this.renewed = performance.now();
    this.on.dry();
  }

  /** Oeffnet die Kamera, die es nach allem, was bis jetzt bekannt ist, sein soll. false: Inzwischen will sie niemand mehr. */
  async #take(attempt) {
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        video: { ...this.devices.filming, width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 15 } },
      });
    } catch (error) {
      if (attempt === this.attempt) throw error;
      return false;
    }
    const [track] = stream.getVideoTracks();
    if (attempt === this.attempt) this.track = track;
    else track.stop();
    return attempt === this.attempt;
  }

  close() {
    this.attempt = null;
    clearInterval(this.watch);
    this.track?.stop();
    this.reader?.cancel().catch(() => {});
    this.track = this.reader = this.video.srcObject = null;
    this.panel.hidden = true;
    this.video.hidden = false;
    this.panel.removeAttribute("data-refused");
  }

  /** `refused`: Es fehlt die Erlaubnis. In der App hilft dann ein Knopf weiter. */
  fail(text, refused = false) {
    this.close();
    this.panel.hidden = false;
    this.video.hidden = true;
    this.panel.toggleAttribute("data-refused", refused);
    this.note.textContent = text;
    this.on.blind();
  }

  /** Die Kamera liefert viel oefter ein Bild, als eines gebraucht wird. Den Takt gibt sie auch in verdeckten Fenstern weiter vor, wo Zeitgeber fast
      einschlafen. */
  async #read(track, width, attempt) {
    const reader = (this.reader = new MediaStreamTrackProcessor({ track, maxBufferSize: 1 }).readable.getReader());
    let next = 0;
    this.seen = performance.now();
    for (;;) {
      const { value: frame, done } = await reader.read();
      if (attempt !== this.attempt) return frame?.close();
      if (done) return;
      this.seen = performance.now();
      if (performance.now() < next) {
        frame.close();
        continue;
      }
      next = performance.now() + PAUSE;
      const jpeg = await this.#pack(frame, width).catch(() => null);
      if (jpeg && attempt === this.attempt) this.on.picture(++this.count, jpeg);
    }
  }

  async #pack(frame, width) {
    const scale = Math.min(1, width / Math.max(frame.displayWidth, frame.displayHeight));
    const canvas = new OffscreenCanvas(Math.max(1, Math.round(frame.displayWidth * scale)), Math.max(1, Math.round(frame.displayHeight * scale)));
    const pen = canvas.getContext("2d");
    pen.imageSmoothingQuality = "high";
    pen.drawImage(frame, 0, 0, canvas.width, canvas.height);
    frame.close();
    return (await canvas.convertToBlob({ type: "image/jpeg", quality: 0.85 })).arrayBuffer();
  }
}
