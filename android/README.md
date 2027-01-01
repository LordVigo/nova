# Nova für Android

Die App macht das Handy zu einem weiteren Fenster in dein Gespräch mit Nova: Du fängst am PC an und redest am Handy weiter, auch bei gesperrtem Bildschirm und mit Headset. Erinnerungen und Wecker
klingeln am Handy auch ohne den Laptop.

**Gerechnet wird nur am Laptop.** Ohne ein laufendes [Nova für Windows](../windows/README.md) kann die App kein Gespräch führen. Der Laptop muss an sein, und das Handy muss ihn erreichen: im selben WLAN oder
unterwegs über dein eigenes VPN. Ein Konto oder einen Server im Internet gibt es nicht.

Erprobt ist sie **nur auf einem Galaxy Z Fold7** mit Android 17 und One UI 9. Installieren lässt sie sich ab Android 14. Wo die Grenzen bei der Sicherheit liegen, steht in der
[README im Hauptordner](../README.md#sicherheit-was-du-wissen-musst). Wer am Code arbeitet, liest [CLAUDE.md](CLAUDE.md).

- [Bauen](#bauen)
- [Einrichten](#einrichten)
- [Ein Gespräch, mehrere Geräte](#ein-gespräch-mehrere-geräte)
- [Erinnerungen und Wecker](#erinnerungen-und-wecker)
- [Headset und stumm](#headset-und-stumm)
- [Seitentaste](#seitentaste)
- [Was nicht geht](#was-nicht-geht)
- [Wenn etwas nicht klappt](#wenn-etwas-nicht-klappt)
- [Was auf dem Handy liegt](#was-auf-dem-handy-liegt)

## Bauen

Eine fertige App gibt es hier nicht zum Herunterladen, du baust sie selbst.

Du brauchst ein JDK (erprobt ist Microsoft OpenJDK 25) in `JAVA_HOME` und das Android SDK mit Plattform 37.2 und Build-Tools 36, am einfachsten mit [Android Studio](https://developer.android.com/studio).
Findet Gradle das SDK nicht, leg im Ordner `android` eine Datei `local.properties` an:

```properties
sdk.dir=C\:/Users/<dein Name>/AppData/Local/Android/Sdk
```

Alle Befehle laufen im Ordner `android`. Gradle selbst und die Bibliotheken lädt der erste Aufruf nach.

**Zum Ausprobieren** genügt die Entwicklungsfassung. Sie heißt „Nova dev“, braucht keinen eigenen Schlüssel und stört eine richtige Installation nicht:

```powershell
.\gradlew :app:assembleDebug
adb install -r app\build\outputs\apk\debug\app-debug.apk
```

**Für den Alltag** baust du die unterschriebene Fassung. Dafür braucht es einmalig einen eigenen Schlüssel. Er liegt mit Absicht außerhalb des Repos, in `%USERPROFILE%\schluessel`:

```powershell
mkdir $env:USERPROFILE\schluessel
keytool -genkeypair -keystore $env:USERPROFILE\schluessel\nova.jks -storetype PKCS12 -alias nova -keyalg RSA -keysize 4096 -validity 10000
```

Daneben gehört eine Datei `nova.properties`:

```properties
storeFile=C:/Users/<dein Name>/schluessel/nova.jks
keyAlias=nova
storePassword=<dein Kennwort>
```

Danach legt dieser Befehl die App nach `android\dist`:

```powershell
.\gradlew :app:dist
adb install -r dist\nova-1.0.0.apk
```

Statt `adb` kannst du die Datei auch aufs Handy kopieren und dort antippen.

> **Sichere den Ordner `schluessel`, und gib ihn niemandem.** Ohne ihn lässt sich keine neue Fassung über die alte installieren, dann muss die App gelöscht und neu gekoppelt werden.

## Einrichten

1. Am PC in Nova links unten **Handy verbinden** drücken und **Handys aus meinem Netzwerk zulassen** ankreuzen.
2. In der App **Code scannen** antippen und den QR-Code vom PC aufnehmen. Ohne Kamera geht **Von Hand eingeben**: Adresse und Code tippen und danach das Prüfzeichen vergleichen, das auf beiden Bildschirmen steht.
3. Danach zeigt die App, was Nova am Handy noch braucht: Mikrofon, Benachrichtigungen, Akku, Assistent, Wecker auf dem Sperrbildschirm und mobile Daten im Hintergrund. Jeder Punkt hat einen Knopf zur
   richtigen Stelle in den Einstellungen.

Gekoppelt wird nur einmal. Der Code gilt zehn Minuten und für ein Gerät. Zeig ihn niemandem: Wer ihn in dieser Zeit benutzt, ist gekoppelt. Am PC steht das Handy danach unter **Verbundene Handys**, dort
kannst du es auch wieder entfernen.

Bekommt der Laptop vom Router eine neue Adresse, sucht ihn die App im WLAN von selbst unter seinem Namen. Findet sie ihn nicht, etwa über das VPN, trägst du die neue Adresse unter **Adresse ändern** ein. Neu
koppeln musst du dafür nie.

## Ein Gespräch, mehrere Geräte

- **Mikrofon und Stimme hat immer genau ein Gerät.** Welches, steht oben neben „Ton“. **Hierher holen** zieht das Gespräch zu dir um, Nova weiß dann noch, worum es ging.
- Schreiben, stummschalten, den Modus wechseln, Rückfragen beantworten und beenden kannst du an jedem Gerät. Der letzte Klick gilt.
- **Vision** benutzt die Kamera des Geräts, das gerade den Ton hat. **Kamera wechseln** geht alle Kameras des Handys durch. Nova sieht nur etwas, solange die App offen ist.
- **PC Vision** wählst du auch am Handy aus. Du siehst dort, was am PC offen ist.
- Dateien, die Nova geschrieben hat, landen in „Downloads“. **Öffnen** zeigt sie gleich an.
- **MCP-Server** lassen sich am Handy erst nach Fingerabdruck oder PIN einrichten, das gilt dann zehn Minuten. Muss sich ein Server anmelden, öffnet sich dafür der Browser am PC. „Handy verbinden“ und
  „Programm beenden“ gibt es nur am PC.

## Erinnerungen und Wecker

Was du bei Nova stellst, klingelt auch hier, selbst wenn der Laptop aus ist, das Handy gesperrt oder gerade neu gestartet wurde. Nur kennen muss es den Termin schon, also seit dem Stellen einmal mit dem Laptop
verbunden gewesen sein.

- Reagierst du auf einem Gerät, ist überall Ruhe. Hat das Handy gerade keine Verbindung, merkt es sich deine Antwort und reicht sie nach.
- Steht das Handy auf Vibrieren oder lautlos, kommen Erinnerungen ohne Melodie. **Wecker klingeln trotzdem**, so laut wie die Weckerlautstärke des Handys.
- Steht einem Wecker etwas im Weg, etwa „Nicht stören“, sagt Nova das beim Stellen, und in **App und Ton** steht es auch.

## Headset und stumm

Im Gespräch schaltet **Play/Pause** das Mikrofon stumm und wieder offen, auch wenn das Handy in der Tasche steckt. Ein kurzer Ton sagt dir, was gilt:

| Ton | Bedeutung |
|---|---|
| zwei absteigende | Mikrofon stumm |
| zwei aufsteigende | Nova hört zu |
| zweimal derselbe | Nova sucht noch den Laptop, drück gleich noch einmal |
| drei | Das Gespräch ist zu Ende. Warum, steht in der App |

- **Stumm darfst du stundenlang sein**, höchstens einen Tag. Ein Druck, und Nova hört wieder zu und weiß noch, worum es ging. Auch ein Funkloch, ein Telefonat oder Musik zwischendurch ändern daran nichts.
- Bei offenem Mikrofon endet das Gespräch am Handy nach zehn Minuten Stille. Das stellst du in den Einstellungen ein.
- Reißt die Verbindung länger als 30 Sekunden ab, ist das Mikrofon danach stumm. Von selbst geht es nie wieder auf.
- Solange ein stummes Gespräch wartet, schläft der Laptop nicht ein. Bist du fertig, drück **Beenden**.
- In **App und Ton** wählst du, worüber Nova spricht, und siehst im Tagebuch, was zuletzt mit Tasten und Verbindung geschah.

## Seitentaste

Ist Nova als „App für digitalen Assistenten“ gewählt, startet langes Drücken der Seitentaste sofort ein Gespräch, mit einer kleinen Leiste am unteren Rand. Sie ersetzt dort Gemini und „Hey Google“. Öffnet
die Taste etwas anderes, stell sie in den Einstellungen des Handys unter „Seitentaste“ auf „Digitaler Assistent“.

## Was nicht geht

- Ohne den Laptop gibt es kein Gespräch, kein Notizbuch und kein Vorlesen. Gestellte Erinnerungen und Wecker melden sich trotzdem.
- Nach einem Neustart des Handys hört Nova erst zu, wenn du es einmal entsperrt hast.
- Nimmt eine andere App während des Gesprächs auf, bekommt sie oft nur Stille. Schalte Nova dafür stumm oder beende das Gespräch.
- Wartet Nova stumm über ein Bluetooth-Headset, klingt Musik aus anderen Apps dort wie am Telefon.

## Wenn etwas nicht klappt

| Was du siehst | Was hilft |
|---|---|
| „Laptop nicht erreichbar“ | Ist der Laptop an, und läuft Nova dort? Zu Hause ins normale WLAN, nicht ins Gast-WLAN. Unterwegs das VPN einschalten |
| Am PC steht im Fenster „Handy verbinden“ etwas von der Firewall | Am PC `windows\scripts\firewall-handy.cmd` doppelklicken und die Abfrage von Windows bestätigen |
| „Das ist nicht dein Laptop“ | Unter dieser Adresse antwortet ein anderer Rechner. Nova verbindet sich nicht mit ihm. Trag die richtige Adresse ein |
| „Nova fehlt wieder etwas“ | Android hat eine Erlaubnis zurückgenommen. Der Knopf daneben führt hin |
| Im Hintergrund reißt die Verbindung ab | Akku auf „Nicht eingeschränkt“, und Nova in Samsungs Liste „Apps, die nie im Standby sind“. Beides steht in **App und Ton** |

## Was auf dem Handy liegt

Auf dem Handy liegen der Schlüssel zur Verbindung, die gestellten Erinnerungen und ein Tagebuch über Tasten und Verbindung, in dem nichts Gesprochenes steht. Ton, Bild und Gespräch gehen verschlüsselt an den Laptop,
und die App verbindet sich nur mit genau dem Laptop, mit dem sie gekoppelt ist.

**Der Schlüssel zählt wie ein Kennwort.** Geht das Handy verloren, entferne es am PC unter **Handy verbinden**.

Den QR-Code liest der Scanner aus Googles Play-Diensten. Er ist nicht quelloffen, lädt beim ersten Mal etwas nach und schickt Google laut dessen [Bedingungen](https://developers.google.com/ml-kit/terms)
Angaben zur Nutzung. Willst du das nicht, koppelst du **Von Hand**.
