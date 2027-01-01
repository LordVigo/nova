package de.codepopper.nova.core

import kotlin.math.PI
import kotlin.math.log10
import kotlin.math.sin
import kotlin.math.sqrt
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ThinnerTest {
    @Test fun it_hears_exactly_like_the_page() {
        val input = Worklets.noise(3 * Thinner.BIG, 1)
        val thinner = Thinner()
        val found = (0 until 3).flatMap { block -> thinner.block(input.copyOfRange(block * Thinner.BIG, (block + 1) * Thinner.BIG)).map(Short::toInt) }
        assertEquals(Worklets.golden.thin, found)
    }

    @Test fun speech_passes_and_hiss_does_not() {
        fun loudness(pitch: Int): Double {
            val thinner = Thinner()
            val blocks = List(4) { block -> thinner.block(ShortArray(Thinner.BIG) { (16_000 * sin(2 * PI * pitch * (block * Thinner.BIG + it) / 48_000)).toInt().toShort() }) }
            return sqrt(blocks.last().sumOf { it.toDouble() * it } / 512) / (16_000 / sqrt(2.0))
        }
        for (pitch in listOf(200, 1000, 3000, 6000)) assertEquals("$pitch Hz", 1.0, loudness(pitch), 0.01)
        for (pitch in listOf(9000, 12_000, 20_000)) assertTrue("$pitch Hz", 20 * log10(loudness(pitch)) < -45) // Sonst klaenge es bei 16 kHz als tiefer Ton mit.
    }
}
