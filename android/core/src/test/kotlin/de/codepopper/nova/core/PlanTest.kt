package de.codepopper.nova.core

import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlin.random.Random
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

private val BERLIN = ZoneId.of("Europe/Berlin")
private const val HOUR = 3_600L
private const val DAY = 24 * HOUR

private fun time(moment: String) = LocalDateTime.parse(moment).atZone(BERLIN).toEpochSecond()
private fun said(at: Long, pattern: String = "HH:mm"): String = DateTimeFormatter.ofPattern(pattern).format(Instant.ofEpochSecond(at).atZone(BERLIN))

/** `at`: wann er sich melden soll, falls das nicht mehr die gestellte Zeit ist */
private fun alarm(moment: String, text: String = "Zug", of: String = "a1b2c3d4", at: String = moment) = Call("$of@$moment", "wecker", text, time(at))
private fun reminder(moment: String, text: String = "Zahnarzt", of: String = "c41d09b2", at: String = moment) = Call("$of@$moment", "erinnerung", text, time(at))

/** Ein Handy auf dem Nachttisch: stellt einen Alarm fuer alles in `wanted`, klingelt nach `ringing` und schreibt mit, was aus ihm selbst zu hoeren war. */
internal class Nightstand(begin: String) {
    var now = time(begin)
    var desk = Desk()
    var round: Round? = null
        private set
    var told = 0 // So oft erfuhr der Laptop gleich, dass hier etwas zu hoeren war.
        private set
    private var place = Place()
    private var played: Pair<String, Int>? = null
    private val sounds = mutableListOf<String>()

    /** Der Laptop schickt seinen Stand. */
    fun plan(vararg calls: Call, rev: Long = desk.plan.rev + 1, minutes: Int = 30) =
        look(desk.accept(Plan(rev, "5f3a9c1e", calls.toList(), ringMinutes = minutes), now))

    fun react(call: Call, action: String, later: String = "") = look(desk.react(call.id, action, later, now, BERLIN))

    /** Das Gespraech beginnt, endet oder wird stumm, oder jemand stellt am Handy etwas um. */
    fun at(place: Place) {
        this.place = place
        look()
    }

    /** Die Zeit vergeht. Dazwischen wacht die App nur auf, wenn ein Alarm oder die naechste Runde faellig ist. */
    fun until(moment: Long) {
        while (true) {
            val next = listOfNotNull(desk.wanted().firstOrNull()?.at, desk.next(now)).minOrNull()?.takeIf { it <= moment } ?: break
            check(next > now) { "Der Wecker dreht sich im Kreis." }
            now = next
            look()
        }
        now = moment
    }

    fun until(moment: String) = until(time(moment))

    /** Aus, und erst jetzt wieder an. Uebrig ist nur, was auf der Platte steht. */
    fun restart(moment: String) {
        now = time(moment)
        desk = Wire.decodeFromString(Desk.serializer(), Wire.encodeToString(Desk.serializer(), desk))
        round = null
        played = null
        at(Place())
    }

    /** Jemand stellt die Uhr. */
    fun set(moment: Long) {
        now = moment
        look()
    }

    /** Was seit dem letzten Fragen zu hoeren war oder still dazukam */
    fun news(): List<String> = sounds.toList().also { sounds.clear() }
    fun standing(): List<String> = desk.notes(now).map { it.id }

    /** Wie `AlarmPlanner.turn`, und fuer den Wecker wie `AlarmService.look` */
    private fun look(next: Desk = desk) {
        val step = desk.step(next, now, place, round)
        desk = step.desk
        round = step.round
        if (step.news) told++
        for (call in desk.notes(now)) step.shapes[call.id]?.let { sounds += "${said(now)} ${call.text} ${if (it == Shape.QUIET) "still" else "laut"}" }
        val ring = step.round
        val turn = ring?.let { it.call.id to it.turn }
        if (ring?.own == true && turn != played) sounds += "${said(now)} ${ring.call.text} ${ring.call.level(now)}"
        if (ring?.own != false) played = turn
    }
}

class PlanTest {
    // --- Klingeln und anklopfen

    /** Runden und Staerken sind dieselben wie am PC (`GAP` und `LEVELS` in windows/agent/bell.py). */
    @Test fun an_alarm_rings_in_rounds_and_gets_louder() = with(Nightstand("2026-12-31T06:00")) {
        plan(alarm("2026-12-31T07:00"))
        until("2026-12-31T09:00")
        val loud = listOf("07:12", "07:15", "07:18", "07:21", "07:24", "07:27").map { "$it Zug 0.95" }
        assertEquals(listOf("07:00 Zug 0.18", "07:03 Zug 0.18", "07:06 Zug 0.45", "07:09 Zug 0.45") + loud, news())
        assertEquals(listOf("a1b2c3d4@2026-12-31T07:00"), standing()) // „Wecker um 07:00 ohne Reaktion“
    }

    @Test fun it_ends_when_the_user_wants_it_to() {
        val call = alarm("2026-12-31T07:00")
        val desk = Desk(Plan(calls = listOf(call), ringMinutes = 5)).fire(call.at)
        assertEquals(listOf(180L, 180L, 300L, 300L, null), listOf(0L, 179L, 180L, 299L, 300L).map { desk.next(call.at + it)?.minus(call.at) })
        assertEquals(listOf(call) to emptyList<Call>(), desk.ringing(call.at + 299) to desk.notes(call.at + 299))
        assertEquals(emptyList<Call>() to listOf(call), desk.ringing(call.at + 300) to desk.notes(call.at + 300))
    }

    @Test fun a_reminder_knocks_once() = with(Nightstand("2026-12-30T12:00")) {
        plan(reminder("2026-12-30T15:00"))
        until("2026-12-31T12:00")
        assertEquals(listOf("15:00 Zahnarzt laut"), news())
        assertEquals(listOf("c41d09b2@2026-12-30T15:00"), standing())
    }

    @Test fun two_alarms_at_the_same_time_ring_one_after_the_other() = with(Nightstand("2026-12-31T06:00")) {
        val (train, child) = alarm("2026-12-31T07:00") to alarm("2026-12-31T07:00", "Kind", of = "77e0f5aa")
        plan(train, child)
        until("2026-12-31T07:07")
        assertEquals(listOf(train, child), desk.ringing(now))
        assertEquals(listOf("07:00 Zug 0.18", "07:03 Zug 0.18", "07:06 Zug 0.45"), news())
        react(train, "done")
        assertEquals(listOf("07:07 Kind 0.45"), news())
        react(child, "done")
        until("2026-12-31T09:00")
        assertEquals(emptyList<String>(), news())
    }

    /** Kleine Korrekturen der Uhr uebergeht Android, dann kommt der Alarm knapp zu frueh. */
    @Test fun an_alarm_may_be_two_seconds_early() {
        val call = alarm("2026-12-31T07:00")
        val desk = Desk(Plan(calls = listOf(call)))
        assertEquals(desk, desk.fire(call.at - 3))
        val early = desk.fire(call.at - 2)
        assertEquals(listOf(call), early.ringing(call.at - 2))
        assertEquals(emptyList<Call>(), early.wanted())
        assertEquals(call.at + 180, early.next(call.at - 2))
    }

    // --- Das Handy war aus

    @Test fun a_late_alarm_starts_in_the_round_of_the_laptop() {
        for ((moment, sound) in listOf("07:20" to "0.95", "07:05" to "0.18", "07:29" to "0.95", "07:30" to "still", "07:31" to "still")) with(Nightstand("2026-12-31T06:00")) {
            plan(alarm("2026-12-31T07:00"))
            restart("2026-12-31T$moment")
            assertEquals(listOf("$moment Zug $sound"), news())
        }
        with(Nightstand("2026-12-31T07:20")) {
            plan(alarm("2026-12-31T07:00"))
            until("2026-12-31T07:22")
            assertEquals(listOf("07:20 Zug 0.95", "07:21 Zug 0.95"), news())
        }
    }

    @Test fun a_reminder_makes_a_sound_only_while_it_is_fresh() {
        for ((moment, sound) in listOf("15:14" to "laut", "15:15" to "laut", "15:16" to "still")) with(Nightstand("2026-12-30T12:00")) {
            plan(reminder("2026-12-30T15:00"))
            restart("2026-12-30T$moment")
            assertEquals(listOf("$moment Zahnarzt $sound"), news())
        }
    }

    @Test fun a_restart_does_not_end_the_ringing() = with(Nightstand("2026-12-31T06:00")) {
        plan(alarm("2026-12-31T07:00"), reminder("2026-12-31T07:01"))
        until("2026-12-31T07:04")
        assertEquals(listOf("07:00 Zug 0.18", "07:01 Zahnarzt laut", "07:03 Zug 0.18"), news())
        restart("2026-12-31T07:08")
        assertEquals(listOf("07:08 Zug 0.45"), news()) // Die Erinnerung steht nur still wieder da.
        until("2026-12-31T07:10")
        assertEquals(listOf("07:09 Zug 0.45"), news())
        restart("2026-12-31T07:40")
        assertEquals(emptyList<String>(), news())
        assertEquals(2, standing().size)
    }

    /** Auch der leere Akku: Von drei verpassten Morgen meldet sich nur der letzte, so wie am PC. */
    @Test fun only_the_last_of_several_missed_repeats_counts() = with(Nightstand("2026-12-30T20:00")) {
        plan(alarm("2026-12-31T07:00"), alarm("2027-01-01T07:00"), alarm("2027-01-02T07:00"), alarm("2027-01-03T07:00"))
        restart("2027-01-02T07:05")
        assertEquals(listOf("07:05 Zug 0.18"), news())
        assertEquals(listOf("a1b2c3d4@2027-01-02T07:00", "a1b2c3d4@2027-01-03T07:00"), desk.calls().map { it.id })
    }

    // --- Ein neuer Stand vom Laptop

    @Test fun a_new_plan_replaces_everything() = with(Nightstand("2026-12-30T12:00")) {
        plan(alarm("2026-12-31T07:00"), reminder("2026-12-30T15:00"), rev = 40)
        assertEquals(listOf("c41d09b2@2026-12-30T15:00", "a1b2c3d4@2026-12-31T07:00"), desk.wanted().map { it.id })
        val next = Plan(rev = 3, epoch = "neu", calls = listOf(alarm("2026-12-31T08:00")), melody = "glocken") // Nach einer wiederhergestellten Datei zaehlt er von vorn.
        desk = desk.accept(next, now)
        assertEquals(next, desk.plan)
        until("2026-12-31T08:00")
        assertEquals(listOf("08:00 Zug 0.18"), news())
    }

    @Test fun a_reaction_on_another_device_brings_silence() = with(Nightstand("2026-12-31T06:00")) {
        val (train, tomorrow) = alarm("2026-12-31T07:00") to alarm("2027-01-01T07:00")
        plan(train, reminder("2026-12-31T06:30"), tomorrow)
        until("2026-12-31T07:01")
        news()
        plan(train.copy(at = time("2026-12-31T07:11")), tomorrow) // „Noch 10 Minuten“, und die Erinnerung ist erledigt.
        assertEquals(emptyList<Call>() to emptyList<String>(), desk.ringing(now) to standing())
        until("2026-12-31T07:12")
        assertEquals(listOf("07:11 Zug 0.18"), news())
        plan(tomorrow)
        until("2026-12-31T09:00")
        assertEquals(emptyList<String>(), news())
        assertEquals(listOf(tomorrow), desk.calls())
    }

    /** Beim Klingeln stellt der Laptop die Wiederholung weiter und schickt den Plan neu. Was gerade klingelt, steht als offen mit darin. */
    @Test fun a_plan_in_the_middle_of_the_ringing_changes_nothing() = with(Nightstand("2026-12-31T06:00")) {
        plan(alarm("2026-12-31T07:00"))
        until("2026-12-31T07:01")
        plan(alarm("2026-12-31T07:00"), alarm("2027-01-01T07:00"))
        assertEquals(listOf("07:00 Zug 0.18"), news())
        until("2026-12-31T07:04")
        assertEquals(listOf("07:03 Zug 0.18"), news())
    }

    @Test fun a_new_phone_learns_quietly_what_is_still_open() = with(Nightstand("2026-12-31T10:00")) {
        plan(reminder("2026-12-30T15:00"), alarm("2026-12-31T07:00"), alarm("2027-01-01T07:00"))
        assertEquals(listOf("10:00 Zahnarzt still", "10:00 Zug still"), news())
    }

    /** Am Laptop hat sich das zweite Mal noch nicht gemeldet, weil seine Uhr nachgeht. Loescht dort jemand die Serie, steht an beiden wieder das erste. */
    @Test fun an_older_note_returns_when_the_newer_one_is_deleted() = with(Nightstand("2026-12-30T12:00")) {
        val (today, tomorrow) = reminder("2026-12-30T15:00") to reminder("2026-12-31T15:00")
        plan(today, tomorrow)
        until("2026-12-31T15:00")
        assertEquals(listOf("15:00 Zahnarzt laut", "15:00 Zahnarzt laut"), news())
        assertEquals(listOf(tomorrow.id), standing())
        plan(today)
        assertEquals(listOf(today.id) to listOf("15:00 Zahnarzt still"), standing() to news())
    }

    /** Wer nach einem verpassten Wecker eine laengere Klingeldauer waehlt, will ihn nicht noch einmal hoeren. */
    @Test fun an_alarm_that_has_rung_out_stays_silent() = with(Nightstand("2026-12-31T06:00")) {
        val train = alarm("2026-12-31T07:00")
        plan(train, minutes = 5)
        until("2026-12-31T07:06")
        assertEquals(listOf("07:00 Zug 0.18", "07:03 Zug 0.18"), news())
        set(time("2026-12-31T07:03")) // Auch eine Uhr, die nachgestellt wird, weckt ihn nicht wieder auf.
        assertEquals(emptyList<String>() to listOf(train.id), news() to standing())
        plan(train, minutes = 30)
        until("2026-12-31T09:00")
        assertEquals(emptyList<String>() to listOf(train.id), news() to standing())
        plan(train.copy(at = time("2026-12-31T09:05"))) // „Später“ an einem anderen Geraet
        until("2026-12-31T09:06")
        assertEquals(listOf("09:05 Zug 0.18"), news())
    }

    /** Auch dann, wenn die App in der Zwischenzeit gar nicht dran war. Klingelt er noch, gilt die neue Dauer dagegen gleich. */
    @Test fun a_longer_time_to_ring_only_counts_while_it_rings() {
        val train = alarm("2026-12-31T07:00")
        fun ringing(changed: Int) = Desk(Plan(calls = listOf(train), ringMinutes = 5)).fire(train.at)
            .accept(Plan(calls = listOf(train), ringMinutes = 30), train.at + changed).fire(train.at + changed).ringing(train.at + 600)
        assertEquals(listOf(listOf(train), emptyList()), listOf(299, 300).map(::ringing))
    }

    /** Zwei Monate ohne Laptop. Fuer jeden Termin muss ein Alarm stehen, sonst verstummte im Urlaub irgendwann auch der Wecker. */
    @Test fun two_hundred_are_not_too_many() = with(Nightstand("2026-12-31T06:00")) {
        val times = List(50) { time("2026-12-31T07:00") + it * DAY }
        val calls = times.flatMap { at ->
            fun call(name: String, art: String, hours: Int) = Call("$name@${said(at + hours * HOUR, "yyyy-MM-dd'T'HH:mm")}", art, name, at + hours * HOUR)
            listOf(call("Zug", "wecker", 0), call("Tabletten", "erinnerung", 1), call("Blumen", "erinnerung", 5), call("Müll", "erinnerung", 12))
        }
        plan(*calls.toTypedArray())
        assertEquals(calls, desk.wanted())
        restart("2026-12-31T06:01")
        assertEquals(calls, desk.wanted())
        until(times.last() + DAY - 1)
        val often = news().groupingBy { it }.eachCount()
        assertEquals(listOf(50, 50, 50, 50), listOf("07:00 Zug 0.18", "08:00 Tabletten laut", "12:00 Blumen laut", "19:00 Müll laut").map(often::get))
        assertEquals(4, standing().size) // Von jeder Wiederholung nur das letzte Mal
    }

    /** Wer am PC „Entfernen“ drueckt, bekommt noch einen leeren Plan geschickt. */
    @Test fun a_removed_phone_forgets_everything() = with(Nightstand("2026-12-31T06:00")) {
        plan(alarm("2026-12-31T07:00"), alarm("2027-01-01T07:00"))
        until("2026-12-31T07:01")
        react(alarm("2026-12-31T07:00"), "done")
        assertEquals(1 to 1, news().size to desk.outbox.size)
        plan()
        until("2027-01-01T09:00")
        assertEquals(listOf(emptyList<Any>(), emptyList<Any>(), emptyList<Any>()), listOf(news(), desk.calls(), desk.outbox))
    }

    // --- Erledigt und Spaeter

    @Test fun done_is_done_whatever_the_laptop_thinks() = with(Nightstand("2026-12-31T06:00")) {
        val train = alarm("2026-12-31T07:00")
        plan(train)
        until("2026-12-31T07:01")
        react(train, "done")
        assertEquals(listOf("07:00 Zug 0.18"), news())
        assertEquals(listOf(Reaction(train.id, "done", at = now, from = train.at)), desk.outbox)
        plan(train) // Er weiss es noch nicht.
        react(train, "later", "10") // Der Knopf stand noch einen Augenblick da.
        plan(train.copy(at = time("2026-12-31T07:10"))) // Dort drueckt jemand „Noch 10 Minuten“.
        assertEquals(listOf("done"), desk.outbox.map { it.action })
        restart("2026-12-31T07:15")
        plan() // Die Quittung
        assertEquals(emptyList<Reaction>(), desk.outbox)
        until(train.at + 14 * DAY - 1)
        plan()
        plan(train.copy(at = now)) // aus einer wiederhergestellten Datei
        assertEquals(emptyList<Call>() to emptyList<String>(), desk.calls() to news())
    }

    /** Sonst wuechse das Buch jahrelang. */
    @Test fun after_two_weeks_it_forgets_what_no_plan_names_anymore() = with(Nightstand("2026-12-31T06:00")) {
        val (train, dentist) = alarm("2026-12-31T07:00") to reminder("2026-12-31T06:30")
        plan(train, dentist)
        until("2026-12-31T07:01")
        react(train, "done")
        until("2027-01-14T07:01")
        plan(train, dentist) // So lange war er aus.
        assertEquals(setOf(train.id) to setOf(train.id, dentist.id), desk.done.keys to desk.shown.keys)
        plan()
        assertEquals(emptyMap<String, Long>() to emptyMap<String, Long>(), desk.done to desk.shown)
    }

    @Test fun later_counts_before_the_laptop_knows() = with(Nightstand("2026-12-31T06:00")) {
        val train = alarm("2026-12-31T07:00")
        plan(train)
        until("2026-12-31T07:01")
        react(train, "later", "10")
        val again = time("2026-12-31T07:11")
        assertEquals(listOf(train.copy(at = again)), desk.wanted())
        assertEquals(listOf(Reaction(train.id, "later", "10", now, train.at, again)), desk.outbox)
        restart("2026-12-31T07:03")
        plan(train) // Die Verbindung steht wieder, aber er hat die Reaktion noch nicht gelesen.
        assertEquals(1 to again, desk.outbox.size to desk.wanted().single().at)
        until("2026-12-31T07:04")
        plan(train.copy(at = again))
        assertEquals(0 to again, desk.outbox.size to desk.wanted().single().at)
        until("2026-12-31T07:12")
        assertEquals(listOf("07:00 Zug 0.18", "07:11 Zug 0.18"), news())
    }

    @Test fun the_laptop_has_the_last_word_about_later() = with(Nightstand("2026-12-31T06:00")) {
        val train = alarm("2026-12-31T07:00")
        plan(train)
        until("2026-12-31T07:01")
        react(train, "later", "10")
        plan(train.copy(at = time("2026-12-31T07:20"))) // Dort hat inzwischen auch jemand gedrueckt.
        assertEquals(0 to time("2026-12-31T07:20"), desk.outbox.size to desk.wanted().single().at)
    }

    @Test fun later_twice_without_the_laptop() = with(Nightstand("2026-12-31T06:00")) {
        val train = alarm("2026-12-31T07:00")
        plan(train)
        until("2026-12-31T07:01")
        react(train, "later", "10")
        until("2026-12-31T07:12")
        react(train, "later", "5")
        val again = time("2026-12-31T07:17")
        assertEquals(listOf(Reaction(train.id, "later", "5", now, train.at, again)), desk.outbox) // `from` bleibt, was der Laptop kennt.
        plan(train)
        assertEquals(again, desk.wanted().single().at)
        plan(train.copy(at = again))
        until("2026-12-31T07:18")
        assertEquals(listOf("07:00 Zug 0.18", "07:11 Zug 0.18", "07:17 Zug 0.18"), news())
        react(train, "talk") // „Mit Nova reden“
        assertEquals(listOf("talk"), desk.outbox.map { it.action })
        assertEquals(emptyList<Call>(), desk.calls())
    }

    /** Im Urlaub ist der Laptop aus. Es klingelt jeden Morgen, und von gestern steht nichts mehr da. */
    @Test fun days_without_the_laptop() = with(Nightstand("2027-01-04T20:00")) {
        val (tuesday, wednesday, thursday, friday, saturday) = (5..9).map { alarm("2027-01-0${it}T07:00") }
        plan(tuesday, wednesday, thursday, friday, saturday)
        until("2027-01-05T07:01")
        react(tuesday, "done")
        until("2027-01-06T20:00")
        assertEquals(listOf(wednesday.id), standing())
        until("2027-01-07T07:01")
        assertEquals(emptyList<String>(), standing())
        react(thursday, "later", "10")
        until("2027-01-08T07:01") // Danach verschlafen
        react(friday, "done")
        assertEquals(4, news().count { it == "07:00 Zug 0.18" })
        assertEquals(listOf(tuesday.id to "done", thursday.id to "later", friday.id to "done"), desk.outbox.map { it.id to it.action })
        until("2027-01-08T20:00")
        plan(friday, saturday) // Er ist wieder da und kennt von mehreren verpassten nur das letzte Mal.
        assertEquals(listOf(friday.id), desk.outbox.map { it.id })
        plan(saturday)
        assertEquals(emptyList<Reaction>() to listOf(saturday), desk.outbox to desk.calls())
        assertEquals(emptyList<String>(), news())
    }

    /** Dasselbe Ergebnis wie `Bell._later()` am PC, sonst klingelte es dort zu einer anderen Zeit. */
    @Test fun later_means_the_same_as_at_the_laptop() {
        fun minutes(call: Call, later: String) = Desk(Plan(calls = listOf(call))).fire(call.at).react(call.id, "later", later, call.at + 30, BERLIN).wanted().single().at.minus(call.at + 30) / 60
        val (train, dentist) = alarm("2026-12-31T07:00") to reminder("2026-12-31T07:00")
        assertEquals(listOf(10L, 30L, 5L, 10L, 10L), listOf("10", "60", "1", "abend", "").map { minutes(train, it) })
        assertEquals(listOf(10L, 60L, 1L, 1440L, 10L), listOf("10", "60", "0", "9999", "").map { minutes(dentist, it) })
    }

    @Test fun this_evening_is_tomorrow_once_it_has_begun() {
        for ((moment, evening) in listOf("30T18:59" to "30T19:00", "30T19:00" to "31T19:00", "30T19:01" to "31T19:00")) with(Nightstand("2026-12-30T12:00")) {
            plan(reminder("2026-12-30T18:30"))
            until("2026-12-$moment")
            react(reminder("2026-12-30T18:30"), "later", "abend")
            assertEquals("2026-12-$evening", said(desk.wanted().single().at, "yyyy-MM-dd'T'HH:mm"))
        }
    }

    /** Am 28. Maerz 2027 fehlt die Stunde nach 2 Uhr. „Später“ zaehlt echte Minuten, der Abend beginnt um 19 Uhr auf der neuen Uhr. */
    @Test fun later_in_the_night_the_clocks_change() {
        for ((later, wanted) in listOf("10" to "03:05", "abend" to "19:00")) with(Nightstand("2027-03-27T20:00")) {
            plan(reminder("2027-03-28T01:50"))
            until("2027-03-28T01:55")
            react(reminder("2027-03-28T01:50"), "later", later)
            assertEquals("28 $wanted", said(desk.wanted().single().at, "dd HH:mm"))
        }
    }

    @Test fun reading_aloud_and_unknown_calls_change_nothing() = with(Nightstand("2026-12-30T12:00")) {
        plan(reminder("2026-12-30T15:00"))
        until("2026-12-30T15:01")
        val before = desk
        react(reminder("2026-12-30T15:00"), "read") // Nachgemeldet nuetzte es niemandem.
        react(reminder("2026-12-29T15:00"), "done")
        assertEquals(before, desk)
        assertEquals(listOf("c41d09b2@2026-12-30T15:00"), standing())
    }

    @Test fun the_outbox_is_in_the_order_of_the_reactions() = with(Nightstand("2026-12-31T06:00")) {
        plan(alarm("2026-12-31T07:00"), reminder("2026-12-31T06:59"))
        until("2026-12-31T07:01")
        react(alarm("2026-12-31T07:00"), "done")
        now -= 5 // Inzwischen wurde die Uhr nachgestellt.
        react(reminder("2026-12-31T06:59"), "later", "60")
        assertEquals(listOf("later", "done"), desk.outbox.map { it.action })
    }

    /** Wer die App erneuert, hat noch die Datei von vorher. */
    @Test fun a_file_without_the_new_fields_is_still_good() {
        val file = """{"plan":{"rev":7,"epoch":"5f3a9c1e","calls":[{"id":"a1b2c3d4@2026-12-31T07:00","art":"wecker","at":1798696800},
            {"id":"c41d09b2@2026-12-31T06:30","art":"erinnerung","at":1798695000}],"ring_minutes":10},
            "shown":{"a1b2c3d4@2026-12-31T07:00":1798696800,"c41d09b2@2026-12-31T06:30":1798695000},"done":{"c41d09b2@2026-12-31T06:30":1798695060},
            "outbox":[{"id":"c41d09b2@2026-12-31T06:30","action":"done","at":1798695060,"from":1798695000}]}"""
        val now = time("2026-12-31T07:01")
        val desk = Wire.decodeFromString(Desk.serializer(), file).fire(now)
        assertEquals(listOf("a1b2c3d4@2026-12-31T07:00"), desk.ringing(now).map { it.id })
        assertEquals(1 to emptyList<Call>(), desk.outbox.size to desk.notes(now) + desk.wanted())
    }

    // --- Wenn Uhren nicht stimmen

    /** Das Handy geht ein paar Sekunden vor, und die Antwort des Laptops ging verloren. Es soll nicht zweimal klopfen. */
    @Test fun a_few_seconds_are_no_new_time() = with(Nightstand("2026-12-30T12:00")) {
        val dentist = reminder("2026-12-30T15:00")
        plan(dentist)
        until("2026-12-30T15:01")
        react(dentist, "later", "10")
        until("2026-12-30T15:12")
        for (drift in listOf(-4, 4)) plan(dentist.copy(at = time("2026-12-30T15:11") + drift))
        until("2026-12-30T18:00")
        assertEquals(listOf("15:00 Zahnarzt laut", "15:11 Zahnarzt laut"), news())
    }

    @Test fun an_older_time_is_no_new_time_either() = with(Nightstand("2026-12-30T12:00")) {
        val dentist = reminder("2026-12-30T15:00")
        plan(dentist)
        until("2026-12-30T15:01")
        plan(dentist.copy(at = time("2026-12-30T15:05")))
        until("2026-12-30T15:06")
        plan(dentist)
        assertEquals(listOf("15:00 Zahnarzt laut", "15:05 Zahnarzt laut"), news())
    }

    /** Etwa um den Wecker vorher einmal zu hoeren. Am Morgen klingelt er trotzdem. */
    @Test fun whoever_sets_the_clock_forward_and_back_is_still_woken() {
        for (action in listOf("done", "later", "")) with(Nightstand("2026-12-30T15:00")) {
            val (thursday, friday) = alarm("2026-12-31T07:00") to alarm("2027-01-01T07:00")
            plan(thursday, friday)
            set(time("2027-01-01T07:00"))
            react(friday, action, "10")
            assertEquals(listOf("07:00 Zug 0.18"), news())
            set(time("2026-12-30T15:05"))
            assertEquals(listOf(thursday, friday) to emptyList<Reaction>(), desk.wanted() to desk.outbox)
            until("2026-12-31T07:01")
            assertEquals(listOf("07:00 Zug 0.18"), news())
        }
    }

    /** Das Handy ging vor und wird gestellt, kurz nachdem jemand reagiert hat. Vorbei ist der Termin trotzdem. */
    @Test fun a_reaction_still_counts_when_the_clock_goes_back_behind_it() {
        val calls = listOf(alarm("2026-12-31T07:00"), reminder("2026-12-31T07:00"))
        for (call in calls) for (action in listOf("done", "talk", "later")) with(Nightstand("2026-12-31T06:00")) {
            plan(call)
            until("2026-12-31T07:05")
            react(call, action, "10")
            news()
            set(now - 60)
            until("2026-12-31T07:14")
            assertEquals("${call.art} $action", listOf(emptyList(), emptyList(), listOf(action)), listOf(news(), standing(), desk.outbox.map { it.action }))
            until("2026-12-31T07:16")
            assertEquals("${call.art} $action", if (action == "later") 1 else 0, news().size)
        }
    }

    /** Auch „Später“ und danach „Erledigt“ gehoeren zu dem einen Termin, den der Laptop kennt. */
    @Test fun done_after_later_survives_the_clock_too() = with(Nightstand("2026-12-31T06:00")) {
        val train = alarm("2026-12-31T07:00")
        plan(train)
        until("2026-12-31T07:01")
        react(train, "later", "10")
        until("2026-12-31T07:12")
        react(train, "done")
        assertEquals(listOf("07:00 Zug 0.18", "07:11 Zug 0.18"), news())
        set(time("2026-12-31T07:05"))
        until("2026-12-31T09:00")
        assertEquals(listOf(emptyList(), emptyList(), listOf("done")), listOf(news(), standing(), desk.outbox.map { it.action }))
    }

    /** Am Laptop drueckt jemand „Noch 10 Minuten“ und am Handy „Ich bin wach“, ehe dort der neue Stand zu sehen ist. */
    @Test fun a_press_in_the_same_moment_is_not_lost() {
        for ((action, again) in listOf("done" to 0, "later" to 1)) with(Nightstand("2026-12-31T06:00")) {
            val train = alarm("2026-12-31T07:00")
            plan(train)
            until("2026-12-31T07:01")
            plan(train.copy(at = time("2026-12-31T07:20")))
            react(train, action, "10")
            assertEquals(listOf(action), desk.outbox.map { it.action })
            news()
            until("2026-12-31T07:12")
            assertEquals(again, news().size)
        }
    }

    @Test fun a_small_correction_of_the_clock_forgets_nothing() = with(Nightstand("2026-12-31T06:00")) {
        plan(alarm("2026-12-31T07:00"))
        until("2026-12-31T07:00")
        react(alarm("2026-12-31T07:00"), "done")
        news()
        set(now - 25)
        until("2026-12-31T09:00")
        assertEquals(emptyList<String>() to 1, news() to desk.outbox.size)
    }

    // --- Lesen

    @Test fun its_time_is_the_one_it_was_set_for() {
        val london = ZoneId.of("Europe/London")
        val snoozed = alarm("2026-12-31T07:00", at = "2026-12-31T07:10")
        assertEquals(listOf("07:00", "07:00"), listOf(BERLIN, london).map(snoozed::clock))
        val old = Call("af7da68c", "erinnerung", "Zahnarzt", time("2026-12-31T09:05")) // Vor Version 1.6 vergab der PC Kennungen ohne Zeit.
        assertEquals(listOf("09:05", "08:05"), listOf(BERLIN, london).map(old::clock))
    }

    /** Fuer „Laptop nicht erreichbar“. Dort soll stehen, wann es an diesem Handy klingelt, also nach seiner Uhr. */
    @Test fun what_is_set_can_be_read() = with(Nightstand("2026-12-30T22:00")) {
        fun lines(zone: ZoneId = BERLIN) = desk.lines(now, zone)
        assertEquals(emptyList<String>(), lines())
        plan(
            reminder("2027-02-12T09:00", "Reifen wechseln", of = "r5"), reminder("2027-01-06T15:00", of = "r4"), reminder("2027-01-05T15:00", of = "r3"),
            reminder("2027-01-01T19:00", "Blumen gießen", of = "r2"), alarm("2026-12-30T23:30", "", of = "w2"),
            alarm("2026-12-31T07:00"), alarm("2027-01-01T07:00"), alarm("2027-01-02T07:00"),
        )
        assertEquals(
            listOf(
                "Wecker heute um 23:30", "Wecker morgen um 07:00: Zug", "Erinnerung am Freitag um 19:00: Blumen gießen", "Erinnerung am Dienstag um 15:00: Zahnarzt",
                "Erinnerung am 6. Januar um 15:00: Zahnarzt", "Erinnerung am 12. Februar um 09:00: Reifen wechseln",
            ),
            lines(),
        )
        assertEquals("Wecker morgen um 06:00: Zug", lines(ZoneId.of("Europe/London"))[1])
        until("2026-12-31T07:01")
        react(alarm("2026-12-31T07:00"), "later", "10")
        assertEquals("Wecker heute um 07:11: Zug", lines().first()) // Vom taeglichen Wecker steht nur das naechste Mal da.
        react(alarm("2026-12-31T07:00"), "done")
        assertEquals("Wecker morgen um 07:00: Zug", lines().first())
    }

    /** Daran haengt „Gestellte Wecker klingeln trotzdem.“ */
    @Test fun only_an_alarm_still_to_come_is_set() = with(Nightstand("2026-12-31T06:00")) {
        val call = alarm("2026-12-31T07:00")
        plan(reminder("2026-12-31T08:00"))
        assertFalse(desk.alarm)
        plan(call, reminder("2026-12-31T08:00"))
        assertTrue(desk.alarm)
        until("2026-12-31T07:01")
        assertFalse(desk.alarm)
        react(call, "later", "10")
        assertTrue(desk.alarm)
    }

    /** Gezaehlt werden Tage im Kalender, nicht Stunden. */
    @Test fun tomorrow_begins_at_midnight() {
        fun line(now: String, at: String) = Desk(Plan(calls = listOf(alarm(at, "")))).lines(time(now), BERLIN).single()
        assertEquals("Wecker morgen um 00:05", line("2026-12-31T23:59", "2027-01-01T00:05"))
        assertEquals("Wecker heute um 00:05", line("2027-01-01T00:00", "2027-01-01T00:05"))
        assertEquals("Wecker morgen um 23:59", line("2026-12-31T00:01", "2027-01-01T23:59"))
        assertEquals("Wecker morgen um 07:00", line("2027-03-27T23:30", "2027-03-28T07:00")) // In dieser Nacht fehlt eine Stunde.
        assertEquals("Wecker heute um 23:45", line("2027-10-31T00:30", "2027-10-31T23:45")) // Dieser Tag hat 25.
        assertEquals("Wecker am 1. März um 07:00", line("2027-02-10T12:00", "2027-03-01T07:00"))
    }

    // --- Der Zufall

    /** Der Laptop schickt irgendetwas, auch Altes, die Zeit springt, jemand drueckt, das Handy startet neu. Ein paar Dinge gelten immer. */
    @Test fun whatever_happens_some_things_always_hold() {
        val random = Random(10)
        val talking = Shown(Line.ONLINE, "listening", here = true)
        var rang = 0
        repeat(1_000) { round ->
            var latest = time("2026-12-31T06:00")
            var now = latest
            var desk = Desk()
            var place = Place()
            var last: Round? = null
            val plans = mutableListOf(Plan())
            val finished = mutableSetOf<String>()
            val told = mutableMapOf<String, Long>() // Fuer welche Zeit sich ein Termin zuletzt gemeldet hat
            repeat(60) { step ->
                when (random.nextInt(8)) {
                    0 -> {
                        val calls = List(random.nextInt(9)) {
                            val moment = said(time("2026-12-31T00:00") + random.nextLong(6) * DAY + random.nextLong(6, 9) * HOUR, "yyyy-MM-dd'T'HH:mm")
                            val call = if (random.nextBoolean()) alarm(moment, of = "w${random.nextInt(2)}") else reminder(moment, of = "r${random.nextInt(2)}")
                            val later = if (random.nextInt(3) == 0) random.nextLong(600) * 60 else 0
                            val id = if (random.nextInt(9) == 0) "af7da68${random.nextInt(9)}" else call.id
                            call.copy(id = id, at = call.at + later, rung = random.nextInt(4) == 0)
                        }
                        plans += Plan(plans.size.toLong(), calls = calls.distinctBy { it.id }, ringMinutes = random.nextInt(5, 31))
                        desk = desk.accept(plans.last(), now)
                    }
                    1 -> desk = desk.accept(plans.random(random), now)
                    2 -> latest += random.nextLong(1, 12 * HOUR)
                    3 -> latest += random.nextLong(1, 600)
                    4 -> desk.calls().filter { it !in desk.wanted() }.randomOrNull(random)?.let {
                        val action = listOf("done", "talk", "later").random(random)
                        desk = desk.react(it.id, action, listOf("10", "60", "abend").random(random), now, BERLIN)
                        if (action == "later") assertTrue(desk.wanted().any { call -> call.id == it.id && call.at > now }) else finished += it.id
                    }
                    5 -> desk = Wire.decodeFromString(Desk.serializer(), Wire.encodeToString(Desk.serializer(), desk).also { json -> assertTrue(json, "text" in json || desk.plan.calls.isEmpty()) })
                    6 -> {
                        for (call in desk.wanted().filter { it.at <= now + if (it.rung) 30 else 2 }) {
                            assertTrue("${call.id} meldet sich zweimal", call.at > (told[call.id] ?: 0))
                            told[call.id] = call.at
                            rang++
                        }
                        val next = desk.step(desk, now, place, last)
                        desk = next.desk
                        last = next.round
                        assertTrue(desk.wanted().none { it.at <= now + 2 })
                        val again = desk.step(desk, now, place, last)
                        assertEquals(Step(desk, last, emptyMap(), melody = false, news = false), again) // Zweimal nachsehen schadet nichts.
                        assertTrue(desk.lent.isEmpty() || place.shown.carries && desk.notes(now).map { it.id }.containsAll(desk.lent))
                    }
                    7 -> place = Place(listOf(Shown(), talking, talking.copy(muted = true)).random(random))
                }
                now = latest - random.nextLong(20) // Die Uhr wird immer wieder ein wenig nachgestellt.
                val (wanted, ringing, notes) = listOf(desk.wanted(), desk.ringing(now), desk.notes(now)).map { calls -> calls.map { it.id } }
                val open = desk.calls().map { it.id }
                val gone = desk.plan.calls.filter { it.id !in open && it.id !in finished }
                val where = "Runde $round, Schritt $step"
                assertEquals(where, open.sorted(), (wanted + ringing + notes).sorted()) // Jeder offene Termin steht in genau einer Liste.
                assertEquals(where, emptySet<String>(), finished intersect open.toSet())
                assertTrue(where, gone.all { call -> told.keys.any { it > call.id && it.startsWith(call.reminder + "@") } }) // Verschwinden darf sonst nur, was ueberholt ist.
                assertTrue(where, (ringing + notes).containsAll(desk.heard().keys)) // Was sich noch melden soll, war noch nicht zu hoeren.
                assertEquals(where, desk.outbox.size, desk.outbox.distinctBy { it.id }.size)
                assertEquals(where, desk.outbox.sortedBy { it.at }, desk.outbox)
                assertTrue(where, desk.outbox.all { reaction -> desk.plan.calls.any { it.id == reaction.id } })
                assertEquals(where, ringing.isEmpty(), desk.next(now) == null)
                assertTrue(where, desk.next(now)?.let { it > now } != false)
            }
        }
        assertTrue("$rang", rang > 3_000) // Sonst haette der Zufall nichts geprueft.
    }

    /** Die Verbindung kommt und geht, und an beiden Geraeten wird gedrueckt. Am Ende sind sie sich einig, und kein Druck ging verloren. */
    @Test fun in_the_end_phone_and_laptop_agree() {
        val random = Random(11)
        repeat(500) { round ->
            with(Nightstand("2026-12-31T06:00")) {
                var there = (0..5L).flatMap { day -> listOf(alarm("2026-12-31T07:00"), reminder("2026-12-31T07:05"), alarm("2026-12-31T07:00", "Kind", of = "77e0f5aa")).map { call ->
                    val at = call.at + day * DAY
                    call.copy(id = "${call.id.substringBefore('@')}@${said(at, "yyyy-MM-dd'T'HH:mm")}", at = at)
                } }

                /** Was der Laptop fuer offen haelt. Meldet sich eine Wiederholung, sind die aelteren ueberholt (`Shelf.fire`). */
                fun open(): List<Call> {
                    there = there.filter { call -> there.none { it.reminder == call.reminder && it.id > call.id && it.at <= now } }
                    return there
                }
                fun hears(id: String, action: String, at: Long) {
                    there = there.mapNotNull { if (it.id != id) it else if (action == "later") it.copy(at = at + 600) else null }
                }

                val known = mutableSetOf<Reaction>()

                /** Erst spricht das Handy. Reisst die Verbindung dabei ab, bekommt es keinen Plan. */
                fun meet(cut: Boolean) {
                    val sent = desk.outbox
                    val heard = if (cut) sent.take(random.nextInt(sent.size + 1)) else sent
                    heard.forEach { hears(it.id, it.action, it.at) }
                    known += heard
                    if (!cut) plan(*open().toTypedArray())
                    assertEquals("Runde $round", emptyList<Reaction>(), sent.filter { it !in desk.outbox && it !in known })
                }

                meet(cut = false)
                repeat(40) {
                    when (random.nextInt(4)) {
                        0 -> until(now + random.nextLong(1, if (random.nextBoolean()) 12 * HOUR else HOUR / 4))
                        1 -> (desk.ringing(now).take(1) + desk.notes(now)).randomOrNull(random)?.let { react(it, listOf("done", "talk", "later").random(random), "10") }
                        2 -> open().filter { it.at <= now }.randomOrNull(random)?.let { hears(it.id, listOf("done", "later").random(random), now) }
                        3 -> meet(cut = random.nextBoolean())
                    }
                }
                meet(cut = false)
                assertEquals("Runde $round", open().sortedBy { it.id }, desk.calls().sortedBy { it.id })
                assertEquals("Runde $round", emptyList<Reaction>(), desk.outbox)
            }
        }
    }
}
