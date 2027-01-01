/** Erinnerungen und Wecker am Handy. Was klingelt und welche Meldung steht, wird immer aus dem Stand des Laptops, dem eigenen Buch und der Uhr berechnet. Zeiten in Unix-Sekunden. */
package de.codepopper.nova.core

import java.time.Instant
import java.time.LocalTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import java.util.Locale
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

private const val ROUND = 180 // So oft klingelt es, wie `GAP` in windows/agent/bell.py.
private const val FRESH = 15 * 60 // So spaet klopft eine Erinnerung noch an.
private const val EARLY = 2 // Kleine Korrekturen der Uhr uebergeht Android, dann kommt ein Alarm knapp zu frueh.
private const val SLACK = 30 // So weit gehen Uhren auseinander, ohne dass es etwas bedeutet. Kein „Später“ ist so kurz.
private const val MEMORY = 14 * 86_400

private val CLOCK = DateTimeFormatter.ofPattern("HH:mm")
private val WEEKDAY = DateTimeFormatter.ofPattern("EEEE", Locale.GERMAN)
private val DATE = DateTimeFormatter.ofPattern("d. MMMM", Locale.GERMAN)

private fun local(time: Long, zone: ZoneId) = Instant.ofEpochSecond(time).atZone(zone)

/** Etwas, das sich einmal melden soll, und zwar um `at`. `id` ist `<Erinnerung>@<JJJJ-MM-TTThh:mm>` und nennt die gestellte Zeit. `rung`: Der Laptop hat es
    schon gemeldet. */
@Serializable
data class Call(val id: String, val art: String, val text: String = "", val at: Long, val rung: Boolean = false) {
    val wakes get() = art == "wecker"
    internal val reminder get() = id.substringBefore('@')

    /** Fuer wann es gestellt war, auch nach „Später“. Kennungen aus der Zeit vor der App verraten das nicht. */
    fun clock(zone: ZoneId): String = id.substringAfter('T', "").ifEmpty { CLOCK.format(local(at, zone)) }

    /** Runde und Staerke wie `LEVELS` am Laptop. Beide zaehlen ab `at`, deshalb klingelt auch ein verspaetetes Handy im selben Takt. */
    fun turn(now: Long): Int = ((now - at) / ROUND).toInt()
    fun level(now: Long): Float = if (now - at >= 12 * 60) 0.95f else if (now - at >= 6 * 60) 0.45f else 0.18f
}

/** Der Stand vom Laptop. Was darin fehlt, ist erledigt oder geloescht. */
@Serializable
data class Plan(
    val rev: Long = 0, val epoch: String = "", val calls: List<Call> = emptyList(), val signal: String = "glockenspiel", val melody: String = "morgenlicht",
    @SerialName("ring_minutes") val ringMinutes: Int = 30,
) : Incoming

/** Was der Nutzer hier gedrueckt hat. `from` ist die Zeit laut Plan, `until` die neue. Beide bleiben am Handy. */
@Serializable
data class Reaction(val id: String, val action: String, val later: String = "", val at: Long, val from: Long = 0, val until: Long = 0)

/** Alles, was das Handy weiss. Jede Aenderung gibt einen neuen Stand zurueck. `shown`: fuer welche Zeit sich etwas hier zuletzt gemeldet hat.
    `done`: was hier erledigt ist, mit seiner Zeit laut Plan. `outbox`: was der Laptop davon noch nicht weiss. Die letzten drei gelten nur fuer die Zeit
    in `shown`. `rang`: Es war aus diesem Handy selbst zu hoeren. `over`: Der Wecker hat ausgeklingelt. `lent`: Den Ton der Erinnerung macht das Gespraech,
    und noch kam er dort nicht. */
@Serializable
data class Desk(
    val plan: Plan = Plan(), val shown: Map<String, Long> = emptyMap(), val done: Map<String, Long> = emptyMap(), val outbox: List<Reaction> = emptyList(),
    val rang: Set<String> = emptySet(), val over: Set<String> = emptySet(), val lent: Set<String> = emptySet(),
) {
    /** Was offen ist, nach der Zeit, die hier gilt: Ein eigenes „Später“ zaehlt, bevor der Laptop es kennt. Hat sich eine Wiederholung gemeldet, sind die
        aelteren ueberholt, wie in `Shelf.fire` am Laptop. Loescht er sie, stehen die aelteren wieder da. */
    fun calls(): List<Call> {
        val newest = plan.calls.filter { it.id in shown }.groupBy({ it.reminder }, { it.id }).mapValues { it.value.max() }
        return plan.calls.filter { it.id !in done && it.id >= newest[it.reminder].orEmpty() }.map { call ->
            outbox.find { it.id == call.id && it.action == "later" }?.let { call.copy(at = it.until, rung = false) } ?: call
        }.sortedBy { it.at }
    }

    /** Dafuer muss ein Alarm stehen. */
    fun wanted(): List<Call> = calls().filterNot(::told)

    /** Ist hier noch ein Wecker gestellt? */
    val alarm: Boolean get() = wanted().any { it.wakes }

    /** Es klingelt immer nur der erste. */
    fun ringing(now: Long): List<Call> = calls().filter { told(it) && rings(it, now) }

    /** Dafuer steht eine stille Meldung. */
    fun notes(now: Long): List<Call> = calls().filter { told(it) && !rings(it, now) }

    /** Gehoert jetzt noch ein Ton dazu? */
    fun loud(call: Call, now: Long): Boolean = if (call.wakes) now < end(call) && call.id !in over else now <= call.at + FRESH

    /** Was aus diesem Handy selbst zu hoeren war und noch offen ist, und fuer welche Zeit. Das holt der Laptop nicht mehr nach. */
    fun heard(): Map<String, Long> = calls().filter { it.id in rang && told(it) }.associate { it.id to shown.getValue(it.id) }

    /** Dann beginnt die naechste Runde, oder dieser Wecker verstummt. Null, wenn nichts klingelt. */
    fun next(now: Long): Long? = ringing(now).firstOrNull()?.let { minOf(it.at + (it.turn(now) + 1) * ROUND, end(it)) }

    private fun rings(call: Call, now: Long) = call.wakes && loud(call, now)
    private fun end(call: Call) = call.at + plan.ringMinutes * 60

    /** Nur eine spaetere Zeit ist eine neue. Sonst klopfte es zweimal an, wenn das Handy etwas vorgeht oder ein aelterer Plan eintrifft. */
    private fun told(call: Call) = shown[call.id]?.let { call.at < it + SLACK } ?: false

    /** Der Laptop hat das letzte Wort. Was er von hier schon verarbeitet hat, faellt aus dem Ausgangskorb. */
    fun accept(next: Plan, now: Long): Desk {
        val at = next.calls.associate { it.id to it.at }
        fun keep(book: Map<String, Long>) = book.filter { (id, time) -> id in at || time > now - MEMORY } // Vielleicht nennt ein alter Plan es noch einmal.
        val left = outbox.filter { if (it.action == "later") at[it.id] == it.from else it.id in at }
        return settled(now).copy(plan = next, shown = keep(shown), done = keep(done), outbox = left)
    }

    /** Alles Faellige hat sich jetzt gemeldet. Wurde die Uhr zurueckgestellt, entscheidet der Termin: Kommt er erst noch, gilt auch keine Reaktion darauf.
        Hat ihn der Laptop im Augenblick des Drucks verschoben, zaehlt der, der hier zu sehen war. */
    fun fire(now: Long): Desk {
        fun past(id: String, time: Long) = minOf(time, shown[id] ?: time) <= now + SLACK
        fun past(book: Map<String, Long>) = book.filter { (id, time) -> past(id, time) }
        val desk = copy(shown = past(shown), done = past(done), outbox = outbox.filter { past(it.id, it.from) })
        val due = desk.wanted().filter { it.at <= now + if (it.rung) SLACK else EARLY }.associate { it.id to it.at } // Der Laptop geht vielleicht etwas vor.
        fun still(book: Set<String>) = book.filter { it in desk.shown && it !in due }.toSet() // Eine neue Zeit faengt von vorn an.
        return desk.copy(shown = desk.shown + due, rang = still(rang), over = still(over)).settled(now)
    }

    /** Wer ausgeklingelt hat, bleibt still, auch wenn der Nutzer danach eine laengere Dauer waehlt oder jemand die Uhr zurueckstellt. */
    private fun settled(now: Long): Desk = copy(over = over + notes(now).filter { it.wakes }.map { it.id })

    /** Der Nutzer hat reagiert. Das gilt hier sofort, auch ohne Laptop. „Erledigt“ laesst sich nicht zuruecknehmen. */
    fun react(id: String, action: String, later: String, now: Long, zone: ZoneId): Desk {
        val call = plan.calls.find { it.id == id && id !in done } ?: return this
        val until = when (action) {
            "later" -> postponed(call, later, now, zone)
            "done", "talk" -> 0L
            else -> return this // Etwa `read`: Spaeter nachgemeldet nuetzt es niemandem.
        }
        val reactions = outbox.filter { it.id != id } + Reaction(id, action, later, now, call.at, until)
        return copy(done = if (action == "later") done else done + (id to call.at), outbox = reactions.sortedBy { it.at })
    }

    /** Was gestellt ist, zum Lesen, solange der Laptop fehlt. Von jeder Erinnerung nur das naechste Mal, sonst fuellte ein taeglicher Wecker die Seite. */
    fun lines(now: Long, zone: ZoneId): List<String> = wanted().distinctBy { it.reminder }.map { call ->
        val moment = local(call.at, zone)
        val day = when (ChronoUnit.DAYS.between(local(now, zone).toLocalDate(), moment.toLocalDate())) {
            0L -> "heute"
            1L -> "morgen"
            in 2L..6L -> "am " + WEEKDAY.format(moment)
            else -> "am " + DATE.format(moment)
        }
        "${if (call.wakes) "Wecker" else "Erinnerung"} $day um ${CLOCK.format(moment)}" + if (call.text.isEmpty()) "" else ": ${call.text}"
    }
}

/** Rechnet wie `Bell._later` am Laptop, sonst klingelte es dort zu einer anderen Zeit. */
private fun postponed(call: Call, later: String, now: Long, zone: ZoneId): Long {
    if (later == "abend" && !call.wakes) {
        val evening = local(now, zone).with(LocalTime.of(19, 0))
        return (if (evening.toEpochSecond() > now) evening else evening.plusDays(1)).toEpochSecond()
    }
    val minutes = later.toLongOrNull() ?: 10
    return now + 60 * if (call.wakes) minutes.coerceIn(5, 30) else minutes.coerceIn(1, 24 * 60)
}
