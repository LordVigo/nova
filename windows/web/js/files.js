/** Dateien des Agenten herunterladen, am PC und am Handy. */

import { askApp } from "./app.js";
import { $, IN_APP, make } from "./dom.js";

// Kommt die App wieder nach vorn, baut sich das Gespraech neu auf. Deshalb steht hier und nicht an den Knoepfen, was mit den Dateien ist.
const kept = new Map(); // Was die App abgelegt hat, und unter welcher Nummer sie es kennt
const coming = new Set(); // Was sie gerade holt

/** Chrome laedt von einer Adresse mit selbst ausgestelltem Zertifikat nichts herunter, was als Download verlinkt ist. Deshalb holt die Seite die Datei selbst. */
async function download(link, name, problem) {
  link.setAttribute("aria-busy", "true");
  try {
    const response = await fetch(link.href);
    if (!response.ok) throw new Error((await response.json().catch(() => null))?.error ?? "Die Datei lässt sich gerade nicht erzeugen. Einzelheiten stehen am PC in logs/agent.log.");
    const address = URL.createObjectURL(await response.blob());
    make("a", { href: address, download: name }).click();
    setTimeout(() => URL.revokeObjectURL(address), 60000);
  } catch (error) {
    problem(error instanceof TypeError ? "Der Agent antwortet nicht. Die Datei lässt sich erst laden, wenn er wieder läuft." : error.message);
  } finally {
    link.removeAttribute("aria-busy");
  }
}

/** Ein WebView legt nichts ab. In der App holt diese die Datei deshalb selbst. */
async function order(link, name, version, problem) {
  const path = link.getAttribute("href"), file = version + path, dialog = link.closest("dialog");
  if (coming.has(file)) return; // Zweimal getippt, sonst laege sie auch zweimal da.
  coming.add(file);
  refresh(version);
  const { ok, error, n } = await askApp("download", { path, name });
  coming.delete(file);
  if (ok) kept.set(version, n);
  else problem(error);
  const here = refresh(version).find((place) => place.closest("dialog") === dialog);
  if (ok) here?.lastChild.scrollIntoView({ block: "nearest" });
}

/** Ueberall, wo diese Fassung gerade steht, den neuen Stand zeigen, auch an Knoepfen, die es beim Tippen noch nicht gab. Liefert die Stellen. */
function refresh(version) {
  const places = [...document.querySelectorAll(".downloads")].filter((place) => place.dataset.version === version);
  places.forEach((place) => place.dispatchEvent(new Event("refresh")));
  return places;
}

function opener(version, problem) {
  const open = async () => {
    const { ok, error } = await askApp("open", { file: kept.get(version) });
    if (!ok) problem(error);
  };
  return make("div.row", {}, make("span", {}, "Liegt in „Downloads“."), make("button", { type: "button", onclick: open }, "Öffnen"));
}

/** Knoepfe fuer alle Formate einer Datei. Das gewuenschte Format steht zuerst. */
export function downloads({ id, title, updated, formats }, problem) {
  const version = `${id} ${updated}`; // Schreibt der Agent die Datei neu, liegt am Handy noch die alte.
  const links = formats.map(({ format, label, name }, index) =>
    make(
      index ? "a" : "a.main",
      {
        href: `/api/files/${id}?format=${format}`,
        title: name,
        "aria-label": `${title} als ${label} herunterladen`,
        onclick: (event) => {
          event.preventDefault();
          if (IN_APP) order(event.currentTarget, name, version, problem);
          else download(event.currentTarget, name, problem);
        },
      },
      index ? label : `${label} herunterladen`,
    ),
  );
  const place = make("div.downloads", { "data-version": version }, ...links);
  const draw = () => {
    for (const link of links) link.ariaBusy = coming.has(version + link.getAttribute("href")) ? "true" : null;
    if (kept.has(version) && !$(".row", place)) place.append(opener(version, problem));
  };
  place.addEventListener("refresh", draw);
  draw();
  return place;
}
