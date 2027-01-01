/** Entscheidet, was eine Meldung des Systems ueber das Netz fuer die Verbindung zum Laptop heisst. */
package de.codepopper.nova.core

enum class NetStep {
    NONE,

    /** Kein Netz. Es lohnt nicht, es weiter zu versuchen. */
    WAIT,

    /** Nachsehen, ob die Verbindung noch lebt */
    CHECK,

    /** Die alte Verbindung haengt am alten Netz. Sie meldet das oft minutenlang nicht. */
    REPLACE,
}

/** Woran sich ein Netz erkennen laesst. `carriers` sind die Traeger, auch die unter einem VPN: Dessen Kennung bleibt beim Wechsel von WLAN zu
    Mobilfunk gleich. */
data class NetKey(val id: Long, val vpn: Boolean, val carriers: Set<Int>)

class NetJudge {
    private var key: NetKey? = null
    private var gone = false
    private var blocked = false

    fun seen(now: NetKey): NetStep {
        val before = key.also { key = now }
        return when {
            gone -> NetStep.REPLACE.also { gone = false }
            before == null -> NetStep.CHECK
            before == now -> NetStep.NONE
            else -> NetStep.REPLACE
        }
    }

    fun lost(): NetStep = NetStep.WAIT.also { gone = true }

    /** Das System laesst diese App gerade nicht ins Netz, etwa im Datensparmodus. */
    fun blocked(on: Boolean): NetStep = when {
        on == blocked -> NetStep.NONE
        on -> NetStep.WAIT.also { blocked = true }
        else -> NetStep.CHECK.also { blocked = false }
    }
}
