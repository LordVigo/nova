/** Laesst windows/web/js/worklets.js dieselben Toene verarbeiten wie die Tests der App und schreibt auf, was dabei herauskommt.
    Danach richten sich HeardTest und ThinnerTest. Aufruf nach jeder Aenderung an worklets.js: node android/tools/worklets.mjs */

import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const here = (path) => new URL(path, import.meta.url);
const source = readFileSync(here("../../windows/web/js/worklets.js"), "utf8").replaceAll("\r\n", "\n");
const QUANTUM = 128;

/** Klingt nach nichts, laesst sich aber in jeder Sprache genau gleich rechnen. */
const noise = (length, seed) => Int16Array.from({ length }, (_, n) => ((n * 7919 + seed * 104729) % 24001) - 12000);

const kinds = {};
class AudioWorkletProcessor {
  port = { postMessage: (message) => this.said.push(message) };
  said = [];
}
runInNewContext(source, { AudioWorkletProcessor, registerProcessor: (name, kind) => (kinds[name] = kind), sampleRate: 48000 });

// --- Mikrofon: drei Bloecke zu 1536 Werten ergeben drei zu 512.
const microphone = new kinds.mikrofon();
const input = noise(3 * 1536, 1);
for (let at = 0; at < input.length; at += QUANTUM) microphone.process([[Float32Array.from(input.subarray(at, at + QUANTUM), (value) => value / 32768)]]);
const thin = microphone.said.flatMap((block) => [...block]);

// --- Lautsprecher: Antwort aus zwei Saetzen, Zuhoerlaut dazwischen, leiser und wieder lauter, naechste Antwort, Abbruch mitten darin, Nachzuegler.
const DELAY = 10;
const events = [
  { at: 0, do: "play", lane: 0, id: 5, length: 6000, seed: 2 },
  { at: 3, do: "play", lane: 0, id: 5, length: 3000, seed: 3 },
  { at: 20, do: "duck", on: true },
  { at: 30, do: "play", lane: 1, id: 0, length: 1000, seed: 4 },
  { at: 45, do: "duck", on: false },
  { at: 60, do: "play", lane: 0, id: 6, length: 12000, seed: 5 },
  { at: 130, do: "duck", on: true },
  { at: 140, do: "flush", id: 6 },
  { at: 141, do: "flush", id: 6 },
  { at: 150, do: "play", lane: 0, id: 7, length: 100, seed: 6 },
  { at: 150, do: "play", lane: 0, id: 8, length: 5000, seed: 7 },
  { at: 230, do: "flush", id: 9 },
];
const speaker = new kinds.lautsprecher();
const tell = (data) => speaker.port.onmessage({ data });
tell({ do: "latency", seconds: (DELAY * QUANTUM) / 48000 });
const said = [];
const sound = [];
for (let at = 0; at < 240; at++) {
  for (const event of events.filter((event) => event.at === at)) tell(event.do === "play" ? { ...event, samples: noise(event.length, event.seed) } : event);
  const output = new Float32Array(QUANTUM);
  speaker.process([], [[output]]);
  for (const { flushed, id = flushed, samples, level = 0 } of speaker.said.splice(0)) if (id) said.push({ at, id, samples, level, flushed: flushed !== undefined });
  sound.push([output[0], output[QUANTUM - 1], output.reduce((sum, value) => sum + value * value, 0)]);
}

const lines = (list) => `[\n${list.map((entry) => `  ${JSON.stringify(entry)}`).join(",\n")}\n ]`;
const text = `{"source":"${createHash("sha256").update(source).digest("hex")}","quantum":${QUANTUM},"delay":${DELAY},
 "thin":${JSON.stringify(thin)},
 "events":${lines(events)},
 "said":${lines(said)},
 "sound":${lines(sound)}}\n`;
JSON.parse(text);
writeFileSync(here("../core/src/test/resources/worklets.json"), text);
console.log(`${thin.length} Werte vom Mikrofon, ${said.length} Meldungen, ${sound.length} Bloecke`);
