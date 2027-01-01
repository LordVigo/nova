/** Woran die App ihren Laptop erkennt, und was sie sich von ihm merkt. */
package de.codepopper.nova.core

import java.security.MessageDigest
import java.security.PublicKey
import java.util.Base64
import kotlinx.serialization.Serializable

/** SHA-256 als base64url ohne „=“ */
fun digest(bytes: ByteArray): String = Base64.getUrlEncoder().withoutPadding().encodeToString(MessageDigest.getInstance("SHA-256").digest(bytes))

/** Dasselbe wie `fingerprint` in windows/agent/phone.py: `encoded` ist der oeffentliche Schluessel als SPKI, DER. */
fun fingerprint(key: PublicKey): String = digest(key.encoded)

/** Wie lange der Vergleich dauert, haengt nicht davon ab, was uebereinstimmt. */
fun samePin(one: String, other: String): Boolean = MessageDigest.isEqual(one.toByteArray(), other.toByteArray())

/** Der Anfang des Fingerabdrucks, wie ihn auch der PC neben dem Code zeigt. Zum Vergleichen, wenn niemand den QR-Code scannt. */
fun checkOf(pin: String): String = pin.take(12).chunked(4).joinToString(" ")

/** Der gekoppelte Laptop */
@Serializable
data class Laptop(val id: String, val address: String, val port: Int, val pin: String, val token: String, val computer: String) {
    val host get() = "$address:$port"
    val origin get() = "https://$host"

    /** Ohne diese Zeile stuende das Token in jedem Protokoll. */
    override fun toString() = "$computer, $host"
}
