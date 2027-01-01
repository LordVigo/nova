/** Was der Nutzer in „App und Ton“ einstellt. Gilt nur an diesem Handy, der Laptop erfaehrt davon nichts. */
package de.codepopper.nova

import android.content.Context
import de.codepopper.nova.core.Kind

class SoundChoice(context: Context) {
    private val store = context.getSharedPreferences("ton", Context.MODE_PRIVATE)

    /** Womit gesprochen wird. null: Nova waehlt selbst, zuerst ein Headset. */
    var way: Kind?
        get() = store.getString("weg", null)?.let { name -> Kind.entries.find { it.name == name } }
        set(value) = store.edit().putString("weg", value?.name).apply()

    /** „Nur abwechselnd sprechen“: fuer den Fall, dass der Echo-Filter des Telefons nicht genuegt */
    var takeTurns: Boolean
        get() = store.getBoolean("abwechselnd", false)
        set(value) = store.edit().putBoolean("abwechselnd", value).apply()
}
