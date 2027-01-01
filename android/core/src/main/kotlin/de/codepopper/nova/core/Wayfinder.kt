/** Fuehrt Mikrofon und Stimme zum Headset und, wenn es verschwindet, woandershin. */
package de.codepopper.nova.core

/** Kennt kein Android: Geraete und Verbindungen gibt es nur ueber `Road`, deshalb laesst sich alles ohne Headset pruefen. */
class Wayfinder(private val road: Road, private val ear: Ear) {
    /** Was das Handy kann */
    interface Road {
        val now: Long

        /** Worueber sich gerade sprechen laesst */
        fun ways(): List<Way>

        /** Kommt der Ton wirklich dort heraus? null: Das weiss Android gerade selbst nicht. */
        fun reaches(way: Way): Boolean?

        /** Ob es gelingt, zeigt erst `reaches`. `anew`: Die alte Bitte vorher zuruecknehmen */
        fun connect(way: Way, anew: Boolean)

        /** Nach so vielen Millisekunden `look` aufrufen. Ein neuer Wunsch ersetzt den alten, null hebt ihn auf. */
        fun wake(delay: Long?)
        fun note(text: String)
    }

    /** Was daraus fuer das Gespraech folgt */
    interface Ear {
        /** Der Weg steht nicht. Die Stimme wartet so lange, sonst fehlt der Anfang des Satzes. `deaf`: Auch das Mikrofon darf nichts hoeren. */
        fun hold(deaf: Boolean)
        fun resume()

        /** Jemand hat am Headset gedrueckt. */
        fun pressed()

        /** Vielleicht hat jemand am Headset gedrueckt. `pressed`: ziemlich sicher */
        fun doubtful(pressed: Boolean)
    }

    private val key = HeadsetKey()
    private val broken = mutableSetOf<Int>() // Damit kam keine Verbindung zustande.
    private var since = 0L
    private var running = false

    @Volatile var way: Way? = null
        private set

    /** Das Headset ging, und jetzt spricht Nova aus dem Handy. */
    var stranded = false
        private set

    /** Was der Nutzer in „App und Ton“ gewaehlt hat. null: Es gilt die Rangfolge. */
    var pick: Kind? = null
        set(value) {
            field = value
            broken.clear()
            stranded = false
        }

    fun start() {
        running = true
        broken.clear()
        stranded = false
        choose()
    }

    fun stop() {
        running = false
        key.stop()
        way = null
        road.wake(null)
    }

    /** Ein Geraet kam oder ging, oder der Nutzer hat neu gewaehlt. */
    fun choose() {
        if (!running) return // Sonst belegte eine verspaetete Meldung den Ton ausserhalb eines Gespraechs.
        val ways = road.ways()
        val now = way
        if (now != null && ways.none { it.id == now.id }) return perform(key.gone(road.now)) // fuehrt noch einmal hierher
        val best = best(ways, pick, broken) ?: return
        if (best.id == now?.id) return
        way = best
        if (best.kind !in PHONE) stranded = false
        perform(key.route(road.now, best.kind)) // Vor dem Umschalten: Was dabei abreisst, war kein Druck.
        connect(best, anew = false)
    }

    /** Selbst nachsehen, was aus dem Weg geworden ist. Meldungen sind dafuer nur der Anlass: In welcher Reihenfolge sie kommen, sagt Android nirgends zu. */
    fun look() {
        val now = way ?: return
        if (road.ways().none { it.id == now.id }) return choose()
        road.reaches(now)?.let { perform(key.link(road.now, it)) }
        perform(key.tick(road.now))
        road.wake(if (key.next() == null) null else 50)
    }

    fun key(key: HeadsetKey.Key, down: Boolean, trusted: Boolean = true) {
        val now = way ?: return
        perform(this.key.key(road.now, key, down, trusted))
        if (trusted && broken.isNotEmpty() && now.kind in PHONE) { // Wer drueckt, hat das Headset auf. Vielleicht nimmt es inzwischen wieder an.
            broken.clear()
            choose()
        }
    }

    fun ring(on: Boolean) {
        key.ring(road.now, on)
        look()
    }

    /** Jemand hat das Mikrofon selbst geschaltet. Dann zaehlt nicht mehr, was gerade am Headset geschah. */
    fun forget() = key.forget()

    private fun connect(way: Way, anew: Boolean) {
        since = road.now
        road.connect(way, anew)
        look()
    }

    private fun perform(acts: List<HeadsetKey.Act>): Unit = acts.forEach { act ->
        val name = way?.name.orEmpty()
        when (act) {
            is HeadsetKey.Act.Hold -> {
                if (act.deaf) road.note("Tonweg verloren: $name")
                ear.hold(act.deaf)
            }
            HeadsetKey.Act.Resume -> {
                val doubt = if (way?.let(road::reaches) == true) "" else ", von Android nicht bestätigt"
                road.note("Ton über $name (${way?.kind}) nach ${road.now - since} ms$doubt")
                ear.resume()
            }
            is HeadsetKey.Act.Open -> {
                road.note("$name: Verbindung öffnen, Versuch ${act.attempt}")
                way?.let { connect(it, anew = act.attempt > 1) }
            }
            HeadsetKey.Act.Toggle -> {
                road.note("Am Headset gedrückt")
                ear.pressed()
            }
            is HeadsetKey.Act.Mute -> {
                road.note("Vielleicht am Headset gedrückt, im Zweifel stumm")
                ear.doubtful(act.pressed)
            }
            is HeadsetKey.Act.Leave -> {
                road.note(if (act.refused) "Mit $name kam keine Verbindung zustande." else "$name ist weg.")
                if (act.refused) way?.let { broken += it.id } // Kommt es wieder, hat es eine neue Kennung.
                if (way?.kind !in PHONE) stranded = true
                way = null
                choose()
            }
        }
    }

    private companion object {
        val PHONE = setOf(Kind.SPEAKER, Kind.EARPIECE)
    }
}
