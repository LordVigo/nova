/** Gibt der App einen Testsatz statt des Mikrofons und schreibt mit, was aus dem Lautsprecher kommt oder ins Mikrofon geht. */
package de.codepopper.nova.debug

import de.codepopper.nova.VoiceAudio
import de.codepopper.nova.core.samples
import de.codepopper.nova.core.writeWav
import java.io.File

object ToneTap : VoiceAudio.Tap {
    @Volatile private var source: ShortArray? = null
    private var at = 0
    private val spoken = Tape(48_000)
    private val heard = Tape(16_000)

    /** Im echten Takt, danach Stille. Ohne Datei gilt wieder das echte Mikrofon. */
    fun feed(wav: File?): String {
        source = null
        at = 0
        source = wav?.let { samples(it.readBytes(), 16_000) }
        VoiceAudio.tap = this
        return source?.let { "${it.size / 16} ms" } ?: "Mikrofon"
    }

    /** Ohne Datei endet die Aufnahme und wird geschrieben. `ear`: das Mikrofon statt des Lautsprechers */
    fun record(wav: File?, ear: Boolean): String {
        VoiceAudio.tap = this
        return (if (ear) heard else spoken).turn(wav)
    }

    override fun microphone(block: ShortArray): ShortArray {
        heard.add(block)
        val source = source ?: return block
        return ShortArray(block.size) { source.getOrElse(at + it) { 0 } }.also { at += block.size }
    }

    override fun speaker(step: ShortArray) = spoken.add(step)

    /** Hoechstens drei Minuten, sie liegen im Arbeitsspeicher. */
    private class Tape(private val rate: Int) {
        private var samples: ShortArray? = null
        private var length = 0
        private var target: File? = null

        @Synchronized fun turn(next: File?): String {
            val done = target?.also { it.writeBytes(writeWav(samples!!.copyOf(length), rate)) }
            val seconds = length / rate.toDouble()
            target = next
            samples = next?.let { ShortArray(180 * rate) }
            length = 0
            return if (done != null) "%s: %.1f s".format(done.name, seconds) else "läuft"
        }

        @Synchronized fun add(part: ShortArray) {
            val samples = samples ?: return
            if (length + part.size > samples.size) return
            part.copyInto(samples, length)
            length += part.size
        }
    }
}
