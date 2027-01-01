"""Notizbuch, Suche, Schriftfuehrer, Verlauf und das Schreiben nebenher. Braucht kein Sprachmodell.

    .venv/Scripts/python.exe -m unittest tests.test_notes
"""

import asyncio
import contextlib
import ctypes
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import unittest.mock
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import httpx

from agent import llama, papers
from agent.feeds import Article
from agent.llama import Llama, ModelError, ToolCall
from agent.notebook import (
    SECTIONS,
    Edit,
    Notebook,
    Passage,
    compose,
    file_name,
    named_in,
    parse,
    search,
)
from agent.secretary import (
    _ONWARD,
    _PAST,
    _TALK,
    Secretary,
    _from_record,
    _names_all,
    _same_content,
    parse_edits,
)
from agent.transcript import Transcript
from agent.vault import write_atomic

TODAY = f"{datetime.now():%Y-%m-%d}"
TABLE = "| Posten | Euro |\n|---|---|\n| Holz | 600 |\n| Licht | 180 |\n"

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
_kernel32.CreateFileW.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


@contextlib.contextmanager
def held(path: Path, readable: bool = False, writable: bool = False):
    """Ein anderes Programm haelt die Datei fest. `readable`: Lesen duerfen andere trotzdem, so wie bei Word. `writable`: auch schreiben, nur nicht loeschen."""
    handle = _kernel32.CreateFileW(str(path), 0x80000000, readable | writable << 1, None, 3, 0, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        _kernel32.CloseHandle(handle)


class Folder(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.book = Notebook(self.root)

    def topic(self, name: str, *texts: str):
        topic, _ = self.book.open(name)
        topic.change([Edit(None, text) for text in texts])
        return topic

    @contextlib.contextmanager
    def standing_clock(self):
        """Alles Geschriebene traegt denselben Zeitpunkt. So ist es unter Windows, wenn der Agent zweimal kurz nacheinander schreibt."""
        moment = datetime(2026, 12, 29, 12)
        clock = unittest.mock.Mock(wraps=datetime)
        clock.now.return_value = moment

        def write(path: Path, text: str) -> None:
            write_atomic(path, text)
            os.utime(path, (moment.timestamp(), moment.timestamp()))

        with unittest.mock.patch("agent.notebook.write_atomic", write), unittest.mock.patch("agent.notebook.datetime", clock):
            yield


class Storing(Folder):
    def test_topics_that_differ_in_one_word_stay_apart(self):
        for one, other in (("Geburtstag Mama", "Geburtstag Papa"), ("Auto kaufen", "Auto verkaufen"), ("Angebot A", "Angebot B"), ("Umbau Erdgeschoss", "Umbau Obergeschoss"), ("Schule Anna", "Schule Hanna")):
            self.topic(one)
            self.assertIsNone(self.book.find(other), other)
        for name in ("Geburtstage Mama", "Geburtstag von Mama", "Umbau des Erdgeschosses"):
            self.assertIsNotNone(self.book.find(name), name)

    def test_the_whole_folder_may_vanish(self):
        self.topic("Umbau", "Eins.")
        shutil.rmtree(self.root)
        self.assertEqual(self.book.topics, [])
        self.assertEqual([point.text for point in self.topic("Garten", "Zwei.").points], ["Zwei."])

    def test_a_locked_file_does_not_cost_the_notes(self):
        self.topic("Umbau", "Eins.", "Zwei.")
        topic = Notebook(self.root).find("Umbau")
        with unittest.mock.patch.object(Path, "read_text", side_effect=PermissionError(13, "gesperrt")):
            self.assertEqual(topic.points, [])
        topic.change([Edit(None, "Drei.")])
        self.assertEqual([point.text for point in Notebook(self.root).find("Umbau").points], ["Eins.", "Zwei.", "Drei."])

    def test_notes_survive_writing_and_reading(self):
        text = "# Titel\n\n## Kernpunkte\n\n- Erstens <!-- 2026-01-02 -->\n  - Darunter\n\nEin eigener Absatz\nüber zwei Zeilen\n\n## Eigenes\n\n- Zweitens\n"
        points = parse(text)
        self.assertEqual((points[0].section, points[0].text, points[0].day, points[0].listed), ("Kernpunkte", "Erstens", "2026-01-02", True))
        self.assertEqual(points[2].text, "Ein eigener Absatz\nüber zwei Zeilen")
        self.assertEqual(parse(compose("Titel", points)), points)

    def test_names_that_windows_refuses(self):
        for title, name in (("CON", "_CON"), ("a/b:c?", "a b c"), ("...", "_"), ("Lpt1.txt", "_Lpt1.txt")):
            self.assertEqual(file_name(title), name)
        self.book.open("CON")
        self.assertTrue((self.root / "_CON" / "Notizen.md").exists())

    def test_the_same_topic_is_found_again(self):
        topic = self.topic("Werkstattumbau")
        for name in ("Werkstatt-Umbau", "werkstatt", "Der Werkstattumbau", "Notizen Werkstattumbau"):
            self.assertIs(self.book.find(name), topic, name)
        self.topic("Auto")
        self.assertIsNone(self.book.find("Autobahn"))
        journey = self.topic("Norwegenreise")
        self.assertIs(self.book.find("Reise"), journey)
        self.topic("Gartenhaus")
        self.topic("Gartenzaun")
        self.assertIsNone(self.book.find("Garten"))  # Das koennte beides sein.

    def test_a_replaced_note_stays_readable(self):
        topic = self.topic("Umbau", "Die Werkbank wird 2 Meter breit.")
        topic.change([Edit(topic.points[0], "Die Werkbank wird 2,50 Meter breit.")])
        self.assertEqual([point.text for point in topic.points], ["Die Werkbank wird 2,50 Meter breit."])
        self.assertIn("„Die Werkbank wird 2 Meter breit.“ wurde zu", (topic.folder / "Änderungen.md").read_text(encoding="utf-8"))

    def test_nothing_is_noted_twice(self):
        topic = self.topic("Umbau", "Holz kostet 600 Euro.")
        self.assertEqual(topic.change([Edit(None, "Holz kostet 600 Euro")]), 0)

    def test_nothing_gets_lost_in_the_same_moment(self):
        with self.standing_clock():
            topic = self.topic("Umbau", "Holz kostet 600 Euro.")  # Neues Thema: Hier wird zweimal kurz nacheinander geschrieben.
            topic.change([Edit(None, "Licht kostet 180 Euro.")])
            self.assertEqual([point.text for point in topic.points], ["Holz kostet 600 Euro.", "Licht kostet 180 Euro."])
            topic.change([Edit(topic.points[0], "Holz kostet 700 Euro.")])
            self.assertEqual([point.text for point in topic.points], ["Holz kostet 700 Euro.", "Licht kostet 180 Euro."])

    def test_a_locked_sheet_is_never_written_over(self):
        self.topic("Umbau", "Holz kostet 600 Euro.")
        book = Notebook(self.root)  # Nach einem Neustart hat der Agent die Notizen noch nicht gelesen.
        topic = book.find("Umbau")
        with unittest.mock.patch("agent.notebook.Path.read_text", side_effect=PermissionError):
            self.assertEqual(topic.points, [])
            for change in (lambda: topic.change([Edit(None, "Neu")]), lambda: topic.rewrite("- Neu", ""), lambda: book.rename(topic, "Werkstatt")):
                with self.assertRaises(PermissionError):
                    change()
            book.tidy(topic)
        self.assertEqual((topic.folder.name, [point.text for point in topic.points]), ("Umbau", ["Holz kostet 600 Euro."]))

    def test_only_an_empty_topic_is_tidied_away(self):
        for name in ("Mitschrift.md", "Änderungen.md", "Skizze von Hand.txt", ""):
            topic = self.topic(f"Thema {name}")
            if name:
                (topic.folder / name).write_text("Inhalt", encoding="utf-8")
            self.book.tidy(topic)
            self.assertEqual(topic.folder.exists(), bool(name), name)
        plan = self.topic("Podcast")
        (plan.folder / "Notizen.md").write_text("# Podcast\n\n## Folge 1: Der Umbau\n\n## Folge 2: Norwegen\n", encoding="utf-8")
        self.book.tidy(plan)
        self.assertIn("Norwegen", plan.text)  # Eine Gliederung ist schon Inhalt.
        bare = self.topic("Urlaub")
        self.book.remove_paper(bare.store("Plan", "word", "Text").id)
        self.book.tidy(bare)
        self.assertFalse(bare.folder.exists())  # Leere Ordner darin zaehlen nicht.

    def test_a_note_that_changes_its_section_stays(self):
        topic = self.topic("Umbau", "Holz kostet 600 Euro.")
        topic.change([Edit(None, "Der Boden bleibt.", "Offene Fragen")])
        topic.change([Edit(None, "Der Boden bleibt.", "Entscheidungen"), Edit(topic.points[1])])  # So herum nennt das Modell es meist.
        self.assertEqual([(point.section, point.text) for point in topic.points], [("Kernpunkte", "Holz kostet 600 Euro."), ("Entscheidungen", "Der Boden bleibt.")])

    def test_small_differences_make_another_note(self):
        topic = self.topic("Umbau", "Die Schraube kostet 150 Euro.", "Das Fenster bleibt zu.", "Budget 8.000 Euro")
        self.assertEqual(topic.change([Edit(None, "Die Schraube kostet 1,50 Euro."), Edit(None, "Das Fenster bleibt auf."), Edit(None, "Das Budget: 8000 Euro!")]), 2)

    def test_headings_of_the_user_stay(self):
        topic = self.topic("Umbau")
        written = "# Umbau\n\n## Bad\n\n- Fliesen raus\n### Kosten\n- 5000 Euro\n\n## Küche\n\n### Kosten\n9000 Euro\n\n## Noch zu klären\n\n## Später\n"
        (topic.folder / "Notizen.md").write_text(written, encoding="utf-8")
        self.assertEqual(len(topic.points), 4)  # Leere Ueberschriften sind keine Punkte, und „9000 Euro“ gehoert zu „### Kosten“ darueber.
        topic.change([Edit(None, "Neu.")])
        self.assertEqual(
            [line for line in topic.text.splitlines() if line],
            ["# Umbau", "## Kernpunkte", f"- Neu. <!-- {TODAY} -->", "## Bad", "- Fliesen raus", "### Kosten", "- 5000 Euro", "## Küche", "### Kosten", "9000 Euro", "## Noch zu klären", "## Später"],
        )
        self.assertEqual(compose("Umbau", parse(topic.text)), topic.text)
        before = compose("Umbau", topic.current(), stamps=False)
        topic.rewrite(before.replace("## Später\n", "").replace("## Noch zu klären\n", "## Noch zu klären\n\n- Wer malert?\n"), before)
        self.assertEqual(([point.text for point in topic.points][-1], "Später" in topic.text), ("Wer malert?", False))

    def test_other_alphabets_do_not_destroy_umlauts(self):
        topic = self.topic("Urlaub", "Größe egal.")
        file = topic.folder / "Notizen.md"
        with file.open("ab") as notes:
            notes.write("- Die Fähre nach Föhr kostet 340 €\r\n".encode("cp1252"))  # So schreibt Add-Content in der Windows PowerShell.
        topic.change([Edit(None, "Neu.")])
        self.assertEqual([point.text for point in topic.points], ["Größe egal.", "Die Fähre nach Föhr kostet 340 €", "Neu."])
        file.write_text("- Die Fähre nach Föhr\n- Später\n", encoding="utf-16")
        self.assertEqual([point.text for point in topic.points], ["Die Fähre nach Föhr", "Später"])

    def test_a_record_saved_as_utf_16_stays_readable(self):
        topic = self.topic("Urlaub", "Norwegen.")
        file = topic.folder / "Mitschrift.md"
        file.write_text("## Gestern\n\n10:00 Du: Föhr\n\n", encoding="utf-16")
        topic.keep([(datetime.now(), "Du", "Größe egal.")])
        self.assertTrue("Föhr" in topic.record and "Größe egal." in topic.record, topic.record)

    def test_one_locked_topic_does_not_stop_the_others(self):
        self.topic("Urlaub", "Norwegen.")
        topic = self.topic("Angebot: Dach?", "Holz.")
        topic.store("Plan", "word", "Text")
        with held(topic.folder / "thema.json"), self.assertLogs("agent.notebook"):
            self.assertEqual([other.title for other in Notebook(self.root).topics], ["Urlaub"])
        again = Notebook(self.root).by_id(topic.id)
        self.assertEqual((again.title, len(again.documents)), ("Angebot: Dach?", 1))

    def test_a_damaged_list_is_set_aside(self):
        topic = self.topic("Umbau", "Holz.")
        (topic.folder / "thema.json").write_text('{"id": "abc", "documents": [', encoding="utf-8")
        self.assertEqual([[point.text for point in other.points] for other in Notebook(self.root).topics], [["Holz."]])
        self.assertIn("abc", (topic.folder / "thema.defekt").read_text(encoding="utf-8"))

    def test_the_old_note_is_written_down_first(self):
        topic = self.topic("Umbau", "Holz kostet 600 Euro.")
        (topic.folder / "Änderungen.md").touch()
        with held(topic.folder / "Änderungen.md", readable=True), self.assertRaises(PermissionError):
            topic.change([Edit(topic.points[0], "Holz kostet 700 Euro.")])
        self.assertEqual([point.text for point in topic.points], ["Holz kostet 600 Euro."])

    def test_a_short_lock_is_waited_out(self):
        file, begun = self.root / "liste.json", threading.Event()
        file.write_text("alt", encoding="utf-8")

        def scan() -> None:  # Zum Beispiel ein Virenscanner
            with held(file, readable=True):
                begun.set()
                time.sleep(0.05)

        scanner = threading.Thread(target=scan)
        scanner.start()
        begun.wait()
        write_atomic(file, "neu")
        scanner.join()
        self.assertEqual(file.read_text(encoding="utf-8"), "neu")

    def test_a_moment_without_the_file_means_nothing(self):
        topic = self.topic("Umbau", "Holz.")
        topic.keep([(datetime.now(), "Du", "Eins.")])
        topic.settle(len(topic.record))
        with unittest.mock.patch.object(Path, "read_text", side_effect=FileNotFoundError):
            self.assertEqual(topic.points, [])
        self.assertEqual([point.text for point in topic.points], ["Holz."])
        with held(topic.folder / "Mitschrift.md"), self.assertRaises(PermissionError):
            topic.keep([(datetime.now(), "Du", "Zwei.")])
        topic.keep([])
        self.assertEqual(topic.waiting()[0][6:], "Du: Zwei.")  # Sonst wuerde alles noch einmal ausgewertet.

    def test_editing_while_the_agent_writes(self):
        topic = self.topic("Umbau", "Holz kostet 600 Euro.", "Licht kostet 180 Euro.", "Boden bleibt.")
        before = compose("Umbau", topic.points, stamps=False)
        topic.change([Edit(None, "Ein neuer Punkt."), Edit(topic.points[1], "Licht kostet 220 Euro.")])  # Der Agent, waehrend der Nutzer tippt
        topic.rewrite(before.replace("600", "650").replace("- Boden bleibt.\n", ""), before)
        self.assertEqual({point.text for point in topic.points}, {"Holz kostet 650 Euro.", "Licht kostet 220 Euro.", "Ein neuer Punkt."})

    def test_changes_from_another_program_are_seen(self):
        topic = self.topic("Umbau", "Alt")
        file = topic.folder / "Notizen.md"
        file.write_text("## Aufgaben\n- [ ] Strom prüfen\n", encoding="utf-8")
        self.assertEqual([(point.section, point.text) for point in topic.points], [("Aufgaben", "[ ] Strom prüfen")])

    def test_everything_is_there_after_a_restart(self):
        topic = self.topic("Umbau", "Ein Punkt.")
        topic.keep([(datetime.now(), "Du", "Hallo\nWelt")])
        document = topic.store("Plan", "word", "# Plan\n\nText")
        again = Notebook(self.root).by_id(topic.id)
        self.assertEqual((again.title, again.points, again.record, again.documents), (topic.title, topic.points, topic.record, [document]))
        self.assertIn("Du: Hallo Welt", again.record)

    def test_a_folder_made_by_hand_becomes_a_topic(self):
        (self.root / "Von Hand").mkdir()
        (self.root / "Von Hand" / "Notizen.md").write_text("- Ein Punkt\n", encoding="utf-8")
        (self.root / "Kaputt").mkdir()
        (self.root / "Kaputt" / "thema.json").write_text("{", encoding="utf-8")
        self.assertEqual([topic.title for topic in Notebook(self.root).topics], ["Von Hand"])

    def test_rename_and_remove(self):
        topic, other = self.topic("Umbau", "Ein Punkt."), self.topic("Urlaub")
        self.book.rename(topic, "Werkstatt")
        self.assertEqual((topic.folder.name, topic.text.splitlines()[0]), ("Werkstatt", "# Werkstatt"))
        with self.assertRaises(ValueError):
            self.book.rename(topic, "urlaub")
        self.book.remove(topic)
        self.assertEqual(self.book.topics, [other])
        self.assertTrue(next((self.root / ".papierkorb").iterdir()).joinpath("Notizen.md").exists())
        self.assertEqual(Notebook(self.root).topics[0].title, "Urlaub")

    def test_a_document_keeps_its_older_version(self):
        topic = self.topic("Umbau")
        document = topic.store("Plan", "word", "Alt")
        topic.export(document)
        self.assertIs(topic.store("Plan", "pdf", "Neu", topic.paper("Plan")), document)
        topic.export(document)
        files = {path.name for path in (topic.folder / "Dateien").rglob("*.*")}
        self.assertEqual(len(files), 4, files)  # Word, PDF, Quelle und deren alte Fassung
        self.assertEqual(topic.source(document), "Neu")
        self.book.remove_paper(document.id)
        self.assertEqual(topic.documents, [])

    def test_what_the_user_wrote_into_a_file_stays(self):
        topic = self.topic("Umbau")
        document = topic.store("Plan", "text", "Erst das Dach.")
        topic.export(document)
        file = topic.folder / "Dateien" / "Plan.txt"
        self.assertFalse(topic.edited(document, "text"))
        file.write_text("Erst das Dach. Von Hand ergänzt.", encoding="utf-8")
        os.utime(file, (time.time() + 3600, time.time() + 3600))
        self.assertTrue(topic.edited(document, "text"))
        topic.export(topic.store("Plan", "text", "Beginn im März.", document))
        older = next(path for path in (topic.folder / "Dateien" / "Quelle").iterdir() if path.suffix == ".txt")
        self.assertEqual((older.read_text(encoding="utf-8"), "März" in file.read_text(encoding="utf-8-sig")), ("Erst das Dach. Von Hand ergänzt.", True))
        self.assertFalse(topic.edited(document, "text"))

    def test_a_file_of_the_user_is_left_alone(self):
        topic = self.topic("Umbau")
        (topic.folder / "Dateien").mkdir()
        own = topic.folder / "Dateien" / "Angebot.docx"
        own.write_text("unterschrieben", encoding="utf-8")
        document = topic.store("Angebot", "word", "Text")
        topic.export(document)
        self.assertEqual((document.name, own.read_text(encoding="utf-8")), ("Angebot 2", "unterschrieben"))

    def test_a_file_open_in_another_program_gets_a_neighbour(self):
        topic = self.topic("Umbau")
        document = topic.store("Plan", "text", "Alt")
        topic.export(document)
        with held(topic.folder / "Dateien" / "Plan.txt", readable=True):
            topic.export(topic.store("Plan", "text", "Neu", document))
        self.assertEqual(sorted(path.name for path in (topic.folder / "Dateien").glob("*.txt")), ["Plan 2.txt", "Plan.txt"])

    def test_a_file_that_was_not_written_is_not_listed(self):
        topic = self.topic("Umbau")
        with unittest.mock.patch("agent.notebook.write_atomic", side_effect=PermissionError), self.assertRaises(PermissionError):
            topic.store("Plan", "word", "Text")
        self.assertEqual(topic.documents, [])

    def test_formats_start_with_the_wanted_one(self):
        topic = self.topic("Umbau")
        shown = topic.store("Kosten", "excel", TABLE).describe()["formats"]
        self.assertEqual((shown[0]["format"], shown[0]["name"], len(shown)), ("excel", "Kosten.xlsx", len(papers.FORMATS)))
        self.assertNotIn("csv", [entry["format"] for entry in topic.store("Brief", "word", "Nur Text").describe()["formats"]])


    def test_other_numbers_mean_another_topic(self):
        self.topic("Urlaub 2026", "Norwegen.")
        self.assertIsNone(self.book.find("Urlaub 2027"))
        self.assertEqual(self.book.find("Urlaub").title, "Urlaub 2026")
        self.topic("Gespräch vom 27.12.2026")
        self.assertIsNone(self.book.find("Gespräch vom 28.12.2026"))

    def test_similar_titles_are_different_files(self):
        topic = self.topic("Umbau")
        for title in ("Einkaufsliste Montag", "Protokoll 27.12.2026", "Angebot 1", "Zusammenfassung Urlaub", "Kosten-Übersicht"):
            topic.store(title, "word", "Text")
        for title in ("Einkaufsliste Dienstag", "Protokoll 28.12.2026", "Angebot 2", "Zusammenfassung Umbau"):
            self.assertIsNone(topic.paper(title), title)
        for title, known in (("Kostenübersicht", "Kosten-Übersicht"), ("einkaufslisten montag", "Einkaufsliste Montag"), ("Kosten der Übersicht", "Kosten-Übersicht")):
            self.assertEqual(topic.paper(title).title, known)

    def test_text_of_the_user_stays_complete(self):
        topic = self.topic("Umbau", "Eins.")
        topic.rewrite("# Einkauf\n- Milch\n24. Dezember: Essen bei Oma\n25. Dezember: Gans\n\n#wichtig Elektriker anrufen", topic.text)
        self.assertEqual([(point.section, point.text) for point in topic.points], [("Einkauf", "Milch"), ("Einkauf", "24. Dezember: Essen bei Oma"), ("Einkauf", "25. Dezember: Gans"), ("Einkauf", "#wichtig Elektriker anrufen")])
        topic.change([Edit(None, "Neu.")])
        self.assertEqual(Notebook(self.root).topics[0].points, topic.points)
        self.assertEqual(len(topic.points), 5)

    def test_a_copied_folder_does_not_replace_the_original(self):
        topic = self.topic("Umbau", "Eins.")
        shutil.copytree(topic.folder, self.root / "Umbau - Kopie")
        shutil.copytree(topic.folder, self.root / "Alter Umbau")
        with self.assertLogs("agent.notebook"):
            self.assertEqual([topic.folder.name for topic in Notebook(self.root).topics], ["Umbau"])

    def test_a_folder_renamed_or_deleted_by_hand(self):
        topic = self.topic("Umbau", "Eins.")
        topic.folder.rename(self.root / "Mein Umbau")
        self.assertEqual(search(self.book.passages(), "Eins")[0].text, "Kernpunkte: Eins.")
        self.assertIs(self.book.find("Umbau"), topic)
        self.assertEqual((topic.folder.name, [point.text for point in topic.points]), ("Mein Umbau", ["Eins."]))
        shutil.rmtree(topic.folder)
        self.assertEqual(self.book.topics, [])

    def test_only_upper_and_lower_case_changes(self):
        topic = self.topic("Norwegen reise")
        self.book.rename(topic, "Norwegen Reise")
        self.assertEqual([folder.name for folder in self.root.iterdir()], ["Norwegen Reise"])

    def test_deleting_one_file_leaves_the_others(self):
        topic = self.topic("Umbau")
        one, other = topic.store("Bericht 1", "word", "Eins"), topic.store("Bericht 1.10.2026", "word", "Zwei")
        for document in (one, other):
            topic.export(document)
        self.book.remove_paper(one.id)
        self.assertEqual(sorted(path.name for path in (topic.folder / "Dateien").rglob("*.*")), ["Bericht 1.10.2026.docx", "Bericht 1.10.2026.md"])

    def test_a_locked_file_is_not_half_deleted(self):
        topic = self.topic("Umbau")
        document = topic.store("Plan", "word", "Eins")
        topic.export(document)
        with unittest.mock.patch("agent.notebook.os.rename", side_effect=PermissionError), self.assertRaisesRegex(ValueError, "anderen Programm"):
            self.book.remove_paper(document.id)
        self.assertEqual(topic.documents, [document])
        self.book.remove_paper(document.id)
        self.assertEqual([path for path in (topic.folder / "Dateien").rglob("*") if path.is_file()], [])


class Searching(Folder):
    def test_a_revised_file_is_read_again(self):
        with self.standing_clock():
            topic = self.topic("Umbau")
            document = topic.store("Kosten", "word", "Licht kostet 180 Euro.")
            self.assertIn("180", search(self.book.passages(), "Licht Kosten")[0].text)
            topic.store("Kosten", "word", "Licht kostet 220 Euro.", document)
            self.assertIn("220", search(self.book.passages(), "Licht Kosten")[0].text)

    def test_changes_by_hand_are_found(self):
        topic = self.topic("Umbau", "Holz kostet 600 Euro.")
        topic.keep([(datetime.now(), "Du", "Hallo.")])
        topic.store("Plan", "word", "Der Elektriker heißt Schmidt.")
        self.book.passages()  # Ab hier ist alles schon einmal gelesen.
        notes, stamp = topic.folder / "Notizen.md", (topic.folder / "Notizen.md").stat().st_mtime_ns
        for file, text, later, word in (
            (notes, "- Boden aus Eiche, von Hand\n", 0, "Eiche"),  # Im selben Moment, dann verraet es nur die Groesse.
            (notes, "- Boden aus Fichte, v. Hand\n", 10**9, "Fichte"),  # Gleich gross, dann verraet es nur der Zeitpunkt.
            (topic.folder / "Mitschrift.md", "12:00 Du: Und Kirsche.\n\n", 10**9, "Kirsche"),
            (topic.folder / "Dateien" / "Quelle" / "Plan.md", "Der Elektriker heißt Petersen.", 10**9, "Petersen"),
        ):
            file.write_text(text, encoding="utf-8")
            os.utime(file, ns=(stamp + later, stamp + later))
            self.assertTrue(search(self.book.passages(), word), word)

    def test_what_was_locked_is_found_again(self):
        self.topic("Umbau", "Holz.").keep([(datetime.now(), "Du", "Die Absaugung braucht Drehstrom.")])
        book = Notebook(self.root)
        record = book.find("Umbau").folder / "Mitschrift.md"
        with held(record):
            self.assertEqual(book.passages(), [])
        self.assertTrue(search(book.passages(), "Drehstrom"))
        with held(record), (book.find("Umbau").folder / "Notizen.md").open("a", encoding="utf-8") as notes:
            notes.write("- Neu\n")
            notes.flush()
            self.assertTrue(search(book.passages(), "Drehstrom"))  # So lange gilt, was er schon kennt.

    def test_finds_inflected_and_compound_words(self):
        self.topic("Werkstattumbau", "Die Absauganlage braucht Drehstrom.", "Die Werkbank kommt ans Fenster.")
        self.topic("Urlaub", "Die Fähre nach Föhr kostet 340 Euro.")
        for query, wanted in (("Absaugung", "Drehstrom"), ("Fähren Kosten", "340"), ("Werkbänke", "Fenster"), ("Faehre", "Föhr")):
            hits = search(self.book.passages(), query)
            self.assertTrue(hits and wanted in hits[0].text, f"{query}: {[hit.text for hit in hits]}")

    def test_no_hits_for_something_else(self):
        self.topic("Werkstattumbau", "Die Werkbank kommt ans Fenster.")
        self.assertEqual(search(self.book.passages(), "Zahnarzt"), [])
        self.assertEqual(search(self.book.passages(), "der und die"), [])

    def test_stays_quick_with_a_full_notebook(self):
        words = [f"Wort{number:x}{number % 97}ung" for number in range(4000)]
        passages = [Passage.of("Thema", "Mitschrift", "", " ".join(words[(number * 7 + step) % 4000] for step in range(20))) for number in range(5000)]
        begun = time.perf_counter()
        search(passages, "Drehstrom Absauganlage Elektriker Anschluss Werkstatt")
        self.assertLess(time.perf_counter() - begun, 1.0)


class Reading(unittest.TestCase):
    """Was das Modell an Aenderungen ausgibt"""

    def test_all_kinds_of_edits(self):
        points = parse("- Eins\n- Zwei\n- Drei\n")
        edits = parse_edits("ANDERES: Auto\nNEU Aufgaben: Anrufen\n- **ERSETZE 2:** Zwei neu\nSTREICHE 1, 3\nERSETZE 9: gibt es nicht\nNICHTS", points)
        self.assertEqual([(edit.old and edit.old.text, edit.text, edit.section) for edit in edits], [(None, "Anrufen", "Aufgaben"), ("Zwei", "Zwei neu", SECTIONS[0]), ("Eins", "", SECTIONS[0]), ("Drei", "", SECTIONS[0])])

    def test_only_the_named_points_are_crossed_out(self):
        """Haengt das Modell den Wortlaut an, sind die Zahlen darin keine Punkte."""
        points = parse("".join(f"- Punkt {number}\n" for number in range(1, 31)))
        for line, wanted in (
            ("STREICHE 3. Das Treffen am 24.12.", [3]), ("STREICHE 3: Das Treffen am 24.12.", [3]), ("STREICHE 3 Treffen am 24.12.", [3]), ("STREICHE 3 – Treffen um 12", [3]),
            ("STREICHE 1, 3", [1, 3]), ("STREICHE 3 und 5", [3, 5]), ("STREICHE 1, 2 und 4.", [1, 2, 4]), ("STREICHE Nr. 3", [3]), ("STREICHE Punkt 3 und Punkt 5", [3, 5]),
            ("STREICHE 3 (Treffen am 24.)", [3]), ("STREICHE", []), ("STREICHE: 7", [7]), ("**STREICHE 4**", [4]),
        ):  # fmt: skip
            self.assertEqual([edit.old.text for edit in parse_edits(line, points)], [f"Punkt {number}" for number in wanted], line)

    def test_sloppy_forms(self):
        edits = parse_edits("Aufgaben:\n- Eins\n- Zwei\nNEU Offene Fragen: (Keine neuen Fragen)\n**Entscheidungen**: Drei\nIrgendein Satz", [])
        self.assertEqual([(edit.section, edit.text) for edit in edits], [("Aufgaben", "Eins"), ("Aufgaben", "Zwei"), ("Entscheidungen", "Drei")])

    def test_a_note_without_a_section_stays_whole(self):
        for line, wanted in (
            ("NEU: Der Elektriker kommt um 10:30 Uhr.", ("Kernpunkte", "Der Elektriker kommt um 10:30 Uhr.")),
            ("NEU Kernpunkte - Der Elektriker kommt am Montag.", ("Kernpunkte", "Der Elektriker kommt am Montag.")),
            ("NEU [Aufgaben] Anrufen", ("Aufgaben", "Anrufen")), ("NEU [Aufgaben]: Anrufen", ("Aufgaben", "Anrufen")), ("NEU **Aufgaben:** Anrufen", ("Aufgaben", "Anrufen")),
            ("NEU Offene Frage: Wer malert?", ("Offene Fragen", "Wer malert?")), ("NEU Termine: Montag um neun", ("Kernpunkte", "Termine: Montag um neun")),
            ("NEU Aufgaben verteilen wir am Montag.", ("Kernpunkte", "Aufgaben verteilen wir am Montag.")),
        ):  # fmt: skip
            self.assertEqual([(edit.section, edit.text) for edit in parse_edits(line, [])], [wanted], line)

    def test_which_topic_means_all(self):
        for name in ("alle", "Alles", "das Gespräch", "unser Gespräch von heute", "Werkstatt, Urlaub und Oma"):
            self.assertTrue(_names_all(name), name)
        for name in ("Werkstattumbau", "Allergie", "Alle Jahre wieder", "Haus und Garten", "Bewerbungsgespräch"):
            self.assertFalse(_names_all(name), name)

    def test_which_talk_is_meant(self):
        for text in (
            "Kannst du dokumentieren, was wir gerade besprochen haben?", "Halte fest, worüber wir uns unterhalten haben.", "Notiere das Wichtigste aus unserem Gespräch.",
            "Fass das Gespräch zusammen und notiere es.", "Schreib das Besprochene auf.", "Halte fest, was wir zum Bad geredet haben.",
        ):
            self.assertTrue(_TALK.search(text), text)
        for text in (
            "Notiere bitte, das Gespräch mit dem Chef ist am Dienstag um zehn.", "Notiere: Ich habe mit Frau Weber gesprochen, das Angebot liegt bei 800 Euro.",
            "Notier unter Umbau, dass ich mit dem Elektriker gesprochen habe.", "Merk dir, das Gespräch ist am Dienstag.", "Notiere, wir haben mit Frau Weber gesprochen.",
            "Dokumentiere bitte, was wir heute mit dem Architekten besprochen haben.", "Dokumentiere bitte, was der Architekt heute mit mir besprochen hat.",
        ):
            self.assertFalse(_TALK.search(text), text)
        for text, past in (
            ("Halte fest, was wir bis jetzt besprochen haben.", True), ("Ich habe mit dem Planer gesprochen. Dokumentiere bitte, was ich dir dazu erzähle.", False),
            ("Halte fest, was ich gerade mit dir über das Bad besprochen habe.", True), ("Dokumentiere bitte alles, was ich dir gerade erzählt habe.", True),
            ("Halte fest, was wir zum Gespräch mit dem Chef besprochen haben.", True), ("Schreib bitte auf, was ich gerade mit dir besprochen habe.", True),
            ("Schreib bitte mit und halte auch fest, was wir schon besprochen haben.", False),
            ("Wir haben uns gestern über die Küche unterhalten. Protokollier bitte alles, was ich dir jetzt dazu erzähle.", False),
        ):
            self.assertEqual(bool(_PAST.search(text) and not _ONWARD.search(text)), past, text)

    def test_topics_named_by_the_user(self):
        for title, text in (("Bad", "Halte fest, was wir zum Bad besprochen haben."), ("Badsanierung", "Halte fest, was wir zum Bad besprochen haben."), ("Projekt", "Was war zum Projekt?"), ("Oma", "Schreib das zu Oma auf."), ("Werkstattumbau", "Es geht um den Umbau der Werkstatt.")):
            self.assertTrue(named_in(title, text), title)
        self.assertFalse(named_in("Planung", "Dokumentiere bitte alles, was wir besprochen haben."))
        self.assertFalse(named_in("Bad", "Ich war baden."))
        for title, text in (("Ausflug", "Notiere das Wichtigste aus unserem Gespräch."), ("Sommerfest", "Halte bitte alles fest."), ("Nebenkosten", "Halte fest, was wir eben besprochen haben.")):
            self.assertFalse(named_in(title, text), title)  # So klingt die Bitte selbst.

    def test_days_are_counted_from_the_day_of_the_talk(self):
        record = "## Dienstag, 22. Dezember 2026\n\n10:00 Du: Hallo.\n\n10:01 Du: Morgen um 9 kommt der Elektriker.\n\n"
        self.assertEqual(_from_record(record, record.index("10:01")).splitlines(), ["[Dienstag, 22. Dezember 2026]", "Nutzer: Morgen um 9 kommt der Elektriker. (morgen = Mittwoch 23.12.2026)"])
        self.assertEqual(_from_record("10:01 Du: Morgen kommt er."), "Nutzer: Morgen kommt er.")

    def test_only_another_format(self):
        for order in ("Dieselbe Datei als PDF", "Bitte auch als Word", "gleicher Inhalt"):
            self.assertTrue(_same_content(order), order)
        self.assertFalse(_same_content("Als PDF, aber mit den neuen Kosten"))


class Keeping(Folder):
    """Der Verlauf auf der Festplatte"""

    def setUp(self):
        super().setUp()
        self.file = self.root / "verlauf.jsonl"

    def talk(self, transcript: Transcript, turn: int, text: str, answer: str) -> None:
        transcript.apply({"type": "user_final", "turn": turn, "text": text, "frame": 3, "typed": False})
        transcript.apply({"type": "agent_begin", "turn": turn, "id": turn})
        transcript.apply({"type": "agent_text", "id": turn, "text": answer})
        transcript.apply({"type": "agent_end", "id": turn, "text": answer, "cut": False})

    def test_survives_a_restart(self):
        first = Transcript(self.file)
        self.talk(first, 1, "Hallo", "Guten Tag.")
        for state in ("running", "done"):
            first.apply({"type": "tool", "id": "t1", "server": "Kalender", "title": "Lesen", "args": {}, "state": state, "text": "geheim"})
        self.assertEqual(first.items[-1]["state"], "done")
        first.apply({"type": "note", "id": "n1", "action": "file", "state": "running", "text": "Plan", "topic": {"id": "x", "title": "Umbau"}, "file": None})
        self.assertNotIn("geheim", self.file.read_text(encoding="utf-8"))
        with self.file.open("a", encoding="utf-8") as file:
            file.write('{"kind": "user", "tu')  # Absturz mitten im Schreiben
        again = Transcript(self.file)
        self.assertEqual([item["kind"] for item in again.items], ["user", "agent", "note"])
        self.assertEqual((again.items[0]["frame"], again.items[2]["state"], again.forgotten, again.last("turn"), again.last("id")), (None, "error", 2, 1, 1))
        self.talk(again, 2, "Noch da?", "Ja.")
        self.assertEqual(len(Transcript(self.file).items), 5)

    def test_forgetting_removes_the_file(self):
        transcript = Transcript(self.file)
        self.talk(transcript, 1, "Hallo", "Tag.")
        transcript.clear()
        self.assertFalse(self.file.exists())
        self.talk(transcript, 2, "Hallo", "Tag.")
        self.assertTrue(self.file.exists())
        transcript.keep(None)
        self.assertFalse(self.file.exists())
        self.talk(transcript, 3, "Hallo", "Tag.")
        self.assertFalse(self.file.exists())


    def test_forgetting_while_another_program_has_the_file_open(self):
        """Sonst staende nach dem naechsten Start alles wieder da, was der Nutzer fuer geloescht haelt."""
        transcript = Transcript(self.file)
        self.talk(transcript, 1, "Hallo", "Tag.")
        with held(self.file, readable=True, writable=True):
            self.assertTrue(transcript.clear())
        self.assertEqual((transcript.items, Transcript(self.file).items), ([], []))
        self.talk(transcript, 2, "Hallo", "Tag.")
        with held(self.file):
            self.assertFalse(transcript.clear())
        self.assertEqual((transcript.items, len(Transcript(self.file).items)), ([], 2))
        self.assertTrue(transcript.clear())
        self.assertEqual(Transcript(self.file).items, [])
        self.talk(transcript, 3, "Hallo", "Tag.")
        with held(self.file, readable=True, writable=True):
            self.assertTrue(transcript.keep(None))
        self.talk(transcript, 4, "Geheim", "Tag.")
        self.assertEqual(self.file.read_text(encoding="utf-8"), "")

    def test_a_tool_that_ends_after_forgetting_does_not_come_back(self):
        transcript = Transcript()
        report = {"type": "tool", "id": "t1", "server": "Mail", "title": "Senden", "args": {"text": "geheim"}, "text": ""}
        transcript.apply(report | {"state": "running"})
        transcript.clear()
        for state in ("background", "cancelled", "done", "error"):
            transcript.apply(report | {"state": state})
        self.assertEqual(transcript.items, [])


class Desk(Folder):
    """Der Schriftfuehrer mit vorgegebenen Antworten des Modells"""

    def setUp(self):
        super().setUp()
        self.answers, self.tasks, self.sent, self.news = [], [], [], []
        self.transcript = Transcript()
        self.desk = Secretary(self.book, self.transcript, self.write, self.sent.append, self.news.append)
        self.turn = 0

    async def write(self, messages, max_tokens, on_text):
        self.tasks.append(messages[-1]["content"])
        answer = self.answers.pop(0) if self.answers else "NICHTS"
        if isinstance(answer, Exception):
            raise answer
        if on_text:
            on_text(len(answer))
        return answer, True

    def say(self, text: str, answer: str = "Gut.") -> None:
        self.turn += 1
        for message in (
            {"type": "user_final", "turn": self.turn, "text": text, "frame": None, "typed": False},
            {"type": "agent_begin", "turn": self.turn, "id": self.turn},
            {"type": "agent_end", "id": self.turn, "text": answer, "cut": False},
        ):
            if said := self.transcript.apply(message):
                self.desk.listen(said)

    def call(self, name: str, **arguments: str) -> str:
        return self.desk.run(ToolCall("1", name, json.dumps(arguments)))

    async def finish(self) -> None:
        """Alle Arbeiten erledigen, auch die sonst erst nach einer Pause anstehen."""
        self.desk._heard_at = -1000.0
        worker = asyncio.create_task(self.desk.work())
        async with asyncio.timeout(10):
            while self.desk.busy or self.desk._behind:
                await asyncio.sleep(0.01)
        worker.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await worker

    def notes(self, title: str) -> list[str]:
        return [point.text for point in self.book.find(title).points]

    async def test_a_single_note(self):
        self.assertIn("Notiert unter „Umbau“", self.call("notieren", thema="Umbau", text="Holz kostet 600 Euro.", art="kernpunkt"))
        self.assertIn("steht schon", self.call("notieren", thema="Umbau", text="Holz kostet 600 Euro.", art="kernpunkt"))
        self.assertEqual(self.notes("Umbau"), ["Holz kostet 600 Euro."])

    # --- Gelesene Artikel

    def read(self, minutes: float = 0) -> None:
        self.desk.articles = lambda: [Article("Neuer Kernel", "Blatt", "Der Kernel 7.4 spart Strom. " * 10, at=time.time() + 1 - 60 * minutes)]

    async def test_a_document_knows_the_articles_that_were_read(self):
        self.read()
        self.say("Mach mir ein PDF daraus.")
        self.call("datei_erstellen", titel="Kernel", format="pdf", auftrag="Zusammenfassung", thema="Technik")
        await self.finish()
        self.assertRegex(self.tasks[-1], r"„Neuer Kernel“ \(Blatt\)(.|\n)*Der Kernel 7\.4 spart Strom")
        self.read(minutes=30)
        for order, known in (("Mach mir aus den Artikeln ein PDF.", True), ("Schreib mir eine Einladung.", False)):
            self.say(order)
            self.call("datei_erstellen", titel="Kernel", format="pdf", auftrag="Kurz", thema="Technik")
            await self.finish()
            self.assertEqual("spart Strom" in self.tasks[-1], known, order)

    async def test_notes_know_the_articles_that_were_read(self):
        self.answers = ["NEU Kernpunkte: Der Kernel 7.4 spart Strom."]
        self.say("Lies den Artikel über den Kernel.", "Der Kernel ist da.")
        self.read()
        self.say("Halte zum Kernel fest, was in dem Artikel steht.")
        self.call("mitschreiben", thema="Kernel", weiter="nein")
        await self.finish()
        self.assertTrue(any("spart Strom" in task for task in self.tasks))
        self.assertEqual(self.notes("Kernel"), ["Der Kernel 7.4 spart Strom."])

    async def test_a_note_about_another_talk_is_just_a_note(self):
        self.say("Meine Schwester will sich trennen.")
        self.say("Notiere bitte, das Gespräch mit dem Chef ist am Dienstag um zehn.")
        self.assertIn("Notiert", self.call("notieren", thema="Termine", text="Das Gespräch mit dem Chef ist am Dienstag um zehn.", art="kernpunkt"))
        self.say("Notier dir, das Gespräch in der Schule wurde auf Freitag verschoben.")
        self.assertIn("Notiert", self.call("notieren", thema="Termine", text="Das Gespräch in der Schule wurde auf Freitag verschoben.", art="kernpunkt"))
        self.assertEqual((len(self.book.topics), self.desk.busy), (1, False))

    async def test_a_report_on_another_topic_is_left_alone(self):
        building = self.topic("Umbau", "Holz.")
        building.store("Bericht", "word", "Text zum Umbau")
        self.answers = ["Text zum Urlaub"]
        self.call("datei_erstellen", titel="Bericht", format="word", auftrag="Ausführlicher Bericht über den Urlaub", thema="Urlaub")
        await self.finish()
        self.assertEqual({topic.title: [topic.source(document) for document in topic.documents] for topic in self.book.topics}, {"Umbau": ["Text zum Umbau"], "Urlaub": ["Text zum Urlaub"]})

    async def test_a_summary_belongs_to_the_topic_at_hand(self):
        building = self.topic("Umbau", "Holz.")
        building.store("Zusammenfassung", "word", "Text zum Umbau")
        self.call("mitschreiben", thema="Urlaub", weiter="ja")
        self.say("Die Fähre kostet 340 Euro.")
        self.say("Schreib mir davon eine Zusammenfassung als PDF.")
        self.call("datei_erstellen", titel="Zusammenfassung", format="pdf", auftrag="Zusammenfassung als PDF")
        self.call("mitschreiben_beenden")
        self.answers = ["Text zum Urlaub"] * 3
        await self.finish()
        self.assertEqual(self.book.find("Umbau").source(self.book.find("Umbau").documents[0]), "Text zum Umbau")
        self.assertEqual([document.format for document in self.book.find("Urlaub").documents], ["pdf"])

    async def test_a_file_made_without_a_topic_is_revised(self):
        self.answers = ["Alt", "Neu"]
        self.call("datei_erstellen", titel="Packliste", format="word", auftrag="Packliste für den Urlaub")
        await self.finish()
        self.call("datei_erstellen", titel="Packliste", format="word", auftrag="Gummistiefel ergänzen", thema="Norwegenurlaub")
        await self.finish()
        self.assertEqual([[topic.source(document) for document in topic.documents] for topic in self.book.topics], [["Neu"]])
        self.assertIn("Alt", self.tasks[1])

    async def test_what_could_not_be_written_is_added_later(self):
        self.call("mitschreiben", thema="Umbau", weiter="ja")
        topic = self.desk.topic
        (topic.folder / "Mitschrift.md").mkdir()
        self.say("Der Elektriker kommt am Montag.")
        self.call("mitschreiben_beenden")
        with unittest.mock.patch("agent.secretary._RETRY", 0.05):
            worker = asyncio.create_task(self.finish())
            await asyncio.sleep(0.2)
            (topic.folder / "Mitschrift.md").rmdir()
            await worker
        self.assertEqual(topic.record.count("Der Elektriker kommt am Montag."), 1)
        self.assertIn("Elektriker", self.tasks[0])

    async def test_a_locked_sheet_costs_no_work(self):
        self.call("mitschreiben", thema="Umbau", weiter="ja")
        self.say("Der Elektriker kommt am Montag.")
        self.call("mitschreiben_beenden")
        self.answers = ["NEU Kernpunkte: Der Elektriker kommt am Montag."]
        topic, other = self.book.find("Umbau"), self.topic("Urlaub")
        for name, readable in (("Notizen.md", True), ("thema.json", True), ("Mitschrift.md", False)):
            with held(topic.folder / name, readable):
                self.assertEqual([self.desk._due() for _ in range(7)], [None] * 7)
                self.assertFalse(self.desk.busy)  # Deswegen muss das Sprachmodell nicht geladen bleiben.
            self.assertIs(self.desk._due(), topic)
        self.assertEqual(len([message for message in self.sent if message["type"] == "notice"]), 3)  # Je Sperre einmal
        topic.mix()
        with held(other.folder / "Notizen.md", readable=True):
            self.assertIsNone(self.desk._due())  # Ein gemischtes Gespraech kann auch dorthin gehoeren.
        topic._saved.mixed = False
        await self.finish()
        self.assertEqual((self.notes("Umbau"), len(self.tasks)), (["Der Elektriker kommt am Montag."], 1))

    async def test_an_order_for_a_locked_topic(self):
        topic = self.topic("Umbau", "Holz kostet 600 Euro.")
        topic.keep([(datetime.now(), "Du", "Licht kostet 180 Euro.")])
        self.answers = ["Der Plan"]
        with held(topic.folder / "Notizen.md", readable=True):
            self.call("notizen_aendern", thema="Umbau", auftrag="Holz kostet 700 Euro.")
            self.call("datei_erstellen", titel="Plan", format="text", auftrag="Ein Plan", thema="Umbau")
            self.desk._behind.clear()
            await self.finish()
        self.assertEqual([(message["state"], message["text"]) for message in self.sent if message["type"] == "note"][2:], [("error", "Notizen ändern: Eine Datei davon ist gerade in einem anderen Programm offen."), ("done", "Plan")])
        self.assertEqual(len(self.tasks), 1)
        self.assertTrue("600" in self.tasks[0] and "180" in self.tasks[0])  # Der Wortlaut steht dabei, auch wenn er noch nicht in den Notizen ist.

    async def test_a_file_ordered_for_a_topic_without_notes(self):
        self.say("Ich will vielleicht einen Podcast machen.")
        self.say("Halte fest, was wir zum Podcast besprochen haben, und schreib mir ein Konzept dazu.")
        self.call("mitschreiben", thema="Podcast", weiter="nein")
        self.call("datei_erstellen", titel="Konzept", format="text", auftrag="Ein Konzept", thema="Podcast")
        self.answers = ["NICHTS", "Das Konzept"]
        await self.finish()
        self.assertEqual([[document.title for document in topic.documents] for topic in self.book.topics], [["Konzept"]])

    async def test_another_format_needs_the_text(self):
        topic = self.topic("Umbau", "Holz.")
        topic.export(topic.store("Plan", "text", "Erst das Dach."))
        shutil.rmtree(topic.folder / "Dateien" / "Quelle")
        self.assertIn("gibt es nicht mehr", self.call("datei_erstellen", titel="Plan", format="pdf", auftrag="Bitte auch als PDF"))
        self.assertFalse(self.desk.busy)
        self.assertIn("Erst das Dach", (topic.folder / "Dateien" / "Plan.txt").read_text(encoding="utf-8-sig"))

    async def test_the_user_learns_where_his_version_is(self):
        topic = self.topic("Umbau", "Holz.")
        topic.export(topic.store("Plan", "text", "Alt"))
        os.utime(topic.folder / "Dateien" / "Plan.txt", (time.time() + 3600, time.time() + 3600))
        self.answers = ["Neu", "Noch neuer"]
        for _ in range(2):
            self.call("datei_erstellen", titel="Plan", format="text", auftrag="Kürzer fassen", thema="Umbau")
            await self.finish()
        self.assertEqual([message["text"].split(".")[0] for message in self.sent if message["type"] == "notice"], ["„Plan“ hattest du selbst geändert"])

    async def test_files_of_other_topics_stay(self):
        old = self.topic("Umbau", "Holz.")
        old.store("Zusammenfassung", "word", "Text zum Umbau")
        self.topic("Urlaub", "Die Fähre kostet 340 Euro.")
        self.answers = ["Text zum Urlaub"]
        self.call("datei_erstellen", titel="Zusammenfassung", format="pdf", auftrag="Zusammenfassung als PDF erstellen", thema="Urlaub")
        await self.finish()
        self.assertEqual([topic.source(topic.documents[0]) for topic in (old, self.book.find("Urlaub"))], ["Text zum Umbau", "Text zum Urlaub"])
        self.assertIn("340", self.tasks[0])

    async def test_a_file_deleted_while_it_is_rewritten(self):
        topic = self.topic("Umbau", "Holz.")
        old = topic.store("Plan", "word", "Alt")
        self.call("datei_erstellen", titel="Plan", format="word", auftrag="Kürzer fassen", thema="Umbau")
        write = self.desk._write

        async def slow(*arguments):
            self.book.remove_paper(old.id)
            return await write(*arguments)

        self.desk._write, self.answers = slow, ["Neu"]
        await self.finish()
        self.assertEqual([topic.source(document) for document in topic.documents], ["Neu"])

    async def test_a_deleted_folder_ends_writing_along(self):
        self.call("mitschreiben", thema="Umbau", weiter="ja")
        self.say("Holz kostet 600 Euro.")
        shutil.rmtree(self.desk.topic.folder)
        self.say("Licht kostet 180 Euro.")
        self.assertIsNone(self.desk.topic)
        self.assertEqual([message["type"] for message in self.sent if message["type"] == "notice"], ["notice"])

    async def test_a_day_of_mixed_talk_tells_the_truth(self):
        self.say("Hallo.")
        self.call("mitschreiben", thema="alle", weiter="ja")
        await self.finish()
        self.say("Halte fest, was wir besprochen haben.")
        self.assertIn("schon mit", self.call("mitschreiben", thema="alle", weiter="nein"))
        self.assertFalse(self.desk._jobs)
        self.assertIn("ganze Gespräch", self.desk.state())
        self.assertIn("bei den einzelnen Themen", self.call("mitschreiben_beenden"))

    async def test_a_renamed_day_still_takes_notes(self):
        self.call("mitschreiben", thema="alle", weiter="ja")
        self.book.rename(self.desk.topic, "Küchenumbau")
        self.say("Die Küche wird blau.")
        self.answers = ["Küchenumbau", "NEU Entscheidungen: Die Küche wird blau."]
        await self.finish()
        self.assertEqual(self.notes("Küchenumbau"), ["Die Küche wird blau."])

    async def test_an_empty_topic_disappears_from_the_page_too(self):
        self.say("Hallo.")
        self.say("Halte fest, was wir zum Podcast besprochen haben.")
        self.call("mitschreiben", thema="Podcast", weiter="nein")
        await self.finish()
        self.assertEqual([message["topics"] for message in self.sent if message["type"] == "notebook"][-1], [])
        self.assertEqual(self.sent[-2]["text"], "Nichts zu „Podcast“ gefunden")

    async def test_wrong_calls_are_explained(self):
        self.assertIn("fehlt", self.call("notieren", thema="Umbau", art="kernpunkt"))
        self.assertIn("Erlaubt sind", self.call("notieren", thema="Umbau", text="x", art="quatsch"))
        self.assertIn("kein gültiges JSON", self.desk.run(ToolCall("1", "notieren", "{")))
        self.assertIn("fehlt", self.desk.run(ToolCall("1", "notieren", "[]")))

    async def test_writing_along(self):
        self.say("Lass uns über den Umbau reden und schreib mit. Das Budget sind 5000 Euro.")
        self.transcript.items.pop()  # Der Aufruf kommt, bevor der Agent geantwortet hat.
        self.assertIn("Ab jetzt", self.call("mitschreiben", thema="Umbau", weiter="ja"))
        self.say("Holz kostet 600 Euro.", "Verstanden.")
        self.answers = ["NEU Kernpunkte: Das Budget beträgt 5000 Euro.\nNEU Kernpunkte: Holz kostet 600 Euro."]
        self.assertIn("nicht mehr mit", self.call("mitschreiben_beenden"))
        self.say("Und jetzt etwas Privates.")
        await self.finish()
        self.assertEqual(self.notes("Umbau"), ["Das Budget beträgt 5000 Euro.", "Holz kostet 600 Euro."])
        self.assertIn("5000", self.tasks[0])
        self.assertNotIn("Privates", self.book.find("Umbau").record)

    async def test_without_earlier_talk_it_writes_along(self):
        self.assertIn("Ab jetzt", self.call("mitschreiben", thema="Umbau", weiter="nein"))
        self.assertEqual(self.desk.topic.title, "Umbau")

    async def test_what_was_said_before(self):
        self.say("Der Umbau soll im März beginnen.")
        self.say("Halte fest, was wir zum Umbau besprochen haben.")
        self.answers = ["NEU Entscheidungen: Der Umbau beginnt im März."]
        self.assertIn("bisher Besprochene", self.call("mitschreiben", thema="Umbau", weiter="nein"))
        self.assertIsNone(self.desk.topic)
        await self.finish()
        self.assertEqual(self.notes("Umbau"), ["Der Umbau beginnt im März."])
        self.assertEqual([message["state"] for message in self.sent if message["type"] == "note"], ["running", "done"])

    async def test_what_was_said_before_goes_back_to_the_beginning_of_a_long_talk(self):
        """Ein stummes Gespraech darf den ganzen Tag dauern. Aeltere Gespraeche gehoeren nicht dazu."""
        for hours, text in ((20, "Das war gestern."), (14, "Der Umbau beginnt im März."), (1, "Das Dach zuerst.")):
            self.say(text)
            for item in self.transcript.items[-2:]:
                item["time"] = time.time() - hours * 3600
        self.assertEqual([item["text"] for item in self.desk._said_lately()], ["Das Dach zuerst.", "Gut."])
        self.desk.began = time.time() - 15 * 3600
        self.assertEqual([item["text"] for item in self.desk._said_lately()], ["Der Umbau beginnt im März.", "Gut.", "Das Dach zuerst.", "Gut."])
        self.transcript.items[0]["time"] = self.transcript.items[1]["time"] = time.time() - 30 * 3600
        self.desk.began = time.time() - 60 * 3600  # Am PC hat ein Gespraech kein Ende. Vorgestern ist trotzdem nicht „gerade“.
        self.assertEqual([item["text"] for item in self.desk._said_lately()], ["Der Umbau beginnt im März.", "Gut.", "Das Dach zuerst.", "Gut."])

    async def test_a_summary_is_no_substitute_for_the_whole_talk(self):
        self.say("Der Umbau soll im März beginnen.")
        self.say("Kannst du dokumentieren, was wir gerade besprochen haben?")
        self.answers = ["Umbau", "NEU Entscheidungen: Der Umbau beginnt im März."]
        self.assertIn("bisher Besprochene", self.call("notieren", thema="Umbau", text="Alles in einem Satz.", art="kernpunkt"))
        await self.finish()
        self.assertEqual(self.notes("Umbau"), ["Der Umbau beginnt im März."])

    async def test_only_the_past_if_only_the_past_was_meant(self):
        self.say("Der Umbau soll im März beginnen.")
        for text, on in (
            ("Dokumentiere bitte, was wir besprochen haben.", False),
            ("Halt fest, was wir besprochen haben, und schreib weiter mit.", True),
            ("Dokumentiere bitte unser Gespräch.", True),
        ):
            self.say(text)
            self.call("mitschreiben", thema="Umbau", weiter="ja")
            self.assertEqual(self.desk.topic is not None, on, text)
            self.desk.end()

    async def test_a_topic_the_user_did_not_name(self):
        self.say("Ich will die Werkstatt umbauen.")
        self.say("Und im August fahren wir nach Norwegen.")
        self.say("Dokumentiere bitte alles, was wir besprochen haben.")
        self.answers = ["Werkstatt\nNorwegen", "NEU Kernpunkte: Umbau.", "NEU Kernpunkte: August."]
        for topic in ("Planung", "Urlaub"):  # Das Modell ruft das Werkzeug manchmal je Thema auf.
            self.assertIn("nach Themen geordnet", self.call("mitschreiben", thema=topic, weiter="ja"))
        await self.finish()
        self.assertEqual((self.notes("Werkstatt"), self.notes("Norwegen"), len(self.book.topics)), (["Umbau."], ["August."], 2))

    async def test_several_topics_named_at_once(self):
        self.say("Schreib mit, es geht um den Umbau und um den Urlaub.")
        self.call("mitschreiben", thema="Umbau", weiter="ja")
        self.assertIn("ordnest es nach Themen", self.call("mitschreiben", thema="Urlaub", weiter="ja"))
        self.assertTrue(self.desk.topic.mixed)

    async def test_three_topics_in_one_talk(self):
        self.topic("Werkstatt", "Vorhanden.")
        for text in ("Die Werkbank kommt ans Fenster.", "Die Fähre kostet 340 Euro.", "Oma wird 80.", "Dokumentiere alles."):
            self.say(text)
        self.answers = ["Werkstatt\n- Urlaub\nOma\nWetter", "NEU Kernpunkte: Werkbank am Fenster.", "NEU Kernpunkte: Fähre 340 Euro.", "NEU Kernpunkte: Oma wird 80.", "NICHTS"]
        self.assertIn("nach Themen geordnet", self.call("mitschreiben", thema="alle", weiter="nein"))
        await self.finish()
        self.assertEqual({topic.title for topic in self.book.topics}, {"Werkstatt", "Urlaub", "Oma"})  # „Wetter“ blieb leer und ist wieder weg.
        self.assertEqual(self.notes("Werkstatt"), ["Vorhanden.", "Werkbank am Fenster."])
        self.assertTrue(all(title in self.news[0] for title in ("Werkstatt", "Urlaub", "Oma")))

    async def test_writing_everything_along(self):
        self.assertIn("nach Themen", self.call("mitschreiben", thema="alles", weiter="ja"))
        self.assertIn("das ganze Gespräch", self.desk.overview())
        self.say("Die Fähre kostet 340 Euro. Und Oma wird 80.")
        self.answers = ["Urlaub\nOma", "NEU Kernpunkte: Fähre 340 Euro.", "NEU Kernpunkte: Oma wird 80."]
        await self.finish()
        self.assertEqual((self.notes("Urlaub"), self.notes("Oma")), (["Fähre 340 Euro."], ["Oma wird 80."]))
        day = self.desk.topic
        self.assertTrue(day.mixed and "340" in day.record and not day.points)

    async def test_changing_notes(self):
        self.topic("Umbau", "Holz kostet 600 Euro.", "Boden bleibt.")
        self.answers = ["ERSETZE 1: Holz kostet 700 Euro.\nSTREICHE 2"]
        self.call("notizen_aendern", thema="Umbau", auftrag="Holz kostet doch 700 Euro, und der Boden kommt raus.")
        await self.finish()
        self.assertEqual(self.notes("Umbau"), ["Holz kostet 700 Euro."])
        self.call("notizen_aendern", thema="Umbau", auftrag="Streiche die Kaffeemaschine.")
        await self.finish()
        self.assertIn("keine passende Stelle", self.news[-1])
        self.assertIn("gibt es nicht", self.call("notizen_aendern", thema="Zahnarzt", auftrag="x"))

    async def test_a_file(self):
        self.topic("Umbau", "Holz kostet 600 Euro.")
        self.answers = [TABLE]
        self.assertIn("nebenher", self.call("datei_erstellen", titel="Kosten.xlsx", format="excel", auftrag="Alle Kosten", thema="Umbau"))
        await self.finish()
        self.assertIn("600 Euro", self.tasks[0])
        found = next(message["file"] for message in self.sent if message["type"] == "note" and message["state"] == "done")
        self.assertEqual((found["title"], found["formats"][0]["format"]), ("Kosten", "excel"))
        topic, document = self.book.paper(found["id"])
        self.assertTrue((topic.folder / "Dateien" / "Kosten.xlsx").exists())
        self.assertIn("ist jetzt fertig", self.news[-1])
        self.assertIn("liegt jetzt auch als PDF", self.call("datei_erstellen", titel="Kosten", format="pdf", auftrag="Dasselbe als PDF"))
        await self.finish()
        self.assertEqual((len(self.tasks), len(topic.documents)), (1, 1))
        self.assertTrue((topic.folder / "Dateien" / "Kosten.pdf").exists())
        self.answers = [TABLE.replace("180", "220")]
        self.call("datei_erstellen", titel="Kosten", format="excel", auftrag="Licht kostet jetzt 220 Euro")
        await self.finish()
        self.assertIn("Bisherige Fassung", self.tasks[-1])
        self.assertIn("220", topic.source(document))

    async def test_a_failed_job_does_not_stop_the_next(self):
        self.answers = [ModelError("Das Sprachmodell antwortet nicht."), "Text"]
        self.call("datei_erstellen", titel="Eins", format="word", auftrag="x", thema="Umbau")
        self.call("datei_erstellen", titel="Zwei", format="word", auftrag="x", thema="Umbau")
        await self.finish()
        self.assertEqual([message["state"] for message in self.sent if message["type"] == "note"], ["running", "running", "error", "done"])
        self.assertIn("hat nicht geklappt", self.news[0])

    async def test_a_topic_removed_meanwhile_stays_removed(self):
        topic = self.topic("Umbau", "x")
        self.call("datei_erstellen", titel="Plan", format="word", auftrag="x", thema="Umbau")
        self.answers = ["Text"]
        self.desk.remove(topic)
        await self.finish()
        self.assertEqual([path.name for path in self.root.iterdir()], [".papierkorb"])

    async def test_looking_things_up(self):
        self.assertIn("noch leer", self.call("notizbuch_lesen"))
        self.topic("Umbau", "Die Absauganlage braucht Drehstrom.")
        self.say("Meine Blutgruppe ist Null negativ.")
        self.say("Weißt du noch etwas über meine Blutgruppe?")
        self.assertIn("„Umbau“", self.call("notizbuch_lesen"))
        self.assertIn("Drehstrom", self.call("notizbuch_lesen", thema="Umbau"))
        self.assertIn("Drehstrom", self.call("notizbuch_lesen", suchwoerter="Absaugung Strom"))
        found = self.call("notizbuch_lesen", suchwoerter="Blutgruppe")
        self.assertIn("Null negativ", found)
        self.assertNotIn("Weißt du noch", found)  # Die Frage selbst ist kein Treffer.
        self.assertIn("steht nichts", self.call("notizbuch_lesen", suchwoerter="Zahnarzt"))

    async def test_unfinished_notes_are_caught_up_after_a_restart(self):
        self.call("mitschreiben", thema="Umbau", weiter="ja")
        self.say("Holz kostet 600 Euro.")
        book = Notebook(self.root)
        self.desk = Secretary(book, self.transcript, self.write, self.sent.append, self.news.append)
        self.assertTrue(self.desk.busy)
        self.answers = ["NEU Kernpunkte: Holz kostet 600 Euro."]
        await self.finish()
        self.assertEqual([point.text for point in book.find("Umbau").points], ["Holz kostet 600 Euro."])


class Aside(unittest.IsolatedAsyncioTestCase):
    """Schreiben nebenher: Das Gespraech unterbricht, danach geht es an derselben Stelle weiter."""

    PIECES = [f"Wort{number} " for number in range(40)]
    THOUGHT: list[str] = []
    LOOP = ["Kosten: "] + ["Die ", "Hüpfburg ", "kostet ", "250 ", "Euro ", "am ", "Tag. "] * 40

    async def asyncSetUp(self):
        self.enterContext(unittest.mock.patch.object(llama, "_CALM", 0.01))
        self.enterContext(unittest.mock.patch.object(llama, "_SECOND", 0.005))
        self.degrees = [60.0]  # Der Reihe nach gemessen, das letzte bleibt.
        self.enterContext(unittest.mock.patch.object(llama.heat, "degrees", lambda: self.degrees.pop(0) if len(self.degrees) > 1 else self.degrees[0]))
        self.model, self.requests, self.active, self.most = self.brain(), [], 0, 0
        self.thoughts, self.texts = [self.THOUGHT], [self.PIECES]  # Was es bei jedem neuen Anfang denkt und schreibt, das letzte immer wieder
        self.after: dict[int, Callable[[], None]] = {}  # Was geschieht, sobald so viele Stuecke geschrieben sind
        self.model._client = httpx.AsyncClient(transport=httpx.MockTransport(self.answer), base_url="http://test")
        self.addAsyncCleanup(self.model._client.aclose)

    def brain(self) -> Llama:
        return Llama()

    async def answer(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        if not body.get("stream"):
            return httpx.Response(200, json={})
        last = body["messages"][-1]
        if body["id_slot"] == 0:
            pieces = [("content", "Ja.")]
        elif last["role"] == "assistant":  # Es setzt genau dort fort, wo es abgebrochen wurde.
            thought, text = last.get("reasoning_content", ""), last["content"]
            pieces = [("reasoning_content", piece) for piece in self.THOUGHT[thought.count("Idee") :]]
            pieces += [("content", piece) for piece in self.PIECES[text.count("Wort") :]]
        else:
            thought, text = (many.pop(0) if len(many) > 1 else many[0] for many in (self.thoughts, self.texts))
            pieces = [("reasoning_content", piece) for piece in thought] + [("content", piece) for piece in text]

        async def stream():
            self.active += 1
            self.most = max(self.most, self.active)
            try:
                for number, (kind, piece) in enumerate(pieces[: body["max_tokens"]], 1):
                    await asyncio.sleep(0.003)
                    yield f"data: {json.dumps({'choices': [{'delta': {kind: piece}}]})}\n\n".encode()
                    if body["id_slot"] == 1 and (happens := self.after.pop(number, None)):
                        happens()
                reason = "length" if len(pieces) > body["max_tokens"] else "stop"
                yield f"data: {json.dumps({'choices': [{'delta': {}, 'finish_reason': reason}]})}\n\ndata: [DONE]\n\n".encode()
            finally:
                self.active -= 1

        return httpx.Response(200, content=stream())

    def task(self, size: int = 100) -> list[dict]:
        return [{"role": "system", "content": "Schreib."}, {"role": "user", "content": "x" * size}]

    async def talk(self) -> str:
        return "".join([event async for event in self.model.chat([{"role": "user", "content": "Na?"}]) if isinstance(event, str)])

    def interrupt(self) -> None:
        """Der Nutzer sagt kurz etwas."""
        self.model.hold(True)
        self.model.hold(False)

    async def too_hot(self, *degrees: float) -> asyncio.Task:
        """Mitten in einem Text wird es zu heiss, und er haelt an. `degrees`: was danach gemessen wird"""
        self.after = {8: lambda: self.degrees.extend([90.0, 90.0, 90.0, *degrees])}
        work = asyncio.create_task(self.model.write(self.task(), 100))
        while self.after or self.active:
            await asyncio.sleep(0.002)
        return work

    def written(self) -> list[dict]:
        """Alle Anfragen, auf die es schreiben sollte, ohne blosses Einlesen und ohne das Gespraech"""
        return [request for request in self.requests if request["id_slot"] == 1 and request.get("stream")]

    async def test_continues_where_it_was_interrupted(self):
        work = asyncio.create_task(self.model.write(self.task(), 100))
        for _ in range(4):
            await asyncio.sleep(0.05)
            self.assertEqual(await self.talk(), "Ja.")
        self.assertEqual(await work, ("".join(self.PIECES), True))
        self.assertGreater(sum(request["id_slot"] == 1 for request in self.requests), 2)
        self.assertEqual(self.most, 1)  # Nie rechnen beide zugleich.

    async def test_waits_while_the_user_speaks(self):
        self.model.hold(True)
        work = asyncio.create_task(self.model.write(self.task(), 100))
        await asyncio.sleep(0.05)
        self.assertEqual(self.requests, [])
        self.model.hold(False)
        self.assertEqual((await work)[0], "".join(self.PIECES))

    async def test_stops_at_the_limit(self):
        self.assertEqual(await self.model.write(self.task(), 10), ("".join(self.PIECES[:10]), False))

    async def test_long_tasks_are_read_in_growing_steps(self):
        await self.model.write(self.task(3500), 100)
        sizes = [len(request["messages"][-1]["content"]) for request in self.requests]
        self.assertEqual((sizes, [request["max_tokens"] for request in self.requests[:-1]]), (sorted(sizes), [0] * (len(sizes) - 1)))
        self.assertGreater(len(sizes), 2)

    async def test_cancelling_the_work_really_ends_it(self):
        work = asyncio.create_task(self.model.write(self.task(), 100))
        await asyncio.sleep(0.05)
        work.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await work
        await asyncio.sleep(0.05)
        self.assertEqual(self.active, 0)

    async def test_a_text_going_round_in_circles_is_begun_anew(self):
        self.texts = [self.LOOP, self.PIECES]
        with self.assertLogs("agent.llama", "WARNING"):
            self.assertEqual(await self.model.write(self.task(), 400), ("".join(self.PIECES), True))
        first, second = self.written()
        self.assertEqual(first, second)  # Vom ersten Versuch bekommt es nichts mehr zu sehen.

    async def test_the_second_circle_is_cut_off(self):
        """Noch ein Versuch wuerde wieder Minuten kosten. Besser ein Text, dem das Ende fehlt."""
        self.texts = [self.LOOP]
        with self.assertLogs("agent.llama", "WARNING"):
            text, complete = await self.model.write(self.task(), 400)
        self.assertEqual((text[:22], text.count("Hüpfburg") < 3, complete, len(self.written())), ("Kosten: Die Hüpfburg k", True, False, 2))

    async def test_an_empty_table_is_no_circle(self):
        """Zum Ausdrucken und Ausfuellen wiederholt sich dieselbe leere Zeile."""
        self.texts = [["| Name | Menge |\n", "|---|---|\n"] + ["|  |  |\n"] * 40]
        self.assertEqual(await self.model.write(self.task(), 400), ("".join(self.texts[0]), True))

    async def test_it_rests_while_the_laptop_is_too_hot(self):
        work = await self.too_hot(76.0)  # Noch nicht kuehl genug
        asked = len(self.requests)
        await asyncio.sleep(0.06)
        self.assertEqual((len(self.requests), work.done()), (asked, False))
        self.assertEqual(await self.talk(), "Ja.")  # Das Gespraech geht weiter.
        self.assertFalse(work.done())
        self.degrees = [75.0]
        self.assertEqual(await asyncio.wait_for(work, 10), ("".join(self.PIECES), True))
        self.assertEqual((len(self.written()), self.written()[-1]["messages"][-1]["role"]), (2, "assistant"))  # Es ging an derselben Stelle weiter.

    async def test_a_short_peak_does_not_stop_it(self):
        self.degrees = [90.0, 91.0, 87.0] * 60
        await self.model.write(self.task(), 100)
        self.assertEqual(len(self.written()), 1)

    async def test_it_does_not_wait_forever_until_it_is_cool(self):
        """Vielleicht rechnet nebenher ein anderes Programm."""
        self.enterContext(unittest.mock.patch.object(llama, "_REST", 5))
        work = await self.too_hot(80.0)
        self.assertEqual(await asyncio.wait_for(work, 10), ("".join(self.PIECES), True))
        self.assertEqual(len(self.written()), 2)

    async def test_the_next_text_does_not_begin_with_a_rest(self):
        """Der Auftrag wurde mitten in der Pause abgebrochen."""
        work = await self.too_hot()
        work.cancel()
        await asyncio.wait([work])
        self.degrees = [60.0]
        self.assertEqual((await asyncio.wait_for(self.model.write(self.task(), 100), 10))[1], True)


class ThoughtfulAside(Aside):
    """Muse schreibt schlecht, wenn es vorher nicht nachdenken darf. Alles von oben gilt auch dann, und in den Text kommen seine Gedanken nie."""

    THOUGHT = [f"Idee{number} " for number in range(5)]

    def brain(self) -> Llama:
        return Llama(profile=replace(llama.muse(), thinking=len(self.THOUGHT)))  # So viele Token darf es zusaetzlich schreiben.

    async def test_an_interrupted_thought_goes_on(self):
        """Mit dem Gedanken im Gepaeck liest es ein einziges Token neu. Ohne ihn daechte es noch einmal von vorn nach."""
        self.after = {2: self.interrupt}
        self.assertEqual(await self.model.write(self.task(), 100), ("".join(self.PIECES), True))
        first, second = self.written()
        self.assertEqual(second["messages"], [*self.task(), {"role": "assistant", "reasoning_content": "Idee0 Idee1 ", "content": ""}])
        self.assertEqual((first["max_tokens"], second["max_tokens"]), (105, 103))

    async def test_an_interrupted_text_goes_on_with_all_its_thoughts(self):
        self.after = {12: self.interrupt}
        self.assertEqual(await self.model.write(self.task(), 100), ("".join(self.PIECES), True))
        _, second = self.written()
        known = {"role": "assistant", "reasoning_content": "".join(self.THOUGHT), "content": "".join(self.PIECES[:7])}
        self.assertEqual((second["messages"][-1], second["max_tokens"]), (known, 93))

    async def test_it_does_not_ponder_forever(self):
        """Laenger als eine Datei braucht kein Gedanke. Sonst waeren es bei einer Schleife zwanzig Minuten Vollast."""
        endless = [f"Idee{number} " for number in range(60)]
        for thoughts, expected in (([endless, self.THOUGHT], ("".join(self.PIECES), True)), ([endless], ("", False))):
            with self.subTest(expected), self.assertLogs("agent.llama", "WARNING"):
                self.requests.clear()
                self.thoughts = thoughts
                self.assertEqual(await self.model.write(self.task(), 100), expected)
                self.assertEqual(len(self.written()), 2)


if __name__ == "__main__":
    unittest.main()
