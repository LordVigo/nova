package de.codepopper.nova.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class PairLinkTest {
    private val pin = "k1_xX-" + "a".repeat(37)
    private val good = "https://192.168.178.30:8443/#v=2&c=012345&k=$pin&n=Nova%20Laptop"

    @Test fun it_reads_what_the_pc_shows() {
        assertEquals(PairLink("192.168.178.30", 8443, "012345", pin, "Nova Laptop"), PairLink.read(good))
        assertEquals("https://192.168.178.30:8443", PairLink.read(good).origin)
    }

    @Test fun order_and_new_fields_do_not_matter() {
        assertEquals("012345", PairLink.read("https://192.168.178.30:8443/#n=X&neu=1&k=$pin&c=012345&v=2").code)
    }

    @Test fun a_newer_code_asks_for_a_newer_app() {
        val problem = assertThrows(NoLink::class.java) { PairLink.read(good.replace("v=2", "v=3")) }
        assertTrue(problem.message!!, "App" in problem.message!! && "alt" in problem.message!!)
    }

    @Test fun an_older_laptop_has_to_be_updated() {
        val problem = assertThrows(NoLink::class.java) { PairLink.read("https://192.168.178.30:8443/#012345") } // So sah er frueher aus.
        assertTrue(problem.message!!, "Laptop" in problem.message!!)
    }

    @Test fun a_short_fingerprint_is_not_enough() {
        assertThrows(NoLink::class.java) { PairLink.read(good.replace(pin, pin.dropLast(1))) }
        assertThrows(NoLink::class.java) { PairLink.read(good.replace("&k=$pin", "")) }
    }

    @Test fun anything_else_is_not_a_code_from_nova() {
        val foreign = listOf(
            "", "Hallo", "https://example.org/", "WIFI:S:Netz;T:WPA;P:geheim;;", good.replace("https", "http"), good.replace("192.168.178.30", "nova.example.org"),
            good.replace("192.168.178.30", "300.1.1.1"), good.replace(":8443", ""), good.replace(":8443", ":99999"), good.replace("012345", "12345"),
            good.replace("012345", "٠١٢٣٤٥"), good.replace("/#", "/anders#"), good.replace("https://", "https://ich@"),
            good.replace("n=Nova%20Laptop", "n=%"),
        )
        for (text in foreign) assertThrows(text, NoLink::class.java) { PairLink.read(text) }
    }

    @Test fun an_address_typed_by_hand_may_look_like_people_write_it() {
        for (text in listOf("192.168.178.30", " 192.168.178.30 ", "192.168.178.30:8443", "https://192.168.178.30:8443/", "https://192.168.178.30:8443")) {
            assertEquals(text, Address("192.168.178.30", 8443), Address.read(text))
        }
        assertEquals(Address("10.0.0.7", 8470), Address.read("10.0.0.7:8470"))
        for (text in listOf("", "192.168.178", "192.168.178.300", "laptop", "192.168.178.30:0", "192.168.178.30:x", "1.2.3.4.5")) {
            assertThrows(text, NoLink::class.java) { Address.read(text) }
        }
    }
}
