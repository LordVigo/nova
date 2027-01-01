/** Meldet Nova beim System als digitalen Assistenten an. Die Namen dieser drei Dienste nie aendern: Android merkt sich die Wahl des Nutzers unter ihnen. */
package de.codepopper.nova.assist

import android.annotation.SuppressLint
import android.content.Intent
import android.os.Bundle
import android.os.RemoteException
import android.service.voice.VoiceInteractionService
import android.service.voice.VoiceInteractionSession
import android.service.voice.VoiceInteractionSessionService
import android.speech.RecognitionService
import android.speech.SpeechRecognizer
import de.codepopper.nova.Diary
import de.codepopper.nova.Standby
import de.codepopper.nova.alarm.planner

/** Solange Android ihn gebunden haelt, darf der Kern auch ohne sichtbare App ans Mikrofon. Mehr als da zu sein muss dieser Dienst dafuer nicht. */
class NovaAssistService : VoiceInteractionService() {
    override fun onReady() {
        super.onReady()
        bound = this
        Diary.note("Android hat Nova als Assistenten gestartet.")
        // Sonst liest Android bei jedem Druck auf die Taste Text und Bild der App darunter mit. Gilt nur bis zum naechsten Start, deshalb jedes Mal.
        setDisabledShowContext(VoiceInteractionSession.SHOW_WITH_ASSIST or VoiceInteractionSession.SHOW_WITH_SCREENSHOT)
        planner.resume() // „Beenden erzwingen“ hat auch alle Wecker geloescht.
        Standby.start(this) // Kommt auch nach Neustart, Update und Absturz. Also in Bereitschaft, nie ins Gespraech.
    }

    override fun onLaunchVoiceAssistFromKeyguard() {
        show()
    }

    override fun onShutdown() {
        release()
        super.onShutdown()
    }

    override fun onDestroy() {
        release()
        super.onDestroy()
    }

    /** Verbindet Android neu, ist der Nachfolger manchmal schon da, bevor der alte geht. */
    private fun release() {
        if (bound === this) bound = null
    }

    companion object {
        @SuppressLint("StaticFieldLeak") // `release` leert es.
        @Volatile private var bound: NovaAssistService? = null

        /** Die Einstellungen sagen nur, wer gewaehlt ist. Ob Android den Dienst wirklich gestartet hat, weiss nur er selbst. */
        val isReady: Boolean get() = bound != null

        /** Zeigt die Leiste ohne Taste. false: Android hat den Dienst nicht gestartet. */
        fun show(): Boolean = bound?.run { showSession(Bundle(), 0) } != null
    }
}

class NovaSessionService : VoiceInteractionSessionService() {
    override fun onNewSession(args: Bundle?): VoiceInteractionSession = NovaSession(this)
}

/** Ohne diese Angabe traegt Android den Assistenten beim naechsten Update still aus. Eine Aufgabe hat er nicht, Sprache erkennt der Laptop. */
class NovaRecognitionService : RecognitionService() {
    override fun onStartListening(recognizerIntent: Intent?, listener: Callback?) {
        try {
            listener?.error(SpeechRecognizer.ERROR_CLIENT)
        } catch (_: RemoteException) { // Der Aufrufer ist schon weg.
        }
    }

    override fun onStopListening(listener: Callback?) = Unit
    override fun onCancel(listener: Callback?) = Unit
}
