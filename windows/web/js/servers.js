/** MCP-Server anlegen, anmelden, freigeben und entfernen. */

import { askApp } from "./app.js";
import { $, ask as reach, caption, IN_APP, make, number, twice, window_ } from "./dom.js";

const STATES = { off: "Ausgeschaltet", connecting: "Verbindet", signin: "Anmeldung nötig", error: "Fehler" };
const POLICIES = { auto: "Frei", ask: "Nachfragen", off: "Aus" };
const CHARACTERS_PER_TOKEN = 3.6;
const MANY_TOKENS = 4000;

async function ask(path, method = "GET", body) {
  const options = { method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) };
  // Eine Aenderung darf dauern, denn oft muss dafuer erst ein Server anhalten.
  const response = await reach(`/api/mcp${path}`, options, method === "GET" ? 5000 : 30000).catch(() => null);
  if (!response) throw new Error("Der Agent antwortet nicht. Versuche es gleich noch einmal.");
  const answer = await response.json().catch(() => null);
  if (!answer) throw new Error("Das hat nicht geklappt. Versuche es gleich noch einmal. Einzelheiten stehen am PC in logs/agent.log.");
  if (!response.ok) throw Object.assign(new Error(answer.error), { locked: answer.unlock });
  return answer;
}

/** Vom Handy nimmt der Laptop hier nur etwas an, wenn sich der Nutzer in den letzten zehn Minuten mit Fingerabdruck oder PIN ausgewiesen hat. */
async function unlock() {
  const { ok, error } = await askApp("unlock");
  if (!ok) throw new Error(error);
}

/** Ist es am Handy verschlossen, nach der Freischaltung genau einmal wiederholen */
async function call(...request) {
  try {
    return await ask(...request);
  } catch (error) {
    if (!error.locked) throw error;
    await unlock();
    return ask(...request);
  }
}

export class Servers {
  constructor() {
    this.dialog = window_("servers");
    this.list = $("#server-list");
    this.paste = $("#paste");
    this.editor = $("#editor");
    this.opened = new Set(); // Aufgeklappte Bereiche, damit sie beim Aktualisieren offen bleiben
    this.whole = !IN_APP; // Zeigt das Fenster die volle Liste? In der App fehlt sie, bis der Nutzer sich ausgewiesen hat.
    this.paste.hidden = !this.whole;
    this.asked = this.shown = 0; // Die wievielte Frage nach der vollen Liste die letzte war, und zu welcher gehoert, was gerade dasteht
    this.turn = 0; // Zaehlt, wie oft ein Formular auf- oder zuging. Kommt die Antwort auf ein frueheres erst danach, aendert sie hier nichts mehr.
    $("#open-servers").addEventListener("click", () => {
      this.dialog.showModal();
      if (IN_APP) this.#load();
    });
    this.dialog.addEventListener("close", () => {
      this.queue = [];
      if (IN_APP) this.#forget();
      this.#edit(null);
    });
    this.paste.addEventListener("submit", (event) => {
      event.preventDefault();
      const { turn } = this;
      this.#attempt(this.paste, async () => {
        const { servers } = await call("/parse", "POST", { text: this.paste.elements.text.value });
        if (turn !== this.turn) return;
        this.queue = servers;
        this.#edit(this.queue.shift());
      });
    });
  }

  /** Ueber die Verbindung kommt am Handy nur eine gekuerzte Liste. Bearbeiten laesst sich damit nichts, deshalb holt sich das Fenster dort die volle. */
  show(servers) {
    this.servers = servers;
    $("#services ul").replaceChildren(...servers.map((server) => make("li", { "data-state": server.state }, make("b", {}, server.name), make("span", { title: server.error }, this.#summary(server)))));
    caption($("#open-servers"), servers.length ? "MCP-Server verwalten" : "MCP-Server einrichten", "MCP-Server");
    if (IN_APP) this.#load();
    else this.#fill(servers);
  }

  // --- Die volle Liste in der App

  async #load() {
    if (!this.dialog.open) return;
    const mine = ++this.asked;
    const answer = await ask("").catch((error) => error);
    if (mine < this.shown) return; // Eine neuere Antwort war schneller, oder das Fenster ist inzwischen zu.
    if (this.whole && !answer.servers && !answer.locked) return; // Nur das Netz hakt. Ist die Verbindung wieder da, kommt auch die naechste Liste.
    this.shown = mine;
    if (answer.servers) return this.#fill(answer.servers);
    const first = !this.whole && !this.gate?.isConnected;
    this.#lock(answer.message);
    if (first && answer.locked) this.#unlock(); // Das Fenster ging gerade erst auf. Danach fragt nur noch der Knopf.
  }

  /** Statt Liste und Eingabefeld nur der Grund und der Knopf. Eine Ablehnung, die schon darunter steht, bleibt stehen. */
  #lock(reason) {
    this.whole = false;
    this.paste.hidden = true;
    if (!this.gate?.isConnected) {
      const button = make("button.main", { type: "button", onclick: () => this.#unlock() }, "Freischalten");
      this.gate = make("div.empty", {}, make("p"), make("p.problem", { role: "alert" }), make("div.row", {}, button));
      this.list.replaceChildren(this.gate);
    }
    $("p", this.gate).textContent = reason;
  }

  #unlock() {
    this.#attempt(this.gate, async () => {
      await unlock();
      await this.#load();
    });
  }

  #forget() {
    this.shown = ++this.asked; // Was noch unterwegs ist, zaehlt nicht mehr.
    this.whole = false;
    this.list.replaceChildren();
  }

  // --- Liste

  #fill(servers) {
    this.whole = true;
    this.paste.hidden = !this.editor.hidden;
    const tokens = servers.flatMap(({ state, tools }) => (state === "ready" ? tools : [])).reduce((sum, { policy, size }) => sum + (policy === "off" ? 0 : size), 0) / CHARACTERS_PER_TOKEN;
    const restore = this.#remember();
    this.list.replaceChildren(
      ...servers.map((server) => this.#card(server)),
      tokens > MANY_TOKENS
        ? make("p.warning", {}, `Die Beschreibungen aller Werkzeuge belegen rund ${number(Math.round(tokens / 100) * 100)} Token. Das verkürzt das Gedächtnis des Agenten. Schalte Werkzeuge aus, die du nicht brauchst.`)
        : "",
    );
    restore();
  }

  /** Die Liste wird immer neu aufgebaut. Tastaturfokus und offene Protokolle sollen das ueberstehen, und wer gerade liest, bleibt an seiner Stelle. */
  #remember() {
    const controls = (card) => [...card.querySelectorAll("button, input, select, summary, pre")];
    const card = document.activeElement.closest("#server-list section");
    const index = card ? controls(card).indexOf(document.activeElement) : -1;
    const logs = [...this.list.querySelectorAll("section > pre")].map((log) => ({ log, left: log.scrollLeft, top: log.scrollTop }));
    return () => {
      for (const { log } of logs) this.#find(log.parentElement.dataset.name)?.append(log);
      for (const { log, left, top } of logs) log.scrollTo(left, top); // Erst wenn alle da sind, sonst ist das Fenster dabei zu kurz und rollt zurueck.
      const again = card && this.#find(card.dataset.name);
      if (again) controls(again)[index]?.focus({ preventScroll: true });
    };
  }

  #find(name) {
    return [...this.list.querySelectorAll("section")].find((card) => card.dataset.name === name);
  }

  /** Waehrend ein Auftrag laeuft, kommt vielleicht eine neue Liste. Ergibt, was jetzt an dieser Stelle steht: die neue Karte oder das Schloss. */
  async #again(place) {
    if (!this.whole && place !== this.gate) await this.#load(); // Vielleicht hat sich der Nutzer gerade erst ausgewiesen.
    return (this.whole ? this.#find(place.dataset.name) : this.gate) ?? place;
  }

  #summary({ state, tools }) {
    if (state !== "ready") return STATES[state];
    const usable = tools.filter(({ policy }) => policy !== "off").length;
    return usable === 1 ? "1 Werkzeug" : `${usable} Werkzeuge`;
  }

  #card(server) {
    const path = `/${encodeURIComponent(server.name)}`;
    const act = (path_, method, body) => () => this.#attempt(card, () => call(path + path_, method, body));
    const change = async ({ target }) => (await act("/enabled", "POST", { enabled: target.checked })()) || (target.checked = server.enabled);
    const card = make(
      "section",
      { "data-state": server.state, "data-name": server.name },
      make("h3", {}, server.name),
      make("p.summary", {}, server.error || this.#summary(server)),
      make(
        "div.row",
        {},
        server.state === "signin" ? this.#signIn(act("/reconnect", "POST", { sign_in: true })) : null,
        make("label.check", {}, make("input", { type: "checkbox", checked: server.enabled, onchange: change }), "Eingeschaltet"),
        server.enabled ? make("button", { type: "button", onclick: act("/reconnect", "POST", {}) }, "Neu verbinden") : null,
        make("button", { type: "button", onclick: () => this.#edit(stored(server), server.name) }, "Bearbeiten"),
        make("button", { type: "button", onclick: () => this.#attempt(card, async () => this.#log(card, (await call(`${path}/log`)).log)) }, "Protokoll"),
        twice(make("button", { type: "button" }, "Entfernen"), "Wirklich entfernen?", act("", "DELETE")),
      ),
      make("p.problem", { role: "alert" }),
      server.tools.length ? this.#tools(server, act) : null,
    );
    return card;
  }

  /** Angemeldet wird im Browser des PCs. Wer das Handy in der Hand hat, soll das vorher wissen. */
  #signIn(action) {
    if (!IN_APP) return make("button.main", { type: "button", onclick: action }, "Anmelden");
    return twice(make("button.main", { type: "button" }, "Anmelden"), "Öffnet den Browser am PC. Weiter?", action);
  }

  #tools(server, act) {
    const choice = (selected, change, policies, ...first) => {
      const onchange = async ({ target }) => target.value && ((await change(target.value)) || (target.value = selected ?? ""));
      const options = policies.map(([value, label]) => make("option", { value, selected: value === selected }, label));
      return make("select", { onchange }, ...first, ...options);
    };
    // Mit der Tastatur waehlt schon der erste Pfeil nach unten aus. Fuer alle Werkzeuge auf einmal darf das nicht „Frei“ sein.
    const [free, ...careful] = Object.entries(POLICIES);
    const details = make(
      "details",
      { open: this.opened.has(server.name), ontoggle: () => this.opened[details.open ? "add" : "delete"](server.name) },
      make("summary", {}, "Werkzeuge und Freigaben"),
      make("label.tool", {}, make("b", {}, "Alle Werkzeuge"), choice(null, (policy) => act("/policy", "POST", { policy })(), [...careful, free], make("option", { value: "" }, "Ändern auf"))),
      ...server.tools.map((tool) =>
        make("label.tool", {}, make("b", {}, tool.title), choice(tool.policy, (policy) => act("/policy", "POST", { tool: tool.name, policy })(), [free, ...careful]), make("span", {}, tool.description)),
      ),
    );
    return details;
  }

  async #log(place, text) {
    const card = await this.#again(place);
    if (!this.whole) return;
    $("pre", card)?.remove();
    card.append(make("pre", { tabIndex: 0 }, text || "Das Protokoll ist leer."));
  }

  // --- Anlegen und Bearbeiten

  #edit(config, previous = null) {
    const turn = ++this.turn;
    this.editor.hidden = !config;
    this.list.hidden = Boolean(config);
    this.paste.hidden = Boolean(config) || !this.whole;
    if (!config) {
      this.editor.replaceChildren();
      this.paste.reset();
      return;
    }
    const local = config.transport === "stdio";
    const here = IN_APP ? "dem PC" : "diesem Rechner";
    const input = (label, name, value, more = {}) => make("label", {}, label, make("input", { type: "text", name, value, autocomplete: "off", spellcheck: false, ...more }));
    const secrets = (label, name, hint) => {
      const rows = make("div.pairs");
      const add = (key = "", value = "", state = "Wert") =>
        rows.append(make("div.row", {}, make("input", { type: "text", name: `${name}-key`, value: key, placeholder: hint, "aria-label": "Name", spellcheck: false }), make("input", { type: "password", name: `${name}-value`, value, placeholder: state, "aria-label": "Wert", autocomplete: "new-password" })));
      Object.entries(config[name]).forEach(([key, value]) => add(key, value, previous === null || config.missing.includes(key) ? "Wert fehlt" : "gespeichert"));
      return make("fieldset", {}, make("legend", {}, label), rows, make("button", { type: "button", onclick: () => add() }, "Zeile hinzufügen"));
    };
    this.editor.replaceChildren(
      make("h3", {}, previous ? `„${previous}“ bearbeiten` : "Neuer Server"),
      local ? make("p.warning", {}, `Dieser Server ist ein Programm, das mit deinen Rechten auf ${here} läuft. Richte nur ein, wem du vertraust.`) : "",
      input("Name", "name", config.name, { required: true, maxLength: 40 }),
      ...(local
        ? [
            input("Befehl", "command", config.command, { required: true }),
            make("label", {}, "Argumente, eines je Zeile", make("textarea", { name: "args", rows: Math.max(2, config.args.length), spellcheck: false }, config.args.join("\n"))),
            input("Arbeitsordner", "cwd", config.cwd),
            secrets("Umgebungsvariablen", "env", "API_KEY"),
          ]
        : [
            input("Adresse", "url", config.url, { required: true }),
            Object.keys(config.env).length ? secrets("Werte für die Platzhalter", "env", "NAME") : "",
            secrets("Kopfzeilen", "headers", "Authorization"),
            this.#client(config.oauth, previous, input),
          ]),
      input("Längste Dauer eines Aufrufs in Sekunden", "timeout", config.timeout, { type: "number", min: 5, max: 7200 }),
      make("p.problem", { role: "alert" }),
      make("div.row", {}, make("button.main", {}, "Speichern und verbinden"), make("button", { type: "button", onclick: () => this.#edit(this.queue?.shift() ?? null) }, "Abbrechen")),
    );
    this.editor.onsubmit = (event) => {
      event.preventDefault();
      this.#attempt(this.editor, async () => {
        await call("", "POST", { server: this.#read(config), previous });
        if (IN_APP) await this.#load(); // Hinter dem Formular ist es vielleicht noch verschlossen.
        if (turn === this.turn) this.#edit(this.queue?.shift() ?? null);
      });
    };
    this.dialog.scrollTop = 0; // Die Liste davor war oft gerollt. Die Warnung gehoert ins Bild.
    $("input", this.editor).focus();
  }

  /** Eigener Zugang fuer Anbieter ohne automatische Registrierung, etwa Google */
  #client(client, previous, input) {
    return make(
      "details",
      { open: Boolean(client) },
      make("summary", {}, "Eigener OAuth-Zugang"),
      make("p", {}, "Nur nötig, wenn der Anbieter eine Client-ID verlangt. Sonst öffnet sich die Anmeldung von allein."),
      input("Anmeldeserver", "issuer", client?.issuer ?? "", { type: "url", placeholder: "https://accounts.google.com" }),
      input("Client-ID", "client_id", client?.client_id ?? ""),
      input("Client-Geheimnis", "client_secret", client?.client_secret ?? "", { type: "password", autocomplete: "new-password", placeholder: client && previous ? "gespeichert" : "" }),
      input("Berechtigungen, durch Leerzeichen getrennt", "scopes", client?.scopes?.join(" ") ?? ""),
      make("p", {}, "Weiterleitungsadresse für den Anbieter: ", make("b", {}, client?.redirect_uri ?? "http://127.0.0.1:8788/callback")),
    );
  }

  #read(config) {
    const { elements } = this.editor;
    const text = (name) => elements[name]?.value.trim() ?? "";
    const pairs = (name) => {
      const values = [...this.editor.querySelectorAll(`[name="${name}-value"]`)];
      return Object.fromEntries([...this.editor.querySelectorAll(`[name="${name}-key"]`)].map((key, i) => [key.value.trim(), values[i].value]).filter(([key]) => key));
    };
    return {
      ...config,
      name: text("name"),
      command: text("command"),
      args: text("args").split("\n").map((line) => line.trim()).filter(Boolean),
      cwd: text("cwd"),
      env: pairs("env"),
      url: text("url"),
      headers: pairs("headers"),
      oauth: text("client_id") ? { ...config.oauth, issuer: text("issuer"), client_id: text("client_id"), client_secret: text("client_secret"), scopes: text("scopes").split(/\s+/).filter(Boolean) } : null,
      timeout: Number(text("timeout")) || config.timeout,
      enabled: true,
    };
  }

  /** Aktion ausfuehren und einen Fehler dort zeigen, wo er entstanden ist. Ergibt, ob es geklappt hat. */
  async #attempt(place, action) {
    let problem = $(".problem", place);
    problem.textContent = "";
    try {
      const answer = await action();
      if (IN_APP && (answer?.servers || !this.whole)) this.#load(); // Es hat geklappt, also ist auch das Fenster nicht mehr verschlossen.
      else if (answer?.servers) this.show(answer.servers);
      return true;
    } catch (error) {
      if (place !== this.editor) problem = $(".problem", await this.#again(place)); // Ein Formular bleibt stehen, auch wenn es dahinter verschlossen ist.
      problem.textContent = error.message;
      return false;
    }
  }
}

/** Gespeicherter Server als Vorlage zum Bearbeiten. Geheime Werte kennt nur der Agent. */
const stored = ({ tools, state, error, size, ...server }) => ({
  ...server,
  env: Object.fromEntries(server.env.map((name) => [name, ""])),
  headers: Object.fromEntries(server.headers.map((name) => [name, ""])),
  policies: {},
});
