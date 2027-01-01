package de.codepopper.nova.core

import kotlin.random.Random
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Ein Handy ohne Handy: merkt sich, was es tun sollte, und laesst die Zeit vergehen. */
private class Phone(interrupted: Boolean = false) : Body {
    override var now = 1_000_000L
    val did = mutableListOf<String>()
    val talk = Talk(this, interrupted)
    var shown = Shown()
    var decisions = 0
    var searches = 0
    val greetings = mutableListOf<List<String>>() // Was bis dahin geschehen war
    val plans = mutableListOf<Plan>()
    val carried = mutableListOf<Boolean>() // Haette der Laptop die Melodie dazu ueber das Gespraech geschickt?
    private var due: Long? = null

    override fun connect() { did += "verbinden" }
    override fun drop() { did += "trennen" }
    override fun find() { searches++ }
    override fun send(text: String) { did += text }
    override fun open() { did += "öffnen" }
    override fun close() { did += "schließen" }
    override fun listen(on: Boolean) { did += if (on) "zuhören" else "weghören" }
    override fun quiet() { did += "verstummen" }
    override fun reclaim() { did += "zurückholen" }
    override fun rest(on: Boolean) { did += if (on) "ruhen" else "aufwachen" }
    override fun receipt(tone: Tone) { did += "Ton: " + mapOf(Tone.OPEN to "offen", Tone.MUTE to "stumm", Tone.SEEKING to "suche", Tone.OVER to "Ende").getValue(tone) }
    override fun decided() { decisions++ }
    override fun duck(on: Boolean) { did += "leiser $on" }
    override fun flush(id: Long) { did += "verwerfen $id" }
    override fun wake(delay: Long?) { due = delay?.let { now + it } }
    override fun show(state: Shown) { shown = state }
    override fun greeted() { greetings += did.toList() }
    override fun plan(plan: Plan, shown: Shown) {
        plans += plan
        carried += shown.carries
    }

    fun pass(milliseconds: Long) {
        val end = now + milliseconds
        var standing = 0
        while (true) {
            val next = due?.takeIf { it <= end } ?: break
            due = null
            standing = if (next > now) 0 else standing + 1
            check(standing < 5) { "Der Wecker dreht sich im Kreis." } // Am Handy liefe der Prozessor heiss.
            now = maxOf(now, next)
            talk.tick()
        }
        now = end
    }

    /** Die Zeit vergeht, und der Laptop beantwortet jede Frage. */
    fun calm(milliseconds: Long) {
        val end = now + milliseconds
        while (now < end) {
            pass(minOf(500, end - now))
            if (did.removeAll { it == Say.alive() }) hears("""{"type":"alive"}""")
        }
    }

    /** So lange kommt keine Verbindung zustande, jeder Versuch scheitert gleich. */
    fun away(milliseconds: Long) {
        val end = now + milliseconds
        if (talk.shown.line == Line.ONLINE) talk.lost(Trouble.AWAY)
        while (now < end) {
            pass(minOf(100, end - now))
            if (did.remove("verbinden")) talk.lost(Trouble.AWAY)
        }
    }

    /** Was seit dem letzten Fragen geschah */
    fun news(): List<String> = did.toList().also { did.clear() }

    fun hears(vararg messages: String) = messages.forEach(talk::heard)

    fun hello(holder: String? = null, phase: String = "off", api: Int = 2) = hears(
        """{"type":"hello","api":$api,"you":{"device":"ich","role":"core"},"phase":"$phase","mode":"voice","devices":{"holder":${holder?.let { "\"$it\"" }},
            "list":[{"id":"pc","name":"Laptop","kind":"pc","online":true},{"id":"ich","name":"Fold7","kind":"app","online":true}]}}""",
    )

    fun plan() = hears("""{"type":"plan","rev":3,"epoch":"5f3a9c1e","calls":[]}""")
    fun phase(phase: String) = hears("""{"type":"phase","phase":"$phase","detail":""}""")
    fun sound(on: Boolean) = hears("""{"type":"sound","on":$on}""")
    fun holder(id: String?) = hears("""{"type":"devices","holder":${id?.let { "\"$it\"" }},"list":[{"id":"pc","name":"Laptop"},{"id":"ich","name":"Fold7"}]}""")

    /** Verbunden, ohne Gespraech */
    fun online() = apply {
        talk.check()
        talk.opened()
        hello()
        plan()
        news()
    }

    /** Das Gespraech laeuft, und sein Ton ist hier. */
    fun talking() = apply {
        online()
        talk.talk()
        holder("ich")
        sound(true)
        phase("listening")
        talk.sound()
        news()
    }

    fun back(phase: String = "listening") {
        talk.opened()
        hello("ich", phase)
        sound(true)
    }
}

private val MIC = Say.mic(on = true, fresh = true)
private const val HOUR = 3_600_000L

class TalkTest {
    // --- Verbinden

    @Test fun it_connects_and_shows_what_the_laptop_says() = with(Phone()) {
        assertEquals(Line.AWAY, talk.shown.line)
        talk.check()
        assertEquals(listOf("verbinden"), news())
        assertEquals(Line.CONNECTING, shown.line)
        talk.opened()
        hello("pc", "speaking")
        assertEquals(listOf(Line.ONLINE, "speaking", "Laptop", false), listOf(shown.line, shown.phase, shown.holder, shown.here))
        hears("""{"type":"mode","mode":"mcp"}""", """{"type":"muted","on":true}""")
        assertEquals("mcp" to true, shown.mode to shown.muted)
        holder(null)
        phase("off")
        assertEquals("" to "off", shown.holder to shown.phase)
        assertTrue(news().isEmpty())
    }

    @Test fun it_tries_again_and_waits_longer_each_time() = with(Phone()) {
        talk.check()
        val tries = mutableListOf<Long>()
        val begin = now
        while (tries.size < 4) {
            news()
            talk.lost(Trouble.AWAY)
            while ("verbinden" !in did) pass(10)
            tries += now - begin
        }
        assertEquals(listOf(500L, 1350L, 2800L, 5260L), tries)
        assertEquals(Line.AWAY, shown.line) // Bleibt stehen, sonst spraenge die Anzeige bei jedem Versuch hin und her.
        talk.opened()
        hello()
        news()
        talk.lost(Trouble.AWAY)
        pass(500)
        assertEquals(listOf("verbinden"), news()) // Nach einem Erfolg wieder von vorn
    }

    @Test fun after_ten_minutes_only_events_wake_it() = with(Phone()) {
        talk.check()
        for (round in 1..60) {
            talk.lost(Trouble.AWAY)
            pass(31_000)
        }
        news()
        assertEquals(Line.AWAY, shown.line)
        pass(3_600_000)
        assertTrue(news().isEmpty())
        talk.check()
        assertEquals(listOf("verbinden"), news())
    }

    @Test fun a_stranger_is_not_tried_again_by_itself() = with(Phone()) {
        for ((trouble, line) in listOf(Trouble.STRANGER to Line.STRANGER, Trouble.UNPAIRED to Line.UNPAIRED)) {
            talk.check()
            talk.lost(trouble)
            news()
            pass(3_600_000)
            assertEquals(line, shown.line)
            assertTrue(news().isEmpty())
            talk.net(NetStep.REPLACE) // In einem anderen Netz gehoert die Adresse vielleicht wieder dem Laptop.
            assertEquals(listOf("verbinden"), news())
        }
    }

    @Test fun without_a_network_it_waits() = with(Phone()) {
        online()
        talk.net(NetStep.WAIT)
        talk.lost(Trouble.AWAY)
        pass(60_000)
        assertTrue(news().isEmpty())
        talk.net(NetStep.CHECK)
        assertEquals(listOf("verbinden"), news())
    }

    @Test fun a_change_of_network_connects_at_once() = with(Phone()) {
        online()
        talk.net(NetStep.REPLACE)
        assertEquals(listOf("verbinden"), news())
        pass(5_000)
        assertTrue(news().isEmpty()) // Und nur einmal
        talk.opened()
        hello()
        assertEquals(Line.ONLINE, shown.line)
    }

    /** Der Laptop hat vom Router eine neue Adresse bekommen. Einmal vergeblich heisst noch nichts, das kommt bei jedem Funkloch vor. */
    @Test fun after_two_vain_attempts_it_looks_for_the_laptop_by_name() = with(Phone().online()) {
        talk.lost(Trouble.AWAY)
        assertEquals(0, searches)
        pass(500)
        talk.lost(Trouble.AWAY)
        assertEquals(1, searches)
        away(59_000) // Ist er nur aus, fragt sie nicht bei jedem Versuch das ganze Netz.
        assertEquals(1, searches)
        away(30_000)
        assertEquals(2, searches)
        talk.check()
        talk.opened()
        hello()
        talk.lost(Trouble.AWAY)
        assertEquals(2, searches) // Seit der letzten Verbindung wieder das erste Mal
    }

    @Test fun a_stranger_at_his_address_sends_it_looking_at_once() = with(Phone().online()) {
        talk.net(NetStep.REPLACE)
        talk.lost(Trouble.STRANGER)
        assertEquals(1, searches)
    }

    @Test fun it_does_not_look_without_a_network_or_when_unpaired() = with(Phone().online()) {
        talk.net(NetStep.WAIT)
        repeat(3) { talk.lost(Trouble.AWAY) }
        talk.net(NetStep.CHECK)
        repeat(3) { talk.lost(Trouble.UNPAIRED) }
        assertEquals(0, searches)
    }

    @Test fun who_asks_again_does_not_wait_for_the_minute() = with(Phone().online()) {
        away(5_000)
        assertEquals(1, searches)
        away(5_000)
        assertEquals(1, searches) // Von selbst nur einmal in der Minute
        talk.check() // Jemand oeffnet die App.
        away(5_000)
        assertEquals(2, searches)
    }

    @Test fun a_new_network_is_searched_without_waiting_for_the_minute() = with(Phone().online()) {
        talk.net(NetStep.REPLACE)
        talk.lost(Trouble.STRANGER)
        pass(5_000)
        talk.net(NetStep.REPLACE) // Aus dem fremden WLAN nach Hause
        talk.lost(Trouble.STRANGER)
        assertEquals(2, searches)
    }

    @Test fun a_dead_line_is_noticed_when_somebody_asks() = with(Phone()) {
        online()
        talk.check()
        assertEquals(listOf(Say.alive()), news())
        hears("""{"type":"alive"}""")
        pass(60_000)
        assertTrue(news().isEmpty())
        talk.check()
        pass(9_900)
        assertEquals(listOf(Say.alive()), news())
        pass(200)
        assertEquals(listOf("verbinden"), news())
    }

    @Test fun whoever_connects_but_never_greets_is_dropped() = with(Phone()) {
        talk.check()
        talk.opened()
        news()
        pass(10_100)
        assertEquals(listOf("verbinden"), news())
    }

    @Test fun a_newer_laptop_asks_for_a_newer_app() = with(Phone()) {
        talk.check()
        talk.opened()
        hello(api = 3)
        assertEquals(Line.OUTDATED, shown.line)
        assertTrue(shown.problem, "App" in shown.problem)
        assertEquals("trennen", news().last())
        pass(3_600_000)
        assertTrue(news().isEmpty())
        talk.check()
        talk.opened()
        hello(api = 1)
        assertTrue(shown.problem, "Laptop" in shown.problem)
        assertEquals(emptyList<List<String>>(), greetings)
    }

    /** Was am Handy schon erledigt ist, erfaehrt der Laptop vor allem anderen, und zwar bei jeder neuen Verbindung. */
    @Test fun the_alarms_come_first() {
        with(Phone()) {
            talk.talk()
            talk.opened()
            assertEquals(emptyList<List<String>>(), greetings)
            hello()
            assertEquals(listOf("verbinden", Say.start()), news())
            assertEquals(listOf(listOf("verbinden")), greetings)
        }
        with(Phone(interrupted = true)) {
            repeat(2) {
                back()
                assertEquals(listOf(Say.stop()), news())
                talk.lost(Trouble.AWAY)
            }
            assertEquals(listOf(emptyList<String>(), emptyList()), greetings)
        }
    }

    /** Auf derselben Verbindung noch einmal begruesst, will der Laptop auch noch einmal alles wissen. */
    @Test fun every_greeting_is_answered() = with(Phone().online()) {
        repeat(2) { hello() }
        assertEquals(3, greetings.size)
    }

    /** Der Laptop schickt seinen Plan, sobald er das erste Mal hoert, was gestellt ist. Kaeme das vor den Reaktionen, waere der Plan schon ueberholt. */
    @Test fun nothing_about_the_alarms_overtakes_the_greeting() = with(Phone()) {
        fun tells() = news().also { talk.tell("armed") }.let { "armed" in news() }
        assertFalse(tells())
        talk.check()
        assertFalse(tells()) // OkHttp hoebe es auf und schickte es als Erstes.
        talk.opened()
        assertFalse(tells())
        hello()
        assertTrue(tells())
        talk.net(NetStep.REPLACE)
        assertFalse(tells())
        talk.opened()
        assertFalse(tells())
        hello()
        assertTrue(tells())
        talk.lost(Trouble.AWAY)
        assertFalse(tells())
    }

    @Test fun a_plan_is_for_the_alarms_only() = with(Phone().talking()) {
        val before = shown
        hears("""{"type":"plan","rev":3,"epoch":"5f3a9c1e","calls":[{"id":"a1b2c3d4@2026-12-31T07:00","art":"wecker","at":1798696800}]}""")
        assertEquals(Plan(3, "5f3a9c1e", listOf(Call("a1b2c3d4@2026-12-31T07:00", "wecker", at = 1798696800))), plans.last())
        assertEquals(before to emptyList<String>(), shown to news())
    }

    /** Vor dem ersten Plan hat er sich vielleicht gemeldet, als hier niemand zuhoerte. Den Plan danach schickt er im Augenblick der Melodie. */
    @Test fun after_a_break_the_talk_carries_no_melody_before_the_first_plan() = with(Phone().talking()) {
        assertTrue(shown.carries)
        plan()
        talk.lost(Trouble.AWAY)
        back()
        assertEquals(true to false, shown.talks to shown.carries)
        plan()
        assertTrue(shown.carries)
        plan()
        assertEquals(listOf(false, true, false, true), carried)
    }

    /** Meldet er sich, bevor er davon weiss, hoert es nur, wer am Laptop sitzt. */
    @Test fun an_open_microphone_counts_once_the_laptop_knows() = with(Phone().talking()) {
        fun muted(on: Boolean) = hears("""{"type":"muted","on":$on}""")
        talk.mute(true)
        talk.mute(false)
        assertTrue(shown.carries) // Von „Stumm“ weiss er noch nichts.
        muted(true)
        plan()
        assertEquals(false to false, shown.muted to shown.carries)
        muted(false)
        plan()
        assertEquals(listOf(false, false, true), carried)
    }

    /** Dem Laptop meldet die App dasselbe, siehe `Say.mic`. */
    @Test fun where_nova_must_be_quiet_no_melody_comes() = with(Phone().talking()) {
        talk.sound("Eine andere App spielt etwas ab.", still = true)
        assertEquals(true to false, shown.here to shown.talks)
        talk.sound()
        assertTrue(shown.talks)
        talk.mute(true)
        assertTrue(shown.talks) // Wer nur stumm ist, hoert Nova weiter.
        talk.sound(fresh = true, stranded = true)
        assertFalse(shown.talks)
        talk.end()
        assertFalse(shown.still)
    }

    // --- Gespraech

    @Test fun a_talk_begins_with_one_click() = with(Phone().online()) {
        talk.talk()
        assertEquals(listOf(Say.start()), news())
        assertTrue(shown.waiting)
        holder("ich")
        sound(true)
        assertEquals(listOf("öffnen"), news())
        assertEquals(true to false, shown.here to shown.waiting)
        phase("loading")
        talk.sound()
        assertEquals(listOf(MIC), news()) // Beim Laden hoert niemand zu.
        phase("listening")
        assertEquals(listOf("zuhören"), news())
        talk.talk()
        assertTrue(news().isEmpty()) // Laeuft schon.
    }

    @Test fun the_page_on_this_phone_begins_a_talk() = with(Phone().online()) {
        talk.visible(true)
        holder("ich")
        sound(true)
        assertEquals(listOf("öffnen"), news())
    }

    /** Sie beginnt das Gespraech oder holt den Ton her (15 „Audio-Hoheit“). Im Gespraech faellt sie Nova ins Wort (03 „Das Fenster des Assistenten“). */
    @Test fun the_side_key_talks_and_then_interrupts() = with(Phone().online()) {
        talk.press()
        assertEquals(listOf(Say.start()), news())
        talking()
        talk.press()
        assertEquals(listOf(Say.interrupt()), news())
        assertTrue(shown.here)
        holder("pc")
        sound(false)
        news()
        talk.press()
        assertEquals(listOf(Say.start()), news())
    }

    @Test fun whoever_is_mute_and_presses_the_side_key_wants_to_talk() = with(Phone().talking()) {
        talk.mute(true)
        news()
        talk.press()
        assertEquals(listOf(Say.interrupt(), Say.mic(true), "zuhören", "Ton: offen"), news()) // Vielleicht spricht Nova gerade, oder ein Wecker klingelt.
        talk.sound("Eine andere App spielt etwas ab.", still = true)
        news()
        talk.press()
        assertEquals(listOf(Say.interrupt(), "zurückholen"), news().take(2))
        talk.sound()
        assertEquals("Ton: offen", news().last())
    }

    @Test fun the_mode_can_be_chosen_from_the_bar() = with(Phone()) {
        talk.mode("vision")
        assertEquals(emptyList<String>(), news()) // Ohne Laptop gibt es nichts umzustellen.
        online()
        talk.mode("vision")
        assertEquals(listOf(Say.mode("vision")), news())
        assertEquals("voice", shown.mode)
        hears("""{"type":"mode","mode":"vision"}""")
        assertEquals("vision", shown.mode)
    }

    @Test fun a_hidden_app_sees_nothing() = with(Phone().talking()) {
        assertFalse(shown.blind) // Ohne Kamera fehlt auch nichts.
        hears("""{"type":"mode","mode":"vision"}""")
        assertTrue(shown.blind)
        talk.visible(true)
        assertFalse(shown.blind)
        talk.visible(false)
        assertTrue(shown.blind)
        holder("pc") // Dort filmt der Laptop selbst.
        sound(false)
        assertFalse(shown.blind)
    }

    @Test fun it_shows_the_last_sentence() = with(Phone().talking()) {
        hears("""{"type":"user_final","turn":1,"text":"Hallo.","frame":null,"typed":false}""")
        assertEquals(Sentence("Hallo.", own = true), shown.sentence)
        hears("""{"type":"agent_begin","turn":1,"id":4}""", """{"type":"agent_text","id":4,"text":"Na?"}""", """{"type":"agent_audio","id":4,"from":0,"to":3,"start":0,"samples":9}""")
        talk.played(4, 5)
        assertEquals(Sentence("Na?"), shown.sentence)
        holder("pc")
        sound(false)
        assertEquals(Sentence(), shown.sentence) // Was am Laptop gesprochen wird, steht nicht ueber der Sperre des Handys.
        phase("off")
        assertEquals(Sentence(), shown.sentence)
    }

    @Test fun after_a_crash_it_does_not_listen_by_itself() = with(Phone()) {
        talk.check()
        back()
        assertEquals(listOf("verbinden", Say.stop()), news())
        assertFalse(shown.here)
    }

    @Test fun after_a_crash_in_a_talk_even_the_open_app_stays_silent() = with(Phone(interrupted = true)) {
        talk.visible(true)
        talk.check()
        back()
        assertEquals(listOf("verbinden", Say.stop()), news())
        assertFalse(shown.here)
        sound(false)
        holder(null)
        phase("off")
        holder("ich")
        sound(true)
        assertEquals(listOf("öffnen"), news()) // Der naechste Druck auf „Gespräch starten“ zaehlt wieder.
    }

    /** Unterwegs beendet, und der Laptop haelt den Ton noch bereit. Endet das Programm davor sogar zweimal, hoert es beim Oeffnen der App trotzdem nicht zu. */
    @Test fun an_end_the_laptop_has_not_heard_of_outlives_the_program() {
        var phone = Phone().talking()
        phone.away(10_000)
        phone.talk.end()
        repeat(2) {
            phone = Phone(interrupted = phone.shown.unfinished)
            phone.talk.visible(true)
            phone.talk.check()
        }
        with(phone) {
            back()
            assertEquals(listOf("verbinden", Say.stop()), news())
            assertFalse(shown.here)
            sound(false)
            holder(null)
            phase("off")
            assertFalse(shown.unfinished) // Jetzt weiss er es.
        }
    }

    /** Nach dem Ende noch einmal vergeblich gedrueckt. Fand sich der Laptop Stunden spaeter wieder, ging bei offener App das Mikrofon von selbst auf. */
    @Test fun a_vain_press_does_not_bring_the_ended_talk_back() {
        val vain = listOf<Pair<String, Phone.() -> Unit>>(
            "ohne Laptop" to { away(20_000) },
            "in einem fremden WLAN" to { talk.lost(Trouble.STRANGER) },
            "das Programm endet, noch waehrend es sucht" to { away(1_000) },
        )
        for ((where, fails) in vain) for (crashed in listOf(false, true)) {
            var phone = if (crashed) Phone(interrupted = true) else Phone().talking()
            phone.away(60_000)
            if (!crashed) phone.talk.end()
            phone.talk.press()
            phone.fails()
            if (phone.shown.waiting) phone = Phone(interrupted = phone.shown.unfinished)
            with(phone) {
                away(HOUR)
                talk.visible(true)
                talk.check()
                news()
                back()
                assertEquals("$where, abgestürzt: $crashed", listOf(Say.stop()) to false, news() to shown.here)
                sound(false)
                holder(null)
                phase("off")
                holder("ich")
                sound(true)
                assertEquals(listOf("öffnen"), news()) // Wer jetzt auf der Seite beginnt, wird gehoert.
            }
        }
    }

    @Test fun a_click_waits_for_the_laptop_but_not_forever() = with(Phone()) {
        talk.talk()
        assertEquals(listOf("verbinden"), news())
        talk.opened()
        hello()
        assertEquals(listOf(Say.start()), news())

        val alone = Phone()
        alone.talk.talk()
        repeat(4) {
            alone.talk.lost(Trouble.AWAY)
            alone.pass(4_000)
        }
        assertFalse(alone.shown.waiting)
        assertTrue(alone.shown.problem, "Laptop" in alone.shown.problem)
        alone.news()
        alone.talk.opened()
        alone.hello()
        assertTrue(alone.news().isEmpty())
        assertEquals("", alone.shown.problem) // Inzwischen ist er da.
    }

    /** Wird der Laptop zugeklappt, scheint die Verbindung noch zu stehen, und in Bereitschaft fragt niemand nach. */
    @Test fun a_click_on_a_dead_line_connects_anew() = with(Phone().online()) {
        talk.talk()
        pass(9_900)
        assertEquals(listOf(Say.start()), news())
        pass(200)
        assertEquals(listOf("verbinden"), news())
        talk.opened()
        hello()
        assertEquals(listOf(Say.start()), news()) // Der Druck gilt noch.
        sound(true)
        assertEquals(listOf("öffnen"), news())
    }

    /** Sonst hiesse es „Nova hat nicht geantwortet“, und jeder weitere Druck ginge in dieselbe tote Leitung. */
    /** Der Laptop schlief und liest den alten Wunsch erst, wenn er wieder wach ist. Bis dahin steckt das Handy vielleicht in der Tasche. */
    @Test fun a_click_that_was_given_up_opens_nothing_later() = with(Phone().online()) {
        talk.visible(true)
        talk.talk()
        away(16_000)
        assertTrue(shown.problem, "Laptop" in shown.problem)
        news()
        back()
        assertEquals(listOf(Say.stop()), news().filter { it == Say.stop() || it == "öffnen" })
        assertFalse(shown.here)
        sound(false)
        holder(null)
        phase("off")
        assertFalse(shown.unfinished)
    }

    @Test fun a_click_on_a_dead_line_says_that_the_laptop_is_missing() = with(Phone().online()) {
        talk.talk()
        repeat(160) {
            pass(100)
            if (did.remove("verbinden")) talk.lost(Trouble.AWAY)
        }
        assertFalse(shown.waiting)
        assertTrue(shown.problem, "Laptop" in shown.problem)
    }

    @Test fun whoever_clicks_again_does_not_have_to_wait() = with(Phone().online()) {
        talk.talk()
        pass(2_000)
        talk.talk()
        assertEquals(listOf(Say.start(), "verbinden"), news())
    }

    @Test fun the_sound_moves_to_another_device() = with(Phone().talking()) {
        hears("""{"type":"flush","id":7}""")
        holder("pc")
        sound(false)
        assertEquals(listOf("verwerfen 7", "weghören", "schließen"), news())
        assertEquals(listOf(false, "Laptop", "listening"), listOf(shown.here, shown.holder, shown.phase))
        talk.talk() // „Hierher holen“
        assertEquals(listOf(Say.start()), news())
    }

    @Test fun ending_closes_the_microphone_at_once() = with(Phone().talking()) {
        talk.end()
        assertEquals(listOf(Say.stop(), "weghören", "schließen"), news())
        sound(false)
        holder(null)
        phase("off")
        assertTrue(news().isEmpty())
        assertFalse(shown.here)
    }

    @Test fun a_talk_elsewhere_can_be_ended_and_muted_from_here() = with(Phone().online()) {
        holder("pc")
        phase("listening")
        talk.mute(true)
        assertEquals(listOf(Say.mute(true)), news())
        assertFalse(shown.muted) // Es gilt erst, wenn der andere es bestaetigt.
        hears("""{"type":"muted","on":true}""")
        assertTrue(shown.muted)
        talk.end()
        assertEquals(listOf(Say.stop()), news())
    }

    @Test fun mute_here_and_from_anywhere() = with(Phone().talking()) {
        talk.visible(true)
        talk.mute(true)
        assertEquals(listOf("weghören", Say.mic(false)), news())
        assertTrue(shown.muted)
        hears("""{"type":"muted","on":true}""", """{"type":"mute","on":false}""")
        assertEquals(listOf(Say.mic(true), "zuhören"), news()) // Was vor `mic` ankommt, verwirft der Laptop.
        assertFalse(shown.muted)
        hears("""{"type":"mute","on":false}""")
        assertEquals(listOf(Say.mic(true)), news()) // Wer fragt, bekommt eine Antwort.
    }

    /** Das Handy steckt vielleicht in der Tasche. */
    @Test fun a_microphone_opened_from_the_laptop_says_so() = with(Phone().talking()) {
        talk.mute(true)
        news()
        hears("""{"type":"mute","on":false}""")
        assertEquals(listOf(Say.mic(true), "zuhören", "Ton: offen"), news())
        hears("""{"type":"mute","on":true}""")
        assertEquals(listOf("weghören", Say.mic(false)), news())
    }

    @Test fun without_a_microphone_it_speaks_but_does_not_listen() = with(Phone().online()) {
        talk.talk()
        sound(true)
        phase("listening")
        news()
        talk.sound("Nova darf das Mikrofon nicht benutzen.")
        assertEquals(listOf(Say.mic(on = false, fresh = true)), news())
        assertEquals(listOf(true, true, "Nova darf das Mikrofon nicht benutzen."), listOf(shown.here, shown.muted, shown.problem))
        talk.mute(false)
        assertEquals(listOf("zurückholen", Say.mic(false)), news()) // Vielleicht darf sie inzwischen.
        talk.end()
        assertEquals("", shown.problem)
    }

    // --- Die Taste am Headset

    @Test fun the_headset_key_mutes_and_unmutes_with_a_tone() = with(Phone().talking()) {
        talk.toggle()
        assertEquals(listOf("weghören", Say.mic(false), "Ton: stumm"), news())
        assertTrue(shown.muted)
        talk.toggle()
        assertEquals(listOf(Say.mic(true), "zuhören", "Ton: offen"), news())
        assertFalse(shown.muted)
    }

    @Test fun the_key_takes_the_sound_back_from_another_app() = with(Phone().talking()) {
        talk.sound("Eine andere App spielt etwas ab.", still = true)
        news()
        talk.toggle()
        assertEquals(listOf("zurückholen", Say.mic(on = false, still = true)), news()) // Ob es gelingt, zeigt sich erst.
        talk.sound()
        assertEquals(listOf(Say.mic(true), "zuhören", "Ton: offen"), news())
        talk.sound()
        assertTrue(news().isEmpty())
    }

    @Test fun once_the_tone_said_muted_it_stays_muted() = with(Phone().talking()) {
        talk.sound("Eine andere App benutzt das Mikrofon.")
        news()
        talk.toggle()
        assertEquals(listOf("zurückholen", Say.mic(false)), news())
        talk.sound("Eine andere App benutzt das Mikrofon.", claimed = true) // Sie braucht es noch.
        assertEquals(listOf("Ton: stumm"), news())
        talk.sound(fresh = true)
        assertEquals(listOf(Say.mic(on = false, fresh = true)), news())
        assertTrue(shown.muted)
    }

    /** Die Frist von vor dem Druck stand noch und weckte zehn Minuten spaeter ohne Ende. */
    @Test fun a_press_in_vain_leaves_no_deadline_behind() {
        for (gone in listOf(false, true)) with(Phone().talking()) {
            talk.sound("Eine andere App benutzt das Mikrofon.")
            talk.toggle()
            talk.sound("Eine andere App benutzt das Mikrofon.", claimed = true)
            if (gone) {
                away(20_000)
                talk.sound(fresh = true)
                away(HOUR)
            } else {
                calm(HOUR)
            }
            assertEquals(true to true, shown.here to shown.muted)
        }
    }

    @Test fun the_next_talk_owes_no_tone() = with(Phone().talking()) {
        talk.sound("Eine andere App benutzt das Mikrofon.")
        talk.toggle()
        talk.end()
        phase("off")
        sound(false)
        talk.talk()
        sound(true)
        news()
        talk.sound()
        assertEquals(listOf(MIC, "zuhören"), news())
    }

    @Test fun in_doubt_it_is_muted_and_never_open() = with(Phone().talking()) {
        talk.hush()
        assertEquals(listOf("weghören", Say.mic(false), "Ton: stumm"), news())
        talk.hush()
        assertTrue(news().isEmpty())
        assertTrue(shown.muted)
        talk.hush(pressed = true) // Gedrueckt hat jemand wohl. Dann will er auch hoeren, was daraus wurde.
        assertEquals("Ton: stumm", news().last())
    }

    /** Legt das Headset auf, steht erst Sekunden spaeter fest, dass es ein Druck war. Wer bis dahin eine Sprachnachricht antippt, will trotzdem stumm sein. */
    @Test fun a_press_means_what_it_meant_when_the_headset_hung_up() = with(Phone().talking()) {
        talk.torn(true)
        talk.sound("Eine andere App braucht gerade den Ton.", still = true)
        news()
        talk.toggle()
        talk.torn(false)
        assertEquals(listOf(Say.mic(on = false, still = true), "Ton: stumm"), news())
        talk.toggle()
        assertEquals("zurückholen", news().first()) // Der naechste Druck holt den Ton wie immer.
    }

    @Test fun a_break_that_was_no_press_changes_nothing() {
        val over = listOf<Phone.() -> Unit>(
            { talk.torn(false) },
            { talk.mute(true); talk.mute(false) },
            { talk.sound("Du telefonierst gerade.", still = true, call = true); talk.sound() }, // Danach genuegt ein Druck, auch bevor das Headset wieder da ist.
            { talk.end(); phase("off"); sound(false); talk.talk(); sound(true); talk.sound() },
        )
        for (ends in over) with(Phone().talking()) {
            talk.torn(true)
            ends()
            talk.sound("Eine andere App braucht gerade den Ton.", still = true)
            news()
            talk.toggle()
            assertEquals("zurückholen", news().first())
        }
    }

    @Test fun without_a_talk_here_the_key_does_nothing() = with(Phone().online()) {
        holder("pc")
        phase("listening")
        talk.toggle()
        talk.hush()
        assertTrue(news().isEmpty())
    }

    @Test fun the_key_counts_during_a_break_too() = with(Phone().talking()) {
        talk.lost(Trouble.AWAY)
        news()
        talk.toggle()
        assertEquals(listOf("Ton: stumm"), news())
        pass(500)
        back()
        assertEquals(listOf("verbinden", Say.mic(on = false, fresh = true)), news())
    }

    @Test fun whoever_mutes_by_hand_overrules_the_headset() = with(Phone().talking()) {
        talk.mute(true)
        assertEquals(1, decisions)
        hears("""{"type":"mute","on":false}""")
        assertEquals(2, decisions)
    }

    // --- Laden

    @Test fun a_tone_says_when_nova_listens_after_loading() = with(Phone().online()) {
        talk.talk()
        phase("loading")
        sound(true)
        talk.sound()
        news()
        pass(8_500)
        hears("""{"type":"phase","phase":"loading","detail":"Gleich geht es weiter."}""")
        pass(500)
        phase("listening")
        assertEquals(listOf("zuhören", "Ton: offen"), news().filter { it != Say.alive() })
        phase("hearing")
        phase("listening")
        assertTrue(news().isEmpty())
    }

    @Test fun after_a_short_wait_no_tone_is_needed() = with(Phone().online()) {
        talk.talk()
        phase("loading")
        sound(true)
        talk.sound()
        pass(500)
        news()
        phase("listening")
        assertEquals(listOf("zuhören"), news())
    }

    @Test fun whoever_is_mute_or_not_here_hears_no_tone() {
        with(Phone().talking()) {
            talk.mute(true)
            phase("loading")
            pass(9_000)
            news()
            phase("listening")
            assertTrue(news().isEmpty())
        }
        with(Phone().talking()) {
            phase("loading")
            pass(9_000)
            news()
            phase("off") // Das Laden ist gescheitert.
            assertFalse("Ton: offen" in news())
        }
        with(Phone().online()) {
            holder("pc")
            phase("loading")
            pass(9_000)
            phase("listening")
            assertTrue(news().isEmpty())
        }
    }

    // --- Wenn andere den Ton wollen

    @Test fun while_the_phone_rings_nova_waits() = with(Phone().talking()) {
        talk.sound("Das Handy klingelt.", still = true)
        assertEquals(listOf("weghören", Say.mic(on = false, still = true)), news())
        assertEquals(listOf(true, true, "Das Handy klingelt."), listOf(shown.here, shown.muted, shown.problem))
        talk.sound("Das Handy klingelt.", still = true)
        assertTrue(news().isEmpty())
        talk.sound()
        assertEquals(listOf(Say.mic(true), "zuhören"), news())
        assertEquals(false to "", shown.muted to shown.problem)
    }

    @Test fun another_app_borrows_the_microphone() = with(Phone().talking()) {
        talk.sound("Eine andere App benutzt das Mikrofon.")
        assertEquals(listOf("weghören", Say.mic(false)), news()) // Ausreden darf Nova.
        talk.sound(fresh = true)
        assertEquals(listOf(MIC, "zuhören"), news())
    }

    @Test fun a_new_way_for_the_sound_is_announced() = with(Phone().talking()) {
        talk.sound(fresh = true) // Das Headset ist jetzt verbunden, der Echo-Filter faengt von vorn an.
        assertEquals(listOf(MIC), news())
        talk.sound()
        assertTrue(news().isEmpty())
    }

    @Test fun whoever_was_mute_before_stays_mute() = with(Phone().talking()) {
        talk.mute(true)
        news()
        talk.sound("Das Handy klingelt.", still = true)
        assertEquals(listOf(Say.mic(on = false, still = true)), news())
        talk.sound()
        assertEquals(listOf(Say.mic(false)), news()) // Sprechen darf Nova wieder, zuhoeren nicht.
        assertTrue(shown.muted)
    }

    @Test fun unmute_takes_the_sound_back_from_another_app() = with(Phone().talking()) {
        talk.visible(true)
        talk.sound("Eine andere App spielt etwas ab.", still = true)
        news()
        hears("""{"type":"mute","on":true}""")
        assertEquals(listOf(Say.mic(on = false, still = true)), news())
        hears("""{"type":"mute","on":false}""")
        assertEquals(listOf("zurückholen", Say.mic(on = false, still = true)), news())
        talk.sound()
        assertEquals(listOf(Say.mic(true), "zuhören"), news())
    }

    @Test fun after_a_break_the_laptop_learns_that_nova_must_be_quiet() = with(Phone().talking()) {
        talk.lost(Trouble.AWAY)
        talk.sound("Das Handy klingelt.", still = true)
        news()
        back()
        assertEquals(listOf(Say.mic(on = false, fresh = true, still = true)), news())
    }

    /** Sonst ginge das Mikrofon auf, wenn laengst niemand mehr damit rechnet. */
    @Test fun whoever_was_without_the_sound_for_long_gets_it_back_mute() = with(Phone().talking()) {
        talk.sound("Eine andere App braucht gerade den Ton.", still = true)
        calm(599_000)
        news()
        talk.sound()
        assertEquals(listOf(Say.mic(true), "zuhören"), news())
        talk.sound("Eine andere App braucht gerade den Ton.", still = true)
        calm(605_000)
        assertFalse("Ton: stumm" in news()) // Den hoerte jetzt niemand.
        talk.sound(fresh = true)
        assertEquals(listOf(Say.mic(on = false, fresh = true), "Ton: stumm"), news())
    }

    /** Reisst die Verbindung unterdessen alle paar Minuten ab, begaenne die Frist sonst jedes Mal von vorn. */
    @Test fun a_break_does_not_give_another_app_more_time() = with(Phone().talking()) {
        talk.sound("Eine andere App benutzt das Mikrofon.")
        repeat(3) {
            calm(9 * 60_000)
            talk.lost(Trouble.AWAY)
            pass(500)
            back()
        }
        news()
        talk.sound(fresh = true)
        assertEquals(listOf(Say.mic(on = false, fresh = true), "Ton: stumm"), news())
    }

    /** Musik lief, waehrend der Nutzer stumm war. Bis Android den Ton hergibt, meldet das Handy noch den alten Grund, sonst wirkte erst der zweite Druck. */
    @Test fun old_news_after_the_press_do_not_count() {
        for (press in listOf<(Talk) -> Unit>({ it.toggle() }, { it.press() })) with(Phone().talking()) {
            talk.mute(true)
            calm(60_000)
            talk.sound("Eine andere App hat den Ton.", still = true)
            news()
            press(talk)
            talk.sound("Eine andere App hat den Ton.", still = true) // Die Aufnahme darf wieder.
            talk.sound("Eine andere App hat den Ton.", still = true, fresh = true) // Die Verbindung zum Headset steht wieder.
            assertTrue(news().none { "Ton:" in it })
            talk.sound(fresh = true, claimed = true)
            assertEquals(listOf(Say.mic(true, fresh = true), "zuhören", "Ton: offen"), news())
            assertFalse(shown.muted)
        }
    }

    @Test fun whoever_does_not_get_the_sound_back_stays_mute() = with(Phone().talking()) {
        talk.mute(true)
        calm(60_000)
        talk.sound("Du telefonierst in einer anderen App.", still = true)
        news()
        talk.toggle()
        talk.sound("Du telefonierst in einer anderen App.", still = true, claimed = true)
        assertEquals("Ton: stumm", news().last())
        talk.sound() // Eine Stunde spaeter
        assertTrue(shown.muted)
    }

    @Test fun whoever_takes_the_sound_back_at_the_last_moment_is_heard() = with(Phone().talking()) {
        talk.sound("Eine andere App braucht gerade den Ton.", still = true)
        calm(599_000)
        talk.toggle()
        calm(2_000) // Android braucht dafuer manchmal einen Augenblick.
        news()
        talk.sound()
        assertEquals(listOf(Say.mic(true), "zuhören", "Ton: offen"), news())
    }

    /** Wer stundenlang stumm sein will, telefoniert zwischendurch auch. */
    @Test fun a_call_leaves_the_talk_mute() = with(Phone().talking()) {
        talk.sound("Das Handy klingelt.", still = true)
        news()
        talk.sound("Du telefonierst gerade.", still = true, call = true)
        assertTrue(news().isEmpty()) // Der Laptop weiss schon, dass Nova schweigen muss.
        assertEquals(listOf(true, true, "Du telefonierst gerade."), listOf(shown.here, shown.muted, shown.problem))
        talk.sound(fresh = true)
        assertEquals(listOf(Say.mic(on = false, fresh = true), "Ton: stumm"), news())
        talk.toggle()
        assertEquals(listOf(Say.mic(true), "zuhören", "Ton: offen"), news())
    }

    /** Getippt, „Hierher holen“ oder Seitentaste: Der Ton kann noch nicht aufgehen, aber das Gespraech gilt. */
    @Test fun a_talk_may_begin_during_a_call() = with(Phone().online()) {
        talk.talk()
        sound(true)
        phase("listening")
        news()
        talk.sound("Du telefonierst gerade.", still = true, call = true)
        assertEquals(listOf(Say.mic(on = false, fresh = true, still = true)), news())
        calm(HOUR)
        assertEquals(listOf("ruhen"), news())
        assertEquals(listOf(true, true, "Du telefonierst gerade."), listOf(shown.here, shown.muted, shown.problem))
        talk.sound(fresh = true)
        assertEquals(listOf(Say.mic(on = false, fresh = true), "Ton: stumm"), news())
        talk.toggle()
        talk.sound(fresh = true)
        assertEquals(listOf("aufwachen", MIC, "zuhören", "Ton: offen"), news())
    }

    @Test fun whoever_was_mute_before_a_call_hears_nothing_new_afterwards() = with(Phone().talking()) {
        talk.mute(true)
        talk.sound("Du telefonierst gerade.", still = true, call = true)
        news()
        talk.sound(fresh = true)
        assertEquals(listOf(Say.mic(on = false, fresh = true)), news())
    }

    /** Den Ton zurueckzuholen legte sonst einen Anruf ueber das Internet auf. */
    @Test fun during_a_call_nothing_opens_the_microphone() = with(Phone().talking()) {
        talk.sound("Du telefonierst gerade.", still = true, call = true)
        news()
        talk.toggle()
        talk.press()
        talk.hush(pressed = true)
        talk.mute(false)
        hears("""{"type":"mute","on":false}""")
        assertTrue(news().isEmpty())
        talk.sound(fresh = true)
        assertTrue(shown.muted)
    }

    @Test fun a_press_before_a_call_is_forgotten() = with(Phone().talking()) {
        talk.mute(true)
        away(HOUR)
        talk.toggle()
        talk.sound("Du telefonierst gerade.", still = true, call = true)
        news()
        back()
        assertEquals(listOf(Say.mic(on = false, fresh = true, still = true)), news())
        talk.sound(fresh = true)
        assertEquals(listOf(Say.mic(on = false, fresh = true), "Ton: stumm"), news())
    }

    /** Sonst spraeche Nova auf einmal laut aus der Tasche. */
    @Test fun whoever_is_mute_and_loses_the_headset_is_left_in_peace() = with(Phone().talking()) {
        talk.mute(true)
        news()
        talk.sound(fresh = true, stranded = true)
        assertEquals(listOf("verstummen", Say.mic(on = false, fresh = true, still = true)), news())
        assertTrue(shown.problem, "Headset" in shown.problem)
        talk.mute(false)
        assertEquals(listOf(Say.mic(true), "zuhören"), news())
        assertEquals("", shown.problem)
        talk.mute(true)
        assertEquals(listOf("weghören", Say.mic(false)), news()) // Jetzt weiss er, woher sie spricht.
    }

    /** Am Laptop hat jemand „Stumm“ gedrueckt, waehrend das Handy es laengst war. Dass das Headset fehlt, ist damit nicht erledigt. */
    @Test fun being_muted_again_does_not_make_the_phone_speak_up() = with(Phone().talking()) {
        talk.mute(true)
        talk.sound(fresh = true, stranded = true)
        news()
        hears("""{"type":"mute","on":true}""")
        assertEquals(listOf(Say.mic(on = false, still = true)), news())
        assertTrue(shown.problem, "Headset" in shown.problem)
    }

    @Test fun without_the_headset_not_even_the_farewell_sounds() = with(Phone().talking()) {
        talk.mute(true)
        talk.sound(fresh = true, stranded = true)
        news()
        hears("""{"type":"quit"}""")
        assertEquals(listOf("schließen"), news())
    }

    @Test fun back_at_the_headset_nova_speaks_again() = with(Phone().talking()) {
        talk.mute(true)
        talk.sound(fresh = true, stranded = true)
        news()
        talk.sound(fresh = true)
        assertEquals(listOf(Say.mic(on = false, fresh = true)), news())
        assertEquals("", shown.problem)
    }

    @Test fun whoever_is_talking_goes_on_at_the_phone() = with(Phone().talking()) {
        talk.sound(fresh = true, stranded = true)
        assertEquals(listOf(MIC), news())
        talk.mute(true)
        assertEquals(listOf("weghören", Say.mic(false)), news())
    }

    @Test fun without_any_sound_the_talk_is_over() = with(Phone().talking()) {
        talk.hungUp("Das Handy gibt gerade keinen Ton aus.")
        assertEquals(listOf(Say.stop(), "weghören", "schließen"), news())
        phase("hearing") // Das war noch unterwegs.
        sound(false)
        holder(null)
        phase("off")
        assertTrue(news().isEmpty())
        assertEquals(false to "Das Handy gibt gerade keinen Ton aus.", shown.here to shown.problem) // Bleibt stehen, bis der Nutzer es gesehen hat.
        talk.talk()
        assertEquals("", shown.problem)
        news()
        talk.hungUp("Zu spät.")
        assertTrue(news().isEmpty())
    }

    /** Vielleicht sieht der Nutzer erst Stunden spaeter nach. Bis dahin hat sich das Handy laengst neu verbunden. */
    @Test fun why_the_talk_ended_is_still_there_hours_later() {
        for (end in listOf<Phone.() -> Unit>({ hears("""{"type":"quit"}""") }, { talk.hungUp("Das Handy gibt gerade keinen Ton aus.") }, { away(25 * HOUR) })) with(Phone().talking()) {
            talk.mute(true)
            end()
            val why = shown.problem
            assertTrue(why.isNotEmpty())
            away(HOUR)
            assertEquals(why, shown.problem)
            talk.check()
            talk.opened()
            hello()
            assertEquals(Line.ONLINE to why, shown.line to shown.problem)
            holder("pc")
            phase("listening") // Am Laptop beginnt ein neues.
            assertEquals("", shown.problem)
        }
    }

    @Test fun a_new_talk_from_the_page_forgets_the_old_trouble() = with(Phone().talking()) {
        talk.hungUp("Das Handy gibt gerade keinen Ton aus.")
        phase("off")
        sound(false)
        assertEquals("Das Handy gibt gerade keinen Ton aus.", shown.problem)
        talk.visible(true)
        holder("ich")
        sound(true)
        assertEquals(true to "", shown.here to shown.problem)
    }

    @Test fun a_talk_that_lost_its_sound_while_the_line_was_down_ends_later() = with(Phone().talking()) {
        talk.lost(Trouble.AWAY)
        talk.hungUp("Das Handy gibt gerade keinen Ton aus.")
        news()
        talk.opened()
        hello("ich", "listening")
        assertEquals(listOf(Say.stop()), news())
    }

    @Test fun the_voice_of_nova_is_a_sign_of_life() = with(Phone().talking()) {
        repeat(50) { // Eine lange Antwort kommt als Ton, Nachrichten sind selten.
            talk.sent()
            talk.voice()
            pass(100)
        }
        assertTrue(news().isEmpty())
        talk.check()
        assertEquals(listOf(Say.alive()), news())
        repeat(200) {
            talk.sent()
            talk.voice()
            pass(100)
        }
        assertTrue(news().isEmpty()) // Die Frage ist damit beantwortet.
    }

    @Test fun whoever_types_without_a_talk_is_not_heard() = with(Phone().online()) {
        talk.visible(true)
        holder("ich")
        sound(true)
        hears("""{"type":"mute","on":true}""") // Kommt an, bevor der Ton offen ist.
        phase("listening")
        assertEquals(listOf("öffnen"), news())
        talk.sound()
        assertEquals(listOf(Say.mic(on = false, fresh = true)), news())
        assertTrue(shown.muted)
    }

    @Test fun ending_before_the_sound_arrives() = with(Phone().online()) {
        talk.talk()
        talk.end()
        assertEquals(listOf(Say.start(), Say.stop()), news())
        holder("ich")
        sound(true)
        sound(false)
        holder(null)
        assertTrue(news().isEmpty())
        assertFalse(shown.waiting || shown.here)
        talk.talk()
        sound(true)
        assertEquals(listOf(Say.start(), "öffnen"), news())
    }

    @Test fun the_sound_opens_too_late() = with(Phone().online()) {
        talk.talk()
        sound(true)
        talk.end()
        news()
        talk.sound()
        assertTrue(news().isEmpty())
    }

    @Test fun duck_reaches_the_speaker() = with(Phone().talking()) {
        hears("""{"type":"duck","on":true}""", """{"type":"duck","on":false}""")
        assertEquals(listOf("leiser true", "leiser false"), news())
    }

    // --- Stumm ruht auch die Aufnahme

    /** Solange Nova aufnimmt, bekommt jede andere App nur Stille, auch eine Sprachnachricht. */
    @Test fun whoever_is_mute_lends_the_microphone_to_other_apps() = with(Phone().talking()) {
        talk.toggle()
        calm(2_900)
        assertFalse("ruhen" in news())
        calm(200)
        assertEquals(listOf("ruhen"), news())
        calm(HOUR)
        assertTrue(news().isEmpty())
        talk.toggle()
        assertEquals(listOf("aufwachen"), news())
        assertTrue(shown.muted) // Noch nimmt niemand auf.
        talk.sound(fresh = true)
        assertEquals(listOf(MIC, "zuhören", "Ton: offen"), news())
        assertFalse(shown.muted)
        calm(HOUR)
        assertFalse("ruhen" in news())
    }

    @Test fun a_second_press_while_it_wakes_up_means_mute() = with(Phone().talking()) {
        talk.toggle()
        calm(5_000)
        talk.toggle()
        news()
        talk.toggle()
        assertEquals("Ton: stumm", news().last())
        talk.sound(fresh = true)
        assertEquals(listOf(Say.mic(on = false, fresh = true)), news())
        calm(3_100)
        assertEquals(listOf("ruhen"), news())
    }

    @Test fun if_the_microphone_does_not_wake_up_the_tone_says_so() = with(Phone().talking()) {
        talk.toggle()
        calm(5_000)
        talk.toggle()
        news()
        talk.sound("Das Mikrofon lässt sich nicht öffnen.", fresh = true)
        assertEquals(listOf(Say.mic(on = false, fresh = true), "Ton: stumm"), news())
    }

    /** Dass Android nur Stille liefert, etwa bei gesperrtem Mikrofon, zeigt sich erst nach dem Oeffnen. In der Tasche gilt, was zuletzt zu hoeren war. */
    @Test fun a_second_tone_takes_back_what_the_first_said_too_early() {
        with(Phone().talking()) {
            talk.toggle()
            calm(5_000)
            talk.toggle()
            talk.sound(fresh = true)
            assertEquals("Ton: offen", news().last())
            pass(100)
            talk.sound("Das Handy gibt Nova nur Stille.")
            assertEquals(listOf("weghören", Say.mic(false), "Ton: stumm"), news())
            talk.sound()
            assertTrue(shown.muted && news().isEmpty())
        }
        with(Phone().talking()) { // Spaeter ist es eine neue Lage, und danach geht es von selbst weiter.
            talk.toggle()
            talk.toggle()
            calm(2_100)
            news()
            talk.sound("Eine andere App benutzt das Mikrofon.")
            talk.sound()
            assertEquals(listOf("weghören", Say.mic(false), Say.mic(true), "zuhören"), news())
        }
    }

    @Test fun whoever_only_types_needs_no_microphone() = with(Phone().online()) {
        talk.visible(true)
        holder("ich")
        sound(true)
        hears("""{"type":"mute","on":true}""")
        phase("listening")
        talk.sound()
        news()
        calm(3_100)
        assertEquals(listOf("ruhen"), news())
        talk.end()
        talk.talk()
        sound(true)
        talk.sound()
        assertEquals("zuhören", news().last()) // Das naechste Gespraech beginnt von vorn.
    }

    // --- Lebenszeichen und Abriss

    @Test fun it_says_alive_when_it_has_nothing_else_to_say() = with(Phone().talking()) {
        repeat(100) {
            talk.sent() // Ein Mikrofonblock alle 32 ms
            if (it % 30 == 0) hears("""{"type":"tokens"}""")
            pass(32)
        }
        assertTrue(news().isEmpty())
        talk.mute(true)
        news()
        repeat(5) {
            pass(1_000)
            hears("""{"type":"alive"}""")
        }
        assertEquals(List(5) { Say.alive() }, news() - "ruhen")
    }

    @Test fun a_quiet_room_is_not_a_dead_line() = with(Phone().talking()) {
        repeat(60_000 / 32) {
            talk.sent() // Das Mikrofon sendet, aber niemand spricht, also schweigt auch der Laptop.
            pass(32)
            if (Say.alive() in news()) hears("""{"type":"alive"}""") else assertFalse("verbinden" in did)
        }
        assertEquals(true to Line.ONLINE, shown.here to shown.line)
    }

    @Test fun a_dead_line_is_noticed_while_the_microphone_is_open() = with(Phone().talking()) {
        val begin = now
        while ("verbinden" !in did && now - begin < 60_000) {
            talk.sent()
            pass(32)
        }
        assertTrue("${now - begin}", now - begin in 10_000..13_000)
    }

    @Test fun in_standby_it_stays_silent() = with(Phone().online()) {
        pass(3_600_000)
        assertTrue(news().isEmpty())
    }

    @Test fun silence_from_the_laptop_means_a_dead_line() = with(Phone().talking()) {
        pass(9_900)
        assertFalse("verbinden" in news())
        pass(1_200)
        assertEquals(listOf("weghören", "verstummen", "verbinden"), news().filter { it != Say.alive() })
    }

    @Test fun a_change_of_network_leads_back_into_the_talk() = with(Phone().talking()) {
        talk.net(NetStep.REPLACE)
        assertEquals(listOf("weghören", "verstummen", "verbinden"), news())
        assertEquals(true to Line.CONNECTING, shown.here to shown.line)
        pass(3_000)
        back()
        assertEquals(listOf(MIC, "zuhören"), news()) // Mikrofon und Lautsprecher blieben offen.
        assertEquals(true to Line.ONLINE, shown.here to shown.line)
    }

    /** Erst faellt das WLAN weg, dann kommt das Mobilfunknetz, dann das VPN darueber. */
    @Test fun a_change_of_network_in_the_middle_of_a_sentence_leads_back() = with(Phone().talking()) {
        phase("hearing")
        talk.net(NetStep.WAIT)
        talk.net(NetStep.REPLACE)
        talk.net(NetStep.REPLACE)
        assertEquals(listOf("weghören", "verstummen", "verbinden", "verbinden"), news()) // `connect` loest die alte Verbindung jedes Mal ab.
        pass(4_000)
        assertTrue(news().isEmpty()) // Keine dritte, solange die zweite noch entsteht
        back("hearing")
        assertEquals(listOf(MIC, "zuhören"), news())
        assertEquals(listOf(Line.ONLINE, true, false), listOf(shown.line, shown.here, shown.muted))
    }

    @Test fun a_change_of_network_in_the_middle_of_an_answer_leads_back() = with(Phone().talking()) {
        phase("speaking")
        hears("""{"type":"agent_begin","turn":1,"id":7}""")
        talk.net(NetStep.REPLACE)
        assertEquals(listOf("weghören", "verstummen", "verbinden"), news()) // Der Rest der Antwort kommt nicht spaeter hinterher.
        pass(4_000)
        assertTrue(news().isEmpty())
        back("listening") // So lange war sie weg, da hat der Laptop die Antwort abgebrochen.
        assertEquals(listOf(MIC, "zuhören"), news())
        assertEquals(listOf(Line.ONLINE, true, false), listOf(shown.line, shown.here, shown.muted))
    }

    @Test fun whoever_was_mute_stays_mute_over_a_break() = with(Phone().talking()) {
        talk.mute(true)
        talk.lost(Trouble.AWAY)
        news()
        pass(500)
        back("speaking")
        assertEquals(listOf("verbinden", Say.mic(on = false, fresh = true)), news())
        assertTrue(shown.muted)
    }

    @Test fun mute_during_a_break_counts_afterwards() = with(Phone().talking()) {
        talk.lost(Trouble.AWAY)
        talk.mute(true)
        assertTrue(shown.muted)
        news()
        pass(500)
        back()
        assertEquals(listOf("verbinden", Say.mic(on = false, fresh = true)), news())
    }

    /** Nie geht das Mikrofon Stunden spaeter von selbst auf, und nie ist das Gespraech nach einem Aufzug vorbei. */
    @Test fun after_half_a_minute_an_open_microphone_goes_mute() = with(Phone().talking()) {
        away(29_900)
        assertEquals(true to false, shown.here to shown.muted)
        news()
        away(200)
        assertEquals(listOf("Ton: stumm"), news())
        assertEquals(true to true, shown.here to shown.muted)
        away(HOUR)
        assertEquals(listOf("ruhen"), news())
        back()
        assertEquals(listOf(Say.mic(on = false, fresh = true)), news())
        talk.toggle()
        talk.sound(fresh = true)
        assertEquals(listOf("aufwachen", MIC, "zuhören", "Ton: offen"), news())
    }

    @Test fun a_break_while_another_app_has_the_sound_ends_mute_too() = with(Phone().talking()) {
        talk.sound("Eine andere App braucht gerade den Ton.", still = true)
        away(HOUR)
        assertFalse("Ton: stumm" in news())
        talk.sound(fresh = true) // Sie ist fertig, der Laptop aber noch weg.
        assertEquals(listOf("Ton: stumm"), news())
        back()
        assertEquals(listOf(Say.mic(on = false, fresh = true)), news())
    }

    @Test fun whoever_is_mute_may_be_out_of_reach_for_hours() = with(Phone().talking()) {
        talk.mute(true)
        away(23 * HOUR)
        assertEquals(listOf(true, true, Line.AWAY), listOf(shown.here, shown.muted, shown.line))
        news()
        back()
        assertEquals(listOf(Say.mic(on = false, fresh = true)), news())
        talk.toggle()
        talk.sound(fresh = true)
        assertEquals(listOf("aufwachen", MIC, "zuhören", "Ton: offen"), news())
    }

    @Test fun but_not_for_ever() = with(Phone().talking()) {
        talk.mute(true)
        away(24 * HOUR + 1_000)
        assertFalse(shown.here)
        assertTrue(shown.problem, "Laptop" in shown.problem)
    }

    @Test fun whoever_mutes_in_a_dead_zone_may_stay_there() = with(Phone().talking()) {
        away(10_000)
        talk.mute(true)
        away(HOUR)
        assertTrue(shown.here)
    }

    @Test fun another_app_that_took_the_sound_does_not_shorten_the_wait() = with(Phone().talking()) {
        talk.sound("Eine andere App spielt etwas ab.", still = true)
        away(HOUR)
        assertTrue(shown.here)
    }

    @Test fun out_of_reach_the_key_only_opens_once_the_laptop_hears_it() = with(Phone().talking()) {
        talk.mute(true)
        away(HOUR)
        news()
        talk.toggle()
        assertEquals(listOf("aufwachen", "verbinden"), news()) // Sofort, aber noch ohne Ton: Es hoert ja niemand zu.
        assertEquals(true to true, shown.waiting to shown.muted)
        talk.sound(fresh = true)
        pass(1_000)
        back()
        assertEquals(listOf(MIC, "zuhören", "Ton: offen"), news())
        assertEquals(false to false, shown.waiting to shown.muted)
    }

    @Test fun if_the_laptop_stays_away_the_tone_says_so() = with(Phone().talking()) {
        talk.mute(true)
        away(HOUR)
        talk.toggle()
        talk.sound(fresh = true)
        news()
        away(1_400)
        assertEquals(emptyList<String>(), news())
        away(200)
        assertEquals(listOf("Ton: suche"), news()) // Sonst drueckt man noch einmal und nimmt den Wunsch damit zurueck.
        away(13_000)
        assertEquals(emptyList<String>(), news())
        away(1_000)
        assertEquals(listOf("Ton: stumm"), news())
        assertEquals(listOf(true, true, false), listOf(shown.here, shown.muted, shown.waiting))
        assertEquals("", shown.problem) // Das Gespraech wartet weiter. Dass der Laptop fehlt, sagt schon der Zustand.
        away(HOUR)
        back()
        assertEquals(Say.mic(on = false, fresh = true), news().last()) // Stunden spaeter ginge das Mikrofon sonst von selbst auf.
        assertEquals("", shown.problem)
    }

    @Test fun a_second_press_takes_the_wish_back() = with(Phone().talking()) {
        for (again in listOf({ talk.toggle() }, { talk.hush() })) {
            talk.mute(true)
            away(HOUR)
            talk.toggle()
            talk.sound(fresh = true)
            news()
            again()
            assertEquals(listOf("Ton: stumm"), news())
            assertEquals(true to false, shown.muted to shown.waiting)
            away(5_000)
            assertFalse("Ton: suche" in news())
            back()
            assertEquals(Say.mic(on = false, fresh = true), news().last())
        }
    }

    @Test fun out_of_reach_a_finger_gets_the_tone_too() = with(Phone().talking()) { // Bis es so weit ist, steckt das Handy vielleicht wieder in der Tasche.
        talk.mute(true)
        away(HOUR)
        news()
        talk.mute(false)
        talk.sound(fresh = true)
        assertEquals(listOf("aufwachen", "verbinden"), news())
        away(16_000)
        assertEquals(listOf("Ton: suche", "Ton: stumm"), news())
        talk.mute(false)
        news()
        back()
        assertEquals(listOf(MIC, "zuhören", "Ton: offen"), news())
        talk.mute(true)
        talk.mute(false)
        assertFalse(news().any { "Ton" in it })
    }

    @Test fun if_the_talk_is_over_meanwhile_the_key_begins_a_new_one() = with(Phone().talking()) {
        talk.mute(true)
        away(HOUR)
        talk.toggle()
        talk.sound(fresh = true)
        news()
        talk.opened()
        hello() // Nova wurde unterdessen neu gestartet.
        assertEquals(listOf("schließen", Say.start()), news())
        phase("loading")
        holder("ich")
        sound(true)
        talk.sound()
        assertEquals(listOf("öffnen", MIC), news())
        phase("listening")
        assertEquals(listOf("zuhören", "Ton: offen"), news()) // Erst jetzt, vorher hoerte niemand zu.
    }

    @Test fun the_key_takes_the_sound_back_in_a_dead_zone_too() = with(Phone().talking()) {
        talk.sound("Eine andere App spielt etwas ab.", still = true)
        away(HOUR)
        news()
        talk.toggle()
        assertEquals(listOf("aufwachen", "zurückholen", "verbinden"), news())
        talk.sound(fresh = true)
        assertEquals(emptyList<String>(), news())
        back()
        assertEquals(listOf(MIC, "zuhören", "Ton: offen"), news())
    }

    /** Eine tote Leitung merkt die App erst nach zehn Sekunden. Bis dahin verspraeche der Ton „offen“ etwas Falsches. */
    @Test fun a_press_on_a_dead_line_waits_for_the_laptop() = with(Phone().talking()) {
        talk.mute(true)
        calm(2_000)
        news()
        pass(4_000) // Ab hier kommt nichts mehr.
        assertEquals(Line.ONLINE, shown.line)
        news()
        talk.toggle()
        assertEquals(listOf("verstummen", "aufwachen", "verbinden"), news())
        talk.sound(fresh = true)
        assertEquals(emptyList<String>(), news())
        back()
        assertEquals(listOf(MIC, "zuhören", "Ton: offen"), news())
    }

    @Test fun without_a_network_no_press_says_open() = with(Phone().talking()) {
        talk.mute(true)
        talk.net(NetStep.WAIT) // Die alte Verbindung steht scheinbar noch.
        news()
        talk.toggle()
        assertEquals(listOf("verstummen", "verbinden"), news())
        assertTrue(shown.waiting)
    }

    @Test fun a_press_does_not_wait_for_a_hanging_attempt() = with(Phone().talking()) {
        talk.mute(true)
        talk.lost(Trouble.AWAY)
        pass(600)
        assertTrue("verbinden" in news())
        talk.toggle()
        assertEquals(listOf("verbinden"), news())
    }

    @Test fun during_loading_the_key_answers_once_nova_listens() = with(Phone().talking()) {
        talk.mute(true)
        phase("loading")
        news()
        talk.toggle()
        assertEquals(listOf(Say.mic(true)), news())
        pass(300)
        phase("listening")
        assertEquals(listOf("zuhören", "Ton: offen"), news())
    }

    @Test fun in_a_foreign_network_a_mute_talk_waits_on() = with(Phone().talking()) {
        talk.mute(true)
        talk.lost(Trouble.STRANGER) // Dort gehoert die Adresse des Laptops einem anderen Rechner.
        pass(HOUR)
        assertEquals(true to Line.STRANGER, shown.here to shown.line)
        talk.net(NetStep.REPLACE)
        news()
        back()
        assertEquals(listOf(Say.mic(on = false, fresh = true)), news())
    }

    @Test fun in_a_foreign_network_an_open_microphone_goes_mute_too() = with(Phone().talking()) {
        talk.lost(Trouble.STRANGER)
        news()
        pass(31_000)
        assertEquals(listOf("Ton: stumm"), news())
        assertTrue(shown.here)
    }

    @Test fun ending_while_the_line_is_down_ends_it_later() = with(Phone().talking()) {
        talk.lost(Trouble.AWAY)
        news()
        talk.end()
        assertEquals(listOf("schließen"), news())
        pass(500)
        back()
        assertEquals(listOf("verbinden", Say.stop()), news())
        assertFalse(shown.here)
    }

    @Test fun meanwhile_somebody_else_has_the_sound() = with(Phone().talking()) {
        talk.lost(Trouble.AWAY)
        pass(500)
        news()
        talk.opened()
        hello("pc", "listening")
        assertEquals(listOf("schließen"), news())
        assertEquals("Laptop" to false, shown.holder to shown.here)
    }

    @Test fun without_pairing_the_talk_is_over() = with(Phone().talking()) {
        talk.lost(Trouble.UNPAIRED)
        assertEquals(listOf("weghören", "verstummen", "schließen"), news())
        assertFalse(shown.here)
    }

    /** Wer das nicht erfaehrt, drueckt spaeter ins Leere, und es beginnt Musik. */
    @Test fun when_the_program_ends_a_tone_says_so() = with(Phone().talking()) {
        hears("""{"type":"quit"}""")
        assertEquals(listOf("Ton: Ende", "weghören", "schließen"), news())
        talk.lost(Trouble.AWAY)
        assertEquals(false to Line.AWAY, shown.here to shown.line)
        assertTrue(shown.problem, "Laptop" in shown.problem)
    }

    @Test fun a_talk_that_ended_meanwhile_says_so_too() = with(Phone().talking()) {
        talk.mute(true)
        away(HOUR)
        news()
        talk.opened()
        hello()
        assertEquals(listOf("Ton: Ende", "schließen"), news())
        assertFalse(shown.here)
        assertTrue(shown.problem.isNotEmpty())
        talk.talk()
        assertEquals("", shown.problem)
    }

    @Test fun ten_breaks_in_a_row_leave_no_trace() = with(Phone().talking()) {
        repeat(10) {
            talk.lost(Trouble.AWAY)
            pass(500)
            assertEquals(1, news().count { it == "verbinden" })
            back()
            assertEquals(listOf(MIC, "zuhören"), news())
        }
        pass(500)
        assertFalse("verbinden" in news())
    }

    // --- Alles durcheinander

    /** Zufaellige Ablaeufe, aber jedes Mal dieselben. Dass sich der Wecker nie im Kreis dreht, prueft `pass`. */
    @Test fun whatever_happens_it_stays_sane() = repeat(2_000) { seed ->
        val story = mutableListOf<String>()
        try {
            live(Random(seed), story)
        } catch (error: Throwable) {
            throw AssertionError("Ablauf $seed: $story", error)
        }
    }

    /** Zuhoeren darf Nova nur, wenn es auch dasteht, und nie von selbst damit anfangen, wenn der letzte Wunsch laenger als zehn Minuten her ist. */
    private fun live(random: Random, story: MutableList<String>) = with(Phone().talking()) {
        var open = true
        var wanted = now // Da hat zuletzt jemand gedrueckt, oder Nova hoerte noch zu.
        repeat(40) {
            val (name, wish, happen) = events(random).random(random)
            story += name
            if (wish) wanted = now
            happen()
            val opened = news().lastOrNull { it == "zuhören" || it == "weghören" }?.let { it == "zuhören" } ?: open
            if (opened) assertEquals(listOf(true, false, Line.ONLINE), listOf(shown.here, shown.muted, shown.line))
            if (opened && !open) assertTrue("Der letzte Wunsch ist ${(now - wanted) / 1_000} s her.", now - wanted < 620_000)
            open = opened
            if (open) wanted = now
        }
        pass(25 * HOUR)
        assertFalse(shown.here)
    }

    /** Was einem Gespraech am Handy zustossen kann. Das Zweite sagt, ob das Mikrofon davon aufgehen darf. */
    private fun Phone.events(random: Random): List<Triple<String, Boolean, () -> Unit>> {
        val on = random.nextBoolean()
        val phase = listOf("listening", "hearing", "thinking", "speaking", "off").random(random)
        val online = shown.line == Line.ONLINE
        fun laptop(name: String, wish: Boolean = false, says: () -> Unit) = Triple(name, wish && online) { if (online) says() }
        fun rival(trouble: String, still: Boolean = false, call: Boolean = false) = Triple("Anderer Ton: „$trouble“", false) {
            talk.sound(trouble, still, fresh = random.nextBoolean(), call = call, stranded = random.nextInt(8) == 0, claimed = on)
        }
        return listOf(
            Triple("Taste am Headset", true) { talk.toggle() },
            Triple("Seitentaste", true) { talk.press() },
            Triple("Gespräch starten", true) { talk.talk() },
            Triple("Stumm aufheben", true) { talk.mute(false) },
            Triple("Stumm", false) { talk.mute(true) },
            Triple("Vielleicht gedrückt: $on", false) { talk.hush(on) },
            Triple("Weg zum Headset weg: $on", false) { talk.torn(on) },
            Triple("Beenden", false) { talk.end() },
            Triple("App zu sehen: $on", false) { talk.visible(on) },
            Triple("Nachsehen", false) { talk.check() },
            Triple("Netz", false) { talk.net(NetStep.entries.random(random)) },
            Triple("Neue Verbindung, $phase", !shown.here) { talk.net(NetStep.REPLACE); back(phase) }, // Fehlte es hier, hat es jemand auf der Seite begonnen.
            Triple("Neue Verbindung, $phase", !shown.here) { talk.net(NetStep.REPLACE); back(phase) }, // Zweimal, sonst fehlte der Laptop meistens.
            Triple("Neue Verbindung, Gespräch am Laptop: $on", false) { talk.net(NetStep.REPLACE); talk.opened(); hello(if (on) "pc" else null) },
            laptop("Getrennt") { talk.lost(Trouble.entries.random(random)) },
            laptop("Ton hier: $on", wish = true) { sound(on) },
            laptop(phase) { phase(phase) },
            laptop("Vom Laptop stumm: $on", wish = !on) { hears("""{"type":"mute","on":$on}""") },
            rival(""), rival(""), rival("Aufnahme"), rival("Musik", still = true), rival("Telefonat", still = true, call = true),
            Triple("Sekunden", false) { calm(random.nextLong(1, 5_000)) },
            Triple("Minuten", false) { calm(random.nextLong(1, 90_000)) },
            Triple("Funkloch", false) { away(random.nextLong(1, 60_000)) },
            Triple("Tote Leitung", false) { pass(random.nextLong(1, 15 * 60_000)) },
        )
    }
}
