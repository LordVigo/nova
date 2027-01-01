/** Die Liste der Einrichtung: was erfuellt ist, was fehlt, und der Weg zur passenden Seite von Android. */
package de.codepopper.nova.setup

import android.Manifest.permission.POST_NOTIFICATIONS
import android.Manifest.permission.RECORD_AUDIO
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.SystemClock
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.width
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.colorResource
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.repeatOnLifecycle
import de.codepopper.nova.R
import de.codepopper.nova.core.Assistant
import de.codepopper.nova.core.Facts
import de.codepopper.nova.core.Point
import de.codepopper.nova.core.missing
import de.codepopper.nova.core.say
import kotlinx.coroutines.delay

/** Muss mit der Activity entstehen, denn nur dann lassen sich Rechte abfragen. */
class Checks(private val screen: ComponentActivity) {
    private var facts by mutableStateOf(Facts())
    private var askedAt = 0L
    private val ask = screen.registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        // Nach zweimal „Nicht zulassen“ fragt Android nicht mehr und lehnt sofort ab. Dann hilft nur noch die Seite der App.
        if (!granted && SystemClock.elapsedRealtime() - askedAt < 500) go(details())
    }

    @Composable
    fun Show(done: () -> Unit) = Page("Was Nova am Handy braucht") {
        LaunchedEffect(Unit) {
            screen.repeatOnLifecycle(Lifecycle.State.RESUMED) {
                while (true) { // Manches meldet Android niemandem, und der Assistent startet erst kurz nach der Wahl.
                    facts = Checkup.read(screen)
                    delay(1_000)
                }
            }
        }
        val missing = missing(facts)
        Hint(if (missing.isEmpty()) "Alles ist eingerichtet." else "Was fehlt, steht zuerst. Der Knopf führt jeweils auf die richtige Seite.")
        for (point in Point.entries.sortedBy { it !in missing }) Item(point, point !in missing)
        MainButton(if (missing.isEmpty()) "Zu Nova" else "Vorerst so lassen") {
            Checkup.accept(screen)
            done()
        }
    }

    @Composable
    private fun Item(point: Point, fine: Boolean) = Box {
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Text(if (fine) "✓" else "!", Modifier.width(16.dp).clearAndSetSemantics {}, colorResource(if (fine) R.color.both else R.color.alarm), fontWeight = FontWeight.Bold)
            Text(point.title, style = MaterialTheme.typography.titleMedium)
        }
        Text(say(point, facts))
        if (!fine) MainButton(if (point == Point.MICROPHONE || point == Point.NOTIFICATIONS) "Erlauben" else "Einstellen") { fix(point) }
        when {
            point == Point.ASSISTANT && facts.assistant != Assistant.OTHER -> {
                Hint("Ruft langes Drücken der Seitentaste etwas anderes, dann wähle dort „Digitaler Assistent“.")
                SideButton("Seitentaste einstellen") { go(Intent("com.samsung.android.intent.action.SIDE_KEY_LONG_PRESS_SETTINGS"), Intent(Settings.ACTION_SETTINGS)) }
            }
            point == Point.BATTERY && fine -> {
                Hint("Samsung legt selten geöffnete Apps trotzdem schlafen. Trage Nova deshalb auch in die Liste „Apps, die nie im Standby sind“ ein.")
                SideButton("Liste öffnen") {
                    go(Intent("com.samsung.android.sm.ACTION_OPEN_CHECKABLE_LISTACTIVITY").setPackage("com.samsung.android.lool").putExtra("activity_type", 2))
                }
            }
        }
    }

    private fun fix(point: Point) = when (point) {
        Point.MICROPHONE -> request(RECORD_AUDIO)
        Point.NOTIFICATIONS ->
            if (screen.checkSelfPermission(POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED)
                go(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, screen.packageName))
            else request(POST_NOTIFICATIONS)
        Point.BATTERY -> if (facts.restricted) go(details()) else go(mine(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS))
        // Eine Rueckfrage der App dafuer laesst Android nicht zu.
        Point.ASSISTANT -> go(Intent(Settings.ACTION_VOICE_INPUT_SETTINGS), Intent(Settings.ACTION_MANAGE_DEFAULT_APPS_SETTINGS))
        Point.FULL_SCREEN -> go(mine(Settings.ACTION_MANAGE_APP_USE_FULL_SCREEN_INTENT))
        Point.DATA -> go(mine(Settings.ACTION_IGNORE_BACKGROUND_DATA_RESTRICTIONS_SETTINGS))
    }

    private fun request(permission: String) {
        askedAt = SystemClock.elapsedRealtime()
        ask.launch(permission)
    }

    /** Die erste Seite, die es auf diesem Handy gibt */
    private fun go(vararg pages: Intent) {
        for (page in listOf(*pages, details())) {
            try {
                return screen.startActivity(page)
            } catch (_: ActivityNotFoundException) {
                continue
            }
        }
    }

    private fun details() = mine(Settings.ACTION_APPLICATION_DETAILS_SETTINGS)
    private fun mine(action: String) = Intent(action, Uri.fromParts("package", screen.packageName, null))
}
