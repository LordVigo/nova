package de.codepopper.nova.core

import java.nio.ByteBuffer
import java.nio.ByteOrder
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class WavTest {
    private fun wav(rate: Int = 16_000, channels: Int = 1, bits: Int = 16, extra: String = "") = ByteBuffer.allocate(200).order(ByteOrder.LITTLE_ENDIAN).run {
        put("RIFF".toByteArray()).putInt(0).put("WAVEfmt ".toByteArray()).putInt(16).putShort(1).putShort(channels.toShort()).putInt(rate).putInt(0).putShort(2).putShort(bits.toShort())
        if (extra.isNotEmpty()) put("LIST".toByteArray()).putInt(extra.length).put(extra.toByteArray()).also { if (extra.length % 2 == 1) put(0) }
        put("data".toByteArray()).putInt(6).putShort(1).putShort(-2).putShort(300)
        array().copyOf(position())
    }

    @Test fun it_finds_the_sound() {
        val wanted = shortArrayOf(1, -2, 300)
        assertArrayEquals(wanted, samples(wav(), 16_000))
        for (extra in listOf("ab", "abc")) assertArrayEquals(wanted, samples(wav(extra = extra), 16_000)) // Unsere Testsaetze haben davor einen Abschnitt LIST.
        assertArrayEquals(wanted, samples(writeWav(wanted, 48_000), 48_000))
    }

    @Test fun other_sound_is_refused() {
        for (wrong in listOf(wav(rate = 44_100), wav(channels = 2), wav(bits = 24), "Unsinn".toByteArray())) assertThrows(IllegalArgumentException::class.java) { samples(wrong, 16_000) }
    }
}
