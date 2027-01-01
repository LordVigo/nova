package de.codepopper.nova.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private val EARPIECE = Way(1, Kind.EARPIECE, "Hörmuschel")
private val SPEAKER = Way(2, Kind.SPEAKER, "Lautsprecher")
private val BUDS = Way(7, Kind.BLUETOOTH, "Buds")
private val CABLE = Way(9, Kind.CABLE, "Kabel")

/** Ein Handy mit Headsets. Bluetooth braucht 1,2 s fuer eine Verbindung, alles andere nur einen Augenblick. */
private class Bench(vararg ways: Way, var answers: Boolean = true) : Wayfinder.Road, Wayfinder.Ear {
    override var now = 1_000_000L
    val there = (listOf(EARPIECE, SPEAKER) + ways).toMutableList()
    val finder = Wayfinder(this, this)
    private val did = mutableListOf<String>()
    private val diary = mutableListOf<String>()
    var out: Kind? = null // Vor dem ersten Ton weiss Android es selbst noch nicht.
    private var due: Long? = null
    private var coming: Pair<Long, Kind>? = null

    override fun ways() = there.toList()
    override fun reaches(way: Way) = out?.let { it == way.kind }
    override fun connect(way: Way, anew: Boolean) {
        did += if (anew) "${way.name} von vorn" else way.name
        val arrives = now + if (way.kind.wireless) 1_200 else 20
        coming = if (answers || !way.kind.wireless) arrives to way.kind else null
    }
    override fun wake(delay: Long?) { due = delay?.let { now + it } }
    override fun note(text: String) { diary += text }
    override fun hold(deaf: Boolean) { did += if (deaf) "still" else "warten" }
    override fun resume() { did += "weiter" }
    override fun pressed() { did += "Druck" }
    override fun doubtful(pressed: Boolean) { did += "im Zweifel stumm" }

    fun pass(milliseconds: Long) {
        val end = now + milliseconds
        while (true) {
            val next = listOfNotNull(due, coming?.first).minOrNull()?.takeIf { it <= end } ?: break
            check(next > now || due != now) { "Der Wecker dreht sich im Kreis." }
            now = maxOf(now, next)
            coming?.takeIf { it.first <= now }?.let {
                out = it.second
                coming = null
            }
            if (due?.let { it <= now } == true) {
                due = null
                finder.look()
            }
        }
        now = end
    }

    /** Die Gespraechsverbindung reisst ab, Android weicht auf das Handy selbst aus. */
    fun drop() {
        coming = null
        out = Kind.EARPIECE
        finder.look()
    }

    fun unplug(way: Way) {
        there -= way
        if (out == way.kind) out = Kind.EARPIECE
        finder.choose()
    }

    fun plug(way: Way) {
        there += way
        finder.choose()
    }

    fun begin() = apply {
        finder.start()
        pass(5_000)
        news()
    }

    fun news(): List<String> = did.toList().also { did.clear() }
    fun said(): List<String> = diary.toList().also { diary.clear() }
    val idle get() = due == null
}

class WayfinderTest {
    @Test fun the_voice_waits_until_the_headset_is_connected() = with(Bench(BUDS)) {
        finder.start()
        assertEquals(listOf("warten", "Buds"), news())
        pass(1_100)
        assertTrue(news().isEmpty())
        pass(200)
        assertEquals(listOf("weiter"), news())
        assertEquals(BUDS, finder.way)
        assertTrue(idle) // Danach kostet es keinen Strom mehr.
    }

    @Test fun hanging_up_at_the_headset_is_a_press() = with(Bench(BUDS).begin()) {
        drop()
        assertEquals(listOf("still"), news())
        pass(5_000)
        assertEquals(listOf("Buds", "Druck", "weiter"), news())
        assertTrue(idle)
    }

    @Test fun a_media_key_is_a_press() = with(Bench(BUDS).begin()) {
        finder.key(HeadsetKey.Key.PAUSE, down = true)
        finder.key(HeadsetKey.Key.PAUSE, down = false)
        assertEquals(listOf("Druck"), news())
    }

    @Test fun when_android_does_not_know_it_is_no_press() = with(Bench(BUDS).begin()) {
        out = null // Die Ausgabe brach ab und beginnt neu.
        finder.look()
        out = Kind.BLUETOOTH
        finder.look()
        pass(5_000)
        assertTrue(news().isEmpty())
    }

    @Test fun switched_off_the_voice_moves_on_without_a_press() = with(Bench(BUDS).begin()) {
        drop()
        pass(600)
        unplug(BUDS)
        pass(5_000)
        assertEquals(listOf("still", "warten", "Lautsprecher", "weiter"), news())
        assertEquals(SPEAKER, finder.way)
        assertTrue("Buds ist weg." in said())
    }

    @Test fun it_notices_a_missing_headset_even_if_nobody_tells() = with(Bench(BUDS).begin()) {
        drop()
        there -= BUDS
        pass(5_000)
        assertEquals(listOf("still", "warten", "Lautsprecher", "weiter"), news())
    }

    @Test fun a_pulled_cable_leads_back_to_the_headset() = with(Bench(BUDS).begin()) {
        finder.pick = Kind.CABLE
        plug(CABLE)
        pass(1_000)
        assertEquals(listOf("warten", "Kabel", "weiter"), news())
        unplug(CABLE)
        pass(5_000)
        assertEquals(listOf("warten", "Buds", "weiter"), news())
    }

    @Test fun a_new_headset_takes_over_at_once() = with(Bench().begin()) {
        plug(BUDS)
        pass(5_000)
        assertEquals(listOf("warten", "Buds", "weiter"), news())
        finder.choose() // Beim Anmelden meldet Android noch einmal alles, was da ist.
        assertTrue(news().isEmpty())
    }

    @Test fun a_headset_that_does_not_answer_is_left_alone_until_it_comes_back() = with(Bench(BUDS, answers = false)) {
        finder.start()
        pass(20_000)
        assertEquals(listOf("warten", "Buds", "Buds von vorn", "Buds von vorn", "warten", "Lautsprecher", "weiter"), news())
        assertTrue("Mit Buds kam keine Verbindung zustande." in said())
        finder.choose()
        assertTrue(news().isEmpty())
        unplug(BUDS)
        plug(BUDS.copy(id = 8)) // Wieder da hat es eine neue Kennung.
        assertEquals(listOf("warten", "Buds"), news())
    }

    @Test fun a_call_does_not_ban_the_headset() = with(Bench(BUDS).begin()) {
        answers = false
        drop()
        finder.ring(true)
        pass(600_000) // Klingeln und Telefonat
        answers = true
        finder.ring(false)
        news()
        pass(6_000)
        assertEquals(BUDS, finder.way)
        assertFalse("Druck" in news())
    }

    /** Zum Beispiel, weil jemand anrief, waehrend das Handy auf „Nicht stören“ stand. Stunden spaeter soll nicht das Handy in der Tasche zuhoeren. */
    @Test fun a_press_brings_a_refused_headset_back() = with(Bench(BUDS, answers = false)) {
        finder.start()
        pass(20_000)
        news()
        finder.key(HeadsetKey.Key.PAUSE, down = true)
        assertEquals(listOf("Druck", "warten", "Buds"), news()) // Der Druck zaehlt trotzdem.
    }

    @Test fun a_key_from_another_app_is_no_press() = with(Bench(BUDS, answers = false)) {
        finder.start()
        pass(20_000)
        news()
        finder.key(HeadsetKey.Key.PAUSE, down = true, trusted = false)
        assertEquals(listOf("im Zweifel stumm"), news()) // Ueber das Headset sagt sie nichts, also wird es auch nicht neu gesucht.
    }

    /** Sonst schwiege Nova bei jedem Druck am Kabel, nur weil daneben ein anderes Headset ablehnt. */
    @Test fun whoever_has_a_cable_in_is_left_alone() = with(Bench(BUDS, CABLE, answers = false)) {
        finder.start()
        pass(20_000)
        news()
        finder.key(HeadsetKey.Key.HOOK, down = true)
        assertEquals(listOf("Druck"), news())
    }

    @Test fun it_knows_when_only_the_phone_is_left() = with(Bench(BUDS).begin()) {
        assertFalse(finder.stranded)
        unplug(BUDS)
        pass(1_000)
        assertTrue(finder.stranded)
        plug(BUDS.copy(id = 8))
        pass(5_000)
        assertFalse(finder.stranded)
        finder.pick = Kind.SPEAKER
        finder.choose()
        pass(1_000)
        assertFalse(finder.stranded) // So wollte es der Nutzer.
    }

    @Test fun whoever_never_had_a_headset_misses_none() = with(Bench().begin()) { assertFalse(finder.stranded) }

    @Test fun whoever_chooses_it_gets_another_try() = with(Bench(BUDS, answers = false)) {
        finder.start()
        pass(20_000)
        news()
        finder.pick = Kind.BLUETOOTH
        finder.choose()
        assertEquals(listOf("warten", "Buds"), news())
    }

    @Test fun a_new_talk_tries_every_headset_again() = with(Bench(BUDS, answers = false)) {
        finder.start()
        pass(20_000)
        finder.stop()
        news()
        finder.start()
        assertEquals(listOf("warten", "Buds"), news())
    }

    @Test fun the_choice_of_the_user_is_no_press() = with(Bench(BUDS).begin()) {
        drop()
        finder.pick = Kind.SPEAKER
        finder.choose()
        pass(5_000)
        assertEquals(listOf("still", "warten", "Lautsprecher", "weiter"), news())
    }

    @Test fun ringing_is_no_press() = with(Bench(BUDS).begin()) {
        drop()
        finder.ring(true)
        pass(20_000)
        assertEquals(listOf("still"), news())
        finder.ring(false)
        pass(5_000)
        assertEquals(listOf("Buds", "weiter"), news())
    }

    /** Begann das Gespraech noch waehrend des Anrufs, steht dessen Verbindung danach ein paar Sekunden. `VoiceAudio.begin` sagt es deshalb vor dem Anfang. */
    @Test fun the_end_of_an_earlier_call_is_no_press() = with(Bench(BUDS)) {
        out = Kind.BLUETOOTH
        finder.ring(true)
        finder.start()
        finder.ring(false)
        pass(3_000)
        drop()
        pass(5_000)
        assertEquals(listOf("warten", "Buds", "weiter", "still", "Buds", "weiter"), news())
    }

    @Test fun whoever_mutes_by_hand_meanwhile_wins() = with(Bench(BUDS).begin()) {
        drop()
        finder.forget()
        pass(5_000)
        assertEquals(listOf("still", "Buds", "weiter"), news())
    }

    @Test fun after_the_talk_nothing_happens_anymore() = with(Bench(BUDS).begin()) {
        drop()
        news()
        finder.stop()
        assertNull(finder.way)
        assertTrue(idle)
        finder.look()
        finder.choose() // Eine Meldung von Android war noch unterwegs.
        finder.key(HeadsetKey.Key.PAUSE, down = true)
        pass(20_000)
        assertTrue(news().isEmpty())
    }

    @Test fun without_any_way_it_waits_for_one() = with(Bench(BUDS).begin()) {
        there.clear()
        finder.choose()
        pass(1_000)
        assertNull(finder.way)
        plug(SPEAKER)
        pass(1_000)
        assertEquals(listOf("warten", "Lautsprecher", "weiter"), news())
    }
}
