/** Treffpunkt im Prozess des Kerns: Hier steht, was gerade ist. Der Dienst schreibt es, Leiste, Einrichtung und Pruefhilfen lesen es. */
package de.codepopper.nova

import android.annotation.SuppressLint
import de.codepopper.nova.core.Line
import de.codepopper.nova.core.Shown
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

object Core {
    private val state = MutableStateFlow(Shown())
    val shown: StateFlow<Shown> = state.asStateFlow()
    val online: Boolean get() = shown.value.line == Line.ONLINE

    /** Fehlt, solange der Dienst nicht laeuft. */
    @SuppressLint("StaticFieldLeak") // Er haelt nur den Kontext der App, und die lebt so lange wie dieser Prozess.
    @Volatile var engine: Engine? = null

    /** Ist die Ansicht zu sehen? Der Dienst startet vielleicht erst danach. */
    @Volatile var visible = false
        set(on) {
            field = on
            engine?.visible(on)
        }

    fun show(new: Shown) {
        state.value = new
    }
}
