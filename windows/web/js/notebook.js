/** Fenster „Notizbuch“: Themen, Notizen, Dateien und die Mitschrift. */

import { $, ask, make, twice, window_ } from "./dom.js";
import { downloads } from "./files.js";

const DAY = new Intl.DateTimeFormat("de-DE", { day: "numeric", month: "long", year: "numeric" });
const TIME = new Intl.DateTimeFormat("de-DE", { hour: "2-digit", minute: "2-digit" });
const count = (amount, one, many) => (amount === 1 ? `1 ${one}` : `${amount} ${many}`);

function when(stamp) {
  const moment = new Date(stamp);
  const yesterday = new Date();
  yesterday.setDate(yesterday.getDate() - 1);
  if (moment.toDateString() === new Date().toDateString()) return `heute um ${TIME.format(moment)} Uhr`;
  if (moment.toDateString() === yesterday.toDateString()) return `gestern um ${TIME.format(moment)} Uhr`;
  return `am ${DAY.format(moment)}`;
}

async function call(path, method = "GET", body) {
  const response = await ask(`/api/${path}`, { method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) });
  const answer = await response.json().catch(() => null);
  if (!response.ok || !answer) throw new Error(answer?.error ?? "Das hat nicht geklappt. Einzelheiten stehen am PC in logs/agent.log.");
  return answer;
}

export class Notebook {
  /** `send` schickt Nachrichten an den Agenten. */
  constructor(send) {
    this.dialog = window_("notes");
    this.body = $("#notes-body");
    this.problem = $(".problem", this.dialog);
    this.state = { active: null, topics: [] };
    $("#open-notes").addEventListener("click", () => this.open());
    $("#writing-topic").addEventListener("click", () => this.open(this.state.active));
    $("#writing-end").addEventListener("click", () => send({ type: "notes_end" }));
    $("#notes-folder").addEventListener("click", () => this.#attempt(() => call("notebook/open", "POST")));
    $("#notes-back").addEventListener("click", () => this.#list());
    this.dialog.addEventListener("close", () => {
      if (!this.changed) this.topic = this.editing = null; // Esc oder die Zurück-Geste sollen nichts Getipptes verwerfen.
    });
  }

  show(state) {
    const before = JSON.stringify(this.#entry(this.topic));
    this.state = state;
    const active = this.#entry(state.active);
    $("#writing").hidden = !active;
    $("#writing-topic").textContent = active?.title ?? "";
    $("#notes-hint").hidden = Boolean(active || state.topics.length);
    if (!this.dialog.open || this.editing) return;
    if (!this.#entry(this.topic)) this.#list();
    else if (JSON.stringify(this.#entry(this.topic)) !== before) this.#read(this.topic);
  }

  /** Mit einem Thema gleich dessen Notizen zeigen */
  open(topic) {
    if (!this.dialog.open) this.dialog.showModal();
    if (this.editing) return; // Angefangenes Bearbeiten geht weiter.
    if (topic && this.#entry(topic)) this.#read(topic);
    else this.#list();
  }

  #entry(id) {
    return id ? this.state.topics.find((topic) => topic.id === id) : undefined;
  }

  #fill(title, ...content) {
    $("#notes-title").textContent = title;
    $("#notes-back").hidden = !this.topic;
    $("#notes-folder").hidden = Boolean(this.topic);
    this.problem.textContent = "";
    this.body.replaceChildren(...content.filter(Boolean));
  }

  async #attempt(action) {
    this.problem.textContent = "";
    try {
      return await action();
    } catch (error) {
      this.problem.textContent = error instanceof TypeError || error.name === "TimeoutError" ? "Der Agent antwortet nicht." : error.message;
    }
  }

  // --- Alle Themen

  #list() {
    this.topic = this.editing = null;
    const { topics, active } = this.state;
    const row = ({ id, title, points, files, updated }) =>
      make(
        "li",
        {},
        make("button", { type: "button", onclick: () => this.#read(id) }, make("b", {}, title), make("span", {}, [count(points, "Punkt", "Punkte"), files.length ? count(files.length, "Datei", "Dateien") : "", id === active ? "schreibt gerade mit" : when(updated)].filter(Boolean).join(", "))),
      );
    this.#fill(
      "Notizbuch",
      topics.length
        ? make("ul.topics", {}, ...topics.map(row))
        : make(
            "div.empty",
            {},
            make("p", {}, "Hier sammelt der Agent, was du behalten willst, nach Themen geordnet. Sag im Gespräch zum Beispiel:"),
            make("ul", {}, ...["Lass uns über meinen Umbau reden und schreib dabei mit.", "Halte fest, was wir bis jetzt besprochen haben.", "Schreib mir davon eine Zusammenfassung als PDF."].map((text) => make("li", {}, `„${text}“`))),
          ),
    );
  }

  // --- Ein Thema

  async #read(id) {
    const fresh = this.topic !== id;
    this.topic = id;
    const topic = await this.#attempt(() => call(`notebook/${id}`));
    if (this.topic !== id || this.editing) return;
    if (!topic) {
      const reason = this.problem.textContent;
      this.#list(); // Sonst bliebe ein verworfenes Formular stehen.
      this.problem.textContent = reason;
      return;
    }
    const known = this.#entry(id);
    const opened = !fresh && $("details", this.body)?.open;
    const sections = Map.groupBy(topic.points, ({ section }) => section);
    this.#fill(
      topic.title,
      id === this.state.active ? make("p.quiet", {}, "Der Agent schreibt hier gerade mit. Neues erscheint nach kurzer Zeit von selbst.") : null,
      known?.files.length ? make("section", {}, make("h3", {}, "Dateien"), make("ul.files", {}, ...known.files.map((file) => this.#file(file)))) : null,
      ...[...sections].map(([name, points]) => make("section", {}, make("h3", {}, name), this.#points(points))),
      topic.points.length ? null : make("p.quiet", {}, topic.mixed ? "Hier steht nur der Wortlaut. Die Notizen dazu hat der Agent bei den einzelnen Themen abgelegt." : "Noch keine Notizen."),
      topic.record ? make("details", { open: Boolean(opened) }, make("summary", {}, "Mitschrift im Wortlaut"), make("div.record", {}, topic.record.replaceAll(/^## /gm, "").trim())) : null,
      make(
        "div.row",
        {},
        make("button", { type: "button", onclick: () => this.#edit(topic) }, "Bearbeiten"),
        twice(make("button", { type: "button" }, "Thema löschen"), "Mit allen Dateien löschen?", () => this.#attempt(async () => this.show(await call(`notebook/${id}`, "DELETE")))),
      ),
    );
    if (fresh) this.dialog.scrollTop = 0;
  }

  /** Freier Text des Nutzers, etwa eine Tabelle, bleibt, wie er ihn geschrieben hat. */
  #points(points) {
    return make("ul.points", {}, ...points.map(({ text, day, listed, deep }) => make(listed ? (deep ? "li.deep" : "li") : "li.free", { title: day ? `Notiert am ${DAY.format(new Date(day))}` : "" }, text)));
  }

  #file(file) {
    const remove = twice(make("button", { type: "button" }, "Löschen"), "Wirklich löschen?", () => this.#attempt(async () => this.show(await call(`files/${file.id}`, "DELETE"))));
    return make("li", {}, make("div", {}, make("b", {}, file.title), make("small", {}, when(file.updated))), remove, downloads(file, (text) => (this.problem.textContent = text)));
  }

  #edit(topic) {
    this.editing = topic.id;
    this.changed = false;
    const save = async (event) => {
      event.preventDefault();
      const { title, text } = event.target.elements;
      const saved = await this.#attempt(() => call(`notebook/${topic.id}`, "PUT", { title: title.value, text: text.value, before: topic.text }));
      if (saved) leave();
    };
    const leave = () => {
      this.editing = null;
      this.changed = false;
      this.#read(topic.id);
    };
    this.#fill(
      topic.title,
      make(
        "form",
        { onsubmit: save, oninput: () => (this.changed = true) },
        make("label", {}, "Name des Themas", make("input", { name: "title", value: topic.title, maxLength: 70, required: true, autocomplete: "off" })),
        make("label", {}, "Notizen", make("textarea", { name: "text", value: topic.text, rows: 18 }), make("small", {}, "Zeilen mit ## sind Überschriften, Zeilen mit - einzelne Punkte.")),
        make("div.row", {}, make("button.main", {}, "Speichern"), make("button", { type: "button", onclick: leave }, "Verwerfen")),
      ),
    );
    $("#notes-back").hidden = true;
  }
}
