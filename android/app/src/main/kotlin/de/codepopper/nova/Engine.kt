/** Fuehrt aus, was `Talk` entscheidet. */
package de.codepopper.nova

import android.content.Context
import android.content.Intent
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import android.util.Log
import de.codepopper.nova.alarm.AlarmPlanner
import de.codepopper.nova.alarm.planner
import de.codepopper.nova.core.Body
import de.codepopper.nova.core.Frame
import de.codepopper.nova.core.Laptop
import de.codepopper.nova.core.Line
import de.codepopper.nova.core.NetStep
import de.codepopper.nova.core.Plan
import de.codepopper.nova.core.Say
import de.codepopper.nova.core.Shown
import de.codepopper.nova.core.Talk
import de.codepopper.nova.core.Tone
import de.codepopper.nova.core.Trouble
import okio.ByteString

/** Alles geschieht der Reihe nach auf dem Faden „nova“. Bitten duerfen von ueberall kommen. */
class Engine(context: Context, private val host: Host) {
    fun interface Host {
        /** Kommt auf dem Faden „nova“. Erst wenn es zurueckkehrt, geht das Mikrofon auf: Der Dienst muss es vorher angemeldet haben. */
        fun show(state: Shown)
    }

    private val app = context.applicationContext
    private val store = app.getSharedPreferences("gespraech", Context.MODE_PRIVATE)
    private val thread = HandlerThread("nova").apply { start() }
    val handler = Handler(thread.looper)
    private val vault = Vault(app)
    private val link = Link(handler, Ear())
    private val talk = Talk(Hands(), interrupted = store.getBoolean(TALKING, false))
    val voice = VoiceAudio(app) {
        post {
            link.send(if (it.flushed) Say.flushed(it.id, it.samples) else Say.played(it.id, it.samples, it.level))
            talk.played(it.id, it.samples)
        }
    }
    private val aside = Aside(app)
    // Die Seite haengt noch an der alten Adresse. Zu sehen ist sie nur, wenn `Core.visible` gilt, sonst fragt sie beim Zurueckkehren selbst.
    private val finder = Finder(app) {
        if (Core.visible) app.startActivity(Intent(app, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }
    private var sound: Sound? = null // Gilt ein Gespraech lang.
    private val alarm = Runnable {
        keepAwake(talk.shown)
        guarded { talk.tick() }
    }
    private var laptop: Laptop? = null
    private var line: Line? = null
    private var awakeSince = 0L

    fun talk() = post { talk.talk() }
    fun press() = post { talk.press() }
    fun end() = post { talk.end() }
    fun mute(on: Boolean) = post { talk.mute(on) }
    fun mode(name: String) = post { talk.mode(name) }
    fun check() = post { talk.check() }
    fun visible(on: Boolean) = post { talk.visible(on) }
    fun net(step: NetStep) = post { talk.net(step) }

    /** Fuer Erinnerungen und Wecker. Ohne Verbindung geschieht nichts, der Ausgangskorb hebt auf, was der Laptop wissen muss. */
    fun tell(text: String) = post { talk.tell(text) }

    /** Neu gekoppelt, oder der Laptop hat eine andere Adresse. */
    fun moved() = post {
        laptop = null
        talk.net(NetStep.REPLACE)
    }

    fun shutdown() {
        handler.post {
            handler.removeCallbacksAndMessages(null)
            link.close()
            finder.shutdown()
            voice.shutdown()
            aside.shutdown()
            Awake.TALK.release()
            thread.quitSafely()
        }
    }

    private fun post(action: () -> Unit) {
        handler.post { guarded(action) }
    }

    /** Ein Fehler darf nicht den ganzen Kern mitnehmen: Nach dem zweiten Absturz startet Android ihn eine halbe Stunde nicht mehr, auch nicht fuer Wecker. */
    private inline fun guarded(action: () -> Unit) {
        try {
            action()
        } catch (error: RuntimeException) {
            Log.e(TAG, "Unerwarteter Fehler", error)
        }
    }

    /** Erinnerungen und Wecker gehoeren dem Hauptfaden. */
    private fun planner(action: AlarmPlanner.() -> Unit) = app.mainExecutor.execute { guarded { app.planner.action() } }

    /** Im Gespraech darf der Prozessor nicht einschlafen. Die Sperre hat immer ein Ende, falls sie jemand vergisst. */
    private fun keepAwake(state: Shown) {
        val now = SystemClock.elapsedRealtime()
        if (!state.here && !state.waiting) {
            if (awakeSince != 0L) Awake.TALK.release()
            awakeSince = 0
        } else if (awakeSince == 0L || now - awakeSince > 4 * 60_000) {
            awakeSince = now
            Awake.TALK.hold(app, 10 * 60_000L)
        }
    }

    /** Was vom Laptop kommt */
    private inner class Ear : Link.Ear {
        override fun opened() = guarded { talk.opened() }
        override fun text(text: String) = guarded { talk.heard(text) }
        override fun sound(data: ByteString) = guarded {
            talk.voice()
            val sound = Frame.read(data.toByteArray()) ?: return@guarded
            if (talk.shown.here) voice.heard.play(sound.lane, sound.number, sound.samples) else if (sound.lane == 1) aside.play(sound.samples)
        }

        override fun lost(trouble: Trouble) = guarded { talk.lost(trouble) }
    }

    /** Was von Mikrofon und Lautsprecher kommt. Was aus einem frueheren Gespraech noch unterwegs ist, gilt nicht mehr. */
    private inner class Sound : VoiceAudio.Ear {
        override fun microphone(block: ShortArray) = mine {
            link.send(Frame.microphone(block))
            talk.sent()
        }

        override fun changed(trouble: String, still: Boolean, fresh: Boolean, call: Boolean, stranded: Boolean, claimed: Boolean) =
            mine { talk.sound(trouble, still, fresh, call, stranded, claimed) }
        override fun over(why: String) = mine { talk.hungUp(why) }

        /** Klingelt gerade ein Wecker, gilt der Druck ihm und sonst nichts. */
        override fun pressed() = mine { if (app.planner.round.value != null) planner { dismiss() } else talk.toggle() }
        override fun doubtful(pressed: Boolean) = mine { talk.hush(pressed) }
        override fun torn(on: Boolean) = mine { talk.torn(on) }

        private fun mine(action: () -> Unit) = post { if (sound === this) action() }
    }

    /** Was `Talk` verlangt */
    private inner class Hands : Body {
        override val now get() = SystemClock.elapsedRealtime()

        override fun connect() {
            when (val known = laptop?.let(Known::Found) ?: vault.laptop()) {
                is Known.Found -> {
                    laptop = known.laptop
                    link.open(known.laptop)
                }
                Known.Nobody -> post { talk.lost(Trouble.UNPAIRED) }
                Known.Later -> post { talk.lost(Trouble.AWAY) }
            }
        }

        override fun drop() = link.close()
        override fun find() {
            laptop?.let(finder::find)
        }

        override fun send(text: String) = link.send(text)

        override fun open() {
            val mine = Sound()
            sound = mine
            aside.stop()
            post { if (sound === mine) voice.open(mine) } // Erst nach `show`: Der Dienst muss das Mikrofon vorher angemeldet haben.
        }

        override fun close() {
            sound = null
            voice.close()
        }

        override fun listen(on: Boolean) {
            voice.listening = on
        }

        override fun quiet() = voice.heard.quiet()
        override fun reclaim() = voice.reclaim()
        override fun duck(on: Boolean) {
            voice.heard.ducked = on
        }

        override fun flush(id: Long) = voice.heard.flush(id)
        override fun rest(on: Boolean) = voice.rest(on)
        override fun receipt(tone: Tone) = voice.receipt(tone)
        override fun decided() = voice.decided()

        override fun wake(delay: Long?) {
            handler.removeCallbacks(alarm)
            if (delay != null) handler.postDelayed(alarm, delay)
        }

        override fun show(state: Shown) {
            if (state.unfinished != store.getBoolean(TALKING, false)) store.edit().putBoolean(TALKING, state.unfinished).apply()
            if (state.line != line) Diary.note("Laptop: ${said(state.line)}")
            line = state.line
            keepAwake(state)
            host.show(state)
        }

        override fun greeted() {
            for (reaction in app.planner.desk.value.outbox) link.send(Say.bell(reaction))
            link.send(app.planner.armed())
        }

        override fun plan(plan: Plan, shown: Shown) {
            Awake.CHECK.hold(app, 20_000) // Kommt er im Tiefschlaf, muss der Wecker stehen, bevor der Prozessor wieder einschlaeft.
            planner { accept(plan, shown) }
        }
    }

    private companion object {
        const val TAG = "Nova.Engine"
        const val TALKING = "laeuft"

        fun said(line: Line) = when (line) {
            Line.ONLINE -> "verbunden"
            Line.CONNECTING -> "Verbindung wird aufgebaut"
            Line.AWAY -> "nicht erreichbar"
            Line.STRANGER -> "Unter seiner Adresse antwortet ein anderer Rechner"
            Line.UNPAIRED -> "kennt dieses Handy nicht mehr"
            Line.OUTDATED -> "passt nicht zu dieser Fassung der App"
        }
    }
}
