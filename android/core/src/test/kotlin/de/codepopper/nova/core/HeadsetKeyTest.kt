package de.codepopper.nova.core

import de.codepopper.nova.core.HeadsetKey.Act
import de.codepopper.nova.core.HeadsetKey.Key
import kotlin.random.Random
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private val WAIT = Act.Hold(deaf = false)
private val HUSH = Act.Hold(deaf = true)
private val AWAY = Act.Leave(refused = false)
private val REFUSED = Act.Leave(refused = true)
private val DOUBT = Act.Mute(pressed = false)

class HeadsetKeyTest {
    /** Im Gespraech, das Headset ist seit 0,5 s verbunden. */
    private fun talk(kind: Kind = Kind.BLUETOOTH) = HeadsetKey().apply {
        route(0, kind)
        link(500, true)
    }

    /** Dann reisst die Gespraechsverbindung bei 10 s ab, das Headset ist noch da. */
    private fun dropped(kind: Kind = Kind.BLUETOOTH) = talk(kind).apply { link(10_000, false).are(HUSH) }

    private fun List<Act>.are(vararg acts: Act) = assertEquals(acts.toList(), this)

    // --- Medientaste

    @Test fun every_media_key_toggles() = Key.entries.forEach { talk().key(10_000, it).are(Act.Toggle) }

    @Test fun two_messages_within_400_ms_are_one_press() = with(talk()) {
        key(10_000, Key.PAUSE).are(Act.Toggle)
        key(10_399, Key.PLAY_PAUSE).are()
        key(10_800, Key.PAUSE).are(Act.Toggle)
    }

    @Test fun letting_go_counts_only_if_nobody_reported_the_press() = with(talk()) {
        key(10_000, Key.PAUSE, down = false).are(Act.Toggle)
        key(20_000, Key.PAUSE).are(Act.Toggle)
        key(21_500, Key.PAUSE, down = false).are()
    }

    /** Dieselbe Taste kann jede App schicken, etwa ein Einschlaf-Timer, der alles anhaelt. Das Mikrofon darf davon nie aufgehen. */
    @Test fun another_app_may_only_mute() {
        with(talk()) {
            for (sent in Key.entries) key(10_000, sent, trusted = false).are(DOUBT)
            key(10_050, Key.PAUSE, down = false, trusted = false).are()
            key(10_100, Key.PAUSE).are(Act.Toggle) // Das Headset zaehlt sofort wieder.
            key(10_300, Key.PLAY, trusted = false).are() // Vielleicht nur die Antwort auf denselben Druck
            key(10_600, Key.PAUSE, down = false).are()
        }
        with(dropped()) { // Hat am Headset gerade jemand „aufgelegt“, gilt nur das.
            key(10_200, Key.PAUSE, trusted = false).are()
            link(10_700, true).are()
            tick(11_000).are(Act.Toggle, Act.Resume)
        }
    }

    // --- Auflegen am Headset: Die Verbindung reisst ab, das Headset bleibt.

    @Test fun hanging_up_reconnects_and_then_toggles() = with(dropped()) {
        tick(10_999).are()
        tick(11_000).are(Act.Open(1))
        link(12_200, true).are(Act.Toggle, Act.Resume)
        assertNull(next())
    }

    @Test fun often_android_reconnects_by_itself() = with(dropped()) {
        link(10_700, true).are()
        tick(11_000).are(Act.Toggle, Act.Resume)
    }

    @Test fun switched_off_or_in_its_case_is_no_press() = with(dropped()) {
        gone(10_300).are(AWAY)
        tick(11_000).are()
    }

    @Test fun switched_off_slowly_is_no_press() = with(dropped()) {
        tick(11_000).are(Act.Open(1))
        gone(13_000).are(AWAY)
    }

    @Test fun gone_before_the_drop_is_no_press() = with(talk()) {
        gone(10_000).are(AWAY)
        link(10_050, false).are()
    }

    @Test fun a_twitch_while_switching_off_is_no_press() = with(dropped()) {
        link(10_600, true).are()
        link(10_800, false).are(HUSH)
        tick(11_000).are()
        gone(11_100).are(AWAY)
    }

    @Test fun gone_right_after_a_press_ends_muted() = with(dropped()) { // Dann war es wohl doch das Ausschalten.
        link(10_600, true)
        tick(11_000).are(Act.Toggle, Act.Resume)
        gone(13_000).are(DOUBT, AWAY)
    }

    /** Wer das Headset nur ablegt, „legt“ dabei vielleicht auch „auf“. Kommt es eine Minute spaeter in die Huelle, soll das Handy nicht weiter zuhoeren. */
    @Test fun a_guessed_press_is_doubted_longer() {
        with(dropped()) {
            tick(11_000)
            link(12_000, true).are(Act.Toggle, Act.Resume)
            gone(70_000).are(DOUBT, AWAY)
        }
        with(talk()) {
            key(10_000, Key.PAUSE).are(Act.Toggle) // Das war sicher ein Druck.
            gone(16_000).are(AWAY)
        }
    }

    @Test fun a_pulled_cable_is_no_press() = with(talk(Kind.CABLE)) {
        key(8_000, Key.HOOK).are(Act.Toggle)
        gone(10_000).are(AWAY) // Beim Kabel ist auch kurz nach einem Druck nichts zweifelhaft.
    }

    @Test fun only_classic_bluetooth_hangs_up() = with(dropped(Kind.BLE)) {
        tick(11_000).are(Act.Open(1))
        link(11_300, true).are(Act.Resume)
    }

    @Test fun a_key_and_a_drop_together_are_one_press() {
        with(talk()) {
            key(10_000, Key.PAUSE).are(Act.Toggle)
            link(10_300, false).are(HUSH)
            tick(11_300).are(Act.Open(1))
            link(12_000, true).are(Act.Resume)
        }
        with(dropped()) {
            key(10_200, Key.PAUSE).are()
            tick(11_000)
            link(11_500, true).are(Act.Toggle, Act.Resume)
        }
    }

    @Test fun some_headsets_send_play_after_every_drop() {
        with(dropped()) {
            tick(11_000)
            link(11_400, true).are(Act.Toggle, Act.Resume)
            key(11_900, Key.PLAY).are()
            key(12_500, Key.PLAY).are(Act.Toggle)
        }
        with(talk()) {
            route(10_000, Kind.SPEAKER) // Auch dann, wenn Nova die Verbindung selbst schliesst.
            key(10_500, Key.PLAY).are()
            key(12_500, Key.PLAY).are(Act.Toggle)
        }
    }

    // --- Was sonst noch die Verbindung trennt

    @Test fun choosing_another_way_is_no_press() = with(talk()) {
        route(10_000, Kind.SPEAKER).are(WAIT)
        link(10_300, true).are(Act.Resume)
        assertNull(next())
    }

    @Test fun the_end_of_the_talk_is_no_press() {
        with(dropped()) {
            stop()
            tick(11_000).are()
            link(11_100, true).are()
            assertNull(next())
        }
        with(talk()) {
            stop()
            link(10_000, false).are()
        }
    }

    @Test fun the_next_talk_starts_from_nothing() = with(talk()) {
        key(10_000, Key.PAUSE).are(Act.Toggle)
        ring(10_050, true)
        stop()
        route(10_100, Kind.BLUETOOTH).are(WAIT)
        assertEquals(14_100L, next())
        key(10_200, Key.PAUSE).are(Act.Toggle)
    }

    @Test fun a_ringing_phone_is_no_press() = with(dropped()) {
        ring(10_200, true)
        assertNull(next()) // Solange es klingelt, laesst Bluetooth keine Verbindung zu.
        tick(30_000).are()
        ring(31_000, false)
        tick(31_900).are()
        tick(32_000).are(Act.Open(1))
        link(33_000, true).are(Act.Resume)
    }

    @Test fun ringing_first_and_then_the_drop_is_no_press_either() = with(talk()) {
        ring(9_900, true)
        link(10_000, false).are(HUSH)
        ring(12_000, false)
        link(12_300, true).are()
        tick(13_000).are(Act.Resume)
    }

    /** Der Klingelton laeuft ueber dieselbe Verbindung. Sie schliesst sich manchmal erst einen Moment spaeter. */
    @Test fun the_end_of_ringing_is_no_press() = with(talk()) {
        ring(10_000, true)
        ring(20_000, false)
        link(24_000, false).are(HUSH)
        tick(25_000).are(Act.Open(1))
        link(26_000, true).are(Act.Resume)
        link(40_000, false).are(HUSH)
        tick(41_000)
        link(42_000, true).are(Act.Toggle, Act.Resume) // Danach zaehlt es wieder.
    }

    @Test fun somebody_else_decided_meanwhile() = with(dropped()) {
        forget()
        tick(11_000).are(Act.Open(1))
        link(12_000, true).are(Act.Resume)
    }

    // --- Verbinden

    @Test fun it_stops_after_three_vain_attempts() = with(HeadsetKey()) {
        route(0, Kind.BLUETOOTH).are(WAIT)
        tick(4_000).are(Act.Open(2))
        tick(8_000).are(Act.Open(3))
        tick(11_999).are()
        tick(12_000).are(REFUSED)
        assertNull(next())
    }

    @Test fun a_late_return_ends_muted() = with(dropped()) { // Vielleicht hat es lautlos geklingelt.
        tick(11_000).are(Act.Open(1))
        tick(15_000).are(Act.Open(2))
        link(16_000, true).are(Act.Mute(pressed = true), Act.Resume)
    }

    @Test fun never_coming_back_ends_muted() = with(dropped()) {
        tick(11_000)
        tick(15_000)
        tick(19_000).are(Act.Open(3))
        tick(23_000).are(DOUBT, REFUSED)
    }

    @Test fun a_refusing_headset_does_not_toggle_in_circles() = with(dropped()) { // abgesetzt, oder die Huelle steht offen
        tick(11_000)
        link(11_500, true).are(Act.Toggle, Act.Resume)
        link(11_700, false).are(HUSH)
        tick(12_700).are(Act.Open(2))
        link(13_000, true).are(Act.Resume)
        link(13_100, false).are(HUSH)
        tick(14_100).are(Act.Open(3))
        link(14_400, true).are(Act.Resume)
        link(14_500, false).are(DOUBT, REFUSED)
    }

    @Test fun a_headset_that_only_twitches_is_given_up() = with(dropped()) {
        link(10_200, true).are()
        link(10_400, false).are(HUSH)
        link(10_600, true).are()
        link(10_800, false).are(HUSH)
        link(11_000, true).are()
        link(11_200, false).are(DOUBT, REFUSED)
    }

    @Test fun what_android_never_confirms_is_left_in_peace() = with(HeadsetKey()) {
        route(0, Kind.USB).are(WAIT)
        link(500, false).are()
        tick(1_000).are(Act.Resume)
        link(2_000, false).are()
        assertNull(next())
        link(3_000, true).are()
        link(4_000, false).are(HUSH) // Erst jetzt war es wirklich da und ist wieder weg.
    }

    @Test fun the_phone_itself_never_refuses() = with(talk(Kind.SPEAKER)) {
        repeat(5) { round ->
            val now = 2_000L + round * 100
            link(now, false).are(HUSH) // Etwas anderes hat den Ton geholt.
            tick(now).are(Act.Open(1))
            link(now + 50, true).are(Act.Resume)
        }
    }

    /** Was auch immer ein Headset anstellt: Nie oeffnet Nova das Mikrofon im Zweifel, nie dreht sie sich im Kreis, nie bleibt der Ton haengen. */
    @Test fun whatever_happens_it_stays_sane() = repeat(20_000) { seed ->
        val random = Random(seed)
        val key = HeadsetKey()
        var now = 0L
        var lastToggle = -10_000L
        var held = false
        var attempts = 0
        var routed = true
        fun check(acts: List<Act>) = acts.forEach { act ->
            when (act) {
                Act.Toggle -> {
                    assertTrue("$seed: zweimal binnen 400 ms", now - lastToggle >= 400)
                    lastToggle = now
                }
                is Act.Hold -> held = true
                Act.Resume -> {
                    held = false
                    attempts = 0
                }
                is Act.Open -> assertTrue("$seed: Versuch ${act.attempt} nach $attempts", ++attempts <= 3 && act.attempt <= 3)
                is Act.Leave -> {
                    held = false
                    routed = false
                }
                is Act.Mute -> {}
            }
        }
        var kind = Kind.entries.random(random)
        check(key.route(now, kind))
        repeat(40) {
            now += random.nextLong(1, 1_500)
            when (random.nextInt(10)) {
                in 0..3 -> check(key.link(now, random.nextBoolean()))
                4 -> check(key.key(now, Key.entries.random(random), random.nextBoolean()))
                5 -> check(key.gone(now))
                6 -> key.forget()
                else -> {}
            }
            check(key.tick(now))
            if (!routed) {
                kind = Kind.entries.random(random)
                routed = true
                attempts = 0
                check(key.route(now, kind))
            }
        }
        // Laesst man es in Ruhe, geht es entweder weiter, oder ein anderer Weg ist dran.
        repeat(20) {
            val due = key.next() ?: return@repeat
            now = maxOf(now, due)
            if (routed) check(key.tick(now))
        }
        assertTrue("$seed: Der Ton haengt fest.", !held)
    }
}
