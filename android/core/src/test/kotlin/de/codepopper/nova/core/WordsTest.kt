package de.codepopper.nova.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class WordsTest {
    @Test fun every_state_has_words() {
        for (line in Line.entries) for (phase in listOf("off", "loading", "listening", "hearing", "thinking", "speaking", "error", "neu")) for (flags in 0..15) {
            val shown = Shown(line, phase, here = flags and 1 > 0, muted = flags and 2 > 0, waiting = flags and 4 > 0, holder = if (flags and 8 > 0) "Laptop" else "")
            assertTrue("$shown", words(shown).title.isNotBlank() && words(shown).text.isNotBlank())
        }
    }

    @Test fun it_says_what_matters_most() {
        assertEquals("Das ist nicht dein Laptop", words(Shown(Line.STRANGER)).title)
        assertEquals("Laptop nicht erreichbar", words(Shown(Line.AWAY)).title)
        assertEquals("Nova ist bereit", words(Shown(Line.ONLINE)).title)
        assertTrue("„Laptop“" in words(Shown(Line.ONLINE, "listening", holder = "Laptop")).text)
        assertEquals("Nova hört zu", words(Shown(Line.ONLINE, "speaking", here = true)).title) // Wechselt nicht mit jedem Satz.
        assertEquals("Mikrofon ist stumm", words(Shown(Line.ONLINE, "listening", here = true, muted = true)).title)
        assertEquals("Nova lädt", words(Shown(Line.ONLINE, "loading", here = true)).title)
        assertEquals("Gespräch beginnt", words(Shown(Line.CONNECTING, waiting = true)).title)
    }

    @Test fun the_bar_follows_the_talk_closely() {
        val talking = Shown(Line.ONLINE, "speaking", here = true)
        assertEquals(Words("Spricht", ""), live(talking))
        assertEquals("Hört dich", live(talking.copy(phase = "hearing")).title)
        assertEquals("Denkt nach", live(talking.copy(phase = "thinking")).title)
        assertEquals("Hört zu", live(talking.copy(phase = "listening")).title)
        assertEquals("Mikrofon ist stumm", live(talking.copy(phase = "listening", muted = true)).title)
        assertEquals("Eine andere App spricht.", live(talking.copy(problem = "Eine andere App spricht.")).text)
        for (other in listOf(Shown(), Shown(Line.ONLINE), talking.copy(phase = "loading"), talking.copy(line = Line.AWAY), Shown(Line.ONLINE, "speaking", holder = "Laptop"))) {
            assertEquals(words(other), live(other))
        }
    }

    @Test fun the_buttons_fit_what_is_possible() {
        fun labels(shown: Shown) = presses(shown).map { it.label }
        assertEquals(listOf("Stumm", "Beenden"), labels(Shown(Line.ONLINE, "listening", here = true)))
        assertEquals(listOf("Stumm aufheben", "Beenden"), labels(Shown(Line.AWAY, "listening", here = true, muted = true)))
        assertEquals(listOf("Abbrechen"), labels(Shown(Line.CONNECTING, waiting = true)))
        assertEquals(listOf("Gespräch starten"), labels(Shown(Line.ONLINE)))
        assertEquals(listOf("Hierher holen"), labels(Shown(Line.ONLINE, "listening", holder = "Laptop")))
        assertEquals(listOf("Erneut versuchen"), labels(Shown(Line.AWAY)))
        assertEquals(listOf("Erneut versuchen"), labels(Shown(Line.CONNECTING)))
        for (line in listOf(Line.STRANGER, Line.UNPAIRED, Line.OUTDATED)) assertEquals(emptyList<String>(), labels(Shown(line)))
    }

    /** Wer doppelt tippt oder auf eine Beschriftung, die gerade nicht mehr stimmt, darf nie das Gegenteil bekommen. */
    @Test fun a_button_does_what_it_says() {
        fun act(muted: Boolean) = presses(Shown(Line.ONLINE, "listening", here = true, muted = muted)).first().act
        assertEquals(Act.MUTE to Act.UNMUTE, act(muted = false) to act(muted = true))
    }

    @Test fun a_break_in_a_talk_is_not_the_end() {
        for (line in listOf(Line.AWAY, Line.CONNECTING)) {
            val open = Shown(line, "listening", here = true)
            val mute = open.copy(muted = true)
            for (shown in listOf(open, mute, mute.copy(waiting = true))) assertEquals("Verbindung unterbrochen", words(shown).title)
            assertTrue("stumm" in words(open).text) // So endet es, wenn es laenger dauert.
            assertTrue("halbe" !in words(mute).text && "stumm" in words(mute).text)
            assertTrue("Ton" in words(mute.copy(waiting = true, problem = "Alt.")).text)
            assertEquals("Ist er an?", words(mute.copy(problem = "Ist er an?")).text)
        }
    }

    @Test fun whoever_is_mute_is_not_promised_that_nova_will_listen() {
        assertTrue("hört sie zu" in words(Shown(Line.ONLINE, "loading", here = true)).text)
        assertTrue("hört sie zu" !in words(Shown(Line.ONLINE, "loading", here = true, muted = true)).text)
    }

    /** Etwa mit eingeschaltetem Handy in einem fremden WLAN. */
    @Test fun a_talk_waits_in_a_foreign_network_too() {
        assertTrue("wartet" !in words(Shown(Line.STRANGER)).text)
        assertTrue("wartet" in words(Shown(Line.STRANGER, "listening", here = true, muted = true)).text)
    }

    /** Sonst stuende in der Benachrichtigung „bereit“, waehrend am Laptop das Modell nicht laedt. */
    @Test fun when_nova_cannot_answer_the_phone_says_so() {
        for (here in listOf(true, false)) {
            assertEquals("Das Modell fehlt.", words(Shown(Line.ONLINE, "error", "Das Modell fehlt.", here = here)).text)
            assertTrue("Laptop" in words(Shown(Line.ONLINE, "error", here = here)).text)
            assertEquals("Nova kann gerade nicht antworten", words(Shown(Line.ONLINE, "error", here = here, holder = "Laptop")).title)
        }
    }

    @Test fun why_the_talk_ended_can_be_read_later() {
        assertEquals(Words("Nova ist bereit", "Zehn Minuten Stille."), words(Shown(Line.ONLINE, "off", "Zehn Minuten Stille.")))
        assertEquals("Anderes.", words(Shown(Line.ONLINE, "off", "Zehn Minuten Stille.", problem = "Anderes.")).text)
    }

    /** Den stellt die App erst, wenn es ihn gibt. */
    @Test fun nobody_promises_an_alarm_that_does_not_exist() = assertTrue("Wecker" !in words(Shown(Line.AWAY)).text)

    /** Ohne Laptop fragt man sich das zuerst, auch mitten in einem Gespraech, das auf ihn wartet. */
    @Test fun without_the_laptop_an_alarm_that_is_set_still_rings() {
        assertEquals("Nova versucht es weiter. Gestellte Wecker klingeln trotzdem.", words(Shown(Line.AWAY), alarm = true).text)
        for (line in listOf(Line.AWAY, Line.STRANGER, Line.UNPAIRED, Line.OUTDATED)) for (here in listOf(true, false)) {
            val shown = Shown(line, here = here, muted = here)
            assertEquals(words(shown).let { it.copy(text = it.text + " Gestellte Wecker klingeln trotzdem.") }, words(shown, alarm = true))
            assertEquals(words(shown, alarm = true), live(shown, alarm = true))
        }
        for (shown in listOf(Shown(Line.ONLINE), Shown(Line.CONNECTING), Shown(Line.AWAY, waiting = true), Shown(Line.AWAY, here = true, waiting = true))) {
            assertEquals(words(shown), words(shown, alarm = true))
        }
    }

    @Test fun a_hidden_app_has_no_eyes() {
        val talking = Shown(Line.ONLINE, "listening", here = true, blind = true)
        for (said in listOf(words(talking), live(talking), live(talking.copy(phase = "speaking")))) assertEquals("Öffne Nova, damit sie durch die Kamera sieht.", said.text)
        assertEquals("Eine andere App spricht.", words(talking.copy(problem = "Eine andere App spricht.")).text)
        assertEquals("Nova hört dich nicht, spricht aber.", words(talking.copy(muted = true)).text)
    }

    @Test fun a_problem_is_told() {
        for (line in listOf(Line.ONLINE, Line.AWAY, Line.OUTDATED)) assertEquals("So geht es weiter.", words(Shown(line, problem = "So geht es weiter.")).text)
        assertEquals("Kein Mikrofon.", words(Shown(Line.ONLINE, "listening", here = true, muted = true, problem = "Kein Mikrofon.")).text)
    }
}
