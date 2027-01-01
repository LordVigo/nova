package de.codepopper.nova.core

import kotlin.math.abs
import kotlin.random.Random
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

private const val SECOND = 1_000_000_000L
private const val STEP = SECOND / 100
private const val BITS = 0xffff_ffffL // Android zaehlt mit 32 Bit, das reicht fuer knapp 25 Stunden.

/** Ein Lautsprecher, bei dem der Ton 100 ms braucht. `stamps`: Gibt er Zeitstempel her? */
private class LateSpeaker(private val lag: Long = 4800, var stamps: Boolean = true, private val blur: Int = 0, begin: Long = 5 * SECOND, var written: Long = 0) {
    val clock = PlayClock()
    var now = begin
    var asked = 0
    val audible get() = maxOf(0, written - lag)
    private val random = Random(1)

    /** 10 ms weiter. Liefert, wie viele Werte die Uhr danebenliegt. */
    fun step(): Long {
        now += STEP
        written += 480
        if (clock.due(now)) {
            asked++
            val at = now - 3_000_000 // Der Stempel ist immer schon ein wenig alt.
            val frames = audible - 144 + if (blur > 0) random.nextInt(-blur, blur) else 0
            clock.stamp(if (stamps && frames > 0) frames and BITS else 0, at, now, written)
        }
        return clock.audible(now, written, head = maxOf(0, written - 1000) and BITS, lag = 1920) - audible
    }
}

class PlayClockTest {
    @Test fun it_knows_what_was_really_heard() = with(LateSpeaker(blur = 48)) {
        repeat(50) { step() }
        repeat(6000) { assertTrue(abs(step()) <= 96) } // Zwei Millisekunden, die Stempel selbst schwanken um eine.
        assertTrue("$asked Abfragen", asked < 40) // Staendig zu fragen schadet laut Android.
    }

    /** So lange dauert ein stummes Gespraech durchaus. Danach zaehlte sonst keine Antwort mehr als gehoert. */
    @Test fun after_a_day_androids_counters_begin_anew() {
        for (stamps in listOf(true, false)) with(LateSpeaker(stamps = stamps, written = BITS - 48_000)) {
            repeat(99) { step() }
            repeat(600) { assertTrue("$stamps", abs(step()) <= if (stamps) 96 else 4800) }
            assertTrue(written > BITS + 48_000)
        }
    }

    @Test fun without_stamps_it_estimates_and_soon_stops_asking() = with(LateSpeaker(stamps = false)) {
        repeat(3000) { step() }
        assertEquals(written - 1000 - 1920, clock.audible(now, written, written - 1000, 1920))
        assertTrue("$asked Abfragen", asked < 60)
    }

    @Test fun it_never_runs_backwards_and_never_ahead() = with(LateSpeaker()) {
        var last = 0L
        repeat(300) { round ->
            if (round == 100) clock.moved() // Neuer Tonweg: Bis zu neuen Stempeln gilt wieder die Schaetzung.
            if (round == 150) stamps = false
            step()
            val heard = clock.audible(now, written, written - 1000, 1920)
            assertTrue(heard in last..written)
            last = heard
        }
        assertEquals(written, clock.audible(now + 60 * SECOND, written, written, 0))
    }

    /** Was gilt nach diesen beiden Stempeln, eine Sekunde nach dem Start? Geschrieben sind 48.000 Werte, geschaetzt 1.080 gehoert. */
    private fun after(vararg stamps: Pair<Long, Long>) = with(PlayClock()) {
        for ((frames, at) in stamps) stamp(frames, at, SECOND, 48_000)
        audible(SECOND, 48_000, head = 3_000, lag = 1_920)
    }

    @Test fun wild_stamps_are_not_believed() {
        assertEquals(4_000L, after(3_520L to SECOND - STEP, 4_000L to SECOND))
        assertEquals("Einer allein", 1_080L, after(4_000L to SECOND))
        assertEquals("Springt", 1_080L, after(4_000L to SECOND - STEP, 40_000L to SECOND))
        assertEquals("Mehr als geschrieben", 1_080L, after(90_000L to SECOND - STEP, 90_480L to SECOND))
        assertEquals("Uralt", 1_080L, after(4_000L to -9 * SECOND, 4_480L to -9 * SECOND + STEP))
    }
}
