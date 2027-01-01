/** Was die App ueber sich sagt. Benachrichtigung, Leiste und Einrichtung benutzen dieselben Saetze. */
package de.codepopper.nova.core

data class Words(val title: String, val text: String)

private const val EYES = "Öffne Nova, damit sie durch die Kamera sieht."

/** Aendert sich nur, wenn sich wirklich etwas tut, und nicht mit jedem Satz: Die Benachrichtigung soll nicht flackern. `alarm`: An diesem Handy ist ein Wecker gestellt. */
fun words(shown: Shown, alarm: Boolean = false): Words {
    val problem = shown.problem
    val words = when {
        shown.line == Line.STRANGER -> Words(
            "Das ist nicht dein Laptop", "Unter seiner Adresse antwortet ein anderer Rechner. Nova verbindet sich nicht mit ihm." +
                if (shown.here) " Das Gespräch wartet, bis du wieder zu Hause oder im VPN bist." else "",
        )
        shown.line == Line.UNPAIRED -> Words("Handy koppeln", problem.ifEmpty { "Der Laptop kennt dieses Handy nicht mehr." })
        shown.line == Line.OUTDATED -> Words("App und Nova passen nicht zusammen", problem.ifEmpty { "Bringe beide auf den neuesten Stand." })
        shown.here && shown.line != Line.ONLINE -> Words("Verbindung unterbrochen", when {
            shown.waiting -> "Nova verbindet sich neu. Ein Ton sagt dir, ob sie zuhört."
            shown.muted -> problem.ifEmpty { "Das Mikrofon ist stumm. Das Gespräch wartet auf den Laptop." }
            else -> "Nova verbindet sich neu. Dauert das länger, ist das Mikrofon danach stumm."
        })
        shown.phase == "error" -> Words("Nova kann gerade nicht antworten", shown.detail.ifEmpty { "Sieh am Laptop nach." })
        shown.here && shown.phase == "loading" -> Words("Nova lädt", if (shown.muted) "Das Mikrofon ist stumm." else "Gleich hört sie zu. Das Mikrofon ist so lange stumm.")
        shown.here && shown.muted -> Words("Mikrofon ist stumm", problem.ifEmpty { "Nova hört dich nicht, spricht aber." })
        shown.here -> Words("Nova hört zu", problem.ifEmpty { if (shown.blind) EYES else "Das Gespräch läuft." })
        shown.waiting -> Words("Gespräch beginnt", if (shown.line == Line.ONLINE) "Einen Augenblick." else "Verbindet sich mit dem Laptop.")
        shown.line == Line.CONNECTING -> Words("Nova verbindet sich", "Sucht den Laptop.")
        shown.line == Line.AWAY -> Words("Laptop nicht erreichbar", problem.ifEmpty { "Nova versucht es weiter." })
        shown.holder.isNotEmpty() -> Words("Nova ist bereit", "Das Gespräch läuft gerade an „${shown.holder}“.")
        else -> Words("Nova ist bereit", problem.ifEmpty { shown.detail.ifEmpty { "Mit dem Laptop verbunden." } })
    }
    val alone = !shown.waiting && shown.line != Line.ONLINE && shown.line != Line.CONNECTING
    return if (alarm && alone) words.copy(text = words.text + " Gestellte Wecker klingeln trotzdem.") else words
}

private val STATES = mapOf("listening" to "Hört zu", "hearing" to "Hört dich", "thinking" to "Denkt nach", "speaking" to "Spricht")

/** Fuer die Leiste des Assistenten. Sie hat man vor Augen, waehrend man redet, also folgt sie jedem Satz. */
fun live(shown: Shown, alarm: Boolean = false): Words {
    val state = STATES[shown.phase]
    val talking = shown.here && shown.line == Line.ONLINE && state != null
    return if (!talking || shown.muted && shown.phase in setOf("listening", "hearing")) words(shown, alarm) else Words(state, shown.problem.ifEmpty { if (shown.blind) EYES else "" })
}

/** Was ein Druck bewirkt. `TALK` holt den Ton her, `PRESS` ist die Seitentaste. Keiner schaltet um: Wer im falschen Augenblick auf „Stumm“ tippt, oeffnete
    sonst das Mikrofon. */
enum class Act { CHECK, TALK, PRESS, MUTE, UNMUTE, END }

data class Press(val label: String, val act: Act)

/** Die Knoepfe, die gerade etwas bewirken, in Benachrichtigung und Leiste dieselben */
fun presses(shown: Shown): List<Press> = when {
    shown.here -> listOf(if (shown.muted) Press("Stumm aufheben", Act.UNMUTE) else Press("Stumm", Act.MUTE), Press("Beenden", Act.END))
    shown.waiting -> listOf(Press("Abbrechen", Act.END))
    shown.line == Line.ONLINE -> listOf(Press(if (shown.holder.isEmpty()) "Gespräch starten" else "Hierher holen", Act.TALK))
    shown.line == Line.AWAY || shown.line == Line.CONNECTING -> listOf(Press("Erneut versuchen", Act.CHECK))
    else -> emptyList()
}
