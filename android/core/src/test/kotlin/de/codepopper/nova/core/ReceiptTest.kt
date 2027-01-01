package de.codepopper.nova.core

import kotlin.math.abs
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ReceiptTest {
    /** Nulldurchgaenge je Ton von 70 ms: So laesst sich die Hoehe ohne Gehoer vergleichen. */
    private fun pitches(tone: Tone) = receipt(tone).toList().chunked(3_360).map { note -> note.zipWithNext().count { (a, b) -> a < 0 != b < 0 } }

    /** Aufwaerts: Nova hoert zu. Abwaerts: stumm. Zweimal gleich: Sie sucht noch. Dreimal abwaerts: Es ist vorbei. */
    @Test fun the_direction_says_it_all() {
        val said = Tone.entries.associateWith { tone -> pitches(tone).zipWithNext().map { (a, b) -> if (b > a * 1.2) 1 else if (a > b * 1.2) -1 else 0 } }
        assertEquals(mapOf(Tone.OPEN to listOf(1), Tone.MUTE to listOf(-1), Tone.SEEKING to listOf(0), Tone.OVER to listOf(-1, -1)), said)
    }

    @Test fun it_is_short_and_soft() {
        for (tone in Tone.entries) {
            val sound = receipt(tone)
            assertTrue(sound.size in 4_800..14_400) // 0,1 bis 0,3 s
            assertTrue(sound.maxOf { abs(it.toInt()) } in 5_000..12_000)
            assertEquals(listOf<Short>(0, 0), listOf(sound.first(), sound.last()))
            assertTrue(sound.toList().zipWithNext().all { (a, b) -> abs(a - b) < 1_500 }) // sonst knackt es
        }
    }

    @Test fun a_headset_that_just_woke_up_swallows_the_beginning() {
        val sound = receipt(Tone.OPEN, lead = 300)
        assertTrue(sound.take(14_400).all { it == 0.toShort() })
        assertEquals(receipt(Tone.OPEN).toList(), sound.drop(14_400))
    }
}
