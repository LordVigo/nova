/** Spielt Novas Melodien am Handy selbst. Was Android waehrend eines Gespraechs mit Weckern und Benachrichtigungen macht, beruecksichtigt nur diese Datei. */
package de.codepopper.nova.alarm

import android.app.Application
import android.app.NotificationManager
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.MediaPlayer
import android.os.VibrationAttributes
import android.os.VibrationEffect
import android.os.VibratorManager
import android.util.Log
import de.codepopper.nova.Awake
import de.codepopper.nova.Core
import de.codepopper.nova.R

/** Im Gespraechsmodus schickt Android jeden Ton zum Geraet des Gespraechs, macht aus dem Ton einer Benachrichtigung einen kurzen Piep und laesst sie nicht
    vibrieren. Nova haelt diesen Modus auch stumm, stundenlang, und das Headset liegt dann vielleicht auf dem Tisch. Deshalb geht hier alles ausdruecklich
    an den eingebauten Lautsprecher. Beim Telefonieren gehoert der Modus nicht Nova, dann bleibt es bei dem, was Android macht. */
class Ringer(private val app: Application) {
    private val audio = app.getSystemService(AudioManager::class.java)
    private val board = app.getSystemService(NotificationManager::class.java)
    private val shaker = app.getSystemService(VibratorManager::class.java).defaultVibrator
    private val focus = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
        .setAudioAttributes(attributes(AudioAttributes.USAGE_ALARM)).build()

    // Als Felder: Ein verlorenes Objekt raeumt Java irgendwann weg, und der Ton braeche ab.
    private var melody: MediaPlayer? = null
    private var signal: MediaPlayer? = null

    /** Haelt Nova den Gespraechsmodus? */
    val mine: Boolean get() = Core.engine?.voice?.mine == true

    /** Lautlos oder „Nicht stoeren“: Dann spielt und vibriert bei einer Erinnerung nichts. Fuer Wecker gilt das nicht. */
    val silent: Boolean
        get() = audio.ringerMode == AudioManager.RINGER_MODE_SILENT || board.currentInterruptionFilter != NotificationManager.INTERRUPTION_FILTER_ALL

    /** Eine Runde des Weckers. Laesst sich die Melodie nicht abspielen, vibriert es trotzdem. */
    fun ring(name: String, level: Float) {
        hush()
        Awake.ALARM.hold(app, 65_000) // Vorzeitig gibt sie niemand frei: Sonst schliefe der Prozessor zwischen zwei Handgriffen ein, und es bliebe still.
        val sound = when (name) {
            "spieluhr" -> R.raw.nova_spieluhr
            "glocken" -> R.raw.nova_glocken
            else -> R.raw.nova_morgenlicht
        }
        val own = mine
        val phoning = !own && audio.mode in setOf(AudioManager.MODE_IN_CALL, AudioManager.MODE_IN_COMMUNICATION)
        if (!own) audio.requestAudioFocus(focus) // Die Antwort ist egal, ein Wecker wartet auf niemanden. Im eigenen Gespraech naehme Nova ihn sich selbst weg.
        melody = play(sound, AudioAttributes.USAGE_ALARM, if (phoning) level / 8 else level, own, ::hush) // Ein Achtel am Ohr, wie die Uhr-App von Android
        shaker.vibrate(VibrationEffect.createWaveform(longArrayOf(500, 500), 0), VibrationAttributes.createForUsage(VibrationAttributes.USAGE_ALARM))
    }

    fun hush() {
        melody?.release()
        melody = null
        shaker.cancel()
        audio.abandonAudioFocusRequest(focus)
    }

    /** Eine Erinnerung in Novas eigenem Gespraech. Ob sie zu hoeren sein darf, sagt `Place` in :core. */
    fun knock(name: String) {
        val sound = when (name) {
            "marimba" -> R.raw.nova_marimba
            "harfe" -> R.raw.nova_harfe
            else -> R.raw.nova_glockenspiel
        }
        still()
        if (audio.ringerMode == AudioManager.RINGER_MODE_NORMAL) signal = play(sound, AudioAttributes.USAGE_NOTIFICATION_EVENT, 1f, true, ::still)
        val twice = VibrationEffect.createWaveform(longArrayOf(0, 250, 250, 250), -1)
        shaker.vibrate(twice, VibrationAttributes.createForUsage(VibrationAttributes.USAGE_NOTIFICATION))
    }

    private fun still() {
        signal?.release()
        signal = null
    }

    private fun play(sound: Int, usage: Int, level: Float, speaker: Boolean, over: () -> Unit): MediaPlayer? {
        val player = MediaPlayer(app)
        return try {
            player.setAudioAttributes(attributes(usage))
            app.resources.openRawResourceFd(sound).use { player.setDataSource(it) }
            if (speaker) player.preferredDevice = builtIn() // Vor `setDataSource` bliebe es ohne Wirkung.
            player.setVolume(level, level)
            player.setOnCompletionListener { over() }
            player.prepare()
            player.start()
            player
        } catch (error: Exception) {
            Log.e("Nova.Wecker", "Der Ton lässt sich nicht abspielen", error)
            player.release()
            null
        }
    }

    private fun builtIn() = audio.getDevices(AudioManager.GET_DEVICES_OUTPUTS).find { it.type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER }
}
