/** Was Kern und Agent einander sagen, siehe schnittstelle/README.md. Beispiele liegen in schnittstelle/beispiele. */
package de.codepopper.nova.core

import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlinx.serialization.KSerializer
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonObjectBuilder
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.add
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import kotlinx.serialization.json.putJsonObject

/** Fassung dieser Schnittstelle. Der Agent erhoeht seine erst, wenn eine aeltere App nicht mehr mitkaeme. */
const val API = 2

/** Unbekannte Felder ueberspringen: Laptop und App werden nie im selben Augenblick erneuert. */
val Wire = Json { ignoreUnknownKeys = true; coerceInputValues = true }

sealed interface Incoming

/** Der ganze Stand, gleich nach dem Verbinden */
@Serializable
data class Hello(
    val you: You, val api: Int = 1, val phase: String = "off", val detail: String = "", val mode: String = "voice",
    val devices: Devices = Devices(), val muted: Boolean = false,
    /** Nummer der Antwort, die gerade laeuft. Ihr Text bis hierher steht in `turns`, dem Ende des Verlaufs. */
    val open: Long? = null, val turns: List<JsonObject> = emptyList(),
) : Incoming

@Serializable data class You(val device: String, val role: String = "")

@Serializable data class Device(val id: String, val name: String = "", val kind: String = "", val online: Boolean = false)

/** Wer da ist und wer Mikrofon und Stimme hat */
@Serializable
data class Devices(val holder: String? = null, val list: List<Device> = emptyList()) : Incoming {
    fun nameOf(id: String?): String = list.find { it.id == id }?.name.orEmpty()
}

@Serializable data class Phase(val phase: String, val detail: String = "") : Incoming
@Serializable data class Mode(val mode: String) : Incoming

/** Dieses Geraet bekommt den Ton oder gibt ihn ab. */
@Serializable data class SoundTo(val on: Boolean) : Incoming

/** Bitte, sich stumm zu schalten. Vollzug meldet `mic`. */
@Serializable data class Mute(val on: Boolean) : Incoming

/** So steht das Mikrofon wirklich, wo auch immer es offen ist. */
@Serializable data class Muted(val on: Boolean) : Incoming
@Serializable data class Duck(val on: Boolean) : Incoming
@Serializable data class Flush(val id: Long) : Incoming

/** Was der Nutzer sagt. Erst mit `done` ist der Satz zu Ende. */
@Serializable data class UserText(val turn: Long, val text: String, val done: Boolean = false) : Incoming

/** Doch keine Sprache */
data object UserDrop : Incoming
@Serializable data class AgentBegin(val id: Long) : Incoming
@Serializable data class AgentText(val id: Long, val text: String) : Incoming

/** Welcher Ton zu welchen Zeichen der Antwort gehoert */
@Serializable data class AgentAudio(val id: Long, val from: Int, val to: Int, val start: Long, val samples: Long) : Incoming

/** Der Verlauf wurde geloescht. */
data object Cleared : Incoming

/** Eine neuere Verbindung dieses Geraets hat diese abgeloest. */
data object Replaced : Incoming
data object Alive : Incoming

/** Das Programm am Laptop wird beendet. */
data object Quit : Incoming
data class Unknown(val type: String) : Incoming

private val KNOWN: Map<String, KSerializer<out Incoming>> = mapOf(
    "hello" to Hello.serializer(), "devices" to Devices.serializer(), "phase" to Phase.serializer(), "mode" to Mode.serializer(),
    "sound" to SoundTo.serializer(), "mute" to Mute.serializer(), "muted" to Muted.serializer(), "duck" to Duck.serializer(), "flush" to Flush.serializer(),
    "user_partial" to UserText.serializer(), "user_final" to UserText.serializer(), "agent_begin" to AgentBegin.serializer(), "agent_text" to AgentText.serializer(),
    "agent_audio" to AgentAudio.serializer(), "plan" to Plan.serializer(),
)
private val PLAIN = mapOf("replaced" to Replaced, "alive" to Alive, "quit" to Quit, "user_drop" to UserDrop, "cleared" to Cleared)

/** Wirft nie: Eine kaputte Nachricht darf das Gespraech nicht beenden. */
fun read(text: String): Incoming {
    val message = runCatching { Wire.parseToJsonElement(text) as? JsonObject }.getOrNull() ?: return Unknown("")
    val type = (message["type"] as? JsonPrimitive)?.contentOrNull.orEmpty()
    val known = PLAIN[type] ?: runCatching { KNOWN[type]?.let { Wire.decodeFromJsonElement(it, message) } }.getOrNull() ?: Unknown(type)
    return if (type == "user_final" && known is UserText) known.copy(done = true) else known
}

/** Was der Kern sagt */
object Say {
    fun start() = message("start")
    fun stop() = message("stop")
    fun alive() = message("alive")
    fun interrupt() = message("interrupt")
    fun mode(mode: String) = message("mode") { put("mode", mode) }
    fun mute(on: Boolean) = message("mute") { put("on", on) }

    /** `fresh`: Mikrofon oder Lautsprecher sind neu, der Echo-Filter muss sich erst einregeln. `still`: Auch abspielen geht gerade nicht. */
    fun mic(on: Boolean, fresh: Boolean = false, still: Boolean = false) = message("mic") {
        put("on", on)
        if (fresh) put("fresh", true)
        if (still) put("still", true)
    }

    fun played(id: Long, samples: Long, level: Double) = message("played") {
        put("id", id)
        put("samples", samples)
        put("level", Math.round(level * 10_000) / 10_000.0)
    }

    fun flushed(id: Long, samples: Long) = message("flushed") {
        put("id", id)
        put("samples", samples)
    }

    /** Diese Wecker sind hier gestellt. `problems` sagt, was ihnen im Weg ist, `heard`, was sich hier schon hoerbar gemeldet hat. */
    fun armed(desk: Desk, problems: List<String>) = message("armed") {
        put("rev", desk.plan.rev)
        put("epoch", desk.plan.epoch)
        putJsonArray("problems") { for (problem in problems) add(problem) }
        putJsonObject("heard") { for ((id, at) in desk.heard()) put(id, at) }
    }

    fun bell(reaction: Reaction) = message("bell") {
        put("id", reaction.id)
        put("action", reaction.action)
        if (reaction.later.isNotEmpty()) put("later", reaction.later)
        put("at", reaction.at)
    }

    private fun message(type: String, more: JsonObjectBuilder.() -> Unit = {}): String = buildJsonObject {
        put("type", type)
        more()
    }.toString()
}

/** Ein Stueck Ton vom Agenten. Spur 0 ist die Antwort, Spur 1 sind Zuhoerlaute, Hoerproben und Melodien. */
class Voice(val lane: Int, val number: Long, val samples: ShortArray)

/** Binaernachrichten: 8 Byte Kopf (Art, Spur, 0, Nummer), dann PCM16, alles little endian */
object Frame {
    private const val HEAD = 8
    private const val SOUND: Byte = 1

    fun microphone(samples: ShortArray): ByteArray {
        val data = ByteBuffer.allocate(HEAD + 2 * samples.size).order(ByteOrder.LITTLE_ENDIAN).put(SOUND)
        data.position(HEAD)
        data.asShortBuffer().put(samples)
        return data.array()
    }

    fun read(bytes: ByteArray): Voice? {
        if (bytes.size < HEAD + 2) return null
        val data = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
        val (kind, lane) = data.get() to data.get().toInt()
        if (kind != SOUND || lane !in 0..1) return null
        val number = data.getInt(4).toLong() and 0xffff_ffffL
        data.position(HEAD)
        return Voice(lane, number, ShortArray((bytes.size - HEAD) / 2).also { data.asShortBuffer().get(it) })
    }
}
