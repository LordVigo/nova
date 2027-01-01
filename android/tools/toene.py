"""Rechnet Novas Melodien mit windows/agent/chimes.py und legt sie der App als Ogg bei. Danach klingt es am Handy wie am PC, auch ohne ihn.

Aufruf nach jeder Aenderung an den Toenen, aus dem Ordner des Repos: windows/.venv/Scripts/python.exe -X utf8 android/tools/toene.py
"""

import sys
from pathlib import Path

import soundfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "windows"))
from agent import chimes  # noqa: E402  (erst muss der Ordner windows im Suchpfad stehen)

RAW = ROOT / "android/app/src/main/res/raw"


def main() -> None:
    RAW.mkdir(parents=True, exist_ok=True)
    for name, sound in [(name, chimes.signal(name)) for name in chimes.SIGNALS] + [(name, chimes.melody(name)) for name in chimes.MELODIES]:
        path = RAW / f"nova_{name}.ogg"
        with soundfile.SoundFile(path, "w", chimes.RATE, 1, format="OGG", subtype="VORBIS") as file:
            for begin in range(0, len(sound), chimes.RATE):  # Eine ganze Melodie auf einmal bringt libsndfile zum Absturz.
                file.write(sound[begin : begin + chimes.RATE])
        heard, rate = soundfile.read(path)
        peaks = f"Spitze {abs(heard).max():.2f}, gerechnet {abs(sound).max():.2f}"
        print(f"{path.name}: {len(heard) / rate:.2f} s, {rate} Hz, {peaks}, {path.stat().st_size / 1000:.0f} kB")


if __name__ == "__main__":
    main()
