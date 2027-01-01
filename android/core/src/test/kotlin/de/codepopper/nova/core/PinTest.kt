package de.codepopper.nova.core

import java.security.KeyFactory
import java.security.spec.X509EncodedKeySpec
import java.util.Base64
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PinTest {
    /** Schluessel und Fingerabdruck stammen aus windows/agent/phone.py: Beide Seiten muessen auf dasselbe kommen. */
    private val key = KeyFactory.getInstance("EC").generatePublic(X509EncodedKeySpec(Base64.getDecoder().decode(
        "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEEItGUKNEDYRj5jOcBb7s20vL8DQrdTeKZ67J69FrTt0lR6VDJHtNEPjHasllxxL7hdlV7QEc+HiBO0CkxBZpUQ==",
    )))
    private val pin = "yLiWLaw24WA_MQBv2xxS9TH6PCF2S1FHTBt09jQugrw"

    @Test fun phone_and_laptop_compute_the_same_fingerprint() = assertEquals(pin, fingerprint(key))

    @Test fun only_the_very_same_fingerprint_counts() {
        assertTrue(samePin(pin, pin))
        assertFalse(samePin(pin, pin.dropLast(1)))
        assertFalse(samePin(pin, pin.reversed()))
        assertFalse(samePin("", pin))
    }

    @Test fun the_token_never_shows_up_in_a_log() {
        val laptop = Laptop("a1", "10.0.0.7", 8443, pin, "sehr geheim", "Laptop")
        assertFalse("geheim" in "$laptop")
        assertEquals("https://10.0.0.7:8443", laptop.origin)
        assertEquals("10.0.0.7:8443", laptop.host)
    }

    @Test fun the_check_is_the_one_the_pc_shows() = assertEquals(pin.take(4) + " " + pin.substring(4, 8) + " " + pin.substring(8, 12), checkOf(pin))
}
