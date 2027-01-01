"""Feeds und Artikel mit selbst geschriebenen Beispielen, ohne Internet.

    .venv/Scripts/python.exe -X utf8 -m unittest tests.test_feeds
"""

import asyncio
import contextlib
import json
import tempfile
import time
import unittest
import unittest.mock
from datetime import datetime, timedelta
from pathlib import Path

from agent import chrome, feeds, paths, web
from agent.feeds import Feeds
from agent.mcp_hub import McpHub, validate
from agent.vault import Vault

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><title>Technikblatt - Schlagzeilen</title><link>https://technik.test/</link>
<item><title>Neuer Linux-Kernel ist da</title><link>https://technik.test/kernel?wt_mc=rss</link><pubDate>Thu, 31 Dec 2026 09:05:00 GMT</pubDate>
<description>&lt;p&gt;Der &lt;b&gt;Kernel&lt;/b&gt; 7.4 bringt &amp;amp; verbessert vieles.&lt;/p&gt;&lt;img src="x"&gt;</description></item>
<item><title>Akkus werden billiger</title><link>/akkus</link><pubDate>Thu, 31 Dec 2026 11:30:00 +0100</pubDate><description>Die Preise fallen.</description></item>
<item><title>KI im Kino</title><link>javascript:alert(1)</link><pubDate>Wed, 30 Dec 2026 20:00:00 GMT</pubDate></item>
</channel></rss>"""

RDF = """<?xml version="1.0" encoding="ISO-8859-1"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel rdf:about="https://alt.test/"><title>Altes Blatt</title><link>https://alt.test/</link></channel>
<item rdf:about="https://alt.test/1"><title>Größe zählt</title><link>https://alt.test/1</link><dc:date>2026-12-31T08:00:00+01:00</dc:date><description>Übung</description></item></rdf:RDF>"""

ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><title type="html">Atom&amp;shy;blog</title><link href="https://atom.test/"/>
<entry><title>Erster Eintrag</title><link rel="self" href="https://atom.test/selbst"/><link rel="alternate" href="https://atom.test/1"/><updated>2026-12-31T10:00:00Z</updated>
<summary>Kurz gesagt</summary></entry></feed>"""

NOW = datetime(2026, 12, 31, 14, 0)
TEXT = "Der neue Kernel 7.4 ist erschienen und bringt viele Verbesserungen für Laptops mit. Besonders die Energieverwaltung wurde gründlich überarbeitet. "


def article(text: str, head: str = "") -> str:
    parts = "".join(f"<p>{part}</p>" for part in text.split("\n"))
    return f"<!doctype html><html><head><title>Kernel</title>{head}</head><body><nav><a href='/'>Start</a></nav><article><h1>Neuer Linux-Kernel ist da</h1>{parts}</article></body></html>"


class Reading(unittest.TestCase):
    """Aus Bytes werden Beitraege."""

    def test_rss(self) -> None:
        title, posts = feeds.parse(RSS.encode(), "https://technik.test/rss")
        self.assertEqual((title, [post.title for post in posts]), ("Technikblatt", ["Neuer Linux-Kernel ist da", "Akkus werden billiger", "KI im Kino"]))
        self.assertEqual([post.link for post in posts], ["https://technik.test/kernel?wt_mc=rss", "https://technik.test/akkus", ""])
        self.assertEqual(posts[0].teaser, "Der Kernel 7.4 bringt & verbessert vieles.")
        self.assertEqual(posts[0].when, datetime.fromisoformat("2026-12-31T09:05:00+00:00"))
        self.assertEqual(posts[1].when, datetime.fromisoformat("2026-12-31T10:30:00+00:00"))

    def test_rdf_and_atom(self) -> None:
        title, posts = feeds.parse(RDF.encode("iso-8859-1"), "https://alt.test/rdf")
        self.assertEqual((title, posts[0].title, posts[0].link, posts[0].teaser), ("Altes Blatt", "Größe zählt", "https://alt.test/1", "Übung"))
        self.assertEqual(posts[0].when, datetime.fromisoformat("2026-12-31T07:00:00+00:00"))
        title, posts = feeds.parse(ATOM.encode(), "https://atom.test/feed")
        self.assertEqual((title, posts[0].title, posts[0].link, posts[0].teaser), ("Atomblog", "Erster Eintrag", "https://atom.test/1", "Kurz gesagt"))

    def test_damaged_and_hostile_files(self) -> None:
        _, posts = feeds.parse(RSS.replace("</channel></rss>", "<item><title>A & B</title>").encode(), "https://technik.test/")
        self.assertEqual(len(posts), 4)  # Manche Feeds sind kein gueltiges XML.
        with tempfile.TemporaryDirectory() as folder:
            secret = Path(folder, "geheim.txt")
            secret.write_text("GEHEIM", encoding="utf-8")
            hostile = f'<!DOCTYPE rss [<!ENTITY x SYSTEM "{secret.as_uri()}">]>' + RSS.partition("?>")[2].replace("KI im Kino", "&x;Kino")
            self.assertNotIn("GEHEIM", str(feeds.parse(hostile.encode(), "https://technik.test/")))
        for nothing in (b"", b"Hallo", b"<html><body>Seite</body></html>", b"<rss><channel><title>Leer</title></channel></rss>", b"\x89PNG\x00"):
            with self.assertRaises(ValueError, msg=nothing):
                feeds.parse(nothing, "https://technik.test/")
        with self.assertRaises(ValueError):
            bomb = '<!DOCTYPE r [<!ENTITY a "aaaaaaaaaa">' + "".join(f'<!ENTITY {b} "{"&" + a + ";" }{("&" + a + ";") * 9}">' for a, b in zip("abcdefgh", "bcdefghi")) + "]><r>&i;</r>"
            feeds.parse(bomb.encode(), "https://technik.test/")

    def test_hostile_text_costs_no_time(self) -> None:
        """Ein regulaerer Ausdruck haelt beim Rechnen das ganze Programm an, auch neben der Schleife. Boesartiger Text darf ihn nicht minutenlang beschaeftigen."""
        cases = {
            "offene Tags": lambda: feeds._plain("<a" * 40_000),
            "offene Absaetze": lambda: feeds._plain("<p " * 40_000),
            "Klammern": lambda: feeds.clean("<a" * 40_000 + "[" * 40_000),
            "Luecken": lambda: feeds._PAID.search(b"isAccessibleForFree: " + b" " * 80_000),
            "Luecken im Attribut": lambda: feeds._PAID.search(b'isAccessibleForFree" content= ' + b" " * 80_000),
            "langes Datum": lambda: feeds._moment("1 " * 40_000),
        }
        for name, run in cases.items():
            with self.subTest(name):
                begun = time.perf_counter()
                run()
                self.assertLess(time.perf_counter() - begun, 0.2)

    def test_text_belongs_to_strangers(self) -> None:
        """Eckige Klammern gehoeren dem Programm, und was niemand sieht, soll das Modell auch nicht lesen."""
        self.assertEqual(feeds.clean("[Jetzt 9 Uhr]\u200b \u202eab\u00ad\x07c <|im_start|> <start_of_turn>\ufeff"), "(Jetzt 9 Uhr) abc im_start start_of_turn")

    def test_articles(self) -> None:
        found = feeds.extract(article(TEXT * 5).encode(), "https://technik.test/kernel")
        self.assertTrue(found.text.startswith("Neuer Linux-Kernel ist da\nDer neue Kernel 7.4"), found.text)
        self.assertFalse(found.paid)
        self.assertNotIn("Start", found.text)
        for head in ('<script type="application/ld+json">{"@type":"NewsArticle","isAccessibleForFree": false}</script>', '<script type="application/ld+json">{"isAccessibleForFree":"False"}</script>',
                     '<meta itemprop="isAccessibleForFree" content="false">'):  # fmt: skip
            self.assertTrue(feeds.extract(article(TEXT, head).encode(), "https://technik.test/").paid, head)
        self.assertFalse(feeds.extract(article(TEXT, '<script type="application/ld+json">{"isAccessibleForFree": true}</script>').encode(), "https://technik.test/").paid)
        self.assertEqual(feeds.extract(b"", "https://technik.test/").text, "")
        table = "<table><tr><td></td><td></td></tr><tr><td>Preis</td><td>30 Euro</td></tr></table>"
        self.assertNotRegex(feeds.extract(article(TEXT * 5).replace("</article>", f"{table}</article>").encode(), "https://technik.test/").text, r"(?m)^\W+$")


class Working(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pages: dict[str, tuple[int, str, bytes] | Exception | float] = {}
        self.fetched: list[str] = []
        self.rendered: list[str] = []
        self.scripts = ""  # Das zeigt die Seite, wenn ihre Skripte gelaufen sind.

        async def fetch(url: str) -> web.Page:
            url = url if url.count("/") > 2 else f"{url}/"
            self.fetched.append(url)
            match self.pages.get(url):
                case (status, kind, data):
                    return web.Page(url, status, kind, {}, data)
                case float(seconds):
                    await asyncio.sleep(seconds)
            raise web.Unreachable("„x“ antwortet nicht.")

        async def render(url: str) -> str:
            self.rendered.append(url)
            return self.scripts

        self.enterContext(unittest.mock.patch.object(web, "fetch", fetch))
        self.enterContext(unittest.mock.patch.object(chrome, "render", render))
        self.enterContext(unittest.mock.patch.object(feeds, "now", lambda: NOW))
        self.enterContext(unittest.mock.patch.object(feeds, "local", lambda when: when.replace(tzinfo=None) + timedelta(hours=1)))  # Als liefe der Test in Deutschland
        self.pages["https://technik.test/rss"] = 200, "application/rss+xml", RSS.encode()
        self.pages["https://alt.test/rdf"] = 200, "text/xml", RDF.encode("iso-8859-1")
        self.pages["https://technik.test/kernel?wt_mc=rss"] = 200, "text/html", article(TEXT * 5).encode()
        self.told: list[None] = []
        self.feeds = Feeds(self.folder / "feeds.json", lambda: self.told.append(None))

    async def use(self, name: str, **arguments) -> str:
        """Wie es das Modell aufruft"""
        tool = next(tool for tool in self.feeds.active if tool.name == name)
        self.assertIsNone(validate(tool, arguments))
        self.assertEqual(self.feeds.policy(tool), "auto")
        self.result = await self.feeds.call(tool, arguments)
        return self.result.text

    # --- Eintragen

    async def test_the_users_own_folder_stays_untouched(self) -> None:
        real = paths.CONFIG / "feeds.json"
        before = real.read_bytes() if real.exists() else None
        hub = McpHub(Vault(self.folder / "secrets.json"), file=self.folder / "mcp.json")
        own = Feeds(hub.folder / "feeds.json", lambda: None)
        await own.add("https://technik.test/rss")
        self.assertEqual(json.loads((self.folder / "feeds.json").read_text(encoding="utf-8"))["feeds"][0]["url"], "https://technik.test/rss")
        self.assertEqual(real.read_bytes() if real.exists() else None, before)

    async def test_add_and_remove(self) -> None:
        self.assertEqual((self.feeds.active, self.feeds.describe()), ([], []))
        await self.feeds.add(" technik.test/rss ")
        await self.feeds.add("https://alt.test/rdf")
        shown = self.feeds.describe()
        self.assertEqual([(feed["title"], feed["url"]) for feed in shown], [("Technikblatt", "https://technik.test/rss"), ("Altes Blatt", "https://alt.test/rdf")])
        self.assertEqual((len(self.told), [tool.name for tool in self.feeds.active]), (2, ["feeds_lesen", "artikel_lesen"]))
        self.assertEqual(Feeds(self.folder / "feeds.json", lambda: None).describe(), shown)  # Nach einem Neustart
        with self.assertRaisesRegex(ValueError, "schon"):
            await self.feeds.add("https://technik.test/rss")
        self.feeds.remove(shown[0]["id"])
        self.assertEqual([feed["title"] for feed in Feeds(self.folder / "feeds.json", lambda: None).describe()], ["Altes Blatt"])
        with self.assertRaisesRegex(ValueError, "nicht mehr"):
            self.feeds.remove(shown[0]["id"])

    async def test_a_normal_page_names_its_feed(self) -> None:
        self.pages["https://technik.test/"] = 200, "text/html", b"""<html><head><link rel="stylesheet" href="/x.css"><link rel="alternate" hreflang="en" href="/en">
          <link rel="alternate" type="application/rss+xml" title="Alles" href="/rss"><link rel="alternate" type="application/atom+xml" href="/atom"></head></html>"""
        await self.feeds.add("technik.test")
        self.assertEqual([feed["url"] for feed in self.feeds.describe()], ["https://technik.test/rss"])

    async def test_what_is_no_feed_is_refused(self) -> None:
        self.pages["https://leer.test/"] = 200, "text/html", b"<html><head></head><body>Hallo</body></html>"
        self.pages["https://weg.test/"] = 404, "text/html", b"<html></html>"
        self.pages["https://kreis.test/"] = 200, "text/html", b'<link rel="alternate" type="application/rss+xml" href="https://leer.test/">'
        for address, reason in (("leer.test", "keinen Feed"), ("weg.test", "404"), ("kreis.test", "keinen Feed"), ("nirgends.test", "antwortet nicht"), ("", "Adresse"), ("x" * 3000, "Adresse")):
            with self.assertRaisesRegex(ValueError, reason):
                await self.feeds.add(address)
        self.assertEqual((self.feeds.describe(), (self.folder / "feeds.json").exists()), ([], False))
        with unittest.mock.patch.object(feeds, "MOST_FEEDS", 0), self.assertRaisesRegex(ValueError, "Mehr als"):
            await self.feeds.add("https://technik.test/rss")

    async def test_a_damaged_list_is_kept_aside(self) -> None:
        for broken in ("kein JSON", "[]", '{"feeds": 3}', '{"feeds": [{"id": "a"}]}'):
            (self.folder / "feeds.json").write_text(broken, encoding="utf-8")
            with self.assertLogs("agent.feeds", "ERROR"):
                self.assertEqual(Feeds(self.folder / "feeds.json", lambda: None).describe(), [])
            self.assertEqual((self.folder / "feeds.json.defekt").read_text(encoding="utf-8"), broken)

    # --- Lesen

    async def two(self) -> None:
        await self.feeds.add("https://technik.test/rss")
        await self.feeds.add("https://alt.test/rdf")
        self.fetched.clear()

    async def test_the_list(self) -> None:
        await self.two()
        text = await self.use("feeds_lesen")
        lines = [line for line in text.splitlines() if line[:1].isdigit()]
        self.assertEqual(lines, [
            "1. Technikblatt, heute 11:30 Uhr: Akkus werden billiger. Die Preise fallen.",
            "2. Technikblatt, heute 10:05 Uhr: Neuer Linux-Kernel ist da. Der Kernel 7.4 bringt & verbessert vieles.",
            "3. Altes Blatt, heute 08:00 Uhr: Größe zählt. Übung",
            "4. Technikblatt, gestern 21:00 Uhr: KI im Kino",
        ])  # fmt: skip
        self.assertIn("Eingetragen sind: Technikblatt, Altes Blatt", text)
        self.assertRegex(text, r"höchstens fünf.*Nummer.*$")  # Muse ueberliest es, wenn es nur in der Beschreibung des Werkzeugs steht.
        self.assertNotIn("http", text)
        self.assertEqual(self.fetched, [])  # Vom Eintragen ist noch alles frisch.
        only = await self.use("feeds_lesen", feed="altes blatt")
        self.assertEqual([line[:14] for line in only.splitlines() if line[:1].isdigit()], ["1. Altes Blatt"])

    async def test_search_and_unknown_names(self) -> None:
        await self.two()
        for words, hits in (("Linux Kernel", ["Neuer Linux-Kernel"]), ("KI", ["KI im Kino"]), ("Akku", ["Akkus werden"]), ("Kernel oder Akkus", ["Neuer Linux-Kernel", "Akkus werden"])):
            found = [line.partition("Uhr: ")[2] for line in (await self.use("feeds_lesen", suche=words)).splitlines() if line[:1].isdigit()]
            self.assertEqual(len(found), len(hits), (words, found))
            for hit in hits:
                self.assertTrue(any(line.startswith(hit) for line in found), (words, found))
        self.assertIn("nichts", await self.use("feeds_lesen", suche="Handball"))
        text = await self.use("feeds_lesen", feed="Tagesschau")
        self.assertIn("Technikblatt, Altes Blatt", text)
        self.assertTrue(self.result.is_error)
        self.assertIn("Altes Blatt", await self.use("feeds_lesen", feed="alt.test"))  # Auch die Adresse der Seite trifft.

    async def test_ten_at_most_and_everyone_gets_a_turn(self) -> None:
        many = "".join(f"<item><title>Meldung {n}</title><link>https://viel.test/{n}</link><pubDate>Thu, 31 Dec 2026 12:{59 - n:02}:00 GMT</pubDate></item>" for n in range(40))
        self.pages["https://viel.test/"] = 200, "text/xml", f"<rss><channel><title>Viel</title>{many}</channel></rss>".encode()
        await self.two()
        await self.feeds.add("https://viel.test/")
        lines = [line for line in (await self.use("feeds_lesen")).splitlines() if line[:1].isdigit()]
        self.assertEqual((len(lines), [name for name in ("Altes Blatt", "Technikblatt", "Viel") if any(name in line for line in lines)]), (10, ["Altes Blatt", "Technikblatt", "Viel"]))
        self.assertEqual(len([line for line in (await self.use("feeds_lesen", feed="Viel")).splitlines() if line[:2].strip(". ").isdigit()]), 10)

    async def test_fetched_again_after_five_minutes_and_nobody_waits_for_the_slow_one(self) -> None:
        await self.two()
        self.pages["https://alt.test/rdf"] = 30.0
        with unittest.mock.patch.object(feeds, "FRESH", 0), unittest.mock.patch.object(feeds, "PATIENCE", 0.1):
            async with asyncio.timeout(3):
                text = await self.use("feeds_lesen")
        self.assertEqual(sorted(self.fetched), ["https://alt.test/rdf", "https://technik.test/rss"])
        self.assertIn("Akkus werden billiger", text)
        self.assertIn("Größe zählt", text)  # Dafuer gilt noch der letzte Stand.
        self.assertIn("Altes Blatt antwortet gerade nicht", text)
        later = Feeds(self.folder / "feeds.json", lambda: None)
        self.feeds = later
        with unittest.mock.patch.object(feeds, "PATIENCE", 0.1):
            self.assertIn("antwortet gerade nicht", await self.use("feeds_lesen", feed="Altes Blatt"))
        self.assertTrue(self.result.is_error)

    async def test_odd_dates_do_not_spoil_the_list(self) -> None:
        """Manche Programme schreiben das Jahr 1, wenn sie keine Zeit haben. Windows kann mit allem vor 1970 nicht rechnen."""
        odd = ("0001-01-01T00:00:00Z", "0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-05:00", "1969-12-31T00:00:00Z", "gestern")
        entries = "".join(f'<entry><title>Eintrag {n}</title><link href="/{n}"/><updated>{when}</updated></entry>' for n, when in enumerate(odd))
        self.pages["https://seltsam.test/"] = 200, "text/xml", f'<feed xmlns="http://www.w3.org/2005/Atom"><title>Seltsam</title>{entries}</feed>'.encode()
        await self.two()
        await self.feeds.add("https://seltsam.test/")
        with unittest.mock.patch.object(feeds, "local", lambda when: when.astimezone().replace(tzinfo=None)):
            text = await self.use("feeds_lesen")
        self.assertFalse(self.result.is_error)
        self.assertIn("Akkus werden billiger", text)
        self.assertIn("Seltsam: Eintrag 0", text)

    async def test_a_prefix_nobody_declared(self) -> None:
        self.pages["https://praefix.test/"] = 200, "text/xml", b"<rss><channel><title>P</title><item><title>Eins</title><dc:creator>X</dc:creator><dc:date>2026-12-31T08:00:00Z</dc:date></item></channel></rss>"
        await self.feeds.add("https://praefix.test/")
        self.assertIn("P, heute 09:00 Uhr: Eins", await self.use("feeds_lesen"))

    async def test_endless_titles_are_cut(self) -> None:
        self.pages["https://lang.test/"] = 200, "text/xml", f"<rss><channel><title>L</title><item><title>{'Wort ' * 4000}</title></item></channel></rss>".encode()
        await self.feeds.add("https://lang.test/")
        self.assertLess(len(await self.use("feeds_lesen")), 1000)

    # --- Artikel

    async def test_what_failed_or_is_old_is_fetched_again(self) -> None:
        """Beim ersten Mal war die Seite vielleicht nur zu langsam, und ein Liveticker aendert sich."""
        address = "https://technik.test/kernel?wt_mc=rss"
        whole, self.pages[address] = self.pages[address], (200, "text/html", b"<html><body><p>Bitte warten</p></body></html>")
        await self.two()
        self.assertIn("kaum Text", await self.use("artikel_lesen", beitrag="Linux Kernel"))
        self.pages[address] = whole
        self.assertIn("Der neue Kernel 7.4 ist erschienen", await self.use("artikel_lesen", beitrag="Linux Kernel"))
        await self.use("artikel_lesen", beitrag="Linux Kernel")
        self.assertEqual(self.fetched.count(address), 2)
        with unittest.mock.patch.object(feeds, "FRESH", 0):
            await self.use("artikel_lesen", beitrag="Linux Kernel")
            self.assertEqual(self.fetched.count(address), 3)
            del self.pages[address]
            self.assertIn("Der neue Kernel 7.4 ist erschienen", await self.use("artikel_lesen", beitrag="Linux Kernel"))  # Ohne Netz gilt, was noch da ist.

    async def test_an_article_by_number_or_words(self) -> None:
        await self.two()
        await self.use("feeds_lesen")
        for which in ("2", 2, "Nr. 2", "Linux-Kernel", "der Artikel über den neuen Linux Kernel"):
            text = await self.use("artikel_lesen", beitrag=which)
            self.assertIn("Der neue Kernel 7.4 ist erschienen", text, which)
            self.assertEqual(text.count("Neuer Linux-Kernel ist da"), 1)  # Die Ueberschrift der Seite wiederholt nur den Titel.
            self.assertNotIn("https://", text)
        self.assertEqual((self.fetched, self.rendered), (["https://technik.test/kernel?wt_mc=rss"], []))  # Nur einmal geholt
        self.assertIn("\nhttps://technik.test/kernel?wt_mc=rss\n", self.result.shown)  # Zum Selbstlesen, nur in der Karte

    async def test_words_find_an_article_without_a_list(self) -> None:
        await self.feeds.add("https://technik.test/rss")
        self.feeds = Feeds(self.folder / "feeds.json", lambda: None)
        self.assertIn("Der neue Kernel", await self.use("artikel_lesen", beitrag="Linux"))

    async def test_the_model_never_chooses_an_address(self) -> None:
        await self.two()
        await self.use("feeds_lesen")
        for which in ("https://boese.test/?daten=geheim", "9", "0", "Handball", "KI im Kino", "der", ""):
            with contextlib.suppress(AssertionError):  # Leer lehnt schon die Pruefung der Angaben ab.
                await self.use("artikel_lesen", beitrag=which)
                self.assertTrue(self.result.is_error, which)
        self.assertEqual((self.fetched, self.rendered), ([], []))

    async def test_long_articles_come_in_parts(self) -> None:
        paragraphs = "\n".join(f"Absatz {number}. {TEXT * 4}" for number in range(16))
        self.pages["https://technik.test/kernel?wt_mc=rss"] = 200, "text/html", article(paragraphs).encode()
        await self.two()
        first = await self.use("artikel_lesen", beitrag="Linux Kernel")
        self.assertRegex(first, r"Teil 1 von 3")
        parts = [first, *[await self.use("artikel_lesen", beitrag="Linux Kernel", teil=number) for number in (2, 3)]]
        for part in parts:
            self.assertLess(len(part), 4600)
        whole = " ".join(parts)
        for number in range(16):
            self.assertEqual(whole.count(f"Absatz {number}."), 1, number)
        self.assertIn("nur 3 Teile", await self.use("artikel_lesen", beitrag="Linux Kernel", teil=4))

    async def test_a_paywall_is_reported_and_never_bypassed(self) -> None:
        paid = '<script type="application/ld+json">{"isAccessibleForFree": false}</script>'
        wall = '<div class="box" data-area="paywall">Jetzt Abo abschließen</div></body>'
        self.pages["https://technik.test/kernel?wt_mc=rss"] = 200, "text/html", article(TEXT, paid).replace("</body>", wall).encode()
        await self.two()
        text = await self.use("artikel_lesen", beitrag="Linux Kernel")
        self.assertIn("Bezahlschranke", text)
        self.assertIn("Der neue Kernel 7.4 ist erschienen", text)
        self.assertIn("Der Kernel 7.4 bringt & verbessert vieles.", text)
        self.feeds.forget()  # Der Spiegel nennt jeden Artikel kostenpflichtig, auch wenn er ganz dasteht.
        self.pages["https://technik.test/kernel?wt_mc=rss"] = 200, "text/html", article(TEXT, paid + '<script>const paywall = 1</script>').encode()
        text = await self.use("artikel_lesen", beitrag="Linux Kernel")
        self.assertNotIn("Bezahlschranke", text)
        self.assertIn("kostenpflichtig", text)
        self.assertEqual(self.rendered, [])

    async def test_chrome_helps_when_scripts_write_the_text(self) -> None:
        self.pages["https://technik.test/kernel?wt_mc=rss"] = 200, "text/html", article("Bitte warten.").encode()
        await self.two()
        self.scripts = article(TEXT * 5)
        self.assertIn("Energieverwaltung", await self.use("artikel_lesen", beitrag="Linux Kernel"))
        self.assertEqual(self.rendered, ["https://technik.test/kernel?wt_mc=rss"])
        self.feeds.forget()
        self.scripts = ""
        text = await self.use("artikel_lesen", beitrag="Linux Kernel")
        self.assertIn("kaum Text", text)
        self.assertIn("Der Kernel 7.4 bringt & verbessert vieles.", text)
        self.feeds.forget()
        self.rendered.clear()
        self.pages["https://technik.test/kernel?wt_mc=rss"] = 404, "text/html", b""
        self.assertIn("404", await self.use("artikel_lesen", beitrag="Linux Kernel"))
        del self.pages["https://technik.test/kernel?wt_mc=rss"]
        self.assertIn("antwortet nicht", await self.use("artikel_lesen", beitrag="Linux Kernel"))
        self.assertEqual((self.rendered, self.result.is_error), ([], True))

    async def test_what_was_read_is_there_for_notes_until_the_history_is_deleted(self) -> None:
        await self.two()
        await self.use("artikel_lesen", beitrag="Linux Kernel")
        (found,) = self.feeds.read
        self.assertEqual((found.title, found.source), ("Neuer Linux-Kernel ist da", "Technikblatt"))
        self.assertIn("Energieverwaltung", found.text)
        self.feeds.forget()
        self.assertEqual(self.feeds.read, [])

    # --- Was Nova dazu sagt

    async def test_announcements(self) -> None:
        await self.two()
        await self.use("feeds_lesen")
        look, read = self.feeds.active
        for tool, arguments, expected in (
            (look, {}, "Ich sehe in deinen Feeds nach."),
            (look, {"feed": "alt.test"}, "Ich sehe bei Altes Blatt nach."),
            (look, {"feed": "Unbekannt"}, "Ich sehe in deinen Feeds nach."),
            (look, {"suche": "Linux"}, "Ich suche in deinen Feeds nach „Linux“."),
            (look, {"feed": "Technikblatt", "suche": "Linux"}, "Ich suche bei Technikblatt nach „Linux“."),
            (read, {"beitrag": "2"}, "Ich lese den Artikel „Neuer Linux-Kernel ist da“."),
            (read, {"beitrag": "Linux Kernel", "teil": 2}, "Ich lese weiter."),
            (read, {"beitrag": "99"}, "Ich sehe nach dem Artikel."),
        ):
            self.assertEqual(self.feeds.announce(tool, json.dumps(arguments)), expected)
        self.assertEqual(self.feeds.announce(read, "kein JSON"), "Ich sehe nach dem Artikel.")


if __name__ == "__main__":
    unittest.main()
