/** Eine Aufnahme unter fremder Kennung. Die Shell hoert dabei immer etwas, eine gewoehnliche App nur, solange Nova nicht aufnimmt. Gestartet wird sie so:
    adb shell "CLASSPATH=\$(pm path de.codepopper.nova.dev | cut -d: -f2) app_process / de.codepopper.nova.debug.OtherApp <Quelle> <Sekunden>" */
package de.codepopper.nova.debug

import android.annotation.SuppressLint
import android.content.AttributionSource
import android.content.Context
import android.content.ContextWrapper
import android.media.AudioFormat
import android.media.AudioRecord
import android.os.Looper
import android.os.Process
import kotlin.math.abs

object OtherApp {
    private const val SHELL = "com.android.shell" // Darf aufnehmen und ist fuer Android nicht Nova.

    @SuppressLint("PrivateApi", "DiscouragedPrivateApi", "MissingPermission")
    @JvmStatic fun main(args: Array<String>) {
        Looper.prepareMainLooper()
        val threads = Class.forName("android.app.ActivityThread")
        val system = threads.getMethod("getSystemContext").invoke(threads.getMethod("systemMain").invoke(null)) as Context
        val context = object : ContextWrapper(system) {
            override fun getPackageName() = SHELL
            override fun getOpPackageName() = SHELL
            override fun getAttributionSource() = AttributionSource.Builder(Process.myUid()).setPackageName(SHELL).build()
            override fun getApplicationContext() = this
        }
        val format = AudioFormat.Builder().setSampleRate(48_000).setChannelMask(AudioFormat.CHANNEL_IN_MONO).setEncoding(AudioFormat.ENCODING_PCM_16BIT).build()
        val record = AudioRecord.Builder().setContext(context).setAudioSource(args[0].toInt()).setAudioFormat(format).build()
        record.startRecording()
        val second = ShortArray(48_000)
        repeat(args[1].toInt()) {
            record.read(second, 0, second.size)
            println("Sekunde ${it + 1}: ${if (second.any { value -> abs(value.toInt()) > 0 }) "Ton" else "nur Stille"}")
        }
        record.stop()
        record.release()
        System.exit(0)
    }
}
