/** Verbindet Seite, Ton und Agent. */

import { API, connectApp } from "./app.js";
import { Camera } from "./camera.js";
import { Devices } from "./devices.js";
import { $, caption, IN_APP, make, ON_PHONE, seconds, tellApp, twice } from "./dom.js";
import { Notebook } from "./notebook.js";
import { Phones } from "./phones.js";
import { Feeds } from "./feeds.js";
import { Reminders } from "./reminders.js";
import { Screens } from "./screen.js";
import { Servers } from "./servers.js";
import { SettingsPanel } from "./settings.js";
import { Sound, loudness } from "./sound.js";
import { Tokens } from "./tokens.js";
import { Track } from "./track.js";
import { Transcript } from "./transcript.js";

const STATES = { off: "Aus", loading: "Lädt", listening: "Hört zu", hearing: "Hört dich", thinking: "Denkt nach", speaking: "Spricht", error: "Fehler", offline: "Getrennt" };
const INVITES = {
  voice: "Starte das Gespräch und sprich einfach los. Du kannst dem Agenten jederzeit ins Wort fallen.",
  vision: "Starte das Gespräch, zeig etwas in die Kamera und frag danach.",
  screen: "Starte das Gespräch, wähle ein Fenster oder einen Monitor und frag nach dem, was dort zu sehen ist.",
  mcp: "Starte das Gespräch und bitte den Agenten, etwas mit deinen Diensten zu erledigen.",
};
const MODELS = { gemma: "Gemma", muse: "Muse" };
const WITH_BROWSER = "Starte das Gespräch und bitte den Agenten, etwas im Internet nachzusehen oder mit deinen Diensten zu erledigen.";
const FIRST_SERVER = "Richte zuerst einen MCP-Server oder einen Feed ein. Danach kannst du den Agenten bitten, etwas damit zu erledigen.";
const PROBLEMS = {
  NotAllowedError: IN_APP
    ? ["", "Nova darf die Kamera nicht benutzen", "Erlaube sie in den Einstellungen des Handys unter „Berechtigungen“."]
    : ["Der Browser darf das Mikrofon nicht benutzen", "Der Browser darf die Kamera nicht benutzen", "Erlaube es über das Symbol links neben der Adresse."],
  NotFoundError: ["Es ist kein Mikrofon da", "Es ist keine Kamera da", "Schließe das Gerät an oder prüfe seinen Treiber."],
  NotReadableError: ["Das Mikrofon lässt sich nicht öffnen", "Die Kamera lässt sich nicht öffnen", "Vielleicht benutzt gerade ein anderes Programm das Gerät."],
  OverconstrainedError: ["Das gewählte Mikrofon ist nicht mehr da", "Die gewählte Kamera ist nicht mehr da", "Wähle ein anderes Gerät."],
};

const AWAY = IN_APP
  ? "Der Laptop ist nicht erreichbar. Ist er an, und läuft Nova?"
  : ON_PHONE
    ? "Der Agent antwortet nicht. Läuft er am PC noch? Wenn ja, lade diese Seite neu."
    : "Der Agent antwortet nicht. Läuft das Programm noch?";
const WAITS = "Der Laptop ist gerade nicht erreichbar. Das Gespräch wartet so lange. Stumm schalten kannst du in Novas Benachrichtigung.";
const STUCK = "Das Mikrofon geht gerade nicht auf. Warum, steht in Novas Benachrichtigung.";
const CLICK = "Klicke einmal auf diese Seite, dann geht das Gespräch hier weiter. Vorher lässt der Browser weder Ton noch Mikrofon zu.";
const QUIT = "Das Programm ist beendet. Zum Starten am PC start.cmd doppelklicken, diese Seite verbindet sich dann von allein.";

function problem(error, device) {
  const [microphone, picture, advice] = PROBLEMS[error.name] ?? ["Das Mikrofon macht Probleme", "Die Kamera macht Probleme", error.message];
  return `${device === "microphone" ? microphone : picture}. ${advice}`;
}

let socket = null;
let phase = "offline";
let version = null;
let release = ""; // Was unter den Knoepfen steht, hier die Version von Nova
let appRelease = ""; // und hier die der App. Sie kann vor dem Agenten antworten.
let muted = false;
let opening = 0; // Laeuft das ab, hat die App ihr Mikrofon nicht aufbekommen.
let detail = "";
let model = { name: "gemma", wanted: "gemma", state: "off", read: 0, reason: "" }; // Welches Sprachmodell geladen ist oder gerade laedt
let typed = false;
let attempt = null; // Der laufende Startversuch, bis der Agent ihn bestaetigt
let retryTimer = 0;
let you = { device: "pc", role: "full" }; // Als was diese Seite verbunden ist. In der App ist sie nur Ansicht (`view`), den Ton hat dort deren Kern.
let holder = null; // Dieses Geraet hat Mikrofon und Stimme.
let known = []; // Alle Geraete

/** Das Gespraech laeuft, hier oder auf einem anderen Geraet. */
const running = () => !["off", "error", "offline"].includes(phase);
/** Sein Ton laeuft durch diese Seite. */
const here = () => running() && holder === you.device && you.role !== "view";
/** Auf dieses Geraet wartet das Gespraech gerade. */
const absent = () => running() && known.find(({ id, online }) => id === holder && !online);
/** Nur hier entscheidet sich, ob das Mikrofon stumm ist: beim Laden immer, sonst wie der Nutzer es will. */
const silent = () => muted || !here() || phase === "loading";
const send = (message) => socket?.readyState === WebSocket.OPEN && socket.send(JSON.stringify(message));

function sendBinary(kind, number, buffer) {
  if (socket?.readyState !== WebSocket.OPEN) return;
  const data = new Uint8Array(8 + buffer.byteLength);
  const header = new DataView(data.buffer);
  header.setUint8(0, kind);
  header.setUint32(4, number, true);
  data.set(new Uint8Array(buffer), 8);
  socket.send(data);
}

const track = new Track($("#track canvas"));
const tokens = new Tokens();
const screens = new Screens(send);
const notebook = new Notebook(send);
const reminders = new Reminders(send);
const transcript = new Transcript(send, { openTopic: (id) => notebook.open(id), problem: (text) => notice("error", text) });
const settings = new SettingsPanel(send, () => here() || you.role === "view" || openSpeaker()); // Eine Hoerprobe spielt das Geraet, auf dem sie bestellt wurde.
const servers = new Servers();
const feeds = new Feeds();
const phones = new Phones();
const page = crypto.randomUUID(); // Daran erkennt der Agent diese Seite nach einer Unterbrechung wieder.

const sound = new Sound({
  heard(block) {
    if (silent()) return;
    track.add("you", loudness(block));
    sendBinary(1, 0, block.buffer);
  },
  played(id, samples, level) {
    track.add("agent", level);
    if (!id) return;
    transcript.progress({ id, samples });
    send({ type: "played", id, samples, level: Number(level.toFixed(4)) });
  },
  flushed: (id, samples) => send({ type: "flushed", id, samples }),
  lost: () => here() && openMicrophone(),
  sinkLost() {
    notice("warn", "Der gewählte Lautsprecher ist nicht mehr da. Der Ton kommt jetzt über das Standardgerät.");
    sound.setOutput("").then(relearn, (error) => notice("error", `Der Ton lässt sich nicht abspielen. ${error.message}`));
  },
});

const devices = new Devices((name, switched = true) => {
  if (!here()) return;
  if (name === "speaker") setOutput();
  else if (name === "camera" && camera.wanted) openCamera(camera.wanted);
  // Stumm ist das alte Mikrofon noch offen: Ohne Wechsel spraeche der Nutzer danach weiter in dieses.
  else if (name === "microphone" && (sound.microphoneOpen ? switched : !muted)) openMicrophone();
});
const camera = new Camera(devices, {
  // Unterwegs staut es sich sonst: Nova saehe immer aeltere Bilder, und die Stimme wartete mit.
  picture: (number, jpeg) => socket?.bufferedAmount > 10000 || sendBinary(2, number, jpeg),
  blind: () => send({ type: "view", on: false }),
  dry: () => openCamera(camera.wanted),
});

// --- Geraete oeffnen

async function openMicrophone() {
  await devices.refresh();
  try {
    const id = devices.idOf("microphone");
    if (!(await sound.openMicrophone(id))) return;
    await devices.refresh(); // Erst jetzt nennt der Browser die Namen, und das selbst gewaehlte Mikrofon ist zu finden.
    if (devices.isChosen("microphone") && devices.idOf("microphone") !== id && !(await sound.openMicrophone(devices.idOf("microphone")))) return;
    sound.mute(silent());
    send({ type: "mic", on: !muted, fresh: true });
  } catch (error) {
    send({ type: "mic", on: false });
    notice("warn", `${problem(error, "microphone")} Bis dahin kannst du schreiben.`);
  }
}

async function openCamera(width) {
  camera.wanted = width;
  try {
    await camera.openCamera(width);
    touched();
  } catch (error) {
    camera.fail(problem(error, "camera"), error.name === "NotAllowedError");
  }
}

function closeCamera() {
  camera.wanted = 0;
  camera.close();
}

let untouched = 0;

/** Ein laufendes Kamerabild haelt den Bildschirm an. Liegt das Handy stumm da, bleibt das Bild deshalb nach einer Minute stehen. Dann geht der Bildschirm nach der ueblichen
    Zeit aus, und die App schliesst die Kamera. */
function touched() {
  if (!IN_APP) return;
  clearTimeout(untouched);
  if (camera.video.srcObject) camera.video.play().catch(() => {});
  if (muted) untouched = setTimeout(() => camera.video.pause(), 60000);
}

async function setOutput() {
  await sound.setOutput(devices.idOf("speaker")).catch(() => sound.on.sinkLost());
  relearn();
}

/** Ein anderer Lautsprecher klingt im Mikrofon anders. */
function relearn() {
  if (sound.microphoneOpen) send({ type: "mic", on: !muted, fresh: true });
}

// --- Smartphone

let awake = null; // Haelt den Bildschirm an. Geht er aus, friert Android die Seite nach einer Minute ein.
let leaving = 0;
let resting = 0; // Nach dem Ende ruht der Ton der Seite. Beginnt vorher das naechste Gespraech, darf er es nicht mehr.

async function stayAwake() {
  if (!ON_PHONE || awake?.released === false) return;
  awake = (await navigator.wakeLock?.request("screen").catch(() => null)) ?? null;
}

if (ON_PHONE) {
  document.addEventListener("visibilitychange", () => {
    clearTimeout(leaving);
    if (!here()) return; // Wer nur zusieht, haelt nichts auf.
    if (!document.hidden) return stayAwake();
    leaving = setTimeout(() => {
      stop();
      notice("info", "Das Gespräch ist beendet, weil die Seite eine Weile im Hintergrund war.");
    }, 45000);
  });
}

// --- Bedienung

async function start() {
  screens.offer(); // Darauf wartet niemand: Waehrend du waehlst, laedt schon das Sprachmodell.
  if (you.role === "view") return send({ type: "start" });
  const mine = (attempt = Symbol());
  setMuted(false);
  setPhase("loading", "Mikrofon wird geöffnet");
  try {
    await openSound(() => mine === attempt);
  } catch (error) {
    if (mine !== attempt) return;
    stop();
    return notice("error", `Der Ton lässt sich nicht abspielen. ${error.message}`);
  }
  if (mine === attempt) send({ type: "start" });
}

/** Den Ton von einem anderen Geraet herholen. Das Gespraech laeuft dabei weiter. */
async function bring() {
  if (you.role !== "view") {
    setMuted(false);
    await openSound(running);
  }
  if (running()) send({ type: "start" });
}

/** Lautsprecher und Mikrofon oeffnen, solange `wanted` das noch bejaht. Am Smartphone muss ein Mikrofon offen sein, bevor der Ton angeht. */
async function openSound(wanted = here) {
  const cool = ON_PHONE ? await sound.warmUp() : null;
  if (wanted()) await openSpeaker();
  if (wanted()) await openMicrophone();
  cool?.();
  if (!wanted() && !attempt && !here()) sound.closeMicrophone(); // Inzwischen abgebrochen, oder ein anderes Geraet hat den Ton
}

async function openSpeaker() {
  clearTimeout(resting);
  const asking = setTimeout(() => navigator.userActivation.hasBeenActive || notice("warn", CLICK), 1000);
  await sound.prepare(); // Wartet nach dem Neuladen, bis der Nutzer die Seite einmal anklickt.
  clearTimeout(asking);
  withdraw(CLICK);
  await devices.refresh();
  await setOutput();
}

/** Der Ton laeuft nicht mehr durch diese Seite: Das Gespraech ist zu Ende, oder ein anderes Geraet hat ihn geholt. */
function letGo() {
  clearTimeout(leaving); // Das Gespraech laeuft vielleicht woanders weiter und geht diese Seite nichts mehr an.
  clearTimeout(resting);
  sound.closeMicrophone();
  closeCamera();
  awake?.release();
  if (ON_PHONE) resting = setTimeout(() => here() || sound.rest(), 1000); // Erst die letzten Rueckmeldungen hinauslassen
}

function stop() {
  attempt = null;
  send({ type: "stop" });
  if (phase === "loading") setPhase("off");
}

function setMuted(on) {
  muted = on;
  if (!on) {
    clearTimeout(opening);
    opening = 0;
    withdraw(STUCK);
  }
  sound.mute(silent());
  document.body.toggleAttribute("data-muted", on);
  const effect = on ? "Stumm aufheben" : "Stummschalten";
  caption($("#mute"), effect, "Stumm");
  $("#mute").ariaLabel = effect; // Das kurze „Stumm“ klaenge fuer einen Screenreader an und aus gleich.
  showDetail();
  touched();
}

$("#toggle").addEventListener("click", () => {
  if (phase === "offline") reconnect();
  else if (running()) stop();
  else start();
});

/** Ein Gespraech, das auf den Laptop wartet, beendet die App allein. Er erfaehrt es, sobald er wieder da ist. */
$("#end").addEventListener("click", () => {
  tellApp("end");
  setPhase("offline", AWAY);
});

/** Das Mikrofon dieser Seite. Das eines anderen Geraets schaltet dieses selbst und meldet es dann allen. */
function muteHere(on) {
  setMuted(on);
  if (!on && !sound.microphoneOpen) return openSound();
  send({ type: "mic", on: !on });
}

$("#mute").addEventListener("click", () => {
  if (here()) return muteHere(!muted);
  if (send({ type: "mute", on: !muted }) === false || !muted) return;
  // Kann die App ihr Mikrofon nicht oeffnen, bleibt es stumm, und davon erfaehrt die Seite nichts. Nach langer Stille braucht es dafuer einen Moment.
  opening ||= setTimeout(() => {
    opening = 0;
    if (running() && holder === you.device) notice("warn", STUCK);
  }, 5000);
});
$("#bring").addEventListener("click", bring);
for (const kind of ["click", "keydown"]) document.addEventListener(kind, () => here() && sound.resume());
for (const kind of ["pointerdown", "keydown"]) document.addEventListener(kind, touched);

$("#turn").addEventListener("click", () => {
  devices.turn();
  if (camera.wanted) openCamera(camera.wanted);
});
$("#allow").addEventListener("click", () => tellApp("openSetup", { reason: "camera" }));

$("#hush").addEventListener("click", () => send({ type: "interrupt" }));
document.addEventListener("keydown", (event) => event.key === "Escape" && !$("dialog[open], :popover-open") && send({ type: "interrupt" }));

document.querySelectorAll("[name=mode]").forEach((input) => input.addEventListener("change", () => {
  send({ type: "mode", mode: input.value });
  document.body.dataset.mode = input.value;
  screens.offer();
}));
twice($("#forget"), "Wirklich löschen?", () => {
  send({ type: "forget" });
  menu.hidePopover();
});
const beforeQuit = () => {
  if (reminders.waiting) {
    const where = reminders.elsewhere ? `hier nichts, nur an ${reminders.elsewhere}` : "nichts";
    const what = reminders.waiting === 1 ? "ist noch eine Erinnerung" : `sind noch ${reminders.waiting} Erinnerungen`;
    notice("warn", `Solange das Programm aus ist, meldet sich ${where}. Gestellt ${what}.`);
  }
  return "Wirklich beenden?";
};
twice($("#quit"), beforeQuit, async () => {
  try {
    const answer = await fetch("/api/quit", { method: "POST" });
    if (!answer.ok) notice("error", (await answer.json()).error);
  } catch {
    // Er war schneller weg, als er antworten konnte. Den Rest sagt die getrennte Verbindung.
  }
});

/** In kleinen Fenstern steckt hinter den drei Strichen, was am PC offen in der linken Spalte steht. */
const menu = $("#menu");
// Aufgeklappt steht es wieder offen da, siehe style.css.
matchMedia("(width >= 37.5rem) and (height >= 30rem)").addEventListener("change", () => menu.hidePopover());
$("#open-app").addEventListener("click", () => {
  tellApp("openApp");
  menu.hidePopover();
});

const draft = $("#compose textarea");
$("#compose").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = draft.value.trim();
  if (!text || phase === "offline") return;
  draft.value = "";
  if (!running()) {
    await screens.offer(); // Sonst antwortete Nova, bevor sie etwas sieht.
    if (you.role !== "view") {
      setMuted(true); // Wer schreibt, will das Mikrofon vielleicht gar nicht oeffnen.
      await openSpeaker();
    }
  }
  if (send({ type: "text", text }) === false) draft.value ||= text; // Die Seite verbindet sich gerade erst wieder.
});
draft.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  $("#compose").requestSubmit();
});

/** `help`: Beschriftung und Wirkung eines Knopfs, der gleich weiterhilft */
function notice(level, text, ...help) {
  const area = $("#notices");
  if ([...area.children].some((item) => item.firstChild.textContent === text)) return;
  const button = (label, onclick) => make("button", { type: "button", onclick }, label);
  const item = make(`p.${level}`, {}, make("span", {}, text), help.length > 0 && button(...help), button("Schließen", () => item.remove()));
  area.append(item);
  if (level === "info") setTimeout(() => item.remove(), 6000);
  if (area.children.length > 3) area.firstChild.remove();
}

/** Eine Meldung hat sich erledigt. */
const withdraw = (text) => [...$("#notices").children].find((item) => item.firstChild.textContent === text)?.remove();

// --- Zustand

/** Der Zustand, die Zeile darunter und der Ladebalken. Vor dem Start steht dort, was der Nutzer tun soll, sonst zuerst, was das Sprachmodell aufhaelt. */
function showDetail() {
  const gone = absent();
  const state = ["listening", "hearing"].includes(phase) && (muted || gone) ? "Wartet" : STATES[phase];
  $("#state").value = state;
  document.title = running() ? `${state} | Nova` : "Nova";
  const waiting = phase === "loading" && !attempt;
  const busy = phase !== "offline" && ["loading", "reading"].includes(model.state);
  const [name, wanted] = [MODELS[model.name], MODELS[model.wanted]];
  const anew = running() && phase !== "loading" ? "neu " : "";
  const hints = [
    gone ? `${gone.name} ist gerade nicht verbunden. Das Gespräch wartet ${gone.kind === "app" ? "so lange" : "eine halbe Minute"}.` : "",
    attempt || !busy ? detail : model.state === "loading" ? `${name} wird geladen.` : `${name} liest sich ${anew}ein${model.read ? `, ${model.read} %` : ""}.`,
    waiting ? "Das Mikrofon ist so lange stumm." : running() && muted ? make("span.muted", {}, "Das Mikrofon ist stumm.") : "",
    name === wanted || busy || phase === "offline" ? "" : `${wanted} ist ausgefallen, es antwortet ${name}.`,
  ].filter(Boolean);
  $("#detail").replaceChildren(...hints.flatMap((hint, index) => [index ? " " : "", hint.nodeType ? hint : make("span", {}, hint)]));
  const bar = $("#progress");
  bar.hidden = !waiting && !busy;
  if (busy && model.read) bar.value = model.read;
  else bar.removeAttribute("value"); // Wie weit das Laden ist, weiss niemand. Dann laeuft der Balken nur durch.
}

/** Welches Geraet Mikrofon, Stimme und Kamera hat. Ist nur dieses eine da, gibt es dazu nichts zu sagen. */
function showHolder() {
  const [ours, alone] = [holder === you.device, known.every(({ id, online }) => id === you.device || !online)];
  const name = known.find(({ id }) => id === holder)?.name ?? "anderes Gerät";
  $("#sound").hidden = !running() || !holder || (ours && alone);
  $("#sound span").textContent = `Ton: ${ours ? "hier" : name}`;
  $("#bring").hidden = ours;
  $("#eyes").hidden = !running() || !holder || ours || document.body.dataset.mode !== "vision";
  $("#eyes").textContent = `Nova benutzt die Kamera ${holder === "pc" ? "am Laptop" : `an „${name}“`}. Hol den Ton hierher, dann nimmt sie diese.`;
}

function setDevices({ holder: now, list }) {
  [holder, known] = [now, list];
  reminders.setArmed(list.filter(({ armed }) => armed).map(({ name }) => `„${name}“`));
  sound.mute(silent());
  showHolder();
  showDetail();
}

function setPhase(next, text = "") {
  const was = running();
  phase = next;
  sound.mute(silent());
  document.body.dataset.phase = phase;
  detail = text;
  showDetail();
  showHolder();
  if (running() && phase !== "loading") caption($("#toggle"), "Gespräch beenden", "Beenden");
  else $("#toggle").textContent = phase === "offline" ? "Neu verbinden" : phase === "loading" ? "Abbrechen" : "Gespräch starten";
  $("#end").hidden = text !== WAITS;
  $("#hush").disabled = !["thinking", "speaking"].includes(phase);
  track.running = running();
  if (was && !running()) letGo();
}

function showSettings(values) {
  settings.show(values);
  tokens.show(values.tokens);
  invite();
  for (const name of document.querySelectorAll("#modes small")) name.textContent = MODELS[values[`${name.parentElement.control.value}_model`]] ?? "";
}

function setMode(mode) {
  document.body.dataset.mode = mode;
  $(`[name=mode][value=${mode}]`).checked = true;
  if (mode !== "screen") screens.leave();
  showHolder();
  invite();
}

function invite() {
  const { mode } = document.body.dataset;
  const { browser } = settings.form.elements;
  const first = browser.checked && !browser.disabled ? WITH_BROWSER : servers.servers?.length || feeds.feeds.length ? INVITES.mcp : FIRST_SERVER;
  $("#invite").textContent = mode === "mcp" ? first : INVITES[mode];
}

/** Welche Version von Nova laeuft, in der App auch deren eigene. Ein aelterer Agent nennt seine nicht, dann bleibt die Zeile leer. */
function showRelease() {
  $("#release").textContent = release && [`Nova ${release}`, appRelease && `App ${appRelease}`].filter(Boolean).join(" · ");
}

/** Was die Nachrichten des Agenten bewirken. Die Mitschrift bekommt jede Nachricht zusaetzlich. */
const HANDLERS = {
  hello(message) {
    quitted = false;
    if (version && version !== message.version) return location.reload();
    version = message.version;
    release = message.release ?? "";
    showRelease();
    tokens.reset();
    // Nach einer Aenderung am Code liefert der alte Agent schon die neue Seite aus, versteht sie aber nicht.
    if (message.stale) notice("error", "Der Agent wurde aktualisiert, es läuft aber noch die alte Version. Doppelklicke am PC auf start.cmd, dann wird sie ersetzt.");
    settings.voices(message.voices);
    settings.browser(message.browser ?? "Dafür ist die laufende Version von Nova zu alt.");
    showSettings(message.settings);
    servers.show(message.mcp);
    feeds.show(message.feeds);
    phones.show(message.phones);
    notebook.show(message.notebook);
    reminders.show(message.reminders);
    setMode(message.mode);
    model = message.model;
    if (model.reason) notice("warn", model.reason);
    you = message.you;
    setPhase(message.phase, message.detail);
    setDevices(message.devices);
    setMuted(message.muted);
    transcript.reset(message.turns, message.forgotten, message.open, message.partial, message.pending);
    screens.show(message.sight);
    // In die Leiste des Assistenten passt keine Auswahl. Wer dort zu PC Vision wechselt, kommt hierher.
    if (running() && holder === you.device && !screens.asked) screens.offer();
  },
  devices: setDevices,
  phase(message) {
    if (attempt && message.phase === "off") return; // Der Agent ist mit dem Laden fertig, weiss aber noch nichts vom Start.
    attempt = null;
    setPhase(message.phase, message.detail);
  },
  mode({ mode, by }) {
    setMode(mode);
    if (by === you.device && !screens.asked) screens.offer(); // Auch in der Leiste gewaehlt, aber die App war dabei zu sehen und verbindet sich nicht neu.
  },
  settings: ({ values }) => showSettings(values),
  tokens: (message) => tokens.update(message),
  model(message) {
    model = message;
    showDetail();
  },
  mcp(message) {
    servers.show(message.servers);
    invite();
  },
  feeds(message) {
    feeds.show(message.feeds);
    invite();
  },
  phones: (message) => phones.show(message),
  notebook: (message) => notebook.show(message),
  reminders: (message) => reminders.show(message),
  camera({ on, width }) {
    if (on) openCamera(width);
    else closeCamera();
  },
  sight: (message) => screens.show(message),
  user_final: (message) => (typed = message.typed),
  agent_end: ({ text, cut }) => cut && text && track.mark("cut"),
  backchannel: ({ text }) => track.mark("nod", text),
  stats(message) {
    settings.stats(message);
    if (!typed && message.reply_ms > 150) track.mark("gap", seconds(message.reply_ms), message.reply_ms);
  },
  /** Diese Seite hat jetzt den Ton, oder sie hat ihn nicht mehr. Der Agent wartet, bis sie ihr Mikrofon meldet. */
  sound({ on }) {
    if (!on) return letGo();
    stayAwake();
    if (sound.microphoneOpen) relearn();
    else if (muted) openSpeaker().then(() => here() && send({ type: "mic", on: false }));
    else openSound();
  },
  mute: ({ on }) => muteHere(on),
  muted: ({ on }) => here() || setMuted(on), // Vom eigenen Mikrofon weiss diese Seite es zuerst.
  progress: ({ level }) => track.add("agent", level),
  level: (message) => track.add("you", message.you),
  duck: ({ on }) => sound.duck(on),
  flush: ({ id }) => sound.flush(id),
  notice: ({ level, text }) => notice(level, text),
  cleared: () => track.clear(),
  replaced() {
    replaced = true;
  },
  quit() {
    quitted = true;
  },
};

// --- Verbindung

let replaced = false;
let reconnecting = null; // Der neueste Versuch, sich wieder zu verbinden
let quitted = false; // Absichtlich beendet
let doubt = 0; // Laeuft das ab, gilt die Verbindung in der App als tot.

/** `again`: Die Seite verbindet sich von allein neu und soll dabei keine andere verdraengen. */
function connect(again = false) {
  replaced = false;
  clearTimeout(retryTimer);
  const mine = (socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws?page=${page}&api=${API}${again ? "&again" : ""}`));
  socket.binaryType = "arraybuffer";
  alive();
  socket.addEventListener("open", () => mine === socket && alive(60000)); // Der erste Stand ist gross und zaehlt erst, wenn er ganz da ist.
  socket.addEventListener("message", ({ data }) => {
    if (mine !== socket) return;
    alive();
    if (typeof data !== "string") {
      const header = new DataView(data);
      return sound.play(header.getUint8(1), header.getUint32(4, true), new Int16Array(data.slice(8)));
    }
    const message = JSON.parse(data);
    HANDLERS[message.type]?.(message);
    transcript.apply(message);
  });
  socket.addEventListener("close", () => {
    if (mine !== socket) return;
    clearTimeout(doubt);
    attempt = null;
    sound.flush(0); // Sonst spraeche der Agent weiter, was schon angekommen ist.
    if (replaced) return setPhase("offline", "Der Agent ist gerade in einem anderen Fenster offen.");
    setPhase("offline", quitted ? QUIT : away());
    clearTimeout(retryTimer);
    retryTimer = setTimeout(reconnect, 1500, true);
  });
}

/** Gerade kam etwas an. Schlaeft der Laptop ein oder verliert er sein Netz, sagt das niemand, und die Verbindung gilt am Handy noch minutenlang als offen.
    Deshalb fragt die App nach 5 s Stille nach. Auf die Antwort wartet sie 10 s wie ihr Kern, denn Nova steht manchmal selbst sekundenlang still. */
function alive(patience = 10000) {
  clearTimeout(doubt);
  if (!IN_APP) return;
  doubt = setTimeout(() => {
    send({ type: "alive" });
    doubt = setTimeout(() => {
      hangUp();
      setPhase("offline", away());
      reconnect(true);
    }, patience);
  }, 5000);
}

/** Was auf dieser Verbindung noch kommt, gilt nicht mehr. */
function hangUp() {
  clearTimeout(doubt);
  clearTimeout(retryTimer);
  const old = socket;
  socket = reconnecting = null;
  old?.close();
}

/** In der App wartet ein Gespraech auch ohne diese Seite. Ob eines lief, sagt noch der alte Zustand. Scheitert auch der naechste Versuch, bleibt es dabei. */
const away = () => (detail === WAITS || (IN_APP && running() && holder === you.device) ? WAITS : AWAY);

/** Nach einem Neustart des Agenten gilt ein neues Cookie. Das bringt nur ein Abruf der Seite. */
async function reconnect(again = false) {
  clearTimeout(retryTimer);
  const mine = (reconnecting = Symbol());
  try {
    const answer = await fetch("/", { cache: "no-store", signal: AbortSignal.timeout(5000) }); // Unterwegs kommt sonst minutenlang gar keine Antwort.
    if (mine !== reconnecting) return;
    if (answer.headers.has("x-pairing")) return location.reload(); // Dieses Geraet wurde am PC entfernt.
    connect(again);
  } catch {
    if (mine !== reconnecting) return;
    if (phase !== "offline") setPhase("offline", away()); // Die App war verdeckt und zeigt noch den Stand von vorhin.
    retryTimer = setTimeout(reconnect, 1500, again);
  }
}

/** In der App laeuft das Gespraech ohne diese Seite weiter. Verdeckt trennt sie sich, das spart unterwegs Datenvolumen, und sie filmt nicht mehr. Danach holt sie sich
    den ganzen Stand neu. */
function onCovered() {
  if (!document.hidden) return socket || reconnect(true);
  closeCamera();
  hangUp();
}

/** Der oberste Dialog hat immer den Fokus. Das Menue liegt nie ueber einem: Oeffnet sich ein Dialog, schliesst der Browser es. */
function closeTop() {
  const dialog = document.activeElement?.closest("dialog[open]") ?? $("dialog[open]");
  if (dialog) dialog.close();
  else menu.hidePopover();
}

if (ON_PHONE) document.body.dataset.phone = "";
if (IN_APP) {
  document.body.dataset.app = "";
  document.addEventListener("visibilitychange", onCovered);
}
let lack = ""; // Was dem Handy gerade fehlt
connectApp({
  isOpen: () => Boolean($("dialog[open], :popover-open")),
  closeTop,
  outdated: (text) => notice("error", text),
  known: (found) => {
    appRelease = found ?? "";
    showRelease();
  },
  lacking: (text) => {
    withdraw(lack);
    lack = text;
    if (text) notice("warn", text, "Ansehen", () => tellApp("openSetup", { reason: "checks" }));
  },
});
screens.show();
setPhase("offline");
setMode("voice");
devices.refresh();
connect();
