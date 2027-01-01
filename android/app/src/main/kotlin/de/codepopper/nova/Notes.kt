/** Die Benachrichtigung, solange der Dienst laeuft. */
package de.codepopper.nova

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.graphics.drawable.Icon
import de.codepopper.nova.core.Act
import de.codepopper.nova.core.Press
import de.codepopper.nova.core.Shown
import de.codepopper.nova.core.Words
import de.codepopper.nova.core.presses
import de.codepopper.nova.core.words

/** Alles, was darauf steht. Ist es gleich geblieben, braucht Android nichts Neues. */
data class Note(val words: Words, val buttons: List<Press>) {
    constructor(shown: Shown, alarm: Boolean) : this(words(shown, alarm), presses(shown))

    fun build(context: Context): Notification {
        return Notification.Builder(context, CHANNEL)
            .setSmallIcon(R.drawable.ic_nova)
            .setContentTitle(words.title)
            .setContentText(words.text)
            .setStyle(Notification.BigTextStyle().bigText(words.text))
            .setContentIntent(open(context))
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .setLocalOnly(true)
            .setCategory(Notification.CATEGORY_SERVICE)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE)
            .apply {
                for ((label, act) in buttons) addAction(Notification.Action.Builder(null as Icon?, label, press(context, act)).build())
            }
            .build()
    }

    companion object {
        const val ID = 1
        const val FLAGS = PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        const val CHANNEL = "betrieb" // Nie umbenennen, daran haengt, was der Nutzer dazu eingestellt hat.

        fun open(context: Context): PendingIntent = PendingIntent.getActivity(context, 0, Intent(context, MainActivity::class.java), FLAGS)
        fun press(context: Context, act: Act): PendingIntent =
            PendingIntent.getForegroundService(context, act.ordinal, NovaService.intent(context, act), FLAGS)

        fun prepare(context: Context) = context.getSystemService(NotificationManager::class.java).createNotificationChannel(
            NotificationChannel(CHANNEL, context.getString(R.string.channel_running), NotificationManager.IMPORTANCE_LOW).apply { setShowBadge(false) },
        )
    }
}
