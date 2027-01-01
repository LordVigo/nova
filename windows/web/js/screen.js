/** PC Vision: auswaehlen, welches Fenster oder welchen Monitor Nova sieht, und anzeigen, was sie gerade sieht. Aufgenommen wird am PC, waehlen kann
    jedes Geraet. */

import { $, caption, make, window_ } from "./dom.js";

/** Was ueber die Freigabe zu sagen ist. `title` steht als eigenes Stueck da, nur ein langer Titel wird gekuerzt. */
const LINES = {
  live: (title) => ["Nova sieht: ", title],
  minimized: (title) => ["Nova sieht gerade nichts: ", title, " ist minimiert."],
  locked: () => ["Nova sieht gerade nichts: Der PC ist gesperrt."],
  lost: (title) => [title, " ist nicht mehr da. Wähle etwas anderes."],
  none: () => ["Nova sieht deinen Bildschirm noch nicht."],
};

export class Screens {
  constructor(send) {
    this.send = send;
    this.panel = $("#sight");
    this.dialog = window_("screens");
    this.list = $("#sources");
    this.asked = false; // Wer die Auswahl einmal gesehen hat, bekommt sie nicht noch einmal von selbst, bis die Freigabe ohne ihn endet.
    $("#share").addEventListener("click", () => this.choose());
    $("#unshare").addEventListener("click", () => {
      this.shared = false;
      send({ type: "share", source: null });
    });
  }

  /** So meldet es der Agent an alle. `source` fehlt, wenn nichts freigegeben ist. */
  show(sight) {
    const { source, state } = sight?.source ? sight : { source: null, state: "none" };
    const shared = !["none", "lost"].includes(state);
    if (this.shared && !shared) this.asked = false; // Mit dem Modus oder dem Gespraech. Verdeckt erfaehrt die Seite davon sonst nichts.
    this.shared = shared;
    this.panel.dataset.state = state;
    $("p", this.panel).replaceChildren(...LINES[state](source && make("b", { title: source.title }, source.title)));
    if (this.shared) caption($("#share"), "Andere Auswahl", "Ändern");
    else caption($("#share"), "Fenster oder Monitor wählen", "Auswählen");
    $("#unshare").hidden = !this.shared;
  }

  /** Fertig, sobald die Auswahl wieder zu ist, auch wenn nichts gewaehlt wurde. */
  choose() {
    if (!this.dialog.open) {
      this.asked = true;
      this.dialog.showModal();
      this.#load();
    }
    return new Promise((resolve) => this.dialog.addEventListener("close", resolve, { once: true }));
  }

  /** Wie `choose`, aber nur, wenn Nova im Modus PC Vision noch nichts zu sehen hat */
  async offer() {
    if (document.body.dataset.mode === "screen" && !this.shared) await this.choose();
  }

  /** Der Modus ist ein anderer. */
  leave() {
    this.asked = false;
    this.dialog.close();
  }

  async #load() {
    const mine = (this.loading = Symbol());
    const wanted = () => mine === this.loading && this.dialog.open;
    this.list.replaceChildren(make("p.quiet", {}, "Einen Moment …"));
    let sources;
    try {
      ({ sources } = await (await fetch("/api/screen", { signal: AbortSignal.timeout(10000) })).json());
    } catch {
      sources = null;
    }
    if (!wanted()) return;
    if (!sources) {
      const problem = "Vom PC kommt gerade keine Antwort. Schließe die Auswahl und öffne sie noch einmal.";
      return this.list.replaceChildren(make("p.problem", { role: "alert" }, problem));
    }
    const entries = sources.map((source) => this.#entry(source));
    this.list.replaceChildren(...entries);
    for (const [index, { id, minimized }] of sources.entries()) {
      if (minimized) continue; // Davon gibt es gerade kein Bild.
      // Der PC macht sie nacheinander, also auch nacheinander holen.
      const picture = make("img", { alt: "", src: `/api/screen/${encodeURIComponent(id)}/preview?${Date.now()}` });
      const there = await picture.decode().then(() => true, () => false);
      if (!wanted()) return;
      if (there) $("span", entries[index]).append(picture);
    }
  }

  #entry({ id, title, program, minimized }) {
    const pick = () => {
      this.send({ type: "share", source: id });
      this.dialog.close();
    };
    const about = [make("span", {}, minimized ? "Minimiert" : ""), make("b", {}, title), make("small", {}, program)];
    return make("button.source", { type: "button", title, onclick: pick }, ...about);
  }
}
