/** Einstellungen. Jede Aenderung gilt sofort, der Agent bestaetigt sie. */

import { $, make, seconds, window_ } from "./dom.js";

export class SettingsPanel {
  /** `prepare` macht den Lautsprecher bereit, auch wenn noch kein Gespraech lief. */
  constructor(send, prepare) {
    this.dialog = window_("settings");
    this.form = $("form", this.dialog);
    $("#open-settings").addEventListener("click", () => {
      this.dialog.showModal();
      this.#outputs();
    });
    $("#preview").addEventListener("click", async () => {
      await prepare();
      send({ type: "preview", voice: this.form.voice.value });
    });
    this.dialog.querySelectorAll("[data-audition]").forEach((button) =>
      button.addEventListener("click", async () => {
        await prepare();
        send({ type: "audition", kind: button.dataset.audition });
      }),
    );
    this.form.addEventListener("submit", (event) => event.preventDefault());
    this.form.addEventListener("input", ({ target }) => target.name === "speed" && this.#showSpeed());
    this.form.addEventListener("change", ({ target }) => {
      if (target.type === "time" && !target.value) return; // Noch nicht fertig getippt
      const counts = target.type === "range" || ["followup", "idle_minutes", "image_width", "ring_minutes"].includes(target.name);
      const value = target.type === "checkbox" ? target.checked : counts ? Number(target.value) : target.value;
      send({ type: "settings", values: { [target.name]: value } });
    });
  }

  voices(list) {
    this.form.voice.replaceChildren(...list.map(({ id, name }) => make("option", { value: id }, name)));
  }

  /** Was dem eigenen Browser auf dem Laptop fehlt, leer: nichts. Dann gibt es nichts einzuschalten. */
  browser(missing) {
    this.form.elements.browser.disabled = missing !== "";
    const hint = $("#browser-missing");
    hint.textContent = missing;
    hint.hidden = missing === "";
  }

  show(values) {
    this.values = values;
    for (const [name, value] of Object.entries(values)) {
      const input = this.form.elements[name];
      if (!input || input === document.activeElement) continue;
      if (input.type === "checkbox") input.checked = value;
      else input.value = value;
    }
    if (this.form.followup.value === "") this.form.followup.value = "0";
    this.#showSpeed();
  }

  /** Die Lautsprecher am PC. Der Agent spielt dort selbst, ohne den Browser. */
  async #outputs() {
    const answer = await fetch("/api/reminders/devices").then((response) => response.json(), () => null);
    const chosen = this.values.bell_device;
    const names = [...new Set([...(answer?.devices ?? []), ...(chosen ? [chosen] : [])])];
    this.form.bell_device.replaceChildren(make("option", { value: "" }, "Standardgerät von Windows"), ...names.map((name) => make("option", { value: name }, name)));
    this.form.bell_device.value = chosen;
  }

  stats({ reply_ms, stt_ms, first_ms, voice_ms, memory }) {
    $("#stats").textContent =
      `Letzte Antwort nach ${seconds(reply_ms)}. Rechenzeit: ${stt_ms} ms für das Erkennen, ${first_ms} ms bis zum ersten Wort, ${voice_ms} ms für die Stimme. ` +
      `Das Gedächtnis ist zu ${memory} % gefüllt.`;
  }

  #showSpeed() {
    this.form["speed-shown"].value = `${Math.round(this.form.speed.value * 100)} %`;
  }
}
