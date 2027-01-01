/** Liest und schreibt WAV mit einem Kanal und 16 Bit: Testsaetze und Mitschnitte der Pruefhilfen. */
package de.codepopper.nova.core

import java.nio.ByteBuffer
import java.nio.ByteOrder

private const val HEAD = 44

fun samples(wav: ByteArray, rate: Int): ShortArray {
    val data = ByteBuffer.wrap(wav).order(ByteOrder.LITTLE_ENDIAN)
    require(wav.size > HEAD && data.getShort(22).toInt() == 1 && data.getInt(24) == rate && data.getShort(34).toInt() == 16) {
        "Erwartet wird WAV mit $rate Hz, einem Kanal und 16 Bit."
    }
    var at = 12
    while (at + 8 <= wav.size) {
        val length = data.getInt(at + 4)
        if (String(wav, at, 4, Charsets.US_ASCII) == "data") return ShortArray(minOf(length, wav.size - at - 8) / 2) { data.getShort(at + 8 + 2 * it) }
        at += 8 + length + length % 2 // Davor duerfen andere Abschnitte stehen, ungerade sind aufgefuellt.
    }
    throw IllegalArgumentException("In der Datei steckt kein Ton.")
}

fun writeWav(samples: ShortArray, rate: Int): ByteArray {
    val data = ByteBuffer.allocate(HEAD + 2 * samples.size).order(ByteOrder.LITTLE_ENDIAN)
    data.put("RIFF".toByteArray()).putInt(HEAD - 8 + 2 * samples.size).put("WAVEfmt ".toByteArray()).putInt(16).putShort(1).putShort(1)
    data.putInt(rate).putInt(2 * rate).putShort(2).putShort(16).put("data".toByteArray()).putInt(2 * samples.size)
    data.asShortBuffer().put(samples)
    return data.array()
}
