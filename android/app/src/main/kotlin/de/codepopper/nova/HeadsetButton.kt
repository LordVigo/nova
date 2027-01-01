/** Play/Pause am Headset, solange an diesem Handy ein Gespraech laeuft. Ohne Gespraech gehoert die Taste der Musik-App. */
package de.codepopper.nova

import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.MediaMetadata
import android.media.session.MediaSession
import android.media.session.MediaSessionManager
import android.media.session.PlaybackState
import android.os.Handler
import android.os.Process
import android.view.KeyEvent
import de.codepopper.nova.core.HeadsetKey.Key

/** Android schickt die Taste der App mit einer `MediaSession`, die zuletzt Ton begonnen hat. Alles laeuft auf dem Faden hinter `handler`. */
class HeadsetButton(private val context: Context, private val handler: Handler, private val pressed: (key: Key, down: Boolean, trusted: Boolean) -> Unit) {
    private val manager = context.getSystemService(MediaSessionManager::class.java)
    private var session: MediaSession? = null
    private val callback = object : MediaSession.Callback() {
        /** Nie an Android weiterreichen, das wartete erst auf einen Doppeltipp. */
        override fun onMediaButtonEvent(mediaButtonIntent: Intent): Boolean {
            val event = mediaButtonIntent.getParcelableExtra(Intent.EXTRA_KEY_EVENT, KeyEvent::class.java) ?: return false
            val down = event.action == KeyEvent.ACTION_DOWN
            val trusted = trusted("${KeyEvent.keyCodeToString(event.keyCode).removePrefix("KEYCODE_")} ${if (down) "gedrückt" else "losgelassen"}")
            val key = KEYS[event.keyCode]
            if (key != null && event.repeatCount == 0) pressed(key, down, trusted)
            return true
        }

        // So melden sich Headsets mit Bluetooth LE.
        override fun onPlay() = pressed(Key.PLAY, true, trusted("PLAY"))
        override fun onPause() = pressed(Key.PAUSE, true, trusted("PAUSE"))
    }

    /** Die Taste am Headset reicht Android selbst weiter, mit einer Kennung unter denen aller Apps. Die zaehlt zuerst, denn `isTrustedForMediaControl` sagt
        auch nein, wenn Nova den Absender nur nicht sehen darf. Weiss niemand, wer es war, gilt der Druck. */
    private fun trusted(key: String): Boolean {
        val sender = try { session?.currentControllerInfo } catch (_: IllegalStateException) { null }
        val trusted = sender == null || sender.uid < Process.FIRST_APPLICATION_UID || manager.isTrustedForMediaControl(sender)
        Diary.note("Taste: $key, von ${sender?.run { "$packageName ($uid)" } ?: "unbekannt"}${if (trusted) "" else ", darf nur stumm schalten"}")
        return trusted
    }

    fun start() {
        if (session != null) return
        session = MediaSession(context, "Nova").apply {
            setCallback(callback, handler)
            // Sonst stellten die Lautstaerketasten womoeglich die Musik statt Novas Stimme.
            setPlaybackToLocal(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION).build())
            setMetadata(MediaMetadata.Builder().putString(MediaMetadata.METADATA_KEY_TITLE, "Nova").build()) // Ohne Titel uebergeht Bluetooth sie.
            // „Spielt“, auch wenn das Mikrofon stumm ist: Sonst schickte das Headset beim naechsten Druck PLAY, und das verschluckt Android im Gespraech.
            val actions = PlaybackState.ACTION_PLAY or PlaybackState.ACTION_PAUSE or PlaybackState.ACTION_PLAY_PAUSE
            setPlaybackState(
                PlaybackState.Builder().setActions(actions).setState(PlaybackState.STATE_PLAYING, PlaybackState.PLAYBACK_POSITION_UNKNOWN, 1f).build(),
            )
            isActive = true
        }
    }

    /** Vor dem Ende der Ausgabe: Wem die Taste danach gehoert, entscheidet Android erst, wenn die naechste Tonspur endet. */
    fun stop() {
        session?.release()
        session = null
    }

    private companion object {
        val KEYS = mapOf(
            KeyEvent.KEYCODE_MEDIA_PLAY to Key.PLAY, KeyEvent.KEYCODE_MEDIA_PAUSE to Key.PAUSE,
            KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE to Key.PLAY_PAUSE, KeyEvent.KEYCODE_HEADSETHOOK to Key.HOOK,
        )
    }
}
