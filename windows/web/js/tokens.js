/** Die Zeile unter der Gespraechsspur: welches Sprachmodell gerade arbeitet und was es liest und schreibt, in Token. */

import { $, make, number } from "./dom.js";

const LONG = 800; // Token: Ab so viel neuem Text dauert das Lesen spuerbar, dann steht der Fortschritt dabei.
const AFTERGLOW = 6000; // So lange bleibt die Zeile fuer Nebenarbeiten nach dem Ende stehen.

const whole = (value) => number(Math.round(value));
const figure = (value, unit, name = "span") => make(name, {}, make("b", {}, whole(value)), ` ${unit}`);

export class Tokens {
  constructor() {
    this.area = $("#tokens");
    this.lanes = { talk: $("#tokens [data-lane=talk]"), aside: $("#tokens [data-lane=aside]") };
    this.timer = 0;
  }

  /** Nach einer Unterbrechung: Was die Zeile zeigte, ist vielleicht laengst vorbei. Arbeitet das Modell noch, kommen gleich neue Zahlen. */
  reset() {
    clearTimeout(this.timer);
    for (const line of Object.values(this.lanes)) line.replaceChildren();
    this.lanes.aside.hidden = true;
  }

  show(on) {
    this.area.hidden = !on;
  }

  update({ lane, state, input, fresh, read, output, rate, work, model }) {
    const line = this.lanes[lane];
    line.dataset.state = state;
    if (lane === "aside") {
      clearTimeout(this.timer);
      if (state === "done") this.timer = setTimeout(() => (line.hidden = true), AFTERGLOW);
      else line.hidden = false;
    }
    if (!input) return state === "done" && $("strong", line)?.replaceChildren("Fertig"); // Zum Schluss bleiben die letzten Zahlen stehen.
    const reading = fresh > LONG ? `Liest ${Math.round((100 * read) / fresh)} %` : "Liest";
    line.replaceChildren(
      make("span.model", {}, model),
      make("strong", {}, { reading, writing: "Schreibt", done: "Fertig" }[state]),
      ...(work ? [make("span.work", {}, `nebenher ${work}`)] : []),
      make("span", {}, "Eingabe ", figure(input, "Token")),
      figure(fresh, "davon neu", "span.fresh"),
      ...(output ? [make("span", {}, "Ausgabe ", figure(output, "Token"))] : []),
      ...(rate ? [figure(rate, "Token/s", "span.rate")] : []),
    );
  }
}
