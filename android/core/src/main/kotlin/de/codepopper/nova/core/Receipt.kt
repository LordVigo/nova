/** Die kurzen Toene, die ohne hinzusehen sagen, wie es steht. Berechnet wie in windows/agent/chimes.py, deshalb gibt es keine fremden Aufnahmen. */
package de.codepopper.nova.core

import kotlin.math.PI
import kotlin.math.min
import kotlin.math.sin

enum class Tone(internal vararg val pitches: Int) {
    /** Aufwaerts: Nova hoert zu. */
    OPEN(587, 880), // d'' und a''

    /** Abwaerts: Das Mikrofon ist stumm. */
    MUTE(880, 587),

    /** Zweimal gleich: Nova sucht den Laptop noch. */
    SEEKING(587, 587),

    /** Dreimal abwaerts: Das Gespraech ist vorbei. */
    OVER(880, 587, 440),
}

/** Ein Ton mit 48 kHz. `lead`: Millisekunden Stille vorweg. Ein Funk-Headset verschluckt sonst leicht den Anfang. */
fun receipt(tone: Tone, lead: Int = 0): ShortArray {
    val silence = lead * 48
    return ShortArray(silence + tone.pitches.size * NOTE) { at ->
        val i = at - silence
        if (i < 0) return@ShortArray 0
        val pitch = tone.pitches[i / NOTE]
        val n = i % NOTE
        val edge = min(1.0, min(n, NOTE - 1 - n) / 240.0) // In 5 ms auf und ab, sonst knackt es.
        (sin(2 * PI * pitch * n / 48_000) * edge * 0.25 * Short.MAX_VALUE).toInt().toShort()
    }
}

private const val NOTE = 3_360 // 70 ms
