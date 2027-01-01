/** Ein Druck auf die Seitentaste: Die Leiste erscheint, und das Gespraech beginnt. Es laeuft im Dienst und haengt nicht an diesem Fenster. */
package de.codepopper.nova.assist

import android.app.KeyguardManager
import android.content.Context
import android.content.Intent
import android.content.res.Configuration
import android.media.AudioManager
import android.os.Bundle
import android.service.voice.VoiceInteractionSession
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import de.codepopper.nova.Core
import de.codepopper.nova.Diary
import de.codepopper.nova.NovaService
import de.codepopper.nova.Vault
import de.codepopper.nova.alarm.planner
import de.codepopper.nova.core.Act
import de.codepopper.nova.core.Line
import de.codepopper.nova.core.Shown
import de.codepopper.nova.core.Words
import de.codepopper.nova.core.live
import de.codepopper.nova.core.presses
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import kotlinx.coroutines.cancelChildren
import kotlinx.coroutines.launch

class NovaSession(context: Context) : VoiceInteractionSession(context) {
    private var bar: AssistBar? = null
    private val scope = MainScope()
    private val audio = context.getSystemService(AudioManager::class.java)
    private val guard = context.getSystemService(KeyguardManager::class.java)

    /** Bei einem Anruf gehoert der Bildschirm dem Telefon. */
    private val calls = AudioManager.OnModeChangedListener { if (it == AudioManager.MODE_RINGTONE || it == AudioManager.MODE_IN_CALL) hide() }

    override fun onCreate() {
        super.onCreate()
        audio.addOnModeChangedListener(context.mainExecutor, calls)
    }

    override fun onCreateContentView(): View {
        window.window?.setLayout(MATCH_PARENT, WRAP_CONTENT) // Unten haelt Android das Fenster selbst, nur waere es so hoch wie der Bildschirm.
        return AssistBar(context, ::press, ::mode, ::open).also { bar = it }
    }

    /** Kommt bei jedem Druck, auch wenn die Leiste schon da ist. Mit `showAssist` ruft sie aber auch jede App, die gerade vorn ist. Dann hat vielleicht niemand
        gedrueckt, und die Leiste zeigt sich nur. */
    override fun onShow(args: Bundle?, showFlags: Int) {
        super.onShow(args, showFlags)
        val foreign = showFlags and (SHOW_SOURCE_APPLICATION or SHOW_SOURCE_ASSIST_GESTURE or SHOW_SOURCE_PUSH_TO_TALK) == SHOW_SOURCE_APPLICATION
        Diary.note("Taste des Assistenten, Quelle $showFlags${if (foreign) ": eine App, also nur die Leiste" else ""}")
        if (Vault.isPaired(context)) press(if (foreign) Act.CHECK else Act.PRESS)
        watch()
    }

    private fun watch() {
        scope.coroutineContext.cancelChildren()
        scope.launch {
            var talked = false
            Core.shown.collect { now ->
                if (talked && !now.here && !now.waiting && guard.isKeyguardLocked) hide() // Nur das Gespraech hielt die Leiste noch ueber der Sperre.
                talked = now.here
                bar?.show(
                    when {
                        !Vault.isPaired(context) -> Shown(Line.UNPAIRED, problem = "Nova kennt deinen Laptop noch nicht. Öffne die App, sie führt dich durch die Einrichtung.")
                        Core.engine == null -> Shown(Line.CONNECTING, waiting = true) // Der Dienst startet gerade erst.
                        else -> now
                    },
                )
            }
        }
    }

    override fun onHide() {
        scope.coroutineContext.cancelChildren()
        super.onHide()
    }

    override fun onDestroy() {
        audio.removeOnModeChangedListener(calls)
        scope.cancel()
        super.onDestroy()
    }

    /** Sonst verschwaende die Leiste, sobald sich das Handy sperrt, auch mitten im Gespraech. */
    override fun onLockscreenShown() {
        if (Core.shown.value.run { !here && !waiting }) super.onLockscreenShown()
    }

    /** Neben der Leiste gehoert jede Beruehrung der App darunter. */
    override fun onComputeInsets(outInsets: Insets) {
        super.onComputeInsets(outInsets)
        val place = bar?.place() ?: return
        outInsets.touchableInsets = Insets.TOUCHABLE_INSETS_REGION
        outInsets.touchableRegion.set(place)
    }

    /** Hell oder dunkel, auf- oder zugeklappt */
    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        if (bar == null) return
        setContentView(onCreateContentView())
        watch()
    }

    private fun press(act: Act) {
        val started = try {
            NovaService.start(context, act)
        } catch (_: IllegalStateException) { // ForegroundServiceStartNotAllowedException
            false
        }
        if (!started) {
            scope.coroutineContext.cancelChildren()
            bar?.say(Words("Nova startet nicht", "Android lässt es gerade nicht zu. Öffne die App und sieh unter „App und Ton“ nach der Einrichtung."))
        } else if (act == Act.END) {
            hide()
        }
    }

    /** Fuer die Kamera und zum Auswaehlen am PC braucht es die App. */
    private fun mode(name: String) {
        Core.engine?.mode(name)
        if (name == "vision" || name == "screen") open()
    }

    /** Aus dieser Sitzung geht es nur so und nur, solange sie zu sehen ist. Ein gewoehnliches startActivity verwirft Android. */
    private fun open() {
        try {
            startAssistantActivity(Intent(context, OpenActivity::class.java))
        } catch (_: IllegalStateException) { // Android hat die Leiste gerade schon geschlossen.
            return
        }
        hide()
    }

    private fun AssistBar.show(now: Shown) = show(live(now, context.planner.desk.value.alarm), now, presses(now))
}
