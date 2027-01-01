"""Prueft den laufenden Agenten in ganzen Gespraechen, ohne echtes Mikrofon und ohne Lautsprecher.

    .venv/Scripts/python.exe -m tests.talk [szenario ...] [--port 8420] [--echo -30] [--noise -55] [--list]

Jedes Gespraech liegt danach in logs/talk, als WAV (links der Nutzer, rechts der Agent) und als JSONL mit allen Nachrichten.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import re
import statistics
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from agent.paths import LOGS, ROOT
from agent.settings import Settings

from .partner import NoAgent, Partner, Reply, TalkError, Utterance, sleep_until

ANSWER_SECONDS = 2.5
SILENCE_SECONDS = 1.2
SLOPE = 0.05  # Um so viele Sekunden darf die Antwortzeit je Runde hoechstens wachsen.
PICTURES = ROOT / "tests" / "images"
SERVER = "Testpartner"


def says(text: str, pattern: str) -> bool:
    return re.search(pattern, text.lower()) is not None


def quote(text: str) -> str:
    return f"„{text if len(text) <= 140 else text[:139] + '…'}“" if text else "nichts"


def seconds(value: float) -> str:
    return f"{value:.2f} s".replace(".", ",")


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool


@dataclass(frozen=True)
class Exchange:
    """Eine Frage und alles, was der Agent darauf gesagt hat."""

    said: Utterance
    understood: str
    frame: int | None
    answer: str
    latency: float | None  # None, wenn nichts zu hoeren war


@dataclass(frozen=True)
class Result:
    name: str
    checks: list[Check]
    latencies: list[float]
    seconds: float

    @property
    def failed(self) -> list[str]:
        return [check.name for check in self.checks if not check.ok]


class Run:
    """Ein laufendes Szenario: das Gespraech und was dabei geprueft wurde."""

    def __init__(self, user: Partner, show: Callable[[str], None]) -> None:
        self.user = user
        self.checks: list[Check] = []
        self.latencies: list[float] = []
        self._show = show

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.checks.append(Check(name, ok))
        self._show(f"  {'ok' if ok else 'FEHLER':<6}  {name}{': ' if detail else ''}{detail}")

    def note(self, text: str) -> None:
        self._show(f"  {'Info':<6}  {text}")

    async def ask(self, question: str, typed: bool = False) -> Exchange:
        """Fragt etwas und hoert sich die ganze Antwort an."""
        said = await (self.user.write(question) if typed else self.user.say(question))
        answer = await self.user.answer(said)
        heard = [reply.first_heard for reply in self.user.answers(said.start) if reply.first_heard]
        if heard:
            self.latencies.append(heard[0] - said.end)
        finals = self.user.messages("user_final", said.start)
        frame = finals[-1]["frame"] if finals else None
        return Exchange(said, self.understood(said.start), frame, answer, self.latencies[-1] if heard else None)

    def understood(self, after: float) -> str:
        """Was der Agent verstanden hat. Von einem fortgesetzten Satz zaehlt nur die letzte Fassung."""
        return " ".join({entry["turn"]: entry["text"] for entry in self.user.messages("user_final", after)}.values())

    async def long_answer(self, question: str, listen: float) -> Reply:
        """Bittet um etwas Laengeres und kehrt zurueck, wenn der Agent seit `listen` Sekunden spricht."""
        said = await self.user.say(question)
        audible = lambda: next((reply for reply in self.user.answers(said.start) if reply.first_heard), None)  # noqa: E731
        reply = await self.user.until(audible, "Eine hörbare Antwort", 60)
        self.latencies.append(reply.first_heard - said.end)
        await sleep_until(reply.first_heard + listen)
        if reply.final is not None and not reply.cut:
            raise TalkError(f"Die Antwort war für diese Prüfung zu kurz: {quote(reply.final)}")
        return reply

    async def hear(self, pattern: str, after: float, timeout: float) -> str:
        """Wartet hoechstens `timeout` Sekunden, bis der Agent etwas Passendes sagt. Liefert alles, was er seit `after` gesagt hat."""
        with contextlib.suppress(TalkError):
            await self.user.until(lambda: says(self.user.answer_text(after), pattern), "Die Ansage", timeout)
        await self.user.quiet()
        return self.user.answer_text(after)

    def check_stop(self, reply: Reply) -> None:
        silence = self.user.silence(reply)
        if silence is not None:
            detail = f"nach {seconds(silence)}, erlaubt sind {seconds(SILENCE_SECONDS)}"
        else:
            detail = "Die Antwort brach schon vorher ab" if reply.flushed else "Der Agent sprach weiter"
        self.check("Stille nach „Stopp“", silence is not None and silence <= SILENCE_SECONDS, detail)
        self.check("Abbruch gemeldet", reply.cut)


# --- Szenarien ------------------------------------------------------------------


async def frage(run: Run) -> None:
    """Eine einfache Frage bekommt schnell eine gesprochene Antwort."""
    talk = await run.ask("Wie viele Tage hat eine Woche?")
    run.check("Frage erkannt", says(talk.understood, "tage.*woche"), quote(talk.understood))
    run.check("Antwort richtig", says(talk.answer, r"sieben|\b7\b"), quote(talk.answer))
    run.check("Antwort hörbar", talk.latency is not None)
    if talk.latency is not None:
        run.check("Antwortzeit", talk.latency <= ANSWER_SECONDS, f"{seconds(talk.latency)}, erlaubt sind {seconds(ANSWER_SECONDS)}")
        for final in run.user.messages("user_final", talk.said.start):
            run.note(f"Satzende erkannt nach {seconds(final['at'] - talk.said.end)}")
        for stats in run.user.messages("stats", talk.said.start):
            run.note(f"Antwortzeit laut Agent {seconds(stats['reply_ms'] / 1000)}")


async def denkpause(run: Run) -> None:
    """Eine Denkpause nach „und“ beendet den Satz nicht."""
    talk = await run.ask("Ich möchte morgen nach Hamburg fahren und [pause 0.9] dort ein Museum besuchen.")
    finals = run.user.messages("user_final", talk.said.start)
    run.check("Agent wartet ab", not run.user.speaker.heard(talk.said.start, talk.said.end))
    run.check("Ein einziger Satz", len(finals) == 1, f"{len(finals)}-mal gemeldet")
    run.check("Beide Satzteile erkannt", says(talk.understood, "hamburg.*museum"), quote(talk.understood))


async def fortsetzen(run: Run) -> None:
    """Ein nachgeschobener Satz gehört noch zum ersten, solange keine Antwort zu hören war."""
    talk = await run.ask("Ich koche heute Abend für vier Gäste. [pause 0.35] Zwei davon essen kein Fleisch.")
    run.check("Kurze Lücke", _one_turn(run, talk.said, "gäste.*fleisch"), quote(talk.understood))

    user = run.user
    first = await user.say("Ich suche ein Geschenk für meinen Bruder.")
    await user.wait_for("user_final", first.start)
    second = await user.say("Er spielt gerne Schach.")
    await user.quiet()
    if any(first.start < (reply.first_heard or second.end) < second.start for reply in user.replies.values()):
        run.note("Nachsatz nach dem Satzende nicht prüfbar, die Antwort war schneller zu hören")
    else:
        run.check("Nachsatz nach dem Satzende", _one_turn(run, first, "bruder.*schach"), quote(run.understood(first.start)))
        run.check("Nur eine Antwort", len(user.answers(first.start)) == 1, quote(user.answer_text(first.start)))


def _one_turn(run: Run, said: Utterance, pattern: str) -> bool:
    """Steht beides in demselben Satz?"""
    finals = run.user.messages("user_final", said.start)
    return bool(finals) and says(finals[-1]["text"], pattern) and len({entry["turn"] for entry in finals}) == 1


async def mhm(run: Run) -> None:
    """„Mhm“ und „Ja, genau“ sind Zuhören und unterbrechen den Agenten nicht."""
    user = run.user
    reply = await run.long_answer("Erkläre mir bitte ausführlich, wie ein Regenbogen entsteht.", 2)
    first = await user.say("Mhm.")
    await asyncio.sleep(2.5)
    second = await user.say("Ja, genau.")
    await user.quiet()
    heard = [entry["text"] for entry in user.messages("backchannel", first.start)]
    run.check("Keine Unterbrechung", not reply.flushed)
    run.check("Zu Ende gesprochen", not reply.cut, f"{seconds(reply.last_heard - reply.first_heard)} lang")
    run.check("Antwort lang genug", reply.cut or reply.last_heard > second.end)
    run.check("Einwurf gemeldet", bool(heard), ", ".join(map(quote, heard)))
    run.check("Kein neuer Satz", not user.messages("user_final", first.start), quote(run.understood(first.start)))

    said = await user.say("Wie viele Tage hat eine Woche?")
    short = await user.until(lambda: next(iter(user.answers(said.start)), None), "Eine Antwort", 60)
    ending = lambda: short.final is not None or user.speaker.empty_at < time.perf_counter() + 0.4  # noqa: E731
    await user.until(ending, "Das Ende der Antwort", 60)
    await user.say("Mhm.")  # Die Antwort endet, waehrend der Einwurf noch laeuft.
    await user.quiet()
    run.check("Danach wieder normal laut", user.speaker.gain == 1, f"{user.speaker.gain * 100:.0f} %")


async def stopp(run: Run) -> None:
    """„Stopp“ wirkt sofort, und der Agent weiß, was davon zu hören war."""
    user = run.user
    reply = await run.long_answer("Erzähl mir bitte eine lange Geschichte über einen kleinen Drachen.", 3)
    await user.say("Stopp, warte mal.")
    await user.until(lambda: reply.final is not None, "Das Ende der Antwort", 120)
    run.check_stop(reply)
    shown, heard = len(reply.final or ""), reply.heard_characters()
    run.check("Text gekürzt", shown < len(reply.text.strip()), f"{shown} von {len(reply.text)} Zeichen")
    run.check("Text passt zum Gehörten", abs(shown - heard) <= max(40, heard // 10), f"{shown} Zeichen gemeldet, rund {heard} gehört")


async def themenwechsel(run: Run) -> None:
    """Eine neue Frage unterbricht die Antwort und wird selbst beantwortet."""
    user = run.user
    reply = await run.long_answer("Erzähl mir bitte ausführlich von der Geschichte der Stadt Hamburg.", 2.5)
    question = await user.say("Wie viel ist sieben mal acht?")
    await user.until(lambda: reply.final is not None, "Das Ende der Antwort", 120)
    run.check("Antwort abgebrochen", reply.cut)
    answer = await user.answer(question)
    understood = run.understood(question.start)
    run.check("Neue Frage erkannt", says(understood, "(sieben|7).*(acht|8)"), quote(understood))
    run.check("Neue Frage beantwortet", says(answer, "sechsundfünfzig|56"), quote(answer))


async def gedaechtnis(run: Run) -> None:
    """Name und Zahl sind zwei Runden später noch bekannt."""  # Nicht der eigene Name: Den kennt der Agent schon aus den Einstellungen.
    told = await run.ask("Mein Hund heißt Bruno und meine Lieblingszahl ist siebzehn.")
    await run.ask("Welche Farbe hat eine reife Banane?")
    await run.ask("Wie viele Beine hat eine Spinne?")
    talk = await run.ask("Wie heißt mein Hund und was ist meine Lieblingszahl?")
    run.check("Angaben verstanden", says(told.understood, "bruno.*(siebzehn|17)"), quote(told.understood))
    run.check("Name gemerkt", says(talk.answer, "bruno"), quote(talk.answer))
    run.check("Zahl gemerkt", says(talk.answer, "siebzehn|17"))


async def bild(run: Run) -> None:
    """Im Modus Vision sieht der Agent, was die Kamera gerade zeigt."""
    user = run.user
    table = await _look(run, PICTURES / "coffee_640.jpg", "Was steht hier auf dem Tisch?")
    animal = await _look(run, PICTURES / "chelsea_640.jpg", "Welches Tier siehst du jetzt?")
    await user.set_mode("voice")
    await asyncio.sleep(1)
    run.check("Tasse erkannt", says(table.answer, "tasse|kaffee|becher|cappuccino|espresso"), quote(table.answer))
    run.check("Katze erkannt", says(animal.answer, "katze|kater|kätzchen"), quote(animal.answer))
    shown = [user.frames.get(talk.frame) for talk in (table, animal)]
    run.check("Bildnummer gemeldet", None not in shown, f"{table.frame} und {animal.frame} von {len(user.frames)}")
    run.check("Aktuelles Bild benutzt", shown == ["coffee_640.jpg", "chelsea_640.jpg"], " und ".join(map(str, shown)))
    run.check("Kamera wieder aus", not user.messages("camera")[-1]["on"])


async def _look(run: Run, picture: Path, question: str) -> Exchange:
    """Haelt ein Bild vor die Kamera und fragt danach."""
    user = run.user
    user.picture = picture
    await user.set_mode("vision")
    await user.until(lambda: list(user.frames.values())[-3:] == [picture.name] * 3, "Die Anforderung von Kamerabildern", 15)
    return await run.ask(question)


async def werkzeug(run: Run) -> None:
    """Werkzeuge: Lesen geht sofort, Langes läuft im Hintergrund, Schreiben braucht Zustimmung."""
    user = run.user
    states = lambda: {entry["name"]: entry["state"] for news in user.messages("mcp")[-1:] for entry in news["servers"]}  # noqa: E731
    with tempfile.TemporaryDirectory() as folder:
        notes = Path(folder) / "notizen.txt"
        server = {"name": SERVER, "transport": "stdio", "command": sys.executable, "args": [str(ROOT / "tests" / "partner_server.py"), str(notes)]}
        await user.api("POST", "/api/mcp", {"server": server, "previous": SERVER})
        try:
            await user.until(lambda: states().get(SERVER) == "ready", "Der Testserver", 60)
            if others := [name for name, state in states().items() if state == "ready" and name != SERVER]:
                run.note(f"Auch verbunden sind {', '.join(others)}. Das Modell nimmt vielleicht deren Werkzeuge.")
            await user.set_mode("mcp")
            await _weather(run)
            await _report(run)
            await _notes(run, notes)
        finally:
            await user.api("DELETE", f"/api/mcp/{SERVER}")
        await asyncio.sleep(0.5)
        run.check("Server entfernt", SERVER not in states())


async def _weather(run: Run) -> None:
    talk = await run.ask("Wie ist das Wetter gerade in Hamburg?")
    used = [entry["title"] for entry in run.user.messages("tool", talk.said.start, server=SERVER, state="done")]
    run.check("Wetter über Werkzeug", "Wetter abfragen" in used, ", ".join(used) or "kein Aufruf")
    run.check("Wetter angesagt", says(talk.answer, "hagel|einunddreißig|31"), quote(talk.answer))


async def _report(run: Run) -> None:
    """Der Bericht dauert zwoelf Sekunden. Nach acht geht das Gespraech weiter."""
    user = run.user
    order = await user.say("Erstelle mir bitte den Quartalsbericht.")
    states = lambda: [entry["state"] for entry in user.messages("tool", order.start)]  # noqa: E731
    await user.until(lambda: {"background", "done", "error"} & set(states()), "Der Bericht", 60)
    run.check("Bericht im Hintergrund", "background" in states(), " → ".join(states()))
    await user.quiet()
    between = await run.ask("Wie viele Monate hat ein Jahr?")
    run.check("Zwischenfrage beantwortet", says(between.answer, r"zwölf|\b12\b"), quote(between.answer))
    told = await run.hear("dreiundvierzig|43|august", order.start, 30)
    run.check("Ergebnis angesagt", says(told, "dreiundvierzig|43|august"), quote(user.answer_text(between.said.end)))


async def _notes(run: Run, file: Path) -> None:
    """Geschrieben wird erst nach einem Ja."""
    stored = lambda: file.read_text(encoding="utf-8").split("\n")[:-1] if file.exists() else []  # noqa: E731
    asked = lambda talk: bool(run.user.messages("confirm", talk.said.start))  # noqa: E731
    flowers = await run.ask("Speichere bitte eine Notiz: Blumen gießen.")
    run.check("Rückfrage vor dem Schreiben", asked(flowers) and not stored(), quote(flowers.answer))
    yes = await run.ask("Ja, mach das.")
    run.check("„Ja“ führt aus", len(stored()) == 1 and says(stored()[0], "blumen"), f"{quote(yes.answer)}, gespeichert: {stored()}")
    before = len(stored())
    milk = await run.ask("Speichere bitte noch eine Notiz: Milch kaufen.")
    no = await run.ask("Nein.")
    run.check("„Nein“ führt nicht aus", asked(milk) and len(stored()) == before, f"{quote(no.answer)}, gespeichert: {stored()}")


async def tippen(run: Run) -> None:
    """Getippter Text wird genauso beantwortet wie gesprochener."""
    question = "Wie heißt die Hauptstadt von Frankreich?"
    talk = await run.ask(question, typed=True)
    finals = run.user.messages("user_final", talk.said.start, typed=True, text=question)
    run.check("Eingabe übernommen", len(finals) == 1, quote(talk.understood))
    run.check("Antwort richtig", says(talk.answer, "paris"), quote(talk.answer))
    run.check("Antwort hörbar", talk.latency is not None)


async def echo(run: Run) -> None:
    """Der Agent unterbricht sich nicht durch sein eigenes Echo, „Stopp“ wirkt trotzdem."""
    user = run.user
    level = -25 if user.microphone.echo_db is None else user.microphone.echo_db
    user.microphone.echo_db = level
    alone = await run.long_answer("Erzähl mir bitte eine lange Geschichte über einen alten Leuchtturm.", 8)
    await user.until(lambda: alone.final is not None, "Das Ende der Antwort", 120)
    user.microphone.echo_db = None  # Sonst antwortet er womoeglich endlos auf sich selbst.
    await user.quiet()
    imagined = [entry["text"] for kind in ("user_final", "backchannel") for entry in user.messages(kind, alone.began)]
    run.check("Unterbricht sich nicht selbst", not alone.flushed, f"{seconds(alone.last_heard - alone.first_heard)} lang bei {level:g} dB")
    run.check("Hört sich nicht selbst reden", not imagined, ", ".join(map(quote, imagined)))
    run.note(f"Ohne Grund leiser gestellt: {len(user.messages('duck', alone.began, on=True))}-mal")

    user.microphone.echo_db = level
    reply = await run.long_answer("Erzähl mir bitte eine lange Geschichte über einen kleinen Drachen.", 8)
    stop = await user.say("Stopp.")
    await user.until(lambda: reply.final is not None, "Das Ende der Antwort", 120)
    await user.quiet()
    run.check_stop(reply)
    understood = run.understood(stop.start)  # Mischt sich das Echo hinein, antwortet der Agent sich selbst.
    run.check("Nur „Stopp“ verstanden", not understood or (says(understood, "stop") and len(understood.split()) <= 3), quote(understood))


async def laerm(run: Run) -> None:
    """Rauschen allein ist kein Satz."""
    user = run.user
    usual, user.microphone.noise_db = user.microphone.noise_db, max(user.microphone.noise_db, -45)
    since = time.perf_counter()
    await asyncio.sleep(10)
    user.microphone.noise_db = usual
    run.check("Kein Satz aus Rauschen", not user.messages("user_final", since), quote(run.understood(since)))
    run.check("Agent bleibt still", not user.messages("agent_begin", since), quote(user.answer_text(since)))


QUESTIONS = (
    ("Wie viele Monate hat ein Jahr?", r"zwölf|\b12\b"),
    ("Was ist die Hauptstadt von Italien?", r"\brom\b"),
    ("Welche Farbe hat Gras?", "grün"),
    ("Wie viele Räder hat ein Fahrrad?", r"zwei|\b2\b"),
    ("Was ist das Gegenteil von heiß?", "kalt"),
    ("Welches Tier bellt?", "hund"),
    ("Wie viel ist drei plus vier?", r"sieben|\b7\b"),
    ("In welchem Land liegt Paris?", "frankreich"),
    ("Welcher Tag kommt nach Montag?", "dienstag"),
    ("Wie nennt man gefrorenes Wasser?", r"\beis\b"),
    ("Wie viele Minuten hat eine Stunde?", r"sechzig|\b60\b"),
    ("Welcher Planet ist der Sonne am nächsten?", "merkur"),
    ("Woraus macht man Käse?", "milch"),
    ("Welches Insekt macht Honig?", "biene"),
    ("Welche Jahreszeit kommt nach dem Winter?", "frühling|frühjahr"),
)


async def dauer(run: Run) -> None:
    """Fünfzehn kurze Runden am Stück, ohne langsamer zu werden."""
    right = 0
    for number, (question, pattern) in enumerate(QUESTIONS, 1):
        talk = await run.ask(question)
        fits = says(talk.answer, pattern)
        right += fits
        latency = "stumm" if talk.latency is None else seconds(talk.latency)
        run.note(f"{number:>2}. {latency}  {quote(talk.understood)} {quote(talk.answer)}{'' if fits else '  (unerwartet)'}")
    times = run.latencies
    run.check("Antworten richtig", right >= len(QUESTIONS) - 2, f"{right} von {len(QUESTIONS)}")
    run.check("Antworten hörbar", len(times) == len(QUESTIONS), f"{len(times)} von {len(QUESTIONS)}")
    if len(times) > 2:
        slope = float(np.polyfit(range(len(times)), times, 1)[0])
        run.check("Antwortzeit", max(times) <= ANSWER_SECONDS, f"Median {seconds(statistics.median(times))}, längste {seconds(max(times))}")
        run.check("Wird nicht langsamer", slope <= SLOPE, f"{slope * 1000:+.0f} ms je Runde, erlaubt sind {SLOPE * 1000:.0f}")


SCENARIOS: dict[str, Callable[[Run], Awaitable[None]]] = {
    scenario.__name__: scenario
    for scenario in (
        frage, denkpause, fortsetzen, mhm, stopp, themenwechsel, gedaechtnis, bild, werkzeug, tippen, echo, laerm, dauer,
    )
}  # fmt: skip


# --- Ausfuehren -------------------------------------------------------------------


async def play(
    name: str, port: int, *, echo_db: float | None = None, noise_db: float = -70.0, folder: Path = LOGS / "talk", show: Callable[[str], None] = print
) -> Result:
    """Fuehrt ein Szenario in einem eigenen Gespraech aus. Fehlt der Agent, kommt NoAgent."""
    begun = time.perf_counter()
    user = Partner(port, echo_db=echo_db, noise_db=noise_db)
    run = Run(user, show)
    trouble = []
    try:
        async with user:
            _note_settings(run)
            await SCENARIOS[name](run)
            await user.quiet()
            if user.speaker.gain < 1:
                trouble.append("Die Wiedergabe blieb leiser gestellt")
    except NoAgent:
        raise
    except TalkError as error:
        trouble.append(str(error))
    finally:
        if user.log:
            user.save(folder / name)
    trouble += dict.fromkeys(user.violations)
    run.check("Ablauf", not trouble, "; ".join(trouble))
    if user.lag > 0.1:
        run.note(f"Das Mikrofon kam bis zu {seconds(user.lag)} zu spät, der Rechner war überlastet")
    return Result(name, run.checks, run.latencies, time.perf_counter() - begun)


def _note_settings(run: Run) -> None:
    """Die Grenzwerte gelten fuer die ueblichen Einstellungen."""
    usual = Settings().model_dump(exclude={"mode", "voice"})
    other = [f"{name} = {run.user.settings[name]!r}" for name, value in usual.items() if run.user.settings.get(name, value) != value]
    if other:
        run.note(f"Abweichende Einstellungen: {', '.join(other)}")


def _table(results: list[Result]) -> str:
    lines = [f"{'Szenario':<14} {'Prüfungen':>9} {'Antwortzeit':>12} {'Dauer':>8}  Ergebnis"]
    for result in results:
        passed = f"{len(result.checks) - len(result.failed)}/{len(result.checks)}"
        latency = seconds(statistics.median(result.latencies)) if result.latencies else "–"
        verdict = f"FEHLER: {', '.join(result.failed)}" if result.failed else "bestanden"
        lines.append(f"{result.name:<14} {passed:>9} {latency:>12} {result.seconds:>6.0f} s  {verdict}")
    return "\n".join(lines)


async def _play_all(names: list[str], port: int, echo_db: float | None, noise_db: float) -> list[Result]:
    results = []
    for name in names:
        print(f"\n{name}: {SCENARIOS[name].__doc__}")
        results.append(await play(name, port, echo_db=echo_db, noise_db=noise_db))
    return results


def chosen(names: list[str], parser: argparse.ArgumentParser) -> list[str]:
    """Die genannten Szenarien, ohne Angabe alle."""
    if unknown := set(names) - set(SCENARIOS):
        parser.error(f"Unbekanntes Szenario: {', '.join(sorted(unknown))}. Zur Wahl stehen: {', '.join(SCENARIOS)}")
    return names or list(SCENARIOS)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    parser = argparse.ArgumentParser(prog="tests.talk", description="Prüft den laufenden Agenten in ganzen Gesprächen.")
    parser.add_argument("szenario", nargs="*", help="Namen der Szenarien, ohne Angabe alle")
    parser.add_argument("--port", type=int, default=8420, help="Port des Agenten")
    parser.add_argument("--echo", type=float, metavar="DB", help="Echo des Lautsprechers im Mikrofon, etwa -30")
    parser.add_argument("--noise", type=float, metavar="DB", default=-70.0, help="Grundrauschen in dBFS, etwa -55")
    parser.add_argument("--list", action="store_true", help="Szenarien auflisten")
    parser.add_argument("--verlauf-loeschen", action="store_true", help="auch einen vorhandenen Verlauf löschen")
    options = parser.parse_args()
    Partner.may_forget = options.verlauf_loeschen
    if options.list:
        print("\n".join(f"{name:<14} {scenario.__doc__}" for name, scenario in SCENARIOS.items()))
        return 0
    names = chosen(options.szenario, parser)
    try:
        results = asyncio.run(_play_all(names, options.port, options.echo, options.noise))
    except NoAgent as error:
        print(f"{error} Starte ihn zuerst.")
        return 1
    except KeyboardInterrupt:
        print("Abgebrochen.")
        return 1
    failed = [result for result in results if result.failed]
    print(f"\n{_table(results)}\n\n{len(results) - len(failed)} von {len(results)} Szenarien bestanden. Aufnahmen: {LOGS / 'talk'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
