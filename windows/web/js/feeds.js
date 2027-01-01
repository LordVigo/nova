/** RSS-Feeds: das Fenster, in dem der Nutzer sie eintraegt und entfernt. Gelesen werden sie nur im Gespraech. */

import { $, ask, caption, make, twice, window_ } from "./dom.js";

const PATIENCE = 20000; // Nova holt dafuer bis zu zwei Seiten aus dem Internet, erst die Webseite, dann ihren Feed.

export class Feeds {
  constructor() {
    this.dialog = window_("feeds");
    this.form = $("form", this.dialog);
    this.problem = $(".problem", this.dialog);
    this.feeds = [];
    $("#open-feeds").addEventListener("click", () => {
      this.problem.textContent = "";
      this.dialog.showModal();
    });
    this.form.addEventListener("submit", (event) => {
      event.preventDefault();
      this.#add();
    });
  }

  show(feeds = []) {
    this.feeds = feeds;
    caption($("#open-feeds"), feeds.length ? "Feeds verwalten" : "Feeds einrichten", "Feeds");
    $("#feed-list").replaceChildren(
      feeds.length
        ? make("ul.plans", {}, ...feeds.map((feed) => this.#row(feed)))
        : make("p.quiet", {}, "Es ist noch kein Feed eingetragen. Viele Nachrichtenseiten und Blogs haben einen, meist genügt die Adresse der Seite."),
    );
  }

  #row({ id, title, url }) {
    return make("li", {}, make("div", {}, make("b", {}, title), make("small", {}, url)), twice(make("button", { type: "button" }, "Entfernen"), "Wirklich?", () => this.#call(`feeds/${id}`, "DELETE")));
  }

  async #add() {
    const { address } = this.form.elements;
    const button = $("button", this.form);
    if (button.disabled) return;
    button.disabled = true;
    button.textContent = "Wird geprüft …";
    if (await this.#call("feeds", "POST", { address: address.value })) address.value = "";
    button.disabled = false;
    button.textContent = "Hinzufügen";
  }

  async #call(path, method, body) {
    this.problem.textContent = "";
    try {
      const response = await ask(`/api/${path}`, { method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) }, PATIENCE);
      const answer = await response.json().catch(() => null);
      if (!response.ok || !answer) throw new Error(answer?.error ?? "Das hat nicht geklappt. Einzelheiten stehen am PC in logs/agent.log.");
      this.show(answer.feeds);
      return true;
    } catch (error) {
      this.problem.textContent = error instanceof TypeError || error.name === "TimeoutError" ? "Der Agent antwortet nicht." : error.message;
      return false;
    }
  }
}
