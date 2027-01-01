package de.codepopper.nova.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RivalsTest {
    @Test fun alone_nothing_changes() = assertEquals(Yield(), yieldTo(Rivals()))

    @Test fun the_navigation_only_makes_nova_quieter() = assertEquals(Yield(lowered = true), yieldTo(Rivals(focus = Focus.LOWERED)))

    @Test fun while_it_rings_nova_waits() = with(yieldTo(Rivals(ringing = true))) { assertEquals(listOf(true, true, false), listOf(still, aside, call)) }

    /** Wer stundenlang stumm sein will, telefoniert zwischendurch auch. */
    @Test fun a_call_gets_everything_but_does_not_end_the_talk() {
        val calls = listOf(
            Rivals(call = true), Rivals(Focus.PAUSED, ringing = true, call = true),
            Rivals().now(Focus.PAUSED, Recording.CALL), Rivals().now(Focus.LOST, Recording.CALL), // Anrufe ueber das Internet
        )
        for (rivals in calls) with(yieldTo(rivals)) { assertEquals("$rivals", listOf(true, true, true), listOf(still, aside, call)) }
        with(yieldTo(Rivals(recording = Recording.CALL))) { assertEquals(false to true, call to aside) } // Ohne Tonfokus ist es kein Anruf, dann genuegt es, das Mikrofon herzugeben.
    }

    /** Manche App nimmt nicht mehr auf, sobald man sich im Anruf stumm schaltet. Legt danach das Headset auf, darf Nova nicht zuhoeren. */
    @Test fun a_call_goes_on_while_the_user_is_muted_in_it() {
        for (call in listOf(Rivals().now(recording = Recording.CALL).now(Focus.PAUSED), Rivals().now(Focus.PAUSED).now(recording = Recording.CALL))) {
            val muted = call.now(recording = Recording.NONE)
            assertEquals(listOf(true, true, true), listOf(yieldTo(call), yieldTo(muted), yieldTo(muted.now(recording = Recording.CALL))).map { it.call })
            assertEquals(Yield(), yieldTo(muted.now(Focus.OURS)))
        }
    }

    /** Dann kommt der Ton nicht von selbst zurueck. Zaehlte der Anruf weiter, liesse sich Stumm nie wieder aufheben. */
    @Test fun a_call_that_keeps_the_sound_ends_with_its_recording() =
        assertFalse(yieldTo(Rivals().now(Focus.LOST, Recording.CALL).now(recording = Recording.NONE)).call)

    /** Wer waehrend eines Telefonats tippt oder die Seitentaste drueckt, beginnt trotzdem ein Gespraech. Nur der Ton wartet, wie bei einem Anruf mittendrin. */
    @Test fun whoever_had_the_sound_first_counts_as_a_call() {
        with(yieldTo(Rivals(taken = true))) {
            assertEquals(listOf(true, true, true), listOf(still, aside, call))
            assertTrue("Vielleicht" in trouble) // Auch eine andere App kann den Ton festhalten.
        }
        with(yieldTo(Rivals(ringing = true, taken = true))) { assertEquals(listOf(true, true, false), listOf(still, aside, call)) }
    }

    @Test fun another_app_that_records_gets_the_microphone() {
        with(yieldTo(Rivals(recording = Recording.OTHER))) {
            assertEquals(listOf(false, true, false), listOf(still, aside, call))
            assertTrue(trouble.isNotEmpty())
        }
    }

    /** Eine Kamera nimmt sich erst das Mikrofon und dann den Ton, ein Diktat umgekehrt. Beides darf nicht stumm bleiben, auch wenn das Fold7 die Aufnahme verschweigt. */
    @Test fun whoever_takes_the_sound_gets_the_microphone_too() {
        for (focus in listOf(Focus.PAUSED, Focus.LOST)) for (recording in listOf(Recording.NONE, Recording.OTHER)) {
            with(yieldTo(Rivals(focus, recording = recording))) { assertEquals("$focus $recording", listOf(true, true, false), listOf(still, aside, call)) }
        }
    }

    @Test fun music_stops_nova_until_the_user_wants_her_back() {
        val short = yieldTo(Rivals(focus = Focus.PAUSED))
        val long = yieldTo(Rivals(focus = Focus.LOST))
        assertEquals(listOf(true, true), listOf(short.still, long.still))
        assertTrue("Stumm" in long.trouble) // Von selbst gibt Android den Ton dann nicht zurueck.
        assertTrue(short.trouble.isNotEmpty() && short.trouble != long.trouble)
    }
}
