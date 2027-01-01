package de.codepopper.nova.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class PointsTest {
    private val fine = Facts()

    @Test fun a_finished_setup_has_nothing_to_say() {
        assertEquals(emptySet<Point>(), missing(fine))
        for (point in Point.entries) assertTrue("$point", point.title.isNotBlank() && say(point, fine).endsWith("."))
    }

    @Test fun every_point_can_be_missing_and_says_what_that_means() {
        val broken = mapOf(
            Point.MICROPHONE to fine.copy(microphone = false), Point.NOTIFICATIONS to fine.copy(notifications = false), Point.BATTERY to fine.copy(battery = false),
            Point.ASSISTANT to fine.copy(assistant = Assistant.OTHER), Point.FULL_SCREEN to fine.copy(fullScreen = false), Point.DATA to fine.copy(data = false),
        )
        assertEquals(Point.entries.toSet(), broken.keys)
        for ((point, facts) in broken) {
            assertEquals(setOf(point), missing(facts))
            assertNotEquals(say(point, fine), say(point, facts))
        }
    }

    /** Auf „Eingeschränkt“ startet Android den Dienst gar nicht, und es sagt das niemandem. */
    @Test fun a_restricted_battery_is_worse_than_an_optimized_one() {
        for (free in listOf(true, false)) assertEquals(setOf(Point.BATTERY), missing(fine.copy(battery = free, restricted = true)))
        assertTrue("„Eingeschränkt“" in say(Point.BATTERY, fine.copy(battery = false, restricted = true)))
    }

    /** Android meldet nur, dass gesperrt ist, nicht wodurch. Auf der Seite, zu der der Knopf fuehrt, stehen beide Schalter. */
    @Test fun blocked_data_names_both_reasons() {
        val text = say(Point.DATA, fine.copy(data = false))
        assertTrue(text, "Datensparmodus" in text && "Hintergrund" in text)
    }

    /** Doc 03 „Vier Fallen“: Die Rolle allein beweist nichts. */
    @Test fun being_chosen_is_not_enough_for_the_assistant() {
        fun assistant(role: Boolean = true, active: Boolean = true, bound: Boolean = true, recognizer: Boolean = true) = Assistant.of(role, active, bound, recognizer)
        assertEquals(Assistant.ACTIVE, assistant())
        assertEquals(Assistant.OTHER, assistant(role = false, active = false, bound = false))
        assertEquals(Assistant.DROPPED, assistant(active = false, bound = false))
        assertEquals(Assistant.ASLEEP, assistant(bound = false))
        assertEquals(Assistant.FRAGILE, assistant(recognizer = false)) // Beim naechsten Neustart waere die Auswahl weg.
        val texts = Assistant.entries.map { say(Point.ASSISTANT, fine.copy(assistant = it)) }
        assertEquals(texts.size, texts.toSet().size)
        for (state in Assistant.entries) assertEquals(state != Assistant.ACTIVE, Point.ASSISTANT in missing(fine.copy(assistant = state)))
    }

    /** Wer etwas absichtlich auslaesst, wird nicht dauernd daran erinnert. */
    @Test fun only_what_was_fine_before_is_reported() {
        assertEquals("", lost(emptySet(), before = Point.entries.toSet()))
        assertEquals("", lost(setOf(Point.ASSISTANT), before = setOf(Point.MICROPHONE)))
        assertEquals("Nova fehlt wieder etwas: Akku.", lost(setOf(Point.BATTERY), before = setOf(Point.BATTERY, Point.DATA)))
        assertEquals("Nova fehlt wieder etwas: Mikrofon, Akku.", lost(setOf(Point.BATTERY, Point.ASSISTANT, Point.MICROPHONE), before = setOf(Point.BATTERY, Point.MICROPHONE)))
    }
}
