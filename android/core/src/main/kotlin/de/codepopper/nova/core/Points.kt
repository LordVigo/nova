/** Was das Handy Nova erlauben muss, und was fehlt, wenn es das nicht tut. Gelesen wird der Stand in `Checkup` (:app). */
package de.codepopper.nova.core

/** In dieser Reihenfolge stehen sie in der Einrichtung. */
enum class Point(val title: String) {
    MICROPHONE("Mikrofon"),
    NOTIFICATIONS("Benachrichtigungen"),
    BATTERY("Akku"),
    ASSISTANT("Digitaler Assistent"),
    FULL_SCREEN("Wecker auf dem Sperrbildschirm"),
    DATA("Mobile Daten im Hintergrund"),
}

/** Der Assistent hat mehr als zwei Zustaende, weil Android ihn still austragen kann und in den Einstellungen trotzdem weiter anzeigt. */
enum class Assistant {
    ACTIVE,

    /** Eine andere App ist gewaehlt. */
    OTHER,

    /** Gewaehlt, aber nicht mehr eingetragen */
    DROPPED,

    /** Eingetragen, aber Android hat ihn nicht gestartet, zum Beispiel nach mehreren Abstuerzen. */
    ASLEEP,

    /** Laeuft noch. Ohne Spracherkenner am Handy traegt Android ihn beim naechsten Neustart aus. */
    FRAGILE,
    ;

    companion object {
        /** `role`: laut Einstellungen gewaehlt. `active`: im System eingetragen. `bound`: Unser Dienst lebt wirklich, das weiss nur er selbst. */
        fun of(role: Boolean, active: Boolean, bound: Boolean, recognizer: Boolean): Assistant = when {
            !role -> OTHER
            !active -> DROPPED
            !bound -> ASLEEP
            !recognizer -> FRAGILE
            else -> ACTIVE
        }
    }
}

data class Facts(
    val microphone: Boolean = true,
    val notifications: Boolean = true,
    /** Akku „Nicht eingeschränkt“ */
    val battery: Boolean = true,
    /** Akku „Eingeschränkt“ */
    val restricted: Boolean = false,
    val assistant: Assistant = Assistant.ACTIVE,
    val fullScreen: Boolean = true,
    val data: Boolean = true,
)

fun missing(facts: Facts): Set<Point> = Point.entries.filterNot { fine(it, facts) }.toSet()

private fun fine(point: Point, facts: Facts): Boolean = when (point) {
    Point.MICROPHONE -> facts.microphone
    Point.NOTIFICATIONS -> facts.notifications
    Point.BATTERY -> facts.battery && !facts.restricted
    Point.ASSISTANT -> facts.assistant == Assistant.ACTIVE
    Point.FULL_SCREEN -> facts.fullScreen
    Point.DATA -> facts.data
}

/** Ein Satz dazu: was erfuellt ist, oder was ohne diesen Punkt nicht geht. */
fun say(point: Point, facts: Facts): String {
    val fine = fine(point, facts)
    return when (point) {
        Point.MICROPHONE -> if (fine) "Nova darf dich hören." else "Ohne Mikrofon hört Nova dich nicht."
        Point.NOTIFICATIONS -> if (fine) "Nova zeigt, wann sie zuhört, und meldet Erinnerungen." else "Ohne sie siehst du nicht, wann Nova zuhört, und Erinnerungen bleiben aus."
        Point.BATTERY -> when {
            facts.restricted -> "Er steht auf „Eingeschränkt“. So startet Android Nova nicht von selbst. Stelle ihn auf „Nicht eingeschränkt“."
            fine -> "Nova darf im Hintergrund bereitstehen."
            else -> "Sonst legt Android Nova nach einer Weile schlafen. Erlaube ihr, ohne Einschränkung zu laufen."
        }
        Point.ASSISTANT -> when (facts.assistant) {
            Assistant.ACTIVE -> "Nova ist der Assistent dieses Handys."
            Assistant.OTHER -> "Wähle Nova als App für digitalen Assistenten. Dann ruft die Seitentaste sie, und sie hört zu, ohne dass die App offen ist."
            Assistant.DROPPED -> "Nova ist gewählt, aber Android hat sie ausgetragen. Wähle dort erst „Keine“ und dann wieder Nova."
            Assistant.ASLEEP -> "Nova ist gewählt, aber Android hat sie nicht gestartet. Wähle dort erst „Keine“ und dann wieder Nova."
            Assistant.FRAGILE -> "Dem Handy fehlt eine Spracherkennung. Ohne sie trägt Android Nova beim nächsten Neustart aus. " +
                "Wähle eine unter „Spracheingabe“, danach beim Assistenten erst „Keine“ und dann wieder Nova."
        }
        Point.FULL_SCREEN -> if (fine) "Ein Wecker zeigt sich auch bei gesperrtem Handy." else "Ohne das klingelt ein Wecker zwar, zeigt sich bei gesperrtem Handy aber nur klein."
        Point.DATA -> if (fine) "Nova erreicht den Laptop auch unterwegs."
        else "Android sperrt Novas mobile Daten im Hintergrund, vielleicht wegen des Datensparmodus. Erlaube dort beides, sonst reißt unterwegs die Verbindung ab, sobald die App zu ist."
    }
}

/** Der Hinweis oben in der App. `before`: was schon einmal erfuellt war. Nur was wegfaellt, meldet sich, denn wer etwas absichtlich auslaesst, will nicht dauernd davon lesen. */
fun lost(missing: Set<Point>, before: Set<Point>): String {
    val gone = Point.entries.filter { it in missing && it in before }
    return if (gone.isEmpty()) "" else "Nova fehlt wieder etwas: ${gone.joinToString { it.title }}."
}
