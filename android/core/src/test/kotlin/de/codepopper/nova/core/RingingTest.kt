/** Prueft, wer den Ton macht, wenn sich etwas meldet, und was der Nutzer zu Hindernissen liest. */
package de.codepopper.nova.core

import kotlin.random.Random
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

private const val NOW = 1_798_639_200L

class RingingTest {
    private val talking = Shown(Line.ONLINE, "listening", here = true)
    private val muted = talking.copy(muted = true)

    /** So kann dem Laptop der Ton an diesem Handy verloren gehen, auch ohne Zutun des Nutzers. */
    private val ends = mapOf(
        "zu Ende" to Shown(Line.ONLINE), "anderswo" to Shown(Line.ONLINE, "listening", holder = "Laptop"), "abgerissen" to talking.copy(line = Line.CONNECTING),
        "von einer anderen App genommen" to muted.copy(still = true),
    )

    private fun reminder(name: String, at: Long = NOW) = Call("$name@2026-12-30T15:00", "erinnerung", name, at)
    private fun alarm(name: String, at: Long = NOW) = Call("$name@2026-12-30T15:00", "wecker", name, at)

    /** Diese Termine sind gestellt, und jetzt sieht die App auf die Uhr. */
    private fun step(vararg calls: Call, shown: Shown = Shown(), mine: Boolean = false, hurdles: Set<Obstacle> = emptySet(), silent: Boolean = false): Step {
        val desk = Desk(Plan(calls = calls.toList()))
        return desk.step(desk, NOW, Place(shown, mine, hurdles, silent), null)
    }

    private fun shapes(step: Step) = step.shapes.mapKeys { it.key.substringBefore('@') }
    private fun heard(desk: Desk) = desk.heard().mapKeys { it.key.substringBefore('@') }

    /** Um 15 Uhr werden sie faellig, und der Nutzer redet schon hier mit Nova. */
    private fun during(shown: Shown, vararg calls: Call) = Nightstand("2026-12-30T14:59").apply {
        plan(*calls)
        at(Place(shown, mine = true))
        until(NOW)
    }

    // --- Ueber das Gespraech oder selbst

    /** Dieselbe Bedingung prueft `Bell` am Laptop. Passen beide nicht zusammen, klingelt es doppelt oder gar nicht. */
    @Test fun the_melody_comes_through_the_talk_only_where_someone_can_hear_it() {
        assertTrue(talking.carries)
        val elsewhere = Shown(Line.ONLINE, "listening", holder = "Laptop")
        for (deaf in listOf(Shown(), Shown(Line.ONLINE), elsewhere, Shown(Line.ONLINE, waiting = true))) assertFalse("$deaf", deaf.carries)
        assertFalse(muted.carries) // Das Headset liegt vielleicht auf dem Tisch.
        for (deaf in listOf(talking.copy(still = true), talking.copy(unsettled = true))) assertFalse("$deaf", deaf.carries)
        for (line in Line.entries - Line.ONLINE) assertFalse("$line", talking.copy(line = line).carries)
    }

    /** Wer ihn im Gespraech nicht hoert, muss die zweite Runde hoeren. */
    @Test fun from_the_second_round_the_phone_rings_itself() {
        with(during(talking, alarm("Zug"))) {
            until(NOW + 370)
            assertEquals(listOf("15:03 Zug 0.18", "15:06 Zug 0.45"), news())
        }
        for (shown in ends.values + muted) for (rung in listOf(false, true)) { // Vielleicht klingelt der Laptop schon, aber nicht hier.
            assertEquals("$shown", listOf("15:00 Zug 0.18"), during(shown, alarm("Zug").copy(rung = rung)).news())
        }
    }

    /** Sonst schwiege der Wecker bis zur naechsten Runde, drei Minuten lang. */
    @Test fun when_the_talk_is_gone_the_alarm_goes_on_at_once() {
        for ((way, shown) in ends) for (quiet in listOf(false, true)) with(during(talking, alarm("Zug"))) {
            plan(alarm("Zug").copy(rung = true))
            until(NOW + 40)
            if (quiet) at(Place(muted))
            assertEquals(way, emptyList<String>(), news())
            at(Place(shown))
            assertEquals(way, listOf("15:00 Zug 0.18"), news())
            at(Place(talking)) // Es ist wieder da, aber diese Runde bleibt beim Handy.
            assertTrue(way, round!!.own)
            until(NOW + 200)
            assertEquals(way, listOf("15:03 Zug 0.18"), news())
        }
    }

    /** Stumm heisst nur, dass Nova den Nutzer nicht hoert. Der Laptop spielt diese Runde zu Ende. */
    @Test fun whoever_only_mutes_still_hears_the_first_round() = with(during(talking, alarm("Zug"))) {
        plan(alarm("Zug").copy(rung = true))
        until(NOW + 40)
        at(Place(muted))
        assertEquals(emptyList<String>(), news())
        until(NOW + 180)
        assertEquals(listOf("15:03 Zug 0.18"), news())
    }

    /** Die Uhr des Laptops geht ein wenig nach. Ist hier inzwischen stumm, faengt er im Gespraech gar nicht erst an. */
    @Test fun whoever_mutes_before_the_laptop_rings_hears_the_phone() = with(during(talking, alarm("Zug"))) {
        until(NOW + 3)
        at(Place(muted))
        assertEquals(listOf("15:00 Zug 0.18"), news())
    }

    @Test fun a_round_that_began_at_the_phone_stays_there() = with(during(muted, alarm("Zug"))) {
        at(Place(talking))
        assertTrue(round!!.own)
    }

    /** „Noch 10 Minuten“ oder „Ich bin wach“ beim ersten von zweien: Danach zaehlt, was dann gilt. */
    @Test fun every_first_round_is_decided_anew() {
        val (train, child) = alarm("Zug") to alarm("Kind")
        with(during(muted, train)) {
            react(train, "later", "10")
            at(Place(talking))
            until(NOW + 600)
            assertFalse(round!!.own)
        }
        for ((shown, own) in listOf(talking to false, muted to true)) with(during(talking, train, child)) {
            until(NOW + 60)
            at(Place(shown))
            react(train, "done")
            assertEquals(Round(child, 0, own), round)
        }
    }

    @Test fun an_alarm_survives_the_end_of_the_app() = with(during(talking, alarm("Zug"))) {
        restart("2026-12-30T15:01")
        assertEquals(listOf("15:01 Zug 0.18"), news())
    }

    // --- Wer redet, ist wach

    @Test fun whoever_begins_to_talk_is_awake() {
        val ready = Shown(Line.ONLINE)
        val asked = ready.copy(waiting = true)
        assertTrue(began(ready, asked)) // Knopf oder Seitentaste
        assertTrue(began(ready, talking)) // Auf der Seite. Dort sagt es niemand vorher an.
        assertTrue(began(Shown(Line.ONLINE, "listening", holder = "Laptop"), talking)) // Hierher geholt
        assertTrue(began(Shown(Line.CONNECTING, waiting = true), asked)) // Der Laptop war beim Druck noch nicht da.
        assertTrue(began(Shown(Line.CONNECTING, waiting = true), talking))
        assertFalse(began(asked, talking)) // Das ist derselbe Druck. Inzwischen klingelt vielleicht erst der Wecker.
    }

    @Test fun nobody_is_awake_only_because_something_changed() {
        val lost = talking.copy(line = Line.CONNECTING)
        assertFalse(began(lost, talking)) // Ein Gespraech, das ueber Nacht auf den Laptop gewartet hat, geht von selbst weiter.
        assertFalse(began(lost.copy(muted = true, waiting = true), talking))
        assertFalse(began(talking, talking.copy(muted = true)))
        assertFalse(began(Shown(Line.CONNECTING), Shown(Line.ONLINE)))
        assertFalse(began(Shown(Line.AWAY), Shown(Line.CONNECTING, waiting = true))) // Noch antwortet niemand, und in der Stille schliefe man wieder ein.
        assertFalse(began(talking, Shown(Line.ONLINE)))
    }

    // --- Eine Erinnerung klopft an

    @Test fun a_reminder_knocks_with_its_melody() {
        val step = step(reminder("Zahnarzt"))
        assertEquals(mapOf(reminder("Zahnarzt").id to Shape.MELODY) to false, step.shapes to step.melody)
    }

    /** Android spielte die zweite Melodie viel leiser und schnitte die erste dafuer ab. */
    @Test fun one_melody_is_enough_for_several() {
        val step = step(reminder("Tabletten", NOW - 60), reminder("Zahnarzt"), reminder("Müll"))
        assertEquals(mapOf("Tabletten" to Shape.MELODY, "Zahnarzt" to Shape.BARE, "Müll" to Shape.BARE), shapes(step))
    }

    @Test fun what_comes_much_too_late_makes_no_sound() {
        val step = step(reminder("Gestern", NOW - 86_400), reminder("Eben", NOW - 900), alarm("Verschlafen", NOW - 7_200))
        assertEquals(mapOf("Gestern" to Shape.QUIET, "Verschlafen" to Shape.QUIET, "Eben" to Shape.MELODY), shapes(step))
    }

    @Test fun only_what_is_new_knocks() {
        val before = Desk(Plan(calls = listOf(reminder("Alt", NOW - 60), reminder("Neu")))).fire(NOW - 60)
        val after = before.step(before, NOW, Place(), null)
        assertEquals(mapOf("Neu" to Shape.MELODY), shapes(after))
        assertEquals(emptyMap<String, Shape>(), after.desk.step(after.desk, NOW, Place(), null).shapes)
    }

    /** Am Laptop hat jemand „Noch 10 Minuten“ gedrueckt, und am Handy blieb die alte Meldung stehen. Ob Android dazu einen Ton macht, entscheidet `Notices`. */
    @Test fun a_new_time_knocks_over_the_old_note() {
        val old = Desk(Plan(calls = listOf(reminder("Zahnarzt", NOW - 840)))).fire(NOW - 840)
        val moved = old.accept(Plan(calls = listOf(reminder("Zahnarzt", NOW - 120))), NOW) // Bis eben fehlte die Verbindung.
        assertEquals(mapOf("Zahnarzt" to Shape.MELODY), shapes(old.step(moved, NOW, Place(), null)))
    }

    /** Er klingelt, dafuer ist der Dienst da. */
    @Test fun an_alarm_does_not_knock() = assertEquals(mapOf("Zahnarzt" to Shape.MELODY), shapes(step(alarm("Zug"), reminder("Zahnarzt"))))

    /** Im Gespraechsmodus machte Android aus der Melodie einen kurzen Piep. */
    @Test fun in_a_silent_talk_nova_plays_the_melody_herself() {
        for (deaf in listOf(muted, talking.copy(line = Line.AWAY))) {
            val step = step(reminder("Zahnarzt"), reminder("Müll"), shown = deaf, mine = true)
            assertEquals(mapOf("Zahnarzt" to Shape.BARE, "Müll" to Shape.BARE) to true, shapes(step) to step.melody)
        }
        val late = step(reminder("Gestern", NOW - 86_400), shown = muted, mine = true)
        assertEquals(mapOf("Gestern" to Shape.QUIET) to false, shapes(late) to late.melody)
    }

    /** Nach denselben Regeln, nach denen Android sonst den Kanal spielt */
    @Test fun nova_plays_no_melody_where_android_would_not() {
        fun melody(vararg hurdles: Obstacle, silent: Boolean = false) =
            step(reminder("Zahnarzt"), shown = muted, mine = true, hurdles = setOf(*hurdles), silent = silent).melody
        assertTrue(melody(Obstacle.VOLUME, Obstacle.HIDDEN))
        assertEquals(listOf(false, false, false), listOf(melody(Obstacle.BLOCKED), melody(Obstacle.SILENCED), melody(silent = true)))
    }

    /** Beim Telefonieren gehoert der Ton nicht Nova, auch wenn ihr Gespraech so lange wartet. Der kurze Piep von Android ist dann genau richtig. */
    @Test fun during_a_phone_call_android_decides() {
        val step = step(reminder("Zahnarzt"), shown = muted, mine = false)
        assertEquals(mapOf("Zahnarzt" to Shape.MELODY) to false, shapes(step) to step.melody)
    }

    // --- Eine Erinnerung im Gespraech

    @Test fun in_an_open_talk_the_melody_comes_from_the_laptop() {
        val step = step(reminder("Zahnarzt"), shown = talking, mine = true)
        assertEquals(mapOf("Zahnarzt" to Shape.QUIET) to false, shapes(step) to step.melody)
    }

    /** Der Laptop wartet auf eine Pause. Kommt vorher das Ende, meldet sie sich sonst nirgends. */
    @Test fun what_the_talk_did_not_say_the_phone_says_itself() {
        for ((way, shown) in ends + ("stumm" to muted)) with(during(talking, reminder("Zahnarzt"))) {
            assertEquals(way, listOf("15:00 Zahnarzt still"), news())
            plan(reminder("Zahnarzt"), reminder("Müll", NOW + 86_400)) // Ein neuer Stand aus einem anderen Grund
            until(NOW + 8)
            assertEquals(way, emptyList<String>(), news())
            at(Place(shown))
            assertEquals(way, listOf("15:00 Zahnarzt laut"), news())
            at(Place(talking))
            at(Place(shown))
            assertEquals(way, emptyList<String>(), news()) // Einmal genuegt.
        }
    }

    /** Klopft der Laptop an, sagt es sein Plan. */
    @Test fun what_the_laptop_has_said_is_not_said_again() {
        val said = reminder("Zahnarzt").copy(rung = true)
        for (shown in ends.values + muted) with(during(talking, reminder("Zahnarzt"))) {
            plan(said)
            at(Place(shown))
            assertEquals(listOf("15:00 Zahnarzt still"), news())
        }
        val held = step(reminder("Zahnarzt"), shown = talking).desk // Der Plan und das Ende kommen im selben Augenblick.
        assertEquals(emptyMap<String, Shape>(), held.step(held.accept(Plan(calls = listOf(said)), NOW + 8), NOW + 8, Place(), null).shapes)
        assertEquals(listOf("15:00 Zahnarzt laut"), during(Shown(Line.ONLINE), said).news()) // Ohne Gespraech melden sich beide.
    }

    /** Dann geht seine Uhr ein wenig vor. Wartete das Handy auf seine eigene, hinge der Ton daran, ob das Gespraech ein paar Sekunden spaeter noch laeuft. */
    @Test fun when_the_laptop_is_first_it_is_time_here_too() {
        val (dentist, train) = reminder("Zahnarzt") to alarm("Zug")
        for ((shown, sounds) in listOf(Shown(Line.ONLINE) to listOf("14:59 Zahnarzt laut", "14:59 Zug 0.18"), talking to listOf("14:59 Zahnarzt still"))) {
            with(Nightstand("2026-12-30T14:59")) {
                plan(dentist, train)
                at(Place(shown))
                until(NOW - 40)
                plan(dentist.copy(rung = true), train.copy(rung = true))
                assertEquals(emptyList<String>(), news()) // So weit gehen Uhren nicht auseinander. Wem er dann nachginge, ist nicht zu sagen.
                until(NOW - 8)
                plan(dentist.copy(rung = true), train.copy(rung = true))
                assertEquals(sounds, news())
                react(train, "done")
                at(Place(if (shown.carries) Shown(Line.ONLINE) else talking))
                until(NOW + 900)
                assertEquals(emptyList<String>(), news())
            }
        }
    }

    /** Er meldete sich, waehrend das Gespraech gerade abgerissen war, und seine Uhr geht vor. Zu hoeren war das nur bei ihm. */
    @Test fun what_the_laptop_said_before_the_talk_stood_is_said_here_too() {
        val calls = arrayOf(reminder("Zahnarzt"), alarm("Zug"))
        with(Nightstand("2026-12-30T14:59")) {
            plan(*calls)
            at(Place(talking))
            until(NOW - 6)
            at(Place(talking.copy(line = Line.CONNECTING)))
            until(NOW - 5)
            at(Place(talking.copy(unsettled = true)))
            plan(*calls.map { it.copy(rung = true) }.toTypedArray())
            at(Place(talking))
            until(NOW + 170)
            assertEquals(listOf("14:59 Zahnarzt laut", "14:59 Zug 0.18"), news())
        }
    }

    /** Dass er es schon gemeldet hat, gilt fuer die Zeit, die er kennt. */
    @Test fun a_later_he_does_not_know_yet_is_still_to_be_said() = with(during(talking, reminder("Zahnarzt").copy(rung = true))) {
        react(reminder("Zahnarzt"), "later", "10")
        until(NOW + 605)
        assertEquals(listOf("15:00 Zahnarzt still", "15:10 Zahnarzt still"), news())
        at(Place())
        assertEquals(listOf("15:10 Zahnarzt laut"), news())
    }

    @Test fun a_very_long_answer_makes_it_too_late() {
        for ((wait, sound) in listOf(900L to listOf("15:15 Zahnarzt laut"), 901L to emptyList())) with(during(talking, reminder("Zahnarzt"))) {
            news()
            until(NOW + wait)
            at(Place())
            assertEquals(sound, news())
        }
    }

    @Test fun whoever_has_reacted_does_not_hear_it_afterwards() {
        val dentist = reminder("Zahnarzt")
        for (action in listOf("done", "later")) with(during(talking, dentist)) {
            until(NOW + 60)
            react(dentist, action, "10")
            at(Place())
            assertEquals(listOf("15:00 Zahnarzt still"), news())
            until(NOW + 1_000)
            assertEquals(if (action == "later") listOf("15:11 Zahnarzt laut") else emptyList(), news())
        }
    }

    @Test fun the_end_of_the_app_is_an_end_of_the_talk_too() {
        for ((moment, sound) in listOf("15:14" to listOf("15:14 Zahnarzt laut"), "15:16" to emptyList())) with(during(talking, reminder("Zahnarzt"))) {
            news()
            restart("2026-12-30T$moment")
            assertEquals(sound, news())
        }
    }

    /** Gleich nach dem Ende haelt Nova den Gespraechsmodus noch. */
    @Test fun several_left_over_share_one_melody() {
        val held = step(reminder("Tabletten"), reminder("Zahnarzt"), shown = talking, mine = true).desk
        val (soon, later) = listOf(true, false).map { held.step(held, NOW + 8, Place(mine = it), null) }
        assertEquals(mapOf("Tabletten" to Shape.BARE, "Zahnarzt" to Shape.BARE) to true, shapes(soon) to soon.melody)
        assertEquals(mapOf("Tabletten" to Shape.MELODY, "Zahnarzt" to Shape.BARE) to false, shapes(later) to later.melody)
    }

    /** Der Laptop haelt sich an seine Haelfte: Er wartet auf eine Pause, spielt es dann ueber das Gespraech, sagt es im Plan und laesst aus, was hier schon zu
        hoeren war. Wie das Gespraech auch kommt und geht, wer dieses Handy hat, hoert jede Erinnerung genau einmal. */
    @Test fun every_reminder_is_heard_exactly_once() {
        val random = Random(12)
        repeat(2_000) { round ->
            var calls = List(3) { reminder("$it", NOW + random.nextLong(100)) }
            val pauses = calls.associate { it.id to it.at + random.nextLong(60) }
            val heard = mutableListOf<String>()
            var shown = talking
            with(Nightstand("2026-12-30T14:59")) {
                plan(*calls.toTypedArray())
                at(Place(shown, mine = true))
                for (second in 0..200L) {
                    until(NOW + second)
                    if (random.nextInt(25) == 0) {
                        shown = (ends.values + muted + talking).random(random)
                        at(Place(shown, mine = shown.here))
                    }
                    val now = calls.filter { !it.rung && pauses.getValue(it.id) <= NOW + second }
                    if (shown.carries) heard += now.filter { it.id !in desk.heard() }.map { it.text }
                    calls = calls.map { if (it in now) it.copy(rung = true) else it }
                    if (shown.line == Line.ONLINE && random.nextInt(10) == 0 || shown.carries && now.isNotEmpty()) plan(*calls.toTypedArray())
                }
                heard += news().filter { it.endsWith("laut") }.map { it.split(" ")[1] }
                assertEquals("Runde $round", listOf("0", "1", "2"), heard.sorted())
            }
        }
    }

    // --- Was hier zu hoeren war. Der Laptop holt nur nach, was hier nicht steht.

    @Test fun what_the_phone_said_itself_was_heard() {
        val calls = arrayOf(reminder("Tabletten"), reminder("Zahnarzt"), alarm("Zug"))
        val all = mapOf("Tabletten" to NOW, "Zahnarzt" to NOW, "Zug" to NOW)
        assertEquals(all, heard(step(*calls).desk))
        assertEquals(all, heard(step(*calls, shown = muted, mine = true).desk))
        assertEquals(emptyMap<String, Long>(), heard(step(*calls, shown = talking, mine = true).desk))
        with(during(talking, *calls)) {
            until(NOW + 180) // Die zweite Runde
            assertEquals(mapOf("Zug" to NOW), heard(desk))
            at(Place())
            assertEquals(all, heard(desk))
        }
    }

    /** Das Handy war aus. Was danach nur still in der Liste steht, hat niemand gehoert. */
    @Test fun what_only_appears_was_not_heard() {
        val moments = mapOf("15:15" to setOf("Zahnarzt", "Zug"), "15:29" to setOf("Zug"), "15:30" to emptySet())
        for ((moment, names) in moments) with(Nightstand("2026-12-30T14:59")) {
            plan(reminder("Zahnarzt"), alarm("Zug"))
            restart("2026-12-30T$moment")
            assertEquals(moment, names to 2, heard(desk).keys to desk.ringing(now).size + standing().size)
        }
    }

    @Test fun behind_an_obstacle_nothing_was_heard() {
        fun heard(vararg hurdles: Obstacle, silent: Boolean = false) =
            heard(step(reminder("Zahnarzt"), alarm("Zug"), hurdles = setOf(*hurdles), silent = silent).desk).keys
        for (one in listOf(Obstacle.BLOCKED, Obstacle.SILENCED)) assertEquals("$one", setOf("Zug"), heard(one))
        assertEquals(setOf("Zug"), heard(silent = true))
        for (one in listOf(Obstacle.VOLUME, Obstacle.UNDISTURBED)) assertEquals("$one", setOf("Zahnarzt"), heard(one))
        for (one in listOf(Obstacle.HIDDEN, Obstacle.SMALL, Obstacle.RESTRICTED, Obstacle.ASLEEP)) assertEquals("$one", setOf("Zahnarzt", "Zug"), heard(one))
    }

    /** Ein Wecker hat viele Runden. Eine davon zu hoeren genuegt. */
    @Test fun an_alarm_turned_up_later_was_heard_after_all() = with(Nightstand("2026-12-30T14:59")) {
        plan(alarm("Zug"))
        at(Place(hurdles = setOf(Obstacle.VOLUME)))
        until(NOW + 170)
        at(Place()) // Die Melodie dieser Runde ist laengst vorbei.
        assertEquals(emptyMap<String, Long>(), heard(desk))
        until(NOW + 1_900)
        assertEquals(mapOf("Zug" to NOW) to 1, heard(desk) to standing().size) // Auch „ohne Reaktion“
    }

    /** Verschoben, erledigt oder ueberholt gehoert nicht dazu. Nach „Später“ zaehlt die neue Zeit, und zwar erst, wenn es sich wieder gemeldet hat. */
    @Test fun only_what_is_still_open_counts_as_heard() = with(Nightstand("2026-12-30T14:59")) {
        val (dentist, train) = reminder("Zahnarzt") to alarm("Zug")
        plan(dentist, train)
        until(NOW + 60)
        assertEquals(mapOf("Zahnarzt" to NOW, "Zug" to NOW), heard(desk))
        react(train, "later", "10")
        assertEquals(mapOf("Zahnarzt" to NOW), heard(desk))
        plan(dentist.copy(at = NOW + 1_200), train) // Dieses Mal am Laptop verschoben
        assertEquals(emptyMap<String, Long>(), heard(desk))
        until(NOW + 1_201)
        assertEquals(mapOf("Zahnarzt" to NOW + 1_200, "Zug" to NOW + 660), heard(desk))
        restart("2026-12-30T15:21")
        assertEquals(mapOf("Zahnarzt" to NOW + 1_200, "Zug" to NOW + 660), heard(desk))
        val tomorrow = Call("Zug@2026-12-31T15:00", "wecker", "Zug", NOW + 86_400)
        plan(dentist.copy(at = NOW + 1_200), train, tomorrow)
        react(dentist, "done")
        until(tomorrow.at)
        assertEquals(mapOf(tomorrow.id to tomorrow.at), desk.heard())
    }

    /** Vorher klopfte es hier selbst an, zur neuen Zeit ueberlaesst es das Handy dem Gespraech. Reisst das ab, muss es der Laptop nachholen. */
    @Test fun a_new_time_was_not_heard_only_because_the_old_one_was() = with(Nightstand("2026-12-30T14:59")) {
        val dentist = reminder("Zahnarzt")
        plan(dentist)
        until(NOW + 60)
        assertEquals(mapOf("Zahnarzt" to NOW), heard(desk))
        react(dentist, "later", "10")
        plan(dentist.copy(at = NOW + 660))
        at(Place(talking))
        until(NOW + 661)
        assertEquals(listOf("15:00 Zahnarzt laut", "15:11 Zahnarzt still"), news())
        assertEquals(emptyMap<String, Long>(), heard(desk))
    }

    /** Mit einem weiteren `armed`. Was wegfaellt, hat der Laptop selbst entschieden oder schon erfahren. */
    @Test fun the_laptop_learns_at_once_that_something_was_heard() = with(Nightstand("2026-12-30T14:59")) {
        val (dentist, train) = reminder("Zahnarzt") to alarm("Zug", NOW + 60)
        plan(dentist, train)
        assertEquals(0, told)
        until(NOW)
        assertEquals(1, told)
        until(NOW + 300) // Der Wecker, einmal fuer alle Runden
        assertEquals(2, told)
        react(train, "later", "10")
        assertEquals(2, told)
        until(NOW + 950) // Zu einer neuen Zeit
        assertEquals(3, told)
        restart("2026-12-30T15:17")
        assertEquals(3, told)
        plan(dentist.copy(at = NOW + 900), train) // Am Laptop verschoben, und bis eben fehlte die Verbindung.
        assertEquals(4, told)
        react(dentist, "done")
        assertEquals(4, told)
    }

    // --- Was im Weg steht

    @Test fun every_obstacle_says_what_to_do() {
        assertEquals(emptyList<String>(), problems(emptySet()))
        val texts = Obstacle.entries.map { problems(setOf(it)).single() }
        assertEquals(texts.size, texts.toSet().size)
        for (text in texts) {
            assertTrue(text, text.endsWith(".") && text.count { it == '.' } >= 2) // Was ist, und was hilft.
            assertTrue(text, "Handy" in text) // Der Satz steht auch am Laptop.
        }
    }

    /** Vier Saetze ueber dieselbe Ursache schickten den Nutzer viermal los. */
    @Test fun a_phone_that_may_not_say_anything_has_one_problem() {
        val all = problems(Obstacle.entries.toSet())
        assertTrue(Obstacle.BLOCKED.text in all && Obstacle.VOLUME.text in all && Obstacle.UNDISTURBED.text in all)
        for (small in listOf(Obstacle.SILENCED, Obstacle.HIDDEN, Obstacle.SMALL)) assertFalse("$small", small.text in all)
        val two = problems(setOf(Obstacle.VOLUME, Obstacle.HIDDEN))
        assertEquals(listOf(Obstacle.HIDDEN.text, Obstacle.VOLUME.text), two) // Immer in derselben Reihenfolge, sonst saehe es neu aus.
    }
}
