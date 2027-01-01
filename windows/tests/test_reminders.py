"""Erinnerungen und Wecker mit kuenstlicher Uhr, ohne Ton, ohne Modell und ohne Benachrichtigung.

    .venv/Scripts/python.exe -m unittest tests.test_reminders
"""

import asyncio
import json
import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from agent import chimes, reminders, turns
from agent.bell import TOOLS, Bell, wants_more
from agent.clients import PC, App
from agent.llama import ToolCall
from agent.reminders import MONTHLY, Shelf, Unclear, create, read_day, read_repeat, read_time, settle, spoken, spoken_repeat
from agent.settings import Settings

NOW = datetime(2026, 12, 29, 14, 5)  # Dienstag
TODAY = NOW.date()
QUIET = "22:00", "08:00"
FOLD, TABLET = App("fold", "Fold7", True), App("tablet", "Tablet", False)  # Das Tablet ist gerade nicht verbunden.


class Reading(unittest.TestCase):
    def test_days(self):
        for text, expected in {
            "": None, "heute": TODAY, "Heute Abend": TODAY, "morgen": date(2026, 12, 30), "übermorgen": date(2026, 12, 31), "Freitag": date(2027, 1, 1),
            "am Dienstag": date(2027, 1, 5), "2026-12-30": date(2026, 12, 30), "30.12.": date(2026, 12, 30), "3.1.": date(2027, 1, 3), "3. Januar": date(2027, 1, 3),
            "24.12.2027": date(2027, 12, 24), "24. Dezember 2027": date(2027, 12, 24),
            "Freitag, 15. Januar": date(2027, 1, 15), "Freitag, 15.01.2027": date(2027, 1, 15), "Montag 2027-01-11": date(2027, 1, 11),
        }.items():  # fmt: skip
            with self.subTest(text):
                self.assertEqual(read_day(text, TODAY), expected)
        for text in ("irgendwann", "31.2."):
            with self.subTest(text), self.assertRaises(Unclear):
                read_day(text, TODAY)

    def test_a_slip_in_the_year(self):
        """Mit einem Termin im Jahr 3026 kann Windows nicht rechnen: Dann klingelte nichts mehr, und niemand kaeme mehr herein."""
        self.assertEqual(read_day("2036-12-29", TODAY), date(2036, 12, 29))
        for text in ("2036-12-30", "3026-12-30", "24.12.3026", "24. Dezember 9999"):
            with self.subTest(text), self.assertRaisesRegex(Unclear, "mehr als zehn Jahre voraus"):
                read_day(text, TODAY)

    def test_times(self):
        for text, expected in {
            "15:00": (time(15), False), "7.30 Uhr": (time(7, 30), False), "9": (time(9), False), "abends": (time(19), True), "Nachmittag": (time(15), True), "morgens": (time(8), True),
        }.items():  # fmt: skip
            with self.subTest(text):
                self.assertEqual(read_time(text), expected)
        for text in ("", "25:00", "bald"):
            with self.subTest(text), self.assertRaises(Unclear):
                read_time(text)

    def test_repeats(self):
        for text, expected, words in (
            ("täglich", "mo,di,mi,do,fr,sa,so", "jeden Tag"), ("werktags", "mo,di,mi,do,fr", "jeden Werktag"), ("Montag und Donnerstag", "mo,do", "jeden Montag und Donnerstag"),
            ("wöchentlich", "di", "jeden Dienstag"), ("monatlich", MONTHLY, "jeden Monat am 1."), ("", "", ""), ("einmalig", "", ""),
            ("Montag bis Freitag", "mo,di,mi,do,fr", "jeden Werktag"), ("Mo-Fr", "mo,di,mi,do,fr", "jeden Werktag"),
            ("montags bis donnerstags", "mo,di,mi,do", "jeden Montag, Dienstag, Mittwoch und Donnerstag"),
            ("Samstag bis Montag", "mo,sa,so", "jeden Montag, Samstag und Sonntag"),
        ):  # fmt: skip
            with self.subTest(text):
                self.assertEqual(read_repeat(text, None, TODAY), expected)
                self.assertEqual(spoken_repeat(expected), words)

    def test_longer_gaps_are_not_possible(self):
        """Still den falschen Takt zu stellen waere schlimmer als nachzufragen."""
        for text in (
            "alle zwei Wochen", "alle 2 Wochen", "alle zwei Monate", "jeden zweiten Montag", "jeden 2. Montag", "jeden ersten Montag im Monat", "letzter Freitag im Monat",
            "jede zweite Woche", "jeden dritten Monat", "zweiwöchentlich", "14-täglich", "alle zwei Tage", "jährlich",
        ):  # fmt: skip
            with self.subTest(text), self.assertRaises(Unclear):
                read_repeat(text, None, TODAY)
        for text, expected in {"jeden Monat am 15.": MONTHLY, "am ersten jeden Monats": MONTHLY, "am 1. monatlich": MONTHLY, "jede Woche": "di", "jeden Montag": "mo"}.items():
            with self.subTest(text):
                self.assertEqual(read_repeat(text, None, TODAY), expected)

    def test_which_half_of_the_day(self):
        """Das Modell legt sich auf eine Haelfte fest, der Satz des Nutzers entscheidet."""
        for said, day, at, expected in (
            ("Erinnere mich um drei an den Zahnarzt", None, "03:00", "2026-12-29T15:00"),
            ("Erinnere mich um drei an den Zahnarzt", None, "15:00", "2026-12-29T15:00"),
            ("Erinnere mich morgen um zwei", "morgen", "02:00", "2026-12-30T14:00"),
            ("Erinnere mich morgen um neun", "morgen", "09:00", "2026-12-30T09:00"),
            ("Erinnere mich um fünf nach vier", None, "04:05", "2026-12-29T16:05"),
            ("Weck mich morgen früh um sieben", "morgen", "07:00", "2026-12-30T07:00"),
            ("Erinnere mich heute Abend um acht", "heute", "20:00", "2026-12-29T20:00"),
            ("Erinnere mich um 19 Uhr", None, "19:00", "2026-12-29T19:00"),
            ("Erinnere mich um neunzehn Uhr", None, "19:00", "2026-12-29T19:00"),
            ("Erinnere mich in zwei Stunden", None, "16:05", "2026-12-29T16:05"),
            ("Erinnere mich Freitagabend um sieben", "Freitag", "19:00", "2027-01-01T19:00"),
        ):
            with self.subTest(said):
                self.assertEqual(settle(said, read_day(day or "", TODAY), read_time(at)[0], NOW), datetime.fromisoformat(expected))
        for said, day, at in (("Erinnere mich um sieben", None, "19:00"), ("Erinnere mich morgen um halb acht", "morgen", "07:30")):
            with self.subTest(said), self.assertRaisesRegex(Unclear, "morgens oder .* abends"):
                settle(said, read_day(day or "", TODAY), read_time(at)[0], NOW)
        with self.subTest("gleich"):
            self.assertEqual(settle("Erinnere mich um sieben", None, time(7), NOW.replace(hour=17)), NOW.replace(hour=19, minute=0))
        with self.subTest("vorbei"), self.assertRaisesRegex(Unclear, "schon vorbei"):
            settle("Erinnere mich heute um 13 Uhr", TODAY, time(13), NOW)

    def test_spoken(self):
        for moment, expected in {
            "2026-12-29T15:00": "heute um 15 Uhr", "2026-12-30T07:30": "morgen, Mittwoch, um 7:30 Uhr", "2026-12-31T08:05": "übermorgen, Donnerstag, um 8:05 Uhr",
            "2027-01-02T09:00": "am Samstag, dem 2. Januar, um 9 Uhr",
        }.items():  # fmt: skip
            with self.subTest(moment):
                self.assertEqual(spoken(datetime.fromisoformat(moment), NOW), expected)


class Repeating(unittest.TestCase):
    def follow(self, begin: str, repeat: str, times: int) -> list[str]:
        plan = create("erinnerung", "Test", datetime.fromisoformat(begin), repeat)
        found = [plan.moment]
        for _ in range(times):
            plan = plan.after(plan.moment)
            found.append(plan.moment)
        return [f"{moment:%d.%m. %H:%M}" for moment in found]

    def test_the_next_time(self):
        self.assertEqual(self.follow("2026-12-30T07:00", "mo,di,mi,do,fr", 3), ["30.12. 07:00", "31.12. 07:00", "01.01. 07:00", "04.01. 07:00"])
        self.assertEqual(self.follow("2026-12-30T07:00", "mo,do", 2), ["31.12. 07:00", "04.01. 07:00", "07.01. 07:00"])
        self.assertEqual(self.follow("2027-01-31T18:00", MONTHLY, 3), ["31.01. 18:00", "28.02. 18:00", "31.03. 18:00", "30.04. 18:00"])
        self.assertIsNone(create("erinnerung", "Test", NOW).after(NOW))

    def test_clock_change(self):
        """7 Uhr bleibt 7 Uhr, auch wenn der Tag nur 23 Stunden hat."""
        plan = create("wecker", "Aufstehen", datetime(2027, 3, 27, 7), "mo,di,mi,do,fr,sa,so")
        following = plan.after(plan.moment)
        self.assertEqual(following.moment, datetime(2027, 3, 28, 7))
        if datetime(2027, 3, 27).astimezone().utcoffset() != datetime(2027, 3, 29).astimezone().utcoffset():
            self.assertEqual(following.due - plan.due, 23 * 3600)


class Storing(unittest.TestCase):
    def setUp(self):
        self.file = Path(self.enterContext(tempfile.TemporaryDirectory())) / reminders.FILE

    def test_round_trip(self):
        shelf = Shelf(self.file)
        plan = create("wecker", "der Zug fährt.", datetime(2026, 12, 30, 7), "mo,mi", vague=True)
        self.assertEqual(plan.text, "Der Zug fährt")
        shelf.put(plan)
        call = shelf.fire(plan, plan.moment, late=False)
        call.named, call.pressed = 1798610400.0, 1798610000.0
        shelf.save()
        again = Shelf(self.file)
        self.assertEqual((again.calls, [old.moment for old in again.plans]), ([call], [datetime(2027, 1, 4, 7)]))

    def test_a_damaged_file_is_kept(self):
        self.file.write_text('{"geplant": [{"id"', encoding="utf-8")
        self.assertTrue(Shelf(self.file).damaged)
        self.assertTrue(self.file.with_name(f"{reminders.FILE}.defekt").exists())
        self.file.write_text(json.dumps({"geplant": []}), encoding="utf-8")
        self.assertTrue(Shelf(self.file).damaged)

    def test_old_reminders_are_still_read(self):
        """Dateien aus der Zeit vor der App: ohne Zaehler, und was sich schon gemeldet hat, heisst zufaellig."""
        plan = {"id": "a1b2c3d4", "art": "wecker", "text": "Zug", "tag": "2026-12-31", "uhrzeit": "07:00", "wiederholung": "do", "monatstag": 31, "ungefaehr": False}
        call = {"id": "0f0f0f0f", "plan": "c41d09b2", "art": "erinnerung", "text": "Zahnarzt", "fuer": "2026-12-29T14:00", "zustand": "offen", "seit": 0.0, "wieder": 0.0, "nachgeholt": False, "ungefaehr": False}
        self.file.write_text(json.dumps({"geplant": [plan], "gemeldet": [call]}), encoding="utf-8")
        shelf = Shelf(self.file)
        self.assertFalse(shelf.damaged)
        self.assertEqual([entry["id"] for entry in shelf.occurrences(NOW, QUIET)[:2]], ["0f0f0f0f", "a1b2c3d4@2026-12-31T07:00"])
        self.assertTrue(shelf.epoch)  # Ein Handy ohne Plan nennt eine leere, und das darf nie passen.
        shelf.save()
        self.assertEqual(shelf.call("0f0f0f0f"), Shelf(self.file).call("0f0f0f0f"))

    def test_every_change_counts(self):
        shelf = Shelf(self.file)
        plan = create("erinnerung", "Tee", datetime(2026, 12, 30, 7))
        shelf.put(plan)
        shelf.drop(plan.id)
        self.assertEqual((shelf.rev, Shelf(self.file).rev, Shelf(self.file).epoch), (2, 2, shelf.epoch))
        with patch("agent.reminders.write_atomic", side_effect=PermissionError), self.assertRaises(PermissionError):
            shelf.put(plan)
        self.assertEqual((shelf.rev, shelf.plans), (2, []))  # Sonst hielte ein Handy etwas fuer gestellt, was hier niemand mehr weiss.
        self.assertNotEqual(Shelf(self.file.with_name("andere.json")).epoch, shelf.epoch)


def stamp(moment: str) -> int:
    return int(datetime.fromisoformat(moment).timestamp())


class Planning(unittest.TestCase):
    """Was die Handys stellen sollen"""

    def setUp(self):
        self.shelf = Shelf(Path(self.enterContext(tempfile.TemporaryDirectory())) / reminders.FILE)

    def put(self, moment: str, repeat: str = "", kind: str = "erinnerung", text: str = "Test", **values):
        plan = create(kind, text, datetime.fromisoformat(moment), repeat, **values)
        self.shelf.put(plan)
        return plan

    def daily(self, hour: int, kind: str = "erinnerung"):
        return self.put(f"2026-12-30T{hour:02}:00", "mo,di,mi,do,fr,sa,so", kind, number=f"{kind}{hour}")

    def ahead(self, now: str) -> list[tuple[str, int]]:
        return [(entry["id"], entry["at"]) for entry in self.shelf.occurrences(datetime.fromisoformat(now), QUIET)]

    def test_a_call_has_the_same_name_everywhere(self):
        """Am Handy klingelt derselbe Termin ohne den PC. Nur wenn beide ihn gleich nennen, kommt eine Reaktion dort hier an."""
        plan = self.put("2026-12-30T07:00", "mo,di,mi,do,fr,sa,so", "wecker", number="a1b2c3d4")
        names = [name for name, _ in self.ahead("2026-12-29T14:05")]
        self.assertEqual(names[:2], ["a1b2c3d4@2026-12-30T07:00", "a1b2c3d4@2026-12-31T07:00"])
        call = self.shelf.fire(plan, datetime(2026, 12, 30, 7), late=False)
        self.assertEqual((call.id, [name for name, _ in self.ahead("2026-12-30T07:00")][:2]), (names[0], names[:2]))
        call.state, call.again = "später", stamp("2026-12-30T07:10")
        self.assertEqual(self.ahead("2026-12-30T07:01")[0], (names[0], stamp("2026-12-30T07:10")))

        # Der PC war drei Tage aus. Am Handy steht noch das letzte Mal, die davor sind ueberholt.
        [following] = self.shelf.plans
        self.assertEqual([name for name, _ in self.ahead("2027-01-02T12:00")][:3], [names[0], "a1b2c3d4@2027-01-02T07:00", "a1b2c3d4@2027-01-03T07:00"])
        call = self.shelf.fire(following, datetime(2027, 1, 2, 12), late=True)
        self.assertEqual((call.id, call.moment), ("a1b2c3d4@2027-01-02T07:00", datetime(2027, 1, 2, 7)))
        self.assertEqual((self.shelf.calls, [plan.moment for plan in self.shelf.plans]), ([call], [datetime(2027, 1, 3, 7)]))

    def test_the_plan_holds_every_repeat(self):
        self.put("2026-12-30T07:00", "mi,do", "wecker", "Zug", number="zug")
        self.put("2026-12-30T07:30", number="tee")
        self.put("2027-01-31T18:00", MONTHLY, number="miete")
        self.put("2027-06-01T12:00", number="weit")
        found = self.ahead("2026-12-29T14:05")
        self.assertEqual(found[:4], [(f"{name}@{moment}", stamp(moment)) for name, moment in (("zug", "2026-12-30T07:00"), ("tee", "2026-12-30T07:30"), ("zug", "2026-12-31T07:00"), ("zug", "2027-01-06T07:00"))])
        self.assertEqual((found[-1], len(found)), (("zug@2027-02-25T07:00", stamp("2027-02-25T07:00")), 18 + 1 + 1))  # Hoechstens 60 Tage voraus: „miete“ einmal, „weit“ noch nicht
        self.assertTrue(all(type(at) is int for _, at in found))

    def test_no_reminder_crowds_out_an_alarm(self):
        """Ist der Laptop wochenlang aus, soll wenigstens der Wecker noch klingeln. Die Handys nehmen hoechstens 200 Termine."""
        alarms = lambda found: [name for name, _ in found if name.startswith("wecker")]  # noqa: E731
        self.daily(7, "wecker")
        for hour in range(8, 18):
            self.daily(hour)
        found = self.ahead("2026-12-29T14:05")
        self.assertEqual((len(found), len(alarms(found)), alarms(found)[-1]), (200, 60, "wecker7@2027-02-27T07:00"))
        self.assertEqual(found, sorted(found, key=lambda entry: entry[1]))
        self.assertIn(("erinnerung17@2027-01-12T17:00", stamp("2027-01-12T17:00")), found)  # Danach ist fuer sie kein Platz mehr.
        self.assertNotIn("erinnerung8@2027-01-13T08:00", dict(found))
        for hour in (5, 6):
            self.daily(hour, "wecker")
        found = self.ahead("2026-12-29T14:05")
        self.assertEqual((len(found), len(alarms(found))), (200, 100))  # Auch viele Wecker verdraengen nicht alles andere.
        for plan in [plan for plan in self.shelf.plans if plan.kind == "erinnerung"]:
            self.shelf.drop(plan.id)
        self.assertEqual(len(self.ahead("2026-12-29T14:05")), 180)

    def test_what_waits_for_the_end_of_the_quiet_hours(self):
        """Ein Wecker wartet nie. Sonst klingelte ein verpasster am Handy eine Stunde spaeter noch einmal."""
        for name, kind, vague in (("ungefaehr", "erinnerung", True), ("genau", "erinnerung", False), ("wecker", "wecker", True)):
            self.put("2026-12-30T07:00", kind=kind, vague=vague, number=name)
        times = dict(self.ahead("2026-12-29T14:05"))
        self.assertEqual([times[f"{name}@2026-12-30T07:00"] for name in ("ungefaehr", "genau", "wecker")], [stamp("2026-12-30T08:00"), stamp("2026-12-30T07:00"), stamp("2026-12-30T07:00")])
        for plan in self.shelf.upcoming():
            self.shelf.fire(plan, datetime(2026, 12, 30, 7), late=False)
        self.assertEqual(dict(self.ahead("2026-12-30T07:00")), times)  # Beim Ausloesen aendert sich nichts.
        for call in self.shelf.calls:
            call.late = True  # Der PC war aus. Dann wartet auch, was genau gestellt war.
        self.assertEqual(sorted(set(dict(self.ahead("2026-12-30T07:20")).values())), [stamp("2026-12-30T07:00"), stamp("2026-12-30T08:00")])
        self.assertEqual(dict(self.ahead("2026-12-30T07:20"))["genau@2026-12-30T07:00"], stamp("2026-12-30T08:00"))
        self.assertEqual(dict(self.ahead("2026-12-30T23:30"))["genau@2026-12-30T07:00"], stamp("2026-12-31T08:00"))
        self.assertEqual(dict(self.ahead("2026-12-30T12:00")), times)
        for call in self.shelf.calls:
            call.state = "offen"
        self.assertEqual(dict(self.ahead("2026-12-30T07:20")), times)  # Auch gemeldet heisst es weiter so. Sonst schwiege ein Handy, das danach dran ist.

    def test_later_means_exactly_then(self):
        """Auch bei ungefaehr Bestelltem. Nennte der Plan wieder die alte Zeit, naehme das Handy seinen Alarm zurueck und bliebe stumm."""
        call = self.shelf.fire(self.put("2026-12-29T19:00", vague=True, number="a"), datetime(2026, 12, 29, 19), late=False)
        call.again = stamp("2026-12-29T22:40")
        for call.state in ("später", "kommt", "offen"):
            self.assertEqual(self.ahead("2026-12-29T22:40"), [("a@2026-12-29T19:00", call.again)], call.state)

    def test_what_the_plan_calls_things(self):
        self.put("2026-12-30T07:00", kind="wecker", text="Wecker", number="a")
        self.put("2026-12-30T07:01", text="Wecker", number="b")
        self.assertEqual(self.shelf.occurrences(NOW, QUIET), [
            {"id": "a@2026-12-30T07:00", "art": "wecker", "text": "", "at": stamp("2026-12-30T07:00"), "rung": False},
            {"id": "b@2026-12-30T07:01", "art": "erinnerung", "text": "Wecker", "at": stamp("2026-12-30T07:01"), "rung": False},
        ])  # fmt: skip

    def test_the_plan_tells_what_the_pc_has_reported(self):
        """Daran erkennt ein Handy, dass die Melodie ueber das Gespraech kam und es selbst nicht mehr anklopfen muss."""
        call = self.shelf.fire(self.put("2026-12-29T14:00"), NOW, late=False)
        for call.state, rung in (("kommt", False), ("klingelt", True), ("offen", True), ("verpasst", True), ("später", False)):
            with self.subTest(call.state):
                self.assertEqual([entry["rung"] for entry in self.shelf.occurrences(NOW, QUIET)], [rung])

    def test_who_never_ticks_anything_off_is_still_woken(self):
        for minute in range(60):
            self.shelf.fire(self.put(f"2026-12-28T12:{minute:02}", number=f"alt{minute}"), datetime(2026, 12, 28, 13), late=False).state = "offen"
        self.shelf.calls[0].state, self.shelf.calls[0].again = "später", stamp("2026-12-30T19:00")
        self.put("2026-12-30T07:00", "mo,di,mi,do,fr,sa,so", "wecker", number="wecker")
        names = [name for name, _ in self.ahead("2026-12-29T14:05")]
        self.assertEqual((len(names), names[24:27]), (25 + 1 + 60, ["alt59@2026-12-28T12:59", "alt0@2026-12-28T12:00", "wecker@2026-12-30T07:00"]))
        for hour in (8, 9, 10):
            self.daily(hour)
        self.assertEqual(len(self.ahead("2026-12-29T14:05")), 200)  # Mehr nimmt kein Handy.


class FakeHost:
    def __init__(self) -> None:
        self.settings, self.quiet = Settings(), True
        self.talks_at, self.muted, self.apps = None, False, []
        self.said, self.heard, self.spoken, self.visits = (1, ""), [], [], 0

    def lull(self) -> bool:
        return self.quiet

    def hum(self, sound, device=None) -> None:
        self.heard.append(device or self.talks_at)

    async def voice(self, text):
        self.spoken.append(text)
        return np.zeros(480, np.int16)

    def last_said(self):
        return self.said

    def visit(self) -> None:
        self.visits += 1


class FakePlaying:
    faded = False

    def fade(self, seconds) -> None:
        self.faded = True


class FakeSpeakers:
    def __init__(self) -> None:
        self.played, self.mute = [], False

    async def play(self, sound, wanted, everywhere=False):
        playing = FakePlaying()
        self.played.append((round(float(np.abs(sound).max(initial=0)), 2), everywhere, playing))
        return playing

    async def silent(self, wanted, everywhere=False) -> bool:
        return self.mute


class FakeToasts:
    def __init__(self) -> None:
        self.shown = {}

    def show(self, tag, title, lines, buttons, *, later=None, scenario="reminder") -> bool:
        self.shown[tag] = (title, [value for value, _ in buttons], scenario)
        return True

    def hide(self, tag) -> None:
        self.shown.pop(tag, None)


class Program(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now, self.busy, self.sent = NOW, False, []
        self.file = Path(self.enterContext(tempfile.TemporaryDirectory())) / reminders.FILE
        self.start()

    def start(self) -> None:
        """Das Programm (neu) starten"""
        self.host, self.speakers, self.toasts = FakeHost(), FakeSpeakers(), FakeToasts()
        self.bell = Bell(self.file, self.host, self.sent.append, clock=lambda: self.now.timestamp(), speakers=self.speakers, toasts=self.toasts, busy=lambda: self.busy)

    async def at(self, moment: str) -> None:
        self.now = datetime.fromisoformat(f"2026-12-{moment}") if len(moment) < 12 else datetime.fromisoformat(moment)
        self.bell.tick()
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    def cards(self) -> list[str]:
        return [message["state"] for message in self.sent if message["type"] == "bell"]

    def ask(self, said: str, name: str = "erinnerung_stellen", **values):
        self.host.said = (self.host.said[0] + 1, said)
        return self.bell.run(ToolCall("a", name, json.dumps(values)))

    def wake(self, repeat: str = "") -> str:
        """Ein Wecker fuer morgen um 7. Liefert die Kennung des ersten Mals."""
        self.bell.save({"art": "wecker", "text": "Zug", "day": "2026-12-30", "time": "07:00", "repeat": repeat})
        return self.bell.shelf.plans[-1].call_id

    def states(self) -> list[str]:
        return [call.state for call in self.bell.shelf.calls]


class Planned(Program):
    """Was beim Stellen, Verschieben und Nachsehen herauskommt"""

    def plans(self) -> list[str]:
        return [f"{plan.moment:%d.%m. %H:%M}" for plan in self.bell.shelf.upcoming()]

    async def test_the_day_is_not_the_hour(self):
        for day, expected in (("3. Januar nachmittags", "03.01. 15:00"), ("30.12. abends", "30.12. 19:00"), ("2027-01-03 mittags", "03.01. 12:00"), ("heute um 15:30 nachmittags", "29.12. 15:30")):
            with self.subTest(day):
                self.ask(f"Erinnere mich {day} an die Blumen", art="erinnerung", text=f"Blumen {day}", tag=day)
                self.assertIn(expected, self.plans())

    async def test_moving_a_monthly_one_keeps_its_day(self):
        self.bell.save({"art": "erinnerung", "text": "Miete", "day": "2027-01-15", "time": "09:00", "repeat": "monatlich"})
        self.ask("Verschieb die Miete auf zehn Uhr", "erinnerung_aendern", welche="Miete", aktion="verschieben", uhrzeit="10:00")
        [plan] = self.bell.shelf.plans
        self.assertEqual((self.plans(), plan.anchor), (["15.01. 10:00"], 15))

    async def test_a_new_text_keeps_the_31st(self):
        self.now = datetime(2027, 2, 1, 12)
        self.bell.shelf.put(reminders.replace(create("erinnerung", "Miete", datetime(2027, 1, 31, 9), MONTHLY), day=date(2027, 2, 28)))
        [plan] = self.bell.shelf.plans
        self.bell.save({"art": "erinnerung", "text": "Miete zahlen", "day": "2027-02-28", "time": "09:00", "repeat": "monatlich"}, plan.id)
        [plan] = self.bell.shelf.plans
        self.assertEqual((plan.text, plan.day, plan.anchor), ("Miete zahlen", date(2027, 2, 28), 31))
        self.bell.save({"art": "erinnerung", "text": "Miete", "day": "2027-02-27", "time": "09:00", "repeat": "monatlich"}, plan.id)
        self.assertEqual(self.bell.shelf.plans[0].anchor, 27)

    async def test_what_repeats_is_on_for_tomorrow_too(self):
        self.bell.save({"art": "erinnerung", "text": "Tabletten", "day": "", "time": "20:00", "repeat": "täglich"})
        self.bell.save({"art": "erinnerung", "text": "Müll", "day": "", "time": "19:00", "repeat": "Dienstag"})
        for when, there in (("heute", "Tabletten"), ("heute", "Müll"), ("morgen", "Tabletten")):
            self.assertIn(there, self.ask("Was steht an?", "erinnerungen_lesen", zeitraum=when).result)
        self.assertNotIn("Müll", self.ask("Was steht morgen an?", "erinnerungen_lesen", zeitraum="morgen").result)


class Ringing(Program):
    async def test_a_reminder_knocks_once(self):
        self.ask("Erinnere mich um drei an den Zahnarzt", art="erinnerung", text="Zahnarzt anrufen", uhrzeit="15:00")
        await self.at("29T14:59")
        self.assertEqual(self.speakers.played, [])
        await self.at("29T15:00")
        for minute in range(1, 40):
            await self.at(f"29T15:{minute:02}")
        [(level, everywhere, _)] = self.speakers.played
        self.assertEqual((level, everywhere), (0.6, False))
        [(title, buttons, scenario)] = self.toasts.shown.values()
        self.assertEqual((title, [button.partition("|")[0] for button in buttons], scenario), ("Zahnarzt anrufen", ["done", "later", "read"], "reminder"))
        [call] = self.bell.shelf.calls
        self.assertEqual(call.state, "offen")
        self.bell._pressed(f"later|{call.id}", "")  # Ohne Auswahl gilt, was vorgewaehlt ist.
        self.assertEqual(call.again, self.now.timestamp() + 600)
        self.bell._pressed(f"later|{call.id}", "60")
        self.assertEqual((call.state, self.toasts.shown), ("später", {}))
        await self.at("29T16:40")
        self.assertEqual((call.state, len(self.speakers.played)), ("offen", 2))
        self.bell._pressed(f"read|{call.id}", "")
        await asyncio.sleep(0.01)
        self.assertEqual(self.host.spoken, ["Es ist 16:40 Uhr. Zahnarzt anrufen."])
        self.bell._pressed(f"done|{call.id}", "")
        self.assertEqual((self.bell.shelf.calls, self.toasts.shown, self.cards()), ([], {}, ["offen", "später", "später", "offen", "erledigt"]))

    async def test_an_alarm_rings_in_rounds_and_grows(self):
        self.ask("Weck mich morgen früh um sieben", art="wecker", text="Zug", tag="morgen", uhrzeit="07:00")
        for minute in range(0, 35):
            await self.at(f"30T07:{minute:02}")
        levels = [level for level, _, _ in self.speakers.played]
        self.assertEqual(levels, [0.16, 0.16, 0.4, 0.4] + [0.85] * 6)
        self.assertTrue(all(everywhere for _, everywhere, _ in self.speakers.played))
        [call] = self.bell.shelf.calls
        self.assertEqual((call.state, self.cards()), ("verpasst", ["klingelt", "verpasst"]))
        self.assertEqual(self.toasts.shown[call.id][0], "Wecker um 7 Uhr ohne Reaktion")

    async def test_reacting_ends_the_alarm(self):
        for action, spoken_, visits in (("done", [], 0), ("talk", ["Es ist 7 Uhr. Zug."], 1)):
            with self.subTest(action):
                self.start()
                self.bell.save({"art": "wecker", "text": "Zug", "day": "2026-12-30", "time": "07:00"})
                await self.at("30T07:00")
                [call] = self.bell.shelf.calls
                self.bell._pressed(f"{action}|{call.id}", "")
                await asyncio.sleep(0.01)
                await self.at("30T07:10")
                self.assertEqual(([playing.faded for *_, playing in self.speakers.played][:1], self.host.spoken, self.host.visits), ([True], spoken_, visits))
                self.assertEqual(self.bell.shelf.calls, [])
                self.now = NOW

    async def test_snoozing_starts_softly_again(self):
        self.ask("Weck mich um sieben", art="wecker", tag="morgen", uhrzeit="07:00")
        await self.at("30T07:00")
        await self.at("30T07:12")
        [call] = self.bell.shelf.calls
        self.bell._pressed(f"later10|{call.id}", "")
        await self.at("30T07:21")
        self.assertEqual(len(self.speakers.played), 2)
        await self.at("30T07:22")
        self.assertEqual([level for level, _, _ in self.speakers.played], [0.16, 0.85, 0.16])

    async def test_missed_while_the_program_was_off(self):
        self.ask("Weck mich um sieben", art="wecker", tag="morgen", uhrzeit="07:00")
        self.ask("Erinnere mich", art="erinnerung", text="Müll", tag="morgen", uhrzeit="06:30", wiederholung="täglich")
        self.start()
        await self.at("30T07:30")
        self.assertEqual(self.speakers.played, [])  # Ruhezeit
        await self.at("30T08:00")
        self.assertEqual((len(self.speakers.played), list(self.toasts.shown)), (1, ["alle"]))
        self.assertEqual(sorted(call.state for call in self.bell.shelf.calls), ["offen", "verpasst"])
        self.assertEqual([plan.moment for plan in self.bell.shelf.plans], [datetime(2026, 12, 31, 6, 30)])
        self.bell._pressed("done|alle", "")
        self.assertEqual(self.bell.shelf.calls, [])

    async def test_restart_while_ringing(self):
        self.ask("Weck mich um sieben", art="wecker", tag="morgen", uhrzeit="07:00")
        await self.at("30T07:00")
        self.start()
        await self.at("30T07:07")
        self.assertEqual([level for level, _, _ in self.speakers.played], [0.4])

    async def test_full_screen_and_conversation(self):
        self.ask("Erinnere mich um 15 Uhr", art="erinnerung", text="Tee", uhrzeit="15:00")
        self.busy = True
        await self.at("29T15:00")
        self.assertEqual(self.cards(), [])
        self.host.talks_at, self.host.quiet = PC, False
        await self.at("29T15:01")
        self.assertEqual(self.cards(), [])
        self.host.quiet = True
        await self.at("29T15:02")
        self.assertEqual((len(self.host.heard), self.speakers.played, self.toasts.shown), (1, [], {}))
        self.assertIn("Tee", self.bell.note())
        self.bell.on_said()
        self.assertEqual(self.bell.note(), "")

    async def test_she_knows_for_ten_minutes_why_she_knocked(self):
        """Der Nutzer fragt vielleicht erst nach einer Weile, was das eben war. Zum Lachen ist es nur im ersten Moment nicht."""
        self.ask("Erinnere mich um 15 Uhr", art="erinnerung", text="Tee", uhrzeit="15:00")
        await self.at("29T15:00")
        self.assertTrue(self.bell.lately())
        self.now += timedelta(minutes=5)
        self.assertIn("Tee", self.bell.note())
        self.assertFalse(self.bell.lately())
        self.now += timedelta(minutes=6)
        self.assertEqual(self.bell.note(), "")

    async def test_speaking_stops_the_alarm(self):
        self.ask("Weck mich", art="wecker", text="Zug", in_minuten=20)
        self.host.talks_at = PC
        await self.at("29T14:26")
        self.assertIn("Gerade klingelt", self.bell.note())
        self.bell.on_said()
        self.assertEqual((self.bell.shelf.calls, self.cards()), ([], ["klingelt", "erledigt"]))

    async def test_rest_applies_to_vague_times_only(self):
        self.host.settings = Settings(quiet_from="18:00", quiet_to="20:00")
        self.ask("Melde dich heute Abend mal", art="erinnerung", text="Plaudern", tag="heute", uhrzeit="abends")
        self.ask("Erinnere mich um 19 Uhr", art="erinnerung", text="Kochen", uhrzeit="19:00")
        await self.at("29T19:00")
        self.assertEqual([call.state for call in self.bell.shelf.calls], ["kommt", "offen"])
        await self.at("29T20:00")
        self.assertEqual([call.state for call in self.bell.shelf.calls], ["offen", "offen"])

    async def test_later_applies_in_the_quiet_hours(self):
        self.ask("Melde dich heute Abend mal", art="erinnerung", text="Plaudern", tag="heute", uhrzeit="abends")
        await self.at("29T19:00")
        await self.at("29T21:45")
        self.bell.act("later", self.bell.shelf.calls[0].id, "30")
        await self.at("29T22:15")
        self.assertEqual((self.states(), len(self.speakers.played)), (["offen"], 2))

    async def test_only_the_last_missed_time_decides(self):
        """Drei Tage aus, aber das letzte Mal ist erst eine Minute her: Dann klingelt er, statt als verpasst zu gelten."""
        number = self.wake("täglich")
        self.start()
        await self.at("2027-01-02T07:01")
        self.assertEqual((self.states(), [call.id for call in self.bell.shelf.calls]), (["klingelt"], [number.replace("2026-12-30", "2027-01-02")]))

    async def test_later_passed_while_the_program_was_off(self):
        """Runden und Staerke zaehlen ab der gestellten Zeit, denn so rechnen auch die Handys."""
        for later, then, state, levels, toast in (
            (True, "30T07:19", "klingelt", [0.4], "Wecker 7 Uhr"),
            (True, "30T15:00", "verpasst", [0.6], "Wecker um 7 Uhr verpasst"),  # Vielleicht war der PC an und erfuhr nur zu spaet vom „Später“ am Handy.
            (False, "30T15:00", "verpasst", [0.6], "Wecker um 7 Uhr verpasst, weil der PC oder das Programm aus war"),
        ):
            with self.subTest(then, later=later):
                self.now = NOW
                self.start()
                number = self.wake()
                if later:
                    await self.at("30T07:02")
                    self.bell.act("later", number, "10")
                self.start()
                await self.at(then)
                self.assertEqual((self.states(), [level for level, _, _ in self.speakers.played], self.toasts.shown[number][0]), ([state], levels, toast))
                self.bell.act("done", number)

    async def test_what_is_still_open_is_known(self):
        self.assertEqual(self.bell.state(), "Gerade ist keine Erinnerung und kein Wecker gestellt")
        self.ask("Erinnere mich um 15 Uhr", art="erinnerung", text="Tee", uhrzeit="15:00")
        await self.at("29T15:00")
        opened = "Schon gemeldet, aber noch nicht als erledigt bestätigt: Erinnerung „Tee“ für 15 Uhr"
        self.assertEqual(self.bell.state(), f"Gerade ist keine Erinnerung und kein Wecker gestellt. {opened}")
        self.wake()
        self.assertRegex(self.bell.state(), rf"^Gestellt: Wecker „Zug“ .*7 Uhr\. {opened}$")

    async def test_what_the_program_says(self):
        for said, values, expected in (
            ("Erinnere mich morgen um drei an den Zahnarzt", {"text": "Zahnarzt anrufen", "tag": "morgen", "uhrzeit": "15:00"}, "Morgen, Mittwoch, um 15 Uhr klopfe ich an: Zahnarzt anrufen."),
            ("Erinnere mich in zehn Minuten an die Nudeln", {"text": "nudeln", "in_minuten": 10}, "In 10 Minuten, um 14:15 Uhr klopfe ich an: Nudeln."),
            ("Erinnere mich jeden Montag um 9 an die Tonne", {"text": "Tonne", "tag": "jeden Montag", "uhrzeit": "09:00"}, "Jeden Montag um 9 Uhr, das erste Mal am Montag, dem 4. Januar klopfe ich an: Tonne."),
            ("Erinnere mich heute Abend", {"text": "Tee", "tag": "heute Abend"}, "Heute um 19 Uhr klopfe ich an: Tee."),
            ("Erinnere mich um sieben", {"text": "Tee", "uhrzeit": "19:00"}, "Meinst du 7 Uhr morgens oder 19 Uhr abends?"),
            ("Um sieben halt", {"text": "Kuchen", "uhrzeit": "19:00"}, "Heute um 19 Uhr klopfe ich an: Kuchen."),
            ("Erinnere mich an den Müll", {"text": "Müll"}, "Um wie viel Uhr?"),
        ):  # fmt: skip
            with self.subTest(said):
                self.assertEqual(self.ask(said, art="erinnerung", **values).spoken, expected)
        self.assertEqual(self.ask("Weck mich", art="wecker", text="Aufwachen", tag="morgen", uhrzeit="07:00").spoken, "Dein Wecker klingelt morgen, Mittwoch, um 7 Uhr. Lass dafür bitte den Laptop und das Programm an.")

    async def test_a_series_begins_as_soon_as_possible(self):
        """Zu „werktags“ gibt das Modell gern noch den Montag mit. Am Dienstag gestellt, schwiege der Wecker sonst bis nach dem Wochenende."""
        for said, values, first in (
            ("Weck mich werktags um 6 Uhr 15", {"tag": "Montag", "wiederholung": "werktags"}, "30.12."),
            ("Weck mich von Montag bis Freitag um 6 Uhr 15", {"tag": "Montag", "wiederholung": "Montag bis Freitag"}, "30.12."),
            ("Weck mich von Montag bis Freitag um 6 Uhr 15", {"tag": "Montag", "wiederholung": "werktags"}, "30.12."),
            ("Weck mich von Montag bis Freitag um 6 Uhr 15", {"tag": "Montag bis Freitag"}, "30.12."),
            ("Weck mich jeden Montag und Donnerstag um 6 Uhr 15", {"tag": "Montag", "wiederholung": "Montag und Donnerstag"}, "31.12."),
            ("Weck mich jeden Tag um 6 Uhr 15", {"tag": "Freitag", "wiederholung": "täglich"}, "30.12."),
            ("Weck mich jeden Montag um 6 Uhr 15", {"tag": "Montag", "wiederholung": "Montag"}, "04.01."),
            ("Weck mich jede Woche am Montag um 6 Uhr 15", {"tag": "Montag", "wiederholung": "wöchentlich"}, "04.01."),
            ("Weck mich ab Montag werktags um 6 Uhr 15", {"tag": "Montag", "wiederholung": "werktags"}, "04.01."),
            ("Weck mich nächste Woche jeden Tag um 6 Uhr 15", {"tag": "Montag", "wiederholung": "täglich"}, "04.01."),
            ("Weck mich am Freitag und dann jeden Werktag um 6 Uhr 15", {"tag": "Freitag", "wiederholung": "werktags"}, "01.01."),
            ("Weck mich werktags um 6 Uhr 15", {"tag": "4.1.", "wiederholung": "werktags"}, "04.01."),
        ):
            with self.subTest(said):
                self.start()
                self.file.unlink(missing_ok=True)
                self.bell.shelf.plans.clear()
                self.ask(said, art="wecker", uhrzeit="06:15", **values)
                self.assertEqual([f"{plan.moment:%d.%m.}" for plan in self.bell.shelf.plans], [first])
        with self.subTest("nach einer Rueckfrage"):  # Der Montag stand im Satz davor.
            self.start()
            self.bell.shelf.plans.clear()
            self.assertEqual(self.ask("Weck mich ab Montag werktags", art="wecker", tag="Montag", wiederholung="werktags").spoken, "Um wie viel Uhr?")
            self.ask("Um 6 Uhr 15", art="wecker", tag="Montag", uhrzeit="06:15", wiederholung="werktags")
            self.assertEqual([f"{plan.moment:%d.%m.}" for plan in self.bell.shelf.plans], ["04.01."])

    async def test_changing(self):
        self.ask("", art="erinnerung", text="Zahnarzt anrufen", tag="morgen", uhrzeit="15:00")
        self.ask("", art="erinnerung", text="Blumen gießen", tag="Freitag", uhrzeit="15:00", wiederholung="täglich")
        self.ask("", art="wecker", tag="morgen", uhrzeit="07:00")
        change = lambda said, **values: self.ask(said, "erinnerung_aendern", **values).spoken  # noqa: E731
        self.assertIn("Welche meinst du", change("Lösch die Erinnerung", welche="Erinnerung", aktion="absagen"))
        self.assertEqual(change("Verschieb den Zahnarzt auf 16 Uhr", welche="Zahnarzt", aktion="verschieben", uhrzeit="16:00"), "Morgen, Mittwoch, um 16 Uhr klopfe ich an: Zahnarzt anrufen.")
        self.assertEqual(change("Lösch den Wecker", welche="der Wecker", aktion="absagen"), "Der Wecker morgen, Mittwoch, um 7 Uhr ist gestrichen.")
        self.assertEqual(change("Sag das Gießen ab", welche="Blumen", aktion="absagen"), "„Blumen gießen“ ist gestrichen.")
        self.assertEqual(len(self.bell.shelf.plans), 1)
        self.assertIn("Zahnarzt", self.ask("Was steht an?", "erinnerungen_lesen", zeitraum="morgen").result)
        self.assertEqual(change("Lösch alle", welche="alle", aktion="absagen"), "Alle Erinnerungen und Wecker sind gelöscht.")
        self.assertEqual(change("Lösch den Wecker", welche="Wecker", aktion="absagen"), "Es ist gerade nichts gestellt.")

    async def test_a_silent_pc_is_mentioned(self):
        """Mit der App klingelt es trotzdem, nur eben nicht dort."""
        self.speakers.mute = True
        for minutes, (self.host.apps, where) in enumerate((([], "So"), ([FOLD], "Dort")), start=30):
            self.ask("", art="wecker", in_minuten=minutes)
            await asyncio.sleep(0.01)
            [notice] = [message["text"] for message in self.sent if message["type"] == "notice"][-1:]
            self.assertEqual(notice, f"Der Ton am PC ist gerade aus oder sehr leise. {where} hörst du weder Erinnerungen noch Wecker.")


class Elsewhere(Program):
    """Handys mit der App stellen alles selbst und klingeln auch ohne den PC. Davon erfaehrt er manchmal erst Stunden spaeter."""

    async def asyncSetUp(self):
        self.enterContext(patch.object(chimes, "OnPage", lambda sound, send: send(sound) or FakePlaying()))
        await super().asyncSetUp()

    working: asyncio.Task | None = None

    def start(self, *apps: App) -> None:
        if self.working:
            self.working.cancel()
        super().start()
        self.host.apps = [*apps]

    def plan(self) -> dict:
        """So kam es zuletzt bei den Handys an."""
        return next(message for message in reversed(self.sent) if message["type"] == "plan")

    def planned(self) -> dict[str, int]:
        return {entry["id"]: entry["at"] for entry in self.plan()["calls"]}

    def armed(self, app: App, plan: dict, *problems: str, heard: dict[str, str] | None = None) -> bool:
        """`heard`: was sich an diesem Handy selbst gemeldet hat, und fuer wann"""
        return self.bell.armed(app.id, plan["rev"], plan["epoch"], [*problems], {number: stamp(f"2026-12-{at}") for number, at in (heard or {}).items()})

    def react(self, action: str, number: str, at: str, later: str = "") -> None:
        self.bell.act(action, number, later, FOLD.id, stamp(f"2026-12-{at}"))

    async def work(self, phones: float = 0.4) -> None:
        """Das Programm laeuft, nur mit kuerzeren Wartezeiten."""
        for name, seconds in (("STARTS", 0.02), ("PHONES", phones)):
            self.enterContext(patch(f"agent.bell.{name}", seconds))
        self.working = asyncio.create_task(self.bell.work())
        self.addCleanup(self.working.cancel)
        await asyncio.sleep(0)  # Das erste Handy meldet sich erst danach.

    def noise(self) -> tuple[int, int]:
        """Toene und Meldungen am PC"""
        return len(self.speakers.played), len(self.toasts.shown)

    async def test_every_change_reaches_the_phones(self):
        number = self.wake("täglich")
        plan = self.plan()
        self.assertEqual([plan[key] for key in ("signal", "melody", "ring_minutes")], ["glockenspiel", "morgenlicht", 30])
        self.assertEqual((plan["rev"], plan["epoch"], list(self.planned().items())[0]), (1, self.bell.shelf.epoch, (number, stamp("2026-12-30T07:00"))))

        def ringing() -> None:
            self.now = datetime(2026, 12, 30, 7, 0, 0, 250_000)
            self.bell.tick()

        def quieter() -> None:
            self.host.settings = Settings(melody="spieluhr", ring_minutes=5, quiet_to="06:00")
            self.bell.keep()

        for rev, change in enumerate((
            lambda: self.ask("Erinnere mich", art="erinnerung", text="Tee", uhrzeit="15:30"), ringing, lambda: self.bell.act("later", number, "10"),
            lambda: self.bell.act("done", number), lambda: self.bell.remove(number.partition("@")[0]), quieter,
        ), start=2):  # fmt: skip
            change()
            self.assertEqual(self.plan()["rev"], rev)
            self.assertTrue(all(type(at) is int for at in self.planned().values()))  # Die App liest nur ganze Sekunden.
        self.assertEqual((self.plan()["melody"], self.plan()["ring_minutes"]), ("spieluhr", 5))

    async def test_a_late_reaction_counts(self):
        """Ohne Verbindung merkt sich das Handy, was der Nutzer dort gedrueckt hat, und meldet es nach."""
        number = self.wake("täglich")
        await self.at("30T07:00")
        self.now = datetime(2026, 12, 30, 7, 4)
        self.bell.act("later", number, "10")
        with self.subTest("„Erledigt“ schlaegt „Später“"):
            self.react("done", number, "30T07:02")
            self.assertEqual((self.bell.shelf.calls, self.toasts.shown), ([], {}))
            await self.at("30T07:14")
            self.assertEqual(len(self.speakers.played), 1)
        with self.subTest("ohne Folgen"):  # Schon erledigt, geloescht, verschoben oder noch gar nicht so weit
            before = self.bell.shelf.rev, self.bell.describe()
            for strange in (number, "", "weg@2026-12-30T07:00", number.replace("07:00", "06:00"), number.replace("30T", "31T")):
                self.sent.clear()
                self.react("done", strange, "30T07:02")
                self.assertEqual([message["type"] for message in self.sent], ["reminders", "plan"], strange)  # Der Plan ist die Quittung.
            self.assertEqual((self.bell.shelf.rev, self.bell.describe()), before)
        with self.subTest("nur gestellt"):  # Der PC war aus, als es am Handy klingelte.
            self.start(FOLD)
            self.now = datetime(2026, 12, 31, 9)
            self.react("done", number.replace("30T", "31T"), "31T07:01")
            await self.at("31T09:00")
            self.assertEqual((self.bell.shelf.calls, [plan.moment for plan in self.bell.shelf.plans], self.noise()), ([], [datetime(2027, 1, 1, 7)], (0, 0)))
            self.assertEqual(Shelf(self.file).plans, self.bell.shelf.plans)
        with self.subTest("nie in der Zukunft"):  # Die Uhr am Handy geht vor.
            await self.at("2027-01-01T07:00")
            [call] = self.bell.shelf.calls
            self.bell.act("later", call.id, "10", FOLD.id, stamp("2027-01-01T07:30"))
            self.assertEqual(self.planned()[call.id], stamp("2027-01-01T07:10"))

    async def test_three_days_off_and_every_alarm_answered_at_the_phone(self):
        number = self.wake("täglich")
        self.start(FOLD)
        self.now = datetime(2027, 1, 1, 9)
        for day in ("2026-12-30", "2026-12-31", "2027-01-01"):
            self.bell.act("done", number.replace("2026-12-30", day), "", FOLD.id, stamp(f"{day}T07:01"))
        await self.at("2027-01-01T09:00")
        self.assertEqual((self.bell.shelf.calls, [plan.moment for plan in self.bell.shelf.plans], self.noise()), ([], [datetime(2027, 1, 2, 7)], (0, 0)))
        self.assertEqual(next(iter(self.planned())), number.replace("2026-12-30", "2027-01-02"))

    async def test_an_answer_to_the_second_day_skips_the_first(self):
        """Am Handy ist eine Meldung ueberholt, sobald sich dieselbe Erinnerung wieder meldet. Fuer sie kommt keine Reaktion mehr."""
        number = self.wake("täglich")
        self.start(FOLD)
        self.now = datetime(2026, 12, 31, 7, 20)
        self.react("later", number.replace("30T", "31T"), "31T07:15", "10")
        self.assertEqual([(call.id, call.state) for call in self.bell.shelf.calls], [(number.replace("30T", "31T"), "später")])
        self.assertEqual([plan.moment for plan in self.bell.shelf.plans], [datetime(2027, 1, 1, 7)])

    async def test_ten_more_minutes_at_the_phone(self):
        """Um 7:02 am Handy „Noch 10 Minuten“. Erst um 7:20 ist es wieder verbunden, und da klingelt es dort laengst weiter. Das darf der PC nicht abstellen."""
        for off in (False, True):
            with self.subTest(off=off):
                self.now = NOW
                self.start(FOLD)
                number = self.wake()
                if off:
                    self.start(FOLD)
                else:
                    await self.at("30T07:00")
                self.now = datetime(2026, 12, 30, 7, 20)
                self.speakers.played.clear()
                self.react("later", number, "30T07:02", "10")
                self.assertEqual(self.planned()[number], stamp("2026-12-30T07:12"))
                await self.at("30T07:20")
                self.assertEqual((self.states(), [level for level, _, _ in self.speakers.played]), (["klingelt"], [0.4]))
                self.assertEqual(self.planned()[number], stamp("2026-12-30T07:12"))
                await self.at("30T07:41")
                self.assertEqual(self.states(), ["klingelt"])
                await self.at("30T07:42")
                self.assertEqual(self.states(), ["verpasst"])
                self.bell.act("done", number)

    async def test_a_little_late_it_rings_in_step_with_the_phones(self):
        """Der PC war um 7 noch nicht so weit. Die Runden zaehlen trotzdem ab 7, und was der Nutzer am Handy seitdem gedrueckt hat, gilt."""
        number = self.wake()
        self.start(FOLD)
        for moment, rounds in (("30T07:01:40", 1), ("30T07:02:59", 1), ("30T07:03", 2)):
            await self.at(moment)
            self.assertEqual(len(self.speakers.played), rounds, moment)
        self.react("later", number, "30T07:00:20", "10")
        self.assertEqual((self.states(), self.planned()[number]), (["später"], stamp("2026-12-30T07:10:20")))

    async def test_a_later_that_is_long_over(self):
        """Am Handy verschoben, und erst nach der neuen Zeit erfaehrt es der PC. Gleich danach sagt das Handy, ob es dort dann auch zu hoeren war.
        Vielleicht war es lautlos oder sein Akku leer: Dann holt der PC es laut nach."""
        for art, then, heard, state, noise in (
            ("wecker", "07:42", "07:12", "verpasst", (0, 0)), ("wecker", "07:42", "07:00", "verpasst", (1, 1)), ("wecker", "07:42", None, "verpasst", (1, 1)),
            ("erinnerung", "07:15", "07:12", "offen", (0, 0)), ("erinnerung", "07:15", "07:00", "offen", (1, 1)),
            ("erinnerung", "07:15", None, "offen", (1, 1)), ("erinnerung", "07:13", None, "offen", (1, 1)),
        ):  # fmt: skip
            for off in (False, True):
                with self.subTest(art=art, then=then, heard=heard, off=off):
                    self.now = NOW
                    self.start(FOLD, TABLET)
                    self.host.settings = Settings(quiet_to="06:00")
                    self.bell.save({"art": art, "text": "Zug", "day": "2026-12-30", "time": "07:00"})
                    number = self.bell.shelf.plans[-1].call_id
                    if off:
                        self.start(FOLD, TABLET)
                        self.host.settings = Settings(quiet_to="06:00")
                    else:
                        await self.at("30T07:00")
                    self.speakers.played.clear()
                    self.now = datetime.fromisoformat(f"2026-12-30T{then}")
                    self.react("later", number, "30T07:02", "10")
                    await self.at(f"30T{then}")
                    if then != "07:13":  # Hoechstens zwei Minuten her klopft es ohnehin noch an.
                        self.assertEqual((self.states(), self.noise()), (["kommt"], (0, 0)))
                    self.armed(FOLD, self.plan(), heard={number: f"30T{heard}"} if heard else {})
                    await self.at(f"30T{then}")
                    self.assertEqual((self.states(), self.noise(), self.planned()[number]), ([state], noise, stamp("2026-12-30T07:12")))
                    self.assertEqual(self.bell.shelf.calls[0].late, bool(noise[0]) and then != "07:13")
                    self.bell.act("done", number)

    async def test_a_phone_that_says_no_more_does_not_hold_it_up(self):
        """Die Verbindung reisst gleich nach der Reaktion wieder ab. Was eben erst faellig wird, wartet darauf nicht."""
        self.start(FOLD)
        self.ask("Erinnere mich um 15 Uhr", art="erinnerung", text="Tee", uhrzeit="15:00")
        [tea] = self.planned()
        self.ask("Und um 15:40", art="erinnerung", text="Kuchen", uhrzeit="15:40")
        await self.at("29T15:00")
        self.now = datetime(2026, 12, 29, 15, 40)
        self.react("later", tea, "29T15:01", "10")
        for seconds, states, played in ((0, ["kommt", "offen"], 2), (4, ["kommt", "offen"], 2), (6, ["offen", "offen"], 3)):
            await self.at(f"29T15:40:{seconds:02}")
            self.assertEqual((self.states(), len(self.speakers.played)), (states, played), seconds)
        self.assertEqual(self.planned()[tea], stamp("2026-12-29T15:11"))

    async def test_a_missed_later_waits_for_the_morning_too(self):
        """Wie alles, was der PC nachholt. Dass es noch nicht zu hoeren war, geht dabei nicht verloren."""
        self.start(FOLD)
        self.ask("Erinnere mich", art="erinnerung", text="Müll", tag="morgen", uhrzeit="06:30")
        [number] = self.planned()
        self.now = datetime(2026, 12, 30, 7, 30)
        self.react("later", number, "30T06:31", "10")
        self.armed(FOLD, self.plan())
        for moment, state, noise in (("07:30", "kommt", (0, 0)), ("07:59", "kommt", (0, 0)), ("08:00", "offen", (1, 1))):
            await self.at(f"30T{moment}")
            self.assertEqual((self.states(), self.noise(), self.planned()[number]), ([state], noise, stamp("2026-12-30T08:00")), moment)

    async def test_a_later_the_pc_has_made_up_for_already(self):
        """Der PC hat sich nach der neuen Zeit schon selbst gemeldet, ohne von ihr zu wissen. Ein zweites Mal waere eins zu viel."""
        for art, moments, state in (("erinnerung", ["07:45"], "offen"), ("wecker", ["07:00", "07:03", "07:12", "07:30"], "verpasst")):
            with self.subTest(art):
                self.now = NOW
                self.start(FOLD)
                self.host.settings = Settings(quiet_to="06:00")
                self.bell.save({"art": art, "text": "Zug", "day": "2026-12-30", "time": "07:00"})
                number = self.bell.shelf.plans[-1].call_id
                for moment in moments:
                    await self.at(f"30T{moment}")
                self.assertEqual(self.states(), [state])
                played = len(self.speakers.played)
                self.now = datetime(2026, 12, 30, 7, 46)
                self.react("later", number, "30T07:02", "10")
                self.armed(FOLD, self.plan())
                await self.at("30T07:47")
                self.assertEqual((self.states(), len(self.speakers.played), self.toasts.shown), ([state], played, {}))
                self.assertEqual(self.planned()[number], stamp("2026-12-30T07:12"))
                self.bell.act("done", number)

    async def test_an_older_later_does_not_count(self):
        """Am Handy ohne Verbindung um 7:02 „Später“, am PC um 7:04. Kaeme das vom Handy noch durch, verschliefe der Nutzer."""
        number = self.wake()
        await self.at("30T07:00")
        await self.at("30T07:04")
        self.bell.act("later", number, "10")
        for now, state in (("30T07:05", "später"), ("30T07:16", "klingelt")):
            await self.at(now)
            self.react("later", number, "30T07:02", "30")
            await self.at(now)
            self.assertEqual((self.states(), self.planned()[number]), ([state], stamp("2026-12-30T07:14")))

    async def test_the_last_later_counts(self):
        """Verglichen wird, wann gedrueckt wurde, nicht wann es ankam oder wieder klingelte. Auch nach einem Neustart."""
        for art, first, second, told, state, until in (
            ("erinnerung", (PC, "07:09", "10"), ("07:10", "abend"), "07:20", "später", "19:00"),  # Der PC klopft seit 7:19 schon wieder.
            ("wecker", (PC, "07:06", "10"), ("07:15", "10"), "07:20", "später", "07:25"),
            ("wecker", (TABLET.id, "07:02", "30"), ("07:03", "10"), "07:06", "später", "07:13"),  # Beide kamen erst spaeter an.
            ("wecker", (PC, "07:04", "10"), ("07:03:40", "10"), "07:06", "später", "07:13:40"),  # So weit gehen Uhren auseinander.
            ("wecker", (PC, "07:04", "10"), ("07:03:20", "30"), "07:16", "klingelt", "07:14"),
        ):  # fmt: skip
            for restarts in (False, True):
                with self.subTest(art=art, first=first, second=second, restarts=restarts):
                    self.now = NOW
                    self.start(FOLD, TABLET)
                    self.host.settings = Settings(quiet_to="06:00")
                    self.bell.save({"art": art, "text": "Zug", "day": "2026-12-30", "time": "07:00"})
                    number = self.bell.shelf.plans[-1].call_id
                    await self.at("30T07:00")
                    device, pressed, later = first
                    self.now = datetime.fromisoformat(f"2026-12-30T{pressed if device == PC else '07:05'}")
                    self.bell.act("later", number, later, device, stamp(f"2026-12-30T{pressed}"))
                    if restarts:
                        self.start(FOLD, TABLET)
                    if told > "07:16":
                        await self.at("30T07:19")
                    await self.at(f"30T{told}")
                    self.react("later", number, f"30T{second[0]}", second[1])
                    await self.at(f"30T{told}")
                    self.assertEqual((self.states(), self.planned()[number]), ([state], stamp(f"2026-12-30T{until}")))
                    self.bell.act("done", number)

    async def test_a_broken_reaction_changes_nothing(self):
        """Erst pruefen, dann aendern. Sonst waere der Wecker ausgeloest, ohne dass jemand reagiert hat."""
        for number, moment in ((self.wake("täglich"), "2026-12-30T07:01"), ("", "2026-12-31T07:01")):
            self.now = datetime.fromisoformat(moment)
            if not number:  # Diesmal klingelt er hier schon.
                self.bell.tick()
                number = self.bell.shelf.calls[0].id
            before = self.bell.shelf.rev, self.bell.describe()
            for later in ("", "²", "٣", "-5", "+5", "1.5", "10 ", "10\n", "zehn", "Abend", "10000", "9" * 5000):
                with self.subTest(moment=moment, later=later[:9]):
                    self.sent.clear()
                    self.bell.act("later", number, later, FOLD.id, stamp(moment))
                    self.assertEqual((self.bell.shelf.rev, self.bell.describe()), before)
                    self.assertEqual([message["type"] for message in self.sent], ["reminders", "plan"])

    async def test_when_the_button_was_pressed(self):
        """Nie nach jetzt und nie vor dem Termin, was immer die Uhr am Handy sagt"""
        for at, later, until in (
            (stamp("2026-12-30T07:00:30"), "10", "07:10:30"), (stamp("2026-12-30T06:00"), "10", "07:10"), (0, "10", "07:10"), (-5, "abend", "19:00"),
            (-(10**30), "10", "07:10"), (stamp("2026-12-30T09:00"), "10", "07:11"), (10**30, "10", "07:11"), (None, "0005", "07:06"), (None, "9999", "07:01"),
        ):  # fmt: skip
            with self.subTest(at=at, later=later):
                self.now = NOW
                self.start(FOLD)
                self.bell.save({"art": "erinnerung", "text": "Tee", "day": "2026-12-30", "time": "07:00"})
                number = self.bell.shelf.plans[-1].call_id
                self.now = datetime(2026, 12, 30, 7, 1)
                self.bell.act("later", number, later, FOLD.id, at)
                self.assertEqual((self.states(), self.planned()[number]), (["später"], stamp(f"2026-12-{31 if later == '9999' else 30}T{until}")))
                self.bell.act("done", number)

    async def test_this_evening_is_the_evening_of_the_press(self):
        """Am Handy ohne Verbindung um 17:50 „Heute Abend“ gedrueckt. Erst spaeter erfaehrt es der PC."""
        for told, state in (("29T18:30", "später"), ("29T20:00", "kommt")):
            with self.subTest(told):
                self.now = NOW
                self.start(FOLD)
                self.ask("Erinnere mich um 15 Uhr", art="erinnerung", text="Tee", uhrzeit="15:00")
                await self.at("29T15:00")
                [call] = self.bell.shelf.calls
                self.now = datetime.fromisoformat(f"2026-12-{told}")
                self.react("later", call.id, "29T17:50", "abend")
                await self.at(told)
                self.assertEqual((self.states(), self.planned()[call.id], len(self.speakers.played)), ([state], stamp("2026-12-29T19:00"), 1))
                self.bell.act("done", call.id)

    async def test_nobody_means_a_day_in_a_thousand_years(self):
        """Weder im Formular noch im Gespraech. Abgelehnt wird es, bevor sich etwas aendert."""
        too_far = "Das liegt mehr als zehn Jahre voraus. Welchen Tag meinst du?"
        with self.assertRaisesRegex(ValueError, too_far.replace("?", r"\?")):
            self.bell.save({"art": "wecker", "text": "", "day": "3026-12-30", "time": "07:00"})
        self.assertEqual(self.ask("Weck mich am 24.12.3026 um 7", art="wecker", tag="24.12.3026", uhrzeit="07:00").spoken, too_far)
        self.ask("Erinnere mich um 15 Uhr", art="erinnerung", text="Tee", uhrzeit="15:00")
        await self.at("29T15:00")
        before = self.bell.shelf.rev, self.bell.describe()
        answer = self.ask("Verschieb den Tee auf den 24.12.3026", "erinnerung_aendern", welche="Tee", aktion="verschieben", tag="24.12.3026")
        self.assertEqual(answer.spoken, too_far)
        self.assertEqual((self.bell.shelf.rev, self.bell.describe()), before)

    async def test_the_longest_due_alarm_rings(self):
        """Zwei kurz nacheinander, und der erste kommt nach „Noch 10 Minuten“ wieder. Am Handy klingelt dann weiter der zweite."""
        first = self.wake()
        self.bell.save({"art": "wecker", "text": "Bus", "day": "2026-12-30", "time": "07:05"})
        for moment in ("30T07:00", "30T07:05"):
            await self.at(moment)
        self.now = datetime(2026, 12, 30, 7, 6)
        self.bell.act("later", first, "10")
        self.toasts.shown.clear()
        await self.at("30T07:16")
        self.assertEqual((self.states(), [title for title, _, _ in self.toasts.shown.values()]), (["klingelt", "klingelt"], ["Wecker 7:05 Uhr"]))
        self.assertIn("Gerade klingelt: Wecker „Bus“", self.bell.note())

    async def test_the_clock_of_the_phone_is_a_little_ahead(self):
        """Dort hat es schon geklingelt, hier fehlen noch ein paar Minuten. Die Reaktion gilt trotzdem, sonst klingelte es gleich danach am PC."""
        for ahead, played in ((10, 0), (300, 0), (301, 1)):
            with self.subTest(ahead):
                self.now = NOW
                self.start(FOLD)
                number = self.wake()
                self.now = datetime.fromtimestamp(stamp("2026-12-30T07:00") - ahead)
                self.bell.act("done", number, "", FOLD.id, stamp("2026-12-30T07:00"))
                await self.at("30T07:00")
                self.assertEqual(len(self.speakers.played), played)

    async def test_the_pc_waits_for_the_phones_before_it_catches_up(self):
        self.ask("Erinnere mich", art="erinnerung", text="Müll", tag="morgen", uhrzeit="06:30")
        [rubbish] = self.planned()
        number = self.wake()
        had = self.plan()
        for answers in (True, False):
            with self.subTest(answers=answers):
                self.file.with_name("kopie").write_bytes(self.file.read_bytes())
                self.start(FOLD)
                self.now = datetime(2026, 12, 30, 8, 30)
                await self.work()
                await asyncio.sleep(0.1)
                self.assertEqual((self.bell.shelf.calls, self.noise()), ([], (0, 0)))
                if answers:  # Erst die Reaktionen, dann der Stand
                    self.react("done", number, "30T07:01")
                    self.armed(FOLD, had, heard={rubbish: "30T06:30"})
                await asyncio.sleep(0.6)
                self.assertEqual((self.states(), self.noise()), (["offen"], (0, 0)) if answers else (["offen", "verpasst"], (1, 1)))
                self.assertEqual([call.late for call in self.bell.shelf.calls], [False] if answers else [True, True])
                self.file.with_name("kopie").replace(self.file)

    async def test_an_alarm_of_a_minute_ago_waits_for_the_phones_too(self):
        """Am Handy abgestellt und gleich den Laptop aufgeklappt: Er klingelte noch einmal los, bis das Handy wieder verbunden war."""
        number = self.wake()
        had = self.plan()
        for answers in (True, False):
            with self.subTest(answers=answers):
                self.file.with_name("kopie").write_bytes(self.file.read_bytes())
                self.start(FOLD)
                self.now = datetime(2026, 12, 30, 7, 1)
                await self.work()
                await asyncio.sleep(0.1)
                self.assertEqual((self.bell.shelf.calls, self.noise()), ([], (0, 0)))
                if answers:
                    self.react("done", number, "30T07:00")
                    self.armed(FOLD, had, heard={number: "30T07:00"})
                await asyncio.sleep(0.6)
                self.assertEqual((self.states(), self.noise()[0] > 0), ([], False) if answers else (["klingelt"], True))
                self.file.with_name("kopie").replace(self.file)

    async def test_without_phones_nobody_waits(self):
        """Nach dem Start kurz, bis die Seite da ist, nach dem Ruhezustand gar nicht. So war es schon, bevor es die App gab."""
        self.wake()
        self.start()
        self.now = datetime(2026, 12, 30, 8, 30)
        await self.work()
        await asyncio.sleep(0.15)
        self.assertEqual((self.states(), self.noise()), (["verpasst"], (1, 1)))
        self.ask("Erinnere mich", art="erinnerung", text="Tee", uhrzeit="10:00")
        with patch("agent.bell.STARTS", 5):
            self.now = datetime(2026, 12, 30, 11)
            await asyncio.sleep(0.4)
            self.assertEqual((self.states(), self.noise()), (["verpasst", "offen"], (2, 2)))

    async def test_only_what_was_heard_is_ticked_off(self):
        """Alles gestellt zu haben beweist nichts: Das Handy war vielleicht aus, oder Nova darf dort nichts melden. Dann holt der PC es laut nach."""
        times = {"wecker": "07:00", "erinnerung": "06:30"}
        for art, later, heard, silent in (
            ("wecker", "", "07:00", True), ("wecker", "", "06:59:40", True), ("wecker", "", None, False), ("wecker", "", "06:00", False),
            ("wecker", "10", "07:12", True), ("wecker", "10", "07:00", False), ("erinnerung", "", "06:30", True), ("erinnerung", "", None, False),
        ):  # fmt: skip
            with self.subTest(art=art, later=later, heard=heard):
                self.now = NOW
                self.start(FOLD)
                self.bell.save({"art": art, "text": "Zug", "day": "2026-12-30", "time": times[art]})
                number = self.bell.shelf.plans[-1].call_id
                if later:
                    await self.at("30T07:00")
                    self.now = datetime(2026, 12, 30, 7, 2)
                    self.bell.act("later", number, later)
                had = self.plan()
                self.start(FOLD)
                self.now = datetime(2026, 12, 30, 8, 30)
                await self.work()
                rang = {number: f"30T{heard}"} if heard else {"andere": "30T08:00"}
                self.assertTrue(self.armed(FOLD, had, "Am Handy sind Novas Benachrichtigungen ausgeschaltet.", heard=rang))
                await asyncio.sleep(0.35)
                self.assertEqual((self.states(), self.noise()), (["verpasst" if art == "wecker" else "offen"], (0, 0) if silent else (1, 1)))
                self.assertEqual([call.late for call in self.bell.shelf.calls], [not silent])
                self.bell.act("done", number)

    async def test_a_vague_time_is_heard_after_the_quiet_hours(self):
        """Bestellt war „morgen früh“, melden sollte es sich um 9. Was das Handy vorher einmal gehoert hat, zaehlt dafuer nicht."""
        for heard, noise in (("30T09:00", (0, 0)), ("30T08:00", (1, 1))):
            with self.subTest(heard):
                self.now = NOW
                self.start(FOLD)
                self.ask("Erinnere mich", art="erinnerung", text="Tee", tag="morgen früh", uhrzeit="")
                [number] = self.planned()
                self.start(FOLD)
                self.host.settings = Settings(quiet_to="09:00")
                self.now = datetime(2026, 12, 30, 9, 30)
                await self.work()
                self.armed(FOLD, self.plan(), heard={number: heard})
                await asyncio.sleep(0.35)
                self.assertEqual((self.states(), self.noise(), self.planned()[number]), (["offen"], noise, stamp("2026-12-30T09:00")))
                self.host.settings = Settings(quiet_to="09:45")
                self.bell.keep()
                self.assertEqual(self.planned()[number], stamp("2026-12-30T09:00"))  # Sonst hielte das Handy es fuer neu.
                self.bell.act("done", number)

    async def test_one_phone_that_rang_is_enough(self):
        """Das andere lag ausgeschaltet in der Schublade."""
        for rang, noise in ((True, (0, 0)), (False, (1, 1))):
            with self.subTest(rang=rang):
                self.now = NOW
                self.start()
                number = self.wake()
                had = self.plan()
                self.start(FOLD, TABLET)
                self.now = datetime(2026, 12, 30, 8, 30)
                await self.work()
                self.armed(TABLET, had)
                self.armed(FOLD, had, heard={number: "30T07:00"} if rang else {})
                await asyncio.sleep(0.35)
                self.assertEqual((self.states(), self.noise()), (["verpasst"], noise))
                self.bell.act("done", number)

    async def test_nobody_waits_longer_than_needed(self):
        """Das Tablet steht nur noch in der Liste und meldet sich nie wieder. Es soll nicht jeden Start aufhalten."""
        for alarm, answers, waits in (
            ("", [], False),  # Nichts ueberfaellig
            ("07:00", [(FOLD, True)], False),  # Alles schon gehoert
            ("07:00", [(FOLD, False), (TABLET, False)], False),  # Alle haben geantwortet.
            ("07:00", [(FOLD, False)], True),
            ("07:00", [], True),
        ):
            with self.subTest(alarm=alarm, answers=len(answers), waits=waits):
                self.now = NOW
                self.start()
                self.ask("Erinnere mich", art="erinnerung", text="Tee", tag="morgen", uhrzeit="08:30")
                number = self.wake() if alarm else ""
                had = self.plan()
                self.start(FOLD, TABLET)
                self.now = datetime(2026, 12, 30, 8, 30, 10)
                await self.work(phones=1)
                for app, heard in answers:
                    self.armed(app, had, heard={number: f"30T{alarm}"} if heard else {})
                await asyncio.sleep(0.45)
                self.assertEqual("offen" in self.states(), not waits)  # Der Tee ist gerade erst faellig.
                await asyncio.sleep(0.9)
                self.assertIn("offen", self.states())
                for call in [*self.bell.shelf.calls]:
                    self.bell.act("done", call.id)

    async def test_what_is_settled_holds_up_no_start(self):
        """Das Tablet antwortet nie. Gemeldet hat sich der erste Tag schon hier, und danach zaehlt nur das letzte Mal, das am anderen Handy zu hoeren war."""
        for repeat, state, now in (("", "offen", "2026-12-30T08:30"), ("täglich", "kommt", "2026-12-31T08:30")):
            with self.subTest(state):
                self.now = NOW
                self.start()
                self.bell.save({"art": "erinnerung", "text": "Zug", "day": "2026-12-30", "time": "07:00", "repeat": repeat})
                number = self.bell.shelf.plans[-1].call_id
                self.busy = state == "kommt"
                self.host.settings = Settings(quiet_to="06:00")
                await self.at("30T07:00")
                self.assertEqual(self.states(), [state])
                had, self.busy = self.plan(), False
                self.start(FOLD, TABLET)
                self.host.settings = Settings(quiet_to="06:00")
                self.now = datetime.fromisoformat(now)
                await self.work(phones=5)
                self.armed(FOLD, had, heard={number.replace("30T", "31T"): "31T07:00"} if repeat else {})
                await asyncio.sleep(0.35)
                self.bell.save({"art": "erinnerung", "text": "Tee", "day": now[:10], "time": "08:31"})
                self.now += timedelta(minutes=1)
                await asyncio.sleep(0.3)
                self.assertEqual([(call.text, call.state) for call in self.bell.shelf.calls], [("Zug", "offen"), ("Tee", "offen")])
                for call in [*self.bell.shelf.calls]:
                    self.bell.act("done", call.id)

    async def test_right_after_seven_the_pc_joins_in(self):
        """Er startet um 7:01, und am Handy klingelt es schon. Still kommt nur in die Liste, was laengst vorbei ist."""
        number = self.wake()
        had = self.plan()
        self.start(FOLD)
        self.now = datetime(2026, 12, 30, 7, 1)
        await self.work()
        self.armed(FOLD, had, heard={number: "30T07:00"})
        await asyncio.sleep(0.15)
        self.assertEqual((self.states(), self.noise(), self.toasts.shown[number][0]), (["klingelt"], (1, 1), "Wecker 7 Uhr"))

    async def test_a_phone_that_comes_later_still_counts(self):
        """Der PC startet um 7:05 und wartet das Ende der Ruhezeit ab. Am Handy war es laengst zu hoeren, es verbindet sich aber erst danach. Naennte der Plan
        dann noch 8 Uhr, hielte es das fuer eine neue Zeit und klopfte ein zweites Mal an."""
        for connected, noise in (("07:06", (0, 0)), ("08:01", (1, 1))):
            with self.subTest(connected):
                self.now = NOW
                self.start(FOLD)
                self.ask("Erinnere mich", art="erinnerung", text="Müll", tag="morgen", uhrzeit="06:30")
                [number] = self.planned()
                had = self.plan()
                self.start(FOLD)
                for moment in ("07:05", "08:00"):
                    if moment < connected:
                        await self.at(f"30T{moment}")
                        self.assertEqual(self.planned()[number], stamp("2026-12-30T08:00"))
                self.now = datetime.fromisoformat(f"2026-12-30T{connected}")
                self.armed(FOLD, had, heard={number: "30T06:30"})
                self.assertEqual((self.states(), self.noise(), self.planned()[number]), (["offen"], noise, stamp("2026-12-30T06:30")))
                self.assertEqual(self.bell.shelf.calls[0].late, bool(noise[0]))
                rev = self.plan()["rev"]
                self.armed(FOLD, self.plan(), heard={number: "30T06:30"})
                await self.at("30T08:02")
                self.assertEqual((self.plan()["rev"], self.noise(), self.planned()[number]), (rev, noise, stamp("2026-12-30T06:30")))
                self.bell.act("done", number)

    async def test_in_daily_use_both_report(self):
        """Auch wenn das Handy eine Sekunde vor dem PC dran ist oder hier noch ein Film laeuft"""
        self.start(FOLD)
        self.ask("Erinnere mich um 15 Uhr", art="erinnerung", text="Tee", uhrzeit="15:00")
        [tea] = self.planned()
        self.busy = True
        await self.at("29T15:00")
        self.armed(FOLD, self.plan(), heard={tea: "29T15:00"})
        self.assertEqual((self.states(), self.noise()), (["kommt"], (0, 0)))
        self.busy = False
        await self.at("29T15:20")
        self.assertEqual((self.states(), self.noise()), (["offen"], (1, 1)))
        self.bell.act("done", tea)
        number = self.wake()
        self.now = datetime(2026, 12, 30, 6, 59, 59)
        self.armed(FOLD, self.plan(), heard={number: "30T07:00"})
        await self.at("30T07:00")
        self.armed(FOLD, self.plan(), heard={number: "30T07:00"})
        await self.at("30T07:03")
        self.assertEqual((self.states(), len(self.speakers.played)), (["klingelt"], 1 + 2))

    async def test_an_old_message_of_windows_goes_away(self):
        """Der Wecker klingelt am PC, dann klappt der Laptop zu, und am Handy klingelt er aus. „Ich bin wach“ hat dann nichts mehr zu suchen."""
        self.start(FOLD)
        number = self.wake()
        await self.work()
        await asyncio.sleep(0.05)
        await self.at("30T07:00")
        self.assertEqual(self.toasts.shown[number][0], "Wecker 7 Uhr")
        self.now = datetime(2026, 12, 30, 9)
        await asyncio.sleep(0.3)
        self.armed(FOLD, self.plan(), heard={number: "30T07:00"})
        await asyncio.sleep(0.4)
        self.assertEqual((self.states(), self.toasts.shown), (["verpasst"], {}))

    async def test_what_a_phone_reported_is_only_listed(self):
        """Ohne Ton, ohne Meldung von Windows und ohne „weil der PC aus war“. Was am Handy auch noch wartet, wartet hier weiter."""
        self.ask("Erinnere mich", art="erinnerung", text="Genau", tag="morgen", uhrzeit="06:30")
        [exact] = self.planned()
        self.ask("Erinnere mich", art="erinnerung", text="Ungefähr", tag="morgen früh", uhrzeit="")
        number = self.wake("täglich")
        self.host.settings = Settings(quiet_to="09:00")
        had = self.plan()
        self.start(FOLD)
        self.host.settings = Settings(quiet_to="09:00")
        self.now = datetime(2026, 12, 30, 8, 30)
        await self.work()
        self.armed(FOLD, had, heard={exact: "30T06:30", number: "30T07:00"})
        await asyncio.sleep(0.15)
        self.assertEqual({call.text: call.state for call in self.bell.shelf.calls}, {"Genau": "offen", "Ungefähr": "kommt", "Zug": "verpasst"})
        self.assertEqual((self.noise(), sorted(self.cards())), ((0, 0), ["offen", "verpasst"]))
        self.assertEqual({call.text: call.late for call in self.bell.shelf.calls}, {"Genau": False, "Ungefähr": True, "Zug": False})
        [vague] = [at for name, at in self.planned().items() if name.endswith("T08:00")]
        self.assertEqual((self.planned()[number], vague), (stamp("2026-12-30T07:00"), stamp("2026-12-30T09:00")))
        await self.at("30T09:00")
        self.assertEqual((sorted(self.states()), self.noise()), (["offen", "offen", "verpasst"], (1, 1)))

    async def test_what_waited_for_the_morning_is_only_listed(self):
        """Der PC hat es verpasst und das Ende der Ruhezeit abgewartet, da startet er neu. Am Handy war es zu hoeren, und nach acht darf es nicht noch einmal
        anklopfen."""
        for art, state in (("wecker", "verpasst"), ("erinnerung", "offen")):
            with self.subTest(art):
                self.now = NOW
                self.start(FOLD)
                self.bell.save({"art": art, "text": "Zug", "day": "2026-12-30", "time": "07:00"})
                number = self.bell.shelf.plans[-1].call_id
                for restarted in (False, True):
                    had = self.plan()
                    self.start(FOLD)
                    self.host.settings = Settings(quiet_to="08:00")
                    if not restarted:
                        await self.at("30T07:05")
                        self.assertEqual((self.states(), self.noise()), (["kommt"], (0, 0)))
                self.now = datetime(2026, 12, 30, 7, 10)
                await self.work()
                self.armed(FOLD, had, heard={number: "30T07:00"})
                await asyncio.sleep(0.15)
                self.assertEqual((self.states(), self.noise(), self.planned()[number]), ([state], (0, 0), stamp("2026-12-30T07:00")))
                self.bell.act("done", number)

    async def test_an_alarm_that_still_rings_at_the_phone_rings_here_too(self):
        """Neustart mitten im Klingeln, oder das „Später“ kam, waehrend der PC aus war. Seine Zeit ist noch nicht um."""
        for later in ("", "10"):
            with self.subTest(later=later):
                self.now = NOW
                self.start(FOLD)
                number = self.wake()
                await self.at("30T07:00")
                if later:
                    self.bell.act("later", number, later)
                had = self.plan()
                self.start(FOLD)
                self.now = datetime(2026, 12, 30, 7, 17)
                await self.work()
                self.armed(FOLD, had, heard={number: "30T07:10" if later else "30T07:00"})
                await asyncio.sleep(0.15)
                self.assertEqual((self.states(), [level for level, _, _ in self.speakers.played]), (["klingelt"], [0.4 if later else 0.85]))
                self.bell.act("done", number)

    async def test_the_time_stays_once_it_has_knocked(self):
        """Ein Handy, das eine Sekunde spaeter dran ist, haelt eine fruehere Zeit fuer laengst vorbei und bliebe stumm, und eine spaetere fuer eine neue.
        Bis dahin gilt, was gerade als Ruhezeit eingestellt ist."""
        for late, uhrzeit in ((False, ""), (True, "06:30")):
            with self.subTest(late=late):
                self.now = NOW
                self.start(FOLD)
                self.host.settings = Settings(quiet_to="09:00")
                self.ask("Erinnere mich", art="erinnerung", text="Tee", tag="morgen" if late else "morgen früh", uhrzeit=uhrzeit)
                [number] = self.planned()
                self.start(FOLD)
                for moment, quiet_to, film, at, state in (
                    ("08:00", "09:00", False, "09:00", "kommt"), ("08:30", "09:30", False, "09:30", "kommt"), ("09:30", "09:30", True, "09:30", "kommt"),
                    ("09:40", "09:30", False, "09:30", "offen"), ("09:41", "10:00", False, "09:30", "offen"), ("09:42", "08:00", False, "09:30", "offen"),
                ):  # fmt: skip
                    self.host.settings, self.busy = Settings(quiet_to=quiet_to), film
                    await self.at(f"30T{moment}")
                    self.bell.keep()  # Irgendetwas aendert sich, und die Handys bekommen einen neuen Plan.
                    self.assertEqual((self.states(), self.planned()[number]), ([state], stamp(f"2026-12-30T{at}")), moment)
                self.bell.act("later", number, "10")
                self.assertEqual(self.planned()[number], stamp("2026-12-30T09:52"))
                await self.at("30T09:52")
                self.assertEqual((self.states(), self.planned()[number]), (["offen"], stamp("2026-12-30T09:52")))
                self.bell.act("done", number)

    async def test_the_quiet_hours_end_early(self):
        """Um 7:30 stellt der Nutzer sie ab. Dann klopft es sofort, und auch das Handy soll es fuer neu halten."""
        self.ask("Erinnere mich", art="erinnerung", text="Tee", tag="morgen", uhrzeit="06:30")
        [number] = self.planned()
        self.start(FOLD)
        await self.at("30T07:05")
        self.host.settings = Settings(quiet_to="07:00")
        await self.at("30T07:30")
        self.assertEqual((self.states(), self.planned()[number]), (["offen"], stamp("2026-12-30T07:30")))

    async def test_the_laptop_was_asleep(self):
        """Danach zaehlt nur, was ein Handy jetzt sagt. Was es vorher bestaetigt hat, beweist nichts: Vielleicht ging es noch in der Nacht aus."""
        for answers, noise in ((True, (0, 0)), (False, (1, 1))):
            with self.subTest(answers=answers):
                self.now = NOW
                self.start(FOLD)
                await self.work()
                self.armed(FOLD, {"rev": 0, "epoch": ""})
                await asyncio.sleep(0.1)
                number = self.wake()
                self.armed(FOLD, self.plan(), heard={number: "30T07:00"} if not answers else {})  # So etwas sagt keins. Aber auch das zaehlte dann nicht mehr.
                self.sent.clear()
                self.now = datetime(2026, 12, 30, 8, 30)
                await asyncio.sleep(0.3)
                self.assertEqual(([message["type"] for message in self.sent], self.states()), (["plan"], []))  # Einmal gefragt, und noch ist Ruhe.
                if answers:
                    self.armed(FOLD, self.plan(), heard={number: "30T07:00"})
                await asyncio.sleep(0.6)
                self.assertEqual((self.states(), self.noise()), (["verpasst"], noise))
                self.bell.act("done", number)

    async def test_the_pc_rings_too_when_the_talk_is_on_the_phone(self):
        """Wer hoert die Erinnerung, die erste und die zweite Runde des Weckers: erst ueber das Gespraech, dann am PC? Eine App meldet sich selbst, sobald
        niemand mehr zuhoert, und einen Wecker ab der zweiten Runde immer. Ein Handy im Browser kann das nicht."""
        yes, no = True, False
        for talks_at, muted, over_talk, pc in (
            (None, no, (no, no, no), (yes, yes, yes)),
            (PC, no, (yes, yes, yes), (no, no, yes)),
            (PC, yes, (yes, yes, yes), (no, no, yes)),
            (FOLD.id, no, (yes, yes, no), (yes, yes, yes)),
            (FOLD.id, yes, (no, no, no), (yes, yes, yes)),
            ("browser", no, (yes, yes, yes), (yes, yes, yes)),
            ("browser", yes, (yes, yes, yes), (yes, yes, yes)),
        ):
            with self.subTest(talks_at=talks_at, muted=muted):
                self.now = NOW
                self.start(FOLD, TABLET)
                self.host.talks_at, self.host.muted = talks_at, muted
                self.ask("Erinnere mich um 15 Uhr", art="erinnerung", text="Tee", uhrzeit="15:00")
                number, heard, played, shown = self.wake(), [], [], []
                for moment in ("29T15:00", "30T07:00", "30T07:03"):
                    self.host.heard.clear()
                    self.speakers.played.clear()
                    self.toasts.shown.clear()
                    await self.at(moment)
                    heard.append([*self.host.heard])
                    played.append(len(self.speakers.played))
                    shown.append(len(self.toasts.shown))
                self.assertEqual(heard, [[talks_at] if each else [] for each in over_talk])
                self.assertEqual(played, [int(each) for each in pc])
                self.assertEqual(shown, [int(talks_at != PC)] * 3)
                self.assertIn("Gerade klingelt", self.bell.note())
                self.bell.act("done", number)
                self.bell.act("done", self.bell.shelf.calls[0].id)

    async def test_a_film_at_the_pc_does_not_hold_up_the_phone(self):
        """Vollbild haelt nur den Ton des PCs auf. Spricht am Handy niemand mit, meldet es sich selbst, und der PC wartet das Ende ab."""
        self.busy = True
        self.host.apps = [FOLD]
        self.host.talks_at = FOLD.id
        self.ask("Erinnere mich um 15 Uhr", art="erinnerung", text="Tee", uhrzeit="15:00")
        self.ask("Erinnere mich um 16 Uhr", art="erinnerung", text="Milch", uhrzeit="16:00")
        await self.at("29T15:00")
        self.assertEqual((self.host.heard, self.noise(), self.states()), ([FOLD.id], (0, 1), ["offen"]))
        self.assertIn("Tee", self.bell.note())
        self.host.muted = True
        await self.at("29T16:00")
        self.assertEqual((self.host.heard, self.noise(), self.states()), ([FOLD.id], (0, 1), ["offen", "kommt"]))
        self.busy = False
        await self.at("29T16:30")
        self.assertEqual((self.host.heard, self.noise(), self.states()), ([FOLD.id], (1, 2), ["offen", "offen"]))
        self.assertIn("Milch", self.bell.note())  # Auch wenn es nicht ueber das Gespraech kam: Der Nutzer fragt vielleicht gleich, was das war.

    async def test_what_a_phone_already_played_stays_off_its_talk(self):
        """Um 15 Uhr laeuft am PC ein Film, und das Handy meldet sich selbst. Eine halbe Stunde spaeter beginnt dort ein Gespraech.
        Noch einmal meldet es sich dort nicht, und am PC wie ohne Gespraech, also sobald der Film zu Ende ist, auch mitten im Satz."""
        for app, heard, again in ((FOLD, "29T15:00", False), (FOLD, "29T14:50", True), (TABLET, "29T15:00", True), (FOLD, None, True)):
            with self.subTest(app=app.id, heard=heard):
                self.now, self.busy = NOW, True
                self.start(FOLD, TABLET)
                for name, uhrzeit in (("Tee", "15:00"), ("Milch", "15:30")):
                    self.ask("Erinnere mich", art="erinnerung", text=name, uhrzeit=uhrzeit)
                [tea, milk] = self.planned()
                await self.at("29T15:00")
                self.armed(app, self.plan(), heard={tea: heard} if heard else {})
                self.host.talks_at = FOLD.id
                await self.at("29T15:30")
                self.assertEqual((self.states(), self.host.heard, len(self.speakers.played)), (["offen" if again else "kommt", "offen"], [FOLD.id], 0))
                self.busy = self.host.quiet = False
                await self.at("29T15:31")
                self.assertEqual((self.states(), self.host.heard, len(self.speakers.played)), (["offen"] * 2, [FOLD.id], int(not again)))
                for number in (tea, milk):
                    self.bell.act("done", number)

    async def test_an_alarm_that_rings_at_the_phone_stays_off_its_talk(self):
        """Eine Sekunde vor dem Wecker riss die Verbindung kurz ab. Seitdem klingelt das Handy selbst, und mit dem Gespraech spielten dort zwei Melodien."""
        for app, heard, over_talk in ((FOLD, "30T07:00", False), (FOLD, "29T07:00", True), (TABLET, "30T07:00", True), (FOLD, None, True)):
            with self.subTest(app=app.id, heard=heard):
                self.now = NOW
                self.start(FOLD, TABLET)
                number = self.wake()
                self.host.talks_at = FOLD.id
                self.now = datetime(2026, 12, 30, 6, 59, 59)
                self.armed(app, self.plan(), heard={number: heard} if heard else {})
                await self.at("30T07:00")
                self.assertEqual((self.host.heard, self.noise()), ([FOLD.id] if over_talk else [], (1, 1)))
                self.bell.act("done", number)

    async def test_a_lost_connection_ends_the_melody_over_the_talk(self):
        """Eine App klingelt nach einem Abriss sofort selbst weiter. Kommt sie gleich wieder, spielten dort sonst zwei Melodien. Ein Browser kann das nicht."""
        melodies = []
        self.enterContext(patch.object(chimes, "OnPage", lambda sound, send: melodies.append(FakePlaying()) or melodies[-1]))
        for device, ends in ((FOLD.id, True), ("browser", False)):
            with self.subTest(device):
                self.now = NOW
                self.start(FOLD)
                self.host.talks_at = device
                number = self.wake()
                await self.at("30T07:00")
                self.bell.parted(device)
                self.assertEqual((melodies[-1].faded, [playing.faded for _, _, playing in self.speakers.played]), (ends, [False]))
                self.bell.act("done", number)

    async def test_muted_in_the_very_moment_it_rings(self):
        """Das erfaehrt der PC erst, wenn seine Melodie schon unterwegs ist. Da klingelt das Handy laengst selbst, und das sagt es gleich danach."""
        melodies = []
        self.enterContext(patch.object(chimes, "OnPage", lambda sound, send: melodies.append(FakePlaying()) or melodies[-1]))
        for app, heard, ends in ((FOLD, "30T07:00", True), (FOLD, None, False), (TABLET, "30T07:00", False)):
            with self.subTest(app=app.id, heard=heard):
                self.now = NOW
                self.start(FOLD, TABLET)
                self.host.talks_at = FOLD.id
                number = self.wake()
                await self.at("30T07:00")
                self.armed(app, self.plan(), heard={number: heard} if heard else {})
                self.assertEqual((melodies[-1].faded, [playing.faded for _, _, playing in self.speakers.played]), (ends, [False]))
                self.bell.act("done", number)

    async def test_the_melody_does_not_follow_the_talk(self):
        """PC und App klingeln laengst selbst, wenn das Gespraech zu ihnen kommt. Nur ein Handy im Browser bekommt den Rest der Runde."""
        melodies = []
        self.enterContext(patch.object(chimes, "OnPage", lambda sound, send: melodies.append(FakePlaying()) or melodies[-1]))
        for device, to, ends in (
            (FOLD.id, PC, True), ("browser", PC, True), ("browser", FOLD.id, True), (None, PC, True), (FOLD.id, "browser", False), (PC, "browser", False),
        ):  # fmt: skip
            with self.subTest(device=device, to=to):
                self.now = NOW
                self.start(FOLD)
                self.host.talks_at = device or FOLD.id  # None: Dort hat es der Nutzer inzwischen beendet.
                number = self.wake()
                await self.at("30T07:00")
                self.bell.parted(device, to)
                self.assertEqual((melodies[-1].faded, [playing.faded for _, _, playing in self.speakers.played]), (ends, [False] * (device != PC)))
                self.bell.act("done", number)

    async def test_buttons_at_the_phone_leave_the_pc_alone(self):
        self.host.apps = [FOLD]
        self.ask("Erinnere mich um 15 Uhr", art="erinnerung", text="Tee", uhrzeit="15:00")
        await self.at("29T15:00")
        [tee] = self.bell.shelf.calls
        self.toasts.shown.clear()
        for device, shown in ((FOLD.id, 0), (PC, 1)):
            self.bell.act("read", tee.id, device=device)
            await asyncio.sleep(0.01)
            self.assertEqual((len(self.toasts.shown), self.host.heard), (shown, [FOLD.id]))
        for told, rang, spoken_ in (
            ("30T07:00", True, ["Es ist 7 Uhr. Zug."]),
            ("30T07:00:30", False, ["Es ist 7 Uhr. Zug."]),  # Das Programm wartet nach dem Start noch auf die Handys.
            ("30T07:02", True, []),  # Vor ueber einer Minute gedrueckt, heisst das nur noch: Er ist wach.
        ):  # fmt: skip
            with self.subTest(told):
                self.now = NOW
                number = self.wake()
                if rang:
                    await self.at("30T07:00")
                self.host.heard.clear()
                self.host.spoken.clear()
                self.bell._note = 0.0, ""
                self.now = datetime.fromisoformat(f"2026-12-{told}")
                with patch("agent.bell.FADE", 0), patch("agent.bell.BREATH", 0):
                    self.react("talk", number, "30T07:00")
                    await asyncio.sleep(0.01)
                self.assertEqual((self.bell.shelf.call(number), self.host.spoken, self.host.visits), (None, spoken_, 0))
                self.assertEqual((self.host.heard, "wach geworden" in self.bell.note()), ([FOLD.id] if spoken_ else [], bool(spoken_)))

    async def test_an_alarm_that_rings_everywhere(self):
        """Das sagt Nova erst, wenn ein Handy genau diesen Wecker gestellt hat und ihm nichts im Weg steht. Sonst soll der Laptop anbleiben."""
        here = "Dein Wecker klingelt morgen, Mittwoch, um 7 Uhr. Lass dafür bitte den Laptop und das Programm an."
        everywhere = "Dein Wecker klingelt morgen, Mittwoch, um 7 Uhr auf allen Geräten."
        self.enterContext(patch("agent.bell.PROMISE", 0.3))
        for apps, answers, expected, waits in (
            ([], [], here, False), ([TABLET], [], here, False), ([FOLD], [], here, True), ([FOLD], [("before", [])], here, True),
            ([FOLD], [("now", ["Die Weckerlautstärke am Handy steht auf 0."])], here, False), ([FOLD], [("now", [])], everywhere, False),
            ([FOLD, TABLET._replace(there=True)], [("now", ["Die Weckerlautstärke am Handy steht auf 0."]), ("now", [])], everywhere, False),
        ):  # fmt: skip
            with self.subTest(apps=apps, answers=answers):
                self.start(*apps)
                self.bell.keep()
                before = self.plan()
                for app in apps:
                    self.armed(app, before)  # Was vorher gestellt war, beweist fuer den neuen Wecker nichts.
                loop = asyncio.get_running_loop()
                begun = loop.time()
                sentence = asyncio.create_task(self.bell.wording(self.ask("Weck mich", art="wecker", tag="morgen", uhrzeit="07:00")))
                for app, (state, problems) in zip(apps, answers):
                    await asyncio.sleep(0.03)
                    self.assertFalse(sentence.done())
                    self.armed(app, before if state == "before" else self.plan(), *problems)
                self.assertEqual((await sentence, loop.time() - begun >= 0.3), (expected, waits))
                self.bell.remove(self.bell.shelf.plans[0].id)

    async def test_only_alarms_are_promised(self):
        """Eine Erinnerung verspricht nichts, und auf die Handys wartet sie nicht."""
        self.start(FOLD)
        answer = self.ask("Erinnere mich um 15 Uhr", art="erinnerung", text="Tee", uhrzeit="15:00")
        self.assertEqual(await asyncio.wait_for(self.bell.wording(answer), 0.1), "Heute um 15 Uhr klopfe ich an: Tee.")
        for said, values, expected in (
            ("Weck mich jeden Tag um 7 für den Zug", {"text": "Zug", "uhrzeit": "07:00", "wiederholung": "täglich"},
             "jeden Tag um 7 Uhr auf allen Geräten, das erste Mal morgen, Mittwoch: Zug."),
            ("Weck mich in 20 Minuten", {"in_minuten": 20}, "in 20 Minuten, um 14:25 Uhr auf allen Geräten."),
        ):  # fmt: skip
            answer = self.ask(said, art="wecker", **values)
            self.armed(FOLD, self.plan())
            self.assertEqual(await self.bell.wording(answer), f"Dein Wecker klingelt {expected}")
        answer = self.ask("Verschieb den Zug auf 8", "erinnerung_aendern", welche="Zug", aktion="verschieben", uhrzeit="08:00")
        self.armed(FOLD, self.plan())
        self.assertIn("auf allen Geräten", await self.bell.wording(answer))

    async def test_a_phone_that_never_took_it_is_mentioned_once(self):
        """Sonst verlaesst sich der Nutzer darauf, klappt den Laptop zu, und niemand weckt ihn. Auch wer im Formular stellt, soll das wissen."""
        warning = "Fold7 hat das noch nicht übernommen. Lass bitte den Laptop und das Programm an, bis das Handy wieder verbunden ist."
        gone = FOLD._replace(there=False)
        for steps, warned in (
            ([(9, FOLD), (11, FOLD), (20, FOLD)], [11]), ([(2, "old"), (11, FOLD)], [11]), ([(3, gone), (4, FOLD), (20, FOLD)], [3]),
            ([(1, "new"), (3, gone), (20, gone)], []),
        ):  # fmt: skip
            for form in (True, False):
                with self.subTest(steps=steps, form=form):
                    self.now, warnings = NOW, []
                    self.start(FOLD, TABLET)
                    self.bell.keep()
                    states = {"old": self.plan()}
                    self.wake() if form else self.ask("Erinnere mich um 15 Uhr", art="erinnerung", text="Tee", uhrzeit="15:00")
                    states["new"] = self.plan()
                    for seconds, step in steps:
                        self.now = NOW + timedelta(seconds=seconds)
                        self.sent.clear()
                        if step in states:
                            self.armed(FOLD, states[step])
                        else:
                            self.host.apps = [step, TABLET]
                        self.bell.tick()
                        warnings += [(seconds, message["level"], message["text"]) for message in self.sent if message["type"] == "notice"]
                    self.assertEqual(warnings, [(seconds, "warn", warning) for seconds in warned])
                    self.bell.remove(self.bell.shelf.plans[0].id)

    async def test_setting_more_does_not_put_off_the_warning(self):
        self.start(FOLD)
        self.wake()
        for seconds, warnings in ((9, 0), (11, 1), (20, 1)):
            self.now = NOW + timedelta(seconds=seconds)
            if seconds == 9:
                self.wake()
            self.bell.tick()
            self.assertEqual(len([message for message in self.sent if message["type"] == "notice"]), warnings, seconds)

    async def test_a_phone_that_cannot_ring_is_mentioned_once(self):
        self.host.apps = [FOLD, TABLET]
        problems = "Die Weckerlautstärke am Handy steht auf 0.", "Android hat Nova am Handy schlafen gelegt."
        old = {"rev": 0, "epoch": ""}
        self.armed(FOLD, old, *problems)
        for times in (1, 2):
            self.wake()
            self.assertFalse(self.armed(FOLD, old, *problems))  # Das galt noch dem Stand von vorher.
            self.assertEqual(len([message for message in self.sent if message["type"] == "notice"]), times - 1)
            for app in (FOLD, FOLD, TABLET):  # Das Tablet kam erst spaeter dazu.
                self.assertTrue(self.armed(app, self.plan(), *problems))
            notices = [message for message in self.sent if message["type"] == "notice"]
            self.assertEqual(notices, [{"type": "notice", "level": "warn", "text": f"Fold7: {' '.join(problems)}"}] * times)
        self.wake()
        self.armed(FOLD, self.plan())
        self.armed(FOLD, self.plan(), *problems)  # Gestellt hat gerade niemand etwas.
        self.assertEqual(len([message for message in self.sent if message["type"] == "notice"]), 2)


class Sounds(unittest.TestCase):
    def test_a_broken_speaker_does_not_silence_the_other(self):
        """Der Wecker spielt auf zwei Geraeten. Laesst sich eines nicht oeffnen, klingelt das andere."""
        opened = []

        class Stream:
            def __init__(self, sound, index, ended) -> None:
                if index == 1:
                    raise OSError("Gerät belegt")
                opened.append(index)
                self.stream = SimpleNamespace(start=lambda: None)

        for targets in ([("Headset", 1), ("Laptop", 2)], [("Laptop", 2), ("Headset", 1)]):
            opened.clear()
            speakers = chimes.Speakers()
            with patch.object(speakers, "_targets", return_value=targets), patch.object(chimes, "_Stream", Stream), self.assertLogs("agent", "WARNING"):
                self.assertIsNotNone(speakers._play(np.zeros(10), "", True))
            self.assertEqual((opened, len(speakers._open)), ([2], 1))

    def test_lengths(self):
        for name in chimes.SIGNALS:
            sound = chimes.signal(name)
            self.assertTrue(2 < len(sound) / chimes.RATE <= 3 and np.abs(sound).max() > 0.55 and np.abs(sound[-100:]).max() < 0.01)
        for name in chimes.MELODIES:
            sound = chimes.melody(name)
            self.assertEqual((len(sound), bool(np.isfinite(sound).all())), (60 * chimes.RATE, True))


class Wishes(unittest.TestCase):
    def test_orders(self):
        for text in (
            "Erinnere mich morgen um drei an den Zahnarzt.", "Kannst du mich um fünf an die Wäsche erinnern?", "Weck mich um sieben.", "Stell mir einen Wecker auf 7 Uhr.",
            "Stell einen Timer für zehn Minuten.", "Sag mir in zehn Minuten Bescheid.", "Melde dich heute Abend mal bei mir.", "Lösch den Wecker.", "Verschieb die Erinnerung auf vier.",
            "Klopf in einer Stunde mal an.", "Mach mir eine Erinnerung für Freitag.", "Ich möchte, dass du mich daran erinnerst.",
        ):  # fmt: skip
            with self.subTest(text):
                self.assertTrue(turns.about_reminder(text))
        for text in (
            "Ich erinnere mich gut an den Urlaub.", "Das erinnert mich an früher.", "Ich kann mich nicht erinnern.", "Welche Erinnerungen habe ich morgen?", "Wann klingelt mein Wecker?",
            "Erzähl mir etwas über Berlin.", "Ich melde mich morgen beim Arzt.",
        ):  # fmt: skip
            with self.subTest(text):
                self.assertFalse(turns.about_reminder(text))

    def test_promises(self):
        for text in ("Ich erinnere dich um drei.", "Klar, dann wecke ich dich.", "Dein Wecker ist gestellt.", "Ich habe dir einen Wecker gestellt.", "Ich melde mich morgen um acht."):
            with self.subTest(text):
                self.assertTrue(turns.promises_reminder(text))
        for text in ("Soll ich dich daran erinnern?", "Wenn du magst, erinnere ich dich.", "Ich habe keine Erinnerung daran.", "Ich melde mich, sobald das Ergebnis da ist.", "Ich sage dir gern mehr dazu."):
            with self.subTest(text):
                self.assertFalse(turns.promises_reminder(text))

    def test_more(self):
        self.assertFalse(wants_more("Erinnere mich morgen um drei an den Zahnarzt."))
        self.assertTrue(wants_more("Erinnere mich um drei an Tee. Und wie wird das Wetter?"))

    def test_tools(self):
        for tool in TOOLS:
            self.assertTrue(callable(getattr(Bell, f"_{tool['function']['name']}")))


if __name__ == "__main__":
    unittest.main()
