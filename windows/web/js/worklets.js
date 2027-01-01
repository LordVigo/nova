/** Laeuft im Audio-Thread des Browsers: nimmt das Mikrofon auf und spielt die Stimme des Agenten ab. */

const QUANTUM = 128; // So viele Abtastwerte verarbeitet der Browser auf einmal.
const THIN = 3; // Von 48 auf 16 kHz
const BLOCK = 512; // 32 ms bei 16 kHz, genau ein Fenster der Stimmerkennung
const REPORT = 2400; // Alle 50 ms melden, wie viel zu hoeren war.
const FADE = 240; // 5 ms Ausblenden, damit ein Abbruch nicht knackt.
const DUCKED = 0.22;
const RAMP = 1 / (0.06 * sampleRate);

/** Tiefpass bei 7,4 kHz, damit beim Ausduennen kein Zischen entsteht: Sinc-Funktion mit Hamming-Fenster */
const FILTER = Float32Array.from({ length: 63 }, (_, i) => {
  const [x, cutoff] = [i - 31, 7400 / sampleRate];
  return (x ? Math.sin(2 * Math.PI * cutoff * x) / (Math.PI * x) : 2 * cutoff) * (0.54 + 0.46 * Math.cos((Math.PI * x) / 31));
});

class Microphone extends AudioWorkletProcessor {
  constructor() {
    super();
    this.past = new Float32Array(FILTER.length - 1 + QUANTUM);
    this.next = 0;
    this.block = new Int16Array(BLOCK);
    this.filled = 0;
  }

  process([[input]]) {
    if (!input) return true;
    this.past.copyWithin(0, QUANTUM);
    this.past.set(input, FILTER.length - 1);
    for (; this.next < QUANTUM; this.next += THIN) {
      let value = 0;
      for (let i = 0; i < FILTER.length; i++) value += FILTER[i] * this.past[this.next + i];
      this.#add(value);
    }
    this.next -= QUANTUM;
    return true;
  }

  #add(value) {
    this.block[this.filled++] = Math.max(-1, Math.min(1, value)) * 32767;
    if (this.filled < BLOCK) return;
    this.port.postMessage(this.block, [this.block.buffer]);
    this.block = new Int16Array(BLOCK);
    this.filled = 0;
  }
}

/** Zwei Spuren: 0 ist die Antwort, 1 sind Zuhoerlaute und Hoerproben. */
class Speaker extends AudioWorkletProcessor {
  constructor() {
    super();
    this.waiting = [[], []];
    this.position = [0, 0];
    this.tail = []; // Ausklang einer abgebrochenen Antwort
    this.gain = this.target = 1;
    this.id = 0;
    this.given = 0; // Abtastwerte der Antwort, die schon an die Ausgabe gegangen sind
    this.heard = 0; // Abtastwerte, die nach der Verzoegerung des Lautsprechers wirklich zu hoeren waren
    this.trail = []; // Stand je Takt, solange der Ton noch unterwegs ist
    this.delay = 0;
    this.energy = 0;
    this.since = 0;
    this.reported = -1;
    this.port.onmessage = ({ data }) => this[data.do](data);
  }

  play({ lane, id, samples }) {
    this.waiting[lane].push({ id, samples });
  }

  latency({ seconds }) {
    this.delay = Math.round((seconds * sampleRate) / 128);
  }

  duck({ on }) {
    this.target = on ? DUCKED : 1;
  }

  flush({ id }) {
    const [piece] = this.waiting[0];
    this.waiting[0] = [];
    const rest = piece ? [...piece.samples.subarray(this.position[0], this.position[0] + FADE)] : [];
    this.tail = rest.map((value, i) => (value / 32768) * this.gain * (1 - i / rest.length));
    this.position[0] = 0;
    this.port.postMessage({ flushed: id, samples: this.id === id ? this.heard : 0 });
    this.id = this.given = this.heard = 0;
    this.trail = [];
    this.reported = -1;
    this.target = 1;
  }

  take(lane, output) {
    const queue = this.waiting[lane];
    for (let i = 0; i < output.length && queue.length; i++) {
      const piece = queue[0];
      if (lane === 0 && piece.id !== this.id) {
        this.heard = this.given;
        this.report();
        this.id = piece.id;
        this.given = this.heard = 0;
        this.trail = [];
      }
      output[i] += piece.samples[this.position[lane]++] / 32768;
      if (lane === 0) this.given++;
      if (this.position[lane] >= piece.samples.length) {
        queue.shift();
        this.position[lane] = 0;
      }
    }
  }

  process(_, [[output]]) {
    this.take(0, output);
    for (let i = 0; i < output.length; i++) {
      this.gain += Math.max(-RAMP, Math.min(RAMP, this.target - this.gain));
      output[i] *= this.gain;
    }
    this.take(1, output);
    this.tail.splice(0, output.length).forEach((value, i) => (output[i] += value));
    for (const value of output) this.energy += value * value;
    this.trail.push(this.given);
    while (this.trail.length > this.delay) this.heard = this.trail.shift();
    this.since += output.length;
    const finished = this.id && !this.waiting[0].length && this.heard === this.given && this.reported !== this.heard;
    if (this.since >= REPORT || finished) this.report();
    return true;
  }

  report() {
    const level = Math.sqrt(this.energy / Math.max(1, this.since));
    this.energy = this.since = 0;
    if (level > 0 || this.reported !== this.heard) this.port.postMessage({ id: this.id, samples: this.heard, level });
    this.reported = this.heard;
  }
}

registerProcessor("mikrofon", Microphone);
registerProcessor("lautsprecher", Speaker);
