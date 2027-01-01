/** Macht aus den 48 kHz des Mikrofons die 16 kHz, mit denen Nova hoert. Rechnet genau wie `Microphone` in windows/web/js/worklets.js. */
package de.codepopper.nova.core

import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.sin

class Thinner {
    private val past = FloatArray(BEFORE + BIG) // Vorn stehen die letzten Werte des vorigen Blocks, sonst knackte es an jeder Naht.

    /** `BIG` Werte hinein, 512 heraus: 32 ms, genau ein Fenster der Stimmerkennung */
    fun block(input: ShortArray): ShortArray {
        past.copyInto(past, 0, BIG)
        for (i in 0 until BIG) past[BEFORE + i] = input[i] / 32_768f
        return ShortArray(BIG / 3) { k ->
            var value = 0.0
            for (i in FILTER.indices) value += FILTER[i].toDouble() * past[3 * k + i]
            (value.coerceIn(-1.0, 1.0) * 32_767).toInt().toShort()
        }
    }

    companion object {
        const val BIG = 1536
        private const val BEFORE = 62
        private const val CUTOFF = 7400.0 / 48_000

        /** Tiefpass bei 7,4 kHz, damit beim Ausduennen kein Zischen entsteht: Sinc-Funktion mit Hamming-Fenster */
        private val FILTER = FloatArray(BEFORE + 1) {
            val x = it - BEFORE / 2
            ((if (x == 0) 2 * CUTOFF else sin(2 * PI * CUTOFF * x) / (PI * x)) * (0.54 + 0.46 * cos(PI * x / 31))).toFloat()
        }
    }
}
