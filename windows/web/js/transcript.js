/** Die Unterhaltung zum Mitlesen. Text, der noch nicht gesprochen wurde, erscheint blass. */

import { $, argumentList, make, number, seconds } from "./dom.js";
import { downloads } from "./files.js";
import { card } from "./reminders.js";

const STATES = {
  running: "läuft",
  background: "läuft im Hintergrund",
  done: "fertig",
  error: "Fehler",
  cancelled: "abgebrochen",
};

/** So heissen gespeicherte Eintraege als Nachricht. */
const STORED = { user: "user_final", tool: "tool", backchannel: "backchannel", note: "note", bell: "bell" };
const DAY = new Intl.DateTimeFormat("de-DE", { weekday: "long", day: "numeric", month: "long" });

/** Text, in dem Webadressen anklickbar sind. Satzzeichen am Ende gehoeren nicht dazu. */
const linked = (text) =>
  text.split(/(https?:\/\/[^\s<>"„“]*[^\s<>"„“.,;:!?)\]])/).map((part, index) => (index % 2 ? make("a", { href: part, target: "_blank", rel: "noopener noreferrer" }, part) : part));

export class Transcript {
  /** `send` schickt Nachrichten an den Agenten, `openTopic` zeigt ein Thema im Notizbuch, `problem` meldet dem Nutzer einen Fehler. */
  constructor(send, { openTopic, problem }) {
    this.send = send;
    this.openTopic = openTopic;
    this.problem = problem;
    this.scroll = $("#scroll");
    this.list = $("#talk");
    this.latest = $("#latest");
    this.latest.addEventListener("click", () => this.#follow());
    this.scroll.addEventListener("scroll", () => this.#rolled(), { passive: true }); // Nur wer selbst rollt, verlaesst das Ende.
    new ResizeObserver(() => this.stick && this.#follow()).observe(this.scroll);
    this.reset([]);
  }

  /** `open`: Nummer der Antwort, die gerade laeuft. Was davon schon gesprochen ist, meldet der Agent gleich danach. `pending`: offene Freigaben und Formulare.
      Wer weiter oben las, bleibt dort, und was schon in einem Formular steht, bleibt stehen. */
  reset(items, forgotten = 0, open = null, partial = null, pending = []) {
    const before = this.lines;
    const places = this.stick === false ? this.#places() : null;
    this.lines = new Map(); // "you:3", "agent:7", "tool:t2" …
    this.replies = new Map();
    this.list.replaceChildren();
    let day = new Date().toDateString();
    for (const item of items) {
      const moment = new Date(item.time * 1000);
      if (moment.toDateString() !== day) this.list.append(make("li.day", {}, DAY.format(moment)));
      day = moment.toDateString();
      if (STORED[item.kind]) this.apply({ ...item, type: STORED[item.kind] });
      else {
        this.apply({ type: "agent_begin", turn: item.turn, id: item.id });
        this.apply(item.id === open ? { type: "agent_text", id: item.id, text: item.text } : { type: "agent_end", id: item.id, text: item.text, cut: item.cut });
      }
    }
    if (day !== new Date().toDateString()) this.list.append(make("li.day", {}, DAY.format(new Date()))); // Was jetzt kommt, ist von heute.
    if (forgotten) this.apply({ type: "forgotten", turn: forgotten });
    if (partial) this.apply({ type: "user_partial", ...partial });
    for (const question of pending) {
      const key = `form:${question.id}`;
      const old = before.get(key);
      if (old?.question === JSON.stringify(question)) this.#add(key, old); // Die Nummer allein genuegt nicht: Nach einem Neustart zaehlt der Agent von vorn.
      else this.apply(question);
    }
    if (!places) return this.#follow();
    const [key, place] = places.find(([key]) => this.lines.has(key)) ?? [];
    this.scroll.scrollTop = key ? this.scroll.scrollTop + this.lines.get(key).getBoundingClientRect().top - place.top : 0;
    this.#rolled(); // Rollt dabei nichts, meldet der Browser auch nichts.
  }

  apply(message) {
    this[message.type]?.(message);
    if (this.stick) this.#follow();
  }

  // --- Nutzer

  user_partial({ turn, text }) {
    const line = this.#line(`you:${turn}`, "li.you", { turn });
    line.classList.add("partial");
    $("p", line).textContent = text;
  }

  user_final({ turn, text, frame }) {
    const line = this.#line(`you:${turn}`, "li.you", { turn });
    line.classList.remove("partial");
    $("p", line).textContent = text;
    $("button", line)?.remove();
    if (!frame) return;
    const picture = `/api/pictures/${frame}`;
    const button = make("button.picture", { type: "button", title: "Bild vergrößern", onclick: () => this.#enlarge(picture) });
    // Erst laden, wenn es zu sehen ist: Unterwegs kostet jedes Bild Datenvolumen. Alte gibt es irgendwann nicht mehr.
    button.append(make("img", { loading: "lazy", src: picture, alt: "Bild zu diesem Satz", onerror: () => button.remove() }));
    line.append(button);
  }

  user_drop({ turn }) {
    this.#remove(`you:${turn}`);
  }

  backchannel({ text }) {
    this.list.append(make("li.nod", {}, make("p", {}, text)));
  }

  // --- Agent

  agent_begin({ turn, id }) {
    const [said, ahead] = [make("span"), make("span.ahead")];
    const line = make("li.agent", { hidden: true }, make("p", {}, said, ahead));
    line.dataset.turn = turn;
    this.lines.set(`agent:${id}`, line);
    this.replies.set(id, { line, said, ahead, text: "", pieces: [] });
    this.list.append(line);
  }

  agent_text({ id, text }) {
    const reply = this.replies.get(id);
    if (!reply) return;
    reply.text += text;
    reply.ahead.append(text);
    reply.line.hidden = !reply.text;
  }

  agent_audio({ id, from, to, start, samples }) {
    this.replies.get(id)?.pieces.push({ from, to, start, samples });
  }

  /** Wie weit der Agent gesprochen hat, hier oder auf einem anderen Geraet */
  progress({ id, samples }) {
    const reply = this.replies.get(id);
    const piece = reply?.pieces.findLast(({ start }) => start < samples);
    if (!piece) return;
    const position = piece.from + (piece.to - piece.from) * Math.min(1, (samples - piece.start) / piece.samples);
    const space = reply.text.slice(Math.floor(position)).search(/\s|$/);
    const end = Math.min(piece.to, Math.floor(position) + space);
    if (end === reply.said.textContent.length) return;
    reply.said.textContent = reply.text.slice(0, end);
    reply.ahead.textContent = reply.text.slice(end);
  }

  agent_end({ id, text, cut }) {
    const line = this.lines.get(`agent:${id}`); // Nach dem Neuladen der Seite kann das genaue Ende nachgereicht werden.
    this.replies.delete(id);
    if (!line) return;
    if (!text) return this.#remove(`agent:${id}`);
    line.hidden = false;
    $("p", line).textContent = text;
    $("small", line)?.remove();
    if (cut) line.append(make("small", {}, "unterbrochen"));
  }

  // --- Werkzeuge und Rueckfragen

  tool({ id, server, title, args, state, text, time }) {
    const known = this.lines.get(`tool:${id}`);
    if (!known && !time && state !== "running") return; // Nach „Verlauf löschen“
    const line = this.#line(`tool:${id}`, "li.tool", {}, () => make("details", {}, make("summary", {}, make("b", {}, title), ` mit ${server} `, make("span")), argumentList(args), make("p")));
    if (!known) [...this.replies.values()].at(-1)?.line.before(line); // Ein Auftrag kann 30 davon brauchen. Die Antwort dazu bleibt so lange unten.
    if (!known) line.begun = performance.now() - (time ? Math.max(0, Date.now() - time * 1000) : 0); // Aus dem Verlauf: laeuft vielleicht schon laenger
    const running = state === "running" || state === "background";
    line.dataset.state = state;
    const lasted = performance.now() - line.begun;
    const duration = !running && known && lasted > 1000 ? ` nach ${seconds(lasted)}` : "";
    $("summary span", line).textContent = running && text ? `${STATES[state]}: ${text}` : `${STATES[state]}${duration}`;
    $("p", line).replaceChildren(...(running ? [] : linked(text)));
    $("button", line)?.remove();
    if (running) line.append(make("button", { type: "button", onclick: () => this.send({ type: "cancel_tool", id }) }, "Abbrechen"));
  }

  // --- Notizbuch

  /** Etwas ist notiert, oder der Agent schreibt gerade nebenher daran. */
  note({ id, state, text, topic, file }) {
    const line = this.#line(`note:${id}`, "li.note");
    line.dataset.state = state;
    line.replaceChildren(
      make("p", {}, topic ? make("button.link", { type: "button", title: "Im Notizbuch zeigen", onclick: () => this.openTopic(topic.id) }, topic.title) : null, topic ? ": " : null, file ? make("b", {}, text) : text, state === "running" ? make("span.progress", {}, " …") : null),
      file ? downloads(file, this.problem) : "",
    );
  }

  note_progress({ id, characters }) {
    const line = this.lines.get(`note:${id}`); // Fehlt nach „Verlauf löschen“.
    const progress = line && $(".progress", line);
    if (progress) progress.textContent = ` … ${number(characters)} Zeichen`;
  }

  /** Eine Erinnerung hat angeklopft, oder ein Wecker klingelt. */
  bell(item) {
    if (item.state === "erledigt" && !item.time && !this.lines.has(`bell:${item.id}`)) return; // Nach „Verlauf löschen“
    const line = this.#line(`bell:${item.id}`, "li.bell");
    line.dataset.state = item.state;
    line.replaceChildren(...card(item, this.send));
  }

  confirm({ id, server, title, args, destructive }) {
    const answer = (ok) => () => this.send({ type: "confirm", id, ok });
    const line = this.#line(`ask:${id}`, "li.ask", {}, () => make("div"));
    line.replaceChildren(
      make("p", {}, `Der Agent möchte „${title}“ mit ${server} ausführen.`),
      argumentList(args),
      ...(destructive ? [make("p.warning", {}, "Das lässt sich möglicherweise nicht rückgängig machen.")] : []), // null stuende hier als Wort.
      make("div.row", {}, make("button.main", { type: "button", onclick: answer(true) }, "Erlauben"), make("button", { type: "button", onclick: answer(false) }, "Ablehnen"), make("small", {}, "Ja oder nein sagen geht auch.")),
    );
  }

  confirm_end({ id, ok }) {
    const line = this.lines.get(`ask:${id}`);
    if (!line) return;
    const title = $("p", line).textContent;
    line.className = "ask settled";
    line.replaceChildren(make("p", {}, title), make("small", {}, ok ? "Erlaubt" : "Nicht erlaubt"));
  }

  form(question) {
    const { id, server, message, fields, url } = question;
    const line = this.#line(`form:${id}`, "li.ask", {}, () => make("div"));
    line.question = JSON.stringify(question);
    const answer = (values) => this.send({ type: "answer", id, values });
    const submit = (event) => {
      event.preventDefault();
      if (url) window.open(url, "_blank", "noopener");
      answer(Object.fromEntries(fields.map((entry) => [entry.name, valueOf(entry, event.target)])));
    };
    line.replaceChildren(
      make(
        "form",
        { onsubmit: submit },
        make("p", {}, `${server} fragt: ${message}`),
        url ? make("p", {}, url) : null,
        ...fields.map(field),
        make("div.row", {}, make("button.main", {}, url ? "Seite öffnen" : fields.length ? "Absenden" : "Erlauben"), make("button", { type: "button", onclick: () => answer(null) }, "Ablehnen")),
      ),
    );
  }

  form_end({ id }) {
    this.#remove(`form:${id}`);
  }

  // --- Verlauf

  /** Der Agent erinnert sich nur noch ab dieser Runde. */
  forgotten({ turn }) {
    $(".forgotten", this.list)?.remove();
    const first = [...this.list.children].find((line) => Number(line.dataset.turn) >= turn);
    const mark = make("li.forgotten", {}, "Ab hier erinnert sich der Agent");
    if (first) first.before(mark);
    else this.list.append(mark); // Nach einem Neustart: Alles Weitere kommt erst noch.
  }

  cleared() {
    this.reset([]);
  }

  #line(key, name, data, content = () => make("p")) {
    let line = this.lines.get(key);
    if (!line) {
      line = make(name, {}, content());
      Object.assign(line.dataset, data);
      this.#add(key, line);
    }
    return line;
  }

  #add(key, line) {
    this.lines.set(key, line);
    this.list.append(line);
  }

  #remove(key) {
    this.lines.get(key)?.remove();
    this.lines.delete(key);
  }

  #enlarge(picture) {
    const dialog = $("#picture");
    $("img", dialog).src = picture;
    dialog.showModal();
  }

  /** Wo was steht, vom ersten sichtbaren Eintrag an. Pixel allein genuegen nicht: Beim Neuaufbau fallen oben alte Eintraege weg. */
  #places() {
    const edge = this.scroll.getBoundingClientRect().top;
    return [...this.lines].map(([key, line]) => [key, line.getBoundingClientRect()]).filter(([, { bottom }]) => bottom > edge);
  }

  #rolled() {
    this.stick = this.latest.hidden = this.scroll.scrollHeight - this.scroll.scrollTop - this.scroll.clientHeight < 60;
  }

  #follow() {
    this.scroll.scrollTop = this.scroll.scrollHeight;
    this.stick = this.latest.hidden = true;
  }
}

const INPUTS = { date: "date", "date-time": "datetime-local", email: "email", uri: "url" };

/** Eingabefeld zu einer Angabe, die ein MCP-Server braucht */
function field({ name, label, description, kind, format, options, multiple, required, default: preset }) {
  const hint = description ? make("small", {}, description) : null;
  const check = (text, more) => make("label.check", {}, make("input", { type: "checkbox", name, ...more }), text);
  if (kind === "boolean") return make("div", {}, check(label, { checked: Boolean(preset) }), hint);
  if (multiple) return make("fieldset", {}, make("legend", {}, label), ...options.map((option) => check(option.label, { value: option.value, checked: (preset ?? []).includes(option.value) })), hint);
  if (kind === "choice") return make("label", {}, label, make("select", { name, required }, ...(preset == null ? [make("option", { value: "" }, "Bitte wählen")] : []), ...options.map((option) => make("option", { value: option.value, selected: option.value === preset }, option.label))), hint);
  const numeric = kind === "number" || kind === "integer";
  return make("label", {}, label, make("input", { name, type: numeric ? "number" : (INPUTS[format] ?? "text"), step: kind === "integer" ? "1" : "any", required, value: preset ?? "" }), hint);
}

function valueOf({ name, kind, multiple }, form) {
  if (kind === "boolean") return form.elements.namedItem(name).checked;
  return multiple ? new FormData(form).getAll(name) : form.elements.namedItem(name).value;
}
