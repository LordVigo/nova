"""Die Stimme und die Laute ohne Modelle: eine falsche Jette, ihr Ersatz, Pausen und der schnelle Anfang.

    .venv/Scripts/python.exe -X utf8 -m unittest tests.test_voice
"""

from __future__ import annotations

import asyncio
import time
import unittest
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import numpy as np
import soxr

from agent import sounds, tts
from agent.reply import Reply
from agent.sounds import Moment, Sounds, only_a_figure, wants_tale
from agent.speakable import speakable
from agent.tts import EVEN, JETTE, RATE, SUBSTITUTE, Flow, Speaker

from . import fake_sounds

TEXT = "Das ist ein ganz gewöhnlicher Satz, und er ist lang genug."  # Erwartet werden 3,4 s.


def voiced(seconds: float, silence: float = 0.6, rate: int = 24000) -> np.ndarray:
    """Ein Ton, der wie Jette sofort beginnt und mit Stille endet"""
    time = np.arange(round(seconds * rate)) / rate
    return np.concatenate([(0.3 * np.sin(2 * np.pi * 220 * time + 1)).astype(np.float32), np.zeros(round(silence * rate), np.float32)])


class Jette:
    """Liefert der Reihe nach, was die Schritte sagen: Ton, oder ein Fehler nach so vielen Haeppchen."""

    rate = 24000

    def __init__(self, *steps: np.ndarray | int, slow: float = 0) -> None:
        self.steps, self.slow, self.seeds, self.texts, self.closed, self.given = list(steps), slow, [], [], 0, 0

    def stream(self, text: str, seed: int) -> Iterator[np.ndarray]:
        self.texts.append(text)
        self.seeds.append(seed)
        step = self.steps.pop(0) if self.steps else voiced(3)
        sound, fails = (voiced(3), step) if isinstance(step, int) else (step, None)
        try:
            for number, at in enumerate(range(0, len(sound), 1920)):
                if number == fails:
                    raise RuntimeError("Ausfall")
                time.sleep(self.slow)
                self.given += 1
                yield sound[at : at + 1920]
        finally:
            self.closed += 1


class Substitute:
    """f01: immer dieselbe Sekunde"""

    rate = 24000

    def __init__(self) -> None:
        self.texts: list[str] = []

    def speak(self, text: str, voice: str, speed: float) -> np.ndarray:
        self.texts.append(text)
        return voiced(1, 0)


class Voice(unittest.IsolatedAsyncioTestCase):
    def speaker(self, *steps: np.ndarray | int, **more: Any) -> Speaker:
        self.told: list[str] = []
        speaker = Speaker(self.told.append)
        self.jette, self.f01 = Jette(*steps, **more), Substitute()
        speaker._engines, speaker._gain = {"phonon": self.jette, "kartoffel": self.f01}, {SUBSTITUTE: 1.0}
        self.enterContext(patch.object(tts.log, "warning"))
        return speaker

    async def test_the_usual_speed_leaves_her_as_she_is(self) -> None:
        sound = voiced(3)
        heard = await self.speaker(sound).say(TEXT, JETTE, EVEN)
        kept = tts.soft_trim(sound, 24000)
        self.assertAlmostEqual(len(kept) / 24000, 3.1, 2)  # 0,1 s Ausklang
        self.assertTrue(np.array_equal(heard, tts._pcm(soxr.resample(kept * np.float32(0.98), 24000, RATE))))

    async def test_other_speeds_stretch_her(self) -> None:
        usual = len(await self.speaker().say(TEXT, JETTE, EVEN))
        for speed, factor in ((0.8, 1.375), (1.3, 0.846)):
            sound = await self.speaker().say(TEXT, JETTE, speed)
            self.assertAlmostEqual(len(sound) / usual, factor, 2)
            tone = np.abs(np.fft.rfft(sound[RATE // 2 : RATE // 2 + RATE]))  # Eine Sekunde: Der staerkste Ton steht in Hertz da.
            self.assertAlmostEqual(int(np.argmax(tone)), 220, delta=8)

    async def test_a_failure_is_tried_again_with_another_seed(self) -> None:
        for bad in (2, voiced(0.5), voiced(20)):  # Ein Fehler, verschluckt, redet weiter
            speaker = self.speaker(bad)
            sound = await speaker.say(TEXT, JETTE, EVEN)
            self.assertAlmostEqual(len(sound) / RATE, 3.1, 2)
            self.assertEqual((len(set(self.jette.seeds)), self.f01.texts, self.told, self.jette.closed), (2, [], [], 2))

    async def test_after_two_failures_f01_speaks_this_piece(self) -> None:
        speaker = self.speaker(1, voiced(0.2), voiced(3), 1, 1)
        for length in (1.0, 3.1, 1.0):  # Dazwischen gelang eines, das Zaehlen beginnt also von vorn.
            self.assertAlmostEqual(len(await speaker.say(TEXT, JETTE, EVEN)) / RATE, length, 2)
        self.assertEqual((len(self.f01.texts), speaker.lost, self.told), (2, "", []))

    async def test_two_failed_pieces_in_a_row_end_it_with_one_notice(self) -> None:
        speaker = self.speaker(1, 1, 1, 1)
        for _ in range(4):
            self.assertAlmostEqual(len(await speaker.say(TEXT, JETTE, EVEN)) / RATE, 1, 2)
        self.assertEqual((len(self.jette.seeds), len(self.f01.texts), len(self.told)), (4, 4, 1))
        self.assertIn("f01", self.told[0])
        self.assertIsNone(speaker.begin(TEXT, JETTE, EVEN))

    async def test_without_her_files_f01_speaks(self) -> None:
        speaker = self.speaker()
        del speaker._engines["phonon"]
        with patch.object(tts, "_Phonon", side_effect=ImportError("ptts")), patch.object(tts.log, "exception"):
            await speaker.prepare(JETTE)
            self.assertEqual(self.told, [])  # Beim Programmstart saehe den Hinweis niemand.
            for _ in range(2):
                self.assertAlmostEqual(len(await speaker.say(TEXT, JETTE, EVEN)) / RATE, 1, 2)
        self.assertEqual(len(self.told), 1)

    async def test_an_abort_frees_the_thread_at_once(self) -> None:
        speaker = self.speaker(slow=0.01)
        for begin in (lambda: asyncio.create_task(speaker.say(TEXT, JETTE, EVEN)), lambda: speaker.begin(TEXT, JETTE, EVEN)):
            self.jette.given = 0
            work = begin()
            await asyncio.sleep(0.05)
            begun = time.perf_counter()
            work.cancel() if isinstance(work, asyncio.Task) else work.stop()
            await speaker.prepare(SUBSTITUTE)
            self.assertLess(time.perf_counter() - begun, 0.06)
            self.assertLess(self.jette.given, 15)  # Von 45
        self.assertEqual(self.jette.closed, 2)

    def test_what_she_gets_to_read(self) -> None:
        for text, wanted in (
            ("Das liegt in den Dokumenten,", "Das liegt in den Dokumenten,"), ("Wir sehen uns am 3. Oktober.", "Wir sehen uns am dritten Oktober."),
            ("Heute ist der 1. Januar.", "Heute ist der erste Januar."), ("Vom 24. Dezember bis zum 31. Dezember.", "Vom vierundzwanzigsten Dezember bis zum einunddreißigsten Dezember."),
            ("Dienstag, 5. Januar.", "Dienstag, fünfter Januar."), ("Er kam auf den 3. Platz.", "Er kam auf den 3. Platz."), ("Um 8 Uhr 20.", "Um 8 Uhr 20."),
            ("Am 24. und 25. Dezember.", "Am vierundzwanzigsten und fünfundzwanzigsten Dezember."), ("Vom 3. bis 5. Mai.", "Vom dritten bis fünften Mai."),
            ("Vom 3. bis zum 5. Mai.", "Vom dritten bis zum fünften Mai."), ("Ab 1. April.", "Ab ersten April."), ("Seit 2. Mai.", "Seit zweiten Mai."), ("Bis 5. Mai.", "Bis fünften Mai."),
            ("Der 24. und 25. Dezember.", "Der vierundzwanzigste und fünfundzwanzigste Dezember."), ("Am 24., 25. und 26. Dezember.", "Am vierundzwanzigsten, fünfundzwanzigsten und sechsundzwanzigsten Dezember."),
            ("Dienstag, 5. und 6. Januar.", "Dienstag, fünfter und sechster Januar."),
            ("Am 24. Dezember und 1. Januar.", "Am vierundzwanzigsten Dezember und ersten Januar."), ("Vom 24. Dezember 2026 bis 6. Januar 2027.", "Vom vierundzwanzigsten Dezember 2026 bis sechsten Januar 2027."),
            ("Heute ist der 1. Januar und am 2. Januar geht es weiter.", "Heute ist der erste Januar und am zweiten Januar geht es weiter."),
        ):  # fmt: skip
            self.assertEqual(tts._for_jette(speakable(text)), wanted)

    def test_endless_text_takes_no_time(self) -> None:
        begun = time.perf_counter()
        tts._ordinals("am 24., 25. und " * 1500)
        tts._ordinals("1. Mai, " * 3000)
        self.assertLess(time.perf_counter() - begun, 0.5)

    def test_spelling_takes_its_time(self) -> None:
        """Jette braucht fuer das Alphabet rund 10 Sekunden. Fuer „sie redet weiter“ muss darueber deutlich Platz sein."""
        for text, seconds in (("A, B, C, D, E, F, G, H, I, J, K, L, M, N, O, P, Q, R, S, T, U, V, W, X, Y, Z.", 10.0), ("R, H, Y, T, H, M, U, S.", 3.0)):
            self.assertGreater(tts._expected(text)[1], 1.5 * seconds, text)
        self.assertLess(tts._expected("Das ist ein ganz normaler Satz.")[1], 6)

    def test_dashes(self) -> None:
        for text, wanted in (("Von 10 – 12 Uhr", "Von 10 bis 12 Uhr"), ("10–12 Leute", "10 bis 12 Leute"), ("Das ist gut –", "Das ist gut,"), ("Gut – sehr gut.", "Gut, sehr gut."), ("E-Mail", "E-Mail")):
            self.assertEqual(speakable(text), wanted)

    def test_pauses(self) -> None:
        for text, seconds in (("Ja.", 0.35), ("Wirklich? ", 0.35), ("Das ist gut –", 0.12), ("Also,", 0.12), ("und dann", 0), ("…", 0)):
            for speed in (1.1, 0.8):
                found = {tts.pause(text, speed) * speed / 1.1 for _ in range(50)}
                self.assertTrue(all(0.8 * seconds <= value <= 1.2 * seconds + 1e-9 for value in found), text)
                self.assertEqual(len(found) > 1, seconds > 0)

    # --- Der schnelle Anfang

    async def parts(self, flow: Flow) -> list[np.ndarray]:
        found, done = [], False
        while not done:
            sound, done = await flow.take()
            found.append(sound)
        return found

    async def test_beginning_and_rest_are_the_same_sound_as_the_whole(self) -> None:
        for gap in (0, 9600):  # Auch mit einer Pause mittendrin
            sound = np.concatenate([voiced(0.5, 0), np.zeros(gap, np.float32), voiced(2.5)])
            whole = await self.speaker(sound).say(TEXT, JETTE, EVEN)
            parts = await self.parts(self.speaker(sound, slow=0.002).begin(TEXT, JETTE, EVEN))
            self.assertGreater(len(parts), 3)
            self.assertGreaterEqual(len(parts[0]), RATE * 0.2)
            self.assertTrue(np.array_equal(np.concatenate(parts), whole))

    async def test_nothing_after_the_last_sound_goes_out_early(self) -> None:
        """Was nach dem Anfang kommt, koennte nur noch Stille sein. Dann gehoert der weiche Ausklang dorthin."""
        flow = self.speaker(voiced(0.8, 1), slow=0.005).begin("Ja, das stimmt.", JETTE, EVEN)
        *early, rest = await self.parts(flow)
        self.assertLess(sum(map(len, early)) / RATE, 0.8)
        self.assertEqual(round((sum(map(len, early)) + len(rest)) / RATE, 2), 0.9)

    async def test_short_pieces_come_whole(self) -> None:
        [sound] = await self.parts(self.speaker(voiced(0.2, 1)).begin("Hm.", JETTE, EVEN))
        self.assertAlmostEqual(len(sound) / RATE, 0.3, 2)

    async def test_what_is_out_is_not_repeated(self) -> None:
        speaker = self.speaker(20, 1, 1)
        sound = np.concatenate(await self.parts(speaker.begin(TEXT, JETTE, EVEN)))
        self.assertAlmostEqual(len(sound) / RATE, 1.6, 1)
        self.assertEqual((len(self.jette.seeds), self.f01.texts), (1, []))
        self.assertAlmostEqual(len(np.concatenate(await self.parts(speaker.begin(TEXT, JETTE, EVEN)))) / RATE, 1, 2)
        await asyncio.sleep(0)
        self.assertEqual((len(self.jette.seeds), len(self.f01.texts), len(self.told)), (3, 1, 1))  # Davor war noch nichts hinaus.

    async def test_only_she_begins_early_and_only_unstretched(self) -> None:
        speaker = self.speaker()
        for text, voice, speed in ((TEXT, SUBSTITUTE, EVEN), (TEXT, JETTE, 1.0), ("…", JETTE, EVEN)):
            self.assertIsNone(speaker.begin(text, voice, speed))
        with patch.object(tts, "QUICK_START", False):
            self.assertIsNone(speaker.begin(TEXT, JETTE, EVEN))


class Rules(unittest.TestCase):
    """Welcher Laut wann passt, ohne Ton und ohne Modell"""

    def setUp(self) -> None:
        self.sounds, self.now = Sounds(), 1000.0

    def answer(self, said: str, answer: str = "Das glaube ich dir.", before: str = "", after: float = 30, **more: Any) -> tuple[str, str, str]:
        """Eine Antwort, die auch zu hoeren ist. `after`: so viele Sekunden nach der letzten"""
        self.now += after
        choice = self.sounds.choose(Moment(said, before, self.now - 0.8, **{"solemn": False} | more), answer, self.now)
        self.sounds.count(choice.sound, self.now)
        return tuple(choice)[:3]

    def test_she_laughs_along_when_he_ends_with_a_laugh(self) -> None:
        for said in ("Das war ja was, haha", "Der fiel einfach um, ha ha ha!", "Hihi.", "So ein Quatsch, hehehe…", "Ach komm, Haha! 😂"):
            self.setUp()
            self.assertEqual(self.answer(said), ("glucksen", "Das glaube ich dir.", "Das glaube ich dir."), said)
        for said in ("Haha, stimmt. Wie spät ist es?", "Aha", "Ein Hahn", "ha", "Aha, ha.", "Ich war im Krankenhaus, haha", "Oh, ha."):
            self.setUp()
            self.assertEqual(self.answer(said)[0], "", said)

    def test_laughs_take_turns_and_keep_their_distance(self) -> None:
        joke = "Das war ja was, haha"
        self.assertEqual(self.answer(joke)[0], "glucksen")
        self.assertEqual(self.answer(joke, after=60)[0], "")
        self.assertEqual(self.answer("Na gut.", after=60)[0], "")
        self.assertEqual(self.answer(joke, after=61)[0], "lachen")
        self.assertEqual(self.answer(joke, after=500)[0], "")  # Dazwischen lag noch keine Antwort.
        self.answer("Na gut.")
        self.assertEqual(self.answer(joke)[0], "glucksen")

    def test_a_late_laugh_is_none(self) -> None:
        moment = Moment("Das war ja was, haha", "", self.now, solemn=False)
        choice = self.sounds.choose(moment, "Ja.", self.now + 1.9)
        self.assertEqual((choice.sound, choice.until), ("glucksen", self.now + 2))
        self.assertEqual(self.sounds.choose(moment, "Ja.", self.now + 2.1).sound, "")

    def test_choosing_alone_changes_nothing(self) -> None:
        """Die meisten heimlichen Antworten werden verworfen."""
        moment = Moment("Erzähl mir eine Geschichte, haha", "", self.now, solemn=False)
        self.assertEqual({self.sounds.choose(moment, "Hm, gut.", self.now).sound for _ in range(5)}, {"glucksen"})
        self.assertEqual({self.sounds.choose(Moment("Und?", solemn=False), "Hm, gut.", self.now).sound for _ in range(5)}, {"hm"})

    def test_a_recording_takes_the_place_of_the_word(self) -> None:
        self.assertEqual(self.answer("Wird es regnen?", "Hm, da bin ich nicht sicher."), ("hm", "Hm, da bin ich nicht sicher.", "Da bin ich nicht sicher."))
        self.assertEqual(self.answer("Und jetzt?", "Hm, schwer zu sagen."), ("", "Schwer zu sagen.", "Schwer zu sagen."))
        for answer, sound in {"Hmm… mal sehen.": "hm", "Tja – so ist das.": "tja", "Ach so! Dann gut.": "achso", "Puh, viel Arbeit.": "seufzen", "Uff. Na dann.": "seufzen"}.items():
            self.setUp()
            self.assertEqual(self.answer("Und?", answer)[:2], (sound, answer), answer)
        for answer in ("Ach so ist das gemeint.", "Hmpf, nein.", "Tja nun.", "Ach, schön."):
            self.setUp()
            self.assertEqual(self.answer("Und?", answer), ("", answer, answer))

    def test_musing_stays_rare(self) -> None:
        answers = ["Hm, gut.", "Tja, nein.", "Ja.", "Ja.", "Tja, schade.", "Ja.", "Hm, gut.", "Hm, gut.", "Hm, gut."]
        self.assertEqual([self.answer("Und?", answer)[0] for answer in answers], ["hm", "", "", "", "tja", "", "", "", "hm"])

    def test_haha_only_if_he_laughed(self) -> None:
        self.assertEqual(self.answer("Ich koche heute.", "Haha, gute Idee."), ("", "Gute Idee.", "Gute Idee."))
        self.assertEqual(self.answer("Das war ja was, haha", "Haha, stimmt."), ("glucksen", "Stimmt.", "Stimmt."))  # Nie zwei Laute
        self.assertEqual(self.answer("Und dann fiel er um, haha", "Haha, der Arme."), ("haha", "Haha, der Arme.", "Der Arme."))
        self.assertEqual(self.answer("Ja, wirklich.", "Haha, herrlich.", before="Und dann fiel er um, haha"), ("haha", "Haha, herrlich.", "Herrlich."))
        self.assertEqual(self.answer("Ja, wirklich.", "Haha, herrlich.", cheerful=True)[0], "haha")
        self.assertEqual(self.answer("Ja, wirklich.", "Haha, herrlich.")[0], "")

    def test_nothing_but_the_word(self) -> None:
        """Faellt das ganze erste Stueck weg, entscheidet das naechste."""
        self.assertEqual(self.sounds.choose(Moment("Erzähl mir einen Witz.", solemn=False), "Hm. ", self.now)[:3], ("", "", ""))
        self.assertEqual(self.sounds.choose(Moment("Und dann, haha", "", self.now, solemn=False), "Haha! ", self.now)[:3], ("glucksen", "Haha! ", ""))
        self.assertEqual(self.sounds.choose(Moment("Und dann?", "", self.now, solemn=False), "Haha! ", self.now)[:3], ("", "", ""))

    def test_she_clears_her_throat_before_a_story(self) -> None:
        self.assertEqual(self.answer("Erzähl mir eine Geschichte.", "Es war einmal ein Bär.")[0], "raeuspern")
        self.assertEqual(self.answer("Und noch eine Geschichte, erzähl mir eine.", "Es war einmal ein Wolf.")[0], "")
        self.assertEqual(self.answer("Kennst du einen Witz?", "Kommt ein Pferd in die Bar.", after=1800)[0], "raeuspern")
        for said in (
            "Erzähl mir bitte ein kurzes Märchen.", "Kannst du mir eine Gutenachtgeschichte erzählen?", "Lies mir den Text vor.", "Kannst du mir das vorlesen?",
            "Erzähl mir noch einen Witz!", "Okay. Erzähl mir eine kurze Geschichte über einen Fuchs.", "Ich möchte eine Geschichte hören.", "Hast du einen Witz auf Lager?",
            "Kannst du mir die Geschichte mit dem Hund erzählen?", "Hast du für die Kinder eine Geschichte?", "Kennst du noch einen guten Witz?",
        ):  # fmt: skip
            self.assertTrue(wants_tale(said), said)
        for said in (
            "Ich erzähle dir einen Witz.", "Erzähl mir etwas über die Geschichte Roms.", "Das ist eine lange Geschichte.", "Erzähl mir bloß keinen Witz.",
            "Hast du einen Witz gemacht?", "Erzähl mir von deinem Tag.", "Stell dir vor, es regnet.", "Soll ich dir eine Geschichte vorlesen?", "Lies die Datei.",
            "Weißt du, wie die Geschichte ausging?", "Hast du die Geschichte verstanden?", "Kennst du die Geschichte von Hannibal?", "Weißt du noch die Geschichte mit dem Hund?", "Kennst du den alten Witz?",
        ):  # fmt: skip
            self.assertFalse(wants_tale(said), said)

    def test_never_when_it_would_hurt(self) -> None:
        for said in ("Mein Opa ist gestorben, haha", "Ich habe Angst, haha", "Nach der Trennung, haha", "Der hat mir gekündigt, hihi"):
            self.assertEqual(self.answer(said), ("", "Das glaube ich dir.", "Das glaube ich dir."), said)
            self.assertEqual(self.answer("Na ja, haha", before=said)[0], "", said)
        self.assertEqual(self.answer("Ich muss zur Beerdigung.", "Puh, das ist schwer."), ("", "Das ist schwer.", "Das ist schwer."))
        joke = "Das war ja was, haha"
        for answer in ("Das tut mir leid, da ging etwas schief.", "Entschuldige, das war falsch.", "Leider klappt das nicht.", "Es ist 14 Uhr 30.", "Siebenundvierzig.", "Am 3. Mai."):
            self.assertEqual(self.answer(joke, answer), ("", answer, answer), answer)
        self.assertEqual(self.answer(joke, "Hm, gut.", solemn=True), ("", "Gut.", "Gut."))
        self.assertEqual(self.answer(joke)[0], "glucksen")  # Bis hierhin war nichts zu hoeren.

    def test_only_a_figure(self) -> None:
        for text in ("42.", "Das sind 3,5 Kilometer.", "Heute ist Freitag, der 1. Januar.", "Es ist halb acht.", "Zweihundertdrei."):
            self.assertTrue(only_a_figure(text), text)
        for text in ("Das ist schön.", "Es ist 14 Uhr, also Zeit für Kaffee.", "Genau.", "Die 42 ist die Antwort auf alles.", ""):
            self.assertFalse(only_a_figure(text), text)


class Answer(unittest.IsolatedAsyncioTestCase):
    """Wie eine Antwort ihre Stuecke zusammensetzt"""

    def reply(self, seconds: float = 0.01, *, parts: bool = False, pause: float = 0.35) -> Reply:
        self.sent: list[dict[str, Any]] = []
        self.flows: list[Flow] = []

        async def say(text: str) -> np.ndarray:
            return np.full(round(seconds * RATE), 1, np.int16)

        def begin(text: str) -> Flow:
            self.flows.append(Flow())
            return self.flows[-1]

        more = {"begin": begin} if parts else {}
        return Reply(7, 3, lambda message, sound: self.sent.append(message), say, pause=lambda _: pause, **more)

    def sounds(self) -> list[tuple[int, int, float]]:
        return [(message["from"], message["to"], round(message["samples"] / RATE, 2)) for message in self.sent if message["type"] == "agent_audio"]

    async def test_a_pause_comes_before_the_next_piece_and_never_at_the_end(self) -> None:
        reply = self.reply()
        reply.write("Eins ist da. Zwei auch.")
        reply.close()
        reply.release()
        await asyncio.sleep(0.02)
        self.assertEqual(self.sounds(), [(0, 12, 0.01), (12, 12, 0.35), (12, 23, 0.01)])
        reply.on_played(reply.samples)
        self.assertTrue(reply.over.is_set())

    async def test_time_that_has_passed_is_no_extra_pause(self) -> None:
        reply = self.reply()
        reply.write("Moment, ich sehe nach.", whole=True)
        reply.release()
        await asyncio.sleep(0.02)
        reply.on_played(reply.samples)
        await asyncio.sleep(0.15)
        reply.write(" Morgen regnet es.", whole=True)
        await asyncio.sleep(0.02)
        self.assertAlmostEqual(self.sounds()[1][2], 0.2, delta=0.06)
        reply.on_played(reply.samples)
        await asyncio.sleep(0.4)
        reply.write(" Ja.", whole=True)
        await asyncio.sleep(0.02)
        self.assertEqual(len(self.sounds()), 4)
        reply.stop()

    async def test_a_question_is_known_in_the_pause_after_it(self) -> None:
        reply = self.reply(1.0)
        reply.write("Soll ich das machen? Ich kann es auch lassen.")
        reply.close()
        reply.release()
        await asyncio.sleep(0.02)
        for played, asked in ((0.1, True), (0.9, True), (1.05, True), (1.3, True), (1.4, False), (2, False)):
            reply.on_played(int(played * RATE))
            self.assertEqual(reply.asked(), asked, played)

    async def test_the_rest_follows_when_the_sound_runs_low(self) -> None:
        reply = self.reply(parts=True)
        reply.write("Das ist ein langer Satz mit vielen Wörtern.", whole=True)
        reply.close()
        reply.release()
        begun = time.perf_counter()
        [flow] = self.flows or (await asyncio.sleep(0.01), self.flows)[1]
        flow._put(np.ones(int(0.4 * RATE), np.int16), False)
        await asyncio.sleep(0.01)
        self.assertEqual(self.sounds(), [(0, 8, 0.4)])  # 0,4 s sind 7 Zeichen, also „Das ist“.
        flow._put(np.ones(RATE, np.int16), False)
        while len(self.sounds()) < 2:
            await asyncio.sleep(0.005)
        self.assertAlmostEqual(time.perf_counter() - begun, 0.15, delta=0.08)  # Da sind noch 0,25 s uebrig.
        flow._put(np.ones(RATE, np.int16), True)
        await asyncio.sleep(0.01)
        self.assertEqual(self.sounds(), [(0, 8, 0.4), (8, 24, 1.0), (24, 43, 1.0)])
        self.assertTrue(reply.complete)

    async def test_an_interrupted_beginning_leaves_only_what_was_heard(self) -> None:
        reply = self.reply(parts=True)
        reply.write("Ich glaube, das wird ein sehr schöner Tag.", whole=True)
        reply.release()
        await asyncio.sleep(0.01)
        self.flows[0]._put(np.ones(RATE, np.int16), False)
        await asyncio.sleep(0.01)
        for played, heard in ((0.1, ""), (0.6, "Ich"), (0.9, "Ich glaube,"), (1.0, "Ich glaube, das")):
            reply.on_played(int(played * RATE))
            self.assertEqual(reply.heard(), heard, played)
        reply.stop()
        await asyncio.sleep(0.01)
        self.assertTrue(self.flows[0].gone.is_set())
        self.assertEqual(reply.heard(), "Ich glaube, das")

    async def test_with_enough_sound_ahead_pieces_come_whole(self) -> None:
        reply = self.reply(2.0, parts=True)
        reply.write("Eins ist da.", whole=True)
        await asyncio.sleep(0.01)
        self.flows[0]._put(np.ones(2 * RATE, np.int16), True)
        reply.write(" Zwei auch.", whole=True)
        await asyncio.sleep(0.01)
        self.assertEqual((len(self.flows), len(reply._pieces)), (1, 3))
        reply.stop()

    async def test_a_sound_has_no_text(self) -> None:
        reply = self.reply(1.0)
        reply.utter("hm", np.ones(RATE // 2, np.int16))
        reply.write("Hm, da bin ich nicht sicher.", whole=True, spoken="Da bin ich nicht sicher.")
        reply.close()
        reply.release()
        await asyncio.sleep(0.02)
        self.assertEqual(self.sounds(), [(0, 0, 0.5), (0, 28, 1.0)])
        reply.on_played(RATE // 2)
        self.assertEqual((reply.heard(), reply.shown(), reply.heard_words), ("", "", 0))
        reply.on_played(RATE)
        self.assertEqual((reply.heard(), reply.heard_words), ("Hm, da bin ich", 0.5))
        self.assertGreater(reply.sound_lately(1.0).max(), 0)  # Die Echo-Pruefung kennt den Laut.

    async def test_a_sound_that_comes_too_late_is_left_out(self) -> None:
        reply = self.reply(1.0)
        reply.utter("glucksen", np.ones(RATE, np.int16), asyncio.get_running_loop().time() + 0.03)
        reply.write("Das glaube ich dir. Und dann?")
        reply.close()
        await asyncio.sleep(0.05)
        self.assertEqual(len(reply._pieces), 4)
        reply.release()
        self.assertEqual((reply.uttered, self.sounds()), ("", [(0, 19, 1.0), (19, 19, 0.35), (19, 29, 1.0)]))
        self.assertEqual([message["start"] for message in self.sent if message["type"] == "agent_audio"], [0, RATE, RATE + int(0.35 * RATE)])
        reply.on_played(reply.samples)
        self.assertTrue(reply.over.is_set())

    async def test_recordings_end_with_the_same_rest(self) -> None:
        fake_sounds.lend(self)
        self.assertEqual(sorted(sounds.NAMES), ["achso", "glucksen", "haha", "hm", "lachen", "raeuspern", "seufzen", "tja"])
        self.assertTrue(tts.has_recordings())
        for name in sounds.NAMES:
            sound = tts.recording(name)
            after = (len(sound) - 1 - tts._edges(sound / 32768)[1]) / RATE
            self.assertAlmostEqual(after, 0.22, 3, name)

    async def test_without_usable_recordings_there_are_no_sounds(self) -> None:
        (fake_sounds.lend(self) / "tja.wav").unlink()
        self.assertFalse(tts.has_recordings())
        fake_sounds.lend(self, rate=44100)
        with self.assertLogs("agent.tts", "WARNING"):
            self.assertFalse(tts.has_recordings())

    async def test_a_lost_voice_never_blocks_the_answer(self) -> None:
        reply = self.reply()
        reply._say = unittest.mock.AsyncMock(side_effect=RuntimeError("stumm"))
        with self.assertLogs("agent.reply", "ERROR"):
            reply.write("Eins. Zwei.")
            reply.close()
            reply.release()
            await asyncio.sleep(0.02)
        self.assertTrue(reply.over.is_set())


if __name__ == "__main__":
    unittest.main()
