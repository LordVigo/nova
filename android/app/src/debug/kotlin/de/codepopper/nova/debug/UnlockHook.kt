/** Laesst die Einrichtung der MCP-Server ohne Finger pruefen, nur im Entwicklungsbau. Eigener Empfaenger, denn bestaetigt wird im Prozess der Seite. */
package de.codepopper.nova.debug

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

class UnlockHook : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        secret = intent.getStringExtra("secret")
        resultData = if (secret == null) "Android fragt wieder" else "gilt für den nächsten Versuch"
    }

    companion object {
        private var secret: String? = null

        /** Jedes gilt nur einmal, danach fragt wieder Android. */
        fun take(): String? = secret.also { secret = null }
    }
}
