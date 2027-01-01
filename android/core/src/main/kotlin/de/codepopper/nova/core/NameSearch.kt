/** Fragt das eigene Netz, unter welcher Adresse der Laptop gerade zu finden ist (mDNS, RFC 6762). Die Gegenseite ist windows/agent/nameplate.py.
    Selbst gefragt statt mit `InetAddress`: Bleibt die Antwort aus, reichte Android den Namen an fremde Namensdienste im Internet weiter. */
package de.codepopper.nova.core

import java.net.InetAddress
import java.nio.BufferUnderflowException
import java.nio.ByteBuffer

object NameSearch {
    const val GROUP = "224.0.0.251"
    const val PORT = 5353
    const val MOST = 8 // Jede Adresse wird ausprobiert, und antworten kann jeder im WLAN.
    private const val ADDRESS = 1 // Art A
    private const val INTERNET = 1

    /** Die Frage nach `<name>.local`. An `number` erkennt man die Antwort wieder. null: So kann kein Rechner heissen. */
    fun question(name: String, number: Int): ByteArray? {
        val label = name.toByteArray()
        if (label.size !in 1..63 || '.' in name) return null
        val asked = byteArrayOf(label.size.toByte()) + label + byteArrayOf(5) + "local".toByteArray() + 0
        return ByteBuffer.allocate(12 + asked.size + 4).putShort(number.toShort()).putShort(0).putShort(1).putShort(0).putShort(0).putShort(0)
            .put(asked).putShort(ADDRESS.toShort()).putShort(INTERNET.toShort()).array()
    }

    /** Adressen aus der Antwort auf diese Frage. Ob dort wirklich der Laptop sitzt, beweist erst sein Fingerabdruck. */
    fun answer(data: ByteArray, question: ByteArray): List<String> = try {
        val from = ByteBuffer.wrap(data)
        val mine = from.short == ByteBuffer.wrap(question).short
        val flags = from.count()
        if (!mine || flags and 0x8000 == 0 || flags and 0xF != 0) emptyList()
        else {
            val questions = from.count()
            val records = from.count() + from.count() + from.count()
            repeat(questions) {
                from.name()
                from.skip(4)
            }
            List(records) { from.record() }.filterNotNull().distinct().take(MOST)
        }
    } catch (_: BufferUnderflowException) { // Zu Ende, bevor alles gesagt war: keine richtige Antwort
        emptyList()
    }

    /** Die Adresse, falls dieser Eintrag eine nennt. Nur aus dem Heimnetz: Sonst liesse sich die App auf fremde Rechner im Internet ansetzen. */
    private fun ByteBuffer.record(): String? {
        name()
        val kind = count()
        skip(6)
        val length = count()
        if (kind != ADDRESS || length != 4) return null.also { skip(length) }
        return InetAddress.getByAddress(ByteArray(4).also(::get)).takeIf(InetAddress::isSiteLocalAddress)?.hostAddress
    }

    /** Ueberspringt einen Namen. Er endet mit einer Null oder mit einem Verweis auf eine fruehere Stelle. */
    private fun ByteBuffer.name() {
        while (true) {
            val length = get().toInt() and 0xFF
            if (length == 0) return
            if (length >= 0xC0) return skip(1)
            skip(length)
        }
    }

    private fun ByteBuffer.count() = short.toInt() and 0xFFFF

    private fun ByteBuffer.skip(bytes: Int) {
        if (bytes > remaining()) throw BufferUnderflowException()
        position(position() + bytes)
    }
}
