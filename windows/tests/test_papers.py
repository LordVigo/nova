"""Dateien aus Markdown: Zahlen, Summen, Aufraeumen und was Word, PDF, Excel und CSV daraus machen.

    .venv/Scripts/python.exe -m unittest tests.test_papers
"""

import io
import re
import subprocess
import sys
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree

from docx import Document

from agent import papers

DAY = date(2027, 3, 14)
COSTS = """# Umbau

Die Kosten im Einzelnen:

## Kosten

| Posten | Menge | Preis | Anteil | Termin |
|:--|--:|--:|---|---|
| Lampe | 2 | 1.200,50 € | 12 % | 14.03.2027 |
| Tisch | 1 | 85 Euro | 5 % | 01.04.2027 |
| **Summe** | =SUMME | **=SUMME** | | |

Danach geht es weiter, siehe [Leitfaden](https://example.com/laerm) oder www.example.com/pfad.
"""
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def text(source: str, title: str = "Titel") -> str:
    return papers.render(title, source, "text", DAY).decode()


def rows(source: str) -> list[str]:
    return papers.render("Titel", source, "csv", DAY).decode("utf-8-sig").splitlines()


def word(source: str, title: str = "Titel"):
    return Document(io.BytesIO(papers.render(title, source, "word", DAY)))


def cell(content: str) -> papers.Cell:
    (_, table), *_ = papers._tables(papers._parse(f"| A |\n|---|\n| {content} |"))
    return table.rows[1][0]


class Book:
    """Liest eine Excel-Datei so weit, wie die Tests es brauchen."""

    def __init__(self, source: str, title: str = "Titel") -> None:
        self.files = zipfile.ZipFile(io.BytesIO(papers.render(title, source, "excel", DAY)))
        self.names = [sheet.get("name") for sheet in self.part("workbook").iter() if sheet.tag.endswith("}sheet")]
        strings = self.part("sharedStrings") if "xl/sharedStrings.xml" in self.files.namelist() else []
        self.strings = ["".join(piece.text or "" for piece in item.iter() if piece.tag.endswith("}t")) for item in strings]

    def part(self, name: str) -> ElementTree.Element:
        return ElementTree.fromstring(self.files.read(f"xl/{name}.xml"))

    def raw(self, sheet: int = 1) -> str:
        return self.files.read(f"xl/worksheets/sheet{sheet}.xml").decode()

    def cells(self, sheet: int = 1) -> dict[str, tuple[object, str, str]]:
        """Wert, Formel und Zahlenformat je Zelle."""
        styles = self.part("styles")
        own = {item.get("numFmtId"): item.get("formatCode") for item in styles.iter() if item.tag.endswith("}numFmt")}
        used = next(item for item in styles if item.tag.endswith("}cellXfs"))
        formats = [own.get(item.get("numFmtId"), item.get("numFmtId")) for item in used]
        found = {}
        for item in self.part(f"worksheets/sheet{sheet}").iter():
            if item.tag.endswith("}c"):
                parts = {part.tag.rpartition("}")[2]: part.text for part in item}
                value = parts.get("v")
                if value is not None:
                    value = self.strings[int(value)] if item.get("t") == "s" else float(value)
                found[item.get("r")] = (value, parts.get("f", ""), formats[int(item.get("s", 0))])
        return found


class Numbers(unittest.TestCase):
    def test_numbers(self) -> None:
        for written, amount, unit in (
            ("1.200", 1200, ""), ("1.200,50 €", "1200.50", "€"), ("85 Euro", 85, "€"), ("-3,5", "-3.5", ""), ("12 %", 12, "%"), ("0,5", "0.5", ""),
            ("−40 €", -40, "€"), ("€ 12,00", 12, "€"), ("1.234.567,89 €", "1234567.89", "€"), ("12.50 €", "12.5", "€"), ("12 345 €", 12345, "€"),
            ("100,– €", 100, "€"), ("99 CHF", 99, "CHF"), ("2027", 2027, ""), ("0", 0, ""),
        ):  # fmt: skip
            with self.subTest(written):
                value = cell(written).value
                self.assertIsInstance(value, papers.Number)
                self.assertEqual((value.amount, value.unit), (Decimal(amount), unit))

    def test_texts(self) -> None:
        for written in (
            "030 4567-89", "+49 30 456789", "007", "0171", "3-4", "2,50 m", "1.2", "1.2.3", "3.11", "1.20.0", "12 345", "1,2,3", "32.13.2027", "1e5",
            "", "-", "€", "1234567890123456", "12:30", "1/2", "٣", "10 % bis 20 %",
        ):  # fmt: skip
            with self.subTest(written):
                self.assertIsNone(cell(written).value)

    def test_dates(self) -> None:
        for written in ("14.03.2027", "14.3.2027", "2027-03-14"):
            self.assertEqual(cell(written).value, DAY)
        self.assertIsNone(cell("30.02.2027").value)
        self.assertIsNone(cell("14.03.1820").value)


class Sums(unittest.TestCase):
    def test_every_format(self) -> None:
        self.assertIn("Summe;3;1.285,50 €;;", rows(COSTS))
        self.assertRegex(text(COSTS, "Umbau"), r"Summe +3 +1\.285,50 €\r\n")
        self.assertIn("| **Summe** | 3 | **1.285,50 €** | | |", papers.render("Umbau", COSTS, "markdown", DAY).decode())
        table = word(COSTS, "Umbau").tables[0]
        self.assertEqual([cell.text for cell in table.rows[-1].cells], ["Summe", "3", "1.285,50\u00a0€", "", ""])
        self.assertIn("1.285,50\\u00a0\\u20ac", papers._typst_inputs("Umbau", papers._parse(COSTS), DAY)["paper"])

    def test_starts_again_after_a_sum(self) -> None:
        source = "| A |\n|---|\n| 1 |\n| 2 |\n| =SUMME |\n| 10 |\n| Text |\n| 0,25 |\n| =summe |"
        self.assertEqual(rows(source), ["A", "1", "2", "3", "10", "Text", "0,25", "10,25"])
        cells = Book(source).cells()
        self.assertEqual((cells["A4"][:2], cells["A8"][:2]), ((3.0, "SUM(A2:A3)"), (10.25, "SUM(A5:A7)")))

    def test_without_a_sum(self) -> None:
        self.assertEqual(rows("| A | B | C |\n|---|---|---|\n| x | 3 € | 5 % |\n| y | 4 $ | 7 |\n| =SUMME | =SUMME | =SUMME |")[-1], "Summe;;")
        self.assertEqual(rows("| A |\n|---|\n| =SUMME |"), ["A", '""'])

    def test_exact_and_written_like_the_cells_above(self) -> None:
        self.assertEqual(rows("| A |\n|---|\n| 0,10 |\n| 0,20 |\n| =SUMME |")[-1], "0,30")
        self.assertEqual(rows("| A |\n|---|\n| 900 € |\n| 800 € |\n| =SUMME |")[-1], "1.700 €")
        self.assertEqual(rows("| A |\n|---|\n| 1000 |\n| 2000 |\n| =SUMME |")[-1], "3000")
        self.assertEqual(rows("| A |\n|---|\n| -5 € |\n| 2 € |\n| =SUMME |")[-1], "-3 €")

    def test_a_point_is_a_comma_in_a_column_with_a_sum(self) -> None:
        self.assertEqual(rows("| A | B |\n|---|---|\n| 12.50 | 1.5 |\n| 1,25 | 2 |\n| =SUMME | |")[1:], ["12,50;1.5", "1,25;2", "13,75;"])

    def test_a_date_is_not_added(self) -> None:
        cells = Book("| A |\n|---|\n| 1 |\n| 14.03.2027 |\n| 2 |\n| =SUMME |").cells()
        self.assertEqual(cells["A5"][:2], (3.0, "SUM(A2,A4)"))


class Source(unittest.TestCase):
    def test_title_only_once(self) -> None:
        starts = (
            "# Mein Titel\n\n", "Mein Titel\n===\n", "Mein Titel\n---\n", "**Mein Titel**\n\n", "# **Mein Titel**\n",
            "## Mein Titel:\n", "<!-- x -->\n# Mein Titel\n", "```markdown\n# Mein Titel\n",
        )
        for source in (f"{start}Text" for start in starts):
            with self.subTest(source):
                self.assertEqual(text(source, "Mein Titel"), "Mein Titel\r\n==========\r\n\r\nText\r\n")
                self.assertEqual(papers.render("Mein Titel", source, "markdown", DAY), b"# Mein Titel\n\nText\n")
        self.assertIn("Anderer", text("# Anderer\n\nText", "Mein Titel"))

    def test_fence_and_comments(self) -> None:
        self.assertEqual(papers._clean("", "```md\n- a\n```"), "- a")
        self.assertEqual(papers._clean("", "```python\nx\n```"), "```python\nx\n```")
        self.assertEqual(papers._clean("", "```markdown\n- a\n```\n\nBitte sehr!"), "- a\n\nBitte sehr!")
        self.assertEqual(papers._clean("", "```markdown\n```py\nx\n```\n```"), "```py\nx\n```")
        self.assertEqual(papers._clean("", "a <!-- weg\nweg --> b"), "a  b")
        self.assertEqual(papers._clean("", "```\n<!-- bleibt -->\n```"), "```\n<!-- bleibt -->\n```")

    def test_html_and_images(self) -> None:
        shown = text("<script>alert(1)</script> und <b>fett</b> ![Bild vom Hof](hof.png)")
        self.assertIn("<script>alert(1)</script> und <b>fett</b> Bild vom Hof", shown)
        self.assertNotIn("hof.png", shown)

    def test_ragged_table(self) -> None:
        source = "| A | B |\n|---|---|---|\n| 1 |\n| 2 | 3 | 4 | 5 |\nText"
        self.assertEqual(rows(source), ["A;B;;", "1;;;", "2;3;4;5"])
        self.assertTrue(text(source).endswith("\r\nText\r\n"))

    def test_only_harmless_links(self) -> None:
        source = "[a](javascript:alert(1)) [b](file:///c:/x) [c](//server/share) [d](ms-word:x) [e](bild.png) `www.x.de`\n\n"
        source += "[f](https://example.com/x) a@example.com www.example.com, (https://example.com/y)."
        links = [span.link for block in papers._parse(source) for span in block.spans if span.link]
        self.assertEqual(links, ["https://example.com/x", "mailto:a@example.com", "https://www.example.com", "https://example.com/y"])

    def test_has_table(self) -> None:
        self.assertTrue(papers.has_table(COSTS))
        self.assertTrue(papers.has_table("- Liste\n\n  | A |\n  |---|\n  | 1 |"))
        for source in ("", "Text | mit | Strichen", "| A | B |\n|---|---|", "```\n| A |\n|---|\n| 1 |\n```"):
            self.assertFalse(papers.has_table(source))

    def test_table_without_an_empty_line(self) -> None:
        table = "| A |\n|---|\n| 1 |"
        self.assertTrue(text(f"1. eins\n2. zwei:\n{table}\n3. drei").endswith("1. eins\r\n2. zwei:\r\n\r\nA\r\n-\r\n1\r\n\r\n3. drei\r\n"))
        self.assertTrue(text("- " + table.replace("\n", "\n  ")).endswith("\r\n– A\r\n  -\r\n  1\r\n"))

    def test_second_line_of_dashes_is_no_row(self) -> None:
        source = "| A | B |\n|---|---|\n| x | 2 |\n|---|:--:|\n| Summe | =SUMME |\n| - | - |\n\nText"
        self.assertEqual(rows(source), ["A;B", "x;2", "Summe;2", "'-;'-"])
        self.assertIn("|---|:--:|\n| Summe | 2 |\n| - | - |\n\nText", papers.render("Titel", source, "markdown", DAY).decode())

    def test_a_date_is_no_list(self) -> None:
        shown = text("3. Oktober: frei\n\n24. Dezember: frei\n\n- 5. Jan. 2027\n- [ ] 9. Mai\n\n3. Maier\n4. Punkt")
        lines = ["3. Oktober: frei", "", "24. Dezember: frei", "", "– 5. Jan. 2027", "[ ] 9. Mai", "", "3. Maier", "4. Punkt", ""]
        self.assertEqual(shown.replace("\u00a0", " ").split("\r\n")[3:], lines)

    def test_line_below_a_paragraph(self) -> None:
        blocks = papers._parse("Mit Gruß\nMax\n---\nTeil\n-----\nTeil\n===")
        self.assertEqual([type(block).__name__ for block in blocks], ["Paragraph", "Rule", "Heading", "Heading"])

    def test_struck_through_only_once(self) -> None:
        self.assertIn("~~alt und fett~~ neu", text("~~alt **und** fett~~ neu"))


class Files(unittest.TestCase):
    def test_nothing_to_write(self) -> None:
        for source in ("", " \n\n ", "# Titel", "<!-- nichts -->"):
            made = {kind: papers.render("Titel", source, kind, DAY) for kind in papers.FORMATS}
            self.assertEqual((made["text"], made["markdown"], made["csv"]), (b"Titel\r\n=====\r\n", b"# Titel\n", b"\xef\xbb\xbfTitel\r\n"))
            self.assertEqual([paragraph.text for paragraph in Document(io.BytesIO(made["word"])).paragraphs], ["Titel", "14. März 2027"])
            self.assertTrue(made["pdf"].startswith(b"%PDF"))
        self.assertEqual(Book("").names, ["Titel"])

    def test_strange_characters(self) -> None:
        strange = "a\x00b\x1b\x0b\ud800\ufffe\uffff\u2028c\u202e\U0001f600\U000e0001\U0010fffd 中文 \r\n| \x07A |\r|---|\r| \ud83d |"
        for kind in papers.FORMATS:
            with self.subTest(kind):
                self.assertTrue(papers.render(strange, strange, kind, DAY))
        self.assertIn("ab\r\nc", text(strange))
        self.assertTrue(text("a&#12;b&NewLine;c&#x202e;d\u2066e").endswith("\r\nab cde\r\n"))
        self.assertEqual(word("a&#12;b").paragraphs[2].text, "ab")

    def test_nothing_runs(self) -> None:
        source = '#panic("x") #import "@preview/a:1.0.0" $x$ \\ ] } "); #read("C:/x")\n\n| A |\n|---|\n'
        source += "| =1+1 |\n| +1+1 |\n| -1+1 |\n| @SUM(1) |\n| =SUMME(A1) |\n| https://example.com |"
        for kind in ("pdf", "word"):
            papers.render(source, source, kind, DAY)
        self.assertEqual(rows(source), ["A", "'=1+1", "'+1+1", "'-1+1", "'@SUM(1)", "'=SUMME(A1)", "https://example.com"])
        book = Book(source)
        self.assertNotIn("<f>", book.raw())
        self.assertNotIn("hyperlink", book.raw())
        self.assertEqual(rows("=1+1\n\n-5"), ["Titel", "'=1+1", "", "'-5"])
        self.assertEqual(rows("| A |\n|---|\n| &#32;=1+1 |\n| –5 |"), ["A", "' =1+1", "-5"])

    def test_csv(self) -> None:
        data = papers.render("Titel", "| A | B |\n|---|---|\n| x;y | -5 |\n| \"z\" | -5 € |\n\n| C |\n|---|\n| 1 |", "csv", DAY)
        self.assertEqual(data, '\ufeffA;B\r\n"x;y";-5\r\n"""z""";-5 €\r\n\r\nC\r\n1\r\n'.encode())

    def test_text(self) -> None:
        shown = text("## Teil\n\n- a\n  - b\n1. c\n\n- [ ] offen\n- [x] fertig\n\n> Zitat\n\n~~alt~~ [hier](https://example.com)")
        lines = ["Teil", "----", "", "– a", "  – b", "", "1. c", "", "[ ] offen", "[x] fertig", "", "> Zitat", "", "~~alt~~ hier (https://example.com)", ""]
        self.assertEqual(shown.split("\r\n")[3:], lines)
        self.assertIn("Lampe       2  1.200,50 €    12 %  14.03.2027\r\nTisch       1     85 Euro     5 %  01.04.2027\r\n", text(COSTS))

    def test_threads(self) -> None:
        jobs = [kind for kind in ("pdf", "csv", "text", "word", "excel") for _ in range(4)]
        with ThreadPoolExecutor(8) as pool:
            made = list(pool.map(lambda kind: papers.render("Umbau", COSTS, kind, DAY), jobs))
        for kind in ("pdf", "csv", "text"):
            self.assertEqual({data for job, data in zip(jobs, made) if job == kind}, {papers.render("Umbau", COSTS, kind, DAY)})

    def test_long_source(self) -> None:
        row = "| Posten Nummer eins | 1.234,56 € | 12 % | 14.03.2027 |\n"
        table = "| A | B | C | D |\n|---|---|---|---|\n" + row * (100_000 // len(row))
        source = table + "\n" + "Ein Satz mit *Betonung* und www.example.com dabei. " * 1000 + "\n\n" + "- Punkt\n" * 6000
        for kind in papers.FORMATS:
            with self.subTest(kind):
                start = time.perf_counter()
                papers.render("Titel", source, kind, DAY)
                self.assertLess(time.perf_counter() - start, 10)

    def test_import_costs_nothing(self) -> None:
        code = "import sys, agent.papers; print([name for name in ('docx', 'xlsxwriter', 'typst', 'markdown_it', 'lxml') if name in sys.modules])"
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=Path(__file__).parent.parent, check=True)
        self.assertEqual(done.stdout.strip(), "[]")


class Excel(unittest.TestCase):
    def test_cells(self) -> None:
        cells = Book(COSTS).cells()
        self.assertEqual(cells["B2"], (2.0, "", "1"))
        self.assertEqual(cells["C2"], (1200.5, "", r"#,##0.00\ [$€-407]"))
        self.assertEqual(cells["D2"], (0.12, "", r"0\ %"))
        self.assertEqual(cells["E2"], (float((DAY - date(1899, 12, 30)).days), "", "dd.mm.yyyy"))
        self.assertEqual(cells["C4"], (1285.5, "SUM(C2:C3)", r"#,##0.00\ [$€-407]"))
        kept = Book("| A |\n|---|\n| 007 |\n| 3-4 |\n| 2,50 m |\n| 1.2 |").cells()
        self.assertEqual([kept[f"A{row}"][0] for row in range(2, 6)], ["007", "3-4", "2,50 m", "1.2"])

    def test_sheet(self) -> None:
        raw = Book(COSTS).raw()
        self.assertIn('<autoFilter ref="A1:E3"', raw)  # Ohne die Summe
        self.assertRegex(raw, r'<pane ySplit="1" topLeftCell="A2"[^>]*state="frozen"')

    def test_names(self) -> None:
        table = "\n\n| A |\n|---|\n| 1 |\n\n"
        headings = "Kosten: 2027/28?", "kosten 2027 28", "[*]", "History", "'x'", "Eine sehr lange Überschrift über einer Tabelle", "😀" * 30
        source = "".join(f"## {heading}{table}" for heading in headings)
        names = Book(source + table).names
        self.assertEqual(names[:6], ["Kosten 2027 28", "kosten 2027 28 2", "Tabelle", "Tabelle History", "x", "Eine sehr lange Überschrift"])
        self.assertEqual(len({name.casefold() for name in names}), 8)
        self.assertTrue(all(len(name.encode("utf-16-le")) <= 62 for name in names))

    def test_text_is_kept(self) -> None:
        book = Book(COSTS, "Umbau")
        self.assertEqual(book.names, ["Kosten", "Text"])
        self.assertIn("Die Kosten im Einzelnen:", book.strings)
        self.assertEqual(Book("## Kosten\n\n| A |\n|---|\n| 1 |").names, ["Kosten"])
        self.assertEqual([value for value, *_ in Book("Erste\n\n- Zweite").cells().values()], ["Titel", "Erste", "– Zweite"])


class Word(unittest.TestCase):
    def test_document(self) -> None:
        document = word(COSTS, "Umbau")
        styles = [(paragraph.style.name, paragraph.text) for paragraph in document.paragraphs[:4]]
        self.assertEqual(styles, [("Title", "Umbau"), ("Subtitle", "14. März 2027"), ("Normal", "Die Kosten im Einzelnen:"), ("Heading 2", "Kosten")])
        about = document.core_properties
        self.assertEqual((about.title, about.author, about.comments, about.language), ("Umbau", "", "", "de-DE"))
        section = document.sections[0]
        self.assertEqual((round(section.page_width.cm, 1), round(section.page_height.cm, 1)), (21.0, 29.7))
        footer = section.footer.paragraphs[0]._p
        self.assertEqual([field.get(f"{WORD}instr").strip() for field in footer.iter(f"{WORD}fldSimple")], ["PAGE", "NUMPAGES"])
        self.assertEqual("".join(piece.text for piece in footer.iter(f"{WORD}t")), "Seite 1 von 1")
        self.assertEqual([lang.get(f"{WORD}val") for lang in document.styles.element.iter(f"{WORD}lang")], ["de-DE"])
        links = [link.address for paragraph in document.paragraphs for link in paragraph.hyperlinks]
        self.assertEqual(links, ["https://example.com/laerm", "https://www.example.com/pfad"])

    def test_table(self) -> None:
        table = word(COSTS).tables[0]
        self.assertEqual([len(list(row._tr.iter(f"{WORD}tblHeader"))) for row in table.rows], [1, 0, 0, 0])
        sides = [side.get(f"{WORD}val") for side in table.rows[1]._tr.iter(f"{WORD}jc")]
        self.assertEqual(sides, ["right", "right", "right"])  # Menge und Preis im Text, die Spalte mit den Prozenten von selbst

    def test_lists(self) -> None:
        document = word("1. a\n2. b\n   - c\n     1. d\n\nText\n\n1. e\n\nText\n\n5. f\n\n- [x] g\n- [ ] h")
        found = {}
        for paragraph in document.paragraphs[2:]:
            if paragraph._p.pPr.numPr is not None:
                found[paragraph.text] = (paragraph.style.name, paragraph._p.pPr.numPr.ilvl.val, paragraph._p.pPr.numPr.numId.val)
        self.assertEqual([found[name][:2] for name in "abcd"], [("List Number", 0), ("List Number", 0), ("List Bullet 2", 1), ("List Number 3", 2)])
        self.assertEqual(found["a"][2], found["b"][2])
        self.assertEqual(len({found[name][2] for name in "acdefgh"}), 7)
        starts = {}
        for number in document.part.numbering_part.element.iter(f"{WORD}num"):
            for start in number.iter(f"{WORD}startOverride"):
                starts[int(number.get(f"{WORD}numId"))] = int(start.get(f"{WORD}val"))
        self.assertEqual([starts[found[name][2]] for name in "adef"], [1, 1, 1, 5])

    def test_deep_list(self) -> None:
        source = "\n".join(f"{'  ' * level}- Punkt\n\n{'  ' * level}  Folge {level + 1}\n" for level in range(7))
        indents = [paragraph.paragraph_format.left_indent for paragraph in word(source).paragraphs if paragraph.text in ("Folge 5", "Folge 7")]
        self.assertEqual([indent and indent.twips for indent in indents], [None, 7 * papers._STEP])  # Ab der sechsten Ebene fehlt eine Vorlage

    def test_marks(self) -> None:
        self.assertEqual([word("", title).paragraphs[0].text for title in ('Die "Neue" 1', '24" und 27" breit')], ["Die „Neue“ 1", '24" und 27" breit'])
        document = word("**fett** *kursiv* ~~weg~~ `code` \"Zitat\"\n\n```\nx = 1\n  y\n```\n\n> Zitat")
        runs = {run.text: run for run in document.paragraphs[2].runs}
        self.assertTrue(runs["fett"].bold and runs["kursiv"].italic and runs["weg"].font.strike)
        self.assertEqual(runs["code"].style.font.name, "Consolas")
        self.assertIn("„Zitat“", document.paragraphs[2].text)
        code, quote = document.paragraphs[3:]
        self.assertEqual((code.text, code.style.font.name, quote.style.name), ("x = 1\n  y", "Consolas", "Quote"))


class Pdf(unittest.TestCase):
    def test_document(self) -> None:
        made = papers.render("Übersicht", COSTS, "pdf", DAY)
        self.assertIn("<rdf:li xml:lang=\"x-default\">Übersicht</rdf:li>".encode(), made)
        self.assertEqual(set(re.findall(rb"/URI ?\((.*?)\)", made)), {b"https://example.com/laerm", b"https://www.example.com/pfad"})
        self.assertIn(b"/Lang(de-DE)", made)
        self.assertIn(b"SegoeUI", made)

    def test_wide_table(self) -> None:
        months = "| Kostenstelle | " + " | ".join(papers._MONTHS) + " | Gesamt |\n" + "|---" * 14 + "|\n| Personalaufwand |" + " 11.250,00 € |" * 13
        (table,) = papers._parse(f"{months}\n| Summe |{' =SUMME |' * 13}")
        pages = papers._pages(table)
        self.assertEqual([len(page.align) for page, _ in pages], [8, 7])
        self.assertEqual({page.rows[1][0].text for page, _ in pages}, {"Personalaufwand"})
        for page, layout in pages:
            for column, room in zip(zip(*page.rows), layout.room):
                self.assertLess(max(papers._em(cell.text) for cell in column if cell.value or len(cell.text) < 12), room - 2 * layout.inset / layout.size)

    def test_nothing_leaves_the_page(self) -> None:
        import numpy
        import typst
        from PIL import Image

        long, code = "Verwaltungsvorschrift" * 5, "a1b2" * 30
        source = f"# {long}\n\n## C:/{'ordner/' * 7}\n\n{long} {code}\n\n- a\n  - b\n    - c\n\n      ```\n      {'x' * 78}\n      ```\n\n"
        source += f"| A | {'B | ' * 8}\n{'|---' * 9}|\n| {long} |{' 1.234.567,89 € |' * 7} {code} |"
        inputs = papers._typst_inputs(long, papers._parse(source), DAY)
        page = typst.compile(papers._TYPST.encode(), font_paths=papers._fonts(), format="png", ppi=50, sys_inputs=inputs)
        pixels = numpy.asarray(Image.open(io.BytesIO(page)).convert("L"))
        self.assertTrue((pixels[:, round(pixels.shape[1] * 18.7 / 21) :] > 250).all())

    def test_page_number_from_two_pages_on(self) -> None:
        import typst

        for source, pages in (("Text", 1), ("Text\n\n" * 60, 2)):
            inputs = papers._typst_inputs("Titel", papers._parse(source), DAY)
            made = typst.compile(papers._TYPST.encode(), font_paths=papers._fonts(), format="svg", sys_inputs=inputs)
            self.assertEqual(len(made) if isinstance(made, list) else 1, pages)


if __name__ == "__main__":
    unittest.main()
