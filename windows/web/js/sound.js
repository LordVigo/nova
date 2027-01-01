/** Mikrofon und Lautsprecher. Alles laeuft durch einen einzigen AudioContext, denn nur dann kennt der Echo-Filter von Chrome den Ton des Agenten. */

const RATE = 48000;

export const loudness = (samples) => {
  let sum = 0;
  for (const value of samples) sum += value * value;
  return Math.sqrt(sum / samples.length) / 32768;
};

export class Sound {
  /** `on`: heard(block), played(id, samples, level), flushed(id, samples), lost(), sinkLost() */
  constructor(on) {
    this.on = on;
    this.stream = null;
  }

  /** Muss beim ersten Mal aus einem Klick heraus geschehen, sonst laesst der Browser keinen Ton zu. */
  async prepare() {
    // Scheitert es, weil der Agent gerade aus ist, darf der naechste Klick es noch einmal versuchen.
    this.ready ??= this.#build().catch((error) => {
      this.ready = null;
      throw error;
    });
    await this.ready;
    if (this.context.state !== "running") await this.context.resume();
  }

  /** Aus einem Klick heraus: Ohne den haelt der Browser den Ton einer frisch geladenen Seite an, und `prepare` wartet so lange. */
  resume() {
    if (this.context?.state === "suspended") this.context.resume();
  }

  async #build() {
    this.context = new AudioContext({ sampleRate: RATE, latencyHint: "interactive" });
    this.context.addEventListener("error", () => this.on.sinkLost());
    await this.context.audioWorklet.addModule("js/worklets.js");
    this.recorder = new AudioWorkletNode(this.context, "mikrofon", { numberOfOutputs: 0, channelCount: 1, channelCountMode: "explicit" });
    this.recorder.port.onmessage = ({ data }) => this.on.heard(data);
    this.speaker = new AudioWorkletNode(this.context, "lautsprecher", { numberOfInputs: 0, outputChannelCount: [1] });
    this.speaker.connect(this.context.destination);
    this.speaker.port.onmessage = ({ data }) => {
      if ("flushed" in data) this.on.flushed(data.flushed, data.samples);
      else this.on.played(data.id, data.samples, data.level);
    };
  }

  /** Das alte Mikrofon muss zuerst zu sein, sonst liefert Chrome es einfach noch einmal. Liefert false, wenn der Versuch ueberholt ist. */
  async openMicrophone(deviceId) {
    this.closeMicrophone();
    const attempt = (this.attempt = Symbol());
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { ...(deviceId && { deviceId: { exact: deviceId } }), echoCancellation: true, noiseSuppression: true, autoGainControl: false, channelCount: 1 },
    });
    if (attempt !== this.attempt) {
      stream.getTracks().forEach((track) => track.stop());
      return false;
    }
    this.stream = stream;
    stream.getAudioTracks()[0].addEventListener("ended", () => this.stream === stream && this.on.lost());
    this.source = this.context.createMediaStreamSource(stream);
    this.source.connect(this.recorder);
    return true;
  }

  closeMicrophone() {
    this.attempt = null;
    this.source?.disconnect();
    this.stream?.getTracks().forEach((track) => track.stop());
    this.source = this.stream = null;
  }

  /** Android gibt den Ton nur dann ueber den Weg mit Echo-Filter aus, wenn das Mikrofon schon offen ist. */
  async warmUp() {
    await this.rest();
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true } }).catch(() => null);
    return () => stream?.getTracks().forEach((track) => track.stop());
  }

  /** Haelt am Smartphone den Ton ganz an. Beim naechsten Gespraech sucht sich Android den Weg dann neu. */
  rest() {
    return this.context?.suspend();
  }

  get microphoneOpen() {
    return this.stream !== null;
  }

  mute(on) {
    this.stream?.getAudioTracks().forEach((track) => (track.enabled = !on));
  }

  /** Leere Kennung: immer das aktuelle Standardgeraet von Windows. */
  async setOutput(deviceId) {
    if (!this.context) return;
    if (this.context.sinkId !== deviceId) await this.context.setSinkId(deviceId);
    if (this.context.state !== "running") await this.context.resume(); // Verschwindet der Lautsprecher, haelt Chrome auch das Mikrofon an.
  }

  play(lane, id, samples) {
    if (!this.speaker) return;
    this.#tell({ do: "latency", seconds: this.context.outputLatency || this.context.baseLatency || 0 });
    this.speaker.port.postMessage({ do: "play", lane, id, samples }, [samples.buffer]);
  }

  flush(id) {
    if (this.speaker) this.#tell({ do: "flush", id });
    else this.on.flushed(id, 0);
  }

  duck(on) {
    if (this.speaker) this.#tell({ do: "duck", on });
  }

  #tell(message) {
    this.speaker.port.postMessage(message);
  }
}
