/**
 * Die Gespraechsspur: die letzten Sekunden als zwei Stimmen auf einem Band. Wo beide zugleich sprechen, wird aus Gelb und Blau Gruen.
 * Gezeichnet wird nur, wenn ein Balken dazukommt. Fluessiger waere huebscher, wuerde aber das Sprachmodell auf derselben Grafikeinheit bremsen.
 */

const STEP = 50; // Millisekunden je Balken
const PITCH = 3; // Pixel je Balken, davon einer Abstand
const SIZE = 2048; // Balken im Speicher, muss eine Zweierpotenz sein
const GAP = 4; // So viele Balken darf eine Zahl fuellen. Von einem anderen Geraet kommt nur alle 100 ms eine, und unterwegs auch mal spaeter.

const height = (level) => Math.min(1, Math.sqrt(level / 0.25));

export class Track {
  constructor(canvas) {
    this.canvas = canvas;
    this.pen = canvas.getContext("2d");
    this.lanes = { you: new Float32Array(SIZE), agent: new Float32Array(SIZE) };
    this.last = { you: 0, agent: 0 };
    this.marks = [];
    this.moving = false;
    this.calm = matchMedia("(prefers-reduced-motion: reduce)");
    new ResizeObserver(() => this.#fit()).observe(canvas);
    matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => this.#fit());
  }

  set running(on) {
    if (on === this.moving) return;
    this.moving = on;
    if (on) this.#loop();
  }

  add(lane, level) {
    const now = this.#column();
    const values = this.lanes[lane];
    const missing = now - this.last[lane];
    if (missing > 0) {
      for (let i = Math.max(1, missing - SIZE + 1); i < missing; i++) values[(this.last[lane] + i) % SIZE] = missing <= GAP ? level : 0;
      values[now % SIZE] = 0;
      this.last[lane] = now;
    }
    values[now % SIZE] = Math.max(values[now % SIZE], level);
  }

  /** Beschriftung am aktuellen Zeitpunkt: `cut`, `nod` oder `gap` mit der Laenge der Stille in Millisekunden. */
  mark(kind, text = "", length = 0) {
    this.marks.push({ kind, text, column: this.#column(), length: length / STEP });
  }

  clear() {
    this.lanes.you.fill(0);
    this.lanes.agent.fill(0);
    this.marks = [];
    this.#draw();
  }

  #column() {
    return Math.floor(performance.now() / STEP);
  }

  #fit() {
    const { clientWidth, clientHeight } = this.canvas;
    this.canvas.width = clientWidth * devicePixelRatio;
    this.canvas.height = clientHeight * devicePixelRatio;
    this.pen.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0);
    const style = getComputedStyle(this.canvas);
    this.colors = {};
    for (const name of ["you", "agent", "both", "faint", "muted"]) {
      this.canvas.style.color = `var(--${name})`; // Eine Zeichenflaeche kennt weder Variablen noch light-dark().
      this.colors[name] = style.color;
    }
    this.font = `13px ${style.fontFamily}`;
    this.#draw();
  }

  #loop() {
    if (!this.moving) return;
    const column = this.#column();
    if (column - (this.drawn ?? 0) >= (this.calm.matches ? 10 : 1)) {
      this.drawn = column;
      this.#draw();
    }
    requestAnimationFrame(() => this.#loop());
  }

  #draw() {
    const { pen, colors, canvas } = this;
    if (!colors) return;
    const [width, tall] = [canvas.clientWidth, canvas.clientHeight];
    const newest = this.#column();
    const reach = tall * 0.33;
    const [above, below] = [tall * 0.38, tall * 0.62];
    pen.clearRect(0, 0, width, tall);
    pen.fillStyle = colors.faint;
    pen.fillRect(0, above, width, 1);
    pen.fillRect(0, below, width, 1);
    for (let age = 0; age * PITCH < width + PITCH; age++) {
      const column = newest - age;
      const x = width - age * PITCH;
      const you = column <= this.last.you && this.last.you - column < SIZE ? height(this.lanes.you[column % SIZE]) * reach : 0;
      const agent = column <= this.last.agent && this.last.agent - column < SIZE ? height(this.lanes.agent[column % SIZE]) * reach : 0;
      this.#bar(x, above - you, above + you, colors.you);
      this.#bar(x, below - agent, below + agent, colors.agent);
      if (you && agent) this.#bar(x, Math.max(above - you, below - agent), Math.min(above + you, below + agent), colors.both);
    }
    this.#label(width, tall, newest, (above + below) / 2);
  }

  #bar(x, top, bottom, color) {
    if (bottom - top < 1) return;
    this.pen.fillStyle = color;
    this.pen.fillRect(x, top, PITCH - 1, bottom - top);
  }

  #label(width, tall, now, middle) {
    const { pen, colors } = this;
    pen.font = this.font;
    pen.textBaseline = "middle";
    this.marks = this.marks.filter((mark) => (now - mark.column) * PITCH < width + 60);
    for (const { kind, text, column, length } of this.marks) {
      const x = width - (now - column) * PITCH;
      if (kind === "cut") {
        pen.fillStyle = colors.agent;
        pen.fillRect(x, tall * 0.3, 2, tall * 0.64);
      } else if (kind === "nod") {
        pen.fillStyle = colors.you;
        pen.textAlign = "center";
        pen.fillText(text, x - 6, 9);
      } else {
        const start = x - length * PITCH;
        const half = pen.measureText(text).width / 2 + 5;
        pen.fillStyle = colors.muted;
        pen.textAlign = "center";
        pen.fillText(text, (start + x) / 2, middle);
        for (const [from, to] of [[start, (start + x) / 2 - half], [(start + x) / 2 + half, x]]) if (to > from) pen.fillRect(from, middle, to - from, 1);
      }
    }
  }
}
