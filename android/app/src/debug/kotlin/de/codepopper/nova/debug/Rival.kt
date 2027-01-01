/** Tut so, als wollte eine andere App den Ton. So laesst sich pruefen, was Nova dann macht, ohne fremde Apps zu benutzen. */
package de.codepopper.nova.debug

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioFocusRequest
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaRecorder.AudioSource
import android.view.KeyEvent

object Rival {
    private var stop: () -> Unit = {}

    /** `lower`: eine Ansage, `pause`: ein kurzes Video, `lose`: Musik, `record`: ein Diktat, `call`: ein Anruf ueber das Internet. Leer: Sie ist fertig.
        `taken`: ein Anruf, der schon vor dem Gespraech laeuft. `key`: Eine App schickt die Pause-Taste.
        `drop`: Der Ton rutscht ans Ohr, als waere die Verbindung zum Headset abgerissen. */
    fun play(context: Context, kind: String): String {
        stop()
        stop = {}
        when (kind) {
            "lower" -> focus(context, AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
            "pause" -> focus(context, AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
            "lose" -> focus(context, AudioManager.AUDIOFOCUS_GAIN)
            "record" -> record(AudioSource.MIC)
            "call" -> {
                focus(context, AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE)
                record(AudioSource.VOICE_COMMUNICATION)
            }
            "taken" -> {
                val audio = context.getSystemService(AudioManager::class.java)
                record(AudioSource.VOICE_COMMUNICATION) // Sonst naehme Android den Modus nach 6 s zurueck.
                audio.mode = AudioManager.MODE_IN_COMMUNICATION
                also { audio.mode = AudioManager.MODE_NORMAL } // Nicht in `run`: Dort waere es das `also` von Kotlin, und das liefe sofort.
            }
            "key" -> context.getSystemService(AudioManager::class.java).run {
                for (action in listOf(KeyEvent.ACTION_DOWN, KeyEvent.ACTION_UP)) dispatchMediaKeyEvent(KeyEvent(action, KeyEvent.KEYCODE_MEDIA_PAUSE))
            }
            "drop" -> context.getSystemService(AudioManager::class.java).run {
                setCommunicationDevice(availableCommunicationDevices.first { it.type == AudioDeviceInfo.TYPE_BUILTIN_EARPIECE })
            }
        }
        return kind.ifEmpty { "fertig" }
    }

    private fun focus(context: Context, gain: Int) {
        val audio = context.getSystemService(AudioManager::class.java)
        val media = AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).build()
        val request = AudioFocusRequest.Builder(gain).setAudioAttributes(media).setOnAudioFocusChangeListener {}.build()
        check(audio.requestAudioFocus(request) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED) { "Den Tonfokus gab es nicht." }
        also { audio.abandonAudioFocusRequest(request) }
    }

    @SuppressLint("MissingPermission") // Ohne das Recht liefe das Gespraech nicht, das hier gestoert werden soll.
    private fun record(source: Int) {
        val format = AudioFormat.Builder().setSampleRate(48_000).setChannelMask(AudioFormat.CHANNEL_IN_MONO).setEncoding(AudioFormat.ENCODING_PCM_16BIT).build()
        val record = AudioRecord.Builder().setAudioSource(source).setAudioFormat(format).build().apply { startRecording() }
        check(record.recordingState == AudioRecord.RECORDSTATE_RECORDING) { "Android laesst keine zweite Aufnahme zu." }
        also {
            record.stop()
            record.release()
        }
    }

    private fun also(more: () -> Unit) {
        val before = stop
        stop = {
            more()
            before()
        }
    }
}
