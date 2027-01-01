/** Pruefhilfen fuer `adb shell am broadcast`, nur im Entwicklungsbau. Die Antwort steht auf der Konsole. */
package de.codepopper.nova.debug

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import de.codepopper.nova.Core
import de.codepopper.nova.Diary
import de.codepopper.nova.Known
import de.codepopper.nova.Pairing
import de.codepopper.nova.SoundChoice
import de.codepopper.nova.Vault
import de.codepopper.nova.alarm.Hurdles
import de.codepopper.nova.alarm.planner
import de.codepopper.nova.assist.NovaAssistService
import de.codepopper.nova.core.Kind
import de.codepopper.nova.core.PairLink
import de.codepopper.nova.core.missing
import de.codepopper.nova.core.problems
import de.codepopper.nova.setup.Checkup
import java.io.File
import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneId
import kotlin.concurrent.thread
import kotlinx.serialization.json.add
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray

class TestHooks : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        fun text(name: String) = intent.getStringExtra(name).orEmpty()
        fun file() = intent.getStringExtra("wav")?.let { File(context.filesDir, it) }
        when (intent.action?.substringAfterLast('.')) {
            "STATE" -> resultData = state(context)
            "PAIR" -> aside { Pairing(context).pair(PairLink.read(text("link"))).toString() }
            // Tauscht den gemerkten Fingerabdruck aus, um zu sehen, ob Kern und Ansicht einen fremden Rechner erkennen.
            "PIN" -> aside {
                val vault = Vault(context)
                val laptop = (vault.laptop() as Known.Found).laptop
                vault.keep(laptop.copy(pin = text("pin")))
                Core.engine?.moved()
                laptop.pin
            }
            "FEED" -> aside { ToneTap.feed(file()) }
            "WAY" -> aside {
                SoundChoice(context).way = Kind.entries.find { it.name == text("way") }
                Core.engine?.voice?.tune()
                "${SoundChoice(context).way}"
            }
            "RECORD" -> aside { ToneTap.record(file(), intent.getBooleanExtra("ear", false)) }
            "RIVAL" -> aside { Rival.play(context, text("kind")) }
            "BUZZ" -> aside { buzz(context) }
            "SHOW" -> resultData = "${NovaAssistService.show()}"
            "DIARY" -> resultData = Diary.read().takeLast(intent.getIntExtra("most", 40)).joinToString("\n")
        }
    }

    /** Mit adb kommt der Aufruf im Hintergrund, da bleiben rund 60 Sekunden. */
    private fun aside(work: () -> String) {
        val pending = goAsync()
        thread {
            pending.resultData = try {
                work()
            } catch (error: Exception) {
                "Fehler: ${error.message}"
            }
            pending.finish()
        }
    }

    /** Eine Nachricht, wie sie jede App bekommt. Ob das Handy dabei vibrierte, steht danach in `dumpsys vibrator_manager`. */
    private fun buzz(context: Context): String {
        val manager = context.getSystemService(NotificationManager::class.java)
        val channel = NotificationChannel("pruefung", "Prüfung", NotificationManager.IMPORTANCE_HIGH).apply { vibrationPattern = longArrayOf(0, 300) }
        manager.createNotificationChannel(channel)
        manager.notify(99, Notification.Builder(context, channel.id).setSmallIcon(android.R.drawable.ic_popup_reminder).setContentTitle("Nova prüft das Vibrieren").build())
        Thread.sleep(1_500)
        manager.cancel(99)
        return "gemeldet"
    }

    private fun state(context: Context) = Core.shown.value.let {
        buildJsonObject {
            put("service", Core.engine != null)
            put("visible", Core.visible)
            put("paired", Vault.isPaired(context))
            put("line", it.line.name)
            put("phase", it.phase)
            put("detail", it.detail)
            put("mode", it.mode)
            put("holder", it.holder)
            put("here", it.here)
            put("muted", it.muted)
            put("waiting", it.waiting)
            put("problem", it.problem)
            put("sentence", "${if (it.sentence.own) "Du" else "Nova"}: ${it.sentence.text}")
            Checkup.read(context).let { facts ->
                put("assistant", facts.assistant.name)
                put("missing", missing(facts).joinToString())
            }
            put("sound", Core.engine?.voice.toString())
            val desk = context.planner.desk.value
            put("rev", desk.plan.rev)
            putJsonArray("set") {
                for (call in desk.wanted()) add("${LocalDateTime.ofInstant(Instant.ofEpochSecond(call.at), ZoneId.systemDefault())} ${call.art} ${call.id}")
            }
            put("ringing", context.planner.round.value?.run { "${call.id}, Runde $turn${if (own) "" else " im Gespräch"}" })
            putJsonArray("notes") { for (call in desk.notes(System.currentTimeMillis() / 1_000)) add("${call.art} ${call.id}") }
            putJsonArray("heard") { for (id in desk.heard().keys) add(id) }
            putJsonArray("lent") { for (id in desk.lent) add(id) }
            putJsonArray("outbox") { for (reaction in desk.outbox) add("${reaction.action} ${reaction.later} ${reaction.id}") }
            putJsonArray("problems") { for (problem in problems(Hurdles.read(context, desk.plan.signal))) add(problem) }
        }.toString()
    }
}
