package de.codepopper.nova.core

import kotlin.math.abs
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

private const val STEP = 480 // 10 ms, so viel schreibt die App auf einmal
private const val DELAY = 2880L // 60 ms Vorrat im Lautsprecher

/** Ein Lautsprecher, der alles mit 60 ms Verspaetung hoeren laesst */
private class Speaker(private val delay: Long = DELAY) {
    val told = mutableListOf<Told>()
    val heard = Heard { told += it }
    var written = 0L
    var last = ShortArray(STEP)

    fun step(count: Int = 1): Speaker = apply {
        repeat(count) {
            last = ShortArray(STEP)
            written += STEP
            heard.mix(last, written - delay)
        }
    }

    fun says(id: Long, length: Int, lane: Int = 0) = heard.play(lane, id, ShortArray(length) { 16_384 })
    fun news(): List<Told> = told.toList().also { told.clear() }
    val loud get() = last.last() / 32768.0
}

class HeardTest {
    @Test fun it_plays_and_counts_exactly_like_the_page() {
        val page = Worklets.golden
        assertEquals("windows/web/js/worklets.js ist neu. Rufe android/tools/worklets.mjs auf und gleiche Heard.kt an.", page.source, Worklets.today())
        var at = 0
        val said = mutableListOf<Worklets.Report>()
        val heard = Heard { said += Worklets.Report(at, it.id, it.samples, it.level, it.flushed) }
        val out = ShortArray(page.quantum)
        var written = 0L
        page.blocks.forEachIndexed { block, (first, last, _) ->
            at = block
            for (event in page.events.filter { it.at == block }) when (event.`do`) {
                "play" -> heard.play(event.lane, event.id, Worklets.noise(event.length, event.seed))
                "duck" -> heard.ducked = event.on
                "flush" -> heard.flush(event.id)
            }
            written += page.quantum
            heard.mix(out, written - page.delay * page.quantum)
            assertEquals("Block $block", listOf(first, last), listOf(out.first(), out.last()).mapIndexed { i, value -> near(value, if (i == 0) first else last) })
        }
        assertEquals(page.said.map { it.copy(level = 0.0) }, said.map { it.copy(level = 0.0) })
        page.said.zip(said).forEach { (wanted, found) -> assertEquals(wanted.level, found.level, 1e-9) }
    }

    /** Die App rechnet am Ende auf ganze Zahlen um, die Seite nicht. */
    private fun near(value: Short, wanted: Double) = if (abs(value / 32768.0 - wanted) <= 0.5001 / 32768) wanted else value / 32768.0

    @Test fun it_reports_every_50_ms_and_at_once_at_the_end() = with(Speaker()) {
        says(3, 24_000)
        val when_ = mutableListOf<List<Any>>()
        repeat(60) { step().news().forEach { when_ += listOf(written, it.samples, it.level > 0.4) } }
        assertEquals(
            listOf(
                listOf(2400L, 0L, true), listOf(4800L, 1920L, true), listOf(7200L, 4320L, true), listOf(9600L, 6720L, true), listOf(12_000L, 9120L, true),
                listOf(14_400L, 11_520L, true), listOf(16_800L, 13_920L, true), listOf(19_200L, 16_320L, true), listOf(21_600L, 18_720L, true), listOf(24_000L, 21_120L, true),
                listOf(26_400L, 23_520L, false), listOf(26_880L, 24_000L, false), // Alles gespielt: sofort, nicht erst beim naechsten Mal
            ),
            when_,
        )
        assertFalse(heard.busy)
    }

    @Test fun it_gets_quieter_and_louder_smoothly() = with(Speaker()) {
        says(3, 48_000)
        step(3)
        heard.ducked = true
        assertEquals(listOf(0.8333, 0.6667, 0.5, 0.3333, 0.22, 0.22), List(6) { Math.round(step().loud * 2 * 10_000) / 10_000.0 })
        heard.lowered = true // Dazu noch die Ansage der Navigation
        step(5)
        assertEquals(0.22 * 0.22 / 2, loud, 1e-4)
        heard.ducked = false
        heard.lowered = false
        step(7)
        assertEquals(0.5, loud, 1e-4)
    }

    @Test fun a_flush_ends_it_softly_and_says_how_much_was_heard() = with(Speaker()) {
        says(3, 48_000)
        step(8)
        news()
        heard.flush(3)
        assertEquals(listOf(Told(3, 960, 0.0, flushed = true)), news())
        step()
        assertEquals(listOf(0.5, 0.25, 0.0), listOf(0, 120, 240).map { last[it] / 32768.0 }) // In 5 ms auf null, sonst knackt es.
        says(4, 4800)
        step(20)
        assertEquals(4L to 4800L, news().last().run { id to samples }) // Die naechste Antwort zaehlt von vorn.
        heard.flush(99)
        assertEquals(listOf(Told(99, 0, 0.0, flushed = true)), news()) // Eine Antwort ist immer noetig, der Laptop wartet darauf.
    }

    @Test fun after_a_flush_nova_is_as_loud_as_before() = with(Speaker()) {
        says(3, 48_000)
        heard.ducked = true
        step(10)
        heard.flush(3)
        says(4, 48_000)
        step(8)
        assertEquals(0.5, loud, 1e-4)
    }

    @Test fun without_the_sound_everything_new_is_lost_but_the_count_stays() = with(Speaker()) {
        says(3, 48_000)
        says(0, 48_000, lane = 1) // Dazu eine Melodie
        step(20)
        heard.hold(true)
        says(3, 48_000)
        says(0, 4800, lane = 1)
        step(10)
        assertEquals(0.0, loud, 0.0)
        news()
        heard.flush(3)
        assertEquals(listOf(Told(3, 9600, 0.0, flushed = true)), news()) // Was noch unterwegs war, kam auch noch heraus.
        heard.hold(false)
        says(4, 4800)
        step()
        assertEquals(0.5, loud, 1e-4)
    }

    @Test fun until_the_way_stands_nothing_is_lost() = with(Speaker()) {
        heard.open = false // Bluetooth verbindet noch.
        says(3, 4800)
        says(0, 960, lane = 1)
        step(100)
        assertEquals(0.0, loud, 0.0)
        assertTrue(heard.busy)
        assertEquals(listOf<Told>(), news().filter { it.samples > 0 })
        heard.open = true
        step()
        assertEquals(1.0, loud, 1e-4)
        step(20)
        assertEquals(3L to 4800L, news().last().run { id to samples })
    }

    @Test fun the_tones_of_the_app_always_sound() = with(Speaker()) {
        heard.hold(true)
        heard.open = false
        says(0, 960, lane = 2)
        step(100)
        assertEquals(0.0, loud, 0.0) // Auch sie warten auf das Headset, sonst hoerte sie niemand.
        heard.open = true
        step()
        assertEquals(0.5, loud, 1e-4)
        assertTrue(heard.busy)
        step(2)
        assertFalse(heard.busy)
        assertTrue(news().isEmpty()) // Nummer 0 kennt der Laptop nicht.
    }

    /** Klingelt das Handy, ist das Headset so lange weg. Danach kamen alle Toene nacheinander, auch ein „stumm“, das laengst nicht mehr stimmte. */
    @Test fun after_waiting_only_the_latest_tone_sounds() = with(Speaker()) {
        heard.open = false
        repeat(3) { says(0, 960, lane = 2) }
        heard.open = true
        step(2)
        assertEquals(0.5, loud, 1e-4)
        assertEquals(0.0, step().loud, 0.0)
    }

    @Test fun a_tone_that_no_longer_holds_is_not_heard() = with(Speaker()) {
        says(0, 960, lane = 2)
        step()
        heard.open = false // Mitten im Ton
        heard.forget()
        heard.open = true
        assertEquals(0.0, step().loud, 0.0)
        assertFalse(heard.busy)
        says(0, 960, lane = 2)
        assertEquals(0.5, step().loud, 1e-4) // Der naechste faengt von vorn an.
        heard.forget()
        assertEquals(0.5, step().loud, 1e-4) // Was schon klingt, klingt aus, sonst knackt es.
        assertEquals(0.0, step().loud, 0.0)
    }

    @Test fun at_the_end_only_the_farewell_rings_out() = with(Speaker()) {
        says(3, 48_000)
        says(0, 4800, lane = 1)
        step(5)
        heard.quiet()
        step()
        assertEquals(0.5, loud, 1e-4) // Die Antwort ist weg, der Abschiedston nicht.
        step(5)
        assertEquals(0.0, loud, 0.0)
        step(6)
        assertFalse(heard.busy)
    }

    /** Reisst die Verbindung ab, waehrend jemand dazwischenredet, sagt der Laptop nie, dass es vorbei ist. */
    @Test fun after_a_break_nova_is_as_loud_as_before() = with(Speaker()) {
        says(3, 48_000)
        heard.ducked = true
        step(10)
        heard.quiet()
        says(4, 48_000)
        step(8)
        assertEquals(0.5, loud, 1e-4)
    }

    @Test fun cleared_it_starts_from_nothing() = with(Speaker()) {
        says(3, 48_000)
        heard.ducked = true
        heard.hold(true)
        heard.hold(false)
        says(3, 48_000)
        step(5)
        heard.clear()
        news()
        step(20)
        assertEquals(0.0, loud, 0.0)
        assertTrue(news().isEmpty())
        assertFalse(heard.busy)
        says(4, 4800)
        step()
        assertEquals(0.5, loud, 1e-4)
    }

    @Test fun too_loud_is_cut_off_and_does_not_wrap() = with(Speaker()) {
        repeat(3) { heard.play(it, 3, ShortArray(960) { 20_000 }) }
        step()
        assertEquals(32_767, last.last().toInt())
        repeat(3) { heard.play(it, 3, ShortArray(960) { -20_000 }) }
        step(2)
        assertEquals(-32_768, last.last().toInt())
    }
}
