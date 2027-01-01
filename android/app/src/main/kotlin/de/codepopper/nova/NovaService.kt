/** Einziger Dienst fuer Verbindung und Gespraech. Bleibt im Vordergrund, bis der Nutzer Nova beendet oder entkoppelt. */
package de.codepopper.nova

import android.app.ForegroundServiceStartNotAllowedException
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.os.IBinder
import android.util.Log
import de.codepopper.nova.alarm.planner
import de.codepopper.nova.core.Act
import de.codepopper.nova.core.Shown
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.drop
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

class NovaService : Service() {
    private lateinit var engine: Engine
    private lateinit var net: NetWatch
    private val scope = MainScope()
    private var shown = Shown()
    private var said: Pair<Note, Int>? = null // Was Android zuletzt gezeigt bekam, samt den Typen
    private val screen = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) = engine.check()
    }

    /** Die Ansicht bindet `CoreService`, nie diesen Dienst. */
    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        Note.prepare(this)
        planner.resume()
        engine = Engine(this, ::show)
        net = NetWatch(this, engine.handler, engine::net)
        net.start()
        Core.engine = engine
        engine.visible(Core.visible)
        registerReceiver(screen, IntentFilter(Intent.ACTION_SCREEN_ON), RECEIVER_NOT_EXPORTED)
        Watch.arm(this)
        scope.launch { planner.desk.map { it.alarm }.distinctUntilChanged().drop(1).collect { again() } }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // null: Android hat nach einem Absturz neu gestartet. Dann ist Bereitschaft, nie ein Gespraech. Denselben Auftrag bringt es dabei manchmal noch einmal.
        val act = if (flags and START_FLAG_RETRY != 0) null else Act.entries.find { it.name == intent?.action }
        // Immer zuerst: Auf jeden Start muss sich der Dienst im Vordergrund melden, sonst beendet Android die App.
        // Wer reden will, bekommt das Recht aufs Mikrofon nur jetzt, solange der Druck auf den Knopf frisch ist.
        synchronized(this) { announce(if (act == Act.TALK || act == Act.PRESS) shown.copy(waiting = true) else shown, anew = true) }
        if (!Vault.isPaired(this)) {
            Watch.cancel(this)
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
            return START_NOT_STICKY
        }
        StopMark.clear(this)
        if (act == Act.TALK || act == Act.PRESS) planner.talk() // Vor dem Gespraech, sonst begaenne darin noch die Melodie.
        when (act) {
            Act.TALK -> engine.talk()
            Act.PRESS -> engine.press()
            Act.MUTE -> engine.mute(true)
            Act.UNMUTE -> engine.mute(false)
            Act.END -> engine.end()
            Act.CHECK, null -> engine.check()
        }
        return START_STICKY
    }

    /** Aus „Letzte Apps“ wischen beendet nichts. */
    override fun onTaskRemoved(rootIntent: Intent?) = StopMark.clear(this, grace = 3_000)

    override fun onDestroy() {
        scope.cancel()
        Core.engine = null
        Core.show(Shown())
        unregisterReceiver(screen)
        net.stop()
        engine.shutdown()
        super.onDestroy()
    }

    private fun show(state: Shown) {
        Core.show(state)
        announce(state)
    }

    /** Dasselbe noch einmal: Ein Wecker kam dazu oder fiel weg. Unter der Sperre, sonst ueberschriebe es, was „nova“ gerade meldet. */
    @Synchronized private fun again() = announce(shown)

    /** Benachrichtigung und Typen. Der Typ „microphone“ steht nur da, wenn jemand reden will, sonst zeigte Android dauernd den gruenen Punkt. */
    @Synchronized private fun announce(state: Shown, anew: Boolean = false) {
        shown = state
        val types = if (state.here || state.waiting) READY or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE else READY
        val note = Note(state, planner.desk.value.alarm)
        if (!anew && said == note to types) return
        said = note to types
        try {
            startForeground(Note.ID, note.build(this), types)
        } catch (error: SecurityException) { // Das Recht fehlt, oder fuer Android ist die App gerade im Hintergrund.
            Log.w(TAG, "Kein Mikrofon", error)
            startForeground(Note.ID, note.build(this), READY)
        } catch (error: ForegroundServiceStartNotAllowedException) {
            Log.w(TAG, "Vordergrund verweigert", error)
            stopSelf() // Der naechste Anlass versucht es wieder: Pruefung, Assistent oder App.
        }
    }

    companion object {
        private const val TAG = "Nova.Service"
        private const val READY = ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE

        /** Fuer alles, was der Nutzer gerade selbst angestossen hat. Von selbst startet nur `Standby`. false: Der Akku steht auf „Eingeschränkt“, Android wirft dabei keinen Fehler. */
        fun start(context: Context, act: Act = Act.CHECK): Boolean = context.startForegroundService(intent(context, act)) != null

        fun intent(context: Context, act: Act): Intent = Intent(context, NovaService::class.java).setAction(act.name)
    }
}
