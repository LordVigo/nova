/** Verbindung zur Android-App. Im Browser geschieht hier nichts. */

import { IN_APP, tellApp } from "./dom.js";

export const API = 2; // Fassung dieser Seite, dieselbe wie in agent/server.py
const TOO_OLD = "Die App auf diesem Handy ist zu alt für Nova. Installiere die neue Fassung der App.";
const TOO_NEW = "Die App auf diesem Handy ist neuer als Nova. Doppelklicke am PC auf start.cmd, dann wird Nova ersetzt.";

const asked = new Map(); // Offene Bitten an die App, nach ihrer Nummer
let number = 0;

/** Die App um etwas bitten, was nur sie kann. Sie antwortet darauf genau einmal, unter derselben Nummer `n`. Ausserhalb der App antwortet niemand. */
export const askApp = (type, fields = {}) =>
  new Promise((resolve) => {
    asked.set(++number, resolve);
    tellApp(type, { ...fields, n: number });
  });

/** Die Zurueck-Geste kommt in der Seite nie von selbst an. Die App reicht sie herein, solange hier etwas offen ist.
    `isOpen`: Ist ein Dialog oder das Menue offen? `closeTop` schliesst, was zuoberst liegt. `outdated` bekommt einen Satz, wenn App und Nova nicht zusammenpassen,
    `lacking` einen, wenn dem Handy etwas abhandenkam, das Nova braucht. Leer: Es ist wieder da. `known` erfaehrt die Version der App. */
export function connectApp({ isOpen, closeTop, outdated, lacking, known }) {
  if (!IN_APP) return;
  let told = false;
  const report = () => {
    if (isOpen() === told) return;
    told = !told;
    tellApp("back", { open: told });
  };
  window.NovaApp.onmessage = ({ data }) => {
    const message = JSON.parse(data);
    asked.get(message.n)?.(message);
    asked.delete(message.n);
    if (message.type === "back") closeTop();
    if (message.type === "hint") lacking(message.text);
    if (message.type === "app") known(message.version);
    if (message.type === "app" && message.api !== API) outdated(message.api < API ? TOO_OLD : TOO_NEW);
  };
  new MutationObserver(report).observe(document.body, { subtree: true, attributes: true, attributeFilter: ["open"] });
  document.addEventListener("toggle", report, true); // Das Menue hat kein Attribut `open`, es meldet sich so. Das Ereignis steigt nicht auf, daher `true`.
  tellApp("ready");
}
