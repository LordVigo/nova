/** Der Satz, der gerade faellt, fuer die Leiste des Assistenten. */
package de.codepopper.nova.core

import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.longOrNull

/** `own`: Den Satz hat der Nutzer gesagt, nicht Nova. */
data class Sentence(val text: String = "", val own: Boolean = false)

private val END = Regex("[.!?…][“”\"»)]*\\s+|\\n+")
private const val ROOM = 160 // Vier Zeilen am aeusseren Display

/** Von Nova steht hier nur, was gerade zu hoeren ist. Welcher Ton zu welchem Text gehoert, rechnet sie wie `progress` in windows/web/js/transcript.js. */
class Subtitle {
    var now = Sentence()
        private set

    private var said = Sentence() // Gilt wieder, wenn sich ein halber Satz als Geraeusch herausstellt.
    private var id: Long? = null
    private var text = ""
    private val pieces = mutableListOf<AgentAudio>()

    fun heard(message: Incoming) {
        when (message) {
            is Hello -> when {
                message.phase == "off" -> clear()
                message.open != null -> { // Mitten in einer Antwort dazugekommen. Welcher Ton dazugehoert, schickt der Laptop gleich noch einmal.
                    begin(message.open)
                    text = message.turns
                        .lastOrNull { (it["kind"] as? JsonPrimitive)?.contentOrNull == "agent" && (it["id"] as? JsonPrimitive)?.longOrNull == id }
                        ?.let { (it["text"] as? JsonPrimitive)?.contentOrNull }.orEmpty()
                    settle(Sentence(text.trim()))
                }
            }
            is Phase -> if (message.phase == "off") clear()
            Cleared -> clear()
            is UserText -> if (message.done) settle(Sentence(message.text, own = true)) else now = Sentence(message.text, own = true)
            UserDrop -> now = said
            is AgentBegin -> begin(message.id)
            is AgentText -> if (message.id == id) text += message.text
            is AgentAudio -> if (message.id == id) pieces += message
            else -> {}
        }
    }

    /** So weit ist diese Antwort abgespielt. */
    fun played(id: Long, samples: Long) {
        if (id != this.id) return
        val piece = pieces.lastOrNull { it.start < samples } ?: return
        around(piece)?.let { settle(Sentence(it)) }
    }

    /** Nova spricht in Haeppchen, oft nur bis zum Komma. Zu lesen ist der ganze Satz, soweit er schon geschrieben ist. */
    private fun around(piece: AgentAudio): String? {
        val heard = text.substring(minOf(piece.from, text.length), minOf(piece.to, text.length))
        if (heard.isBlank()) return null
        val from = piece.from + heard.length - heard.trimStart().length
        val to = piece.from + heard.trimEnd().length
        val ends = END.findAll(text).map { it.range.last + 1 }.toList()
        val whole = text.substring(ends.lastOrNull { it <= from } ?: 0, ends.firstOrNull { it >= to } ?: text.length).trim()
        return if (whole.length <= ROOM) whole else heard.trim()
    }

    private fun begin(id: Long) {
        this.id = id
        text = ""
        pieces.clear()
    }

    private fun settle(sentence: Sentence) {
        now = sentence
        said = sentence
    }

    private fun clear() {
        id = null
        settle(Sentence())
    }
}
