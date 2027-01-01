/** Kleine Hilfen fuer den Seitenaufbau. Text kommt immer als Text in die Seite, nie als HTML. */

export const $ = (selector, root = document) => root.querySelector(selector);

/** Diese Seite laeuft in der Android-App. Die legt `NovaApp` hinein, bevor die Seite laedt, siehe Bridge.kt. */
export const IN_APP = "NovaApp" in window;
/** Aufgeklappt gestartet, nennt sich der WebView nicht mobil. In der App zaehlt deshalb nur die App. */
export const ON_PHONE = IN_APP || (navigator.userAgentData?.mobile ?? /Android/.test(navigator.userAgent));
export const tellApp = (type, fields = {}) => window.NovaApp?.postMessage(JSON.stringify({ type, ...fields }));

/** Abruf beim Agenten. Unterwegs kommt sonst minutenlang gar keine Antwort. Die Frist endet, sobald sie beginnt, und ein langer Text bekommt mehr Zeit,
    gerechnet mit 2 kB in der Sekunde: Ein grosses Thema braucht auf einer langsamen Leitung laenger als 10 s, hinein wie hinaus. */
export function ask(path, options, patience = 10000) {
  const limit = new AbortController();
  const timer = setTimeout(() => limit.abort(new DOMException("", "TimeoutError")), patience + (options.body?.length ?? 0) / 2);
  return fetch(path, { ...options, signal: limit.signal }).finally(() => clearTimeout(timer));
}

/** make("p.note", {title: "…"}, "Text", weiteresElement) */
export function make(name, properties = {}, ...children) {
  const [tag, ...classes] = name.split(".");
  const element = document.createElement(tag);
  element.className = classes.join(" ");
  for (const [key, value] of Object.entries(properties)) {
    if (key.startsWith("on")) element.addEventListener(key.slice(2), value);
    else if (key in element) element[key] = value;
    else element.setAttribute(key, value);
  }
  element.append(...children.filter((child) => child !== null && child !== undefined && child !== false));
  return element;
}

/** Beschriftung eines Knopfs. In kleinen Fenstern steht `short`, was davon zu sehen ist, regelt style.css. */
export const caption = (button, long, short) => button.replaceChildren(make("span.long", {}, long), make("span.short", {}, short));

/** Angaben eines Werkzeugaufrufs lesbar darstellen. */
export const argumentList = (values) =>
  make("dl", {}, ...Object.entries(values ?? {}).flatMap(([key, value]) => [make("dt", {}, key), make("dd", {}, typeof value === "string" ? value : JSON.stringify(value))]));

const NUMBERS = new Intl.NumberFormat("de-DE", { maximumFractionDigits: 1 });
export const seconds = (milliseconds) => `${NUMBERS.format(milliseconds / 1000)} s`;
export const number = (value) => NUMBERS.format(value);

/** Fenster mit Schliessen-Knopf */
export function window_(id) {
  const dialog = document.getElementById(id);
  dialog.querySelectorAll("[data-close]").forEach((button) => button.addEventListener("click", () => dialog.close()));
  return dialog;
}

/** Knopf fuer Endgueltiges: Erst der zweite Druck fuehrt es aus. `question` darf auch eine Funktion sein. */
export function twice(button, question, action) {
  const label = button.textContent;
  let timer = 0;
  const calm = () => {
    clearTimeout(timer);
    timer = 0;
    button.textContent = label;
  };
  button.addEventListener("click", () => {
    if (timer) {
      calm();
      action();
    } else {
      button.textContent = typeof question === "function" ? question() : question;
      timer = setTimeout(calm, 4000);
    }
  });
  return button;
}
