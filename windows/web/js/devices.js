/** Auswahl von Mikrofon, Lautsprecher und Kamera. Ohne eigene Wahl gilt immer das aktuelle Standardgeraet von Windows. */

import { $, make, ON_PHONE } from "./dom.js";

const KINDS = { microphone: "audioinput", speaker: "audiooutput", camera: "videoinput" };
const VIRTUAL = ["default", "communications"];

/** Android nennt Kameras „camera2 0, facing back“. */
const CAMERAS = { back: "Rückkamera", front: "Frontkamera" };
const CAMERA = /^camera2? (\d+), facing (back|front)$/;
const FACING = { back: "environment", front: "user" };
const plain = (label) =>
  label
    .replace(CAMERA, (_, index, side) => (index < 2 ? CAMERAS[side] : `${CAMERAS[side]} ${index}`))
    .replace(/^(Standard|Default)\s+-\s+/, "")
    .replace(/\s*\([0-9a-f]{4}:[0-9a-f]{4}\)$/, "");

export class Devices {
  /** `onChange(name, switched)`: Es gilt ein anderes Geraet. `switched` ist false, wenn vorher keines bekannt war. */
  constructor(onChange) {
    this.onChange = onChange;
    this.list = [];
    this.side = localStorage.getItem("camera-side") === "front" ? "front" : "back"; // Am Smartphone: nach vorn oder nach hinten?
    this.number = localStorage.getItem("camera-number"); // Und welche davon. Eine Kennung gilt nach einem Neustart der App vielleicht nicht mehr.
    this.lenses = []; // Alle Kameras des Smartphones nach ihrer Nummer, sobald sie bekannt sind
    this.selects = Object.fromEntries(Object.keys(KINDS).map((name) => [name, document.getElementById(name)]));
    for (const [name, select] of Object.entries(this.selects)) {
      select.addEventListener("change", () => {
        const label = select.selectedOptions[0].textContent;
        if (select.value) localStorage.setItem(name, JSON.stringify({ id: select.value, label }));
        else localStorage.removeItem(name);
        onChange(name, true);
      });
    }
    $("#reveal").addEventListener("click", () => this.#reveal());
    navigator.mediaDevices.addEventListener("devicechange", () => this.refresh());
    setInterval(() => this.refresh(), 4000); // Ein Wechsel des Standardgeraets loest nicht immer ein Ereignis aus.
  }

  async refresh() {
    this.list = await navigator.mediaDevices.enumerateDevices();
    if (ON_PHONE) this.#meetLenses();
    const before = this.used;
    this.used = Object.fromEntries(Object.keys(KINDS).map((name) => [name, this.#identity(name)]));
    const shown = JSON.stringify(this.list);
    if (shown !== this.shown) {
      this.shown = shown;
      Object.keys(KINDS).forEach((name) => this.#fill(name));
      $("#reveal").hidden = this.list.every(({ label }) => label);
    }
    // Auch ein neuer Lautsprecher zaehlt: Chrome wechselt zwar selbst zu ihm, aber im Mikrofon klingt er anders.
    for (const name of before ? Object.keys(KINDS) : []) {
      if (this.used[name] && before[name] !== this.used[name]) this.onChange(name, before[name] !== "");
    }
  }

  /** Kennung zum Oeffnen. Leer heisst beim Lautsprecher und bei der Kamera: Standard. */
  idOf(name) {
    const chosen = this.#chosen(name);
    if (chosen) return chosen.deviceId;
    if (name === "camera" && ON_PHONE) return this.#lens?.device.deviceId ?? "";
    if (name !== "microphone" || ON_PHONE) return ""; // Android waehlt selbst, ein angeschlossenes Headset zuerst.
    const standard = this.#standard(name);
    return this.#real(name).find(({ groupId }) => groupId && groupId === standard?.groupId)?.deviceId ?? standard?.deviceId ?? "default";
  }

  /** Womit die Kamera zu oeffnen ist */
  get filming() {
    const id = this.idOf("camera");
    return id ? { deviceId: { exact: id } } : ON_PHONE ? { facingMode: { ideal: FACING[this.side] } } : {};
  }

  /** Am Smartphone die naechste Kamera nehmen, nach der letzten wieder die erste. Solange ihre Namen fehlen, gibt es nur vorn und hinten. */
  turn() {
    const next = this.lenses[(this.lenses.indexOf(this.#lens) + 1) % this.lenses.length];
    this.side = next?.side ?? (this.side === "back" ? "front" : "back");
    this.number = next?.number ?? "";
    localStorage.setItem("camera-side", this.side);
    localStorage.setItem("camera-number", this.number);
  }

  /** Die kleinste Nummer jeder Seite ist die Hauptkamera, danach kommen Ultraweitwinkel und Ausschnitte. Ohne Angabe nimmt Android die groesste: Am Fold7 waere
      hinten alles nur halb so gross. */
  get #lens() {
    const lenses = this.lenses.filter(({ side }) => side === this.side);
    return lenses.find(({ number }) => number === this.number) ?? lenses[0];
  }

  /** Ist keine Kamera mehr offen, verschweigt der WebView die Namen vielleicht wieder. Deshalb merkt sich die Seite die Kameras. */
  #meetLenses() {
    const found = this.list.map((device) => [device, CAMERA.exec(device.label)]).filter(([, named]) => named);
    if (!found.length) return;
    this.lenses = found.map(([device, [, number, side]]) => ({ device, number, side })).sort((one, other) => one.number - other.number);
  }

  /** Ist ein selbst gewaehltes Geraet da? */
  isChosen(name) {
    return Boolean(this.#chosen(name));
  }

  has(name) {
    return this.list.some(({ kind }) => kind === KINDS[name]);
  }

  #real(name) {
    return this.list.filter(({ kind, deviceId }) => kind === KINDS[name] && deviceId && !VIRTUAL.includes(deviceId));
  }

  #standard(name) {
    if (name === "camera" && ON_PHONE) return this.#lens?.device;
    return this.list.find(({ kind, deviceId }) => kind === KINDS[name] && deviceId === "default") ?? this.#real(name)[0];
  }

  #saved(name) {
    return JSON.parse(localStorage.getItem(name) ?? "null");
  }

  /** Das selbst gewaehlte Geraet, falls es angeschlossen ist */
  #chosen(name) {
    const saved = this.#saved(name);
    return saved && (this.#real(name).find(({ deviceId }) => deviceId === saved.id) ?? this.#real(name).find(({ label }) => label && plain(label) === saved.label));
  }

  #identity(name) {
    const device = this.#chosen(name) ?? this.#standard(name);
    return device?.label ? `${plain(device.label)} ${device.groupId}` : "";
  }

  #fill(name) {
    const [select, saved, chosen, standard] = [this.selects[name], this.#saved(name), this.#chosen(name), this.#standard(name)];
    const label = name === "camera" || ON_PHONE ? "Automatisch" : "Windows-Standard";
    const found = this.has(name) || name === "speaker"; // Vor der Freigabe nennt Chrome weder Kennung noch Namen.
    select.replaceChildren(
      make("option", { value: "" }, standard?.label && !ON_PHONE ? `Standard: ${plain(standard.label)}` : found ? label : "Nicht gefunden"),
      ...this.#real(name).filter((device) => device.label).map((device) => make("option", { value: device.deviceId }, plain(device.label))),
    );
    if (saved && !chosen) select.append(make("option", { value: saved.id }, `${saved.label} (nicht verbunden)`));
    select.value = chosen?.deviceId ?? saved?.id ?? "";
    select.title = select.selectedOptions[0]?.textContent ?? "";
  }

  /** Namen gibt der Browser erst heraus, wenn er Mikrofon und Kamera einmal benutzen durfte. */
  async #reveal() {
    for (const kind of ["audio", "video"]) {
      await navigator.mediaDevices.getUserMedia({ [kind]: true }).then((stream) => stream.getTracks().forEach((track) => track.stop()), () => {});
    }
    await this.refresh();
    $("#reveal").hidden = true;
  }
}
