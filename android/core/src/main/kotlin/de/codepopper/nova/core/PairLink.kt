/** Liest, was der PC zum Koppeln zeigt. */
package de.codepopper.nova.core

import java.net.URLDecoder

/** Damit laesst sich nicht koppeln. Die Meldung ist ein Satz fuer den Nutzer. */
class NoLink(message: String) : IllegalArgumentException(message)

/** Wo Nova laeuft. Immer eine Zahlenadresse, denn der PC laesst nur Anfragen an genau diese herein. */
data class Address(val host: String, val port: Int) {
    val origin get() = "https://$host:$port"

    companion object {
        private const val PORT = 8443
        private val PATTERN = Regex("""(?:https://)?([0-9]{1,3}(?:\.[0-9]{1,3}){3})(?::([0-9]{1,5}))?/?""")

        /** So, wie Menschen eine Adresse abtippen: mit oder ohne https und Anschluss */
        fun read(text: String): Address {
            val (host, port) = PATTERN.matchEntire(text.trim())?.destructured
                ?: throw NoLink("So sieht die Adresse nicht aus. Am PC steht sie im Fenster „Handy verbinden“, zum Beispiel 192.168.178.30.")
            val number = if (port.isEmpty()) PORT else port.toInt()
            if (host.split(".").any { it.toInt() > 255 } || number !in 1..65535) {
                throw NoLink("Diese Adresse gibt es nicht. Vergleiche sie noch einmal mit der am PC.")
            }
            return Address(host, number)
        }
    }
}

/** Inhalt des QR-Codes. `pin` ist der Fingerabdruck des Laptops, `computer` sein Name im Netzwerk. */
data class PairLink(val address: String, val port: Int, val code: String, val pin: String, val computer: String) {
    val origin get() = "https://$address:$port"

    companion object {
        private const val VERSION = "2"
        private val LINK = Regex("""(https://[0-9.]+:[0-9]{1,5})/#(.*)""")
        private val CODE = Regex("[0-9]{6}") // Nicht \d: Das trifft auf Android auch arabische Ziffern.
        private val PIN = Regex("[A-Za-z0-9_-]{43}")

        fun read(text: String): PairLink {
            val (origin, rest) = LINK.matchEntire(text.trim())?.destructured ?: throw NoLink(FOREIGN)
            val address = try { Address.read(origin) } catch (_: NoLink) { throw NoLink(FOREIGN) }
            if (CODE.matches(rest)) {
                throw NoLink("Auf dem Laptop läuft noch eine ältere Nova. Starte dort start.cmd und drücke noch einmal auf „Handy verbinden“.")
            }
            val fields = rest.split("&").associate { it.substringBefore("=") to it.substringAfter("=", "") }
            val version = fields["v"] ?: throw NoLink(FOREIGN)
            if (version != VERSION) throw NoLink("Diese App ist zu alt für die Nova auf deinem Laptop. Installiere die neue Fassung der App.")
            val (code, pin) = fields["c"].orEmpty() to fields["k"].orEmpty()
            if (!CODE.matches(code) || !PIN.matches(pin)) throw NoLink("Der Code ist unvollständig. Drücke am PC auf „Neuer Code“ und scanne ihn noch einmal.")
            val computer = try { URLDecoder.decode(fields["n"].orEmpty(), Charsets.UTF_8) } catch (_: IllegalArgumentException) { throw NoLink(FOREIGN) }
            return PairLink(address.host, address.port, code, pin, computer)
        }

        private const val FOREIGN = "Das ist kein Code von Nova. Drücke am PC auf „Handy verbinden“ und scanne den Code, der dort erscheint."
    }
}
