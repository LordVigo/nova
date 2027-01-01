package de.codepopper.nova.core

import java.io.File
import java.security.MessageDigest
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.double
import kotlinx.serialization.json.jsonPrimitive

/** Was windows/web/js/worklets.js aus denselben Toenen macht, aufgeschrieben von android/tools/worklets.mjs. */
@Serializable
class Worklets(val source: String, val quantum: Int, val delay: Int, val thin: List<Int>, val events: List<Event>, val said: List<Report>, private val sound: List<JsonArray>) {
    @Serializable
    class Event(val at: Int, val `do`: String, val lane: Int = 0, val id: Long = 0, val length: Int = 0, val seed: Int = 0, val on: Boolean = false)

    @Serializable
    data class Report(val at: Int, val id: Long, val samples: Long, val level: Double, val flushed: Boolean)

    /** Erster Wert, letzter Wert und Summe der Quadrate je Block */
    val blocks: List<List<Double>> get() = sound.map { block -> block.map { it.jsonPrimitive.double } }

    companion object {
        val golden: Worklets by lazy { Wire.decodeFromString(serializer(), Worklets::class.java.getResource("/worklets.json")!!.readText()) }

        /** So steht die Datei gerade da. Weicht das ab, hat sich die Seite geaendert und die App noch nicht. */
        fun today(): String {
            val text = File(System.getProperty("nova.worklets")).readText().replace("\r\n", "\n")
            return MessageDigest.getInstance("SHA-256").digest(text.toByteArray()).joinToString("") { "%02x".format(it) }
        }

        /** Dieselbe Rechnung wie `noise` im Skript */
        fun noise(length: Int, seed: Int) = ShortArray(length) { ((it * 7919L + seed * 104_729L) % 24_001 - 12_000).toInt().toShort() }
    }
}
