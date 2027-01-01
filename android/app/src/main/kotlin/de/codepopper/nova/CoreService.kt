/** Was die Ansicht vom Kern bekommt: den Laptop, einen laufenden Dienst und was am Handy fehlt. Alles andere laeuft ueber den Laptop. */
package de.codepopper.nova

import android.app.Service
import android.content.Intent
import android.os.Binder
import android.os.IBinder
import android.os.Process
import de.codepopper.nova.core.Laptop
import de.codepopper.nova.core.Wire
import de.codepopper.nova.setup.Checkup

/** Gibt es genau so lange, wie die Ansicht zu sehen ist: `MainActivity` bindet ihn beim Erscheinen und laesst ihn beim Verschwinden los. */
class CoreService : Service() {
    private val vault by lazy { Vault(this) }

    /** Aufrufe kommen auf eigenen Faeden, nie auf dem Hauptfaden. */
    private val door = object : ICore.Stub() {
        override fun laptop(): String {
            own()
            return when (val known = vault.laptop()) {
                is Known.Found -> Wire.encodeToString(Laptop.serializer(), known.laptop)
                Known.Nobody -> ""
                Known.Later -> throw IllegalStateException("Der Schlüsselspeicher antwortet nicht.") // Diese Art kommt drueben an.
            }
        }

        override fun wake() {
            own()
            if (Vault.isPaired(this@CoreService)) NovaService.start(this@CoreService)
        }

        override fun hint(): String {
            own()
            return Checkup.hint(this@CoreService)
        }
    }

    override fun onCreate() {
        super.onCreate()
        Core.visible = true
    }

    override fun onDestroy() {
        Core.visible = false
        super.onDestroy()
    }

    override fun onBind(intent: Intent): IBinder = door

    /** Falls der Dienst je versehentlich nach aussen offen waere */
    private fun own() {
        if (Binder.getCallingUid() != Process.myUid()) throw SecurityException("Nur für Nova.")
    }
}
