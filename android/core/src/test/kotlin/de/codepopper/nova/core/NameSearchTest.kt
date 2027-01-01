package de.codepopper.nova.core

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Die Bytes sind dieselben wie in windows/tests/test_nameplate.py. So passen App und Laptop zusammen, ohne dass einer den anderen startet. */
class NameSearchTest {
    private val question = NameSearch.question("Nova-Probe", 0x1234)!!

    private fun bytes(hex: String) = hex.filterNot(Char::isWhitespace).chunked(2).map { it.toInt(16).toByte() }.toByteArray()
    private fun answer(hex: String) = NameSearch.answer(bytes(hex), question)

    private companion object {
        const val ASKED = "0a 4e6f76612d50726f6265 05 6c6f63616c 00 0001 0001" // Nova-Probe.local, Art A
        const val HOME = "c00c 0001 0001 0000000a 0004 c0a80114" // 192.168.1.20
    }

    @Test fun the_question_is_the_one_the_laptop_understands() {
        assertArrayEquals(bytes("1234 0000 0001 0000 0000 0000 $ASKED"), question)
        assertNull(NameSearch.question("", 1))
        assertNull(NameSearch.question("a".repeat(64), 1))
        assertNull(NameSearch.question("ü".repeat(32), 1)) // Laenger zaehlt nach Bytes.
        assertNull(NameSearch.question("a.b", 1)) // Zwei Teile waeren ein anderer Name.
    }

    @Test fun the_answer_names_the_address() {
        assertEquals(listOf("192.168.1.20"), answer("1234 8400 0001 0001 0000 0000 $ASKED $HOME"))
        assertEquals(emptyList<String>(), answer("1234 8400 0001 0000 0000 0000 $ASKED")) // Ihn gibt es, eine Adresse nennt er nicht.
    }

    /** Beantwortet Windows selbst die Frage, stehen dort auch die Adressen virtueller Netze, IPv6 und weitere Angaben, mal mit, mal ohne die Frage. */
    @Test fun other_systems_answer_with_more() {
        val six = "c00c 001c 8001 00000078 0010 fe800000000000000000000000000001"
        val full = "0a 6e6f76612d70726f6265 05 6c6f63616c 00 0001 8001 00000078 0004 ac100501" // Name ausgeschrieben, 172.16.5.1
        assertEquals(listOf("192.168.1.20", "172.16.5.1"), answer("1234 8400 0001 0002 0000 0001 $ASKED $six $HOME $full"))
        assertEquals(listOf("172.16.5.1"), answer("1234 8400 0000 0001 0000 0000 $full"))
    }

    @Test fun only_an_answer_to_this_question_counts() {
        assertEquals(emptyList<String>(), answer("9999 8400 0001 0001 0000 0000 $ASKED $HOME")) // Fremde Nummer
        assertEquals(emptyList<String>(), answer("1234 0000 0001 0001 0000 0000 $ASKED $HOME")) // Selbst eine Frage
        assertEquals(emptyList<String>(), answer("1234 8403 0001 0001 0000 0000 $ASKED $HOME")) // „Kenne ich nicht“
    }

    /** Sonst liesse sich die App aus dem WLAN heraus auf beliebige Rechner im Internet ansetzen. */
    @Test fun only_addresses_of_a_home_network_count() {
        for (foreign in listOf("08080808", "7f000001", "00000000", "e00000fb", "ffffffff")) {
            assertEquals(foreign, emptyList<String>(), answer("1234 8400 0001 0001 0000 0000 $ASKED c00c 0001 0001 0000000a 0004 $foreign"))
        }
        val many = (1..40).joinToString("") { "c00c 0001 0001 0000000a 0004 c0a801%02x".format(it) }
        assertEquals(NameSearch.MOST, answer("1234 8400 0001 0028 0000 0000 $ASKED $many").size)
        assertEquals(1, answer("1234 8400 0001 0002 0000 0000 $ASKED $HOME $HOME").size)
    }

    /** Antworten kann jeder im WLAN. Nichts davon darf die App stoeren. */
    @Test fun nonsense_is_no_answer() {
        val good = bytes("1234 8400 0001 0001 0000 0000 $ASKED $HOME")
        for (length in 0 until good.size) assertEquals("$length Byte", emptyList<String>(), NameSearch.answer(good.copyOf(length), question))
        answer("1234 8400 ffff ffff ffff ffff " + "c0".repeat(500))
        answer("1234 8400 0001 0001 0000 0000 ff " + "61".repeat(300))
        answer("1234 8400 0000 0001 0000 0000 00 0001 0001 0000000a ffff c0a80114")
        val chance = java.util.Random(7)
        repeat(20_000) {
            val noise = good.copyOf(12 + chance.nextInt(60)).also { bytes -> repeat(6) { bytes[4 + chance.nextInt(bytes.size - 4)] = chance.nextInt(256).toByte() } }
            NameSearch.answer(noise, question)
        }
    }
}
