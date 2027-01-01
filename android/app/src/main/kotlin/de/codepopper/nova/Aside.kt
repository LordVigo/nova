/** Spielt Hoerproben und Vorgelesenes ab, wenn an diesem Handy gerade kein Gespraech laeuft. */
package de.codepopper.nova

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.os.Handler
import android.os.HandlerThread
import de.codepopper.nova.core.Heard

/** Als gewoehnliche Medien, ohne Mikrofon und Gespraechsmodus: Die schalteten ein Headset in Telefonqualitaet. */
class Aside(context: Context) {
    private val audio = context.getSystemService(AudioManager::class.java)
    private val thread = HandlerThread("nebenbei").apply { start() }
    private val handler = Handler(thread.looper)
    private val attributes = AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build()
    private val focus = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK).setAudioAttributes(attributes)
        .setOnAudioFocusChangeListener({ if (it == AudioManager.AUDIOFOCUS_LOSS || it == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT) end() }, handler).build()
    private val heard = Heard {}
    private var speaker: Loudspeaker? = null
    private val rest = Runnable { if (heard.busy) lookLater() else end() }

    /** Eine Melodie kommt in Stuecken von einer Viertelsekunde, sie reihen sich aneinander. */
    fun play(samples: ShortArray) {
        heard.play(1, 0, samples)
        handler.post {
            if (speaker == null && audio.requestAudioFocus(focus) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED) {
                speaker = Loudspeaker.open(heard, attributes, handler) { handler.post(::end) } // Sonst bliebe fremde Musik leise.
            }
            if (speaker == null) end() else lookLater() // Telefoniert jemand, gibt es keinen Ton. Der Rest kaeme sonst vor der naechsten Hoerprobe heraus.
        }
    }

    fun stop() {
        handler.post(::end)
    }

    fun shutdown() {
        stop()
        thread.quitSafely()
    }

    private fun lookLater() {
        handler.removeCallbacks(rest)
        handler.postDelayed(rest, 500)
    }

    private fun end() {
        handler.removeCallbacks(rest)
        speaker?.close()
        speaker = null
        heard.clear()
        audio.abandonAudioFocusRequest(focus)
    }
}
