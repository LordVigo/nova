/** Mischt, was aus dem Handy kommt, und zaehlt, wie viel davon wirklich zu hoeren war. Rechnet genau wie `Speaker` in windows/web/js/worklets.js. */
package de.codepopper.nova.core

import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sqrt

/** So viele Werte dieser Antwort waren zu hoeren, und so laut war es zuletzt. `flushed`: Das ist die Antwort auf `flush`. */
data class Told(val id: Long, val samples: Long, val level: Double, val flushed: Boolean)

/** Drei Spuren: 0 ist die Antwort, 1 sind Zuhoerlaute, Hoerproben und Melodien, 2 die Toene der App selbst.
    `mix` ruft der Lautsprecher auf seinem eigenen Faden auf, alles andere kommt vom Kern. `tell` darf deshalb nie warten. */
class Heard(private val tell: (Told) -> Unit) {
    private class Piece(val id: Long, val samples: ShortArray)

    private val waiting = List(3) { ArrayDeque<Piece>() }
    private val position = IntArray(3)
    private var sum = FloatArray(0)
    private var gain = 1.0

    // Ausklang einer abgebrochenen Antwort
    private var tail = DoubleArray(0)
    private var faded = 0

    // Zaehlen
    private var id = 0L
    private var given = 0L // Werte der Antwort, die schon an den Lautsprecher gingen
    private var heard = 0L // Werte, die nach seiner Verzoegerung wirklich zu hoeren waren
    private val trail = ArrayDeque<Pair<Long, Long>>() // Stand der ganzen Ausgabe und der Antwort je Block, solange er noch unterwegs ist
    @Volatile var written = 0L // Werte der ganzen Ausgabe seit dem Anfang
        private set
    private var energy = 0.0
    private var since = 0
    private var reported = -1L

    private var held = false

    /** Leiser, weil jemand spricht. Das sagt der Laptop. */
    @Volatile var ducked = false

    /** Leiser, weil zum Beispiel die Navigation etwas ansagt. Das sagt das Handy. */
    @Volatile var lowered = false

    /** Zu, solange der Weg zum Headset noch nicht steht. Dann wartet alles, sonst fehlte der Anfang des Satzes. */
    @Volatile var open = true

    /** Ist noch etwas zu hoeren oder unterwegs? */
    val busy: Boolean @Synchronized get() = waiting.any { it.isNotEmpty() } || heard < given

    @Synchronized fun play(lane: Int, id: Long, samples: ShortArray) {
        if (lane == OWN) forget()
        if (samples.isNotEmpty() && !(held && lane != OWN)) waiting[lane].addLast(Piece(id, samples))
    }

    /** Eine andere App hat den Ton: sofort still, und was noch kommt, verfaellt. Der Stand bleibt fuer das `flush`, das der Laptop gleich schickt. */
    @Synchronized fun hold(on: Boolean) {
        held = on
        if (!on) return
        fade()
        waiting[1].clear()
        position[1] = 0
    }

    /** Die Antwort verstummt, ein Abschiedston klingt noch aus. Leiser ist die naechste nicht mehr: Nach einem Abriss sagt das der Laptop nicht. */
    @Synchronized fun quiet() {
        fade()
        ducked = false
    }

    @Synchronized fun flush(id: Long) {
        fade()
        tell(Told(id, if (this.id == id) heard else 0, 0.0, flushed = true))
        begin(0)
        reported = -1
        ducked = false
    }

    /** Was die App selbst noch sagen wollte, stimmt nicht mehr. Ein Ton, der schon klingt, klingt aus: Hoerte er mitten in der Schwingung auf, knackte es. */
    @Synchronized fun forget() {
        val rest = waiting[OWN].firstOrNull().takeIf { open && position[OWN] > 0 }
        waiting[OWN].clear()
        if (rest == null) position[OWN] = 0 else waiting[OWN].addLast(rest)
    }

    /** Alles vergessen, fuer das naechste Gespraech */
    @Synchronized fun clear() {
        waiting.forEach { it.clear() }
        position.fill(0)
        tail = DoubleArray(0)
        begin(0)
        reported = -1
        gain = 1.0
        held = false
        ducked = false
        lowered = false
        open = true
    }

    /** Fuellt den naechsten Block. `audible`: So viele Werte der ganzen Ausgabe waren bis jetzt zu hoeren. */
    @Synchronized fun mix(out: ShortArray, audible: Long) {
        if (sum.size != out.size) sum = FloatArray(out.size) else sum.fill(0f)
        if (open) take(ANSWER)
        val target = (if (ducked) DUCKED else 1.0) * (if (lowered) DUCKED else 1.0)
        for (i in sum.indices) {
            gain += (target - gain).coerceIn(-RAMP, RAMP)
            sum[i] = (sum[i] * gain).toFloat()
        }
        if (open) {
            take(ASIDE)
            take(OWN)
        }
        for (i in 0 until min(sum.size, tail.size - faded)) sum[i] = (sum[i] + tail[faded++]).toFloat()
        for (i in sum.indices) {
            energy += sum[i].toDouble() * sum[i]
            out[i] = (sum[i] * 32_768).roundToInt().coerceIn(-32_768, 32_767).toShort()
        }
        written += out.size
        since += out.size
        trail.addLast(written to given)
        while (trail.isNotEmpty() && trail.first().first <= audible) heard = trail.removeFirst().second
        val finished = id != 0L && waiting[ANSWER].isEmpty() && heard == given && reported != heard
        if (since >= REPORT || finished) report()
    }

    private fun take(lane: Int) {
        var filled = 0
        while (filled < sum.size) {
            val piece = waiting[lane].firstOrNull() ?: return
            if (lane == ANSWER && piece.id != id) { // Die vorige Antwort ist verklungen.
                heard = given
                report()
                begin(piece.id)
            }
            val count = min(sum.size - filled, piece.samples.size - position[lane])
            for (i in 0 until count) sum[filled + i] += piece.samples[position[lane] + i] / 32_768f
            filled += count
            position[lane] += count
            if (lane == ANSWER) given += count
            if (position[lane] >= piece.samples.size) {
                waiting[lane].removeFirst()
                position[lane] = 0
            }
        }
    }

    private fun begin(id: Long) {
        this.id = id
        given = 0
        heard = 0
        trail.clear()
    }

    /** Die Antwort verstummt in 5 ms. Hoerte sie mitten in der Schwingung auf, knackte es. */
    private fun fade() {
        val from = position[ANSWER]
        val rest = waiting[ANSWER].firstOrNull()?.samples
        waiting[ANSWER].clear()
        position[ANSWER] = 0
        faded = 0
        val length = if (rest == null) 0 else min(FADE, rest.size - from)
        tail = DoubleArray(length) { rest!![from + it] / 32_768.0 * gain * (1 - it.toDouble() / length) }
    }

    private fun report() {
        val level = sqrt(energy / max(1, since))
        energy = 0.0
        since = 0
        if (id != 0L && (level > 0 || reported != heard)) tell(Told(id, heard, level, flushed = false))
        reported = heard
    }

    private companion object {
        const val ANSWER = 0
        const val ASIDE = 1
        const val OWN = 2
        const val REPORT = 2400 // Alle 50 ms melden, wie viel zu hoeren war.
        const val FADE = 240
        const val DUCKED = 0.22
        const val RAMP = 1 / (0.06 * 48_000)
    }
}
