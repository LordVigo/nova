/** Erinnerungen und Wecker: die Karten zum Reagieren, die Liste in der linken Spalte und das Fenster zum Stellen von Hand. */

import { $, ask, caption, make, twice, window_ } from "./dom.js";

const CLOCK = new Intl.DateTimeFormat("de-DE", { hour: "numeric", minute: "2-digit" });
const DAY = new Intl.DateTimeFormat("de-DE", { weekday: "long", day: "numeric", month: "long" });
const LIST = new Intl.ListFormat("de-DE");
const EVENING = 18; // Ab dann ist „heute Abend“ keine sinnvolle Auswahl mehr.
const REPEATS = [
  ["", "Einmal"],
  ["täglich", "Jeden Tag"],
  ["werktags", "Montag bis Freitag"],
  ["wöchentlich", "Jede Woche an diesem Wochentag"],
  ["monatlich", "Jeden Monat an diesem Tag"],
];

const clock = (stamp) => `${CLOCK.format(new Date(stamp))} Uhr`;

function dayOf(stamp) {
  const moment = new Date(stamp);
  for (const [offset, name] of [[0, "heute"], [1, "morgen"], [-1, "gestern"]]) {
    const other = new Date();
    other.setDate(other.getDate() + offset);
    if (moment.toDateString() === other.toDateString()) return name;
  }
  return DAY.format(moment);
}

const when = (stamp) => `${dayOf(stamp)} um ${clock(stamp)}`;

function status({ art, when: stamp, state, again, late }) {
  const alarm = art === "wecker";
  switch (state) {
    case "klingelt":
      return `Wecker für ${clock(stamp)}`;
    case "später":
      return `Meldet sich ${dayOf(again) === "heute" ? "" : `${dayOf(again)} `}um ${clock(again)} wieder`;
    case "verpasst":
      return late ? `Wecker verpasst, er war für ${when(stamp)} gestellt` : `Wecker ${when(stamp)} ohne Reaktion`;
    case "erledigt":
      return `${alarm ? "Wecker" : "Erinnerung"} für ${when(stamp)}, erledigt`;
    case "kommt":
      return "Wartet noch, bis es passt";
    default:
      return late ? `War für ${when(stamp)} gestellt` : `Erinnerung für ${dayOf(stamp) === "heute" ? "" : `${dayOf(stamp)}, `}${clock(stamp)}`;
  }
}

/** Knoepfe zu einer Meldung. `send` schickt die Reaktion an den Agenten. */
function actions(item, send) {
  const act = (action, later) => () => send({ type: "bell", id: item.id, action, ...(later && { later }) });
  const button = (label, name, ...rest) => make(name, { type: "button", onclick: act(...rest) }, label);
  if (item.state === "erledigt") return null;
  if (item.state === "klingelt") return make("div.row", {}, button("Ich bin wach", "button.main", "done"), button("Noch 10 Minuten", "button", "later", "10"));
  if (item.state !== "offen") return make("div.row", {}, button("Erledigt", "button", "done"));
  const later = [["10", "10 Minuten"], ["60", "1 Stunde"], ...(new Date().getHours() < EVENING ? [["abend", "Heute Abend"]] : [])];
  return make(
    "div.row",
    {},
    button("Erledigt", "button.main", "done"),
    make("select", { "aria-label": "Später noch einmal", onchange: ({ target }) => act("later", target.value)() }, make("option", { value: "", selected: true, disabled: true, hidden: true }, "Später"), ...later.map(([value, label]) => make("option", { value }, label))),
    button("Vorlesen", "button", "read"),
  );
}

/** Inhalt einer Karte, fuer die Mitschrift und die Listen */
export const card = (item, send) => [make("p", {}, make("b", {}, item.text)), make("small", {}, status(item)), actions(item, send)].filter(Boolean);

export class Reminders {
  constructor(send) {
    this.send = send;
    this.dialog = window_("reminders");
    this.form = $("form", this.dialog);
    this.problem = $(".problem", this.dialog);
    this.state = { open: [], planned: [] };
    $("#open-reminders").addEventListener("click", () => this.open());
    $("#reminder-new").addEventListener("click", () => this.#edit());
    $("#reminder-drop").addEventListener("click", () => this.#leave());
    this.form.addEventListener("submit", (event) => {
      event.preventDefault();
      this.#save();
    });
    this.form.addEventListener("change", () => this.#adapt());
    this.dialog.addEventListener("close", () => this.#leave());
  }

  /** Wie viele Erinnerungen und Wecker noch kommen */
  get waiting() {
    return this.state.planned.length + this.state.open.filter(({ state }) => ["klingelt", "später", "kommt"].includes(state)).length;
  }

  /** `names`: Die Apps dort haben dieselben Wecker gestellt und klingeln auch ohne den Laptop. */
  setArmed(names) {
    this.elsewhere = LIST.format(names);
    $("#reminder-hint").textContent = this.elsewhere
      ? `Er klingelt am Laptop und an ${this.elsewhere}, dort auch ohne Laptop.`
      : "Damit er klingelt, müssen der Laptop und dieses Programm anbleiben. Der Browser darf zu sein.";
  }

  show(state) {
    this.state = state;
    const { open, planned } = state;
    const next = planned.slice(0, 3);
    $("#bell-list").replaceChildren(
      ...open.map((item) => make("li.call", { "data-state": item.state }, ...card(item, this.send))),
      ...next.map((plan) => make("li", {}, make("b", {}, plan.text), make("span", {}, when(plan.when)))),
    );
    $("#bells-hint").hidden = Boolean(open.length || planned.length);
    caption($("#open-reminders"), planned.length > next.length ? `Alle ${planned.length} Erinnerungen` : "Erinnerungen öffnen", "Erinnerungen");
    if (this.dialog.open) this.#list();
  }

  open() {
    this.#list();
    if (!this.dialog.open) this.dialog.showModal();
  }

  #list() {
    const { open, planned } = this.state;
    const row = (plan) =>
      make(
        "li",
        {},
        make("div", {}, make("b", {}, plan.text), make("small", {}, `${plan.art === "wecker" ? "Wecker" : "Erinnerung"}, ${plan.often ? `${plan.often} um ${clock(plan.when)}, wieder ${dayOf(plan.when)}` : when(plan.when)}`)),
        make("div.row", {}, make("button", { type: "button", onclick: () => this.#edit(plan) }, "Ändern"), twice(make("button", { type: "button" }, "Löschen"), "Wirklich?", () => this.#call(`reminders/${plan.id}`, "DELETE"))),
      );
    $("#reminder-list").replaceChildren(
      ...(open.length ? [make("section", {}, make("h3", {}, "Gemeldet"), make("ul", {}, ...open.map((item) => make("li.call", { "data-state": item.state }, ...card(item, this.send)))))] : []),
      planned.length
        ? make("section", {}, make("h3", {}, "Kommt noch"), make("ul.plans", {}, ...planned.map(row)))
        : make("p.quiet", {}, "Es ist nichts gestellt. Sag im Gespräch „Erinnere mich morgen um drei an den Zahnarzt“ oder „Weck mich um sieben“, oder stell es hier von Hand."),
    );
  }

  // --- Von Hand

  /** Ohne `plan` neu anlegen */
  #edit(plan) {
    const { art, text, day, time, repeat } = this.form.elements;
    const soon = new Date(Date.now() + 3600000);
    const local = new Date(soon - soon.getTimezoneOffset() * 60000).toISOString();
    const [date, at] = (plan?.when ?? local).split("T");
    const often = plan?.repeat ?? "";
    const known = { "mo,di,mi,do,fr,sa,so": "täglich", "mo,di,mi,do,fr": "werktags" }[often] ?? (often.length === 2 ? "wöchentlich" : often);
    const options = REPEATS.some(([value]) => value === known) ? REPEATS : [...REPEATS, [known, plan.often]];
    repeat.replaceChildren(...options.map(([value, label]) => make("option", { value }, label)));
    this.editing = plan?.id ?? "";
    [art.value, text.value, day.value, time.value, repeat.value] = [plan?.art ?? "erinnerung", plan?.text ?? "", date, at.slice(0, 5), known];
    $("h3", this.form).textContent = plan ? "Ändern" : "Neu stellen";
    this.#adapt();
    this.problem.textContent = "";
    this.form.hidden = false;
    $("#reminder-new").hidden = true;
    this.form.scrollIntoView({ block: "nearest" });
    text.focus();
  }

  /** Ein Wecker braucht keinen Text. */
  #adapt() {
    const { art, text } = this.form.elements;
    text.required = art.value !== "wecker";
    text.placeholder = art.value === "wecker" ? "Wofür? Kann leer bleiben" : "Woran?";
    $("#reminder-hint").hidden = art.value !== "wecker";
  }

  #leave() {
    this.form.hidden = true;
    $("#reminder-new").hidden = false;
    this.problem.textContent = "";
  }

  async #save() {
    const button = $("button.main", this.form);
    if (button.disabled) return; // Ein zweiter Druck stellte alles doppelt.
    button.disabled = true;
    const values = Object.fromEntries(new FormData(this.form));
    if (await this.#call(this.editing ? `reminders/${this.editing}` : "reminders", this.editing ? "PUT" : "POST", values)) this.#leave();
    button.disabled = false;
  }

  async #call(path, method, body) {
    this.problem.textContent = "";
    try {
      const response = await ask(`/api/${path}`, { method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) });
      const answer = await response.json().catch(() => null);
      if (!response.ok || !answer) throw new Error(answer?.error ?? "Das hat nicht geklappt. Einzelheiten stehen am PC in logs/agent.log.");
      this.show(answer);
      return true;
    } catch (error) {
      this.problem.textContent = error instanceof TypeError || error.name === "TimeoutError" ? "Der Agent antwortet nicht." : error.message;
      return false;
    }
  }
}
