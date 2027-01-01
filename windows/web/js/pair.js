/** Koppelt diesen Browser mit dem Agenten. Wer den QR-Code am PC scannt, bringt den Code schon in der Adresse mit. */

import { $, IN_APP, tellApp } from "./dom.js";

const form = $("form");
const button = $("button", form);
const problem = $(".problem", form);

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  button.disabled = true;
  problem.textContent = "";
  try {
    const { model } = (await navigator.userAgentData?.getHighEntropyValues(["model"])) ?? {};
    const answer = await fetch("/api/pair", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code: form.code.value, name: model || navigator.userAgentData?.platform || "" }),
    });
    if (answer.ok) return location.replace("/");
    problem.textContent = (await answer.json()).error;
  } catch {
    problem.textContent = "Der PC antwortet nicht. Läuft der Agent dort noch?";
  }
  button.disabled = false;
});

/** Der Code steht als `c` neben Fingerabdruck und Rechnername, die nur die App braucht. Aeltere Links bestehen nur aus dem Code. */
const scanned = location.hash.slice(1);
const code = /^\d+$/.test(scanned) ? scanned : (new URLSearchParams(scanned).get("c") ?? "");
if (scanned) history.replaceState(null, "", "/");
if (IN_APP) {
  form.hidden = true;
  tellApp("openSetup", { reason: "pairing" }); // Die App koppelt selbst. Hier stuende das Handy ein zweites Mal in der Liste, als Browser.
} else if (/^\d{6}$/.test(code)) {
  form.code.value = code;
  form.requestSubmit();
} else form.code.focus();
