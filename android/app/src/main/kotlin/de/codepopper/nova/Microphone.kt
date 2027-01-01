/** Das Mikrofon mit dem Echo-Filter des Telefons, so angemeldet wie in Chrome. */
package de.codepopper.nova

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.AudioEffect
import android.media.audiofx.AutomaticGainControl
import android.media.audiofx.NoiseSuppressor
import android.os.Process
import de.codepopper.nova.core.Thinner
import kotlin.concurrent.thread

/** Eine Aufnahme. Ist sie zu Ende, braucht es eine neue. `block` bekommt alle 32 ms ein Fenster mit 16 kHz und darf nie warten,
    `broken` heisst, dass Android sie beendet hat. */
class Microphone private constructor(private val record: AudioRecord, private val block: (ShortArray) -> Unit, private val broken: () -> Unit) {
    /** Daran ist diese Aufnahme unter allen auf dem Handy zu erkennen. */
    val session = record.audioSessionId

    // `create` liefert null, wenn das Handy den Filter nicht hat. Rauschunterdrueckung verschlechtert laut Studien die Erkennung.
    private val effects = listOfNotNull(
        AcousticEchoCanceler.create(session)?.also { it.turn(true) },
        NoiseSuppressor.create(session)?.also { it.turn(false) },
        AutomaticGainControl.create(session)?.also { it.turn(false) },
    )
    @Volatile private var open = true
    private var ear: Thread? = null

    /** Welche Filter laufen? */
    fun filters() = effects.joinToString { "${it.descriptor.name}: ${if (it.enabled) "an" else "aus"}" }.ifEmpty { "keine" }

    fun close() {
        open = false
        record.stop() // beendet das wartende read()
        ear?.join(2_000)
        effects.forEach { it.release() }
        record.release()
    }

    private fun start(): Boolean {
        record.startRecording() // Ein belegtes Mikrofon wirft nicht, es zeigt sich nur am Zustand.
        if (record.recordingState != AudioRecord.RECORDSTATE_RECORDING) return false
        ear = thread(name = "mikrofon") { listen() }
        return true
    }

    private fun listen() {
        Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
        val big = ShortArray(Thinner.BIG)
        val thinner = Thinner()
        var filled = 0
        while (open) {
            val count = record.read(big, filled, big.size - filled, AudioRecord.READ_BLOCKING)
            if (count <= 0) {
                if (open) broken()
                return
            }
            filled += count
            if (filled == big.size) {
                filled = 0
                block(thinner.block(big))
            }
        }
    }

    private fun AudioEffect.turn(on: Boolean) {
        val answer = setEnabled(on)
        val problem = if (answer == AudioEffect.SUCCESS) "" else ", Fehler $answer"
        Diary.note("${descriptor.name} von ${descriptor.implementor}: ${if (enabled) "an" else "aus"}$problem")
    }

    companion object {
        const val RATE = 48_000

        fun allowed(context: Context) = context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

        /** null: Das Mikrofon ist nicht zu bekommen. */
        @SuppressLint("MissingPermission") // Danach fragt gleich die erste Zeile.
        fun open(context: Context, block: (ShortArray) -> Unit, broken: () -> Unit): Microphone? {
            if (!allowed(context)) return null
            val format = AudioFormat.Builder().setSampleRate(RATE).setChannelMask(AudioFormat.CHANNEL_IN_MONO)
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT).build()
            val least = AudioRecord.getMinBufferSize(RATE, format.channelMask, format.encoding)
            val record = try {
                AudioRecord.Builder().setContext(context).setAudioSource(MediaRecorder.AudioSource.VOICE_COMMUNICATION).setAudioFormat(format)
                    .setBufferSizeInBytes(maxOf(2 * least, 8 * Thinner.BIG)).build()
            } catch (error: RuntimeException) {
                Diary.note("Mikrofon: $error")
                return null
            }
            val microphone = Microphone(record, block, broken)
            if (microphone.start()) return microphone
            microphone.close()
            return null
        }
    }
}
