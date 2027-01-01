# Messungen

Woher Novas Schwellenwerte und Startoptionen kommen. Wer einen davon ändert, sieht hier nach und misst neu.

Gemessen zwischen dem 27. Dezember 2026 und dem 1. Januar 2027 auf **einem einzigen Laptop**: Ryzen AI 9 HX PRO 375 (12 Kerne), Radeon 890M (Treiber 26.12.1, Vulkan), 64 GB
Arbeitsspeicher, Windows 11. Auf anderer Hardware gelten andere Werte. Die Messskripte gehören nicht zum Repo.

Token sind Wortstücke, 28 Token/s sind rund 18 Wörter pro Sekunde. „Im Mittel“ ist der Median. Der „erste Teilsatz“ ist der Moment, ab dem die Stimme beginnen kann.

- [Antwortzeit im Gespräch](#antwortzeit-im-gespräch)
- [Sprachmodell: Gemma](#sprachmodell-gemma)
- [Sprachmodell: Muse](#sprachmodell-muse)
- [Nur ein Modell geladen](#nur-ein-modell-geladen)
- [Werkzeuge](#werkzeuge)
- [Notizbuch und Schreibarbeiten](#notizbuch-und-schreibarbeiten)
- [Kamera und Bildschirm](#kamera-und-bildschirm)
- [Spracherkennung und Satzende](#spracherkennung-und-satzende)
- [Stimmen](#stimmen)
- [Echo und Dazwischenreden](#echo-und-dazwischenreden)
- [Wecktöne](#wecktöne)
- [Hitze](#hitze)
- [Was geprüft und verworfen ist](#was-geprüft-und-verworfen-ist)

## Antwortzeit im Gespräch

Vom letzten Laut des Nutzers bis zum ersten Ton von Nova, mit Gemma und einem künstlichen Gesprächspartner in Echtzeit (`tests/talk.py`):

| | Dauer |
|---|---|
| Pause erkennen | 0,1 s |
| Satz aufschreiben (großes Modell) | 0,2 s |
| Bis zum ersten Wort des Sprachmodells | 0,3 s |
| Bis zum ersten Teilsatz | 0,2 bis 0,4 s |
| Stimme | 0,1 s |
| **Zusammen** | **1,0 bis 1,3 s** |

Die Antwort beginnt heimlich schon in der ersten kurzen Pause. Die Wartezeit, in der Nova prüft, ob der Satz wirklich zu Ende ist, läuft gleichzeitig ab und kostet bei klaren Satzenden
nichts extra. „Stopp“ lässt Nova nach 0,3 bis 0,7 s verstummen, leiser wird sie schon nach gut 0,1 s.

Zwei Bremsen fielen erst im Browser auf: Eine mit 60 Bildern pro Sekunde laufende Anzeige kostete 100 ms, weil sich Chrome und das Sprachmodell die Grafikeinheit teilen. Die Umwandlung der
Abtastrate hielt den Ton 30 ms zurück. Beides ist beseitigt.

## Sprachmodell: Gemma

Gemma 4 26B-A4B (QAT, `UD-Q4_K_XL`) mit llama.cpp b13735 über Vulkan. Sechs deutsche Gesprächsrunden, dann eine abgebrochene Antwort und ein Neustart mitten im Satz:

| Startoption | Erstes Zeichen | Erster ganzer Satz | Tempo |
|---|---|---|---|
| **mit `--swa-full`** | **0,27 bis 0,38 s** | **0,57 bis 0,87 s** | 27 bis 31 Token/s |
| ohne | 0,48 bis 0,91 s | 0,92 bis 1,55 s | 28 bis 30 Token/s |

`--swa-full` hält den gesamten Verlauf im Zwischenspeicher. Ohne liest Gemma nach jeder Runde einen Teil neu ein. Das ist der größte Einzelunterschied in der Antwortzeit.

Wird Nova beim Einlesen unterbrochen, rechnet das Modell den laufenden Block noch zu Ende. Kleinere Blöcke verkürzen das:

| Blockgröße (`-b`) | Einlesen | Wartezeit nach einem Abbruch |
|---|---|---|
| 1024 | 532 bis 550 Token/s | 2,9 s |
| 512 | 476 bis 496 | 2,2 s |
| **384** | 471 bis 502 | 1,4 s |
| 256 | 439 bis 450 | 0,8 s |

Ein neuer Satz kostet immer rund 200 ms, egal ob er 16 oder 48 Token hat. Den Text schon während des Sprechens einzulesen bringt deshalb nichts.

**Zahlen in Ziffern.** Schrieb das Modell Ergebnisse als Wort, war im Gespräch jede fünfte Aufgabe aus dem kleinen Einmaleins falsch (8 von 40), denn auf Deutsch steht der Einer vor dem
Zehner. Seit es Zahlen über zwölf in Ziffern schreiben soll, sind es 0 von 40. Längere Rechnungen im Kopf bleiben unzuverlässig.

**Warum `agent/gemma.jinja`?** Vor jeder normalen Antwort schließt die Vorlage aus dem Modell den Denkkanal, nach dem Ergebnis eines Werkzeugs nicht. Gemma öffnete ihn dann selbst und fand
mitunter nicht mehr heraus:

| Nach dem Ergebnis eines Werkzeugs | Vorlage aus dem Modell | Ergänzte Vorlage |
|---|---|---|
| Text im Denkkanal statt in der Antwort | 8 von 100 | 0 von 132 |
| ganz ohne hörbare Antwort | 2 von 100 | 0 von 132 |
| erstes Zeichen | 608 ms | 510 ms |

## Sprachmodell: Muse

Muse Glimmer 1.5 30B (`UD-Q4_K_XL`), dazu der Helfer DFlash-2. Muse ist ein dichtes Modell: Für jedes Token liest die Radeon die ganze Datei einmal aus dem Arbeitsspeicher, und der liefert
rund 90 GB/s. Geteilt durch 15,7 GB sind das 5,7 Token/s. Diese Grenze ist erreicht, ein anderes Programm würde daran kaum etwas ändern.

### Startoptionen

| Option | Warum |
|---|---|
| Helfer, drei Token im Voraus | verdoppelt beim Schreiben von Dokumenten fast das Tempo (9,8 bis 11 statt 5,6 Token/s). Im Gespräch bremst er leicht, dort stimmen nur 13 bis 18 % der Vorschläge. Sieben im Voraus sind überall langsamer |
| `-b 64 -ub 64` | mit Helfer der Bestwert beim Einlesen: 100 Token/s, mit 128 sind es 81, mit 512 nur 57. Und es hält nach 0,6 statt 9 s an |
| Flash Attention an | ohne liest Muse 15 % langsamer |
| Zwischenspeicher mit 16 Bit | 8 Bit spart nur 0,4 GB und kostet Genauigkeit |
| ohne Grafikwarteschlange | sie brächte 6 % beim Schreiben, mit Helfer nichts, und der Bildschirm ruckelt |

Fassungen mit 5 bis 8 Bit schreiben nur 2,8 bis 4,5 Token/s, und 6 Bit schrieb im blinden Vergleich keine besseren Texte.

### Warum ein fertiger Gedanke

Muse hat gelernt, vor jeder Antwort nachzudenken. Ein offizielles „Aus“ gibt es nicht. Selbst auf der kleinsten Stufe kostet das im Gespräch im Mittel 11, höchstens 31 s bis zum ersten Wort.
Deshalb setzt ihm `agent/muse.jinja` einen fertigen Gedanken vor (`prompts.THOUGHT`, `prompts.TALK_THOUGHT`):

| | Notizbuch, 26 Sätze | Fremde Werkzeuge, 20 Aufgaben | 25 Gesprächssätze, Note (höchstens 2) |
|---|---|---|---|
| Muse ganz ohne Gedanken | 11 | 7 | 1,20 |
| **Muse mit fertigem Gedanken** | **26** | **19** | **1,56** |
| Gemma | 26 | 20 | 1,80 |

- **Es sind zwei Gedanken, weil einer nicht für beides taugt.** In dem fürs Reden steht „Tool only if asked“. Damit löste Muse nur drei von fünf Aufträgen.
- **Schon ein Satz entscheidet.** Ein Mailentwurf endete nach „Hallo Anna,“, weil Leerzeilen gesperrt sind. Seit im Gedanken steht, dass Texte für Werkzeuge ganz und mit einfachen
  Zeilenumbrüchen geschrieben werden, sind sie vollständig. Wer den Gedanken ändert, misst nach.
- **428 Token mit Leerzeile sind gesperrt** (`agent/muse_blank.json`), dazu `=self`, mit dem ein eigener Gedanke beginnt. Nach einer Leerzeile schrieb Muse an 4 von 15 fertigen Antworten ein
  englisches Selbstgespräch weiter. Gesperrt kam das in 150 Antworten nicht mehr vor.

### Aufträge mit mehreren Schritten

Zwei Sätze mit je zwölf Aufträgen an nachgespielten Kalender, Postfach und Kontakte:

| | Satz A | Satz B | fertig im Mittel nach | längstens |
|---|---|---|---|---|
| Gemma | 8 von 12 | 10 von 12 | 6 s | 12 s |
| **Muse mit fertigem Gedanken** | **11 von 12** | **12 von 12** | 35 und 32 s | 57 s |
| Muse, denkt selbst kurz nach | 11 von 12 | nicht gemessen | 37 s | 50 s |

Gemma rät eher, Muse schlägt nach. Mehr Nachdenken löste nicht mehr.

### Welches Modell für welchen Modus

| | Gemma | Muse |
|---|---|---|
| **Sprache:** erster Teilsatz | 0,65 s | 3,0 s, dazu Pausen von 1 bis 5,6 s mitten in der Antwort |
| **Vision:** erstes Wort bei einem neuen Foto | 1,4 bis 2,1 s | 6,2 bis 8,9 s |
| **PC Vision:** erstes Wort bei einem neuen Bildschirm | 5,9 s | 11 bis 17,5 s |
| **Bilder:** richtig beantwortet | 12 von 12 | 11 von 12 |
| **Agent:** Aufträge gelöst | 18 von 24 | 23 von 24 |
| **Notizbuch:** Angaben richtig | 66 von 69 | 69 von 69 |
| **Notizbuch:** Text fertig nach | 10 bis 32 s | 17 bis 65 s |
| **Notizbuch:** Text aus einer langen Vorlage | 30 bis 58 s | 2 bis 5 Minuten, mit Kühlpausen |

Daher die Vorgabe: Gemma zum Reden und Zeigen, Muse für den Modus Agent.

Bei schweren Fragen mit mehreren Rechenschritten liegt Gemma ohne Nachdenken oft daneben (5 von 12 richtig). Mit höchstens 300 Token Nachdenken wären es 11 von 12 nach 11 s. Das ist nicht
gebaut.

## Nur ein Modell geladen

Beide zugleich brauchen 41 GB. Rechnen auch beide, schreibt Gemma mit 9 statt 28 Token/s, und die Antwort beginnt dreimal so spät. Deshalb ist immer nur eines geladen. Ein Wechsel dauert:

| Wechsel | Bereit nach |
|---|---|
| Programmstart mit Gemma | 19 s |
| zu Muse, zum ersten Mal am Tag | 80 s, davon 48 s lesen |
| zu Muse, danach | 31 und 44 s, der Anfang kommt von der Platte (`runtime/muse-anfang`) |
| zu Gemma | 23 bis 31 s |
| zwischen Modi mit demselben Modell und denselben Anweisungen | sofort |

Muse liest rund 1.000 Token in 9 s. Deshalb bekommt es vom Gespräch vor dem Wechsel nur die letzten 3.000 Token und keine Bilder.

## Werkzeuge

| Anweisung (Gemma, 14 deutsche Aufgaben mit 10 Werkzeugen) | Richtig |
|---|---|
| knapp | 11 von 14 |
| soll den Aufruf vorher selbst ansagen | 22 von 28 |
| **klare Regeln und Datumsliste** | **28 von 28** |

- **Tage rechnet das Programm aus.** Bei „morgen“, „übermorgen“ und „Samstag“ verzählte sich das Modell oft um einen Tag. Seit das Datum am Satz des Nutzers hängt, waren 40 von 40 richtig.
- **Die Ansage kommt notfalls vom Programm**, nicht vom Modell.
- **Behauptete Erledigungen werden geprüft.** Mit knapper Anweisung behauptete Gemma mehrfach, etwas eingetragen zu haben, ohne das Werkzeug aufzurufen. Nova erkennt das und holt den Aufruf nach.

### Der eigene Browser

Mit `chrome-devtools-mcp` 1.17.0, am 01.01.2027. Alle 38 Werkzeuge des Pakets wären rund 9.050 Token: Gemma blieben für das Gespräch unter 2.100 statt 10.000, und Muse läse 80 s.
Deshalb gibt es eigene, kurze Werkzeuge, und die Übersicht einer Seite wird gekürzt (`browser.compact`).

| Seite | Zeichen roh | gekürzt | Inhalt beginnt bei (roh) | Laden und lesen |
|---|---|---|---|---|
| spiegel.de, Startseite | 179.466 | 33.914 | 1.473 (4.120) | 1,3 s |
| spiegel.de, Artikel | 25.326 | 6.663 | 1.549 (1.813) | 0,5 s |
| heise.de, Startseite | 141.778 | 33.230 | 1.423 (1.981) | 0,8 s |
| heise.de, Artikel | 37.728 | 10.781 | 1.482 (2.339) | 0,8 s |
| de.wikipedia.org, Startseite | 25.934 | 6.147 | 78 (3.359) | 0,6 s |
| de.wikipedia.org, Artikel | 42.405 | 11.923 | 133 (5.237) | 0,3 s |

- **Das Fenster ist 1440 Bildpunkte breit.** Von selbst sind es ohne Bildschirm nur 800. Wikipedia versteckt dann sein Suchfeld, und Gemma riet acht- und fünfmal eine falsche Nummer.
- **Ein Teil hat 4.000 Zeichen**, wie bei den Artikeln der Feeds. Auf jeder Artikelseite steht ihr Anfang im ersten Teil, auch wenn davor eine Cookie-Abfrage liegt.
- **Chrome und der Motor** sind in 0,6 bis 0,9 s da und in 0,2 bis 0,4 s wieder weg.
- **Keine Suchmaschine:** DuckDuckGo und Brave Search verlangten schon bei der ersten Suche den Nachweis, ein Mensch zu sein, Startpage sperrte den Zugang, je zweimal versucht. Google
  verlangte ihn auch. Das wird nicht umgangen: Nova öffnet sie gar nicht erst (`_ENGINES`) und sucht auf den Seiten selbst, etwa im Suchfeld von Wikipedia.
- **Hinter einer offenen Cookie-Abfrage geht kein Klick durch.** Der Motor gibt erst nach 5 s auf, deshalb sagt Nova es gleich. Der Text dahinter ist zu lesen.

Aufträge im Modus Agent, getippt, mit der Ansage jedes Schritts und ohne das erste Laden des Modells. Einzelne Läufe, keine Mittelwerte:

| Auftrag | Gemma | Muse |
|---|---|---|
| Artikel des Tages bei Wikipedia zusammenfassen | 15 bis 24 s | 34 s |
| Hamburger Frühlingsdom suchen und notieren | 26 bis 34 s | 59 und 54 s, mit einer Nachfrage dazwischen |
| heise.de bis zur Frage nach der Zustimmung | 10 s | 40 s |

Der Prozessor wurde dabei höchstens 86 Grad heiß. **Steht etwas nicht auf der Seite, kann Gemma es erfinden:** Einmal notierte sie ein Datum, das nirgends stand. Seitdem verbietet es die
Beschreibung des Werkzeugs, im einen Lauf danach sagte sie richtig, dass sie nichts gefunden hat.

## Notizbuch und Schreibarbeiten

| | Erstes Zeichen im Gespräch |
|---|---|
| ohne Notizbuch in der Anweisung | im Mittel 337 ms |
| mit Notizbuch und seinen Werkzeugen | im Mittel 341 ms |
| während nebenher ein langer Text entsteht, 300-mal unterbrochen | im Mittel 286 ms, 95 % unter 406 ms |

Der zweite Platz im Modell kostet rund 3 GB. Geschrieben wird mit 25 bis 30 Token/s (Gemma).

- **Genauigkeit vor Einfall:** Dokumente entstehen mit Temperatur 0,3.
- **Muse denkt beim Schreiben selbst kurz nach.** Mit dem fertigen Gedanken war es dafür unbrauchbar (ein Quadratmeterpreis statt der Summe, zwei Texte ohne Ende). Mit `low` stimmten alle
  Angaben, in 40 Texten waren es höchstens 570 Token.
- **Briefe an andere** nannten in 3 von 8 Fällen ungefragt, was nur den Nutzer angeht, etwa sein Budget. Mit einer Regel in der Anweisung waren es 0 von 8.

## Kamera und Bildschirm

| Kamera (Gemma) | Erstes Zeichen |
|---|---|
| Bild erst nach dem Sprechen | 1,2 bis 1,5 s |
| **Bild wird eingelesen, während du sprichst** | **0,25 s** |
| Bild ändert sich im letzten Moment | 1,2 s |

Ein Kamerabild ist 640 Bildpunkte breit. 960 kosten 3,2 statt 1,2 s und lasen in den Proben nicht mehr.

Ein nachgestellter Bildschirm mit Programmcode, Tabelle und Fehlermeldung, acht Fragen:

| Bild | Richtig | Einlesen |
|---|---|---|
| ganz, 960 breit | 6 von 8 | 2,9 s |
| **zwei Ausschnitte, 1280 breit** | **8 von 8** | **4,3 s** |
| vier Ausschnitte, 1920 breit | 8 von 8 | 8,8 s |
| Monitor mit 5120 × 1440, auf 2560 verkleinert, drei Ausschnitte | 7 von 8 | 9,4 s |
| derselbe ohne Verkleinern, zwölf Ausschnitte | 6 von 8 | 32,3 s |

Mehr Bildpunkte helfen also nicht, sie kosten nur Zeit. Nova teilt den Bildschirm in zwei bis vier Ausschnitte und liest danach nur, was sich geändert hat. Verglichen wird Bildpunkt für
Bildpunkt: Der Vergleich der mittleren Helligkeit übersah, wenn aus 12:41 ein 12:42 wurde.

## Spracherkennung und Satzende

| Modell | 2 s Ton | 5 s Ton | 12 s Ton | Wortfehler (FLEURS, 35 Sätze) |
|---|---|---|---|---|
| **Transcribe 2.0 Nano**, Radeon | 51 ms | 55 ms | 158 ms | 8,3 % |
| Transcribe 2.0 Nano, Prozessor | 75 ms | 150 ms | 441 ms | gleich |
| **Transcribe 2.0**, Radeon | | 152 ms | 446 ms | 7,6 % |

Bei englischen Fachwörtern in deutschen Sätzen machte das kleine Modell deutliche Fehler, das große traf fast alles. Der endgültige Text kommt deshalb vom großen. Neben dem Sprachmodell
braucht die Erkennung 150 statt 54 ms, auf dem Prozessor wären es 242 ms. Sie läuft deshalb auf der Radeon.

**Satzende:** 35 Satzenden und 58 Pausen mitten im Satz. 0,5 ist geraten, 1,0 fehlerfrei: nur der Text 0,61, Smart Turn v3.2 0,78, **SAVA 0,90**. SAVA rechnet 3 ms je 32 ms Ton auf dem
Prozessor.

Daraus die Wartezeiten (`turns.WAIT`), geprüft an 79 Pausen mitten im Satz:

| Regel | Ins Wort gefallen | Wartezeit am Satzende |
|---|---|---|
| fest 0,5 s | 22-mal | 0,5 s |
| fest 0,7 s | 9-mal | 0,7 s |
| **SAVA und Text, Einstellung „ausgewogen“** | **5-mal** | **meist 0,6 s, im Mittel 0,74 s** |
| fest 1,0 s | einmal | 1,0 s |

## Stimmen

Aus 74 Kartoffel-Stimmen sind zehn ausgewählt, die fehlerfrei verstanden wurden und unterschiedlich klingen. Ein ganzer Satz ist auf dem Prozessor nach 73 bis 87 ms fertig.

**Jette** (Phonon 40M, `ptts` 0.10.2, q8, 4 Threads) braucht länger, deshalb gibt es den schnellen Anfang:

| Messwert | Ergebnis | Folge |
|---|---|---|
| Ganzes Stück | 0,16 bis 0,48 s | der erste Ton käme bis zu 0,4 s später |
| Die ersten 0,4 s Ton | nach 58 bis 72 ms | der Anfang geht hinaus, während der Rest entsteht |
| Stille vorn und hinten | keine, 0,30 bis 1,23 s | hinten wird mit 100 ms Ausklang gekürzt |
| Pausen im Stück | bis 0,48 s | Stille allein ist kein Zeichen für das Ende |
| Lautheit | Median −20,0 LUFS, die Ersatzstimme f01 −20,2 | feste Verstärkung 0,98 (`JETTE_LEVEL`). Die Messung je Stück kam auf 0,86 und machte sie 1,1 dB zu leise |
| Sprechtempo | Median 18,5 Zeichen je Sekunde | für die Prüfung, ob ein Stück vollständig ist |
| Komma am Stückende | `ptts` macht einen Punkt daraus | das Komma bleibt erhalten, sonst klingt jeder Teilsatz wie ein Ende |
| „am 3. Oktober“ | 0,43 s Pause mitten im Datum | Ordnungszahlen ausschreiben |

## Echo und Dazwischenreden

Nachgestellt mit dem Echo-Filter, den auch Chrome benutzt (WebRTC AEC3): kleiner Lautsprecher, Raum mit 0,35 s Nachhall, je Lautstärke 112 Einwürfe.

| Lautsprecher am Mikrofon | „Stopp“, „Nein“, Zwischenfragen wirken | Stille nach | „Mhm“ unterbricht fälschlich |
|---|---|---|---|
| 10 dB leiser als du, oder Kopfhörer | 68 von 70 | 0,7 s | 0 von 42 |
| gleich laut | 60 von 70 | 1,0 s | 3 von 42 |
| 10 dB lauter als du | 24 von 70 | 1,6 s | 7 von 42 |

- **Der Filter braucht rund drei Sekunden, bis er greift.** Einwürfe zählen erst, wenn Nova seit dem Öffnen des Mikrofons drei Sekunden gesprochen hat.
- **Kurze Tonstücke werden oft falsch verstanden.** Aus einer Drittelsekunde Echo wurde bei jedem vierten Ausschnitt etwas wie „Das ist gut.“. Vor 0,55 s Stimme zählen deshalb nur klare Wörter wie
  „Stopp“, „Warte“, „Moment“ und „Nein“. Die sind schon nach 0,2 s in 67 von 72 Fällen richtig erkannt.
- **Zweite Sicherung, falls der Filter ausfällt** (`agent/echo.py`): Nova vergleicht das Mikrofon mit dem, was sie gerade spielt. Ungefiltertes Echo kommt auf eine Ähnlichkeit von 0,77 bis 0,93,
  die Stimme des Nutzers auf höchstens 0,76.

Verworfen: ein eigener linearer Echo-Filter. Mehr Einwürfe kamen durch, aber Nova unterbrach sich in zwei Gesprächen 24-mal selbst.

## Wecktöne

Alle Töne berechnet `agent/chimes.py`. Dass es Melodien sind, und ihr Tempo von 105 Schlägen je Minute, geht auf eine kleine Studie zurück:
[McFarlane u. a. 2020, Auditory Countermeasures for Sleep Inertia](https://pmc.ncbi.nlm.nih.gov/articles/PMC7445849/). Zehn Personen waren nach einer Melodie wacher als nach dem
Vergleichston. Der Beleg ist dünn. Dass allmählich lauter werdende Töne besser wecken, ist nicht belegt, der sanfte Anfang ist Geschmackssache.

## Hitze

| Arbeit | rechnet am Stück | Prozessor am Ende |
|---|---|---|
| Gemma im Gespräch | 2 bis 5 s | 70 bis 71 Grad |
| Muse im Gespräch | 9 bis 16 s | 74 bis 76 Grad |
| Muse im Modus Agent, ein Auftrag | 12 bis 57 s | 77 bis 89 Grad |
| Muse schreibt ein Dokument | 17 bis 65 s | 80 bis 92 Grad |

Nach etwa einer Minute Rechnen am Stück steht der Prozessor bei 90 Grad, egal mit welchem Modell. Unter Dauerlast wird er fast 100 Grad heiß, rechnet nur noch halb so schnell, und der Laptop
ging dabei zweimal hart aus. Deshalb pausieren Schreibarbeiten ab 88 Grad (`agent/heat.py`), und deshalb gilt für Messungen: im Takt eines Gesprächs, mit Pausen und Temperaturwächter. Werte ohne
Abkühlen dazwischen sind wertlos.

## Was geprüft und verworfen ist

- **Qwen4-35B-A3B statt Gemma:** mischt in 24 von 100 deutschen Antworten fremde oder erfundene Wörter (Gemma: 1 von 100), verliert im blinden Vergleich 71 zu 129, schreibt mit 19 bis 22 statt 28
  Token/s und belegt bis 37 statt 23 GB. Mit Korrekturdateien von Freiwilligen zieht es im Gespräch gleich, wird aber noch langsamer. Neu messen lohnt sich, sobald es eine Fassung ohne das
  Sprachproblem gibt.
- **ROCm/HIP:** bricht auf diesem Laptop beim ersten Speicherblock ab.
- **Muse auf der NPU** (FastFlowLM): liest schneller, schreibt langsamer, denkt immer lange nach und blieb einmal hängen.
- **Modelle, die selbst hören und sprechen** (LFM3-Omni-2B): schnell, aber die Antworten sind inhaltlich oft falsch.
- **Echtes Lachen erkennen:** nicht zuverlässig genug. Nova lacht nur mit, wenn in der Mitschrift ein Lachen steht.
