/** Entscheidet, was Nova tut, wenn auf dem Handy noch jemand den Ton will: Anrufe, Musik, Navigation, Diktat. */
package de.codepopper.nova.core

enum class Focus {
    OURS,

    /** Jemand sagt kurz etwas an, Nova darf leiser weiterreden. */
    LOWERED,

    /** Jemand braucht den Ton eine Weile, danach gibt Android ihn zurueck. */
    PAUSED,

    /** Eine andere App hat uebernommen. Von selbst kommt nichts zurueck. */
    LOST,
}

/** Nimmt noch jemand auf? `CALL`: so angemeldet, wie es Anrufe tun */
enum class Recording { NONE, OTHER, CALL }

data class Rivals(
    val focus: Focus = Focus.OURS,
    val ringing: Boolean = false,
    val call: Boolean = false,
    val recording: Recording = Recording.NONE,
    /** Ein Anruf ueber das Internet. Wer sich darin stumm schaltet, nimmt vielleicht nicht mehr auf und telefoniert trotzdem weiter. */
    val online: Boolean = false,
    /** Schon als Nova den Ton oeffnen wollte, hatte ihn jemand. Wer, sagt Android nicht, meist ist es ein Anruf. */
    val taken: Boolean = false,
) {
    /** Dasselbe, nachdem sich Fokus oder Aufnahme geaendert haben. Ein Anruf ist erst vorbei, wenn der Ton zurueckkommt. Kommt er nie von selbst zurueck,
        endet er mit der Aufnahme, sonst liesse sich Stumm nicht mehr aufheben. */
    fun now(focus: Focus = this.focus, recording: Recording = this.recording) = copy(
        focus = focus, recording = recording,
        online = focus in TAKEN && recording == Recording.CALL || focus == Focus.PAUSED && online,
    )
}

data class Yield(
    /** Warum das Mikrofon gerade nicht gilt */
    val trouble: String = "",
    val lowered: Boolean = false,
    /** Auch sprechen darf Nova nicht. */
    val still: Boolean = false,
    /** Das Mikrofon wirklich hergeben. Android gaebe der anderen App sonst nur Stille. Wer den Ton hat, nimmt vielleicht auch auf, und das verschweigt das
        Fold7 oft. */
    val aside: Boolean = false,
    /** Der Nutzer telefoniert. */
    val call: Boolean = false,
)

fun yieldTo(rivals: Rivals): Yield = when {
    rivals.call || rivals.online ->
        Yield("Du telefonierst gerade. Danach wartet Nova stumm auf dich.", still = true, aside = true, call = true)
    rivals.ringing -> Yield("Das Handy klingelt. Danach geht es hier weiter.", still = true, aside = true)
    rivals.taken ->
        Yield("Das Handy gibt den Ton nicht frei. Vielleicht läuft ein Anruf. Danach wartet Nova stumm auf dich.", still = true, aside = true, call = true)
    rivals.focus == Focus.PAUSED -> Yield("Eine andere App braucht gerade den Ton. Danach geht es hier weiter.", still = true, aside = true)
    rivals.focus == Focus.LOST -> Yield("Eine andere App hat den Ton übernommen. Hebe „Stumm“ auf, dann geht es hier weiter.", still = true, aside = true)
    rivals.recording != Recording.NONE ->
        Yield("Eine andere App benutzt gerade das Mikrofon. Danach geht es hier weiter.", aside = true, lowered = rivals.focus == Focus.LOWERED)
    else -> Yield(lowered = rivals.focus == Focus.LOWERED)
}

private val TAKEN = setOf(Focus.PAUSED, Focus.LOST)
