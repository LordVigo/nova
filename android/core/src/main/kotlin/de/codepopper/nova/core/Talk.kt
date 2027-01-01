/** Entscheidet, wann der Kern verbindet, zuhoert und aufhoert. Kennt kein Android: Alles Wirkliche tut `Body`, deshalb laesst es sich ohne Handy pruefen. */
package de.codepopper.nova.core

/** Was der Kern wirklich tun kann. Alles laeuft auf einem Faden, sonst ueberholte neuer Ton ein `flush`. */
interface Body {
    /** Millisekunden, laeuft auch im Tiefschlaf weiter */
    val now: Long

    /** Neue Verbindung. Eine alte gilt ab jetzt nicht mehr und meldet auch nichts mehr. Es folgen `opened` und `heard` oder `lost`. */
    fun connect()
    fun drop()
    fun send(text: String)

    /** Den Laptop im eigenen Netz unter seinem Namen suchen. Hat er eine neue Adresse, folgt `net` mit `REPLACE`, sonst geschieht nichts. */
    fun find()

    /** Mikrofon und Lautsprecher oeffnen. Danach kommt `sound`, und jedes Mal wieder, wenn sich daran etwas aendert. */
    fun open()
    fun close()

    /** Nimmt das Mikrofon auf? Der Lautsprecher bleibt davon unberuehrt. */
    fun listen(on: Boolean)

    /** Sofort still, der Rest der Antwort verfaellt. */
    fun quiet()

    /** Den Ton zurueckverlangen, den eine andere App genommen hat. Was daraus wurde, sagt `sound` mit `claimed`. */
    fun reclaim()
    fun duck(on: Boolean)
    fun flush(id: Long)

    /** Der Nutzer ist stumm, die Aufnahme darf zu sein. Nach `false` kommt `sound`, sobald sie wieder laeuft. */
    fun rest(on: Boolean)

    /** Ein kurzer Ton, der ohne hinzusehen sagt, wie es steht */
    fun receipt(tone: Tone)

    /** Das Mikrofon ist geschaltet. Was gerade noch am Headset geschah, zaehlt nicht mehr. */
    fun decided()

    /** Nach so vielen Millisekunden `tick` aufrufen. Ein neuer Wunsch ersetzt den alten, null hebt ihn auf. */
    fun wake(delay: Long?)
    fun show(state: Shown)

    /** Der Laptop ist da und passt zur App. Was er ueber die Wecker noch nicht weiss, geht jetzt hinaus, vor allem anderen. */
    fun greeted()

    /** Sein neuer Stand fuer Erinnerungen und Wecker. `shown`: So stand es hier, als er ihn abschickte. */
    fun plan(plan: Plan, shown: Shown)
}

enum class Line {
    /** Nicht erreichbar. Im Hintergrund versucht es die App weiter. */
    AWAY,
    CONNECTING,
    ONLINE,

    /** Unter der Adresse antwortet jemand, aber es ist nicht der gekoppelte Laptop. */
    STRANGER,

    /** Der Laptop kennt dieses Handy nicht mehr. */
    UNPAIRED,

    /** App und Nova passen nicht zusammen. */
    OUTDATED,
}

enum class Trouble { AWAY, STRANGER, UNPAIRED }

/** Was Benachrichtigung, Leiste und Einrichtung zeigen */
data class Shown(
    val line: Line = Line.AWAY,
    val phase: String = "off",
    val detail: String = "",
    val mode: String = "voice",
    /** Name des Geraets mit Mikrofon und Stimme, leer ohne Gespraech */
    val holder: String = "",
    /** Der Ton ist an diesem Handy, auch waehrend eines Abrisses. */
    val here: Boolean = false,
    val muted: Boolean = false,
    /** Der Nutzer will reden, aber der Ton oder der Laptop ist noch nicht da. */
    val waiting: Boolean = false,
    val problem: String = "",
    /** Was zuletzt zu hoeren war, von wem auch immer */
    val sentence: Sentence = Sentence(),
    /** Nova soll durch die Kamera dieses Handys sehen, aber die App ist verdeckt. */
    val blind: Boolean = false,
    /** Vom Laptop ist hier gerade nichts zu hoeren, etwa weil eine andere App den Ton hat. Er weiss das. */
    val still: Boolean = false,
    /** Seit der Verbindung kam noch kein Plan, oder der Laptop haelt das Mikrofon hier noch fuer stumm. */
    val unsettled: Boolean = false,
    /** Hier laeuft ein Gespraech, eines soll beginnen, oder der Laptop weiss noch nicht, dass es zu Ende ist. Endet das Programm jetzt, hoert das naechste nie
        von selbst zu. */
    val unfinished: Boolean = false,
)

/** `interrupted`: Beim letzten Mal endete das Programm mitten im Gespraech. Dann faengt es nie von selbst wieder an zuzuhoeren. */
class Talk(private val body: Body, interrupted: Boolean = false) {
    var shown = Shown()
        private set

    private val retry = Retry()
    private var line = Line.AWAY
    private var phase = Phase("off")
    private var phaseAt = 0L
    private var mode = "voice"
    private var devices = Devices()
    private var me = "" // Kennung dieses Handys beim Laptop
    private var problem = ""
    private var parting = "" // Warum das letzte Gespraech endete. Bleibt stehen, bis ein neues beginnt, denn oft sieht der Nutzer erst Stunden spaeter nach.
    private val subtitle = Subtitle()

    // Verbindung
    private var trying = false
    private var offline = false
    private var failed = false // Seit dem letzten `hello` schon einmal gescheitert
    private var retryAt: Long? = null
    private var misses = 0 // So oft hintereinander kam keine Verbindung zustande.
    private var findAt = 0L // Vorher sucht die App den Laptop nicht noch einmal unter seinem Namen.
    private var greetBy: Long? = null // Bis dahin muss `hello` da sein.
    private var askedAt: Long? = null // Aelteste Frage, auf die noch nichts kam
    private var sentAt = 0L
    private var heardAt = 0L

    // Ton
    private var here = false
    private var ready = false // Mikrofon und Lautsprecher sind offen.
    private var listening = false
    private var muted = false
    private var barred = "" // Warum das Mikrofon nicht gilt
    private var still = false // Auch abspielen geht gerade nicht.
    private var calling = false
    private var stranded = false // Das Headset ging, jetzt ist das Handy selbst an der Reihe.
    private var alone = false // Und zwar, waehrend der Nutzer stumm war. Dann soll Nova nicht auf einmal laut aus der Tasche sprechen.
    private var resting = false // Stumm ist auch die Aufnahme zu.
    private var waking = false // Sie geht gerade wieder auf.
    private var claiming = false // Der Ton ist zurueckverlangt. Bis zur Antwort meldet das Handy noch den alten Stand.
    private var owed = false // Der Ton zur Taste am Headset steht noch aus, oder der nach dem Laden.
    private var openAt: Long? = null // Da sagte der Ton „offen“.
    private var torn = false // Der Weg zum Headset riss ab, waehrend das Mikrofon offen war, und steht noch nicht wieder.
    private var untold = false // Nova hat sich selbst stumm geschaltet. Das sagt ein Ton, sobald ihr das Handy wieder gehoert.
    private var elsewhereMuted = false // So sieht es der Laptop, auch fuer dieses Handy.
    private var briefed = false // Seit der Begruessung kam ein Plan.
    private var visible = false
    private var ended = interrupted // Hier ist Schluss, der Laptop weiss es vielleicht noch nicht.
    private var clickedUntil: Long? = null
    private var seekAt: Long? = null // Dann sagt ein Ton, dass Nova noch sucht.
    private var restAt: Long? = null
    private var muteAt: Long? = null // Konnte Nova so lange nicht zuhoeren, bleibt das Mikrofon stumm. Sonst ginge es irgendwann von selbst auf.
    private var lentUntil: Long? = null // So lange darf eine andere App das Mikrofon haben. Reisst unterdessen die Verbindung ab, beginnt das nicht von vorn.
    private var graceUntil: Long? = null // So lange wartet das Gespraech auf den Laptop.

    // --- Wuensche des Nutzers

    /** Hier reden: ein Gespraech beginnen oder den Ton herholen */
    fun talk() = step {
        if (here) return@step
        ended = false
        problem = ""
        parting = ""
        clickedUntil = body.now + PATIENCE
        if (line == Line.ONLINE && doubtful()) interrupt()
        if (line == Line.ONLINE) ask(Say.start()) else if (!trying) connect() else retry.reset()
    }

    /** Die Seitentaste: reden. Im Gespraech faellt sie Nova ins Wort, und wer stumm war, wird wieder gehoert. */
    fun press() = if (!here) talk() else step {
        if (calling) return@step
        if (line == Line.ONLINE) send(Say.interrupt())
        if (silent()) turn(on = false)
    }

    fun end() = step {
        val wanted = clickedUntil != null
        clickedUntil = null
        if (line == Line.ONLINE && (here || wanted || phase.phase != "off")) send(Say.stop())
        if (here || wanted) ended = true
        if (here) finish()
    }

    fun mute(on: Boolean) = step {
        if (here) setMuted(on) else if (line == Line.ONLINE) send(Say.mute(on))
    }

    /** Die Taste am Headset. Wer sie drueckt, sieht meist nicht hin, deshalb antwortet ein Ton. Hat gerade eine andere App den Ton, holt sie ihn zurueck. */
    fun toggle() = step { if (here) turn(on = torn || opening() || !silent()) }

    /** Vielleicht hat jemand am Headset gedrueckt. Dann ist es besser stumm als offen. `pressed`: Ziemlich sicher war es ein Druck, dann gehoert auch ein Ton dazu. */
    fun hush(pressed: Boolean = false) = step { if (here && (pressed || opening() || !silent())) turn(on = true) }

    /** Der Weg zum Headset ist abgerissen, oder er steht wieder. Ob das ein Druck war, zeigt sich erst Sekunden spaeter. Dann zaehlt, wie es beim Abriss stand,
        auch wenn inzwischen eine andere App den Ton hat. */
    fun torn(on: Boolean) {
        torn = on && (opening() || !silent())
    }

    fun mode(name: String) = step { if (line == Line.ONLINE) send(Say.mode(name)) }

    /** Fuer Erinnerungen und Wecker. Vor der Begruessung nicht: Der Laptop hielte es fuer alles, was sie zu sagen haben, und schickte seinen Plan zu frueh. */
    fun tell(text: String) = step { if (line == Line.ONLINE) send(text) }

    /** Die App ist zu sehen. Nur dann darf ein Knopf auf der Seite das Mikrofon oeffnen. */
    fun visible(on: Boolean) = step { visible = on }

    // --- Verbindung

    /** Lebt die Verbindung noch? Gefragt wird, wenn der Bildschirm angeht, die App aufgeht, und alle 15 Minuten. */
    fun check() = step { look() }

    fun net(news: NetStep) = step {
        when (news) {
            NetStep.NONE -> {}
            NetStep.WAIT -> {
                offline = true
                retryAt = null
            }
            NetStep.CHECK -> {
                offline = false
                look()
            }
            NetStep.REPLACE -> {
                offline = false
                misses = 0
                findAt = 0
                interrupt()
                connect()
            }
        }
    }

    fun opened() = step {
        heardAt = body.now
        greetBy = body.now + ANSWER
    }

    fun lost(trouble: Trouble) = step {
        trying = false
        failed = true
        greetBy = null
        askedAt = null
        interrupt()
        line = when (trouble) {
            Trouble.AWAY -> Line.AWAY
            Trouble.STRANGER -> Line.STRANGER
            Trouble.UNPAIRED -> Line.UNPAIRED
        }
        when {
            trouble == Trouble.AWAY -> retryAt = if (offline) null else retry.next(body.now)?.let { body.now + it }
            trouble == Trouble.STRANGER && here -> retryAt = null // In einem fremden Netz. Der naechste Wechsel fuehrt vielleicht wieder zum Laptop.
            else -> giveUp()
        }
        if (!offline && trouble != Trouble.UNPAIRED) missed(moved = trouble == Trouble.STRANGER)
    }

    /** Vielleicht hat der Laptop nur eine neue Adresse. Dass ein Versuch scheitert, kommt in jedem Funkloch vor, erst beim zweiten lohnt die Suche. */
    private fun missed(moved: Boolean) {
        misses++
        if (!moved && misses < 2 || body.now < findAt) return
        findAt = body.now + FIND_AGAIN
        body.find()
    }

    /** Ein Mikrofonblock ging hinaus. Kommt alle 32 ms, deshalb ohne den Rest von `step`. */
    fun sent() {
        sentAt = body.now
    }

    fun heard(text: String) = step {
        heardAt = body.now
        askedAt = null
        val message = read(text)
        subtitle.heard(message)
        when (message) {
            is Hello -> greet(message)
            is Devices -> {
                devices = message
                if (devices.holder != me) ended = false
            }
            is Phase -> {
                val waited = if (phase.phase == "loading") body.now - phaseAt else 0
                if (message.phase != phase.phase) phaseAt = body.now
                phase = message
                if (phase.phase == "off") ended = false else if (!ended) parting = ""
                hearing()
                if (waited >= LOADING && listening) owed = true // Ab jetzt kann man sprechen, auch ohne hinzusehen.
                if (phase.phase != "off") answer()
            }
            is Mode -> mode = message.mode
            is Muted -> elsewhereMuted = message.on
            // Das Handy steckt vielleicht in der Tasche.
            is Mute -> if (here) if (!message.on && silent() && !visible) turn(on = false) else setMuted(message.on)
            is SoundTo -> if (message.on) receive() else if (here) finish()
            is Duck -> body.duck(message.on)
            is Flush -> body.flush(message.id)
            is Plan -> {
                body.plan(message, shown)
                briefed = true
            }
            Quit -> if (here) farewell("Das Gespräch ist zu Ende, weil Nova am Laptop beendet wurde.") // Darauf zu warten lohnt nicht.
            Alive, Replaced, Cleared, UserDrop, is UserText, is AgentBegin, is AgentText, is AgentAudio, is Unknown -> {}
        }
    }

    // --- Ton

    /** So steht es um Mikrofon und Lautsprecher, zum ersten Mal, sobald sie offen sind. `trouble` sagt, warum das Mikrofon nicht gilt. Sprechen kann Nova dann trotzdem,
        ausser bei `still`. `fresh`: Aufnahme oder Tonweg haben neu begonnen. `call`: Der Nutzer telefoniert. `stranded`: Das Headset ging, und niemand hat das Handy gewaehlt.
        `claimed`: Das ist die Antwort auf `reclaim`. */
    fun sound(trouble: String = "", still: Boolean = false, fresh: Boolean = false, call: Boolean = false, stranded: Boolean = false, claimed: Boolean = false) = step {
        if (!here) return@step
        val before = listOf(silent(), this.still, alone)
        barred = trouble
        this.still = still
        calling = call
        waking = false
        if (claimed || trouble.isEmpty()) claiming = false
        if (call) {
            giveIn()
            torn = false // Den Weg zum Headset nahm der Anruf.
        }
        alone = stranded && (alone || muted && !this.stranded)
        this.stranded = stranded
        lentUntil = if (barred.isEmpty()) null else lentUntil ?: (body.now + BORROWED)
        if (barred.isEmpty() && line == Line.ONLINE) muteAt = null
        lentUntil?.let(::limit)
        if (barred.isNotEmpty() && !still && !muted && openAt.let { it != null && body.now - it < HASTY }) owed = true
        val anew = fresh || !ready
        ready = true
        if (alone && before[2] == false) body.quiet()
        if (anew || before != listOf(silent(), still, alone)) tellMicrophone(anew)
        answer()
    }

    /** Der Ton ist weg und kommt nicht wieder. */
    fun hungUp(why: String) = step {
        if (!here) return@step
        if (line == Line.ONLINE) send(Say.stop())
        ended = true
        clickedUntil = null
        finish(why)
    }

    /** Ton vom Laptop: Auch der zeigt, dass die Verbindung lebt. Kommt oft, deshalb ohne den Rest von `step`. */
    fun voice() {
        heardAt = body.now
        askedAt = null
    }

    /** So weit ist Nova an diesem Handy zu hoeren. Kommt oft, der Rest von `step` lohnt nur bei einem neuen Satz. */
    fun played(id: Long, samples: Long) {
        val before = subtitle.now
        subtitle.played(id, samples)
        if (subtitle.now != before) step {}
    }

    /** Der Wecker aus `Body.wake` */
    fun tick() = step {
        val now = body.now
        if (due(clickedUntil)) {
            clickedUntil = null
            seekAt = null
            if (!here && line != Line.ONLINE) ended = true // Haelt der Laptop spaeter noch ein Gespraech von vorher bereit, will es niemand mehr.
            problem = when {
                line == Line.ONLINE -> "Nova hat nicht geantwortet. Versuche es noch einmal."
                here -> "" // Das Gespraech wartet weiter. Dass der Laptop fehlt, sagt schon der Zustand.
                else -> "Der Laptop ist nicht erreichbar. Ist er an, und läuft Nova?"
            }
            answer()
        }
        if (due(seekAt)) {
            seekAt = null
            body.receipt(Tone.SEEKING)
        }
        if (due(muteAt)) {
            giveIn()
            answer()
        }
        if (due(restAt)) {
            restAt = null
            resting = true
            body.rest(true)
        }
        if (due(graceUntil)) {
            ended = true
            finish("Die Verbindung zum Laptop war zu lange weg. Das Gespräch ist beendet.")
        }
        if (due(greetBy) || due(askedAt?.plus(ANSWER))) {
            interrupt()
            connect()
        } else if (due(retryAt)) {
            connect(again = true)
        }
        if (here && line == Line.ONLINE && (now - sentAt >= BEAT || askedAt == null && now - heardAt >= SILENCE)) ask()
    }

    // --- Innen

    private fun greet(hello: Hello) {
        trying = false
        failed = false
        greetBy = null
        misses = 0
        findAt = 0
        retry.reset()
        if (hello.api != API) {
            line = Line.OUTDATED
            giveUp()
            problem =
                if (hello.api > API) "Nova am Laptop ist neuer als diese App. Installiere die neue Fassung der App."
                else "Nova am Laptop ist älter als diese App. Beende sie und starte dort start.cmd."
            body.drop()
            return
        }
        body.greeted()
        briefed = false
        line = Line.ONLINE
        problem = ""
        me = hello.you.device
        devices = hello.devices
        phase = Phase(hello.phase, hello.detail)
        mode = hello.mode
        elsewhereMuted = hello.muted
        val mine = devices.holder == me
        if (ended && mine) send(Say.stop()) else ended = false
        graceUntil = null
        muteAt = null
        lentUntil?.let(::limit)
        when {
            !here || mine -> {}
            devices.holder == null && clickedUntil == null -> farewell("Das Gespräch ging inzwischen zu Ende.")
            else -> finish() // Inzwischen redet jemand an einem anderen Geraet, oder es beginnt gleich ein neues.
        }
        if (clickedUntil != null && !here) ask(Say.start())
    }

    /** Der Laptop gibt diesem Handy den Ton. */
    private fun receive() {
        when {
            ended -> {} // Er weiss schon, dass hier Schluss ist.
            here -> {
                if (clickedUntil != null) muted = false
                clickedUntil = null
                seekAt = null
                if (ready) tellMicrophone(fresh = true)
                answer()
            }
            clickedUntil != null || visible -> {
                here = true
                problem = ""
                parting = ""
                muted = false
                clickedUntil = null
                body.open()
            }
            else -> send(Say.stop()) // Niemand hat das verlangt, etwa nach einem Absturz.
        }
    }

    /** Erreicht Nova den Laptop gerade nicht, geht das Mikrofon erst auf, wenn er wieder da ist, und nur bald. Stunden spaeter soll es das nicht von selbst tun. */
    private fun setMuted(on: Boolean) {
        if (calling) return // Danach ist es ohnehin stumm. Den Ton zurueckzuholen legte einen Anruf ueber das Internet auf.
        if (!on && silent() && line == Line.ONLINE && doubtful()) interrupt()
        val reach = !on && silent() && line != Line.ONLINE
        muted = on || reach
        clickedUntil = if (reach) body.now + PATIENCE else null
        seekAt = if (reach) body.now + PATIENCE_FOR_SILENCE else null
        owed = reach // Bis dahin sieht niemand mehr hin.
        untold = false
        torn = false
        if (!on) alone = false // Wer stumm bleibt, weiss noch nicht, dass Nova jetzt aus dem Handy spraeche.
        muteAt = null // Haelt etwas das Mikrofon weiter auf, beginnt die Frist mit der naechsten Meldung von vorn.
        lentUntil = null
        if (on) {
            waking = false
        } else if (resting) {
            resting = false
            waking = true
            body.rest(false)
        }
        body.decided()
        if (!ready) return // `sound` sagt es gleich mit.
        claiming = !on && barred.isNotEmpty()
        if (claiming) body.reclaim()
        if (reach) connect() // Auch wenn gerade ein Versuch laeuft: Haengt er, wartete der Druck auf den naechsten.
        if (!waking) tellMicrophone()
    }

    /** Geschaltet, ohne hinzusehen. Deshalb antwortet ein Ton. */
    private fun turn(on: Boolean) {
        if (calling) return
        setMuted(on)
        owed = true
        if (on || barred.isEmpty()) answer() // Ob eine andere App den Ton hergibt, sagt erst `sound`.
    }

    /** Nova schaltet sich selbst stumm. */
    private fun giveIn() {
        muteAt = null // Auch wenn sie es laengst ist: Eine abgelaufene Frist weckte sonst ohne Ende.
        if (muted && clickedUntil == null) return
        muted = true
        clickedUntil = null
        claiming = false
        seekAt = null
        untold = true
    }

    /** Dauert es laenger, bis Nova wieder zuhoeren kann, schaltet sie sich stumm. */
    private fun limit(until: Long) {
        if (!muted) muteAt = minOf(muteAt ?: Long.MAX_VALUE, until)
    }

    /** Der Ton zur Taste. Er kommt erst, wenn stimmt, was er sagt, und dann bleibt es auch dabei. */
    private fun answer() {
        if (untold && barred.isEmpty()) {
            untold = false
            owed = true
        }
        if (!owed || opening() || !silent() && !listening) return
        owed = false
        muted = silent()
        openAt = if (muted) null else body.now
        body.receipt(if (muted) Tone.MUTE else Tone.OPEN)
    }

    /** Der Nutzer hat das Mikrofon geoeffnet, es ist aber noch nicht so weit. */
    private fun opening() = clickedUntil != null || waking || claiming

    /** Auf die aelteste Frage kam zu lange nichts. Vielleicht ist die Leitung tot, und die App weiss es nur noch nicht. */
    private fun doubtful() = offline || askedAt.let { it != null && body.now - it >= SILENCE }

    /** Erst weghoeren und dann melden, beim Zuhoeren umgekehrt: Was vor `mic` ankommt, verwirft der Laptop. */
    private fun tellMicrophone(fresh: Boolean = false) {
        if (silent()) hearing()
        if (line == Line.ONLINE) send(Say.mic(on = !silent(), fresh, still || alone))
        hearing()
    }

    private fun silent() = muted || waking || barred.isNotEmpty()

    /** Waehrend das Modell laedt, hoert niemand zu. Dann bleibt der Ton am Handy. */
    private fun hearing() {
        val wanted = here && ready && line == Line.ONLINE && !silent() && phase.phase != "loading"
        if (wanted != listening) {
            listening = wanted
            body.listen(wanted)
        }
    }

    /** Die Verbindung ist weg. Das Gespraech wartet stundenlang, aber nach einer Weile stumm. */
    private fun interrupt() {
        val fresh = line == Line.ONLINE // Sonst ist es laengst still, und nur ein weiterer Versuch schlug fehl.
        line = Line.CONNECTING
        if (!here) return
        hearing()
        if (fresh && ready) body.quiet()
        if (graceUntil == null) graceUntil = body.now + STANDBY
        limit(body.now + GRACE)
    }

    /** Das Gespraech ging ohne Zutun des Nutzers zu Ende. Ohne Ton drueckte er spaeter ins Leere, und es begaenne Musik. */
    private fun farewell(why: String) {
        if (barred.isEmpty() && !alone) body.receipt(Tone.OVER)
        finish(why)
    }

    private fun finish(why: String = "") {
        parting = why
        here = false
        hearing()
        ready = false
        barred = ""
        still = false
        calling = false
        stranded = false
        alone = false
        resting = false
        waking = false
        claiming = false
        owed = owed && clickedUntil != null // Beginnt gleich ein neues, gilt der Druck dort.
        untold = false
        openAt = null
        torn = false
        seekAt = null
        muteAt = null
        lentUntil = null
        graceUntil = null
        body.close()
    }

    private fun giveUp() {
        if (clickedUntil != null) ended = true // Wie in `tick`
        clickedUntil = null
        retryAt = null
        if (here) finish()
    }

    private fun look() {
        if (line == Line.ONLINE) ask() else if (!trying) connect()
    }

    private fun connect(again: Boolean = false) {
        if (!again) {
            retry.reset()
            findAt = 0 // Jemand wartet, oder es gibt einen neuen Anlass. Vielleicht findet die Suche ihn jetzt.
        }
        trying = true
        retryAt = null
        greetBy = null
        askedAt = null
        line = if (failed) Line.AWAY else Line.CONNECTING // Sonst spraenge die Anzeige bei jedem Versuch hin und her.
        body.connect()
    }

    /** Kommt darauf nichts, ist die Leitung tot. */
    private fun ask(question: String = Say.alive()) {
        send(question)
        if (askedAt == null) askedAt = body.now
    }

    private fun send(text: String) {
        sentAt = body.now
        body.send(text)
    }

    private fun due(at: Long?) = at != null && body.now >= at

    private fun next(): Long? {
        val beating = here && line == Line.ONLINE
        return listOfNotNull(
            clickedUntil, seekAt, restAt, muteAt, graceUntil, greetBy, askedAt?.plus(ANSWER), retryAt,
            if (beating) sentAt + BEAT else null, if (beating && askedAt == null) heardAt + SILENCE else null,
        ).minOrNull()
    }

    private inline fun step(change: () -> Unit) {
        change()
        // Wer stumm ist, braucht keine Aufnahme. Solange sie laeuft, bekaeme jede andere App nur Stille, auch eine Sprachnachricht.
        if (!here || !ready || !muted || clickedUntil != null || resting) restAt = null else if (restAt == null) restAt = body.now + REST
        val state = Shown(
            line, phase.phase, phase.detail, mode, devices.nameOf(devices.holder), here, if (here) silent() else elsewhereMuted, clickedUntil != null,
            barred.ifEmpty { if (alone) ALONE else problem.ifEmpty { parting } }, if (here) subtitle.now else Sentence(), here && mode == "vision" && !visible,
            still = still || alone, unsettled = elsewhereMuted || !briefed,
            unfinished = here || ended || clickedUntil != null,
        )
        if (state != shown) {
            shown = state
            body.show(state)
        }
        body.wake(next()?.let { maxOf(0, it - body.now) })
    }

    private companion object {
        const val ALONE = "Das Headset ist weg. Hebe „Stumm“ auf, dann spricht Nova aus dem Handy."
        const val PATIENCE = 15_000L // So lange gilt ein Druck auf „Gespräch starten“ oder „Stumm aufheben“ ohne Laptop.
        const val PATIENCE_FOR_SILENCE = 1_500L // Meist ist die Verbindung bis dahin wieder da, dann genuegt der Ton „offen“.
        const val REST = 3_000L // Wer sich gleich wieder meldet, soll nicht warten, bis die Aufnahme laeuft.
        const val HASTY = 2_000L // Kam „offen“ gerade erst und stimmt doch nicht, sagt es gleich ein zweiter Ton. In der Tasche merkte es sonst niemand.
        const val GRACE = 30_000L // Vom WLAN ins VPN oder durch den Aufzug, ohne danach neu druecken zu muessen
        const val BORROWED = 600_000L // So lange darf eine andere App den Ton haben, ohne dass Nova danach stumm ist.
        const val STANDBY = 24 * 3_600_000L // Wie STANDBY in windows/agent/clients.py
        const val ANSWER = 10_000L
        const val FIND_AGAIN = 60_000L // Ist der Laptop nur aus, soll nicht bei jedem Versuch das ganze WLAN gefragt werden.
        const val BEAT = 1_000L // Nach 4 s Funkstille haelt der Laptop das Handy fuer weg.
        const val SILENCE = 2_000L // Spricht niemand, sagt der Laptop von selbst nichts. Dann muss man fragen.
        const val LOADING = 1_000L // Ist das Modell schon geladen, dauert es nur einen Augenblick.
    }
}
