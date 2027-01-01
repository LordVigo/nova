# CLAUDE.md

Diese Datei richtet sich an Claude Code und andere KI-Werkzeuge, die an diesem Repo arbeiten.

## Worum es geht

„Nova“ ist ein deutschsprachiger Sprachagent, der komplett lokal auf einem Laptop läuft (Windows 11, Radeon 890M, 64 GB): zuhören, antworten, sich unterbrechen lassen, Kamera und Bildschirm sehen, Notizbuch
führen, Dateien schreiben, erinnern und wecken, als Agent Aufträge in bis zu 30 Schritten erledigen, mit externen MCP-Servern und RSS-Feeds. Am Handy gibt es Nova als Android-App. Sie zeigt dieselbe Oberfläche
im selben Gespräch, gerechnet wird nur am Laptop. Es ist ein privates Nebenprojekt mit genau einem Nutzer, der Nova täglich benutzt.

## Was wo liegt

| Ordner | Was | Eigene Regeln |
|---|---|---|
| `windows/` | der Agent: Python-Programm und Weboberfläche | [windows/CLAUDE.md](windows/CLAUDE.md) |
| `android/` | die App: Kotlin | [android/CLAUDE.md](android/CLAUDE.md) |
| `schnittstelle/` | der Vertrag zwischen beiden: alle Nachrichten und Adressen, mit Beispielen, gegen die beide Seiten testen | [schnittstelle/README.md](schnittstelle/README.md) |

**Lies zuerst die `CLAUDE.md` des Teils, an dem du arbeitest.** Dort stehen Befehle, Aufbau und Fallen.

Dazu kommt `.github/` mit den Bildern der README und den Formularen für Issues. Fremde Pull Requests nimmt der Nutzer nicht an ([CONTRIBUTING.md](CONTRIBUTING.md)).

- Die Teile bleiben getrennt. Gemeinsam haben sie nur `schnittstelle/` und wenige Stellen, die auf beiden Seiten dasselbe rechnen müssen. Die nennt die jeweilige `CLAUDE.md`.
- Weitere Teile, etwa Satelliten, bekommen einen eigenen Ordner daneben, mit eigener `README.md` und `CLAUDE.md`. Sie sprechen mit dem Agenten nur über `schnittstelle/`.
- Ändert sich eine Nachricht, ändern sich `schnittstelle/README.md`, das Beispiel dazu und beide Seiten in einem Zug.

## Zusammenarbeit

- Antworten, Oberfläche, Dokumente und alles, was Nova sagt, sind **deutsch**.
- Der Nutzer möchte eigenständiges Arbeiten und macht die Abnahme selbst, vor allem alles mit echtem Mikrofon, Lautsprecher und Handy. Nach einer Änderung genügen die Einzeltests und die Prüfung, ob das
  Programm startet. Keine langen Testreihen. Offen sagen, was ungeprüft ist.
- Größere Vorhaben: erst Recherche und Plan, dann bauen. Pläne gehören nicht ins Repo.
- **Vorher fragen:** Downloads (Modelle, Programme, Töne), alles, was Daten ins Internet schickt, und Änderungen an Windows (Firewall, Aufgabenplanung, Treiber, Registry).

## Vorsicht

- **Dieses Repo ist zur Veröffentlichung gedacht.** Nichts Persönliches und keine Zugangsdaten hinein: keine echten Notizen, Namen, Adressen, Telefonnummern, Gerätekennungen, Pfade mit Benutzernamen,
  Schlüssel oder Token, auch nicht in Tests, Beispielen und Commit-Texten. Vor jedem Commit `git status` und `git diff --staged` lesen.
- **Bilder in `.github/bilder` zeigen nur Erfundenes.** Neue entstehen mit dem Gerüst aus `windows/tests/test_page.py` (echte Seite, falsches Modell), nie aus der Nova des Nutzers.
- **Der Datenordner gehört dem Nutzer** (Notizen, Verlauf, Erinnerungen, Zugangsdaten, gekoppelte Handys). Nie überschreiben, löschen oder zum Testen benutzen. Wo er liegt, sagt `windows/CLAUDE.md`.
- **Der Schlüssel, mit dem die App unterschrieben wird, liegt außerhalb des Repos.** Nie lesen, ausgeben, verschieben oder neu erzeugen.
- Committen, wenn der Nutzer es möchte, hochladen nur auf ausdrücklichen Wunsch.

## Schreibweise

Englische Bezeichner, deutsche Kommentare und Docstrings mit ae/oe/ue, sichtbare Texte mit echten Umlauten und „deutschen Anführungszeichen“. Bis 160 Zeichen je Zeile Code. Jede Datei beginnt mit einem Satz,
der ihre Aufgabe nennt. Kommentare erklären das Warum, bei Schwellenwerten gern mit dem Messwert. Fehlertexte sind ganze deutsche Sätze, die sagen, was zu tun ist.

## Version

Agent (`windows/agent/__init__.py`) und App (`nova.version` in `android/gradle.properties`) haben eigene Versionen und müssen nicht gleich sein. Beide begannen mit 1.0.0. Die App wird nur neu gebaut, wenn sich an ihr etwas
ändert. Ob sie zum Agenten passt, sagt `api` in `schnittstelle/README.md`.
