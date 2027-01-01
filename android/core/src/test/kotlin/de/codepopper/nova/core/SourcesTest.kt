package de.codepopper.nova.core

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Regeln, die der Quelltext der App einhalten muss, weil sich ihr Bruch erst unterwegs zeigte. */
class SourcesTest {
    private val app = File(System.getProperty("nova.app"))
    private val files = app.walk().filter { it.extension == "kt" }.toList()

    /** Wer sich an ein Netz bindet, umgeht das VPN: Zu Hause merkt es niemand, unterwegs findet die App den Laptop nicht. */
    @Test fun no_connection_is_bound_to_a_network() {
        assertTrue("Kein Quelltext gefunden", files.size > 20) // Sonst waere ein leerer Ordner ein bestandener Test.
        val binding = Regex(
            """\b(bindSocket|bindProcessToNetwork|setProcessDefaultNetwork|requestNetwork)\b|(?<!\btls)\.socketFactory\b|\bgetSocketFactory\b""",
        )
        assertEquals(emptyList<String>(), files.lines(binding))
    }

    /** Ersatz fuer Finger oder PIN gibt es nur im Entwicklungsbau. Im Alltags-Bau darf es nicht einmal eine Variable dafuer geben. */
    @Test fun only_the_development_build_unlocks_without_a_finger() {
        val everyday = files.filterNot { it.startsWith(app.resolve("debug")) }
        assertEquals(
            setOf("StandIn.kt: fun standIn(): String? = null", "Unlocker.kt: val secret = standIn() ?: secret()"),
            everyday.lines(Regex("standIn")).toSet(),
        )
    }

    private fun List<File>.lines(wanted: Regex) = flatMap { file -> file.readLines().filter(wanted::containsMatchIn).map { "${file.name}: ${it.trim()}" } }
}
