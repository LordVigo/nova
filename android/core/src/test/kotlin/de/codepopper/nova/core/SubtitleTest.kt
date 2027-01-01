package de.codepopper.nova.core

import org.junit.Assert.assertEquals
import org.junit.Test

class SubtitleTest {
    private val subtitle = Subtitle()

    private fun hears(vararg messages: String) = messages.forEach { subtitle.heard(read(it)) }
    private fun user(text: String) = hears("""{"type":"user_final","turn":1,"text":"$text","frame":null,"typed":false}""")

    private fun answer() = hears(
        """{"type":"agent_begin","turn":1,"id":4}""", """{"type":"agent_text","id":4,"text":"Hallo! "}""", """{"type":"agent_text","id":4,"text":"Schön, dass du da bist."}""",
        """{"type":"agent_audio","id":4,"from":0,"to":7,"start":0,"samples":9000}""", """{"type":"agent_audio","id":4,"from":7,"to":30,"start":9000,"samples":40000}""",
    )

    @Test fun it_follows_what_the_user_says() {
        hears("""{"type":"user_partial","turn":1,"text":"Wie wird"}""")
        assertEquals(Sentence("Wie wird", own = true), subtitle.now)
        user("Wie wird das Wetter?")
        assertEquals(Sentence("Wie wird das Wetter?", own = true), subtitle.now)
    }

    @Test fun it_shows_the_sentence_that_is_heard_right_now() {
        user("Hallo.")
        answer()
        assertEquals("Hallo.", subtitle.now.text) // Geschrieben ist noch nicht gesprochen.
        subtitle.played(4, 3000)
        assertEquals(Sentence("Hallo!"), subtitle.now)
        subtitle.played(4, 9001)
        assertEquals(Sentence("Schön, dass du da bist."), subtitle.now)
        subtitle.played(3, 100) // Nachzuegler der vorigen Antwort
        hears("""{"type":"agent_end","id":4,"text":"Hallo! Schön, dass du da bist.","cut":false}""")
        assertEquals(Sentence("Schön, dass du da bist."), subtitle.now)
    }

    @Test fun it_shows_whole_sentences_though_nova_speaks_in_pieces() {
        hears(
            """{"type":"agent_begin","turn":1,"id":4}""", """{"type":"agent_text","id":4,"text":"Ja! Hamburg ist alt,"}""",
            """{"type":"agent_audio","id":4,"from":0,"to":3,"start":0,"samples":100}""", """{"type":"agent_audio","id":4,"from":3,"to":20,"start":100,"samples":900}""",
        )
        subtitle.played(4, 200)
        assertEquals("Hamburg ist alt,", subtitle.now.text) // Mehr ist noch nicht geschrieben.
        hears(
            """{"type":"agent_text","id":4,"text":" sehr alt sogar. „Seit 1189?“ Ja.\n\nMindestens"}""",
            """{"type":"agent_audio","id":4,"from":20,"to":36,"start":1000,"samples":900}""", """{"type":"agent_audio","id":4,"from":36,"to":49,"start":1900,"samples":900}""",
            """{"type":"agent_audio","id":4,"from":49,"to":53,"start":2800,"samples":900}""", """{"type":"agent_audio","id":4,"from":53,"to":65,"start":3700,"samples":900}""",
        )
        val shown = listOf(201L, 1001L, 1901L, 2801L, 3701L).map { subtitle.played(4, it); subtitle.now.text }
        assertEquals(listOf("Hamburg ist alt, sehr alt sogar.", "Hamburg ist alt, sehr alt sogar.", "„Seit 1189?“", "Ja.", "Mindestens"), shown)
    }

    @Test fun an_endless_sentence_is_shown_in_pieces() {
        val part = "und dann ging es immer weiter, " // Die Leiste hat Platz fuer vier Zeilen.
        hears("""{"type":"agent_begin","turn":1,"id":4}""", """{"type":"agent_text","id":4,"text":"${part.repeat(9)}"}""")
        hears("""{"type":"agent_audio","id":4,"from":${part.length},"to":${part.length * 2},"start":0,"samples":100}""")
        subtitle.played(4, 1)
        assertEquals(part.trim(), subtitle.now.text)
    }

    @Test fun noise_is_not_a_sentence() {
        user("Hallo.")
        hears("""{"type":"user_partial","turn":2,"text":"äh"}""", """{"type":"user_partial","turn":2,"text":"ähm"}""", """{"type":"user_drop","turn":2}""")
        assertEquals("Hallo.", subtitle.now.text)
    }

    @Test fun whoever_comes_late_still_follows_the_answer() {
        hears(
            """{"type":"hello","api":2,"you":{"device":"ich","role":"core"},"phase":"speaking","open":4,"partial":null,
                "turns":[{"kind":"user","turn":1,"text":"Hallo."},{"kind":"agent","turn":1,"id":4,"text":"Hallo! ","cut":false},{"kind":"tool","id":"t1","text":""}]}""",
            """{"type":"agent_audio","id":4,"from":0,"to":7,"start":0,"samples":9000}""", """{"type":"agent_text","id":4,"text":"Na?"}""",
            """{"type":"agent_audio","id":4,"from":7,"to":10,"start":9000,"samples":9000}""",
        )
        assertEquals(Sentence("Hallo!"), subtitle.now)
        subtitle.played(4, 9500)
        assertEquals(Sentence("Na?"), subtitle.now)
    }

    @Test fun without_a_talk_there_is_nothing_to_read() {
        hears("""{"type":"hello","api":2,"you":{"device":"ich"},"phase":"off","turns":[{"kind":"user","turn":1,"text":"Von gestern"}]}""")
        assertEquals(Sentence(), subtitle.now)
        user("Hallo.")
        hears("""{"type":"phase","phase":"off","detail":""}""")
        assertEquals(Sentence(), subtitle.now)
        user("Hallo.")
        hears("""{"type":"cleared"}""")
        assertEquals(Sentence(), subtitle.now)
    }

    @Test fun it_is_never_out_of_range() {
        answer()
        hears("""{"type":"agent_audio","id":4,"from":25,"to":99,"start":49000,"samples":1}""")
        subtitle.played(4, 49001)
        assertEquals("Schön, dass du da bist.", subtitle.now.text)
        hears("""{"type":"agent_text","id":4,"text":"\n \n"}""", """{"type":"agent_audio","id":4,"from":30,"to":33,"start":49001,"samples":9}""")
        hears("""{"type":"agent_audio","id":4,"from":70,"to":90,"start":49010,"samples":9}""")
        for (samples in listOf(49002L, 49011L)) {
            subtitle.played(4, samples) // Nur Leerraum oder gar nichts: Was eben zu lesen war, bleibt stehen.
            assertEquals("Schön, dass du da bist.", subtitle.now.text)
        }
    }
}
