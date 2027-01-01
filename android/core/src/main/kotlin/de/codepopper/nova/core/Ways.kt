/** Waehlt, worueber gesprochen wird: Headset, Kabel oder das Handy selbst. */
package de.codepopper.nova.core

/** In der Reihenfolge, in der Nova waehlt */
enum class Kind(val wireless: Boolean = false) {
    /** Bluetooth LE Audio und Hoergeraete */
    BLE(wireless = true),

    /** Klassisches Bluetooth, im Gespraech mit Telefonqualitaet */
    BLUETOOTH(wireless = true),
    USB,
    CABLE,
    SPEAKER,
    EARPIECE,
}

data class Way(val id: Int, val kind: Kind, val name: String)

/** `pick`: was der Nutzer in „App und Ton“ gewaehlt hat. `broken`: Damit kam eben keine Verbindung zustande. */
fun best(ways: List<Way>, pick: Kind? = null, broken: Set<Int> = emptySet()): Way? {
    val there = ways.filter { it.id !in broken }
    // Uhren melden sich als Headset, tragen will das keiner. Wer sie trotzdem moechte, waehlt sie selbst.
    val ranked = there.filterNot { it.name.contains("watch", ignoreCase = true) }.sortedBy { it.kind }
    return there.firstOrNull { it.kind == pick } ?: ranked.firstOrNull() ?: there.firstOrNull()
}
