/** „App und Ton“: was nur an diesem Handy gilt. Alles andere steht in den Einstellungen der Webseite. */
package de.codepopper.nova.setup

import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.media.AudioManager
import android.os.Bundle
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.rememberSliderState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.repeatOnLifecycle
import de.codepopper.nova.Core
import de.codepopper.nova.Diary
import de.codepopper.nova.Known
import de.codepopper.nova.Route
import de.codepopper.nova.SoundChoice
import de.codepopper.nova.Vault
import de.codepopper.nova.alarm.Hurdles
import de.codepopper.nova.alarm.planner
import de.codepopper.nova.core.Kind
import de.codepopper.nova.core.Laptop
import de.codepopper.nova.core.Obstacle
import de.codepopper.nova.core.Way
import de.codepopper.nova.core.missing
import de.codepopper.nova.core.problems
import de.codepopper.nova.core.words
import kotlin.math.roundToInt
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

class AppActivity : ComponentActivity() {
    private val choice by lazy { SoundChoice(this) }
    private val audio by lazy { getSystemService(AudioManager::class.java) }
    private var ways by mutableStateOf(emptyList<Way>())
    private var laptop by mutableStateOf<Laptop?>(null)
    private var hurdles by mutableStateOf(emptySet<Obstacle>())
    private var volume by mutableIntStateOf(0)
    private var manner by mutableIntStateOf(AudioManager.RINGER_MODE_NORMAL)
    private var lacks by mutableStateOf("")
    private var diary by mutableStateOf(emptyList<String>())

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        volume = audio.getStreamVolume(AudioManager.STREAM_ALARM)
        setContent {
            LaunchedEffect(Unit) {
                repeatOnLifecycle(Lifecycle.State.RESUMED) {
                    while (true) {
                        look()
                        delay(1_000)
                    }
                }
            }
            Screen()
        }
    }

    private suspend fun look() {
        lacks = missing(Checkup.read(this)).joinToString { it.title }
        diary = Diary.read().asReversed().take(SHOWN)
        withContext(Dispatchers.IO) { // Alle fragen Dienste von Android, das kann haengen.
            ways = Route.ways(audio)
            hurdles = Hurdles.read(this@AppActivity, planner.desk.value.plan.signal)
            volume = audio.getStreamVolume(AudioManager.STREAM_ALARM)
            manner = audio.ringerMode
            laptop = (Vault(this@AppActivity).laptop() as? Known.Found)?.laptop
        }
    }

    @Composable
    private fun Screen() = Page("App und Ton") {
        Hint("Das hier gilt nur an diesem Handy.")
        Sound()
        Alarms()
        LaptopBox()
        Box {
            Head("Einrichtung")
            Text(if (lacks.isEmpty()) "Alles ist eingerichtet." else "Es fehlt noch: $lacks.")
            SideButton("Ansehen") { setup(SetupActivity.CHECKS) }
        }
        DiaryBox()
        Hint("Nova-App ${packageManager.getPackageInfo(packageName, 0).versionName}")
        MainButton("Zurück zu Nova", press = ::finish)
    }

    @Composable
    private fun Sound() = Box {
        var way by remember { mutableStateOf(choice.way) }
        var turns by remember { mutableStateOf(choice.takeTurns) }
        Head("Womit du mit Nova sprichst")
        val names = ways.associate { it.kind to it.name }
        Column(Modifier.selectableGroup()) {
            for (kind in listOf(null) + Kind.entries.filter { it in names || it == way }) {
                val label = when (kind) {
                    null -> "Automatisch, zuerst ein Headset"
                    Kind.SPEAKER -> "Lautsprecher"
                    Kind.EARPIECE -> "Hörmuschel, wie beim Telefonieren"
                    Kind.BLE, Kind.BLUETOOTH -> "Bluetooth: ${names[kind] ?: "nicht verbunden"}"
                    Kind.USB -> "USB: ${names[kind] ?: "nicht angeschlossen"}"
                    Kind.CABLE -> "Kabel: ${names[kind] ?: "nicht angeschlossen"}"
                }
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 48.dp).selectable(kind == way, role = Role.RadioButton) {
                        way = kind
                        choice.way = kind
                        Core.engine?.voice?.tune()
                    },
                    Arrangement.spacedBy(12.dp), Alignment.CenterVertically,
                ) {
                    RadioButton(kind == way, onClick = null)
                    Text(label)
                }
            }
        }
        Row(
            Modifier.fillMaxWidth().heightIn(min = 48.dp).toggleable(turns, role = Role.Switch) {
                turns = it
                choice.takeTurns = it
                Core.engine?.voice?.tune()
            },
            Arrangement.spacedBy(12.dp), Alignment.CenterVertically,
        ) {
            Text("Nur abwechselnd sprechen", Modifier.weight(1f))
            Switch(turns, onCheckedChange = null)
        }
        Hint("Dann ruht das Mikrofon, solange Nova spricht. Nur nötig, wenn sie sich selbst hört und ins Wort fällt.")
        Hint("Play/Pause am Headset schaltet im Gespräch das Mikrofon stumm und wieder offen. Stumm darf es stundenlang bleiben.")
        Hint("Zwei absteigende Töne: stumm. Zwei aufsteigende: offen. Zweimal derselbe: Nova sucht noch den Laptop. Drei: Das Gespräch ist zu Ende.")
    }

    @Composable
    private fun Alarms() = Box {
        Head("Wecker und Erinnerungen")
        val sentences = problems(hurdles)
        for (sentence in sentences) Hint(sentence, alarm = true)
        if (sentences.isEmpty()) Hint("Sie melden sich hier auch ohne Laptop. Nichts steht ihnen im Weg.")
        if (manner == AudioManager.RINGER_MODE_VIBRATE) Hint("Das Handy steht auf Vibrieren. Erinnerungen vibrieren deshalb nur, Wecker klingeln trotzdem.")
        if (manner == AudioManager.RINGER_MODE_SILENT) Hint("Das Handy ist lautlos. Erinnerungen erscheinen deshalb still, Wecker klingeln trotzdem.")
        Text("Weckerlautstärke")
        val steps = audio.getStreamMinVolume(AudioManager.STREAM_ALARM)..audio.getStreamMaxVolume(AudioManager.STREAM_ALARM)
        val slider = rememberSliderState(volume.toFloat(), steps.last - steps.first - 1, steps.first.toFloat()..steps.last.toFloat())
        LaunchedEffect(volume) { if (!slider.isDragging) slider.value = volume.toFloat() } // Auch die Lautstaerketasten verstellen sie.
        Slider(
            slider,
            onValueChange = {
                slider.value = it
                audio.setStreamVolume(AudioManager.STREAM_ALARM, it.roundToInt(), 0)
            },
            Modifier.semantics { contentDescription = "Weckerlautstärke" },
        )
        if (Obstacle.UNDISTURBED in hurdles) SideButton("„Nicht stören“ einstellen") { open(Intent(Settings.ACTION_ZEN_MODE_PRIORITY_SETTINGS)) }
        SideButton("Meldungen und Töne einstellen") {
            open(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, packageName))
        }
    }

    private fun open(page: Intent) = try {
        startActivity(page)
    } catch (_: ActivityNotFoundException) {
        startActivity(Intent(Settings.ACTION_SETTINGS))
    }

    @Composable
    private fun LaptopBox() = Box {
        val shown by Core.shown.collectAsState()
        val desk by planner.desk.collectAsState()
        Head("Laptop")
        Text(laptop?.let { "${it.computer} unter ${it.address}" } ?: "Noch nicht gekoppelt.")
        if (laptop != null) Text(words(shown, desk.alarm).run { "$title. $text" })
        SideButton("Adresse ändern", laptop != null) { setup(SetupActivity.NEW_ADDRESS) }
        SideButton(if (laptop == null) "Koppeln" else "Neu koppeln") { setup("") }
    }

    @Composable
    private fun DiaryBox() = Box {
        Head("Tagebuch")
        Hint("Was zuletzt mit Ton, Tasten und Verbindung geschah, das Neueste zuerst. Es bleibt auf dem Handy und ist nach einem Neustart leer.")
        if (diary.isEmpty()) Text("Noch nichts.") else {
            Text(diary.joinToString("\n"), fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall)
            SideButton("Alles kopieren") {
                getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Nova", Diary.read().joinToString("\n")))
            }
        }
    }

    private fun setup(page: String) = startActivity(Intent(this, SetupActivity::class.java).putExtra(SetupActivity.PAGE, page))

    private companion object {
        const val SHOWN = 60
    }
}
