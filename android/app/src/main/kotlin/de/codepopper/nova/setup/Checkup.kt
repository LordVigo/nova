/** Sieht am Handy nach, ob Nova alles darf, was sie braucht. Was daraus folgt, entscheidet `Points.kt` in :core. */
package de.codepopper.nova.setup

import android.Manifest.permission.RECORD_AUDIO
import android.app.ActivityManager
import android.app.NotificationManager
import android.app.role.RoleManager
import android.content.ComponentName
import android.content.Context
import android.content.pm.PackageManager
import android.net.ConnectivityManager
import android.os.PowerManager
import android.os.Process
import android.os.SystemClock
import android.provider.Settings
import android.service.voice.VoiceInteractionService
import de.codepopper.nova.Note
import de.codepopper.nova.assist.NovaAssistService
import de.codepopper.nova.core.Assistant
import de.codepopper.nova.core.Facts
import de.codepopper.nova.core.Point
import de.codepopper.nova.core.lost
import de.codepopper.nova.core.missing

/** Nur im Kern benutzen: Ob der Assistent wirklich laeuft, weiss man nur in seinem Prozess. */
object Checkup {
    private const val FINE = "erfuellt"
    private const val STARTING = 10_000L // So lange nach dem Start darf der Assistent noch fehlen, Android bindet ihn erst danach.

    fun read(context: Context): Facts {
        val notes = context.getSystemService(NotificationManager::class.java)
        return Facts(
            microphone = context.checkSelfPermission(RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED,
            notifications = notes.areNotificationsEnabled() && notes.getNotificationChannel(Note.CHANNEL)?.importance != NotificationManager.IMPORTANCE_NONE,
            battery = context.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(context.packageName),
            restricted = context.getSystemService(ActivityManager::class.java).isBackgroundRestricted,
            assistant = assistant(context),
            fullScreen = notes.canUseFullScreenIntent(),
            data = context.getSystemService(ConnectivityManager::class.java).restrictBackgroundStatus != ConnectivityManager.RESTRICT_BACKGROUND_STATUS_ENABLED,
        ).also { remember(context, Point.entries - missing(it)) }
    }

    /** Fuer oben in der App. Leer, wenn nichts weggefallen ist. */
    fun hint(context: Context): String = missing(read(context)).let { lost(it, before(context)) }

    /** Der Nutzer will es so lassen. Erst wenn es wieder erfuellt war und noch einmal wegfaellt, kommt der Hinweis wieder. */
    fun accept(context: Context) = missing(read(context)).let { store(context).edit().putStringSet(FINE, (before(context) - it).names()).apply() }

    private fun assistant(context: Context): Assistant = Assistant.of(
        role = context.getSystemService(RoleManager::class.java).isRoleHeld(RoleManager.ROLE_ASSISTANT),
        active = VoiceInteractionService.isActiveService(context, ComponentName(context, NovaAssistService::class.java)),
        bound = NovaAssistService.isReady || SystemClock.elapsedRealtime() - Process.getStartElapsedRealtime() < STARTING,
        recognizer = recognizer(context),
    )

    /** Ohne gueltigen Spracherkenner leert Android beim naechsten Hochfahren auch die Wahl des Assistenten. */
    private fun recognizer(context: Context): Boolean {
        val name = Settings.Secure.getString(context.contentResolver, "voice_recognition_service").orEmpty()
        val service = ComponentName.unflattenFromString(name) ?: return false
        return runCatching { context.packageManager.getServiceInfo(service, PackageManager.ComponentInfoFlags.of(0)) }.isSuccess
    }

    private fun store(context: Context) = context.getSharedPreferences("einrichtung", Context.MODE_PRIVATE)
    private fun before(context: Context): Set<Point> = store(context).getStringSet(FINE, emptySet()).orEmpty().let { names -> Point.entries.filter { it.name in names }.toSet() }
    private fun Collection<Point>.names() = map { it.name }.toSet()

    private fun remember(context: Context, fine: List<Point>) {
        val before = before(context)
        if (!before.containsAll(fine)) store(context).edit().putStringSet(FINE, (before + fine).names()).apply()
    }
}
