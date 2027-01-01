# Lizenzen

Novas eigener Code steht unter der [MIT-Lizenz](LICENSE). Modelle, Stimmen und Pakete liegen **nicht** in diesem Repo. Du lädst sie beim Einrichten selbst, und für sie gelten ihre eigenen Bedingungen. Diese
Übersicht ist nach bestem Wissen zusammengestellt, Stand 1. Januar 2027. Im Zweifel gilt, was der Anbieter schreibt.

## Was im Repo liegt und nicht von mir stammt

| Datei | Herkunft | Lizenz |
|---|---|---|
| `windows/agent/gemma.jinja` | Chat-Vorlage von Gemma 4 (Google), geändert | Apache 2.0 |
| `windows/agent/muse.jinja` | Chat-Vorlage von Muse Glimmer 1.5, geändert | Apache 2.0 |
| `android/gradle/wrapper/gradle-wrapper.jar`, `gradlew`, `gradlew.bat` | Gradle | Apache 2.0 |
| `windows/tests/images/coffee*`, `chelsea_640.jpg` | Beispielbilder aus scikit-image | CC0 |
| `windows/tests/audio` | künstlich gesprochen mit der Piper-Stimme Thorsten, „Mhm“ mit einer Kartoffel-Stimme | CC0, „Mhm“ CC BY 4.0 (SebastianBodza) |

Die Melodien für Erinnerungen und Wecker berechnet `windows/agent/chimes.py` selbst, auch die Dateien in `android/app/src/main/res/raw`. `bildschirm.png` zeigt einen erfundenen Bildschirm.

## Modelle und Stimmen

| Was | Wofür | Lizenz |
|---|---|---|
| Gemma 4 26B-A4B | Sprachmodell | Apache 2.0 |
| Muse Glimmer 1.5 30B mit DFlash-2 | Sprachmodell | Apache 2.0 |
| Cohere Transcribe 2.0 | Spracherkennung | Apache 2.0 |
| SAVA | Satzende am Tonfall | Apache 2.0 |
| Silero VAD | Stimme erkennen | MIT |
| **Jette** ([Phonon-40m-de](https://huggingface.co/gradium/phonon-40m-de) von Gradium) | vorgegebene Stimme | **[CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/deed.de), nur nicht kommerziell**, nach Zustimmung bei Hugging Face |
| [Kartoffel-TinyVoca-Nano](https://huggingface.co/SebastianBodza/Kartoffel-TinyVoca-Nano) von SebastianBodza | zehn weitere Stimmen | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.de). Woher die Trainingsstimmen stammen, ist nicht dokumentiert |
| Piper Thorsten | Stimme | CC0 |
| Piper Kerstin | Stimme | siehe Modellkarte bei [Piper](https://huggingface.co/rhasspy/piper-voices) |

**Aufnahmen für Novas Laute gehören nicht zum Repo.** Meine sind mit Jette gesprochen und stehen damit unter CC BY-NC 4.0.

## Programme und Pakete

| Was | Lizenz |
|---|---|
| llama.cpp | MIT |
| **piper-tts** | **GPL-3.0 oder neuer** |
| soxr | LGPL-2.1 oder neuer |
| typst, trafilatura | Apache 2.0 |
| cryptography | Apache 2.0 oder BSD |
| ptts | MIT oder Apache 2.0 |
| mcp, markdown-it-py, onnxruntime, pydantic, python-docx, sounddevice, transcribe-cpp, winrt | MIT |
| httpx, lxml, numpy, segno, soundfile, starlette, uvicorn, websockets, xlsxwriter | BSD |
| pillow | MIT-CMU |
| chrome-devtools-mcp (Novas eigener Browser) | BSD. Was an fremden Paketen darin steckt, nennt seine Datei `THIRD_PARTY_NOTICES` |
| Kotlin, AndroidX, Jetpack Compose, OkHttp | Apache 2.0 |
| Code-Scanner der Google-Play-Dienste (nur App) | nicht quelloffen, es gelten Googles [Bedingungen](https://developers.google.com/ml-kit/terms) |

**Wer Nova weitergibt, achtet auf piper-tts:** Novas Code bleibt MIT. Ein fertiges Paket, das piper-tts enthält, muss als Ganzes die Bedingungen der GPL erfüllen. Dieses Repo enthält piper-tts nicht.
