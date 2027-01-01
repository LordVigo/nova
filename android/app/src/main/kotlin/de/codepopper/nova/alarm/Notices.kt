/** Was Erinnerungen und Wecker am Handy zeigen: ihre Kanaele, die Meldungen und deren Knoepfe. */
package de.codepopper.nova.alarm

import android.app.Application
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationChannelGroup
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Intent
import android.graphics.drawable.Icon
import android.media.AudioAttributes
import android.net.Uri
import android.provider.Settings
import de.codepopper.nova.Core
import de.codepopper.nova.Note
import de.codepopper.nova.R
import de.codepopper.nova.core.Act
import de.codepopper.nova.core.Call
import de.codepopper.nova.core.Shape
import java.time.LocalTime
import java.time.ZoneId

// Kennungen von Kanaelen nie umbenennen, daran haengt, was der Nutzer eingestellt hat. Auch ihr Ton steht fuer immer fest: Ein neuer Klang braucht die
// naechste Endziffer.
internal const val GROUP = "zeiten"
internal const val WAKING = "wecker_1"
private const val INSTEAD = "wecker_ersatz_1"
private const val BARE = "erinnerung_gespraech_1"
private const val QUIET = "erinnerung_still_1"
private val SIGNALS = mapOf("glockenspiel" to "Glockenspiel", "marimba" to "Marimba", "harfe" to "Harfe")

/** Kennt diese Fassung der App den gewaehlten Ton nicht, klopft es wie vorgegeben an. In einem unbekannten Kanal kaeme gar keine Meldung. */
internal fun channel(signal: String) = "erinnerung_${if (signal in SIGNALS) signal else "glockenspiel"}_1"

internal fun attributes(usage: Int): AudioAttributes =
    AudioAttributes.Builder().setUsage(usage).setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build()

class Notices(private val app: Application) {
    private val board = app.getSystemService(NotificationManager::class.java)

    init {
        board.createNotificationChannelGroup(NotificationChannelGroup(GROUP, "Erinnerungen und Wecker"))
        for ((signal, name) in SIGNALS) {
            val sound = Uri.parse("android.resource://${app.packageName}/raw/nova_$signal")
            create(channel(signal), "Erinnerung mit $name", sound, AudioAttributes.USAGE_NOTIFICATION_EVENT)
        }
        create(BARE, "Erinnerung im Gespräch")
        create(QUIET, "Erinnerung ohne Ton", importance = NotificationManager.IMPORTANCE_LOW)
        create(WAKING, "Wecker") // Ton und Vibration macht der Dienst.
        create(INSTEAD, "Wecker, wenn Android den Dienst ablehnt", Settings.System.DEFAULT_ALARM_ALERT_URI, AudioAttributes.USAGE_ALARM)
    }

    private fun create(id: String, name: String, sound: Uri? = null, usage: Int = 0, importance: Int = NotificationManager.IMPORTANCE_HIGH) {
        val channel = NotificationChannel(id, name, importance)
        channel.group = GROUP
        channel.setSound(sound, sound?.let { attributes(usage) })
        channel.enableVibration(sound != null)
        board.createNotificationChannel(channel)
    }

    // --- Erinnerungen und verpasste Wecker

    /** Welche gerade da sind */
    fun standing(): Set<String> = board.activeNotifications.mapNotNull { it.tag }.toSet()

    /** Klopft sie zu einer neuen Zeit wieder an, steht vielleicht noch die alte da. Zu hoeren sein muss das trotzdem. */
    fun remind(call: Call, shape: Shape, signal: String) = when (shape) {
        Shape.MELODY -> post(call, channel(signal), loud = true)
        Shape.BARE -> post(call, BARE, loud = true)
        Shape.QUIET -> post(call, QUIET)
    }

    /** „Später“ tauscht nur die Knoepfe. */
    fun choose(call: Call) {
        val standing = board.activeNotifications.find { it.tag == call.id } ?: return
        post(call, standing.notification.channelId, choose = true)
    }

    /** Vielleicht ist inzwischen der Text lesbar, oder der Laptop kam oder ging. Wer gerade „Später“ gedrueckt hat, waehlt noch. */
    fun refresh(calls: List<Call>) {
        for (standing in board.activeNotifications) {
            val call = calls.find { it.id == standing.tag } ?: continue
            if (standing.notification.actions.any { it.title.toString() == DONE }) post(call, standing.notification.channelId)
        }
    }

    fun clear(id: String) = board.cancel(id, REMINDER)

    /** Ohne `loud` aendert sich eine, die schon dasteht, still an ihrem Platz. */
    private fun post(call: Call, channel: String, loud: Boolean = false, choose: Boolean = false) {
        val clock = call.clock(ZoneId.systemDefault())
        val note = note(channel).setCategory(Notification.CATEGORY_REMINDER).setContentIntent(Note.open(app)).setOnlyAlertOnce(!loud)
            .setWhen(call.at * 1_000).setShowWhen(true)
        val buttons = if (call.wakes) {
            note.setContentTitle("Wecker um $clock ohne Reaktion").setContentText(call.text)
            note.setDeleteIntent(app.order("done", call.id)) // Weggewischt ist gesehen, wie am PC.
            listOf(DONE to "done")
        } else {
            note.setContentTitle(call.text.ifEmpty { "Erinnerung von Nova" }).setContentText("Erinnerung für $clock")
            // Aufgeklappt umgekehrt, sonst waere ein langer Text nie ganz zu lesen.
            if (call.text.isNotEmpty()) note.setStyle(Notification.BigTextStyle().setBigContentTitle("Erinnerung für $clock").bigText(call.text))
            val evening = "Heute Abend" to "abend"
            val read = "Vorlesen" to "read"
            if (choose) listOfNotNull("10 Minuten" to "10", "1 Stunde" to "60", evening.takeIf { LocalTime.now().hour < 18 })
            else listOfNotNull(DONE to "done", "Später" to "choose", read.takeIf { Core.online }) // Mehr als drei zeigt Android nicht.
        }
        for ((label, action) in buttons) note.button(label, app.order(action, call.id))
        board.notify(call.id, REMINDER, note.build())
    }

    // --- Der Wecker, solange er klingelt

    /** Traegt Vollbild und Knoepfe. Ohne `call` nur, damit sich der Dienst ordentlich melden und beenden kann. */
    fun alarm(call: Call?): Notification =
        if (call == null) note(QUIET).setContentTitle("Wecker").build()
        else ringing(call, WAKING).setOnlyAlertOnce(true).setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE).build()

    /** Android laesst den Dienst nicht zu. Dann klingelt die Meldung selbst, mit dem Weckton des Handys, bis jemand reagiert.
        Ohne `setOnlyAlertOnce`: Damit verstummte sie, sobald sie sich aendert. */
    fun instead(call: Call) = board.notify(SUBSTITUTE, ringing(call, INSTEAD).build().apply { flags = flags or Notification.FLAG_INSISTENT })

    fun settle() = board.cancel(SUBSTITUTE)

    private fun ringing(call: Call, channel: String): Notification.Builder {
        val show = PendingIntent.getActivity(app, 0, Intent(app, AlarmActivity::class.java), Note.FLAGS)
        val note = note(channel).setCategory(Notification.CATEGORY_ALARM).setVisibility(Notification.VISIBILITY_PUBLIC).setOngoing(true).setLocalOnly(true)
            .setContentTitle("Wecker ${call.clock(ZoneId.systemDefault())}").setContentText(call.text.ifEmpty { "Wecker von Nova" })
            .setContentIntent(show).setFullScreenIntent(show, true)
            .setDeleteIntent(app.order("done", call.id)) // Seit Android 14 laesst sie sich trotz `setOngoing` wegwischen.
            .button("Ich bin wach", app.order("done", call.id)).button("Noch 10 Minuten", app.order("10", call.id))
        return if (Core.online) note.button("Mit Nova reden", Note.press(app, Act.PRESS)) else note
    }

    private fun note(channel: String) = Notification.Builder(app, channel).setSmallIcon(R.drawable.ic_nova)
    private fun Notification.Builder.button(label: String, press: PendingIntent?) = addAction(Notification.Action.Builder(null as Icon?, label, press).build())

    private companion object {
        const val REMINDER = 70 // Dazu die Kennung als Anhaengsel. 71 und 72 gehoeren `AlarmService`.
        const val SUBSTITUTE = 73
        const val DONE = "Erledigt"
    }
}
