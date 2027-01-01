# CLAUDE.md für die Android-App

Gilt zusätzlich zur [CLAUDE.md im Hauptordner](../CLAUDE.md). Was die App kann, steht in der [README](README.md), alle Nachrichten nennt [schnittstelle/README.md](../schnittstelle/README.md).
Gerechnet wird nur am Laptop: Die App ist Mikrofon, Lautsprecher, Wecker und Ansicht für [Nova auf Windows](../windows/CLAUDE.md). Die Ansicht ist deren Weboberfläche in einem WebView.

## Umgebung

| | |
|---|---|
| Erprobtes Gerät | nur Galaxy Z Fold7, Android 17, One UI 9 |
| JDK | Microsoft OpenJDK 25 über `JAVA_HOME`, der Code ist für Java 17 übersetzt |
| SDK | Plattform 37.2, Build-Tools 36.0.0. Den Ort nennt `ANDROID_HOME` oder `local.properties` (nicht in Git). NDK und CMake braucht es nicht |
| Gebaut mit | Gradle 9.8.1, Android-Plugin 9.4.1, Kotlin 2.5.0. Die Fassungen stehen fest in `gradle/libs.versions.toml` |
| Schlüssel | `%USERPROFILE%\schluessel\nova.properties`. Nie lesen, ausgeben, neu erzeugen oder ins Repo legen. Fehlt er, bricht nur `:app:dist` ab |

## Befehle

Aus dem Ordner `android`. Gebaut und geprüft wird mit `.dev` (eigenes Paket, eigenes Symbol), sie stört die Alltags-App nicht.

```powershell
# Reine Rechenregeln, ohne Handy, wenige Sekunden
.\gradlew :core:test

# Entwicklungsfassung bauen, installieren, öffnen
.\gradlew :app:assembleDebug
adb install -r app\build\outputs\apk\debug\app-debug.apk
adb shell am start -n de.codepopper.nova.dev/de.codepopper.nova.MainActivity

# Vor dem Abgeben
.\gradlew :app:lintRelease

# Alltags-Fassung, unterschrieben, nach android\dist
.\gradlew :app:dist
```

Eine Test-Nova mit eigenem Ordner und eigenem Port erreicht das Handy über USB. Der Zugang fürs Handy liegt immer 23 über dem Port am PC. Aus dem Ordner `windows`:

```powershell
.venv\Scripts\python.exe -X utf8 -m agent --no-browser --port 8447 --handy-adresse 127.0.0.1 --notizen C:\Temp\nova-test\notizen --config C:\Temp\nova-test\config
adb reverse tcp:8470 tcp:8470
```

Prüfhilfen gibt es nur in `.dev` (`src/debug`), die Antwort steht auf der Konsole:

```powershell
adb shell "am broadcast --include-stopped-packages -n de.codepopper.nova.dev/de.codepopper.nova.debug.TestHooks -a de.codepopper.nova.debug.STATE"
```

| Prüfhilfe | Wirkung |
|---|---|
| `STATE` | Zustand als JSON. Unter `sound` Tonweg, Vorrat, Aussetzer, Filter und fremder Ton, ab `set` was gestellt ist, klingelt, offen ist, hier zu hören war (`heard`), dem Gespräch überlassen ist (`lent`) und im Weg steht |
| `PAIR --es link '<Link>'` | koppelt |
| `PIN --es pin <Fingerabdruck>` | tauscht den gemerkten Fingerabdruck aus und nennt den alten |
| `UNLOCK --es secret <Geheimnis>` | geht an **`UnlockHook`** statt `TestHooks`. Das nächste Freischalten der MCP-Server schickt dieses Geheimnis, statt nach dem Finger zu fragen. Damit es stimmt, muss sein SHA-256 als `unlock` in der `handy.json` der Test-Nova stehen (sie vorher beenden). Ohne `secret` fragt wieder Android |
| `FEED --es wav NAME` | speist eine Datei aus `files/` statt des Mikrofons ein (WAV, 16 kHz, mono), danach Stille. Ohne Datei gilt wieder das Mikrofon |
| `RECORD --es wav NAME`, dann `RECORD` | schreibt mit, was aus dem Lautsprecher kommt, mit `--ez ear true` das Mikrofon |
| `WAY --es way SPEAKER` | legt den Tonweg fest (`Kind`). **Bei Versuchen immer setzen**, sonst redet Nova über das Headset, das gerade verbunden ist |
| `BUZZ` | schickt eine Nachricht. Ob das Handy dabei vibrierte, steht in `adb shell dumpsys vibrator_manager` |
| `RIVAL --es kind lower`, `pause`, `lose`, `record`, `call`, dann `RIVAL` | tut so, als wollte eine andere App den Ton. Unter wirklich fremder Kennung nimmt `OtherApp` auf (Befehl steht dort). `taken`, noch vor dem Gespräch, hält den Ton wie ein laufender Anruf. `key` schickt die Pause-Taste wie eine fremde App. `drop` reißt den Tonweg ab |
| `DIARY` | die letzten Zeilen aus dem Tagebuch der App |
| `SHOW` | zeigt die Leiste des Assistenten. Wie die Seitentaste wirkt `adb shell input keyevent KEYCODE_ASSIST`. Beides beginnt **sofort ein Gespräch**, also vorher `WAY` und `FEED` |

## Aufbau

- **`:core`** ist reines Kotlin ohne Android: Protokoll, Kopplungslink, Neuversuche, Netzwechsel, und vor allem `Talk`. Dort wird entschieden, wann verbunden, zugehört und aufgehört
  wird. Alles Wirkliche tut `Body`. Was sich hier entscheiden lässt, gehört hierher, mit Test.
- **`:app`** hat zwei Prozesse. Der **Kern** (Dienst, Verbindung, Ton, Wecker) lebt dauerhaft, **`:ui`** (`MainActivity` mit dem WebView) nur, solange man hinsieht. Ein Update des
  WebView beendet jeden Prozess, der ihn geladen hat, deshalb darf der Kern ihn nie anfassen (`disableWebView()`).
- **Ton:** `VoiceAudio` öffnet und schließt alles in fester Reihenfolge auf dem Faden „ton“, `Microphone`, `Loudspeaker` und `Route` tun je eine Sache. Was geschieht, wenn andere
  den Ton wollen, entscheidet `yieldTo()` in `:core`. Hörproben und Vorgelesenes ohne Gespräch spielt `Aside`, ohne Mikrofon und Gesprächsmodus.
  Beginnt das Gespräch während eines Anrufs, ist `running` falsch und `ear` trotzdem gesetzt: `holdOn()` versucht es dann jede Sekunde neu. Was der Kern
  unterdessen verlangt, muss sich `VoiceAudio` merken.
- **Stundenlang stumm:** Wer die Verbindung verliert, telefoniert oder lange gestört wird, ist danach höchstens stumm, nie weg und nie von selbst offen, und **ein** Druck genügt. Stumm
  ruht die Aufnahme, Gesprächsmodus und Ausgabe bleiben, denn daran hängt die Taste. `STANDBY` steht in `Talk` und in `windows/agent/clients.py` und muss gleich sein.
- **Headset:** Welches Gerät dran ist und was ein Abriss bedeutet, entscheiden `Wayfinder` und `HeadsetKey` in `:core`, `Route` führt es nur aus. Ein Abriss der Gesprächsverbindung ist
  ein Druck („Auflegen“), wenn das Headset noch da ist, und keiner, wenn es ausgeht. Was er heißt, entscheidet der Stand beim Abriss (`Talk.torn`), denn fest steht er erst
  Sekunden später, und dann hat vielleicht eine andere App den Ton. Im Zweifel ist das Mikrofon danach stumm, nie offen. Die Fristen dazu sind geschätzt. Schaltet ein
  Headset falsch um, im Tagebuch („App und Ton“) die Zeit zwischen „Tonweg verloren“ und „Nicht mehr da“ ablesen und `THINK` darüber setzen.
- `Heard` und `Thinner` rechnen Wert für Wert wie `windows/web/js/worklets.js`. Ändert sich die Datei, `node tools/worklets.mjs` laufen lassen, sonst schlägt `HeardTest` fehl.
- **`Finder`** sucht den Laptop im WLAN unter seinem Namen, wenn er unter der alten Adresse zweimal nicht antwortet. Er fragt selbst (`NameSearch` in `:core`), denn Android reichte den Namen
  des Rechners sonst an fremde Namensdienste weiter. Am Laptop antwortet `windows/agent/nameplate.py`, Windows tut es im „öffentlichen“ Netzwerkprofil nicht.
- `Engine` führt aus, was `Talk` will. **Alles läuft der Reihe nach auf dem Faden „nova“**, sonst überholt neuer Ton ein `flush`.
- `Core.shown` ist der eine Zustand für Benachrichtigung, Leiste und Einrichtung, die Sätze dazu stehen in `Words.kt`.
- **`assist/`:** Als Assistent hält Android den Kern am Leben, und nur deshalb darf er ohne sichtbare App ans Mikrofon. Die Leiste (`NovaSession`) zeigt bloß an, das Gespräch läuft im Dienst.
- **`alarm/`:** Erinnerungen und Wecker meldet das Handy selbst, auch ohne Laptop. Was gestellt ist, klingelt oder als Meldung dasteht, rechnet `Desk`
  (`Plan.kt`) jedes Mal neu aus dem letzten Plan, dem eigenen Buch und der Uhr. `AlarmPlanner` führt es aus, nur auf dem Hauptfaden und bei jedem Anlass auf
  demselben Weg (`turn`). Nie daneben einen Alarm stellen oder eine Meldung zeigen, und nie `cancelAll()`: Das nähme die Prüfung alle 15 Minuten mit.
- **Wer dabei den Ton macht,** rechnet `Desk.step` in `Ringing.kt` aus: beim Wecker höchstens in der ersten Runde das Gespräch (`carries`, dasselbe prüft
  `_over_talk()` in `windows/agent/bell.py`), sonst das Handy. Endet es vorher oder nimmt eine andere App den Ton (`still`), klingelt oder klopft das Handy sofort selbst.
  Bis dahin steht eine Erinnerung in `lent`, und erst wenn der Laptop sie im Plan mit `rung` nennt, ist sie erledigt. `rung` sagt aber nur, dass er sich gemeldet
  hat, nicht wo: Es zählt, ob er dieses Handy da schon für offen hielt. Deshalb gilt `carries` erst nach dem ersten Plan einer Verbindung und nach seinem `muted`
  (`unsettled`), und `accept` rechnet mit dem Stand, bei dem der Plan ankam. Den Wecker spielt `AlarmService` über `Ringer`, eine Erinnerung ihr Kanal. Was
  Android im Gesprächsmodus daran ändert, berücksichtigt nur `Ringer`.
- **Was hier wirklich zu hören war** (`Desk.heard()`), nennt jedes `armed`. Der Laptop holt es dann nicht mehr laut nach, deshalb gehört nur hinein, was sicher
  zu hören war: nichts, was zu spät kam, über das Gespräch lief oder an einem Hindernis hing (`Place`). Im Zweifel klopft es lieber einmal zu viel.
- **Vor der Begrüßung kein Wort über Erinnerungen** (`Talk.tell`): Der Laptop schickt seinen Plan, sobald er das erste `armed` hat. Käme es vor den Reaktionen
  aus dem Ausgangskorb, fielen sie heraus, ohne dass er sie kennt.
- **Vor dem ersten Entsperren** läuft nur, was im Manifest `directBootAware` ist, und lesbar ist nur `wecker.json`, deshalb ohne Texte. `alarm/` fasst darum
  weder `Vault` noch `SharedPreferences` an.
- Die Töne in `res/raw` rechnet `tools/toene.py` aus `windows/agent/chimes.py`. Ein Kanal behält seinen Ton für immer, ein neuer Klang braucht eine neue Kennung
  (`Notices`).
- Was Weckern im Weg steht, sieht `Hurdles` nach. Die Sätze dazu (`Obstacle` in `:core`) gehen mit `armed` auch an den Laptop.
- Was Nova am Handy braucht, steht in `Points.kt`, nachgesehen wird in `Checkup`, nur im Kern. Fällt etwas weg, reicht `ICore.hint()` den Satz an die Seite.
- Der Kern ist beim Laptop die Rolle `core`, die Seite die Rolle `view`. Sie reden nur über den Laptop miteinander, `ICore` sagt der Ansicht bloß, wer der Laptop ist und was am Handy fehlt.
- **Brücke:** Fragen der Seite tragen eine Nummer, und `MainActivity.act` beantwortet jede genau einmal (`Bridge.kt`, Gegenstück `windows/web/js/app.js`). Die Antwort geht immer an die Seite,
  die gefragt hat, denn nach dem Neuladen zählt die nächste wieder von vorn.
- **Freischalten:** Das Geheimnis für die MCP-Server gibt der Schlüsselspeicher nur nach Fingerabdruck oder PIN heraus. `Unlocker` schickt es selbst an den Laptop, und der zählt die zehn
  Minuten. Seite und Protokoll sehen es nie. Verschwindet die App, gilt die Frage als abgelehnt. Woran eine Bestätigung scheiterte, steht nur in `adb logcat -s Nova.Unlock`.
- **Herunterladen:** Der WebView selbst lädt nichts herunter, das tut `Downloads`. Jeder Abruf trägt den Schlüssel des Handys, deshalb nur, was `isNovaFile` in `:core` erlaubt. Andere Apps
  sehen die Datei erst, wenn sie ganz da ist.

## Regeln

- **Verbindung nur über den gemerkten Fingerabdruck** (`Trust.kt` im Kern, `PinnedWebClient` in der Ansicht). Kein Weg daran vorbei, auch nicht zum Testen.
- **Nie einen Socket an ein Netz binden** (`bindSocket`, `bindProcessToNetwork`, `Network.socketFactory`): Er ginge am VPN vorbei.
- `ACCESS_LOCAL_NETWORK` nicht anfordern, solange `targetSdk` 36 ist. Es ist auch ohne erreichbar.
- **Klassennamen von Diensten, Empfängern und Activitys nie umbenennen.** Android merkt sich den Assistenten, Wecker und Knöpfe unter dem Namen.
- Prüfhilfen nur in `src/debug`. `:app:dist` bricht ab, wenn eine davon im Alltags-Bau steckt. Was an die Stelle des Fingers tritt, liefert jede Bau-Art selbst (`StandIn.kt` in `src/debug`
  und `src/release`), darüber wacht `SourcesTest`.
- Kein `connectedAndroidTest` gegen die Alltags-App, es deinstalliert sie danach.
- R8 bleibt aus, sonst liefe beim Nutzer anderer Code als der geprüfte.
- Kotlin steckt seit AGP 9 im Android-Plugin, `org.jetbrains.kotlin.android` entfällt. Die Fassung bestimmt das Compose-Plugin im obersten `plugins`-Block.
- Kein `jvmToolchain`, kein Foojay-Plugin, sonst lädt Gradle unbemerkt ein zweites JDK.

## Fallen am Fold7

- **Zwei Displays:** Ein Bildschirmfoto braucht `screencap -d <Kennung>`, die Kennungen nennt `adb shell dumpsys SurfaceFlinger --display-id`. Ein schwarzes Bild kommt vom zugeklappten.
- Git Bash macht aus `/sdcard/…` einen Windows-Pfad: `MSYS_NO_PATHCONV=1` oder PowerShell. Bilder nie mit `>` aus der PowerShell speichern.
- **Test-Nova beenden heißt zuerst `adb reverse --remove tcp:8470`.** Klopft die App an einem geschlossenen Anschluss des Laptops an, hängt unter Windows der ganze adb-Server.
- **Einen Abriss stellt nur ein beendeter adb-Server nach**, `adb reverse --remove` lässt offene Verbindungen bestehen. Dafür einen eigenen nehmen (`ANDROID_ADB_SERVER_PORT=5039` vor jedem
  Aufruf) und nachsehen, ob sein Prozess wirklich weg ist. Nie `adb reconnect`: Danach fand der laufende adb-Server das Handy erst nach neuem Einstecken wieder.
- Solange Chrome oder ein Skript die Seite fernsteuert, hält der WebView den Bildschirm an. Wer das messen will, trennt sich vorher.
- **`cmd media_session dispatch play` startet ohne Gespräch die Musik-App des Nutzers.** Vorher in `dumpsys media_session` nachsehen, ob „Media button session“ Nova ist, sonst höchstens `pause`.
  Nova hält sie für eine Taste vom Headset, denn die Kennung der Shell liegt unter denen aller Apps. Eine von einer App darf nur stumm schalten, das prüft `RIVAL --es kind key`.
- In einem stillen Raum liefert das Mikrofon echte Nullen. Das ist die Sprachverarbeitung von Samsung, kein Fehler.
- `am crash` höchstens einmal in zwei Minuten, sonst startet Android die App eine halbe Stunde lang nicht mehr.
- `KEYCODE_SLEEP` sperrt das Handy, danach braucht es die PIN des Nutzers. Kein `adb reboot`.
- Fotos und `uiautomator` zeigen auch, was dem Nutzer gehört (Startbildschirm, Benachrichtigungen). Nur Fenster von Nova auswerten.
- Die Seite im WebView lässt sich in `.dev` wie in Chrome untersuchen: `adb forward tcp:9333 localabstract:webview_devtools_remote_<PID von :ui>`.
