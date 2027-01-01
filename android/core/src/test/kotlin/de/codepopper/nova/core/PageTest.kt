package de.codepopper.nova.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PageTest {
    @Test fun the_page_may_only_ask_for_files_from_nova() {
        for (path in listOf("/api/files/1a2b3c4d?format=pdf", "/api/files/1a2b3c4d")) assertTrue(path, isNovaFile(path))
        for (path in listOf("", "/", "/api/mcp", "/api/files", "/api/files/", "/api/files/?format=pdf", "/api/filesystem/1a2b3c4d")) {
            assertFalse(path, isNovaFile(path))
        }
    }

    @Test fun no_detour_leads_to_anything_else_on_the_laptop() {
        for (path in listOf("..", "%2e%2e", ".%2E", "1a2b3c4d/../..", "1a2b3c4d/%2E./%2e.")) assertFalse(path, isNovaFile("/api/files/$path/mcp"))
        assertFalse(isNovaFile("/api/files/..\\mcp"))
    }

    /** Die App haengt den Pfad an die Adresse des Laptops. Mit einem „@“ davor ginge das Token an einen fremden Rechner. */
    @Test fun no_path_leads_to_another_computer() {
        for (start in listOf("https://example.org", "//example.org", "@example.org", ".example.org", ":80@example.org")) {
            assertFalse(start, isNovaFile("$start/api/files/1a2b3c4d"))
        }
    }

    @Test fun a_file_keeps_its_name_but_never_leaves_downloads() {
        assertEquals("Angebot für Müller & Söhne 2.pdf", fileName("Angebot für Müller & Söhne 2.pdf"))
        for (name in listOf("../../Music/Angebot.pdf", "..\\Angebot.pdf", "/sdcard/Angebot.pdf", ".Angebot.pdf")) {
            assertEquals(name, "Angebot.pdf", fileName(name))
        }
        for (name in listOf("", "..", "Ordner/")) assertEquals(name, "Nova", fileName(name)) // Die Endung ergaenzt Android.
    }

    @Test fun every_answer_carries_the_number_of_its_question() {
        assertEquals("""{"type":"unlocked","n":1,"ok":true}""", answer("unlocked", 1, null))
        assertEquals("""{"type":"downloaded","n":2,"ok":false,"error":"Der Laptop antwortet nicht."}""", answer("downloaded", 2, "Der Laptop antwortet nicht."))
    }
}
