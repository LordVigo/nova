# Nova für Windows

Das Programm, das auf dem Laptop läuft: Es hört zu, denkt, spricht, führt das Notizbuch und weckt. Die Oberfläche öffnet sich in Google Chrome. Die [Android-App](../android/README.md) ist ein
weiteres Fenster in dasselbe Gespräch, gerechnet wird immer hier.

Was Nova insgesamt ist, auf welcher Hardware sie erprobt ist und **wo die Grenzen bei der Sicherheit liegen**, steht in der [README im Hauptordner](../README.md). Wer am Code arbeitet, liest
[CLAUDE.md](CLAUDE.md).

- [Einrichten](#einrichten)
- [Starten und beenden](#starten-und-beenden)
- [Die vier Modi](#die-vier-modi)
- [Notizbuch und Dateien](#notizbuch-und-dateien)
- [Erinnerungen und Wecker](#erinnerungen-und-wecker)
- [Was Nova gerade macht](#was-nova-gerade-macht)
- [Mit dem Handy benutzen](#mit-dem-handy-benutzen)
- [Einstellungen, die sich lohnen](#einstellungen-die-sich-lohnen)
- [Feeds einrichten](#feeds-einrichten)
- [Browser einrichten](#browser-einrichten)
- [MCP-Server einrichten](#mcp-server-einrichten)
- [Was wo liegt](#was-wo-liegt)
- [Wenn etwas nicht klappt](#wenn-etwas-nicht-klappt)
- [Tests](#tests)

## Einrichten

Du brauchst:

- Windows 11 und eine Grafikeinheit mit Vulkan. Erprobt ist nur die Radeon 890M mit 64 GB gemeinsamem Arbeitsspeicher
- rund 27 GB **freien** Arbeitsspeicher und 40 GB Platz auf der Platte
- [Google Chrome](https://www.google.com/chrome/)
- [Git für Windows](https://git-scm.com/download/win), denn das Einrichten läuft in Git Bash
- [uv](https://docs.astral.sh/uv/), es legt die Python-Umgebung an
- [Node.js](https://nodejs.org/) (freiwillig), nur für [Novas eigenen Browser](#browser-einrichten)

**1. Ordner für die Daten festlegen (freiwillig).** Ohne weiteres Zutun legt Nova Modelle, Notizen und Einstellungen in `windows\daten` ab. Git beachtet diesen Ordner nicht. Soll alles
woanders liegen, kopiere `lokal.beispiel.cmd` nach `lokal.cmd` und trag dort den Ordner ein. Auch `lokal.cmd` bleibt auf deinem PC.

**2. Pakete und Modelle laden.** In Git Bash, im Ordner `windows`:

```bash
bash scripts/einrichten.sh
```

Das lädt rund 39 GB: die Python-Pakete, die beiden Sprachmodelle, die Spracherkennung, zwölf Stimmen und llama.cpp. Bricht es ab, ruf es einfach noch einmal auf. Was schon da ist, wird nur geprüft. Hat der
Anbieter eine Datei inzwischen geändert, kommt die neue.

**3. Die Stimme Jette laden (freiwillig).** Sie ist die natürlichste, steht aber unter einer Lizenz, der du bei Hugging Face selbst zustimmen musst, und darf **nur nicht kommerziell** benutzt werden. Am
Ende von Schritt 2 stehen die Befehle dafür. Das Programm `hf` bekommst du mit `uv tool install huggingface_hub`. Ohne Jette spricht „Frau, hell und klar“.

**4. Laute aufnehmen (freiwillig).** Nova kann ab und zu lachen, seufzen oder sich räuspern. Die Aufnahmen sind nicht dabei, weil sie mit Jette gesprochen sind. Willst du sie, leg acht kurze Dateien in
`models\tts\laute` im Datenordner, als WAV mit 48 kHz, mono und 16 Bit: `haha`, `lachen`, `glucksen`, `seufzen`, `raeuspern`, `hm`, `tja` und `achso`. Fehlt eine davon oder passt das Format nicht, lässt
Nova alle Laute weg.

## Starten und beenden

1. `start.cmd` doppelklicken. Chrome öffnet sich mit der Oberfläche.
2. **Gespräch starten** drücken. Beim ersten Mal fragt Chrome nach dem Mikrofon: „Bei jedem Besuch zulassen“ wählen.
3. Nach zehn bis zwanzig Sekunden begrüßt dich Nova. Sprich einfach los und fall ihr ruhig ins Wort. Warst du zuletzt im Modus Agent, dauert es rund eine Minute, denn dann lädt sie gleich
   [Muse](#gemma-oder-muse).

Zum Beenden `stop.cmd` doppelklicken oder links unten **Programm beenden** drücken. Das schwarze Fenster zu schließen geht auch. Nach einem Update genügt `start.cmd`: Läuft noch eine ältere
Version, wird sie ersetzt.

Im Betrieb belegt Nova 26 bis 28 GB Arbeitsspeicher. Eine Viertelstunde nach **Gespräch beenden** gibt sie den größten Teil von allein zurück, nach dem Beenden des Programms sofort alles.

## Die vier Modi

| Modus | Was Nova tut | Antwortzeit |
|---|---|---|
| **Sprache** | Nur reden | 1,0 bis 1,3 s |
| **Vision** | Bekommt zu jedem Satz das aktuelle Kamerabild | 1,4 bis 1,6 s |
| **PC Vision** | Sieht ein Fenster oder einen Monitor, den du freigibst | 1,0 bis 1,5 s, direkt nach einer Änderung auf dem Bildschirm 2,5 s und mehr |
| **Agent** | Erledigt Aufträge in bis zu 30 Schritten, mit einem eigenen Browser, deinen Feeds und den Werkzeugen deiner Server | erste Ansage nach 2 bis 6 s, ein ganzer Auftrag meist nach 12 s bis 2 Minuten, dazu die Dauer der Aufrufe |

Die Zeiten sind auf dem Entwicklungslaptop gemessen und gelten für die vorgegebenen Sprachmodelle. Du kannst jederzeit wechseln, das Gespräch geht danach weiter. Hat der neue Modus ein anderes
Modell, muss Nova erst [umladen](#gemma-oder-muse).

Das Gespräch hat kein Ende. Im Gedächtnis bleiben höchstens 10.000 Token, grob die letzten 20 bis 50 Minuten. Älteres vergisst Nova, damit sie schnell bleibt. In der Mitschrift zeigt eine Linie, ab
wo sie sich noch erinnert. Was länger halten soll, gehört ins Notizbuch.

### PC Vision

Beim Wechsel in den Modus wählst du aus einer Liste mit Vorschaubildern, welches Fenster oder welchen Monitor Nova sehen soll, am PC wie am Handy. Unter den Modi steht danach auf allen
Geräten, was sie gerade sieht. **Andere Auswahl** wechselst du jederzeit, mit **Freigabe beenden** ist Schluss. Nova sieht nur das, und nur, bis du den Modus wechselst oder das Gespräch endet. Windows
zeichnet so lange einen farbigen Rahmen darum, und der Bildschirm schaltet sich nicht ab.

- **Ein einzelnes Fenster liest sie besser als einen ganzen Monitor.** Ein großer Monitor wird auf die Hälfte verkleinert. Normale Schrift bleibt lesbar, sehr kleine nicht.
- Sie liest nur neu, was sich verändert hat. Läuft auf dem Bildschirm ein Video, antwortet sie langsamer.
- Das Fenster darf hinter anderen liegen, nur nicht minimiert sein. Ist es minimiert oder geschlossen oder der PC gesperrt, steht das da. Holst du es wieder hervor, geht es von selbst weiter.
- Sie sieht nur zu. Klicken oder tippen kann sie nicht.

### Agent

Gib ihr einen ganzen Auftrag: „Vergleiche die wichtigsten Meldungen von Spiegel und heise und mach mir eine Notiz daraus.“ Bis zu 30 Schritte erledigt sie hintereinander, und **vor jedem Schritt sagt
sie kurz, was sie tut**. Jeder steht als Karte im Gespräch, aufgeklappt mit Angaben und Ergebnis.

- **„Stopp“ beendet den ganzen Auftrag.** Was schon geändert ist, bleibt geändert, und eine Änderung, die gerade läuft, wird noch fertig. „Mhm“, „danke“ oder „mach weiter“ halten sie nicht auf.
- **Fragt sie vor einer Änderung nach, macht sie nach deinem „Ja“ von selbst weiter.** Ebenso, wenn ein Schritt länger als eine halbe Minute braucht: Dann meldet sie sich und arbeitet weiter, sobald das
  Ergebnis da ist.
- **Hat sie einen Feed, einen Artikel oder eine Webseite gelesen, fragt sie vor jeder Änderung,** auch bei Werkzeugen, die sonst frei sind. Denn in einem fremden Text kann stehen, was sie tun soll. Mit deinem nächsten Satz gelten
  wieder deine Regeln. Für Texte aus MCP-Servern, etwa E-Mails, gibt es diese Bremse nicht.
- **Wird der Laptop zu heiß, macht sie eine Pause** und sagt das.

### Gemma oder Muse

In den Einstellungen wählst du unter „Sprachmodell“ für jeden Modus einzeln, wer antwortet. Links steht hinter jedem Modus sein Modell. Vorgegeben ist Muse für Agent und Gemma für alles andere.

| | Gemma | Muse |
|---|---|---|
| Reden | erster Satz nach rund einer Sekunde | nach 2 bis 4 s, mit kleinen Pausen mitten in der Antwort |
| Ein neues Bild | 1,4 bis 2,5 s | 8 bis 9 s |
| Aufträge an deine Dienste | nach 2 bis 12 s fertig, übersieht aber mehr | gründlicher, dauert meist eine halbe, manchmal eine ganze Minute |
| Notizen und Dateien | schneller | genauer, dauert etwa doppelt so lange, bei langen Vorlagen mehrere Minuten |

**Geladen ist immer nur eines.** Hat der neue Modus das andere, beendet Nova erst das alte und lädt dann das neue. So lange steht „Lädt“ da, das Mikrofon ist stumm, und niemand antwortet. Danach sagt
sie „Ich bin so weit.“, und ihr redet weiter.

| Wechsel | So lange dauert er ungefähr |
|---|---|
| zu Muse, beim ersten Mal am Tag | anderthalb Minuten |
| zu Muse, danach | eine halbe bis eine Dreiviertelminute |
| zu Gemma | eine halbe Minute |
| zwischen zwei Modi mit Gemma | sofort |
| zwischen Sprache, Vision und PC Vision, beide mit Muse | sofort |
| zwischen Agent und einem anderen Modus, beide mit Muse | Es wird nur neu gelesen, beim ersten Mal am Tag eine Minute |

- **Was du beim Laden tippst, beantwortet sie danach.** Klickst du einen anderen Modus an, gilt der letzte Klick. **Abbrechen** beendet das Gespräch, geladen wird nebenher zu Ende.
- **Dabei geht nichts verloren.** Gespräch, Notizen und Aufrufe im Hintergrund überstehen den Wechsel. Schreibt sie gerade eine Datei, fängt das neue Modell sie noch einmal an.
- **Muse kennt vom Gespräch vor dem Wechsel nur das Jüngste**, grob die letzten 6 bis 15 Minuten und keine Bilder. Sag dazu, worauf es ankommt.
- **Was Muse gelesen hat, merkt es sich auf der Platte**, deshalb geht es beim nächsten Mal schneller. Neu lesen muss es nach Mitternacht und immer, wenn sich etwas davon ändert: die Server und ihre
  Werkzeuge, dein Name und deine Anweisungen oder die Themen im Notizbuch.
- **In langen Gesprächen liest sich Muse ab und zu neu ein**, eine halbe bis gut eine Minute lang. Das steht dann unten rechts, und das Mikrofon bleibt an.
- **Fällt Muse aus, lädt Nova Gemma**, und ein Hinweis nennt den Grund. Beim nächsten Wechsel des Modus versucht sie es wieder mit Muse.
- **Der Laptop wird dabei warm**, das ist normal. Wird es beim Schreiben einer langen Datei zu viel, macht Nova Pausen.

Du kannst auch einfach fragen: „Mit welchem Modell läufst du gerade?“

## Notizbuch und Dateien

Nova führt ein Notizbuch, geordnet nach Themen. Es funktioniert in allen vier Modi und bleibt erhalten. Sie schreibt nur etwas hinein, wenn du es sagst:

| Das sagst du zum Beispiel | Das passiert |
|---|---|
| „Lass uns über meinen Umbau reden und schreib dabei mit.“ | Sie schreibt nebenher mit, bis du „Hör auf mitzuschreiben“ sagst oder links **Beenden** drückst. |
| „Dokumentiere alles, was wir gerade besprochen haben.“ | Sie geht das Gespräch durch und ordnet es nach Themen. Ging es um drei Dinge, entstehen drei Themen. |
| „Schreib ab jetzt alles mit.“ | Sie schreibt das ganze Gespräch mit und verteilt es auf die Themen. |
| „Notier unter Umbau, dass das Holz 600 Euro kostet.“ | Eine einzelne Notiz, sofort. |
| „Das brauchst du nicht zu notieren.“ | Sie lässt es. |
| „Was haben wir zum Podcast festgehalten?“ „Such in deinen Notizen nach dem Budget.“ | Sie sieht in den Notizen, in ihren Dateien und in früheren Gesprächen nach. |
| „Das Budget ist jetzt 1500 Euro, ändere das in den Notizen.“ | Sie berichtigt die Stelle. |
| „Lass uns am Umbau weitermachen.“ | Sie liest erst ihre Notizen, auch Tage später. |
| „Schreib mir davon eine Zusammenfassung als PDF.“ | Sie schreibt die Datei nebenher und meldet sich, wenn sie fertig ist. |
| „Mach die Zusammenfassung kürzer und nimm die Kosten mit auf.“ | Sie überarbeitet dieselbe Datei. |

**Dateien** gibt es als Word, PDF, Excel, CSV, Text und Markdown. Sagst du nichts dazu, wird es Word. Die fertige Datei erscheint im Gespräch mit einem Knopf zum Herunterladen. Daneben stehen die anderen
Formate, ohne dass sie neu schreiben muss (Excel und CSV nur, wenn eine Tabelle darin steht). Ihr könnt währenddessen weiterreden.

**Notizbuch öffnen** in der linken Spalte zeigt alle Themen mit Notizen, Dateien und dem Wortlaut der mitgeschriebenen Gespräche. Dort kannst du Notizen selbst bearbeiten, Themen umbenennen und löschen.

- Alles liegt lesbar in `notizen`, ein Ordner je Thema. Du kannst die Dateien auch mit einem anderen Programm öffnen und ändern, zum Beispiel mit Obsidian. **Ordner öffnen** im Notizbuch führt dorthin (nur am
  PC). Benennst du dort einen Ordner um, findet Nova ihn wieder.
- Gelöschtes landet in `notizen\.papierkorb`. Endgültig löschst nur du selbst. Berichtigt sie eine Notiz, steht die alte Fassung in `Änderungen.md`. Überarbeitet sie eine Datei, liegt die vorige danach unter
  `Dateien\Quelle`.
- Hast du eine fertige Datei selbst geändert, kennt sie deine Änderungen nicht. Überarbeitet sie sie danach, fehlen sie in der neuen Fassung. Sie sagt es dir, und deine Fassung bleibt erhalten.
- **Lies Briefe und wichtige Notizen gegen.** Sie kann sich verhören, und beim Zusammenfassen kann etwas verloren gehen. Dafür gibt es den Wortlaut.
- **Gespräche überstehen einen Neustart.** **Verlauf löschen** entfernt sie. Willst du sie gar nicht behalten, schalte in den Einstellungen „Nach dem Beenden auf dem PC behalten“ aus. Das Notizbuch bleibt in
  beiden Fällen.

## Erinnerungen und Wecker

Beides stellst du im Gespräch, in allen vier Modi. Nova sagt dir jedes Mal den ausgerechneten Tag und die Uhrzeit. Hör kurz hin, dort fällt ein Hörfehler auf.

| Das sagst du zum Beispiel | Das passiert |
|---|---|
| „Erinnere mich morgen um drei an den Zahnarzt.“ | Morgen um 15 Uhr meldet sie sich mit einer kurzen Melodie. |
| „Sag mir in zwanzig Minuten Bescheid, dass die Nudeln fertig sind.“ | Dasselbe in 20 Minuten |
| „Erinnere mich jeden Montag um neun an die Mülltonne.“ | Sie meldet sich jede Woche. Es gehen auch täglich, werktags und monatlich. Seltener oder „alle zwei Wochen“ kann sie nicht und sagt das. |
| „Weck mich morgen um sieben.“ | Der Wecker klingelt, bis du reagierst. |
| „Was steht heute an?“ „Verschieb den Zahnarzt auf vier.“ „Lösch den Wecker.“ | Sie sieht nach, ändert oder löscht. |

> **Am Laptop kommt beides nur, solange er an ist und das Programm läuft.** Der Browser darf zu sein. Ein Handy mit der [Nova-App](../android/README.md) meldet sich auch ohne ihn, selbst gesperrt und nach
> einem Neustart. Dafür muss es den Termin schon kennen, also seit dem Stellen einmal mit dem Laptop verbunden gewesen sein. Ob das so ist, steht am PC unter **Handy verbinden**.

| | Erinnerung | Wecker |
|---|---|---|
| Ton | Einmal eine kurze Melodie, knapp drei Sekunden | Melodie, alle 3 Minuten eine Minute lang, von sanft bis kräftig |
| Du reagierst nicht | Der Hinweis bleibt still stehen | Nach 30 Minuten hört er auf und steht als „ohne Reaktion“ da |
| Deine Knöpfe | **Erledigt**, **Später**, **Vorlesen** | **Ich bin wach**, **Noch 10 Minuten**, in der Windows-Meldung auch **Mit Nova reden** |
| Ihr redet gerade | Wartet auf eine Sprechpause | Klingelt sofort. Sagst du etwas, ist er aus. |
| Vollbild, etwa Film oder Präsentation | Wartet, bis es vorbei ist | Klingelt trotzdem |
| Der PC oder das Programm war aus | Wird beim nächsten Start nachgeholt, außer dein Handy hat sich schon gemeldet | Klingelt nicht nach, du siehst nur „verpasst“ |

- Gesprochen wird erst, wenn du **Vorlesen** oder **Mit Nova reden** drückst.
- **Alles meldet sich auf allen Geräten.** Reagierst du auf einem, ist überall Ruhe, und „Erledigt“ schlägt „Später“.
- Läuft kein Gespräch, kommt der Ton direkt vom PC, dazu eine Windows-Meldung. Ein Wecker klingelt immer auch über die eingebauten Lautsprecher, falls sich dein Headset abgeschaltet hat. Die Lautstärke von
  Windows verstellt Nova nicht. Ist der Ton aus oder sehr leise, warnt sie dich beim Stellen.
- **Erinnerungen öffnen** in der linken Spalte zeigt alles. Dort kannst du auch ohne zu sprechen etwas stellen, ändern und löschen.
- In den Einstellungen wählst du Melodien, Lautsprecher, Weckdauer und Ruhezeit. In der Ruhezeit (22 bis 8 Uhr) wartet, was verpasst wurde oder keine genaue Uhrzeit hat. „Um 23 Uhr“ gilt trotzdem.
- „Nicht stören“ in Windows kann die Meldung verstecken. Den Ton hörst du trotzdem, und der Hinweis steht in der linken Spalte.

## Was Nova gerade macht

Unter der Gesprächsspur steht laufend, welches Sprachmodell gerade arbeitet und wie viel es liest und schreibt:

- **Eingabe:** alles, was es für diese Antwort kennt, also Anweisung, Gespräch und Werkzeuge. **Davon neu** ist der Teil, den es wirklich lesen musste.
- **Ausgabe:** was es geschrieben hat, auch Aufrufe von Werkzeugen, die du nicht hörst.
- **Token/s:** das Tempo beim Schreiben. Ein Token ist ein Wort oder ein Wortteil.

Schreibt Nova nebenher an einer Datei oder an Notizen, kommt eine zweite Zeile dazu. Manchmal springen die Zahlen zurück: Sie fängt oft schon an zu antworten, während du noch sprichst, und verwirft das
wieder. Steht dort „Liest“, obwohl du nichts gefragt hast, bereitet sie sich auf deine nächste Frage vor. Ausblenden kannst du die Zeile in den Einstellungen unter „Anzeige“.

## Mit dem Handy benutzen

Am besten mit der [Android-App](../android/README.md). Dort steht, wie du sie baust, koppelst und mit Headset benutzt. Am PC gehören dazu zwei Handgriffe: links unten **Handy verbinden** drücken und
**Handys aus meinem Netzwerk zulassen** ankreuzen.

**Ohne die App** läuft Nova auch im Chrome des Handys: den QR-Code mit der Handykamera scannen und die Adresse öffnen. Chrome warnt dann „Dies ist keine sichere Verbindung“, **Erweitert** und **Weiter
zu …** führen trotzdem hin. Die Verbindung ist verschlüsselt, das Zertifikat hat aber dein PC selbst ausgestellt. Anders als die App kann der Browser nicht prüfen, ob wirklich dein PC antwortet. Benutze ihn
deshalb nur im eigenen WLAN. Der Bildschirm muss anbleiben, nach 45 Sekunden im Hintergrund endet das Gespräch. Wecker klingeln nur am PC, und MCP-Server lassen sich dort nicht einrichten.

Geht ein Handy verloren, entferne es am PC unter **Handy verbinden**. Ein gekoppeltes Gerät sieht Verlauf, Notizen, Dateien und den freigegebenen Bildschirm.

## Einstellungen, die sich lohnen

| Wenn dich stört, dass … | dann |
|---|---|
| sie dir in Denkpausen ins Wort fällt | Geduld auf „Geduldig“ |
| sie zu lange wartet | Geduld auf „Zügig“ |
| sie dein „Stopp“ überhört | leiser stellen, näher ans Mikrofon oder ein Headset benutzen. Sind die Lautsprecher lauter als du, filtert Chrome deine Stimme mit dem Echo heraus. |
| sie sich selbst hört und abbricht | ebenfalls leiser stellen oder ein Headset benutzen, sonst „Nur bei deutlicher Stimme“ wählen |
| dir die Stimme nicht gefällt | unter „Stimme“ die dreizehn Sprecher anhören |
| sie zu schnell oder zu langsam spricht | unter „Stimme“ das Tempo ändern. Die Tonhöhe bleibt gleich. Bei 110 % klingt Jette unverändert und antwortet am schnellsten |
| dich ihr Lachen, Seufzen oder Räuspern stört | „Laute“ auf „Aus“. Es gibt sie nur mit eigenen Aufnahmen, nur mit der Stimme Jette und nie im Modus Agent |
| es sich zu wenig nach Zuhören anfühlt | „mhm“-Laute einschalten |
| sie im Modus Agent zu lange braucht oder dich das Umladen stört | unter „Sprachmodell“ auch für Agent „Gemma“ wählen |

Klassische Bluetooth-Headsets schalten auf Telefonqualität um, sobald ihr Mikrofon benutzt wird. Besser klingt es, wenn nur die Ausgabe über Bluetooth läuft oder das Headset per USB angeschlossen ist.

**Laute:** Endet dein Satz mit „haha“, lacht Nova mit, höchstens alle drei Minuten. Vor einer Geschichte räuspert sie sich, und statt „Hm“, „Tja“, „Ach so“ oder „Puh“ hörst du manchmal einen echten Laut. Geht
es um Krankheit, Tod oder andere Sorgen, lässt sie das. Lachst du, ohne „haha“ zu sagen, merkt sie es meist nicht.

## Feeds einrichten

Modus **Agent** wählen, dann **Feeds einrichten**. Trag die Adresse eines Feeds ein (RSS oder Atom) oder einfach die der Webseite: Nennt sie einen Feed, findet Nova ihn. Danach kannst du fragen:

- „Was gibt es Neues bei heise?“ Sie nennt bis zu fünf Meldungen mit Nummer. „Lies mir die zweite vor“ holt den ganzen Artikel von der Webseite.
- „Steht irgendwo etwas über Linux?“ durchsucht alle Feeds.
- „Lies die drei wichtigsten und mach mir ein PDF daraus.“

Den Link zum Artikel findest du in der Karte dazu. Steht ein Artikel hinter einer Bezahlschranke, liest sie nur den freien Anfang und sagt das. Sie sieht erst nach, wenn du fragst, nie von selbst, und was sie
geladen hat, gilt fünf Minuten.

## Browser einrichten

Im Modus **Agent** kann Nova selbst im Netz nachsehen: Seiten öffnen, lesen, anklicken und Felder ausfüllen. Dafür startet sie ein eigenes, unsichtbares Chrome. Mit deinem hat es nichts zu tun: Es kennt weder
deine Anmeldungen noch deine Lesezeichen und vergisst alles, wenn es sich schließt.

1. [Node.js](https://nodejs.org/) installieren, Fassung 20.19, 22.12 oder ab 23.
2. In Git Bash, im Ordner `windows`, `bash scripts/einrichten.sh` aufrufen. Was schon da ist, wird nur geprüft, neu dazu kommt das Paket `chrome-devtools-mcp` in den Ordner `runtime\browser` im Datenordner.
3. Nova neu starten. Fehlt noch etwas, steht es in den Einstellungen unter „Browser“. Dort schaltest du ihn auch ab.

Danach kannst du zum Beispiel sagen:

- „Such im Netz, wann dieses Jahr der Hamburger Frühlingsdom beginnt, und notier mir das.“
- „Öffne heise.de, geh zum obersten Artikel und fass ihn zusammen.“

Die Adresse jeder Seite findest du in der Karte dazu.

- **Sie fragt dich vor allem, was bindet oder etwas verrät:** kaufen, buchen, absenden, anmelden, löschen, Cookies oder Bedingungen zustimmen. Ebenso, bevor sie etwas in ein Feld einträgt. Nur wenn sie ein Suchfeld
  mit deinen eigenen Worten füllt, fragt sie nicht. Hat sie für deinen Auftrag schon etwas Fremdes gelesen, fragt sie auch vor jeder Adresse, die du nicht selbst genannt hast, und sagt dazu, was daran hängt.
- **Passwörter, PINs, Kartennummern, IBANs und Ausweisdaten trägt sie nie ein,** auch nicht auf Wunsch.
- **Dein Heimnetz und deinen Laptop erreicht sie damit nicht,** auch nicht über eine Umleitung. Eine Ausnahme kann sie nicht erkennen: wenn dein Router seine Oberfläche auch unter deiner öffentlichen Adresse zeigt.
- **Google und andere Suchmaschinen nimmt sie nicht:** Die geprüften wollen wissen, ob ein Mensch davorsitzt. Sie sucht deshalb direkt auf einer Seite, etwa bei Wikipedia. Am besten nennst du ihr eine.
- **Prüf, was dir wichtig ist.** Findet sie etwas nicht, soll sie das sagen, aber ein Sprachmodell kann sich irren. Den Link zur Seite hast du in der Karte.
- **Manche Seite verlangt erst eine Zustimmung,** zum Beispiel heise: zu Werbung und Tracking oder zu einem Abo. Das entscheidest du, Nova fragt.
- Dateien herunterladen oder hochladen kann sie nicht.
- **Ein Ja gilt nur für die Seite, zu der sie gefragt hat.** Hat sich dort inzwischen etwas geändert, sieht sie erst neu nach.

## MCP-Server einrichten

MCP ist ein offener Standard, mit dem Programme einem Sprachmodell Werkzeuge anbieten: Kalender, Postfach, Dateien, Hausautomation. Modus **Agent** wählen, dann **MCP-Server einrichten**. In das Feld passt eine
Adresse, ein Startbefehl oder die JSON-Konfiguration aus der Anleitung des Servers:

```
https://learn.microsoft.com/api/mcp
```

```
npx -y @modelcontextprotocol/server-everything
```

```json
{"mcpServers": {"meine-plattform": {"url": "https://agenten.example.de/mcp", "headers": {"Authorization": "Bearer …"}}}}
```

> **Nur Server einrichten, denen du vertraust.** Ein Startbefehl ist ein Programm, das mit allen deinen Rechten auf dem PC läuft. Und ob ein Werkzeug „nur liest“, behauptet der Server selbst.

- Werkzeuge, die nach eigener Angabe nur lesen, laufen sofort. Alle anderen fragen vorher nach, und du antwortest per Stimme oder Knopf. Je Werkzeug lässt sich das ändern oder das Werkzeug abschalten.
- Schalte nur ein, was du brauchst. Mit mehr als etwa zehn Werkzeugen wählt Nova öfter das falsche, und Muse braucht länger, bis es bereit ist.
- Dauert ein Aufruf länger als eine halbe Minute, läuft er im Hintergrund weiter. Ist das Ergebnis da, macht Nova in der nächsten Pause mit dem Auftrag weiter.
- Verlangt ein Server eine Anmeldung, steht bei ihm „Anmeldung nötig“. Drücke **Anmelden**, dann öffnet sich der Browser am PC.
- Schlüssel, die offen in der Adresse oder im Startbefehl stehen, legt Nova beim Speichern verschlüsselt ab, wenn sie in einer der üblichen Schreibweisen dastehen. Sieh danach kurz nach, ob in
  `config\mcp.json` noch einer zu lesen ist.

### Gmail und Google Kalender

Google verlangt dafür einmalig einen eigenen Zugang. Die [Anleitung von Google](https://developers.google.com/workspace/guides/configure-mcp-servers) nennt den Weg „Quick setup for personal use“. **Dieser Weg
ist beschrieben, aber nicht durchgespielt.**

1. Dort „Set up personal mode“ öffnen und als „Application type“ die Auswahl „Web application“ lassen.
2. Unter „Authorized redirect URIs“ `http://127.0.0.1:8788/callback` eintragen und „Use this client for an AI-powered agent“ ankreuzen.
3. Den Nutzungsbedingungen zustimmen, „Continue“ drücken und Client-ID und Client-Secret kopieren.
4. In Nova eine der beiden Adressen einfügen. Im Formular „Eigener OAuth-Zugang“ aufklappen und Client-ID, Client-Geheimnis, als Anmeldeserver `https://accounts.google.com` und die Berechtigungen eintragen.
   Ohne Berechtigungen fragt Google nach allen auf einmal.
5. **Speichern und verbinden**, danach **Anmelden** drücken und bei Google zustimmen.

**Gmail** lesen und Entwürfe schreiben: `https://gmailmcp.googleapis.com/mcp/v1`

```
https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.compose
```

**Kalender** lesen und Termine eintragen: `https://calendarmcp.googleapis.com/mcp/v1`

```
https://www.googleapis.com/auth/calendar.calendarlist.readonly https://www.googleapis.com/auth/calendar.events https://www.googleapis.com/auth/calendar.events.freebusy
```

## Was wo liegt

Programm und Daten sind getrennt. Im Repo liegt nur das Programm:

| Ordner in `windows` | Inhalt |
|---|---|
| `agent` | das Programm (Python) |
| `web` | die Oberfläche (HTML, CSS, JavaScript) |
| `scripts` | Einrichten und Freigabe in der Firewall |
| `tests` | Einzeltests und Testgespräche |
| `docs` | [Messungen](docs/messungen.md), aus denen Schwellenwerte und Startoptionen stammen |

Alles andere liegt im **Datenordner**, also in `windows\daten` oder dort, wohin `lokal.cmd` zeigt:

| Ordner | Inhalt |
|---|---|
| `config` | Einstellungen, MCP-Server, Feeds, gekoppelte Handys und der Schlüssel für deren Zugang. Nur die Zugangsdaten der MCP-Server sind verschlüsselt, mit deinem Windows-Konto. |
| `notizen` | Dein Notizbuch mit allen Dateien, dazu der Gesprächsverlauf in `.verlauf.jsonl` und die Erinnerungen in `.erinnerungen.json`. Alles ist unverschlüsselt. **Diesen Ordner solltest du sichern.** |
| `models`, `runtime` | Modelle, llama.cpp und das Paket für Novas Browser, rund 39 GB. In `runtime\muse-anfang` merkt sich Muse, was es schon gelesen hat: Novas Anweisungen mit deinem Namen und den Themen deines Notizbuchs, und schreibt Nova gerade mit, auch die Notizen dazu. Das sind höchstens drei Dateien mit je rund 200 MB, unverschlüsselt. Löschen kannst du sie jederzeit. |
| `logs` | Protokolle für die Fehlersuche. Deine Gespräche stehen nicht darin. |

Damit Windows die Meldungen unter dem Namen „Nova“ zeigt, trägt sich das Programm beim ersten Mal in deinem Windows-Konto ein, unter
`HKEY_CURRENT_USER\Software\Classes\AppUserModelId\Lokal.Sprachagent.Nova`. Der Eintrag enthält nur Namen und Symbol und lässt sich jederzeit löschen.

## Wenn etwas nicht klappt

| Was du siehst | Was hilft |
|---|---|
| „Zu wenig freier Arbeitsspeicher“ | Andere Programme schließen, vor allem virtuelle Maschinen. Rund 27 GB sollten frei sein, unter 24 GB lädt Nova kein Sprachmodell |
| „Die Python-Umgebung fehlt“ | `bash scripts/einrichten.sh --nur-python` in Git Bash legt sie an, ohne die Modelle zu laden |
| Nova spricht nicht mit Jette | Ihre Dateien fehlen, siehe [Einrichten](#einrichten), Schritt 3 |
| Im Fenster „Handy verbinden“ steht etwas von der Firewall | `scripts\firewall-handy.cmd` doppelklicken und die Abfrage von Windows bestätigen. Hat Windows Python früher einmal gesperrt, schaltet das Skript diese Sperre aus. Seine Freigabe nimmt `scripts\firewall-handy.cmd entfernen` zurück, die alte Sperre schaltet es nicht wieder ein |
| Nova sagt, sie könne nicht ins Netz | Einstellungen, „Browser“: Fehlt etwas, steht es dort, siehe [Browser einrichten](#browser-einrichten) |
| Irgendetwas anderes | `logs\agent.log` im Datenordner, für die Sprachmodelle `llama.log` (Gemma) und `muse.log`, für Novas Browser `browser.log` |

## Tests

Die Einzeltests brauchen weder Modelle noch Ton noch Internet. Einige davon öffnen ein unsichtbares Chrome. In Git Bash, im Ordner `windows`:

```bash
for s in rules parts voice dialog devices screen nameplate notes papers mcp feeds web gate browser reminders page; do (.venv/Scripts/python.exe -X utf8 -m unittest tests.test_$s 2>&1 | tail -n 3 | sed "s/^/$s: /") & done; wait
```

Weitere Prüfungen, die einen laufenden Agenten brauchen, beschreibt [CLAUDE.md](CLAUDE.md).
