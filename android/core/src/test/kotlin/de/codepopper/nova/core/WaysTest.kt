package de.codepopper.nova.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class WaysTest {
    private val earpiece = Way(1, Kind.EARPIECE, "SM-F966B")
    private val speaker = Way(2, Kind.SPEAKER, "SM-F966B")
    private val cable = Way(3, Kind.CABLE, "Kopfhörer")
    private val buds = Way(4, Kind.BLUETOOTH, "Buds")
    private val watch = Way(5, Kind.BLUETOOTH, "Galaxy Watch7")
    private val usb = Way(6, Kind.USB, "USB-C")
    private val modern = Way(7, Kind.BLE, "Buds LE")

    @Test fun wireless_before_cable_before_the_phone_itself() {
        assertEquals(modern, best(listOf(earpiece, speaker, cable, buds, usb, modern)))
        assertEquals(buds, best(listOf(earpiece, speaker, cable, buds, usb)))
        assertEquals(usb, best(listOf(earpiece, speaker, cable, usb)))
        assertEquals(cable, best(listOf(earpiece, speaker, cable)))
        assertEquals(speaker, best(listOf(earpiece, speaker)))
        assertEquals(earpiece, best(listOf(earpiece))) // Nur, wenn es nichts anderes gibt: Sonst hoerte man Nova bloss am Ohr.
        assertNull(best(emptyList()))
    }

    @Test fun a_watch_is_no_headset() {
        assertEquals(speaker, best(listOf(earpiece, speaker, watch)))
        assertEquals(buds, best(listOf(watch, speaker, buds)))
    }

    @Test fun the_user_may_choose_and_a_broken_way_is_left_out() {
        val all = listOf(earpiece, speaker, buds)
        assertEquals(speaker, best(all, pick = Kind.SPEAKER))
        assertEquals(buds, best(all, pick = Kind.CABLE)) // Nicht angesteckt: Es gilt die Rangfolge.
        assertEquals(speaker, best(all, broken = setOf(4)))
        assertEquals(speaker, best(all, pick = Kind.BLUETOOTH, broken = setOf(4)))
    }
}
