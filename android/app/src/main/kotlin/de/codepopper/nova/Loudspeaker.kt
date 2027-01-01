/** Spielt ab, was `Heard` mischt, und weiss, wie viel davon schon zu hoeren war. */
package de.codepopper.nova

import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioRouting
import android.media.AudioTimestamp
import android.media.AudioTrack
import android.os.Handler
import android.os.Process
import de.codepopper.nova.core.Heard
import de.codepopper.nova.core.PlayClock
import kotlin.concurrent.thread

/** Laeuft durch, auch mit Stille: Auf dem Weg fuer Gespraeche kostete jedes neue Oeffnen den Anfang des Satzes.
    `wireless`: Dann dauert es laenger bis zum Ohr. `moved` heisst, dass der Ton jetzt woanders herauskommt,
    `broken`, dass Android die Ausgabe beendet hat, dann braucht es eine neue. */
class Loudspeaker private constructor(
    private val track: AudioTrack, private val heard: Heard, handler: Handler,
    private val wireless: () -> Boolean, moved: () -> Unit, private val broken: () -> Unit,
) {
    private val clock = PlayClock()
    private val rerouted = AudioRouting.OnRoutingChangedListener {
        clock.moved()
        moved()
    }
    @Volatile private var open = true
    @Volatile private var behind = 0L
    private val mouth: Thread

    /** Hier kommt der Ton wirklich heraus. */
    val device: AudioDeviceInfo? get() = track.routedDevice

    init {
        track.setBufferSizeInFrames(AHEAD) // Weniger stockt, mehr verzoegert Leiserstellen und Abbruch.
        track.addOnRoutingChangedListener(rerouted, handler)
        track.play()
        mouth = thread(name = "stimme") { speak() }
    }

    fun close() {
        open = false
        track.pause() // beendet das wartende write()
        mouth.join(2_000)
        track.removeOnRoutingChangedListener(rerouted)
        track.flush()
        track.release()
    }

    override fun toString(): String {
        val mode = if (track.performanceMode == AudioTrack.PERFORMANCE_MODE_LOW_LATENCY) "schnell" else "normal"
        return "Vorrat ${track.bufferSizeInFrames / 48} ms, bis zum Ohr ${behind / 48} ms, $mode, ${track.underrunCount} Aussetzer"
    }

    private fun speak() {
        Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
        val stamp = AudioTimestamp()
        val step = ShortArray(STEP)
        val before = heard.written // Jeder neue AudioTrack zaehlt von null.
        var written = 0L
        var gaps = 0
        while (open) {
            val now = System.nanoTime()
            if (clock.due(now)) clock.stamp(if (track.getTimestamp(stamp)) stamp.framePosition else 0, stamp.nanoTime, now, written)
            val audible = clock.audible(now, written, track.playbackHeadPosition.toLong(), if (wireless()) 9_600 else 1_920)
            behind = written - audible
            heard.mix(step, before + audible)
            VoiceAudio.tap?.speaker(step)
            val count = track.write(step, 0, step.size, AudioTrack.WRITE_BLOCKING)
            if (count < 0) {
                if (open) broken()
                return
            }
            written += count
            if (track.underrunCount > gaps) {
                gaps = track.underrunCount
                track.setBufferSizeInFrames(track.bufferSizeInFrames + STEP)
                clock.moved()
            }
        }
    }

    companion object {
        private const val STEP = 480 // 10 ms
        private const val AHEAD = 2_880 // 60 ms
        private const val MOST = 9_600

        /** null: Das Handy gibt keinen Ton aus. */
        fun open(
            heard: Heard, attributes: AudioAttributes, handler: Handler, wireless: () -> Boolean = { false }, moved: () -> Unit = {}, broken: () -> Unit = {},
        ): Loudspeaker? = try {
            val format = AudioFormat.Builder().setSampleRate(48_000).setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT).build()
            val track = AudioTrack.Builder().setAudioAttributes(attributes).setAudioFormat(format).setTransferMode(AudioTrack.MODE_STREAM)
                .setPerformanceMode(AudioTrack.PERFORMANCE_MODE_LOW_LATENCY).setBufferSizeInBytes(2 * MOST).build()
            Loudspeaker(track, heard, handler, wireless, moved, broken)
        } catch (error: RuntimeException) {
            Diary.note("Lautsprecher: $error")
            null
        }
    }
}
