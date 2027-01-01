/** Merkt sich, was mit Ton, Verbindung und Tasten geschah. „App und Ton“ zeigt es an, denn im Alltag liest niemand das Protokoll von Android mit. */
package de.codepopper.nova

import android.util.Log
import java.time.LocalTime
import java.time.temporal.ChronoUnit

object Diary {
    private const val MOST = 300
    private val entries = ArrayDeque<String>()

    fun note(text: String) {
        Log.i("Nova", text)
        synchronized(entries) {
            entries += "${LocalTime.now().truncatedTo(ChronoUnit.MILLIS)}  $text"
            if (entries.size > MOST) entries.removeFirst()
        }
    }

    /** Das Neueste zuletzt */
    fun read(): List<String> = synchronized(entries) { entries.toList() }
}
