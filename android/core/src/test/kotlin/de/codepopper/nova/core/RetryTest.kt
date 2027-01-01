package de.codepopper.nova.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class RetryTest {
    @Test fun it_waits_longer_each_time_but_never_too_long() {
        val retry = Retry()
        assertEquals(listOf(500L, 850L, 1445L, 2457L, 4176L), List(5) { retry.next(0) })
        assertEquals(30_000L, List(20) { retry.next(0)!! }.last())
    }

    @Test fun success_starts_all_over() {
        val retry = Retry()
        repeat(6) { retry.next(0) }
        retry.reset()
        assertEquals(500L, retry.next(0))
    }

    @Test fun after_ten_minutes_it_stops_trying() {
        val retry = Retry()
        var now = 1_000L
        var tries = 0
        while (true) {
            now += retry.next(now) ?: break
            tries++
        }
        assertTrue("$now", now in 600_000L..632_000L)
        assertTrue("$tries", tries in 20..40)
        assertNull(retry.next(now + 1))
        retry.reset()
        assertEquals(500L, retry.next(now + 2))
    }
}
