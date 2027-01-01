# CLAUDE.md für Nova auf Windows

Gilt zusätzlich zur [CLAUDE.md im Hauptordner](../CLAUDE.md). Die Bedienung steht in der [README](README.md), alle Nachrichten und Adressen in [schnittstelle/README.md](../schnittstelle/README.md),
die Herkunft von Schwellenwerten und Startoptionen in [docs/messungen.md](docs/messungen.md). Vor dem Ändern eines Werts dort nachsehen.

Ein Python-Prozess liefert die Weboberfläche für Chrome und startet das Sprachmodell über llama.cpp mit Vulkan als eigenen Prozess: Gemma 4 26B-A4B oder Muse Glimmer 1.5 30B, je Modus wählbar
(Vorgabe: Muse für den Modus Agent, sonst Gemma) und **immer nur eines geladen**.

## Daten und Programm

`paths.py` kennt alle Ordner. Der **Datenordner** ist `windows/daten`, außer die Umgebungsvariable `NOVA_DATEN` nennt einen anderen. `start.cmd` und `stop.cmd` lesen sie aus `lokal.cmd` (Vorlage:
`lokal.beispiel.cmd`). Darin liegen `config`, `notizen`, `logs`, `models` und `runtime`. Beides steht in `.gitignore`.

- **`config/` und `notizen/` sind echte Daten des Nutzers.** Nie überschreiben, löschen oder zum Testen benutzen. Git schützt sie nicht: Was dort gelöscht wird, ist weg.
- **Ein Testlauf bekommt immer eigene Ordner und einen eigenen Port.** Ohne `--config` stellt er die Einstellungen des Nutzers um und verbindet sich mit dessen Servern.
- Test-Nova und echte Nova teilen sich in demselben Chrome das Cookie `agent_session`. Nach einem Testlauf im eigenen Chrome muss die echte Seite neu geladen werden.
- `NOVA_DATEN` auf den echten Datenordner zu setzen ist für einen Testlauf richtig, denn dort liegen die Modelle. Eigene `--config` und `--notizen` braucht er trotzdem. `logs` und `runtime` teilt er sich
  mit der echten Nova, deshalb nie beide zugleich laufen lassen.

## Befehle

Aus dem Ordner `windows`. Es gibt keinen Bauschritt.

```powershell
# Starten und beenden (start.cmd ersetzt eine laufende ältere Version von selbst)
.\start.cmd
.\stop.cmd

# Testlauf mit eigenen Ordnern, und wieder beenden. Ein Handy am USB-Kabel erreicht ihn mit --handy-adresse 127.0.0.1 (../android/CLAUDE.md)
$env:NOVA_DATEN = "<Datenordner mit den Modellen>"
.venv\Scripts\python.exe -X utf8 -m agent --no-browser --port 8447 --notizen C:\Temp\nova-test\notizen --config C:\Temp\nova-test\config
.venv\Scripts\python.exe -X utf8 -m agent --stop --port 8447

# Eine Testdatei, ein einzelner Test
.venv\Scripts\python.exe -X utf8 -m unittest tests.test_dialog
.venv\Scripts\python.exe -X utf8 -m unittest tests.test_reminders.Ringing.test_a_reminder_knocks_once

# Lint (eine Konfigurationsdatei gibt es nicht)
uvx ruff check --no-cache --line-length 160 --select F,E9 agent tests
```

Alle Einzeltests gleichzeitig, in Git Bash. Sie brauchen weder Modelle noch Ton noch Internet, nur `page`, `web`, `gate` und `browser` öffnen ein unsichtbares Chrome:

```bash
for s in rules parts voice dialog devices screen nameplate notes papers mcp feeds web gate browser reminders page; do (.venv/Scripts/python.exe -X utf8 -m unittest tests.test_$s 2>&1 | tail -n 3 | sed "s/^/$s: /") & done; wait
```

`browser.Real` bedient Testseiten mit dem echten Motor und überspringt sich, wenn das Paket fehlt. Dafür `NOVA_DATEN` auf den Datenordner setzen, in dem `runtime/browser` liegt.

`page` und `dialog` dauern am längsten und lassen sich nach Testklassen aufteilen. Laufen zu viele Teile nebeneinander, bremsen sie sich so aus, dass
Fristen ablaufen, obwohl nichts kaputt ist. Schlägt dabei etwas fehl, den Teil zuerst allein wiederholen, dann urteilen.

Nur bei Bedarf, denn sie brauchen einen laufenden Agenten mit leerem Notizordner und rechnen auf der Grafikeinheit: `-m tests.talk` (künstlicher Gesprächspartner in Echtzeit, `--list` zeigt die Szenarien)
und `-m tests.browser` (unsichtbares Chrome). `-m tests.live_mcp` braucht Internet. Fehlende Pakete und Modelle lädt `bash scripts/einrichten.sh` (rund 39 GB, also vorher fragen).

Änderungen an `agent/` gelten erst nach einem Neustart, für `web/` genügt es, die Seite neu zu laden. Fehler stehen im Datenordner in `logs/agent.log`, `logs/llama.log` (Gemma) und `logs/muse.log`.

## Vorsicht mit der Hardware

- **Keine Dauerlast.** Der Entwicklungslaptop ging bei Messreihen zweimal hart aus, wahrscheinlich wegen Hitze. Nach einer Minute Rechnen am Stück steht er bei 90 Grad. Messungen mit vielen Anfragen brauchen
  Pausen und einen Temperaturwächter (`agent/heat.py`).
- Jedes der beiden Sprachmodelle belegt rund 22 GB. Läuft Nova schon, keine zweite daneben starten und die des Nutzers nicht ungefragt beenden.
- ROCm/HIP nicht starten: bricht auf diesem Laptop beim Laden ab.

## Aufbau

Jede Datei beginnt mit einem Satz, der ihre Aufgabe nennt. Hier steht, was man erst beim Lesen mehrerer Dateien sieht.

### Der Weg eines Satzes

`web/js/sound.js` → WebSocket → `server.py` → `Dialog` (`dialog.py`) → `Ears` → `Llama` → `Reply` + `Speaker` → WebSocket → Browser

`Dialog` ist die Mitte und läuft in einer einzigen asyncio-Schleife. Den Takt gibt das Mikrofon vor, alle 32 ms ein Fenster (`_on_frame`).

- **Heimliche Antwort:** Schon nach knapp 0,1 s Stille wird der Text erkannt und eine Antwort begonnen (`_write_down`, `_prepare`). `Reply` hält
  alles zurück, bis der Satz wirklich zu Ende ist (`_commit`, `released`). Spricht der Nutzer weiter, wird sie verworfen (`_resume`). Deshalb darf
  **nichts mit Nebenwirkung** passieren, bevor `reply.released` gesetzt ist.
- **Was gehört wurde, zählt:** Der Browser meldet mit `played`, wie viel er abgespielt hat. Wird Nova unterbrochen, kommt nur das wirklich
  Gehörte ins Gedächtnis (`_settle`).
- **Regeln statt Modell:** Ob ein Satz fertig, ein Einwurf eine Unterbrechung oder eine Antwort ein Ja ist, entscheidet `turns.py` ohne Modell.
  Was sich dort regeln und testen lässt, gehört nicht in den Prompt.
- **Echo:** Aller Ton während eines Gesprächs läuft durch den einen AudioContext der Seite, sonst kennt ihn der Echo-Filter von Chrome nicht.
  `echo.py` fängt den Rest auf.

### Stimme und Laute

- `tts.py`: Vorgabe ist **Jette** (Phonon über das Paket `ptts`). Misslingt ihr ein Stück zweimal, spricht `kartoffel:f01` es, nach zwei solchen Stücken bis zum Neustart (`Speaker.lost`).
  Ihr Modell liegt hinter einer Zustimmung bei Hugging Face, `hf_get.sh` kann es nicht laden. Nie nach dem Schlüssel fragen.
- **Schneller Anfang:** Wartet der Nutzer, geht von einem Stück der Anfang hinaus, während der Rest entsteht (`Flow`, `Reply._parts`). Das gibt es nur bei Tempo 1,1 (`EVEN`), denn
  jedes andere Tempo streckt das fertige Stück.
- **Eine Pause ist ein eigenes stilles Stück vor dem nächsten Satz,** nie am Ende einer Antwort. Sonst gälte „Ja, genau“ gleich nach ihrem letzten Wort als Zwischenruf.
- **Ob ein Laut passt, entscheidet `sounds.py`,** nie das Sprachmodell und im Zweifel dagegen. `choose()` ändert nichts, erst `count()` merkt sich den Laut, wenn die Antwort zu hören ist.
  Im Ton ist er ein `Piece` ohne Text auf Spur 0, nur dort kennt ihn die Echo-Prüfung. Die Aufnahmen gehören nicht zum Repo und liegen im
  Datenordner unter `models/tts/laute`. Fehlt eine, bleiben alle Laute aus (`tts.has_recordings`).

### Sprachmodell und Tempo

`llama.py` betreibt zwei Plätze: `_TALK` für das Gespräch, `_DESK` für Schreibarbeiten nebenher. Das Gespräch hat Vorrang, `hold()` hält
Schreibarbeiten an.

Die kurze Antwortzeit hängt daran, dass der **Anfang der Anfrage gleich bleibt** (Zwischenspeicher von llama.cpp). Daraus folgt:

- Systemtext (`prompts.system`) und Werkzeugliste ändern sich im Gespräch möglichst nicht. Sprache, Vision und PC Vision teilen sich denselben Text.
- Wechselndes (Uhrzeit, Stand des Notizbuchs, Erinnerungen) hängt als Bemerkung am Satz des Nutzers: `Entry.remark`.
- Muss sich der Anfang doch ändern, `_outdated()` aufrufen. Dann liest `_warm()` ihn in einer ruhigen Sekunde neu ein.
- `gemma.jinja` ist die Vorlage des Modells mit einer eigenen Änderung gegen heimliches Denken. Nicht durch das Original ersetzen.

### Zwei Modelle, immer nur eines geladen

`Llama` gibt es zweimal, die Unterschiede stehen in seinem `Profile` (`gemma()`, `muse()`). `Dialog._llama` ist immer das gewählte (`_choice()`,
`Settings.model`).

- **Es gibt nur einen Weg zu einem Modell:** `_fetch()` → `_bring()` → `_exchange()` (das andere beenden, dann laden) → `_learn()` (lesen lassen). Start,
  Moduswechsel, Einstellungen und Absturz gehen alle hindurch, und der letzte Klick gilt. Nie daneben ein Modell starten oder beenden.
- **Beim Umladen ruht das Gespräch** (`_change_over()`, `_halt()`, Zustand `loading`). Das Mikrofon ist stumm, niemand antwortet, und niemand springt ein.
  Werkzeuge im Hintergrund laufen weiter. Was der Nutzer tippt, hebt `_on_text()` auf.
- **Ob das Modell antworten darf, sagt `_ready()`:** Muse nur, wenn es genau die Anweisungen und Werkzeuge gelesen hat, die gerade gelten. Ändern sie sich
  mitten im Gespräch, liest es sie in der nächsten Pause neu, und `_catch_up()` lässt eine Antwort so lange warten. Das Mikrofon bleibt dabei an. Es kostet
  bis zu einer Minute, also selten halten.
- **Ein Ausfall von Muse beendet nie das Gespräch:** `_give_up()` nimmt Gemma bis zum nächsten Moduswechsel, nach einem einfachen Absturz lädt
  `_on_crash()` dasselbe Modell neu. Eine abgebrochene Antwort nie von selbst wiederholen, vielleicht lief schon ein Werkzeug.
- **Wer gerade antwortet, sagt das Programm, nicht das Modell** (`model_state()`). Fragt der Nutzer danach (`turns.asks_for_model`), hängt `_name_model()`
  es als Bemerkung an den Satz, sonst wiederholt das Modell, was vor dem Wechsel stimmte.
- **Muse bekommt weniger zu lesen als Gemma** (`_take_along()`, `_past()`): vom Gespräch vor dem Wechsel nur rund 3.000 Token und keine Bilder. Es liest
  sechsmal so langsam. `_room()` und `_filled()` rechnen mit Platz und Zählweise des geladenen Modells.
- **Was Muse von Anweisungen und Werkzeugen eingelesen hat, liegt auf der Platte** (`Llama.begin()`, `runtime/muse-anfang`) und ist nach dem nächsten Laden
  sofort zurück. Es gilt nur, wenn alles gleich ist, was den Anfang bestimmt, das steckt im Dateinamen (`_Shelf`). Der Anfang nennt das heutige Datum und
  die Themen des Notizbuchs, deshalb hält er höchstens bis Mitternacht. Vom Gespräch darf dort nie etwas landen, sonst müsste „Verlauf löschen“ es mit
  löschen.
- **Wie viel Muse nachdenkt, steht nur in `llama._how_muse_thinks()`**, mit den Messwerten dazu. Beim Schreiben nebenher denkt es selbst kurz nach, im
  Gespräch bekommt es einen fertigen Gedanken: `prompts.THOUGHT` für den Modus Agent, `TALK_THOUGHT` sonst. Der und die gesperrten Token (`muse_blank.json`) gehören zusammen: Ganz
  ohne trifft es nur 7 von 20 Aufrufen. Gesperrte Token gelten auch in den Angaben für Werkzeuge. Wer am Gedanken etwas ändert, misst nach,
  denn schon ein Satz entscheidet, ob Entwürfe vollständig sind ([Messungen](docs/messungen.md#warum-ein-fertiger-gedanke)).
- `muse.jinja` ist wie `gemma.jinja` eine geänderte Vorlage, das Original kennt den fertigen Gedanken nicht.

### Werkzeuge

Eingebaute Werkzeuge gibt es in jedem Modus: Notizbuch und Dateien (`secretary.py`), Erinnerungen und Wecker (`bell.py`). Feeds (`feeds.py`),
der eigene Browser (`browser.py`) und die Werkzeuge der MCP-Server (`mcp_hub.py`) kommen nur im Modus Agent dazu, der im Code weiter `"mcp"` heißt,
und laufen über `ToolDesk` (`tools.py`), das Zustimmung einholt und lange Aufrufe in den Hintergrund legt.
Das Modell ist klein. Deshalb prüft `dialog.py` seine Aufrufe und Behauptungen nach (`_wished`, `_alarmed`, `_made_up`, `_only_promised`), und
Uhrzeiten berechnet und bestätigt das Programm, nicht das Modell.

Ergebnisse von nebenher kommen in `_news` und werden in der nächsten Pause angesagt.

**Ein Auftrag im Modus Agent** ist ein `Order` (`tools.py`): höchstens `MAX_STEPS` Schritte, und er wandert mit durch ein „Ja“ (`Pending.order`) und durch ein spätes Ergebnis (`_on_late`).

- **Vor jedem Schritt steht eine Ansage.** Sagt das Modell selbst nichts, spricht das Programm (`_fill`, `Reply.aside`), möglichst schon beim Beginn des Aufrufs, denn bei Muse dauern die
  Angaben Sekunden. Was das Programm sagt, kommt nicht ins Gedächtnis. `_bridge()` überbrückt lange Stille.
- **„Stopp“ und jeder neue Satz beenden ihn** (`_end_orders`, `_era`). Zuspruch wie „mhm“ oder „mach weiter“ nicht (`turns.cheers`).
- **Hat er fremden Text gelesen (`Order.outside`), fragt jedes ändernde Werkzeug nach,** auch wenn es auf „Frei“ steht. Erst der nächste eigene Satz des Nutzers hebt das auf.
- **Ins Netz führen nur zwei Wege, und beide prüfen mit `web.checked()` jede Adresse und jede Umleitung:** `web.fetch()` für Feeds und Artikel und die Pforte (`gate.py`) für den eigenen Browser. Verbunden wird nur mit der
  geprüften Adresse. Das Chrome für Artikel (`chrome.py`) hat keinen eigenen Weg hinaus: Jede Anfrage der Seite beantwortet Nova mit `web.fetch()`.
  Nie daneben etwas abrufen, sonst erreicht eine fremde Seite Novas eigene Oberfläche oder das Heimnetz.
- **Das Modell bekommt nie eine Adresse zu sehen** und nennt auch keine, nur Nummern und Titel. Der Link steht allein in der Karte (`ToolResult.shown`).
  Beim Browser nennt es den Rechner, den es öffnen will, und liest ihn wieder.
- Welche Feeds es gibt, steht nur in Ergebnissen, nicht im Systemtext oder in der Werkzeugliste, sonst läse Muse bei jedem neuen Feed alles noch einmal.

**Der eigene Browser** ist wie die Feeds ein eingebauter Dienst (`McpHub.built_in`): Er entscheidet mit `policy()` selbst, was ein Ja braucht, und niemand kann das umstellen. Darunter bedient das Paket `chrome-devtools-mcp` ein
unsichtbares Chrome mit leerem Profil (`Session`), das nur durch die Pforte hinauskommt.

- **Nummern gelten nur für die Seite, die das Modell wirklich gelesen hat** (`seen()`, `catch_up()`), ein Ja nur für die Seite, nach der gefragt wurde (`mark()`). Sonst träfe ein Klick etwas anderes.
- **Fremder Text zählt auch im nächsten Auftrag noch,** solange er im Verlauf steht (`Entry.strange`, `Order.foreign`): An eine Adresse hängt Nova dann nur Worte des Nutzers, sonst fragt sie.
- **Was ein Klick auslöst, verraten nur seine Worte** (`_commits`). Im Zweifel fragt sie. Wer die Wortlisten kürzt, nimmt dem Nutzer eine Nachfrage.
- **`compact()` entscheidet, ob das Modell zurechtkommt:** Es liest den ersten Teil und rät danach lieber eine Nummer, als weiterzublättern. Deshalb stehen Fenster und Suchfelder oben und das Menü am Ende.
- Startoptionen von Chrome und Paket nur mit Blick in die [Messungen](docs/messungen.md#der-eigene-browser) ändern. Jede schließt einen Weg an der Pforte vorbei oder hält Daten zurück.

### Schriftführer und Erinnerungen

- `Secretary` arbeitet Aufträge nacheinander auf `_DESK` ab, mit dem Modell, das gerade geladen ist. Wird es gewechselt, beginnt der Text beim anderen von
  vorn (`_write_beside()`). Bei 88 Grad (`heat.py`) und in Endlosschleifen bremst `Llama.write` selbst.
- `Notebook` speichert je Thema einen Ordner mit lesbarem Markdown, das der Nutzer auch von Hand ändert. `papers.py` macht aus Markdown Word, PDF, Excel
  und CSV.
- `reminders.py` rechnet nur mit Zeiten, `bell.py` klingelt, `chimes.py` berechnet alle Töne selbst, `desktop.py` spricht mit Windows. Beim Klingeln
  rechnet kein Sprachmodell. Eine Erinnerung meldet sich **einmal**, ein Wecker in Runden.
- **Handys mit der App klingeln selbst**, auch ohne den Laptop. `Bell.plan()` schickt ihnen immer den ganzen Stand, `armed` sagt, was dort gestellt ist und was schon zu hören war.
  Beim Start und nach dem Ruhezustand fragt der PC erst sie (`_ask_phones()`) und holt nur nach, was an keinem zu hören war. `bell.py` und `Plan.kt` rechnen dasselbe: Runden,
  „Später“, Ruhezeit und wann ein Termin überholt ist. Wer eine Seite ändert, ändert die andere mit.

### Oberfläche und Zugriff

- `web/` ist reines HTML, CSS und JavaScript ohne Framework und ohne Inhalte aus dem Internet (die Content-Security-Policy erlaubt nur `self`, auch
  keine Inline-Skripte oder -Stile). Text immer als Text einsetzen, nie als HTML (`dom.js`).
- **Alle Geräte zeigen dasselbe Gespräch, genau eines hat Mikrofon und Stimme** (`clients.py`). Ein Browser ist eine Verbindung (`full`), die App sind zwei: ihr Kern
  (`core`, Ton und Wecker) und ihre Seite (`view`). Wer welche Nachricht bekommt, steht in `Clients._receivers()`, von wem Ton und Bilder gelten, in `heeds()`.
- Reißt die Verbindung ab, wartet das Gespräch: auf einen Browser 30 s, auf die App bis zu einem Tag. Danach ist sie höchstens stumm, nie von selbst offen.
- In der Seite heißt `running()` „Es gibt ein Gespräch“ und `here()` „Sein Ton läuft durch diese Seite“. Ob das Mikrofon stumm ist, entscheidet dort allein `silent()` in
  `main.js`, in der App `Talk` in `android/core`.
- **PC Vision nimmt Nova selbst auf**, nicht der Browser: `screen.py` hält die Freigabe, `capture.py` spricht mit Windows. Die Kamera ist immer die des Geräts mit dem Ton.
- Alle Nachrichten gehen durch `Dialog._send`. Daraus entsteht auch die Mitschrift (`transcript.py`). Beispiele für jede liegen in `../schnittstelle/beispiele/`: Die Tests des Agenten
  schreiben sie nach, die der App lesen sie. Eine geänderte Nachricht fällt so auf beiden Seiten auf.
- `server.py` baut **zwei Anwendungen**: für den PC (`Guard`, nur 127.0.0.1:8420) und für gekoppelte Handys (`PhoneGuard`, HTTPS auf 8443). Was
  Programme starten oder den PC steuern kann, gehört nur in die erste. MCP-Server lassen sich dort nur in der App einrichten, nach Fingerabdruck oder PIN
  (`Phones.unlock`). Am Handy blendet `data-remote` die passenden Teile aus, in der App zusätzlich `data-app`.

## Beim Ändern

- **Neue Einstellung:** Feld mit Vorgabe in `settings.py`, Element mit demselben `name` in `web/index.html`, Auswahllisten mit Zahlen zusätzlich in
  `web/js/settings.js`. Ist ein gespeicherter Wert ungültig, fallen **alle** Einstellungen auf die Vorgabe zurück, auch Name und Anweisungen des
  Nutzers. Erlaubte Werte deshalb nie einschränken, sondern ein neues Feld anlegen. Unbekannte alte Felder werden ignoriert.
- **Neue Nachricht:** `Dialog.handle`, die Gegenseite in `web/js/` und, wenn der Kern der App sie braucht, in `Protocol.kt`, dazu `../schnittstelle/README.md`
  und `../schnittstelle/beispiele/`.
- **Sichtbare Änderung:** Version in `agent/__init__.py` und Anleitung in `README.md`.
- **Neue Töne oder Änderung an `web/js/worklets.js`:** Die App rechnet beides nach. Was dann zu tun ist, steht in `../android/CLAUDE.md` (`tools/toene.py`, `tools/worklets.mjs`).
- **Neuer Ordner oder neue Datei mit Daten:** nur über `paths.py` in den Datenordner, nie neben den Code.
- **Tests:** `tests/test_dialog.py` spielt Gespräche mit `FakeModel` und `FakeServer` durch, `tests/fake_llama.py` ersetzt llama-server samt dem, was er
  auf die Platte legt. `tests/test_page.py` prüft die Seite in Chrome mit echtem Server und falschem Modell. Tests dürfen nie in den Datenordner schreiben.
