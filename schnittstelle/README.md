# Schnittstelle zwischen Oberfläche und Agent

Der Agent läuft auf `http://127.0.0.1:8420`. Ein Aufruf von `/` liefert die Seite und setzt das Cookie `agent_session`. Ohne dieses Cookie
und ohne passende `Origin` lehnen `/ws` und `/api/…` jede Anfrage ab.

Ist der Zugang für Smartphones eingeschaltet, gibt es dieselbe Seite auch unter `https://<Adresse des PCs>:8443`. Dort gelten nur `/ws`,
`/api/pair`, `/api/pictures/{number}`, `/api/screen`, `/api/notebook/{id}`, `/api/files/{id}`, `/api/reminders`, `/api/feeds`, `/api/unlock` und für eine
freigeschaltete App `/api/mcp…`. Ohne das Cookie `agent_device` eines gekoppelten Geräts liefert `/` die Seite zum Koppeln (mit dem Kopf `X-Pairing: 1`).

## Mehrere Geräte im selben Gespräch

Seite am PC, Nova-App und Handy-Browser sind gleichberechtigte Fenster in dasselbe Gespräch. **Genau ein Gerät hat den Ton**, also Mikrofon und Stimme, und das nur,
solange ein Gespräch läuft oder lädt. Kommt oder geht eine Verbindung, läuft das Gespräch weiter.

`/ws?page=<Kennung>&role=<full|view|core>&api=2`

| Rolle | Wer | Wofür |
|---|---|---|
| `full` | Browser, Vorgabe ohne `role` | Ansicht und Ton in einem |
| `view` | Seite in der App | nur Ansicht. Eine App bekommt nie eine andere Rolle als `view` oder `core` |
| `core` | Dienst der App | Ton, Erinnerungen und Wecker. Alle anderen lehnt der Agent ab |

Je Gerät und Rolle gibt es eine Verbindung. Eine neue löst die alte ab, diese bekommt `{"type":"replaced"}` und wird getrennt. `page` ist eine selbst gewählte Kennung. Verbindet sich
eine Seite von allein neu, hängt sie `&again` an: Ist inzwischen eine andere Seite desselben Geräts verbunden, bekommt sie selbst `replaced`.

| Empfänger | Nachrichten |
|---|---|
| nur die Verbindung mit dem Ton | `sound`, `mute`, `duck`, `flush`, Ton der Antwort, Melodien im Gespräch |
| nur die Ansicht des Geräts mit dem Ton | `camera` |
| Ansichten ohne eigenen Ton | `progress`, `level` |
| nur das Gerät, das gefragt hat | Hörproben, „Vorlesen“ |
| nur der PC | `phones` |
| der Dienst jeder App, auch ohne den Ton, sobald er einmal `armed` geschickt hat | `plan` |
| alle Seiten, nicht der Dienst einer App | `feeds`, `mcp`, `model`, `note_progress`, `notebook`, `reminders`, `settings`, `stats`, `tokens`: Dort läse sie niemand, sie hielten nur das Handy wach |
| alle | alles andere |

Ton, `mic` und `played` gelten nur von der Verbindung mit dem Ton, `flushed` auch noch von der, die ihn gerade abgegeben hat, Bilder und `view` nur von einer Ansicht dieses Geräts,
`armed` nur vom Dienst einer App. Von allen anderen werden sie übergangen. Den Bildschirm nimmt der Agent selbst auf, die Freigabe hängt deshalb an keinem Gerät.

- **Der Ton wechselt das Gerät**, wenn ein anderes `start` schickt. Der letzte Klick gilt. Hört der Nutzer die Antwort schon, bricht sie ab. War erst zu hören,
  was vor einem Werkzeug kam, etwa „Ich sehe kurz nach“, oder noch gar nichts, kommt sie am neuen Gerät von vorn heraus. Wie weit es kam, sagt das alte Gerät mit `flushed`. Darauf
  wartet der Agent höchstens 0,4 s.
- **Reißt die Verbindung mit dem Ton ab**, wartet das Gespräch auf dieses Gerät und endet dann: auf einen Browser 30 s, auf die App einen Tag. War sie länger als 30 s fort, meldet sie
  sich stumm zurück. Ein anderes bekommt den Ton nie von selbst. Kommt vom Dienst der App 4 s lang nichts
  (`alive` zählt auch), gilt er als abgerissen. So lange ist das Gerät in `devices` nicht `online`, auch wenn seine Ansicht noch verbunden ist. Für die Antwort gilt dasselbe wie
  beim Wechsel. Ist sie fertig, wartet sie 10 s, danach steht sie nur im Verlauf.
- **Hat ein Handy den Ton** und sagt bei offenem Mikrofon lange niemand etwas, endet das Gespräch nach `idle_minutes` mit drei leisen Tönen. Kam kein Wort, seit das Mikrofon aufging,
  spielt der Agent stattdessen zwei und schickt `mute`. Stumm oder ohne Verbindung endet es erst nach einem Tag. Bricht er selbst ab, weil ein Modell ausfällt, spielt er auch drei.
- **Stauen sich** bei einer Verbindung mehr als 2.000 Nachrichten, wird sie getrennt. Der Zugang für Smartphones nimmt außerdem je Adresse höchstens 20 Verbindungen an und trennt, wer
  10 s nach dem Verbinden noch nichts geschickt hat.

Zu den Nachrichten mit mehreren Geräten liegt je ein Beispiel in `beispiele/`. Danach richten sich die Tests des Agenten und der App. Unbekannte Felder und Nachrichten werden
überall ignoriert.

## WebSocket `/ws`

Textnachrichten sind JSON mit dem Feld `type`. Binärnachrichten beginnen mit einem Kopf von 8 Byte (little endian):

| Byte | Inhalt |
|---|---|
| 0 | Art |
| 1 | Spur (nur vom Agenten: 0 = Antwort, 1 = Zuhörlaut oder Hörprobe) |
| 2 bis 3 | 0 |
| 4 bis 7 | Nummer, `uint32` |

### Binär vom Browser zum Agenten

| Art | Nummer | Inhalt |
|---|---|---|
| 1 | wird nicht ausgewertet | Mikrofon, PCM16 mono mit 16.000 Hz, am besten 512 Werte (32 ms) je Nachricht |
| 2 | Bildnummer, aufsteigend ab einer zufälligen Zahl | Bild der Kamera als JPEG, zählt nur im Modus `vision` |

### Binär vom Agenten zum Browser

| Art | Nummer | Inhalt |
|---|---|---|
| 1 | Antwortnummer `id` | Ton, PCM16 mono mit 48.000 Hz. Alle Stücke einer Antwort werden lückenlos hintereinander gespielt. |

### Vom Browser zum Agenten

| Nachricht | Bedeutung |
|---|---|
| `{"type":"start"}` | Gespräch beginnen, dieses Gerät bekommt den Ton. Lädt bei Bedarf die Modelle. Läuft das Gespräch schon woanders, kommt der Ton hierher. Von einer Ansicht der App gilt es für das ganze Gerät. |
| `{"type":"stop"}` | Gespräch beenden. Was gerade geladen wird, lädt nebenher zu Ende. |
| `{"type":"mode","mode":"voice"}` | Modus wechseln: `voice`, `vision`, `screen` (PC Vision) oder `mcp` (heißt in der Oberfläche „Agent“), jederzeit möglich. Hat der neue Modus ein anderes Sprachmodell, wird umgeladen. Der letzte Klick gilt. |
| `{"type":"mic","on":true,"fresh":true}` | Mikrofon ist offen. `on: false` heißt stumm. `fresh` heißt, dass Mikrofon oder Lautsprecher neu sind und sich der Echo-Filter erst einregeln muss. Antwort auf `sound` und auf `mute`. `still: true` heißt, dass das Gerät auch nichts abspielen darf, etwa weil am Handy das Telefon klingelt: Bis zum nächsten `mic` ohne `still` ist es dann wie bei einem Abriss, nur bleibt die Verbindung bestehen. |
| `{"type":"mute","on":true}` | Von jedem Gerät: Das Gerät mit dem Ton soll sich stumm schalten oder wieder zuhören. Ist es gerade nicht verbunden, erfährt es `on: true`, sobald es wieder da ist, auch wenn es dann noch schweigen muss. Auf `on: false` kommt dann nur ein Hinweis, denn ein Mikrofon soll nicht Stunden nach dem Klick aufgehen. |
| `{"type":"view","on":false}` | Von der Kamera kommen keine Bilder mehr, das letzte gilt nicht mehr |
| `{"type":"share","source":"window:1234"}` | Von jedem Gerät: Dieses Fenster oder diesen Monitor sehen, mit einer Kennung aus `GET /api/screen`. `null` beendet die Freigabe. Gilt nur im Modus `screen`, bis der Modus wechselt oder das Gespräch endet. Ohne Gespräch gilt eine Auswahl 5 Minuten. |
| `{"type":"text","text":"…"}` | Eingabe über die Tastatur, zählt als fertiger Satz. Beginnt bei Bedarf auch das Gespräch, dann ohne Begrüßung. Wird gerade geladen, kommt die Antwort danach. |
| `{"type":"interrupt"}` | Antwort sofort abbrechen |
| `{"type":"played","id":7,"samples":48000,"level":0.08}` | So viele Abtastwerte der Antwort 7 wurden bisher abgespielt, und so laut war es zuletzt. Etwa alle 50 ms und sofort, wenn alles Vorhandene gespielt ist. |
| `{"type":"flushed","id":7,"samples":51234}` | Antwort auf `flush` mit dem genauen Stand |
| `{"type":"confirm","id":"c3","ok":true}` | Freigabe eines Werkzeugs |
| `{"type":"answer","id":"f1","values":{…}}` | Ausgefülltes Formular eines MCP-Servers, `values: null` lehnt ab |
| `{"type":"cancel_tool","id":"t4"}` | Laufenden Werkzeugaufruf abbrechen |
| `{"type":"settings","values":{…}}` | Einstellungen ändern, nur die geänderten Felder. Alle Felder stehen in `agent/settings.py`, darunter `voice_model`, `vision_model`, `screen_model` und `mcp_model`: welches Sprachmodell in diesem Modus antwortet, `gemma` oder `muse`. Vorgabe ist `muse` nur für `mcp`. `sounds` ist `off` oder `soft`: ob Nova ab und zu lacht oder seufzt. `browser` ist `true` oder `false`: ob sie im Modus Agent ihren eigenen Browser benutzt. |
| `{"type":"preview","voice":"kartoffel:f01"}` | Hörprobe |
| `{"type":"notes_end"}` | Nicht mehr mitschreiben |
| `{"type":"bell","id":"a1b2c3d4@2026-12-31T07:00","action":"done"}` | Reaktion auf eine Meldung: `done` (erledigt, beim Wecker „Ich bin wach“), `later`, `read` (vorlesen) oder `talk` (Wecker aus, Satz sprechen, am PC auch die Seite öffnen). Bei `later` sagt `later` wie lange: Minuten als Text mit höchstens vier Ziffern oder `abend`. Kommt sie erst später an, nennt `at` in ganzen Unix-Sekunden, wann der Nutzer reagiert hat: „Später“ rechnet ab dann, und `talk` zählt nach einer Minute wie `done`. `done` gilt auch noch nach „Später“. Geht die Uhr des Handys vor, gilt eine Reaktion auch bis zu 5 Minuten vor der Zeit. Eine unbekannte Kennung oder eine andere Angabe hat keine Folgen. |
| `{"type":"armed","rev":12,"epoch":"5f3a9c1e","problems":[],"heard":{"c41d09b2@2026-12-30T15:00":1798639200}}` | Vom Dienst der App: Den `plan` mit diesem `rev` und `epoch` hat das Handy gestellt. `problems` nennt in deutschen Sätzen, was dem Klingeln dort im Weg steht. `heard` nennt, was aus diesem Handy selbst zu hören war und dort noch offen ist, jeweils mit dem `at` aus dem `plan`, sonst `{}`. Zum ersten Mal gleich nach `hello`, noch mit dem Stand von vorher, dann nach jedem `plan`, wenn sich `problems` ändert und wenn in `heard` etwas dazukommt. |
| `{"type":"audition","kind":"signal"}` | Hörprobe der eingestellten Melodie für Erinnerungen (`signal`) oder zum Wecken (`melody`) |
| `{"type":"forget"}` | Verlauf löschen. Das Notizbuch bleibt. |
| `{"type":"alive"}` | Vom Dienst der App, wenn er im Gespräch 1 s lang nichts anderes geschickt hat. Auch die Seite in der App fragt so nach, wenn länger nichts kam. Der Agent antwortet mit `alive`. |

### Vom Agenten zum Browser

| Nachricht | Bedeutung |
|---|---|
| `hello` | Direkt nach dem Verbinden der ganze Stand: `version`, `stale` (das Programm auf der Platte ist neuer als das laufende), `api` (Fassung dieser Schnittstelle, zurzeit 2), `you` (`device` und `role` dieser Verbindung), `phase`, `detail`, `mode`, `devices` (wie die Nachricht `devices`), `muted`, `release` (die Version von Nova zum Anzeigen, etwa `1.0.0`; `version` ist dagegen eine Kennung des Programms, nach der sich die Seite neu lädt), `sight` (`source` und `state` wie in der Nachricht `sight`), `settings`, `voices` (Liste aus `id` und `name`), `turns` (höchstens die letzten 400 Einträge, die laufende Antwort so weit wie geschrieben), `forgotten`, `open` (Nummer der laufenden Antwort oder `null`), `partial` (`turn` und `text`, soweit gerade mitgelesen wird, oder `null`), `pending` (offene Nachrichten `confirm` und `form`), `mcp`, `feeds`, `notebook`, `reminders`, `model` (wie die Nachricht `model`), `browser` (was Novas eigenem Browser auf diesem PC fehlt, als Satz für die Einstellungen, sonst leer), `phones` (außer am PC `null`). Läuft gerade eine Antwort, folgen ihre bisherigen `agent_audio` ohne den Ton. Der Dienst der App (`core`) bekommt nur `version`, `stale`, `api`, `you`, `phase`, `detail`, `mode`, `devices`, `muted`, `open` und in `turns` allein die laufende Antwort: Er gibt erst danach ein Lebenszeichen, und bei schwachem Empfang wäre der ganze Verlauf nicht vor Ablauf der 4 s da. |
| `devices` | Wer da ist, bei jeder Änderung: `holder` (Kennung des Geräts mit dem Ton oder `null`), `list` (`id`, `name`, `kind`: `pc`, `app` oder `browser`, `online`, `armed`: Die App ist verbunden, hat auf dieser Verbindung schon einen Plan bestätigt und zuletzt keine `problems` genannt). Der PC heißt `pc`. |
| `sound` | `on`: Dieses Gerät hat jetzt den Ton oder gibt ihn ab. Bei `true` Mikrofon und Lautsprecher öffnen und mit `mic` antworten. |
| `mute` | `on`: Ein anderes Gerät bittet darum, stumm zu schalten oder wieder zuzuhören. Mit `mic` antworten. |
| `muted` | `on`: So steht das Mikrofon wirklich. Ohne Gespräch immer `false`. |
| `progress` | `id`, `samples`, `level`: wie `played`, für Ansichten ohne eigenen Ton, höchstens zehnmal je Sekunde |
| `level` | `you`: wie laut es am Mikrofon ist, für Ansichten ohne eigenen Ton, höchstens zehnmal je Sekunde |
| `alive` | Antwort auf `alive` |
| `phase` | `phase`: `off`, `loading`, `listening`, `hearing`, `thinking`, `speaking`, `error`. Dazu `detail` als deutscher Satz, bei `off` der Grund, falls das Gespräch nicht auf Wunsch des Nutzers endete. Bei `loading` schickt die Seite weder Ton noch Bilder, und der Agent antwortet nicht, beim Start wie beim Umladen mitten im Gespräch. |
| `mode` | Neuer Modus. `by` ist die Kennung des Geräts, an dem ihn jemand gewählt hat. Bei PC Vision fragt nur dessen Seite, was Nova sehen soll |
| `model` | Welches Sprachmodell geladen ist oder gerade lädt, bei jeder Änderung: `name` (`gemma` oder `muse`), `wanted` (für den Modus eingestellt), `state` (`off`, `loading`, `reading`, `ready`), `read` (was Muse beim Einlesen schon gelesen hat, in Prozent, sonst 0) und `reason`. Sind `name` und `wanted` verschieden, ist das eingestellte ausgefallen, und `reason` nennt den Grund als deutschen Satz. `reading` gibt es auch mitten im Gespräch, dann bleibt das Mikrofon an. |
| `user_partial` | `turn`, `text`: vorläufig erkannter Text. Auch, was beim Laden getippt wurde: `user_final` folgt, sobald das Modell bereit ist. |
| `user_final` | `turn`, `text`, `frame` (Nummer des benutzten Bilds oder `null`, zu holen unter `/api/pictures/{number}`), `typed`. Kommt derselbe `turn` noch einmal, wurde der Satz fortgesetzt und ersetzt den alten Text. |
| `user_drop` | `turn`: doch keine Sprache, Zeile entfernen. Die Runde kann unbekannt sein, wenn noch kein Text da war. |
| `agent_begin` | `turn`, `id`: Antwort beginnt |
| `agent_text` | `id`, `text`: nächstes Stück Text, wird angehängt |
| `agent_audio` | `id`, `from`, `to` (Zeichen im Text), `start`, `samples`: Welcher Ton zu welchem Text gehört. Sind `from` und `to` gleich, ist es eine Pause oder ein Laut ohne Text, etwa ein Lachen. Eine Antwort kann auch nur aus so einem Laut bestehen, dann kommt kein `agent_text` und ein `agent_end` mit leerem `text`. |
| `agent_end` | `id`, `text`: endgültiger Text, `cut`: `true`, wenn abgebrochen wurde. Dann enthält `text` nur das Gehörte. Leerer Text: Zeile entfernen. |
| `backchannel` | `text`: Einwurf des Nutzers wie „mhm“ oder ein Lachen, der nicht als Unterbrechung oder eigener Satz zählt |
| `duck` | `on`: Wiedergabe leiser oder wieder normal |
| `flush` | `id`: Wiedergabe dieser Antwort sofort stoppen, alles Übrige verwerfen und mit `flushed` antworten. Danach kann dieselbe Antwort noch einmal ganz von vorn kommen, mit denselben `agent_audio` |
| `camera` | `on`, `width`: Bilder der Kamera schicken, höchstens etwa zwei pro Sekunde und höchstens so breit, oder damit aufhören |
| `sight` | Was Nova im Modus `screen` sieht, bei jeder Änderung: `source` (`id`, `kind`, `title`, `program`) oder `null`, wenn nichts freigegeben ist, und `state`: `live`, `minimized` (Fenster minimiert), `locked` (PC gesperrt) oder `lost` (nicht mehr da, die Freigabe ist zu Ende). Nur bei `live` gibt es Bilder. |
| `tool` | `id`, `server`, `title`, `args`, `state`: `running`, `background`, `done`, `error`, `cancelled`. Dazu `text` mit dem Fortschritt oder dem Ergebnis. |
| `note` | `id`, `action` (`note`, `review`, `change`, `file`), `state` (`running`, `done`, `error`), `text`, `topic` (`id` und `title`, oder `null` bei mehreren Themen), `file` (`id`, `title`, `updated`, `formats` mit `format`, `label` und `name`, das gewünschte zuerst) oder `null`: Zeile zum Notizbuch. Dieselbe `id` ersetzt die Zeile. |
| `note_progress` | `id`, `characters`: So viel ist von der Datei schon geschrieben |
| `notebook` | `active` (Kennung des Themas, zu dem er gerade mitschreibt, oder `null`), `topics` (`id`, `title`, `updated`, `points`, `files`) |
| `bell` | Karte zu einer Meldung: `id`, `art` (`erinnerung`, `wecker`), `text`, `when` (wofür sie gestellt war), `state` (`kommt`, `klingelt`, `offen`, `verpasst`, `später`, `erledigt`), `again` (wann sie wiederkommt), `late` (nachgeholt) |
| `reminders` | `open` (Meldungen wie bei `bell`), `planned` (`id`, `art`, `text`, `when`, `repeat`, `often`) |
| `plan` | Was jede App selbst stellen soll, immer der ganze Stand. Kommt gleich nach dem ersten `armed` einer Verbindung, nie davor, und dann nach jeder Änderung: `calls`, `signal`, `melody`, `ring_minutes`, dazu `rev` und `epoch`, die nur für `armed` da sind. `calls` nennt höchstens 200 Termine und 60 Tage voraus: erst was sich schon gemeldet hat und noch offen ist, dann Überfälliges, dann die Zukunft samt Wiederholungen. Wird der Platz knapp, gehen Wecker vor, und von allem mit `rung` stehen nie mehr als die letzten 25 da. Jeder hat `id` (`<Erinnerung>@<JJJJ-MM-TTThh:mm>`), `art`, `text` (leer bei einem Wecker ohne Anlass), `at` (ganze Unix-Sekunden, zu denen er sich melden soll, „Später“ und Ruhezeit eingerechnet) und `rung` (`true`: Der PC hat ihn schon gemeldet. `false` oder keine Angabe: Er kommt erst noch). Hat er sich gemeldet, ändert sich `at` nur noch durch „Später“ und beim Nachholen. **Fehlt eine Kennung, ist sie erledigt oder gelöscht.** |
| `tokens` | Arbeit des Sprachmodells, höchstens etwa viermal je Sekunde: `lane` (`talk` oder `aside` für Schreibarbeit nebenher), `model` (`Gemma` oder `Muse`, welches Modell arbeitet), `state` (`reading`, `writing`, `done`), `input` (Eingabe im Ganzen), `fresh` (davon neu), `read` (davon schon gelesen), `output`, `rate` (Token je Sekunde, 0: noch unbekannt), `work` (woran er nebenher schreibt) |
| `confirm` | `id`, `server`, `title`, `args`, `destructive`: Freigabe nötig |
| `confirm_end` | `id`, `ok` |
| `form` | `id`, `server`, `message`, `fields`, `url`: Ein MCP-Server braucht Angaben oder schickt dich auf eine Webseite. Ohne Felder und Adresse ist es eine einfache Freigabe. |
| `form_end` | `id` |
| `mcp` | `servers`: Zustand aller Server |
| `feeds` | `feeds`: alle eingetragenen Feeds, je `id`, `title` und `url` |
| `phones` | Zugang für Smartphones, nur am PC: `on`, `open`, `url`, `detail`, `firewall` (`open`, `blocked`, `missing`, `unknown`), `pairing` (gerade gilt ein Code), `devices` (`id`, `name`, `since`, `kind`: `app` oder `browser`, `seen`: zuletzt verbunden oder `null`, `online` und `armed` wie bei `devices`) |
| `quit` | Das Programm wird beendet |
| `settings` | `values`: vollständige Einstellungen |
| `forgotten` | `turn`: Ab dieser Runde erinnert sich der Agent, Älteres ist vergessen |
| `cleared` | Der Verlauf wurde gelöscht |
| `stats` | Messwerte der letzten Antwort in Millisekunden: `reply_ms`, `stt_ms`, `first_ms`, `voice_ms`. Dazu `memory`, der Füllstand des Gedächtnisses in Prozent. |
| `notice` | `level` (`info`, `warn`, `error`), `text` |

`turns` ist die Mitschrift als flache Liste. Jeder Eintrag hat `kind`: `user`, `agent`, `tool`, `note`, `bell` oder `backchannel`, dazu `time` (Unix-Zeit), und sonst dieselben Felder wie
die passenden Nachrichten oben.

Felder eines Formulars: `name`, `label`, `description`, `kind` (`text`, `number`, `integer`, `boolean`, `choice`), `format` (`date`, `date-time`,
`email`, `uri` oder leer), `options` (Liste aus `value` und `label`), `multiple`, `required`, `default`.

## Ablauf einer Antwort

```
Browser                                Agent
  Ton ──────────────────────────────►
        ◄── user_partial ───────────── während du sprichst
        ◄── user_final ─────────────── Satz ist zu Ende
        ◄── agent_begin, agent_text ──
        ◄── agent_audio + Ton ────────
  played ───────────────────────────►
        ◄── agent_end ──────────────── sobald alles gespielt ist
```

Wird der Agent unterbrochen, kommen `duck`, dann `flush`, darauf antwortet der Browser mit `flushed`, danach folgt `agent_end` mit `cut: true`.

## Programm und Smartphones

Nur am PC, außer `/api/pair` und `/api/unlock`:

| Aufruf | Bedeutung |
|---|---|
| `POST /api/quit` | Programm beenden. Die Antwort nennt in `process` die Prozessnummer, auf deren Ende `stop.cmd` wartet. Antwortet der Agent nicht, beendet `stop.cmd` ihn selbst. |
| `GET /api/phones` | Stand des Zugangs, wie in der Nachricht `phones` |
| `POST /api/phones` `{"on": true}` | Zugang ein- oder ausschalten |
| `POST /api/phones/code` | Neuer Code: `code`, `link`, `check` (Prüfzeichen, die ersten 12 Zeichen des Fingerabdrucks), `qr` (`link` als Bild, Daten-URL), `seconds` |
| `DELETE /api/phones/{id}` | Gerät entfernen |
| `POST /api/pair` `{"code": "123456", "name": "…"}` | Vom Browser am Smartphone: koppeln, setzt das Cookie. Kommt ein noch gültiges Cookie mit, ersetzt der neue Eintrag den alten |
| `POST /api/pair` `{"code": "123456", "name": "…", "kind": "app", "install": "…"}` | Von der App: koppeln, ohne Cookie. Die Antwort enthält `id`, `token` (kommt später ins Cookie `agent_device`), `unlock` (zweiter Schlüssel, für die MCP-Server) und `computer` (Rechnername). Gleiches `install` ersetzt den alten Eintrag, `id` bleibt |
| `POST /api/unlock` `{"secret": "…"}` | Nur vom Smartphone: Mit dem zweiten Schlüssel darf dieses Gerät zehn Minuten lang MCP-Server einrichten, Antwort `{"ok": true, "seconds": 600}`. Ein falscher ergibt `403`, fünf hintereinander zehn Minuten lang `429`, auch mit dem richtigen. Die Zeit läuft ab dem Freischalten, ein Neustart des Agenten beendet sie |

`link` ist `https://<Adresse>:8443/#v=2&c=<Code>&k=<Fingerabdruck>&n=<Rechnername>`. Der Fingerabdruck ist SHA-256 über den öffentlichen Schlüssel des PCs (SPKI, DER) als base64url ohne `=`,
43 Zeichen. Dieser Schlüssel (`config/handy-schluessel.pem`) steckt in den Zertifikaten aller Adressen und wird nie erneuert. Daran erkennt die App ihren PC.

### Seite und App

In der Android-App gibt es auf der Seite `window.NovaApp`, angelegt, bevor die Seite lädt. Beide schicken sich JSON mit dem Feld `type`. Gegenstücke sind `web/js/app.js` und
`Bridge.kt`. Mit dem Dienst der App redet die Seite darüber nicht, der hat seine eigene Verbindung zum Agenten.

| Richtung | Nachricht | Bedeutung |
|---|---|---|
| Seite an App | `ready` | Die Seite ist bereit |
| App an Seite | `app` | Antwort auf `ready`: `api` und `version` der App. Passt `api` nicht zur Seite, sagt die Seite, was zu erneuern ist |
| Seite an App | `back` | `open`: Ein Dialog oder das Menü ist offen, die Zurück-Geste gehört der Seite |
| App an Seite | `back` | Zurück-Geste: schließen, was zuoberst offen ist |
| App an Seite | `hint` | `text`: was dem Handy seit der Einrichtung abhandenkam, als Satz für oben auf der Seite. Leer: nichts mehr. Kommt nach `ready` und bei jeder Änderung |
| Seite an App | `end` | Gespräch beenden. Den Knopf dafür zeigt die Seite, solange der Laptop fehlt. Er erfährt es von der App, sobald er wieder da ist |
| Seite an App | `openSetup` | Einrichtung öffnen. `reason`: `"pairing"`, der Agent kennt dieses Handy nicht mehr, `"checks"`, die Liste mit allem, was Nova am Handy braucht, oder `"camera"`, die Einstellungen von Android für die App, weil die Kamera dort verweigert ist |
| Seite an App | `openApp` | „App und Ton“ öffnen |
| Seite an App | `unlock` | `n`: das Einrichten der MCP-Server freischalten. Die App verlangt Fingerabdruck oder PIN und ruft dann selbst `/api/unlock` auf. Den Schlüssel sieht die Seite nie |
| App an Seite | `unlocked` | Antwort auf `unlock` |
| Seite an App | `download` | `n`, `path` (`/api/files/{id}?format=pdf`), `name`: Die App holt die Datei selbst und legt sie in die Downloads des Handys |
| App an Seite | `downloaded` | Antwort auf `download` |
| Seite an App | `open` | `n`, `file`: öffnen, was unter der Nummer `file` heruntergeladen wurde |
| App an Seite | `opened` | Antwort auf `open` |

`n` ist eine laufende Nummer der Seite, sie gilt, bis die Seite neu lädt. Auf jede Nachricht mit `n` antwortet die App genau einmal, mit derselben `n`
und mit `ok`. Bei `ok: false` steht in `error` ein deutscher Satz für den Nutzer.

`api` steigt nur, wenn eine ältere App gar nicht mehr mitkäme, denn bei einer anderen Nummer spricht sie nicht mehr mit Nova. Für `unlock`, `download`
und `open` bleibt es deshalb bei 2: Eine App, die sie noch nicht kennt, antwortet darauf nie, das Gespräch geht mit ihr weiter.

Verdeckt trennt sich die Seite in der App vom Agenten, das Gespräch läuft im Dienst der App weiter. Wird sie wieder sichtbar, verbindet sie sich neu und bekommt mit `hello` den ganzen Stand.

### Bilder

Am PC und am gekoppelten Smartphone:

| Aufruf | Bedeutung |
|---|---|
| `GET /api/screen` | Was sich im Modus PC Vision freigeben lässt: `sources` mit `id` (`monitor:1`, `window:1234`), `kind` (`monitor` oder `window`), `title`, `program` und `minimized`. Die zuletzt benutzte Quelle zuerst, dann Monitore, dann Fenster |
| `GET /api/screen/{id}/preview` | Vorschau davon, JPEG, 320 px breit. `404`, wenn gerade nichts zu sehen ist |
| `GET /api/pictures/{number}` | Bild zu einem Satz (`frame` in `user_final`), JPEG. Es gibt sie nur im Arbeitsspeicher: die letzten 40 und alle, die der Verlauf zeigt. Sonst `404`. Mit `no-store`, damit der Browser sie nicht auf der Festplatte aufhebt |

## Notizbuch

Am PC und am gekoppelten Smartphone, außer `/api/notebook/open`:

| Aufruf | Bedeutung |
|---|---|
| `GET /api/notebook/{id}` | Ein Thema: `id`, `title`, `points` (`section`, `text`, `day`, `listed`, `deep`), `text` (zum Bearbeiten), `record` (Wortlaut), `mixed` (enthält nur den Wortlaut mehrerer Themen) |
| `PUT /api/notebook/{id}` `{"title": "…", "text": "…", "before": "…"}` | Notizen speichern. `before` ist der Text, der bearbeitet wurde: Was der Agent inzwischen ergänzt hat, bleibt so erhalten. |
| `DELETE /api/notebook/{id}` | Thema in den Papierkorb. Die Antwort ist der Inhalt der Nachricht `notebook`. |
| `GET /api/files/{id}?format=pdf` | Datei zum Herunterladen: `word`, `pdf`, `excel`, `csv`, `text` oder `markdown` |
| `DELETE /api/files/{id}` | Datei in den Papierkorb |
| `POST /api/notebook/open` | Ordner im Explorer öffnen, nur am PC |

## Erinnerungen

Am PC und am gekoppelten Smartphone. Beim Stellen, Ändern und Löschen ist die Antwort der Inhalt der Nachricht `reminders`.

| Aufruf | Bedeutung |
|---|---|
| `POST /api/reminders` `{"art": "wecker", "text": "…", "day": "2026-12-30", "time": "07:00", "repeat": ""}` | Stellen. `repeat`: leer, `täglich`, `werktags`, `wöchentlich`, `monatlich` oder Wochentage wie `mo,do`. `day` liegt höchstens zehn Jahre voraus |
| `PUT /api/reminders/{id}` | Ändern, mit denselben Angaben |
| `DELETE /api/reminders/{id}` | Löschen |
| `GET /api/reminders/devices` | Namen der Lautsprecher am PC: `devices` |

Jede App stellt selbst, was im `plan` steht, und klingelt deshalb auch ohne den Laptop. Maßgeblich bleibt der Agent:

- **Beim Verbinden** bekommt die App erst nur `hello`. Darauf schickt sie ihre Reaktionen von unterwegs, dann `armed` mit dem Stand von vorher. Erst jetzt bekommt sie den `plan` und
  bestätigt auch ihn. In jedem Plan ist also eingerechnet, was sie vorher gesagt hat, und so ist er für sie die Quittung dafür.
- **Nach dem Programmstart und dem Ruhezustand** holt der Agent Verpasstes nach. Vorher wartet er 4 s und, solange die Antwort einer App fehlt, bis zu 15 s auf ihr `armed`. Wer noch
  verbunden ist, bekommt dafür einen `plan`. Was eine App in `heard` mit dieser oder einer späteren Zeit nennt, steht am PC nur noch in der Liste. Alles andere holt er laut nach. Es
  zählt nur, was seit dem Start oder dem Aufwachen kam. Meldet sich eine App erst später, bleibt noch still, was bis zum Ende der Ruhezeit wartet.
- **Ein „Später“ von unterwegs** gilt ab dem Moment, in dem es gedrückt wurde (`at`). Kommen zwei, gilt das zuletzt gedrückte. Ist auch die neue Zeit schon vorbei, wartet der Agent bis
  zu 5 s auf das nächste `armed` dieser App. Steht die neue Zeit dort in `heard` oder hat er sich seitdem selbst gemeldet, kommt es still in die Liste. Sonst holt er es laut nach.
- **Am PC klingelt es immer.** Läuft dort das Gespräch, kommt der Ton darüber, beim Wecker ab der zweiten Runde auch daneben. Läuft es an einem anderen Gerät, kommt er zusätzlich dort
  heraus. Eine App bekommt ihn nur bei offenem Mikrofon, einen Wecker nur in der ersten Runde, und beides nur, wenn es nicht schon in ihrem `heard` steht. Sonst meldet sie sich selbst.
  Ist bei ihr vom Gespräch nichts mehr zu hören, weil die Verbindung abreißt oder eine andere App den Ton hat, klingelt sie sofort selbst weiter, und der Rest der Runde entfällt. Er
  entfällt auch, wenn das Gespräch zum PC oder zu einer App wechselt, denn dort klingelt es schon.
- **„Auf allen Geräten“** sagt Nova nur, wenn eine App den neuen `plan` bestätigt hat und keine `problems` nennt. Darauf wartet sie höchstens 1 s. Hat eine verbundene App ihn nach 10 s
  noch nicht bestätigt oder ist sie vorher fort, kommt ein `notice` mit ihrem Namen, ebenso wenn sie `problems` nennt.
- **Entfernt der Nutzer ein Handy**, bekommt dessen App vor dem Trennen noch einen `plan` ohne Termine.

## Feeds

Am PC und an jedem gekoppelten Smartphone, ohne Freischaltung: Eine Adresse startet kein Programm. Die Antwort ist immer der Inhalt der Nachricht `feeds`, bei Fehlern
`{"error": "deutscher Satz"}` mit Status 400.

| Aufruf | Bedeutung |
|---|---|
| `GET /api/feeds` | Alle Feeds |
| `POST /api/feeds` `{"address": "heise.de"}` | Eintragen. `address` ist ein Feed (RSS, RDF, Atom) oder eine Webseite, die einen nennt. Der Agent ruft sie dabei ab, das dauert bis zu 12 s |
| `DELETE /api/feeds/{id}` | Entfernen |

Gelesen werden sie nur im Gespräch, im Modus `mcp`, mit den Werkzeugen „Beiträge lesen“ und „Artikel lesen“ des Dienstes `Feeds`. Ihre Karten sind normale Nachrichten `tool`, und in
`text` steht die Adresse des Artikels auf einer eigenen Zeile. Die Seite macht Adressen mit `http` und `https` dort anklickbar.

## MCP-Verwaltung

Alle Aufrufe mit `Content-Type: application/json`. Fehler haben die Form `{"error": "deutscher Satz"}`.

Vom Smartphone darf das nur die Nova-App, und nur solange sie freigeschaltet ist (`/api/unlock`). Sonst kommt `423` mit
`{"error": "…", "unlock": true}`, ein Handy-Browser bekommt immer `403`. Geprüft wird am Anfang und noch einmal, wenn die Anfrage ganz da ist.
Die Anmeldung öffnet den Browser immer am PC.

| Aufruf | Bedeutung |
|---|---|
| `GET /api/mcp` | Alle Server mit Zustand und Werkzeugen, ohne geheime Werte |
| `POST /api/mcp/parse` `{"text": "…", "name": ""}` | Eingefügte Konfiguration verstehen, noch nichts speichern |
| `POST /api/mcp` `{"server": {…}, "previous": "alter Name"}` | Anlegen oder ändern |
| `DELETE /api/mcp/{name}` | Entfernen |
| `POST /api/mcp/{name}/enabled` `{"enabled": true}` | Ein- oder ausschalten |
| `POST /api/mcp/{name}/reconnect` `{"sign_in": true}` | Neu verbinden, auf Wunsch mit Anmeldung im Browser |
| `POST /api/mcp/{name}/policy` `{"tool": "…", "policy": "auto"}` | `auto`, `ask` oder `off`, ohne `tool` für alle |
| `GET /api/mcp/{name}/log` | Letzte Zeilen des Serverprotokolls |

Jeder Server in `GET /api/mcp` und in der Nachricht `mcp` hat: `name`, `transport` (`stdio`, `http`, `sse`), `command`, `args`, `cwd`, `url`,
`env` und `headers` (nur die Namen, nie die Werte), `missing` (Werte, die noch fehlen), `oauth` (ohne Geheimnis), `enabled`, `timeout`,
`state` (`off`, `connecting`, `ready`, `signin`, `error`), `error` (deutscher Satz, auch bei `signin`), `size` (Zeichen, die seine Werkzeuge im
Gedächtnis belegen) und `tools` mit `name`, `title`, `description`, `readOnly`, `destructive`, `policy`, `size`. Mit der Nachricht `mcp` bekommen
Smartphones davon nur `name`, `state`, `error` (ohne Einzelheiten), `size` und `tools`, auch wenn sie freigeschaltet sind.
