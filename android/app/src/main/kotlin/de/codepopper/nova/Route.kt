/** Die Geraete, ueber die sich an diesem Handy sprechen laesst. Wohin der Ton geht, entscheidet `Wayfinder`, nur hier wird ein Geraet wirklich gewaehlt. */
package de.codepopper.nova

import android.media.AudioDeviceCallback
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.os.Handler
import android.os.SystemClock
import de.codepopper.nova.core.Kind
import de.codepopper.nova.core.Way
import de.codepopper.nova.core.Wayfinder

/** Alles laeuft auf dem Faden hinter `handler`, denn Android antwortet manchmal erst nach Sekunden. `real`: wo der Ton wirklich herauskommt. */
class Route(private val audio: AudioManager, private val handler: Handler, private val real: () -> AudioDeviceInfo?, ear: Wayfinder.Ear) : Wayfinder.Road {
    val finder = Wayfinder(this, ear)
    private val alarm = Runnable(finder::look)
    private val changed = AudioManager.OnCommunicationDeviceChangedListener { device ->
        note("Gesprächsgerät: ${device?.run { "$productName, Typ $type" } ?: "keines"}")
        finder.look()
    }
    private val plugged = object : AudioDeviceCallback() { // meldet gleich beim Anmelden, was schon da ist
        override fun onAudioDevicesAdded(added: Array<out AudioDeviceInfo>) = finder.choose()
        override fun onAudioDevicesRemoved(removed: Array<out AudioDeviceInfo>) {
            removed.mapNotNull(::way).forEach { note("Nicht mehr da: ${it.name} (${it.kind})") }
            finder.choose()
        }
    }

    fun start() {
        audio.addOnCommunicationDeviceChangedListener({ handler.post(it) }, changed)
        audio.registerAudioDeviceCallback(plugged, handler)
        finder.start()
    }

    /** Ohne das bliebe ein Headset in Telefonqualitaet. */
    fun stop() {
        audio.unregisterAudioDeviceCallback(plugged)
        audio.removeOnCommunicationDeviceChangedListener(changed)
        finder.stop()
        audio.clearCommunicationDevice()
    }

    override val now get() = SystemClock.uptimeMillis()
    override fun ways() = ways(audio)
    override fun reaches(way: Way) = real()?.let { kind(it) == way.kind }

    override fun connect(way: Way, anew: Boolean) {
        if (anew) audio.clearCommunicationDevice()
        try {
            audio.availableCommunicationDevices.find { it.id == way.id }?.let(audio::setCommunicationDevice) // `true` heisst nur, dass die Bitte ankam.
        } catch (error: IllegalArgumentException) {
            note("${way.name} ist gerade verschwunden: ${error.message}")
        }
    }

    override fun wake(delay: Long?) {
        handler.removeCallbacks(alarm)
        if (delay != null) handler.postDelayed(alarm, delay)
    }

    override fun note(text: String) = Diary.note(text)

    companion object {
        private fun kind(device: AudioDeviceInfo): Kind? = when (device.type) {
            AudioDeviceInfo.TYPE_BLE_HEADSET, AudioDeviceInfo.TYPE_BLE_HEARING_AID, AudioDeviceInfo.TYPE_HEARING_AID, AudioDeviceInfo.TYPE_BLE_SPEAKER ->
                Kind.BLE
            AudioDeviceInfo.TYPE_BLUETOOTH_SCO -> Kind.BLUETOOTH
            AudioDeviceInfo.TYPE_USB_HEADSET, AudioDeviceInfo.TYPE_USB_DEVICE -> Kind.USB
            AudioDeviceInfo.TYPE_WIRED_HEADSET, AudioDeviceInfo.TYPE_WIRED_HEADPHONES -> Kind.CABLE
            AudioDeviceInfo.TYPE_BUILTIN_SPEAKER -> Kind.SPEAKER
            AudioDeviceInfo.TYPE_BUILTIN_EARPIECE -> Kind.EARPIECE
            else -> null
        }

        private fun way(device: AudioDeviceInfo) = kind(device)?.let { Way(device.id, it, device.productName.toString()) }

        /** Worueber sich gerade sprechen laesst, auch fuer die Auswahl in „App und Ton“ */
        fun ways(audio: AudioManager): List<Way> = audio.availableCommunicationDevices.mapNotNull(::way).sortedBy { it.kind }
    }
}
