/** Die eine Verbindung des Kerns zum Laptop. */
package de.codepopper.nova

import android.os.Handler
import android.util.Log
import de.codepopper.nova.core.API
import de.codepopper.nova.core.Laptop
import de.codepopper.nova.core.Trouble
import java.util.UUID
import okhttp3.OkHttpClient
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString

/** Alles wird vom Faden hinter `handler` aufgerufen, und dort meldet sie sich auch. */
class Link(private val handler: Handler, private val ear: Ear) {
    interface Ear {
        fun opened()
        fun text(text: String)
        fun sound(data: ByteString)
        fun lost(trouble: Trouble)
    }

    private val page = UUID.randomUUID().toString()
    private var client: OkHttpClient? = null
    private var pin = ""
    private var socket: WebSocket? = null
    private var number = 0 // Rueckrufe einer abgeloesten Verbindung kommen noch lange an. An der Nummer sind sie zu erkennen.

    /** Eine neue Verbindung. Die alte ist ab jetzt stumm. */
    fun open(laptop: Laptop) {
        close()
        val mine = number
        val http = client?.takeIf { pin == laptop.pin } ?: pinnedClient(laptop.pin).also {
            client = it
            pin = laptop.pin
        }
        socket = http.newWebSocket(laptop.request("/ws?page=$page&role=core&api=$API").build(), object : WebSocketListener() {
            private var stood = false

            private fun tell(news: () -> Unit) {
                handler.post { if (mine == number) news() }
            }

            override fun onOpen(webSocket: WebSocket, response: Response) = tell {
                stood = true
                ear.opened()
            }

            override fun onMessage(webSocket: WebSocket, text: String) = tell { ear.text(text) }
            override fun onMessage(webSocket: WebSocket, bytes: ByteString) = tell { ear.sound(bytes) }
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) = tell { gone(Trouble.AWAY) }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                val why = trouble(t, response) // Gleich hier: Danach ist die Antwort zu.
                tell {
                    if (stood) Diary.note("Verbindung abgerissen: $t") else Log.i(TAG, "$laptop: $why, $t") // Vergebliche Versuche gibt es zu viele.
                    gone(why)
                }
            }
        })
    }

    /** Sofort weg. `close` von OkHttp wartete bis zu einer Minute auf die Gegenseite. */
    fun close() {
        number++
        socket?.cancel()
        socket = null
    }

    fun send(text: String) {
        socket?.send(text)
    }

    /** Ton. Staut er sich, faellt er aus: Zwei Sekunden alt nuetzt er niemandem mehr, und OkHttp hielte 16 MB davon fest. */
    fun send(data: ByteArray) {
        socket?.let { if (it.queueSize() < JAM) it.send(data.toByteString()) }
    }

    private fun gone(why: Trouble) {
        close()
        ear.lost(why)
    }

    private companion object {
        const val TAG = "Nova.Link"
        const val JAM = 64 * 1024L
    }
}
