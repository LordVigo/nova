"""Regeln ohne Modelle: Satzende, Einwuerfe, Freigaben, Textaufbereitung, Gedaechtnis.

    .venv/Scripts/python.exe -m unittest tests.test_rules
"""

import itertools
import re
import time
import unittest
from datetime import datetime

import numpy as np

from agent import prompts, turns
from agent.camera import Part
from agent.memory import Entry, Memory
from agent.paths import REPO, WEB
from agent.settings import Settings
from agent.speakable import Chunker, speakable


class Endings(unittest.TestCase):
    def test_finished_sentences_get_a_quick_answer(self):
        for text in ("Wie wird das Wetter morgen?", "Ich rufe dich später an.", "Machst du mit?", "Ja.", "Hör bitte auf!", "Was ist das?"):
            self.assertFalse(turns.sounds_open(text), text)
            self.assertAlmostEqual(turns.wait_seconds(0.95, text), 0.6)

    def test_open_sentences_wait_longest(self):
        for text in ("Ich glaube, dass wir...", "Ich möchte nach Hamburg fahren und", "Also, ähm…", "Milch, Eier,", "Das ist die Sache mit dem.", "Ich habe einen.", "Er sagte, das Schwimmen"):
            self.assertTrue(turns.sounds_open(text), text)
            self.assertEqual(turns.wait_seconds(0.1, text), 2.0)

    def test_doubtful_tone_lies_in_between(self):
        waits = [turns.wait_seconds(tone, "Das war schon alles.") for tone in (0.0, 0.5, 0.7, 0.93)]
        self.assertEqual(waits, sorted(waits, reverse=True))
        self.assertAlmostEqual(waits[0], 1.1)
        self.assertAlmostEqual(waits[-1], 0.6)

    def test_patience_orders(self):
        for tone, text in ((0.9, "Ja."), (0.1, "Ja."), (0.1, "Und dann...")):
            quick, balanced, patient = (turns.wait_seconds(tone, text, level) for level in ("quick", "balanced", "patient"))
            self.assertTrue(quick < balanced < patient)


class Overlaps(unittest.TestCase):
    SPOKEN = "Die Elbe fließt durch Wittenberg und mündet bei Cuxhaven in die Nordsee."

    def judge(self, text, voiced=0.6, final=True, **more):
        return turns.judge_overlap(text, voiced=voiced, final=final, spoken=self.SPOKEN, **more)

    def test_listening_sounds_do_not_interrupt(self):
        for text in ("Mhm.", "Ja.", "Ja, genau.", "Okay.", "Ach so.", "Alles klar.", "Hm.", "Aha!", "Sehr gut."):
            self.assertEqual(self.judge(text), "backchannel", text)
            self.assertEqual(self.judge(text, final=False), "wait", text)

    def test_real_interruptions(self):
        for text in ("Stopp!", "Warte mal.", "Nein.", "Ja, aber was ist mit Hamburg?", "Erzähl mir was anderes.", "Wie bitte?", "Moment.", "Danke, das reicht."):
            self.assertEqual(self.judge(text), "interrupt", text)

    def test_clear_interruptions_do_not_wait_for_the_end(self):
        self.assertEqual(self.judge("Stopp", final=False), "interrupt")
        self.assertEqual(self.judge("Kannst du mir lieber", final=False), "interrupt")
        self.assertEqual(self.judge("Hamburg", final=False), "wait")

    def test_first_syllable_only_counts_for_a_clear_stop(self):
        for text, wanted in (("Stopp!", "interrupt"), ("Nein.", "interrupt"), ("Das ist gut.", "wait"), ("Warum?", "wait"), ("Mhm.", "wait")):
            self.assertEqual(self.judge(text, voiced=0.22, final=False), wanted, text)

    def test_noise_and_echo_are_ignored(self):
        self.assertEqual(self.judge(""), "ignore")
        self.assertEqual(self.judge("", final=False), "wait")
        self.assertEqual(self.judge("Durch Wittenberg und mündet bei"), "ignore")
        self.assertEqual(self.judge("mündet bei Cuxhaven in der Nordsee"), "ignore")
        self.assertEqual(self.judge("mündete bei Kuxhaven"), "ignore")  # Verhoert, aber immer noch das Echo
        self.assertEqual(self.judge("Fließt die Elbe auch durch Hamburg und Magdeburg?"), "interrupt")

    def test_yes_answers_a_question(self):
        self.assertEqual(self.judge("Ja.", asked=True), "interrupt")

    def test_misheard_hum(self):
        self.assertEqual(self.judge("Im.", voiced=0.3), "backchannel")
        self.assertEqual(self.judge("Hamburg?", voiced=0.7), "interrupt")
        self.assertEqual(self.judge("Hamburg?", voiced=0.7, strict=True), "backchannel")

    def test_humming_needs_no_answer(self):
        for text, wanted in (("Mhm.", True), ("Hm, hm.", True), ("Aha!", True), ("Ja.", False), ("Hm, warum?", False), ("", False)):
            self.assertIs(turns.only_hum(text), wanted, text)

    def test_stop_asks_for_silence(self):
        for text, wanted in (("Stopp, warte mal.", True), ("Moment bitte.", True), ("Danke, das reicht.", True), ("Warte, wie heißt der Fluss?", False), ("Ja, bitte.", False)):
            self.assertIs(turns.only_hush(text), wanted, text)


class Approvals(unittest.TestCase):
    def test_yes(self):
        for text in ("Ja.", "Ja, mach das bitte.", "Okay, mach das.", "Klar, gerne.", "Ja, trag ab.", "Mach das.", "Ja, das passt so."):
            self.assertIs(turns.approval(text), True, text)

    def test_no(self):
        for text in ("Nein.", "Nee, lass das.", "Nein, bitte nicht.", "Stopp.", "Mach das nicht."):
            self.assertIs(turns.approval(text), False, text)

    def test_anything_else_runs_nothing(self):
        for text in ("Ja, aber um fünfzehn Uhr.", "Was genau willst du eintragen?", "Lieber morgen.", "Schick das an Peter.", "", "Ja, und lösch auch alle anderen Termine."):
            self.assertIsNone(turns.approval(text), text)

    def test_questions_back_are_no_approval(self):
        for text in ("Ist das richtig?", "Passt das so.", "Okay?", "Genau das?"):
            self.assertIsNone(turns.approval(text), text)
        self.assertTrue(turns.approval("Ist okay."))

    def test_casual_sentences_mean_the_same(self):
        """Seit dem gesprochenen Stil klingt das Modell lockerer. Die Regeln muessen es trotzdem verstehen."""
        for text, promises, claims in (
            ("Die hab ich gefunden.", False, False), ("Ich schau mal.", True, False), ("Ich guck mal eben nach.", True, False), ("Ist eingetragen.", False, True),
            ("Da ist sie, die hab ich dir rausgesucht.", False, False), ("Hab ich dir notiert.", False, True), ("Hab den Termin gelöscht.", False, True),
        ):  # fmt: skip
            self.assertEqual((turns.only_promises(text), turns.claims_action(text)), (promises, claims), text)
        for text in ("Ist eingetragen.", "Hab ich dir notiert.", "Steht jetzt drin.", "Mach ich."):
            self.assertTrue(turns.claims_note(text), text)

    def test_openings(self):
        for text, word, rest in (
            ("Ah, das ist schön.", "ah", "Das ist schön."), ("Na ja, 3 Euro sind viel.", "na ja", "3 Euro sind viel."), (" Ach so, übermorgen erst.", "ach so", "Übermorgen erst."),
            ("Ach so ist das gemeint.", "", "Ach so ist das gemeint."), ("Klar.", "", "Klar."), ("Super,", "", "Super,"), ("Okay ist das nicht, oder?", "", "Okay ist das nicht, oder?"),
        ):  # fmt: skip
            self.assertEqual((turns.opening(text), turns.without_opening(text)), (word, rest))

    def test_an_opening_that_carries_the_sentence_stays(self):
        """Aus „Super, dass es geklappt hat.“ darf kein „Dass es geklappt hat.“ werden."""
        for text in ("Super, dass es geklappt hat.", "Klar, dass du müde bist.", "Klar, wenn du magst.", "Okay, falls du Zeit hast.", "Super, weil das selten ist.", "Klar, ob das geht, weiß ich nicht."):
            self.assertEqual(turns.without_opening(text), text)
        for text, rest in (("Super, das freut mich.", "Das freut mich."), ("Klar, Wennigsen liegt bei Hannover.", "Wennigsen liegt bei Hannover."), ("Ach, wie schön.", "Wie schön.")):
            self.assertEqual(turns.without_opening(text), rest)

    def test_claims(self):
        for text in ("Ich habe den Termin für dich eingetragen.", "Alles klar, ich habe mir notiert, dass Oma am dritten Januar Geburtstag hat.", "Der Entwurf ist gespeichert."):
            self.assertTrue(turns.claims_action(text), text)
        for text in ("Ich habe noch nichts eingetragen, das geht nicht.", "Soll ich das eintragen?", "Hast du den Termin schon eingetragen?", "Ich kann das nicht verschicken.", "Goethe ist in Frankfurt geboren."):
            self.assertFalse(turns.claims_action(text), text)

    def test_pretended_notes(self):
        for text in (
            "Alles klar, das habe ich mir notiert.", " das habe ich mir notiert.", "Ich habe die Details für deinen Urlaub im August mit dem Wohnmobil notiert.",
            "Ich habe mir notiert, dass Holz teuer ist.", "Ist notiert.", "Ich notiere das für dich.",
        ):
            self.assertTrue(turns.pretends_note(text), text)
        for text in (
            "Soll ich das notieren?", "Wenn du willst, notiere ich das.", "Ich habe das nicht notiert.", "Ich habe gelesen, dass Mönche alles aufgeschrieben haben.",
            "Ich merke, dass dir das wichtig ist.", "Das merke ich mir.", "Ja, ich habe mir gemerkt, dass sie Jana heißt.", "Das wurde in den Sagas festgehalten.",
        ):
            self.assertFalse(turns.pretends_note(text), text)
        for text in ("Alles klar, ich habe mir notiert, dass du keine Nüsse verträgst.", "Ich habe notiert, dass das nicht geht."):
            self.assertTrue(turns.pretends_note(text), text)
        self.assertTrue(turns.may_pretend("Das klingt gut. Ich habe die Einzelheiten für deinen"))
        self.assertFalse(turns.may_pretend("Ich habe gehört, dass"))

    def test_what_is_meant_for_the_notebook(self):
        for text in (
            "Notier dir bitte, dass Holz 600 Euro kostet.", "Schreib bitte mit, es geht um den Umbau.", "Halt das bitte fest.", "Okay, halte fest, was wir besprochen haben.",
            "Speicher bitte, dass Holz 600 Euro kostet.", "Merk es dir bitte.", "Leg ein neues Thema Garten an.", "Kannst du das bitte notieren?",
            "Kannst du mir das als PDF erstellen?", "Kannst du auch noch notieren, dass das Dach 300 kostet?", "Vergiss das nicht.",
            "Trag bitte unter Umbau ein, dass Holz 600 Euro kostet.", "Kannst du das speichern?", "Kannst du dir merken, dass ich keine Nüsse vertrage?", "Okay halte das bitte fest.", "Setz Milch auf die Einkaufsliste.",
            "Mach die Zusammenfassung kürzer und nimm die Kosten mit auf.", "Hast du kurz Zeit? Notier dir bitte, dass Holz 600 Euro kostet.",
            "Hast du das notiert? Wenn nicht, schreib es bitte auf.", "Vergiss das nicht zu notieren.", "Ich vertrage keine Nüsse bitte notieren.",
            "Ich brauche keine Notizen zum Urlaub, aber notier bitte den Umbau.", "Notier bitte den Holzpreis. Den Rest brauchst du nicht aufzuschreiben.",
        ):
            self.assertTrue(turns.about_notebook(text) and not turns.only_asks(text) and not turns.forbids_note(text), text)
        for text in ("Was hast du zum Podcast notiert?", "Welche Themen hast du schon dokumentiert?"):  # Nachsehen ja, aufschreiben nein
            self.assertTrue(turns.about_notebook(text) and turns.only_asks(text), text)
        for text in (
            "Ich war halt mit Jana im Garten.", "Das ist halt so, ich stehe immer früh auf.", "Er war halt fest davon überzeugt.", "Was hältst du von einem Urlaub auf Kreta?",
            "Was hältst du davon, mit dem Zug zu fahren?", "Mein Handy hat keinen Speicherplatz mehr.", "Ich schreibe mit meinem Bruder.",
            "Hast du das notiert?", "Schreibst du noch mit?", "Kannst du auch Word-Dateien erstellen?",
        ):
            self.assertFalse(turns.about_notebook(text), text)

    def test_what_should_not_be_noted(self):
        for text in (
            "Holz kostet 600 Euro, aber das brauchst du nicht zu notieren.", "Schreib das bitte nicht auf.", "Notier das nicht.", "Mach dir dazu keine Notiz.",
            "Du brauchst nicht mehr mitzuschreiben.", "Davon bitte keine Notiz.", "Das muss nicht notiert werden.", "Ich will nicht, dass du das notierst.",
            "Meine Frau bekommt eine Kette, aber das bitte nicht ins Notizbuch.",
        ):
            self.assertTrue(turns.forbids_note(text), text)
        for text in (
            "Notier dir, dass ich keine Nüsse vertrage.", "Vergiss nicht, das zu notieren.", "Das hast du noch nicht notiert!", "Ich kann das gerade nicht aufschreiben, notier du es.",
            "Kannst du das nicht notieren?", "Notier Nina kommt nicht.",
        ):
            self.assertFalse(turns.forbids_note(text), text)
        for text in ("Nein, danke.", "Nee, brauchst du nicht.", "Nein, ist schon gut.", "Nein, alles gut.", "Ach nein, lass mal.", "Nein, das merke ich mir selbst."):
            self.assertTrue(turns.refuses(text), text)
        for text in ("Nein, 700 Euro.", "Nein, das Dach kostet mehr.", "Ja, gern."):
            self.assertFalse(turns.refuses(text), text)

    def test_claims_about_notes(self):
        for text in ("Ist auch notiert.", "Ich notiere das.", "Ich habe die Datei erstellt.", "Der Punkt ist gelöscht.", "Ich weiß es nicht, aber ich notiere das."):
            self.assertTrue(turns.claims_note(text), text)
        for text in (
            "Okay, ich notiere das nicht.", "In Ordnung, ich schreibe das nicht auf.", "Ein Bote wurde über die Berge geschickt.",
            "In dem Dokument ist festgehalten, dass die Miete steigt.", "Ich sehe eine Rechnung der Telekom.",
        ):
            self.assertFalse(turns.claims_note(text), text)
        for text in ("Alles klar, mache ich.", "Die Datei ist erstellt.", "Erledigt.", "Ich schreibe dir die Zusammenfassung als PDF.", "Das steht jetzt im Notizbuch.", "Das PDF ist jetzt fertig."):
            self.assertEqual((turns.claims_note(text), turns.claims_note(text, ordered=False)), (True, False), text)
        for text in ("Ich habe das Holz entfernt.", "Dann schreibe ich nicht mehr mit.", "In Ordnung, dann höre ich auf.", "Gern, ab jetzt schreibe ich mit."):
            self.assertTrue(turns.claims_note(text, writing=True), text)
        self.assertFalse(turns.claims_note("Kreta ist gut drei Flugstunden entfernt.", ordered=False))
        self.assertTrue(turns.claims_note("Ich schreibe nicht mehr mit.", writing=True))
        self.assertFalse(turns.claims_action("Der Mond ist im Schnitt 384400 Kilometer von der Erde entfernt."))
        self.assertTrue(turns.claims_action("Ich habe den Termin entfernt."))
        for text in ("Der Große Garten wurde ab 1676 angelegt.", "Super, dann ist das auch erledigt!"):
            self.assertFalse(turns.claims_action(text), text)
        for text in ("Alles klar, der Termin ist gelöscht, damit ist das erledigt.", "Der Betrag wurde auf 1500 geändert."):
            self.assertTrue(turns.claims_action(text), text)
        for text in ("Klar, ich habe Butter auf die Einkaufsliste gesetzt.", "Butter steht jetzt auf der Liste.", "Klar, ich mache dir daraus ein PDF.", "Gern, ich fasse das in einer Word-Datei zusammen."):
            self.assertTrue(turns.claims_note(text), text)
        for text in ("Super, dann ist das ja erledigt.", "Klar, ich fasse dir das Dokument kurz zusammen."):
            self.assertFalse(turns.claims_note(text), text)

    def test_offers_that_need_an_answer(self):
        for text in ("Eine tolle Route. Soll ich das auch festhalten?", "Möchtest du, dass ich das notiere?"):
            self.assertTrue(turns.offers_note(text), text)
        for text in ("Alles klar. Soll ich mit dem Mitschreiben aufhören?", "Unter welchem Thema soll ich das notieren?", "Soll ich in deinen Notizen nachsehen?"):
            self.assertFalse(turns.offers_note(text), text)

    def test_wording_for_the_user(self):
        for text in ("Formulier mir bitte eine Antwort an den Zahnarzt.", "Schreib mir eine kurze Nachricht an Jana."):
            self.assertTrue(turns.wants_wording(text), text)
        self.assertFalse(turns.wants_wording("Ich schreibe gerade eine Mail an Jana."))

    def test_questions_about_the_model(self):
        for text in (
            "Kannst du nachsehen, mit welchem Modell du gerade läufst?", "Und was für ein Modell, ich meine, welches KI-Modell bist du?",
            "Welches Sprachmodell benutzt du?", "Bist du noch Gemma?", "Bist du jetzt Muse?", "Läuft das neue Modell schon?", "Ist Muse schon bereit?",
            "Welche KI steckt hinter dir?", "Okay. Und mit welchem Modell spreche ich gerade?", "welches modell antwortet mir gerade",
        ):
            self.assertTrue(turns.asks_for_model(text), text)
        for text in (
            "Wie geht's dir?", "Welches Modell von Miele soll ich kaufen?", "Such mir ein Modell vom Eiffelturm heraus.", "Bist du bereit?",
            "Was steht in meiner Bibliothek über lokale Sprachmodelle?", "Schreib einen Text über KI. Bist du so weit?", "Läuft die Modellbahn noch?",
        ):
            self.assertFalse(turns.asks_for_model(text), text)

    def test_questions_for_approval(self):
        for text in ("Soll ich die Notiz Milch kaufen so speichern?", "Okay, darf ich den Termin eintragen?"):
            self.assertTrue(turns.asks_to_act(text), text)
        for text in ("Was soll ich notieren?", "Soll ich dir mehr davon erzählen?", "Um wie viel Uhr soll ich das eintragen?"):
            self.assertFalse(turns.asks_to_act(text), text)

    def test_promises(self):
        for text in ("Ich suche jetzt in der Dokumentation nach der Antwort für dich.", "Alles klar, ich schaue nach.", "Gern, ich sehe kurz in den Notizen nach."):
            self.assertTrue(turns.only_promises(text), text)
        for text in ("Ich sehe einen Schreibtisch.", "Okay, das ist eine gute Frage.", "Alles klar, dann lasse ich das.", "Okay, dann notiere ich es nicht.", "Du hast morgen zwei Termine.", "Soll ich nachsehen?", "Ich finde, das klingt gut."):
            self.assertFalse(turns.only_promises(text), text)


def stream(text: str, step: int = 4) -> list[str]:
    chunker = Chunker()
    chunks = [chunk for i in range(0, len(text), step) for chunk in chunker.feed(text[i : i + step])]
    return chunks + chunker.flush()


class Steps(unittest.TestCase):
    """Auftraege mit mehreren Schritten im Agent-Modus"""

    def test_what_announces_the_next_step(self):
        for text in (
            "Ich lese jetzt den Artikel.", "Als Nächstes suche ich den Termin.", "Jetzt öffne ich die Datei.", "Moment, ich schaue nach.", "Ich sehe in deinem Kalender nach.", "Ich schaue kurz in deinen Kalender.",
            "Bei heise gibt es drei Meldungen. Ich lese jetzt die erste.", "Alles klar, ich notiere das.", "Dann hole ich noch die Adresse.", "Ich rufe die Liste ab.",
        ):  # fmt: skip
            self.assertTrue(turns.announces(text), text)
        for text in (
            "", "Bei heise gibt es drei wichtige Meldungen.", "Soll ich den Artikel lesen?", "Ich habe den Artikel gelesen.", "Ich sehe drei Termine.", "Ich sehe in deinem Kalender drei Termine.",
            "Ich lese hier, dass der Termin ausfällt.", "Wenn du willst, lese ich den Artikel.", "Ich lösche nichts.", "Der Artikel sucht eine Antwort.", "Moment.",
            "Dann nehme ich das als erledigt.", "Ich nehme an, das passt so.", "Damit mache ich Schluss.", "Ich gehe davon aus, das reicht dir.", "Ich gehe mal davon aus, das reicht.",
        ):  # fmt: skip
            self.assertFalse(turns.announces(text), text)

    def test_laughing_changes_nothing_about_the_words_beside_it(self):
        for text in ("Haha, ja.", "Hahaha, genau!", "Haha, cool.", "Ja, hihi."):
            self.assertEqual(turns.judge_overlap(text, voiced=0.8, final=True), "backchannel", text)
            self.assertEqual(turns.judge_overlap(text, voiced=0.8, final=False), "wait", text)
        self.assertEqual(turns.judge_overlap("Haha, super!", voiced=0.8, final=True, working=True), "backchannel")
        self.assertEqual(turns.judge_overlap("Haha, ja.", voiced=0.8, final=True, asked=True), "interrupt")  # Das ist seine Antwort.
        for text in ("Haha, stopp!", "Haha, nein.", "Haha, das reicht jetzt.", "Haha, und was hat er dann gesagt?"):
            self.assertEqual(turns.judge_overlap(text, voiced=0.8, final=True), "interrupt", text)
            self.assertEqual(turns.judge_overlap(text, voiced=0.8, final=True, working=True), "interrupt", text)

    def test_endless_laughing_takes_no_time(self):
        begun = time.perf_counter()
        self.assertFalse(turns.ends_laughing("ha " * 8000 + "x"))
        self.assertTrue(turns.ends_laughing("Das war gut. " + "ha " * 8000))
        self.assertLess(time.perf_counter() - begun, 0.5)

    def test_encouragement_is_no_interruption_while_nova_works(self):
        for text in ("Danke.", "Super, danke!", "Mach weiter.", "Ja, mach weiter so.", "Super.", "Lass dir Zeit.", "Okay, gut."):
            self.assertTrue(turns.cheers(text), text)
            self.assertEqual(turns.judge_overlap(text, voiced=0.8, final=False, working=True), "wait", text)
            self.assertEqual(turns.judge_overlap(text, voiced=0.8, final=True, working=True), "backchannel", text)
        for text in ("Stopp!", "Danke, das reicht.", "Nein.", "Warte mal.", "Lass das.", "Mach lieber etwas anderes.", "Wie weit bist du?"):
            self.assertFalse(turns.cheers(text), text)
            self.assertEqual(turns.judge_overlap(text, voiced=0.8, final=True, working=True), "interrupt", text)
        self.assertEqual(turns.judge_overlap("Danke.", voiced=0.8, final=True), "interrupt")  # Bei einer gewoehnlichen Antwort heisst es weiter „genug“.

    def test_yes_and_go_on(self):
        for text in ("Ja, mach weiter.", "Ja, alle.", "Ja, trag sie ein.", "Ja, lösch ihn.", "Okay, schick sie ab."):
            self.assertIs(turns.approval(text), True, text)
        for text in ("Mach weiter.", "Alle?", "Ja, aber nicht alle.", "Trag sie morgen ein."):
            self.assertIsNot(turns.approval(text), True, text)


class Names(unittest.TestCase):
    """Der Modus hiess frueher „MCP“. So heissen jetzt nur noch die Server."""

    def test_the_model_knows_the_mode_by_its_name(self):
        for mode, servers in itertools.product(("voice", "vision", "screen", "mcp"), ((), ("Kalender",))):
            text = prompts.system(Settings(mode=mode), datetime(2026, 12, 31, 12), [*servers], "")
            self.assertNotIn("Modus MCP", text)
            self.assertEqual("Agent-Modus" in text, mode != "mcp" or not servers, (mode, servers))

    def test_page_and_app_call_the_modes_the_same(self):
        page = re.findall(r'name="mode" value="(\w+)"[^>]*/><b>([^<]+)</b>', (WEB / "index.html").read_text(encoding="utf-8"))
        bar = (REPO / "android/app/src/main/kotlin/de/codepopper/nova/assist/AssistBar.kt").read_text(encoding="utf-8")
        self.assertEqual(page, re.findall(r'"(\w+)" to "([^"]+)"', next(line for line in bar.splitlines() if "val MODES" in line)))
        self.assertEqual(page[-1], ("mcp", "Agent"))


class Chunks(unittest.TestCase):
    def test_nothing_is_lost(self):
        for text in (
            "Mir geht es gut, danke. Und dir?",
            "Am 3. Januar um 14:30 Uhr trifft Dr. Vogel z. B. die Familie, d. h. alle. Danach ist Schluss.",
            "Erstens\n- Punkt eins\n- Punkt zwei\n\nEnde",
            "Wort " * 200,
        ):
            for step in (1, 3, 50, 2000):
                self.assertEqual("".join(stream(text, step)), text)

    def test_first_clause_comes_early(self):
        self.assertEqual(stream("Mir geht es gut, danke der Nachfrage. Und dir?")[0], "Mir geht es gut,")
        self.assertEqual(stream("Ja. Das mache ich gern für dich.")[0], "Ja.")
        self.assertEqual(stream("Ja, das stimmt, aber nur zum Teil.")[0], "Ja, das stimmt,")

    def test_later_chunks_are_sentences(self):
        self.assertEqual(stream("Hallo. Ich bin da, falls du mich brauchst. Bis gleich!")[1:], [" Ich bin da, falls du mich brauchst.", " Bis gleich!"])

    def test_abbreviations_and_dates_stay_together(self):
        chunks = stream("Gut. Am 3. Januar kommt Dr. Vogel, z. B. um 9 Uhr. Dann gehen wir.")
        self.assertEqual(len(chunks), 3, chunks)

    def test_long_text_is_split(self):
        self.assertTrue(all(len(chunk) <= 262 for chunk in stream("Hallo. " + "sehr langes Wort und noch eins " * 40)))


class Speakable(unittest.TestCase):
    def test_dates_and_minus_survive_every_cut(self):
        for text in ("Der Termin ist am Dienstag, 5. Januar um 10 Uhr.", "24. Dezember ist Heiligabend.", "Er kam ins Ziel, 3. Platz."):
            chunker = Chunker()
            spoken = " ".join(speakable(chunk) for chunk in [*chunker.feed(text), *chunker.flush()])
            self.assertEqual(spoken, text)
        self.assertEqual(speakable("Es sind \u22125 Grad."), "Es sind -5 Grad.")
        self.assertEqual(speakable("Eier\n2. Milch"), "Eier. Milch")

    def test_named_days(self):
        now = datetime(2026, 12, 27, 15, 20)  # Ein Sonntag
        note = lambda text: prompts.time_note(text, now, now)  # noqa: E731
        start = "Sonntag, 27. Dezember 2026, 15:20 Uhr"
        for text, days in (
            ("Was habe ich morgen vor?", ", morgen = Montag 2026-12-28"),
            ("Passt es übermorgen oder am Samstag?", ", übermorgen = Dienstag 2026-12-29, Samstag = 2027-01-02"),
            ("Hast du Mittwochabend Zeit?", ", Mittwoch = 2026-12-30"),
            ("Und nächsten Sonntag?", ", Sonntag = 2027-01-03"),
            ("Was war heute Morgen los?", ""),
            ("Guten Morgen!", ""),
            ("Was war letzten Freitag?", ""),
        ):
            self.assertEqual(note(text), start + days, text)
        self.assertEqual(note("Erzähl einen Witz."), "")

    def test_times(self):
        self.assertEqual(speakable("Um 14:30 Uhr, 09:05 Uhr oder 8:00 Uhr."), "Um 14 Uhr 30, 9 Uhr 5 oder 8 Uhr.")
        self.assertEqual(speakable("Es steht 3:20."), "Es steht 3:20.")

    def test_cleaning(self):
        for raw, wanted in (
            ("**Wichtig:** Das ist `Code` 😀!", "Wichtig: Das ist Code!"),
            ("- Milch\n- Eier\n", "Milch. Eier."),
            ("Siehe [die Doku](https://example.com/a/b).", "Siehe die Doku."),
            ("Schau auf https://www.github.com/ggml-org/llama.cpp nach.", "Schau auf github.com nach."),
            ("Das (also der Hund) bellt.", "Das, also der Hund, bellt."),
            ("Tel. 0123 456789", "Tel. null eins zwei drei, vier fünf sechs sieben acht neun"),
            ("Das sind 20 000 Euro.", "Das sind 20 000 Euro."),
            ("Am 14.01.2027 um 9:45 Uhr", "Am 14.01.2027 um 9 Uhr 45"),
            ("Mhm, verstehe.", "hm, verstehe."),
            ("Das 模型 ist gut.", "Das ist gut."),
            ("😀 …", ""),
        ):
            self.assertEqual(speakable(raw), wanted, raw)


class Remembering(unittest.TestCase):
    def filled(self) -> Memory:
        memory = Memory()
        for number in range(40):
            memory.add(Entry("user", f"Frage {number} " * 10), Entry("assistant", f"Antwort {number} " * 10))
        return memory

    def test_forgets_oldest_first_and_starts_with_user(self):
        memory = self.filled()
        before = memory.tokens()
        memory.forget(before // 3)
        self.assertLessEqual(memory.tokens(), before // 3)
        self.assertEqual(memory.entries[0].role, "user")
        self.assertIn("Antwort 39", memory.entries[-1].text)

    def test_tool_calls_are_never_torn_apart(self):
        memory = self.filled()
        call = {"id": "a", "type": "function", "function": {"name": "suche", "arguments": "{}"}}
        memory.add(Entry("user", "Such was."), Entry("assistant", calls=[call]), Entry("tool", "x" * 4000, call_id="a"), Entry("assistant", "Gefunden."))
        memory.forget(200)
        self.assertEqual([entry.role for entry in memory.entries], ["user", "assistant", "tool", "assistant"])

    def test_images(self):
        memory = Memory()
        for number in range(5):
            memory.add(Entry("user", "Was ist das?", images=(Part(b"jpeg", np.zeros((24, 32))),), note="10:00 Uhr" if number else ""), Entry("assistant", "Eine Tasse."))
        self.assertEqual(memory.drop_images(2), 3)
        self.assertEqual(memory.images(), 2)
        self.assertEqual(memory.messages()[0]["content"], "[Bild von damals] Was ist das?")
        content = memory.messages()[-2]["content"]
        self.assertEqual([part["type"] for part in content], ["image_url", "text"])


if __name__ == "__main__":
    unittest.main()
