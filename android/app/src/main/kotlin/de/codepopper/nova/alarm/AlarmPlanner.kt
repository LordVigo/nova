/** Sorgt dafuer, dass am Handy genau die Alarme, Meldungen und Runden da sind, die zum Stand gehoeren. Was dazugehoert, rechnet `Desk` in :core aus. */
package de.codepopper.nova.alarm

import android.annotation.SuppressLint
import android.app.AlarmManager
import android.app.Application
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.UserManager
import android.util.AtomicFile
import android.util.Log
import de.codepopper.nova.Awake
import de.codepopper.nova.Core
import de.codepopper.nova.Diary
import de.codepopper.nova.Note
import de.codepopper.nova.NovaApplication
import de.codepopper.nova.core.Desk
import de.codepopper.nova.core.Line
import de.codepopper.nova.core.Place
import de.codepopper.nova.core.Plan
import de.codepopper.nova.core.Reaction
import de.codepopper.nova.core.Round
import de.codepopper.nova.core.Say
import de.codepopper.nova.core.Shape
import de.codepopper.nova.core.Shown
import de.codepopper.nova.core.Step
import de.codepopper.nova.core.Wire
import de.codepopper.nova.core.began
import de.codepopper.nova.core.carries
import de.codepopper.nova.core.problems
import de.codepopper.nova.core.step
import de.codepopper.nova.core.talks
import java.io.File
import java.io.FileNotFoundException
import java.io.FileOutputStream
import java.io.IOException
import java.time.ZoneId
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch
import kotlinx.serialization.KSerializer

private const val TAG = "Nova.Wecker"
private const val ORDER = "de.codepopper.nova.alarm."

/** Nur im Kern */
val Context.planner: AlarmPlanner get() = (applicationContext as NovaApplication).planner

/** Auftrag an `ReminderReceiver`. Android unterscheidet Auftraege nach Aktion und `data`, nie nach Extras. */
internal fun Context.order(action: String, id: String = "", flag: Int = PendingIntent.FLAG_UPDATE_CURRENT): PendingIntent? {
    val intent = Intent(ORDER + action, Uri.fromParts("nova", id, null), this, ReminderReceiver::class.java).addFlags(Intent.FLAG_RECEIVER_FOREGROUND)
    return PendingIntent.getBroadcast(this, 0, intent, flag or PendingIntent.FLAG_IMMUTABLE)
}

/** Alles laeuft auf dem Hauptfaden. Von ueberall lesen darf man `desk` und `round` und nach `armed` fragen. Jeder Anlass nimmt denselben Weg, `turn`, und
    der rechnet neu: Kommt einer doppelt, zu spaet oder in falscher Reihenfolge, schadet das nichts. */
class AlarmPlanner(private val app: Application) {
    private val alarms = app.getSystemService(AlarmManager::class.java)

    // Das eine ist schon vor dem ersten Entsperren lesbar und deshalb ohne Texte, das andere erst danach.
    private val times = AtomicFile(File(app.createDeviceProtectedStorageContext().filesDir, "wecker.json"))
    private val texts by lazy { AtomicFile(File(app.filesDir, "wecker-texte.json")) }
    private val state = MutableStateFlow(worded(read(times, Desk.serializer()) ?: Desk()))
    private val sounding = MutableStateFlow<Round?>(null)
    @Volatile private var told = emptyList<String>()
    val notices = Notices(app)
    val ringer = Ringer(app)

    val desk: StateFlow<Desk> = state.asStateFlow()

    /** Was gerade klingelt */
    val round: StateFlow<Round?> = sounding.asStateFlow()

    /** Dasselbe, und noch einmal, wenn der Laptop kommt oder geht: Nur mit ihm gibt es „Mit Nova reden“. */
    val ringing: Flow<Round?> = combine(round, Core.shown.map { it.line }.distinctUntilChanged()) { now, _ -> now }

    init {
        MainScope().launch {
            var before = Core.shown.value
            Core.shown.collect { now ->
                if (began(before, now)) talk()
                if (now.talks != before.talks || now.carries != before.carries) look() // Vielleicht fehlt jetzt ein Ton, den das Gespraech machen sollte.
                if ((before.line == Line.ONLINE) != (now.line == Line.ONLINE)) notices.refresh(state.value.notes(time())) // Wegen „Vorlesen“
                before = now
            }
        }
    }

    /** Alles noch einmal: Vielleicht hat Android Alarme oder Meldungen abgeraeumt, jemand hat die Uhr gestellt, oder das Handy ist zum ersten Mal entsperrt. */
    fun resume() {
        state.value = worded(state.value)
        turn(state.value, anew = true)
    }

    /** `then`: So stand es hier, als der Laptop ihn abschickte. Hoerte da noch niemand zu, meldete er sich nur bei sich, auch wenn das Gespraech nun steht. */
    fun accept(plan: Plan, then: Shown) {
        if (plan.calls != state.value.plan.calls) write(texts, Plan.serializer(), plan)
        turn(state.value.accept(plan, time()), asked = true, shown = if (then.carries) Core.shown.value else then)
    }

    /** Ein Alarm ist da. Ob er noch gilt, zeigt sich beim Rechnen. */
    fun fire(id: String) {
        state.value.wanted().find { it.id == id }?.let {
            val late = System.currentTimeMillis() - it.at * 1_000
            Diary.note("${if (it.wakes) "Wecker" else "Erinnerung"} für ${it.clock(ZoneId.systemDefault())}, $late ms nach der Zeit")
        }
        look()
    }

    fun look() = turn(state.value)

    fun react(id: String, action: String, later: String = "") = turn(state.value.react(id, action, later, time(), ZoneId.systemDefault()))

    /** Die Taste am Headset gilt dem, der gerade klingelt. */
    fun dismiss() {
        round.value?.let { react(it.call.id, "done") }
    }

    /** Der Nutzer redet mit Nova, also ist er wach. Ohne Laptop zaehlt es nicht: Dann bliebe es still, und er schliefe wieder ein. */
    fun talk() {
        if (!Core.online) return
        val ringing = state.value.ringing(time())
        // Nur der erste wird vorgelesen. Er kommt zuletzt, sonst finge noch der naechste an.
        for (call in ringing.asReversed()) react(call.id, if (call == ringing.first()) "talk" else "done")
    }

    fun choose(id: String) {
        state.value.notes(time()).find { it.id == id }?.let(notices::choose)
    }

    /** Das kann nur der Laptop. Hier aendert sich dadurch nichts, und spaeter nachgemeldet nuetzte es niemandem. */
    fun read(id: String) {
        Core.engine?.tell(Say.bell(Reaction(id, "read", at = time())))
    }

    /** Was hier gestellt ist, was dem im Weg steht und was hier schon zu hoeren war. Von jedem Faden. */
    fun armed(): String {
        val desk = state.value
        told = problems(Hurdles.read(app, desk.plan.signal))
        return Say.armed(desk, told)
    }

    /** Alle 15 Minuten. Der Laptop erfaehrt nur, was sich geaendert hat. */
    fun check() {
        if (problems(Hurdles.read(app, state.value.plan.signal)) != told) Core.engine?.tell(armed())
    }

    /** `asked`: Nach jedem Plan will der Laptop wissen, dass er angekommen ist. */
    private fun turn(next: Desk, anew: Boolean = false, asked: Boolean = false, shown: Shown = Core.shown.value) {
        val now = time()
        val before = state.value
        val place = Place(shown, ringer.mine, Hurdles.read(app, next.plan.signal), ringer.silent)
        val step = before.step(next, now, place, sounding.value)
        val desk = step.desk
        state.value = desk
        if (desk != before) write(times, Desk.serializer(), desk.copy(plan = desk.plan.copy(calls = desk.plan.calls.map { it.copy(text = "") })))
        arm(before, desk, now, anew)
        ring(step.round)
        show(step, now, anew)
        // Erst die Reaktionen, dann der Stand, wie beim Verbinden
        for (reaction in desk.outbox - before.outbox.toSet()) Core.engine?.tell(Say.bell(reaction))
        if (asked || step.news) Core.engine?.tell(armed())
    }

    /** Erst stellen, dann abraeumen: Stirbt die App dazwischen, bleibt hoechstens ein Alarm zu viel, und der findet nichts zu tun. */
    private fun arm(before: Desk, desk: Desk, now: Long, anew: Boolean) {
        val old = before.wanted()
        val wanted = desk.wanted()
        for (call in wanted) if (anew || call !in old) set("fire", call.id, call.at, call.wakes)
        val next = desk.next(now) // Auch die naechste Runde steht schon vorher fest: Stirbt die App beim Klingeln, geht es damit weiter.
        if (next != null) set("round", "", next, clock = true) else drop("round", "")
        for (id in old.map { it.id } - wanted.map { it.id }.toSet()) drop("fire", id)
    }

    private fun ring(new: Round?) {
        if (new != null && new != sounding.value) Awake.ALARM.hold(app, 60_000) // Bis der Dienst spielt, darf der Prozessor nicht einschlafen.
        sounding.value = new
        if (new != null && !AlarmService.rings && !start()) notices.instead(new.call) else notices.settle()
    }

    /** Ablehnen kann Android mit einer Ausnahme oder still. */
    private fun start(): Boolean = try {
        app.startForegroundService(Intent(app, AlarmService::class.java)) != null
    } catch (error: IllegalStateException) { // ForegroundServiceStartNotAllowedException
        Log.e(TAG, "Android lässt den Wecker nicht klingeln", error)
        false
    }

    /** Eine weggewischte Erinnerung bleibt offen und kommt erst nach `anew` still wieder. Ein verpasster Wecker steht da, bis der Nutzer ihn gesehen hat. */
    private fun show(step: Step, now: Long, anew: Boolean) {
        val signal = step.desk.plan.signal
        val notes = step.desk.notes(now)
        val standing = notices.standing()
        for (id in standing - notes.map { it.id }.toSet()) notices.clear(id)
        if (anew) notices.refresh(notes)
        for (call in notes) {
            val shape = step.shapes[call.id] ?: if (call.id !in standing && (anew || call.wakes)) Shape.QUIET else continue
            notices.remind(call, shape, signal)
        }
        if (step.melody) ringer.knock(signal)
    }

    /** `setAlarmClock` kommt auch dann noch durch, wenn der Akku auf „Eingeschränkt“ steht. Dafuer zeigt Android das Weckersymbol. */
    @SuppressLint("MissingPermission") // USE_EXACT_ALARM steht im Manifest und laesst sich nicht entziehen.
    private fun set(action: String, id: String, at: Long, clock: Boolean) {
        val order = app.order(action, id) ?: return
        if (clock) alarms.setAlarmClock(AlarmManager.AlarmClockInfo(at * 1_000, Note.open(app)), order)
        else alarms.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at * 1_000, order)
    }

    private fun drop(action: String, id: String) {
        val order = app.order(action, id, PendingIntent.FLAG_NO_CREATE) ?: return
        alarms.cancel(order)
        order.cancel()
    }

    private fun time() = System.currentTimeMillis() / 1_000

    // --- Auf der Platte

    /** Mit den Texten, sobald das Handy einmal entsperrt war */
    private fun worded(desk: Desk): Desk {
        if (!app.getSystemService(UserManager::class.java).isUserUnlocked) return desk
        val known = read(texts, Plan.serializer())?.calls.orEmpty().associate { it.id to it.text }
        return desk.copy(plan = desk.plan.copy(calls = desk.plan.calls.map { it.copy(text = known[it.id] ?: it.text) }))
    }

    /** Fehlt etwas oder ist es beschaedigt, schickt der Laptop beim naechsten Verbinden wieder alles. */
    private fun <T> read(file: AtomicFile, kind: KSerializer<T>): T? = try {
        Wire.decodeFromString(kind, file.readFully().decodeToString())
    } catch (_: FileNotFoundException) {
        null
    } catch (error: IOException) {
        Log.e(TAG, "${file.baseFile} ist nicht lesbar", error)
        null
    } catch (error: IllegalArgumentException) { // SerializationException
        Log.e(TAG, "${file.baseFile} ist beschädigt", error)
        null
    }

    /** Klingeln soll es auch, wenn der Speicher voll ist. */
    private fun <T> write(file: AtomicFile, kind: KSerializer<T>, value: T) {
        var out: FileOutputStream? = null
        try {
            out = file.startWrite()
            out.write(Wire.encodeToString(kind, value).encodeToByteArray())
            file.finishWrite(out)
        } catch (error: IOException) {
            file.failWrite(out)
            Log.e(TAG, "${file.baseFile} lässt sich nicht schreiben", error)
        }
    }
}

/** Alarme und Knoepfe. Laeuft auch vor dem ersten Entsperren. */
class ReminderReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val id = intent.data?.schemeSpecificPart.orEmpty()
        val planner = context.planner
        when (val action = intent.action?.removePrefix(ORDER)) {
            "fire" -> planner.fire(id)
            "round" -> planner.look()
            "done" -> planner.react(id, "done")
            "10", "60", "abend" -> planner.react(id, "later", action)
            "choose" -> planner.choose(id)
            "read" -> planner.read(id)
        }
    }
}

/** Nach dem Hochfahren, schon vor dem Entsperren, nach einem Update der App und wenn jemand Uhr oder Zeitzone aendert */
class RearmReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action in OCCASIONS) context.planner.resume()
    }

    private companion object {
        val OCCASIONS = setOf(
            Intent.ACTION_LOCKED_BOOT_COMPLETED, Intent.ACTION_BOOT_COMPLETED, Intent.ACTION_MY_PACKAGE_REPLACED,
            Intent.ACTION_TIME_CHANGED, Intent.ACTION_TIMEZONE_CHANGED,
        )
    }
}
