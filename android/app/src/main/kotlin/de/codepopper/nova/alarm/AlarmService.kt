/** Zeigt und spielt den Wecker, der gerade klingelt. Wann eine Runde beginnt und wann Schluss ist, sagt `AlarmPlanner`. */
package de.codepopper.nova.alarm

import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.IBinder
import android.util.Log
import de.codepopper.nova.core.Call
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

class AlarmService : Service() {
    private val scope = MainScope()
    private var last = 0
    private var number = 71
    private var seen: Pair<String, Int>? = null
    private var played: Pair<String, Int>? = null // Diese Runde kam aus dem Handy selbst.

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        scope.launch { planner.ringing.collect { look() } }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        last = startId
        rings = true
        if (planner.round.value == null) foreground(null) // Schon vorbei. Melden muss er sich trotzdem, sonst beendet Android die App.
        look()
        return START_NOT_STICKY // Stirbt die App, beginnt die naechste Runde von selbst.
    }

    override fun onDestroy() {
        rings = false
        scope.cancel()
        planner.ringer.hush()
        super.onDestroy()
    }

    private fun look() {
        val round = planner.round.value ?: return leave()
        val turn = round.call.id to round.turn
        if (turn != seen) {
            seen = turn
            number = 143 - number // 71 und 72 im Wechsel, denn nur eine neue Meldung oeffnet das Vollbild wieder.
            planner.ringer.hush()
        }
        if (!foreground(round.call)) {
            planner.notices.instead(round.call)
            return leave()
        }
        if (turn == played || !round.own) return
        played = turn // Vielleicht erst mitten in der Runde: Reisst das Gespraech ab, bricht darin auch die Melodie ab.
        planner.ringer.ring(planner.desk.value.plan.melody, round.call.level(System.currentTimeMillis() / 1_000))
    }

    /** Mit der Nummer des juengsten Starts: Ist schon der naechste unterwegs, bleibt der Dienst da. */
    private fun leave() {
        rings = false
        seen = null
        played = null
        planner.ringer.hush()
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf(last)
    }

    /** false: Android laesst es gerade nicht zu. */
    private fun foreground(call: Call?): Boolean = try {
        startForeground(number, planner.notices.alarm(call), ServiceInfo.FOREGROUND_SERVICE_TYPE_SYSTEM_EXEMPTED)
        true
    } catch (error: IllegalStateException) { // ForegroundServiceStartNotAllowedException
        Log.e("Nova.Wecker", "Vordergrund verweigert", error)
        false
    } catch (error: SecurityException) {
        Log.e("Nova.Wecker", "Vordergrund verweigert", error)
        false
    }

    companion object {
        /** Laeuft er, sieht er selbst, was klingelt. Sonst muss ihn jemand starten. Nur auf dem Hauptfaden. */
        var rings = false
            private set
    }
}
