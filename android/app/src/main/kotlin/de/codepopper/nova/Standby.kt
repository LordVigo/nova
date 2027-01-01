/** Alles, was den Dienst von selbst startet: Neustart, Update und die Pruefung alle 15 Minuten. */
package de.codepopper.nova

import android.annotation.SuppressLint
import android.app.ActivityManager
import android.app.AlarmManager
import android.app.ApplicationExitInfo
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.PowerManager
import android.os.SystemClock
import android.os.UserManager
import android.provider.Settings
import android.util.Log
import de.codepopper.nova.alarm.planner

object Standby {
    /** In Bereitschaft, nie ins Gespraech. Vor dem ersten Entsperren sind die Daten noch nicht lesbar, dann kommt der naechste Anlass zum Zug. */
    fun start(context: Context) {
        if (!context.getSystemService(UserManager::class.java).isUserUnlocked || !Vault.isPaired(context) || StopMark.isSet(context)) return
        try {
            NovaService.start(context)
        } catch (error: IllegalStateException) { // ForegroundServiceStartNotAllowedException
            Log.w("Nova.Standby", "Start verweigert", error)
        }
    }
}

/** Hat der Nutzer Nova beendet, ueber „Aktive Apps“ oder „Beenden erzwingen“? Dann bleibt sie aus, bis er sie oeffnet oder das Handy neu startet. */
object StopMark {
    private const val STOPPED = "stopped"
    private const val BOOTS = "boots"
    private const val WANTED = "wanted"

    private fun store(context: Context) = context.getSharedPreferences("dienst", Context.MODE_PRIVATE)
    private fun boots(context: Context) = Settings.Global.getInt(context.contentResolver, Settings.Global.BOOT_COUNT, 0)

    /** `grace`: Endet der Kern in dieser Zeit, zaehlt das nicht als Wunsch des Nutzers. Beim Wischen aus „Letzte Apps“ nennt Android denselben Grund. */
    fun clear(context: Context, grace: Long = 0) = store(context).edit().putBoolean(STOPPED, false).putInt(BOOTS, boots(context))
        .putLong(WANTED, System.currentTimeMillis() + grace).apply()

    fun isSet(context: Context): Boolean {
        val saved = store(context)
        if (saved.getInt(BOOTS, -1) != boots(context)) return false // Seitdem neu gestartet
        val last = context.getSystemService(ActivityManager::class.java).getHistoricalProcessExitReasons(null, 0, 20)
            .filter { it.processName == context.packageName }.maxByOrNull { it.timestamp }
        val asked = last != null && last.reason == ApplicationExitInfo.REASON_USER_REQUESTED && last.timestamp > saved.getLong(WANTED, 0)
        if (asked) saved.edit().putBoolean(STOPPED, true).apply() // Gilt weiter, auch wenn der Kern danach noch einmal anders endet.
        return asked || saved.getBoolean(STOPPED, false)
    }
}

/** Nach dem Hochfahren und nach einem Update der App */
class StartReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        when (intent.action) {
            Intent.ACTION_MY_PACKAGE_REPLACED -> StopMark.clear(context)
            Intent.ACTION_BOOT_COMPLETED -> {}
            else -> return
        }
        Standby.start(context)
    }
}

/** Alle 15 Minuten: Lebt der Dienst, und kommt vom Laptop noch etwas an? */
class WatchReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (StopMark.isSet(context)) return // Die Kette endet hier. Der Dienst beginnt sie neu, sobald er wieder laeuft.
        Awake.CHECK.hold(context, 20_000) // So lange dauert die Pruefung hoechstens: 10 s bis zur Antwort, dann neu verbinden.
        Watch.arm(context) // Vor dem Rest: Ein Fehler darf die Kette nicht abreissen lassen.
        Standby.start(context)
        context.planner.check()
    }
}

object Watch {
    private fun pending(context: Context) = PendingIntent.getBroadcast(context, 15, Intent(context, WatchReceiver::class.java), Note.FLAGS)

    fun cancel(context: Context) = context.getSystemService(AlarmManager::class.java).cancel(pending(context))

    @SuppressLint("MissingPermission") // USE_EXACT_ALARM steht im Manifest und laesst sich nicht entziehen.
    fun arm(context: Context) {
        val alarms = context.getSystemService(AlarmManager::class.java)
        val at = SystemClock.elapsedRealtime() + AlarmManager.INTERVAL_FIFTEEN_MINUTES
        val free = context.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(context.packageName)
        // Ohne die Ausnahme beim Akku darf nur ein genauer Wecker einen beendeten Dienst wieder starten.
        if (free || !alarms.canScheduleExactAlarms()) alarms.setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, at, pending(context))
        else alarms.setExactAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, at, pending(context))
    }
}
