/** Mikrofon und Stimme im Gespraech: Tonfokus, Gespraechsmodus, Echo-Filter, und was geschieht, wenn andere den Ton wollen. */
package de.codepopper.nova

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.AudioRecordingConfiguration
import android.media.MediaRecorder.AudioSource
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import de.codepopper.nova.core.Focus
import de.codepopper.nova.core.Heard
import de.codepopper.nova.core.Recording
import de.codepopper.nova.core.Rivals
import de.codepopper.nova.core.Told
import de.codepopper.nova.core.Tone
import de.codepopper.nova.core.Wayfinder
import de.codepopper.nova.core.Yield
import de.codepopper.nova.core.receipt as tone
import de.codepopper.nova.core.yieldTo

/** Bitten duerfen von ueberall kommen, ausgefuehrt werden sie der Reihe nach auf dem Faden „ton“, denn Modus und Tonweg brauchen manchmal Sekunden. */
class VoiceAudio(private val context: Context, told: (Told) -> Unit) {
    /** Ein Gespraech lang der Empfaenger. Kommt von mehreren Faeden und darf nie warten. */
    interface Ear {
        /** 32 ms mit 16 kHz */
        fun microphone(block: ShortArray)

        /** Zum ersten Mal, sobald alles offen ist, danach bei jeder Aenderung. Siehe `Talk.sound`. */
        fun changed(trouble: String, still: Boolean, fresh: Boolean, call: Boolean, stranded: Boolean, claimed: Boolean)

        /** Der Ton ist weg und kommt nicht wieder. */
        fun over(why: String)

        /** Jemand hat am Headset gedrueckt. */
        fun pressed()

        /** Vielleicht hat jemand am Headset gedrueckt, vielleicht ging es nur aus. `pressed`: ziemlich sicher gedrueckt */
        fun doubtful(pressed: Boolean)

        /** Der Weg zum Headset ist abgerissen, oder er steht wieder. Vielleicht folgt darauf `pressed`. */
        fun torn(on: Boolean)
    }

    val heard = Heard(told)

    /** Darf hinaus, was das Mikrofon aufnimmt? Aufgenommen wird auch sonst, damit der Echo-Filter eingeregelt bleibt. */
    @Volatile var listening = false

    private val choice = SoundChoice(context)

    // Solange Nova spricht, bekommt der Laptop dann Stille. Ganz ausbleiben darf der Ton nicht, er ist dort der Takt.
    @Volatile private var takeTurns = choice.takeTurns

    private val audio = context.getSystemService(AudioManager::class.java)
    private val thread = HandlerThread("ton").apply { start() }
    private val handler = Handler(thread.looper)
    private val attributes = AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build()

    // Mit diesem Fokus pausiert Musik und kommt danach wieder, und Android haelt Benachrichtigungstoene zurueck.
    private val focus = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE).setAudioAttributes(attributes)
        .setOnAudioFocusChangeListener(::onFocus, handler).build()
    private val route = Route(audio, handler, { speaker?.device }, Path())
    private val finder = route.finder.also { it.pick = choice.way }
    private val button = HeadsetButton(context, handler, finder::key)
    private val modes = AudioManager.OnModeChangedListener(::onMode)
    private val recordings = object : AudioManager.AudioRecordingCallback() {
        override fun onRecordingConfigChanged(configs: List<AudioRecordingConfiguration>) = onRecordings()
    }

    // Ab hier gehoert alles dem Faden „ton“.
    @Volatile private var running = false
    private var ear: Ear? = null // Fehlt, waehrend nur noch der Abschiedston ausklingt.
    private var microphone: Microphone? = null
    private var speaker: Loudspeaker? = null
    private var rivals = Rivals()
    @Volatile private var yielding = Yield()
    private var fresh = true
    private var claimed = false // Darauf wartet der Kern nach `reclaim`.
    private var resting = false // Der Nutzer ist stumm, also nimmt auch niemand auf.
    private var silenced = false // Android gibt Nova nur Stille.
    private val passed = mutableSetOf<Int>() // Aufnahmen, die nicht zaehlen: eigene, die noch in der Liste stehen, und solche, die auch ohne Nova nichts hoeren
    @Volatile private var spokeAt = 0L
    @Volatile private var deaf = false // Die Verbindung zum Headset ist abgerissen. Das Mikrofon des Handys hoerte jetzt den ganzen Raum.

    /** Haelt Nova den Gespraechsmodus, und niemand telefoniert? Dann gelten fuer Wecker und Erinnerungen eigene Wege, siehe `Ringer`. */
    val mine: Boolean get() = running && !yielding.call

    fun open(ear: Ear) = post {
        this.ear = ear
        resting = false
        if (!running) {
            yielding = Yield()
            for (attempt in 1..10) if (audio.mode != AudioManager.MODE_NORMAL) SystemClock.sleep(50) // Kurz nach dem Schliessen meldet Android noch den alten.
            begin()
        } else {
            if (microphone == null && !yielding.aside) listen()
            fresh = true
            judge()
        }
        if (running) button.start()
    }

    /** Das Mikrofon ist sofort zu, ein Abschiedston klingt noch aus. */
    fun close() {
        listening = false
        heard.quiet()
        post {
            ear = null
            button.stop()
            deafen()
            if (running) ringOut(SystemClock.uptimeMillis() + 1_750) else heard.clear()
        }
    }

    /** Den Ton zurueckholen, den eine andere App genommen hat. Von selbst gibt Android ihn dann nicht wieder her. */
    fun reclaim() = post {
        if (ear == null) return@post
        claimed = true
        if (!running) return@post again.run()
        if (rivals.focus != Focus.OURS && audio.requestAudioFocus(focus) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED) rivals = rivals.now(Focus.OURS)
        if (microphone == null && !yielding.aside && !resting) listen()
        judge()
    }

    /** Stumm braucht Nova keine Aufnahme, und solange sie laeuft, bekommt jede andere App nur Stille. Alles andere bleibt offen: Am Gespraechsmodus haengt die
        Verbindung zum Headset, und an der die Taste. */
    fun rest(on: Boolean) = post {
        if (ear == null || on == resting) return@post
        resting = on
        if (on) return@post deafen()
        if (microphone == null && !yielding.aside) listen()
        tell()
    }

    /** In „App und Ton“ wurde etwas geaendert. */
    fun tune() = post {
        takeTurns = choice.takeTurns
        finder.pick = choice.way
        finder.choose()
    }

    /** Ein kurzer Ton sagt, wie es steht. Er nimmt denselben Weg wie Novas Stimme. */
    fun receipt(which: Tone) = heard.play(2, 0, tone(which, lead = if (wireless) 300 else 0))

    /** Jemand hat das Mikrofon selbst geschaltet. */
    fun decided() {
        heard.forget() // Sofort: Gleich kommt vielleicht der Ton, der jetzt stimmt.
        post { finder.forget() }
    }

    fun shutdown() = post {
        ear = null
        if (running) end()
        thread.quitSafely()
    }

    override fun toString() = if (!running) ear?.let { "wartet, $rivals" } ?: "zu" else
        "Modus ${audio.mode}, ${finder.way?.run { "$name ($kind)" }}, $speaker, " +
            "${if (resting) "Aufnahme ruht" else "Filter ${microphone?.filters()}"}, $rivals" + if (silenced) ", nur Stille" else ""

    // --- Oeffnen und schliessen

    private fun begin() {
        // Erst der Modus: Den Fokus zu verlangen legte einen Anruf ueber das Internet auf.
        if (audio.mode != AudioManager.MODE_NORMAL || audio.requestAudioFocus(focus) != AudioManager.AUDIOFOCUS_REQUEST_GRANTED) return holdOn()
        running = true
        // Bis eben war es ein Anruf. Seine Verbindung zum Headset steht vielleicht noch, und ihr Ende ist kein Druck. Dass er vorbei ist, sagt gleich `judge`.
        if (yielding.still) finder.ring(true)
        rivals = Rivals()
        yielding = Yield()
        heard.hold(false)
        audio.mode = AudioManager.MODE_IN_COMMUNICATION
        audio.addOnModeChangedListener({ handler.post(it) }, modes)
        audio.registerAudioRecordingCallback(recordings, handler)
        listen() // Vor dem Lautsprecher, sonst haelt Android die Stimme fuer Musik, und der Echo-Filter kennt sie nicht.
        route.start()
        speak()
        if (resting) deafen() // Erst jetzt: Vor dem Lautsprecher muss die Aufnahme auch bei „Stumm“ einmal gelaufen sein.
        onRecordings()
        tell()
    }

    /** Den Ton hat jemand anderes, meist ein Anruf. Das Gespraech beginnt trotzdem, nur still. Wann er frei wird, sagt Android nicht, also sieht Nova nach. */
    private fun holdOn() {
        rivals = Rivals(ringing = audio.mode == AudioManager.MODE_RINGTONE, taken = true)
        val now = yieldTo(rivals)
        if (now != yielding || claimed) {
            Diary.note("Kein Ton: Modus ${audio.mode}")
            yielding = now
            heard.hold(true)
            tell()
        }
        handler.removeCallbacks(again)
        handler.postDelayed(again, 1_000)
    }

    private val again = Runnable {
        if (ear == null || running) return@Runnable
        begin()
        if (running) button.start()
    }

    private fun end() {
        running = false
        button.stop()
        heard.clear() // Vor dem Lautsprecher: Was fuer ein neues Gespraech ankommt, waehrend das hier dauert, bleibt liegen.
        speaker?.close()
        speaker = null
        deafen()
        audio.unregisterAudioRecordingCallback(recordings)
        audio.removeOnModeChangedListener(modes)
        route.stop()
        audio.mode = AudioManager.MODE_NORMAL
        audio.abandonAudioFocusRequest(focus)
        passed.clear()
        Diary.note("Ton ist zu")
    }

    private fun ringOut(until: Long) {
        fun later(delay: Long, action: () -> Unit) = handler.postDelayed({ if (running && ear == null) action() }, delay)
        later(50) { if (heard.busy && SystemClock.uptimeMillis() < until) ringOut(until) else later(200, ::end) } // Das Letzte ist noch auf dem Weg zum Ohr.
    }

    private fun hangUp(why: String) {
        Diary.note(why)
        val listener = ear
        ear = null
        end()
        listener?.over(why)
    }

    private fun listen() {
        val opened = Microphone.open(context, ::onBlock) { handler.postDelayed(::reopenMicrophone, 200) }
        microphone = opened
        opened?.let { passed += it.session }
        fresh = true
    }

    private fun deafen() {
        microphone?.close()
        microphone = null
    }

    private fun reopenMicrophone() {
        if (ear == null || yielding.aside || resting) return
        Diary.note("Die Aufnahme brach ab und beginnt neu.")
        deafen()
        listen()
        tell()
    }

    /** `again`: Klappt es nicht, noch einmal nach so vielen Millisekunden. */
    private fun speak(vararg again: Long) {
        speaker = Loudspeaker.open(heard, attributes, handler, ::wireless, finder::look) { handler.postDelayed(::reopenSpeaker, 200) }
        when {
            speaker != null -> {}
            again.isEmpty() -> hangUp("Das Handy gibt gerade keinen Ton aus.")
            else -> handler.postDelayed({ if (running && speaker == null) speak(*again.drop(1).toLongArray()) }, again.first())
        }
    }

    private fun reopenSpeaker() {
        if (!running) return
        Diary.note("Die Ausgabe brach ab und beginnt neu.")
        speaker?.close()
        speak(1_000, 3_000, 6_000) // Wer stundenlang stumm war, soll sein Gespraech nicht an einen Augenblick verlieren.
    }

    // --- Was unterwegs geschieht

    private fun onBlock(samples: ShortArray) {
        val now = SystemClock.uptimeMillis()
        if (heard.busy) spokeAt = now
        val block = tap?.microphone(samples) ?: samples
        if (!listening) return
        if (deaf || takeTurns && now - spokeAt < 400) block.fill(0)
        ear?.microphone(block)
    }

    private val wireless get() = finder.way?.kind?.wireless == true

    private inner class Path : Wayfinder.Ear {
        override fun hold(deaf: Boolean) {
            heard.open = false
            this@VoiceAudio.deaf = deaf
            ear?.torn(deaf)
        }

        override fun resume() {
            heard.open = true
            deaf = false
            fresh = true
            ear?.torn(false)
            if (speaker != null) tell()
        }

        override fun pressed() {
            ear?.pressed()
        }

        override fun doubtful(pressed: Boolean) {
            ear?.doubtful(pressed)
        }
    }

    private fun onFocus(change: Int) {
        val now = when (change) {
            AudioManager.AUDIOFOCUS_GAIN -> Focus.OURS
            AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK -> Focus.LOWERED
            AudioManager.AUDIOFOCUS_LOSS_TRANSIENT -> Focus.PAUSED
            else -> Focus.LOST
        }
        Diary.note("Tonfokus: $now")
        rivals = rivals.now(now)
        judge()
    }

    private fun onMode(mode: Int) {
        Diary.note("Tonmodus: $mode")
        rivals = rivals.copy(ringing = mode == AudioManager.MODE_RINGTONE, call = mode !in NO_CALL)
        judge()
    }

    private fun others() = audio.activeRecordingConfigurations.filter { it.clientAudioSource in ORDINARY && it.clientAudioSessionId !in passed }

    /** Im Gespraech gewinnt immer Nova, die andere App naehme nur Stille auf. Deshalb muss Nova selbst Platz machen, und zwar wirklich. */
    private fun onRecordings() {
        if (!running) return
        val mine = microphone?.session
        silenced = audio.activeRecordingConfigurations.any { it.clientAudioSessionId == mine && it.isClientSilenced }
        val others = others()
        val now = when {
            others.isEmpty() -> Recording.NONE
            others.any { it.clientAudioSource == AudioSource.VOICE_COMMUNICATION } -> Recording.CALL
            else -> Recording.OTHER
        }
        when {
            now == rivals.recording -> judge()
            // Vielleicht nimmt sie gleich weiter auf.
            now == Recording.NONE -> handler.postDelayed({ if (running && others().isEmpty()) record(Recording.NONE) }, 500)
            else -> {
                record(now)
                handler.postDelayed(::passOver, 1_000)
            }
        }
    }

    private fun record(now: Recording) {
        if (now != rivals.recording) Diary.note("Fremde Aufnahme: $now")
        rivals = rivals.now(recording = now)
        judge()
    }

    /** Hoert die andere App auch dann nichts, wenn Nova Platz macht, lag es nicht an Nova. */
    private fun passOver() {
        if (!running || microphone != null) return
        val deaf = others().filter { it.isClientSilenced }.map { it.clientAudioSessionId }
        if (deaf.isNotEmpty() && passed.addAll(deaf)) onRecordings()
    }

    private fun judge() {
        if (!running || ear == null) return
        val before = yielding
        val now = yieldTo(rivals)
        yielding = now
        finder.ring(rivals.ringing || now.call)
        heard.lowered = now.lowered
        if (now.still != before.still) heard.hold(now.still)
        if (now.aside && microphone != null) deafen()
        if (before.aside && !now.aside && !resting) listen()
        tell()
    }

    private fun tell() {
        val trouble = yielding.trouble.ifEmpty {
            when {
                resting -> ""
                microphone == null && !Microphone.allowed(context) -> "Nova darf das Mikrofon nicht benutzen. Erlaube es in den Einstellungen des Handys."
                microphone == null -> "Das Mikrofon lässt sich nicht öffnen. Vielleicht benutzt es gerade eine andere App."
                silenced -> "Das Handy gibt Nova nur Stille. Ist das Mikrofon in den Schnelleinstellungen gesperrt?"
                else -> ""
            }
        }
        ear?.changed(trouble, yielding.still, fresh, yielding.call, finder.stranded, claimed)
        fresh = false
        claimed = false
    }

    private fun post(action: () -> Unit) {
        handler.post(action)
    }

    /** Fuer Pruefhilfen: gibt dem Mikrofon einen anderen Ton und hoert mit, was herauskommt. */
    interface Tap {
        fun microphone(block: ShortArray): ShortArray
        fun speaker(step: ShortArray)
    }

    companion object {
        @Volatile var tap: Tap? = null

        private val NO_CALL = setOf(AudioManager.MODE_NORMAL, AudioManager.MODE_RINGTONE, AudioManager.MODE_IN_COMMUNICATION)

        /** Quellen gewoehnlicher Apps. Das staendige Lauschen auf „Hey Google“ meldet eine andere und zaehlt nicht.
            Am Fold7 fehlen `DEFAULT` und `MIC` in der Liste von Android. Solche Aufnahmen bemerkt Nova dort nicht, die App bekommt meist nur Stille. */
        private val ORDINARY = setOf(
            AudioSource.DEFAULT, AudioSource.MIC, AudioSource.CAMCORDER, AudioSource.VOICE_RECOGNITION, AudioSource.VOICE_COMMUNICATION,
            AudioSource.UNPROCESSED, AudioSource.VOICE_PERFORMANCE,
        )
    }
}
