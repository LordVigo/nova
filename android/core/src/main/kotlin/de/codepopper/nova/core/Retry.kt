/** Wie lange die App wartet, bevor sie es noch einmal beim Laptop versucht. */
package de.codepopper.nova.core

class Retry {
    private var wait = FIRST
    private var since: Long? = null

    /** Millisekunden bis zum naechsten Versuch. null: Nach zehn Minuten hoert sie auf. Dann wecken sie Netzwechsel, Bildschirm, App-Start oder die Pruefung
        alle 15 Minuten. */
    fun next(now: Long): Long? {
        val start = since ?: now.also { since = it }
        if (now - start >= PATIENCE) return null
        return Math.round(wait).also { wait = minOf(wait * GROWTH, LONGEST) }
    }

    fun reset() {
        wait = FIRST
        since = null
    }

    private companion object {
        const val FIRST = 500.0
        const val GROWTH = 1.7
        const val LONGEST = 30_000.0
        const val PATIENCE = 600_000L
    }
}
