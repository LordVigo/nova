package de.codepopper.nova.core

import org.junit.Assert.assertEquals
import org.junit.Test

class NetJudgeTest {
    private val wifi = NetKey(1, vpn = false, carriers = setOf(1))
    private val mobile = NetKey(2, vpn = false, carriers = setOf(0))
    private val tunnel = NetKey(3, vpn = true, carriers = setOf(0))

    @Test fun the_first_report_is_only_the_state() = with(NetJudge()) {
        assertEquals(NetStep.CHECK, seen(wifi))
        assertEquals(NetStep.NONE, seen(wifi))
    }

    @Test fun every_real_change_replaces_the_line() = with(NetJudge()) {
        seen(wifi)
        assertEquals(NetStep.REPLACE, seen(mobile))
        assertEquals(NetStep.REPLACE, seen(tunnel)) // VPN an
        assertEquals(NetStep.REPLACE, seen(tunnel.copy(carriers = setOf(1)))) // Unter dem VPN jetzt WLAN
        assertEquals(NetStep.NONE, seen(tunnel.copy(carriers = setOf(1))))
    }

    @Test fun without_a_network_it_waits_and_then_connects_anew() = with(NetJudge()) {
        seen(wifi)
        assertEquals(NetStep.WAIT, lost())
        assertEquals(NetStep.REPLACE, seen(wifi))
    }

    @Test fun a_block_and_its_end() = with(NetJudge()) {
        seen(wifi)
        assertEquals(NetStep.NONE, blocked(false))
        assertEquals(NetStep.WAIT, blocked(true))
        assertEquals(NetStep.NONE, blocked(true))
        assertEquals(NetStep.CHECK, blocked(false))
    }
}
