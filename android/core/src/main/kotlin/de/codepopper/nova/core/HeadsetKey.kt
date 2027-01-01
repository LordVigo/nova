/** Erkennt, ob am Headset jemand gedrueckt hat, und wann eine Verbindung dorthin verloren ist. */
package de.codepopper.nova.core

/** Ein Druck kommt auf zwei Wegen an: als Medientaste, oder das Headset „legt auf“. Dann reisst die Gespraechsverbindung ab, und genauso sieht es aus, wenn es
    ausgeht, in die Huelle kommt oder das Handy klingelt. Deshalb zaehlt ein Abriss erst als Druck, wenn die Verbindung wieder steht. Im Zweifel ist das Mikrofon
    danach stumm und nie offen. Kennt kein Android, jede Zeit kommt als Parameter in Millisekunden. Die Zahlen sind geschaetzt, nicht gemessen. */
class HeadsetKey {
    enum class Key { PLAY, PAUSE, PLAY_PAUSE, HOOK }

    sealed interface Act {
        /** Jemand hat gedrueckt. */
        data object Toggle : Act

        /** Vielleicht hat jemand gedrueckt. `pressed`: ziemlich sicher */
        data class Mute(val pressed: Boolean) : Act

        /** Der Weg steht nicht, die Stimme muss warten. `deaf`: Android ist auf das Handy selbst ausgewichen, dort darf auch das Mikrofon nichts hoeren. */
        data class Hold(val deaf: Boolean) : Act

        /** Der Weg steht. */
        data object Resume : Act

        /** Noch einmal verbinden */
        data class Open(val attempt: Int) : Act

        /** Das Geraet ist weg, oder es nimmt keine Verbindung an (`refused`). */
        data class Leave(val refused: Boolean) : Act
    }

    private enum class State { NONE, OPENING, OPEN, LOST }

    private var state = State.NONE
    private var kind = Kind.SPEAKER
    private var since = 0L // Beginn des laufenden Wartens
    private var openedAt = NEVER
    private var lostAt = NEVER
    private var toggledAt = NEVER
    private var guessed = false // Der letzte Druck war nur aus einem Abriss geschlossen.
    private var rangAt = NEVER // Da hoerte es auf zu klingeln.
    private var fails = 0 // vergebliche Versuche in Folge
    private var met = false // Dieser Weg stand schon einmal.
    private var assumed = false // Android hat ihn nie bestaetigt. Dann sagt auch ein „nein“ nichts.
    private var back = false // Waehrend der Bedenkzeit kam die Verbindung von selbst wieder.
    private var pending = false // Der Abriss war vermutlich ein Druck.
    private var ringing = false
    private var held: Key? = null

    /** Vor jeder eigenen Wahl: Was danach abreisst, war kein Druck. */
    fun route(now: Long, to: Kind): List<Act> {
        if (state == State.OPEN) lostAt = now
        reset(State.OPENING)
        kind = to
        since = now
        return listOf(Act.Hold(deaf = false))
    }

    /** Das Gespraech ist zu Ende. */
    fun stop() {
        reset(State.NONE)
        lostAt = NEVER
        toggledAt = NEVER
        rangAt = NEVER
        ringing = false
        held = null
    }

    /** Kommt der Ton dort heraus, wo er soll? */
    fun link(now: Long, up: Boolean): List<Act> = when {
        state == State.OPENING && up -> {
            openedAt = now
            opened(now)
        }
        state == State.OPEN && up -> {
            assumed = false
            emptyList()
        }
        state == State.OPEN && !assumed -> {
            val refused = kind.wireless && now - openedAt < SETTLE
            fails = if (refused) fails + 1 else 0
            pending = kind == Kind.BLUETOOTH && !refused && !ringing && now - rangAt >= RANG && now - toggledAt >= MERGE
            lose(now)
        }
        state == State.LOST && up && !back -> {
            back = true
            openedAt = now
            emptyList()
        }
        state == State.LOST && !up && back -> {
            fails++
            lose(now)
        }
        else -> emptyList()
    }

    /** Das Geraet gibt es nicht mehr. */
    fun gone(now: Long): List<Act> =
        if (state == State.NONE) emptyList() else leave(refused = false, doubtful = kind.wireless && now - toggledAt < if (guessed) LONG_DOUBT else DOUBT)

    /** Klingelt das Handy oder telefoniert jemand, beendet Bluetooth jede andere Gespraechsverbindung und laesst so lange keine neue zu. */
    fun ring(now: Long, on: Boolean) {
        if (on == ringing) return
        ringing = on
        if (on) {
            pending = false
        } else {
            since = now
            rangAt = now
        }
    }

    /** Jemand hat das Mikrofon selbst geschaltet. */
    fun forget() {
        pending = false
    }

    /** Manche Headsets melden nur das Druecken, andere nur das Loslassen. `trusted`: Die Taste kommt vom Headset. Schicken darf sie jede App, etwa ein
        Einschlaf-Timer. Davon geht das Mikrofon hoechstens zu, und der naechste Druck am Headset zaehlt wie immer. */
    fun key(now: Long, key: Key, down: Boolean = true, trusted: Boolean = true): List<Act> {
        if (!trusted) return if (down && !pending && now - toggledAt >= MERGE) listOf(Act.Mute(pressed = false)) else emptyList()
        val released = !down && held == key
        held = key.takeIf { down }
        val echo = key == Key.PLAY && now - lostAt < ECHO
        if (released || echo || pending || now - toggledAt < MERGE) return emptyList()
        toggledAt = now
        guessed = false
        return listOf(Act.Toggle)
    }

    /** Wann ist `tick` faellig? null: Es gibt nichts zu erwarten. */
    fun next(): Long? = when {
        ringing && kind.wireless -> null
        state == State.OPENING -> since + if (kind.wireless) PATIENCE else CONFIRM
        state == State.LOST -> since + if (kind.wireless) THINK else 0
        else -> null
    }

    fun tick(now: Long): List<Act> {
        if (now < (next() ?: return emptyList())) return emptyList()
        if (state == State.LOST && back) return opened(now)
        if (state == State.OPENING && !kind.wireless) {
            assumed = true
            return opened(now)
        }
        if (state == State.OPENING) fails++
        if (fails >= TRIES) return leave(refused = true, doubtful = met)
        state = State.OPENING
        since = now
        return listOf(Act.Open(fails + 1))
    }

    private fun opened(now: Long): List<Act> {
        val press = pending
        state = State.OPEN
        met = true
        pending = false
        return when {
            !press -> listOf(Act.Resume)
            fails > 0 -> listOf(Act.Mute(pressed = true), Act.Resume) // Erst im zweiten Anlauf: Vielleicht hat es lautlos geklingelt.
            else -> {
                toggledAt = now
                guessed = true
                listOf(Act.Toggle, Act.Resume)
            }
        }
    }

    private fun lose(now: Long): List<Act> {
        if (fails >= TRIES) return leave(refused = true, doubtful = met)
        state = State.LOST
        since = now
        lostAt = now
        back = false
        return listOf(Act.Hold(deaf = true))
    }

    private fun leave(refused: Boolean, doubtful: Boolean): List<Act> {
        reset(State.NONE)
        return listOfNotNull(Act.Mute(pressed = false).takeIf { doubtful }, Act.Leave(refused))
    }

    private fun reset(to: State) {
        state = to
        fails = 0
        met = false
        assumed = false
        back = false
        pending = false
    }

    private companion object {
        const val NEVER = Long.MIN_VALUE / 2
        const val TRIES = 3
        const val MERGE = 400L // Taste und Abriss desselben Drucks
        const val THINK = 1_000L // Ein Headset, das ausgeht, ist danach meist verschwunden.
        const val PATIENCE = 4_000L // So lange darf Bluetooth fuer eine Verbindung brauchen, wie in WebRTC.
        const val CONFIRM = 1_000L
        const val SETTLE = 1_000L // Reisst sie so schnell wieder ab, lehnt das Headset ab: Es liegt zum Beispiel in der offenen Huelle.
        const val ECHO = 2_000L // Manche Headsets schicken nach jedem Abriss von selbst ein PLAY.
        const val DOUBT = 5_000L // Verschwindet das Headset so kurz nach einem Druck, war es vielleicht schon das Ausschalten.
        const val LONG_DOUBT = 60_000L // War der Druck nur aus einem Abriss geschlossen, hat es vielleicht jemand abgelegt und raeumt es erst dann weg.
        const val RANG = 5_000L // So lange steht die Verbindung nach dem Klingeln manchmal noch. Reisst sie dann ab, hat niemand gedrueckt.
    }
}
