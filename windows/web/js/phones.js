/** Fenster „Handy verbinden“ am PC: Zugang einschalten, Code zeigen, gekoppelte Geraete entfernen. */

import { $, make, twice, window_ } from "./dom.js";

const FIREWALL = {
  blocked: "Die Windows-Firewall sperrt das Handy aus. Doppelklicke im Ordner scripts auf firewall-handy.cmd und bestätige die Abfrage von Windows.",
  missing: "Die Windows-Firewall lässt das Handy noch nicht durch. Doppelklicke im Ordner scripts auf firewall-handy.cmd und bestätige die Abfrage von Windows.",
};
const DAY = new Intl.DateTimeFormat("de-DE", { dateStyle: "medium" });
const MOMENT = new Intl.DateTimeFormat("de-DE", { dateStyle: "medium", timeStyle: "short" });
const KINDS = { app: "App", browser: "Browser" };

/** Was es ist und wann es zuletzt da war */
function about({ kind, online, seen, since, armed }) {
  const when = online ? "online" : seen ? `zuletzt am ${MOMENT.format(new Date(seen))}` : `gekoppelt am ${DAY.format(new Date(since))}`;
  return ` ${KINDS[kind] ?? kind}, ${when}${armed ? ", Wecker gestellt" : ""}`;
}

export class Phones {
  constructor() {
    this.dialog = window_("phones");
    this.switch = $("#phones-on");
    this.problem = $(".problem", this.dialog);
    $("#open-phones").addEventListener("click", () => {
      this.dialog.showModal();
      this.#call("", "GET").then(() => this.#code()); // Ist gerade ein Handy verbunden, erfaehrt diese Seite sonst nichts Neues.
    });
    this.dialog.addEventListener("close", () => this.#hide());
    this.switch.addEventListener("change", () => this.#call("", "POST", { on: this.switch.checked }));
    $("#new-code").addEventListener("click", () => this.#code());
    twice($("#forget-browsers"), "Wirklich alle entfernen?", () => this.#forgetBrowsers());
  }

  /** `state` ist null, wenn diese Seite selbst auf einem Smartphone laeuft. */
  show(state) {
    document.body.toggleAttribute("data-remote", !state);
    if (!state) return;
    const opened = state.open && !this.state?.open;
    const paired = state.devices.length > (this.state?.devices.length ?? Infinity);
    this.state = state;
    this.switch.checked = state.on;
    $("#phones-detail").textContent = state.detail;
    $("#phones-firewall").textContent = (state.open && FIREWALL[state.firewall]) || "";
    $("#phones-open").hidden = !state.open;
    $("#phones-url").textContent = state.url;
    $("#phones-list").replaceChildren(
      ...state.devices.map((device) =>
        make(
          "li", {}, make("span", {}, make("b", {}, device.name), about(device)),
          twice(make("button", { type: "button" }, "Entfernen"), "Wirklich entfernen?", () => this.#call(`/${device.id}`, "DELETE")),
        ),
      ),
    );
    $("#forget-browsers").hidden = !state.devices.some(({ kind }) => kind === "browser");
    if (paired) {
      this.#hide();
      $("#phones-detail").textContent = `${state.devices.at(-1).name} ist verbunden.`;
    } else if (!state.pairing) this.#hide();
    if (opened && !paired) this.#code();
  }

  async #code() {
    if (!this.dialog.open || !this.state?.open) return;
    const answer = await this.#call("/code", "POST");
    if (!answer) return;
    $("#code").hidden = false;
    $("#code img").src = answer.qr;
    $("#code output").value = `${answer.code.slice(0, 3)} ${answer.code.slice(3)}`;
    $("#phones-check").textContent = answer.check.match(/.{4}/g).join(" ");
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.#hide(), answer.seconds * 1000);
  }

  async #forgetBrowsers() {
    for (const { id, kind } of this.state.devices) if (kind === "browser") await this.#call(`/${id}`, "DELETE");
  }

  #hide() {
    clearTimeout(this.timer);
    $("#code").hidden = true;
  }

  async #call(path, method, body) {
    this.problem.textContent = "";
    try {
      const response = await fetch(`/api/phones${path}`, { method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) });
      const answer = await response.json();
      if (!response.ok) throw new Error(answer.error);
      if (path !== "/code") this.show(answer);
      return answer;
    } catch (error) {
      this.problem.textContent = error instanceof TypeError ? "Der Agent antwortet nicht." : error.message;
      if (this.state) this.switch.checked = this.state.on;
    }
  }
}
