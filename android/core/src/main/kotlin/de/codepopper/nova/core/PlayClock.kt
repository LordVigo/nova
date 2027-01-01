/** Weiss, wie viel von der Ausgabe schon zu hoeren war. Vom Schreiben bis zum Ohr vergeht je nach Weg ein Zehntel bis eine halbe Sekunde. */
package de.codepopper.nova.core

import kotlin.math.abs

/** Android nennt den Stand als Stempel: Wert Nummer `frames` war zur Zeit `nanos` zu hoeren. Beim Anlaufen und nach einem Wechsel des Wegs stimmt der oft
    nicht, und staendig zu fragen kostet. Deshalb wird anfangs oft gefragt, bis fuenf Stempel zusammenpassen, danach nur noch alle zehn Sekunden. */
class PlayClock {
    private var frame = 0L
    private var at = 0L
    private var fitting = 0 // So viele Stempel hintereinander passen zusammen.
    private var vain = 0
    private var next = 0L
    private var last = 0L

    /** Lohnt es sich jetzt, Android zu fragen? */
    @Synchronized fun due(now: Long) = now >= next

    /** Neuer Tonweg oder eine Luecke: Die alten Stempel gelten nicht mehr. */
    @Synchronized fun moved() {
        fitting = 0
        vain = 0
        next = 0
    }

    /** `stamped` 0: Es gab keinen Stempel. */
    @Synchronized fun stamp(stamped: Long, nanos: Long, now: Long, written: Long) {
        val frames = if (stamped == 0L) 0 else whole(stamped, written)
        val sane = frames in 1..written && abs(now - nanos) < SECOND
        val steady = abs(frames - frame - (nanos - at) * RATE / SECOND) < TOLERANCE
        fitting = if (!sane) 0 else if (fitting == 0 || steady) fitting + 1 else 1
        if (sane) {
            frame = frames
            at = nanos
        }
        val settled = fitting >= ENOUGH
        vain = if (settled) 0 else vain + 1
        next = now + if (settled || vain > MOST) 10 * SECOND else SECOND / 100
    }

    /** Werte, die bis jetzt zu hoeren waren. Laeuft nie rueckwaerts. Ohne brauchbare Stempel gilt der Abspielzeiger `head` minus eine Schaetzung `lag`. */
    @Synchronized fun audible(now: Long, written: Long, head: Long, lag: Long): Long {
        val guess = if (fitting >= 2) frame + (now - at) * RATE / SECOND else whole(head, written) - lag
        last = maxOf(last, minOf(guess, written))
        return last
    }

    /** Android zaehlt mit 32 Bit und beginnt nach knapp 25 Stunden von vorn. Zu hoeren war immer nur etwas weniger, als geschrieben ist. */
    private fun whole(count: Long, written: Long) = written - (written - count and 0xffff_ffffL)

    private companion object {
        const val SECOND = 1_000_000_000L
        const val RATE = 48_000L
        const val TOLERANCE = 960 // 20 ms
        const val ENOUGH = 5
        const val MOST = 50 // Manche Wege liefern nie einen Stempel.
    }
}
