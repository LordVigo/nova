/** Wer den Ton macht, wenn sich an diesem Handy etwas meldet, und was dem im Weg stehen kann. */
package de.codepopper.nova.core

/** Ist an diesem Handy zu hoeren, was der Laptop ueber das Gespraech schickt? */
val Shown.talks: Boolean get() = here && line == Line.ONLINE && !still

/** Kommt eine Melodie jetzt ueber das Gespraech? Dieselbe Bedingung prueft der Laptop, sonst klingelte es doppelt oder gar nicht. Deshalb zaehlt erst, was er
    schon weiss. Stumm nicht, denn dann liegt das Headset vielleicht auf dem Tisch. */
val Shown.carries: Boolean get() = talks && !muted && !unsettled

/** Faengt der Nutzer gerade an, mit Nova zu reden? Dann ist er wach. Ein Gespraech, das nach einem Abriss von selbst weitergeht, beweist das nicht. */
fun began(before: Shown, now: Shown): Boolean {
    fun asks(shown: Shown) = shown.line == Line.ONLINE && (shown.here || shown.waiting)
    return !before.here && asks(now) && !asks(before)
}

/** So zeigt sich, was sich gerade gemeldet hat. */
enum class Shape {
    /** Mit der Melodie, die Android zum Kanal der Meldung spielt */
    MELODY,

    /** Genauso gut zu sehen, aber ohne Ton, denn der kommt schon woanders her */
    BARE,

    /** Nur in der Liste */
    QUIET,
}

/** Eine Runde des Weckers, der gerade klingelt. `own`: Sie kommt aus dem Handy selbst, nicht ueber das Gespraech. */
data class Round(val call: Call, val turn: Int, val own: Boolean)

/** Wie es um das Handy steht. `mine`: Nova haelt selbst den Gespraechsmodus. Darin machte Android aus der Melodie einen kurzen Piep.
    `silent`: Es ist lautlos oder soll nicht stoeren. Dann spielt und vibriert eine Erinnerung nicht. */
data class Place(val shown: Shown = Shown(), val mine: Boolean = false, val hurdles: Set<Obstacle> = emptySet(), val silent: Boolean = false) {
    /** Ist zu hoeren, wenn eine Erinnerung anklopft oder ein Wecker klingelt? */
    val knocks: Boolean get() = !silent && Obstacle.BLOCKED !in hurdles && Obstacle.SILENCED !in hurdles
    val rings: Boolean get() = Obstacle.VOLUME !in hurdles && Obstacle.UNDISTURBED !in hurdles
}

/** Der neue Stand und was dazu geschieht. `shapes`: Diese Meldungen kommen dazu oder klopfen an. `melody`: Die App spielt den Ton dazu selbst.
    `news`: Etwas war zum ersten Mal hier zu hoeren, das soll der Laptop gleich wissen. */
data class Step(val desk: Desk, val round: Round?, val shapes: Map<String, Shape>, val melody: Boolean, val news: Boolean)

/** Aus diesem Stand ist `next` geworden, durch einen Plan, einen Knopf oder nur durch die Zeit. `last`: die Runde, die bis eben klingelte. */
fun Desk.step(next: Desk, now: Long, place: Place, last: Round?): Step {
    val fired = next.fire(now)
    val notes = fired.notes(now)

    // Im Gespraech spielt der Laptop die Melodie in der naechsten Pause. Endet es vorher oder wird es stumm, muss das Handy sie nachholen.
    val waited = next.wanted().map { it.id }.toSet()
    val due = notes.filter { (it.id in waited || it.id in next.lent && !it.rung) && fired.loud(it, now) }
    val loud = if (place.shown.carries) emptyList() else due
    val lent = if (place.shown.carries) due.filterNot { it.rung } else emptyList()

    // Kommt mehreres zugleich, genuegt eine Melodie: Die zweite braeche die erste ab, und Android spielte sie viel leiser.
    val old = notes(now).map { it.id }.toSet()
    val shapes = notes.filter { it in loud || it.id !in old }
        .associate { it.id to if (it !in loud) Shape.QUIET else if (place.mine || it != loud.first()) Shape.BARE else Shape.MELODY }

    // Nur die erste Runde des Weckers darf ueber das Gespraech kommen: Wer sie dort nicht hoert, muss die zweite hoeren. Endet es mittendrin, faengt das Handy
    // sofort an, und was es anfing, spielt es zu Ende. Wer sich nur stumm schaltet, hoert Nova weiter, falls sie schon klingelt.
    val alarm = fired.ringing(now).firstOrNull()
    val turn = alarm?.turn(now) ?: 0
    val same = last?.takeIf { it.call.id == alarm?.id && it.turn == turn }
    val carried = place.shown.carries || same != null && place.shown.talks && alarm?.rung == true
    val own = turn > 0 || same?.own == true || !carried

    // Beim Wecker entscheidet der Anfang der Runde, ob er zu hoeren war. Danach ist die Melodie bald vorbei.
    val rang = loud.filter { place.knocks }.map { it.id } + listOfNotNull(alarm?.id?.takeIf { own && same?.own != true && place.rings })
    val desk = fired.copy(rang = fired.rang + rang, lent = lent.map { it.id }.toSet())
    return Step(
        desk, alarm?.let { Round(it, turn, own) }, shapes, melody = place.mine && place.knocks && loud.isNotEmpty(),
        news = (desk.heard().entries - heard().entries).isNotEmpty(),
    )
}

/** Was Erinnerungen und Weckern am Handy im Weg stehen kann. Nachgesehen wird in `Hurdles` (:app). Die Saetze liest der Nutzer dort und am Laptop. */
enum class Obstacle(val text: String) {
    /** Benachrichtigungen sind fuer die ganze App aus. */
    BLOCKED(
        "Am Handy sind Novas Benachrichtigungen ausgeschaltet. Erinnerungen bleiben dort aus, und ein Wecker klingelt, ohne sich zu zeigen. " +
            "Erlaube sie in der Nova-App unter „App und Ton“.",
    ),

    /** Der Kanal der Erinnerungen hat keinen Ton. */
    SILENCED("Am Handy kommen Erinnerungen ohne Ton, weil sie dort stumm gestellt sind. Stelle sie in der Nova-App unter „App und Ton“ wieder laut."),

    /** Der Kanal der Wecker ist aus oder unwichtig. */
    HIDDEN(
        "Am Handy ist die Benachrichtigung „Wecker“ ausgeschaltet oder leise gestellt. Er klingelt dort, zeigt sich aber kaum. " +
            "Schalte sie in der Nova-App unter „App und Ton“ wieder ein.",
    ),

    /** Das Recht auf das Vollbild fehlt. */
    SMALL("Ein Wecker klingelt am gesperrten Handy zwar, zeigt sich aber nur klein. Ändere das in der Nova-App unter „App und Ton“ bei „Einrichtung“."),
    VOLUME("Die Weckerlautstärke am Handy steht auf 0. Stelle sie in der Nova-App unter „App und Ton“ höher, sonst bleibt der Wecker dort stumm."),
    UNDISTURBED("„Nicht stören“ lässt am Handy gerade keine Wecker durch. Erlaube sie dort als Ausnahme."),

    /** Akku „Eingeschränkt“ */
    RESTRICTED("Der Akku steht am Handy für Nova auf „Eingeschränkt“. Dann kommen Erinnerungen zu spät oder gar nicht. Stelle ihn auf „Nicht eingeschränkt“."),

    /** Android hat die App lange nicht in Benutzung gesehen. */
    ASLEEP("Android hat Nova am Handy schlafen gelegt. Dann kommen Erinnerungen vielleicht zu spät. Öffne die App dort einmal."),
}

/** Darf Nova gar nichts melden, sind die einzelnen Meldungen gleichgueltig. Sonst schickten vier Saetze den Nutzer viermal los. */
fun problems(found: Set<Obstacle>): List<String> {
    val covered = if (Obstacle.BLOCKED in found) setOf(Obstacle.SILENCED, Obstacle.HIDDEN, Obstacle.SMALL) else emptySet()
    return Obstacle.entries.filter { it in found && it !in covered }.map { it.text }
}
