# Nova

Nova ist ein KI-Gesprächspartner auf Deutsch, der **vollständig auf dem eigenen Laptop läuft**. Du redest mit ihr wie am Telefon: Sie hört durchgehend zu, antwortet nach gut einer Sekunde und lässt sich jederzeit
unterbrechen. Auf Wunsch sieht sie durch die Kamera oder auf ein Fenster am PC, führt ein Notizbuch, schreibt Dateien, erinnert und weckt. Als Agent erledigt sie Aufträge in mehreren Schritten. Am Handy gibt es
sie als Android-App, auch bei gesperrtem Bildschirm und mit Headset.

Es gibt kein Konto, kein Abo und keinen Server im Internet. Spracherkennung, Sprachmodell und Stimme rechnen auf dem Laptop.

![Novas Oberfläche am Laptop: links Modi, Notizbuch und Erinnerungen, in der Mitte das Gespräch, unten die Tonspuren von dir und Nova](.github/bilder/gespraech.png)

*Nova is a voice agent that runs entirely on your own laptop (Windows, AMD). It speaks and understands German only, and so do its interface and documentation.*

> ### Bitte zuerst lesen
>
> **Das ist ein privates Nebenprojekt.** Ich habe Nova gebaut, um meinen eigenen Agenten komplett lokal bei mir laufen zu lassen. Der Code ist offen, damit andere hineinsehen und ihn weiterverwenden können. Support,
> Updates oder eine Garantie gibt es nicht.
>
> **Sicherheit stand nicht im Mittelpunkt.** Es gab keine Sicherheitsprüfung durch Dritte. Lies [Sicherheit](#sicherheit-was-du-wissen-musst), bevor du Nova benutzt.
>
> **Getestet ist Nova nur auf meinen beiden Geräten:**
>
> | | Gerät |
> |---|---|
> | Laptop | AMD **Ryzen AI 9 HX PRO 375**, **Radeon 890M**, **64 GB RAM**, Windows 11 |
> | Handy | Samsung **Galaxy Z Fold7**, Android 17, One UI 9 |
>
> Auf allem anderen kann sie laufen, muss aber nicht. Alle Zeiten in der Dokumentation sind auf diesem Laptop gemessen.

- [Was Nova kann](#was-nova-kann)
- [Was wo liegt](#was-wo-liegt)
- [Loslegen](#loslegen)
- [Wie es funktioniert](#wie-es-funktioniert)
- [Sicherheit: was du wissen musst](#sicherheit-was-du-wissen-musst)
- [Mit Claude erweitern](#mit-claude-erweitern)
- [Was Nova nicht kann](#was-nova-nicht-kann)
- [Verwenden, ändern, mitreden](#verwenden-ändern-mitreden)
- [Lizenz](#lizenz)

## Was Nova kann

| | |
|---|---|
| **Reden** | Durchgehend zuhören, nach rund einer Sekunde antworten, sich ins Wort fallen lassen. Dreizehn Stimmen |
| **Sehen** | Im Modus Vision durch die Kamera, im Modus PC Vision auf ein Fenster oder einen Monitor, den du freigibst |
| **Merken** | Ein Notizbuch nach Themen, auf Zuruf: „Schreib dabei mit.“ „Was haben wir zum Umbau festgehalten?“ |
| **Schreiben** | Dateien als Word, PDF, Excel, CSV, Text und Markdown, nebenher, während ihr weiterredet |
| **Erinnern und wecken** | „Erinnere mich morgen um drei an den Zahnarzt.“ Das Handy klingelt auch, wenn der Laptop aus ist |
| **Erledigen** | Im Modus Agent bis zu 30 Schritte hintereinander, jeder vorher angesagt, mit einem eigenen Browser, deinen RSS-Feeds und den Werkzeugen beliebiger [MCP-Server](https://modelcontextprotocol.io), etwa Kalender oder Postfach |
| **Mitkommen** | Dasselbe Gespräch am PC und am Handy. Du fängst am Schreibtisch an und redest unterwegs weiter |

<table>
<tr>
<td width="74%"><img src=".github/bilder/agent.png" alt="Modus Agent: Jeder Schritt steht als Karte im Gespräch, und vor dem Eintrag in den Kalender fragt Nova nach"></td>
<td width="26%"><img src=".github/bilder/handy.png" alt="Dasselbe Gespräch in der App am Handy"></td>
</tr>
<tr>
<td>Im Modus Agent ist jeder Schritt eine Karte, und vor Änderungen fragt Nova nach.</td>
<td>Dasselbe Gespräch am Handy</td>
</tr>
</table>

Die Bilder zeigen die echte Oberfläche mit erfundenen Gesprächen.

Die ganze Bedienung steht in den Anleitungen der beiden Teile: [Nova für Windows](windows/README.md) und [Nova für Android](android/README.md).

## Was wo liegt

| Ordner | Was | Für Menschen | Für KI und Entwicklung |
|---|---|---|---|
| [`windows/`](windows) | **Der Agent.** Ein Python-Programm, das auf dem Laptop rechnet, mit der Oberfläche für Chrome | [README](windows/README.md) | [CLAUDE.md](windows/CLAUDE.md), [Messungen](windows/docs/messungen.md) |
| [`android/`](android) | **Die App.** Mikrofon, Lautsprecher, Wecker und Ansicht am Handy, in Kotlin. Sie rechnet nichts selbst | [README](android/README.md) | [CLAUDE.md](android/CLAUDE.md) |
| [`schnittstelle/`](schnittstelle) | **Der Vertrag dazwischen:** alle Nachrichten und Adressen, mit Beispielen, gegen die beide Seiten testen | [README](schnittstelle/README.md) | ebenda |

Die Teile sind mit Absicht getrennt. Was später dazukommt, zum Beispiel Satelliten mit eigenem Mikrofon in anderen Räumen, bekommt einen eigenen Ordner daneben und spricht über dieselbe Schnittstelle. Gebaut ist
davon noch nichts.

**Deine Daten liegen nie zwischen dem Code.** Notizen, Verlauf, Einstellungen, Zugangsdaten und Modelle stehen in einem eigenen Datenordner, den Git nicht beachtet. Wo er liegt, bestimmst du selbst.

## Loslegen

Du brauchst Windows 11, rund 27 GB freien Arbeitsspeicher, 40 GB Platz, [Google Chrome](https://www.google.com/chrome/), [Git für Windows](https://git-scm.com/download/win) und
[uv](https://docs.astral.sh/uv/). Für Novas eigenen Browser kommt [Node.js](https://nodejs.org/) dazu, das ist freiwillig.

Die Adresse zum Klonen steht oben auf dieser Seite hinter dem grünen Knopf **Code**. In Git Bash:

```bash
git clone <Adresse> nova
cd nova/windows
bash scripts/einrichten.sh
```

Das lädt rund 39 GB Modelle und Pakete. Danach `windows\start.cmd` doppelklicken, in Chrome **Gespräch starten** drücken und losreden. Beenden mit `windows\stop.cmd`.

- Die Schritte im Einzelnen, auch für die Stimme Jette und einen eigenen Datenordner: [windows/README.md](windows/README.md#einrichten)
- Die App fürs Handy baust du selbst: [android/README.md](android/README.md#bauen)

## Wie es funktioniert

```
        Laptop                                                                Handy (freiwillig)
┌──────────────────────────────────────────────────────────────┐      ┌──────────────────────────┐
│  Chrome                      Python-Programm (windows/agent)  │      │  Nova-App (android/)      │
│  Mikrofon, Lautsprecher ───► Stimme erkennen, Text, Satzende  │      │  Mikrofon, Lautsprecher,  │
│  Kamera, Oberfläche     ◄─── Gesprächsregeln, Werkzeuge       │◄────►│  Wecker, dieselbe Seite   │
│                              Stimme (auf dem Prozessor)       │ WLAN │                          │
│                                      ▲                        │ oder │  rechnet nichts selbst    │
│                                      ▼                        │ VPN  │                          │
│                              llama.cpp über Vulkan (Radeon)   │      └──────────────────────────┘
│                              Gemma 4 oder Muse Glimmer 1.5    │
└──────────────────────────────────────────────────────────────┘
```

1. **Hören.** Das Mikrofon liefert alle 32 ms ein Stück Ton. Silero VAD erkennt, ob jemand spricht, Cohere Transcribe macht Text daraus, SAVA hört am Tonfall, ob der Satz zu Ende ist.
2. **Denken.** Schon in der ersten kurzen Pause beginnt Nova heimlich eine Antwort. Redest du weiter, wirft sie sie weg. War der Satz zu Ende, ist sie schon fast fertig. So kommen Antworten nach gut einer Sekunde.
3. **Sprechen.** Die Stimme beginnt mit dem ersten Teilsatz, während der Rest noch entsteht. Fällst du ihr ins Wort, hört sie auf und merkt sich nur, was du wirklich gehört hast.
4. **Regeln statt Modell.** Wann ein Satz zu Ende ist, ob „mhm“ eine Unterbrechung ist, welcher Tag „übermorgen“ ist und ob vor einer Änderung gefragt werden muss, entscheidet fester Code. Das Sprachmodell ist klein
   und verzählt sich.

Als Sprachmodell gibt es **Gemma 4 26B-A4B**, das schnell antwortet, und **Muse Glimmer 1.5 30B**, das gründlicher, aber langsamer ist. Für jeden Modus lässt sich eines wählen, geladen ist immer nur eines. Woher
die Schwellenwerte kommen und welche Modelle verworfen wurden, steht in den [Messungen](windows/docs/messungen.md).

**Ins Internet** geht Nova nur beim Einrichten (Modelle und Pakete laden), für Feeds und Artikel, nach denen du fragst, für Webseiten, die sie in ihrem eigenen Browser für dich öffnet, und für die MCP-Server, die du selbst
einrichtest. Dieser Browser ist ein Chrome und meldet sich bei jedem Start zweimal kurz bei Google, ohne zu sagen, wofür du ihn brauchst. Der QR-Scanner der App kommt von Google und schickt
diesem Angaben zur Nutzung, „Von Hand“ koppeln umgeht ihn.

## Sicherheit: was du wissen musst

Nova ist für **einen Menschen an seinem eigenen Laptop im eigenen Netz** gebaut. Nicht geeignet ist sie für gemeinsam benutzte Rechner, fremde Netze, Firmen oder alles, was aus dem Internet erreichbar ist.

**Am Laptop**

- Jedes Programm und jedes andere Windows-Konto auf dem Laptop erreicht Nova unter `127.0.0.1:8420`. Es kann mitlesen und über MCP-Server auch Programme starten.
- Notizen, Verlauf, Erinnerungen, Feeds und der private Schlüssel für den Handy-Zugang liegen **unverschlüsselt** auf der Platte. Verschlüsselt sind nur die Zugangsdaten der MCP-Server, mit deinem Windows-Konto.

**Mit dem Handy**

- Der Zugang fürs Handy ist aus, bis du ihn einschaltest. Danach ist Nova im ganzen Heimnetz erreichbar, hinein kommen aber nur gekoppelte Geräte.
- **Wer den QR-Code oder den Kopplungscode in die Hand bekommt, ist gekoppelt.** Ein gekoppeltes Gerät sieht Verlauf, Notizen, Dateien und den freigegebenen Bildschirm. Gibt es sich als App aus, kann es auch
  MCP-Server einrichten und damit Programme auf dem Laptop starten. Fingerabdruck oder PIN fragt nur das Handy ab, nicht der Laptop.
- Die App prüft, ob wirklich dein Laptop antwortet. Ein Handy-Browser kann das nicht, denn das Zertifikat ist selbst ausgestellt.
- Geht ein Handy verloren, entferne es sofort am PC unter **Handy verbinden**.
- **Öffne den Port nie ins Internet.** Für unterwegs nimmst du ein eigenes VPN. `--handy-adresse` mit einer öffentlichen Adresse hebt den Schutz auf.

**Als Agent**

- Ein MCP-Server, den du als Befehl einträgst, ist ein Programm mit allen deinen Rechten. Richte nur ein, was du kennst. Ob ein Werkzeug „nur liest“ und deshalb ohne Rückfrage läuft, behauptet der Server selbst.
- Fremde Texte können das Sprachmodell beeinflussen. Hat es einen Feed, einen Artikel oder eine Webseite gelesen, fragt Nova vor jeder Änderung nach. **Für Texte aus MCP-Servern, etwa E-Mails, gilt das nicht.**
- Novas eigener Browser ist nirgends angemeldet und erreicht weder deinen Laptop noch dein Heimnetz. Vor dem Kaufen, Absenden und Zustimmen fragt sie, Passwörter und Zahlungsdaten trägt sie nie ein. Was sie dort sucht,
  erfährt die Seite. Einen heiklen Knopf erkennt sie aber nur an seinen Worten: Beschriftet ihn eine Seite harmlos, fragt sie nicht.
  Und zeigt dein Router seine Oberfläche auch unter deiner öffentlichen Adresse, hält sie ihn für eine gewöhnliche Seite.
- Das Sprachmodell macht Fehler. Lies nach, bevor du dich auf etwas Wichtiges verlässt, und lass Werkzeuge, die etwas ändern, auf Nachfragen stehen.

## Mit Claude erweitern

Nova ist mit [Claude Code](https://claude.com/claude-code) entstanden, und so lässt sie sich auch am leichtesten erweitern. Du musst dafür weder Python noch Kotlin können, aber wissen, was du willst, und das Ergebnis
ausprobieren.

1. Öffne den Ordner des Repos in Claude Code.
2. Sag auf Deutsch, was du möchtest. Die `CLAUDE.md` im Hauptordner liest Claude von selbst, die der Teile, sobald es dort arbeitet. Darin stehen Aufbau, Befehle, Regeln und die Fallen, in die schon jemand getappt ist.
3. Lass die Einzeltests laufen. Sie brauchen kein Modell, kein Mikrofon und kein Internet und zeigen nach wenigen Minuten, ob noch alles zusammenpasst.
4. Probier es mit echter Stimme aus. Das kann Claude nicht für dich tun.

Zum Beispiel:

> „Ich möchte in den Einstellungen die Schriftgröße der Mitschrift wählen können.“

> „Nova soll mir auf Zuruf einen Timer stellen, der jede Minute ansagt, wie lange es noch dauert. Mach erst einen Plan.“

> „Bau einen Satelliten für einen kleinen Rechner in der Küche: Mikrofon und Lautsprecher, gekoppelt wie ein Handy. Lies dafür `schnittstelle/README.md`, leg einen Ordner neben `windows` und `android` an, und schreib ihm eine eigene
> README und CLAUDE.md.“

**Oft brauchst du gar keinen Code.** Soll Nova einen Dienst bedienen, gibt es dafür vielleicht schon einen [MCP-Server](windows/README.md#mcp-server-einrichten). Wie sie
dich nennt und was sie immer beachten soll, trägst du in den Einstellungen ein.

Was die Änderung leicht macht:

- **Klare Grenzen.** Agent, App und Schnittstelle sind getrennt, und jede Datei beginnt mit einem Satz, der ihre Aufgabe nennt.
- **Rund 1.000 Tests für den Agenten und 370 für die App.** Ganze Gespräche laufen mit einem falschen Sprachmodell durch. Ändert eine Seite eine Nachricht, fällt das auf der anderen auf.
- **Kein Bauschritt beim Agenten.** Die Oberfläche ist reines HTML, CSS und JavaScript ohne Framework. Nach einer Änderung genügt ein Neustart.
- **Kommentare erklären das Warum,** bei Schwellenwerten mit dem Messwert.

Sag Claude dazu, dass es deinen Datenordner nicht anfassen soll, wenn du eine eigene Anleitung schreibst. In der mitgelieferten steht es schon.

## Was Nova nicht kann

- Andere Sprachen als Deutsch. Oberfläche, Gesprächsregeln, Stimmen und Dokumentation sind deutsch.
- Ohne den Laptop arbeiten. Die App rechnet nichts selbst, nur Erinnerungen und Wecker klingeln auch allein.
- Mehrere Menschen auseinanderhalten. Es gibt einen Nutzer und ein Gespräch.
- Schwer rechnen oder knobeln. Für lange Ketten von Überlegungen sind die Modelle, die auf diesem Laptop schnell genug laufen, zu klein.
- Auf Linux oder macOS laufen. Ton, Meldungen, Bildschirmaufnahme und Verschlüsselung hängen an Windows.

## Verwenden, ändern, mitreden

- **Nimm Nova und mach etwas Eigenes daraus.** Forke das Repo und bau es um, wie du es brauchst.
- **Wünsche und Fehler** kannst du als [Issue](../../issues/new/choose) schreiben. Ich baue Nova für mein eigenes Setup und entscheide allein, was hier hineinkommt. Versprechen kann ich nichts.
- **Pull Requests nehme ich nicht an.** Warum, und was in einem Fork wichtig ist, steht in [CONTRIBUTING.md](CONTRIBUTING.md).
- **Sicherheitslücken** meldest du bitte [nicht öffentlich](SECURITY.md).

## Lizenz

Novas Code steht unter der [MIT-Lizenz](LICENSE), © 2026–2027 Andreas Popp. Verwendest du ihn weiter, auch in Teilen, müssen dieser Copyright-Vermerk und der Lizenztext dabeibleiben.

Modelle, Stimmen und Pakete haben eigene Lizenzen, und nicht alle sind so frei. Vor allem die vorgegebene Stimme **Jette ist nur für nicht kommerzielle Zwecke erlaubt**, und piper-tts steht unter der GPL. Alles Weitere
steht in [LIZENZEN.md](LIZENZEN.md).
