/** Zu sehen, wenn Novas Seite sich nicht laden laesst. */
package de.codepopper.nova.setup

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.withStarted
import de.codepopper.nova.Core
import de.codepopper.nova.MainActivity
import de.codepopper.nova.NovaService
import de.codepopper.nova.alarm.planner
import de.codepopper.nova.core.Line
import de.codepopper.nova.core.Shown
import de.codepopper.nova.core.presses
import de.codepopper.nova.core.words
import java.time.ZoneId
import kotlinx.coroutines.flow.dropWhile
import kotlinx.coroutines.flow.first

class AwayActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent { Screen(intent.getStringExtra(MainActivity.REASON).orEmpty()) }
    }

    override fun onStart() {
        super.onStart()
        NovaService.start(this)
    }

    @Composable
    private fun Screen(reason: String) {
        val shown by Core.shown.collectAsState()
        // Nur wer wirklich wieder da ist, oeffnet Nova. Steht die Verbindung und nur die Seite laedt nicht, ginge es sonst ewig im Kreis.
        LaunchedEffect(Unit) {
            Core.shown.dropWhile { it.line == Line.ONLINE }.first { it.line == Line.ONLINE }
            if (Core.visible && !lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) finish() // Nova liegt schon darueber.
            else withStarted { open() } // Verdeckt liesse Android es nicht zu, und danach waere gar keine Seite mehr da.
        }
        val line = if (reason == STRANGER) Line.STRANGER else shown.line
        when {
            reason == OLD_WEBVIEW -> Page("Android braucht ein Update") {
                Hint("„Android System WebView“ ist zu alt für Novas Oberfläche. Aktualisiere es im Play Store und öffne Nova danach neu.")
            }
            line == Line.STRANGER -> Page("Das ist nicht dein Laptop") {
                Hint(if (shown.line == Line.STRANGER) words(shown).text else "Unter seiner Adresse antwortet ein anderer Rechner. Nova verbindet sich nicht mit ihm.")
                Box { Text("Bist du in einem fremden WLAN? Dann schalte das VPN ein. Hat dein Laptop eine neue Adresse bekommen, trage sie hier ein.") }
                MainButton("Erneut versuchen") { open() }
                Talk(shown)
                SideButton("Adresse ändern") { setup(address = true) }
            }
            line == Line.UNPAIRED -> Page(words(shown).title) {
                Hint("${words(shown).text} Wahrscheinlich wurde es am PC entfernt.")
                MainButton("Neu koppeln") { setup(address = false) }
            }
            line == Line.OUTDATED -> Page(words(shown).title) { Hint(words(shown).text) }
            line == Line.ONLINE -> Page("Die Seite lädt nicht") {
                Hint("Der Laptop ist erreichbar, aber Novas Oberfläche kam nicht an.")
                MainButton("Erneut versuchen") { open() }
            }
            else -> Page(if (shown.here) words(shown).title else "Laptop nicht erreichbar") {
                LinearProgressIndicator(Modifier.fillMaxWidth())
                if (shown.here) Hint(words(shown).text)
                Hint("Nova versucht es weiter und öffnet sich, sobald der Laptop antwortet.")
                Box {
                    Text("Ist der Laptop an, und läuft Nova dort?")
                    Text("Ist das Handy im selben WLAN? Unterwegs brauchst du dein VPN.")
                }
                MainButton("Erneut versuchen") { NovaService.start(this@AwayActivity) }
                Talk(shown)
                Armed()
                SideButton("Adresse ändern") { setup(address = true) }
                SideButton("App und Ton") { startActivity(Intent(this@AwayActivity, AppActivity::class.java)) }
            }
        }
    }

    /** Ein Gespraech wartet auch dann, wenn die Seite fehlt. Dann geht hier, was sonst in der Benachrichtigung steht. */
    @Composable
    private fun Talk(shown: Shown) {
        if (shown.here) for ((label, act) in presses(shown)) SideButton(label) { NovaService.start(this, act) }
    }

    /** Was hier gestellt ist. Es zu aendern geht nur mit Laptop. */
    @Composable
    private fun Armed() {
        val desk by planner.desk.collectAsState()
        val lines = desk.lines(System.currentTimeMillis() / 1_000, ZoneId.systemDefault())
        if (lines.isNotEmpty()) Box {
            Head("Das meldet sich auch ohne Laptop")
            for (line in lines) Text(line)
        }
    }

    private fun open() {
        startActivity(Intent(this, MainActivity::class.java))
        finish()
    }

    private fun setup(address: Boolean) {
        startActivity(Intent(this, SetupActivity::class.java).putExtra(SetupActivity.PAGE, if (address) SetupActivity.NEW_ADDRESS else ""))
        finish()
    }

    companion object {
        const val STRANGER = "stranger"
        const val OLD_WEBVIEW = "webview"
    }
}
