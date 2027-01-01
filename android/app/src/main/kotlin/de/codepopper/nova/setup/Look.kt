/** So sehen die eigenen Seiten der App aus: dieselben Farben wie die Webseite. */
package de.codepopper.nova.setup

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.colorResource
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import de.codepopper.nova.R

@Composable
fun Look(content: @Composable () -> Unit) {
    val base = if (isSystemInDarkTheme()) darkColorScheme() else lightColorScheme()
    val text = colorResource(R.color.text)
    val ground = colorResource(R.color.ground)
    MaterialTheme(
        base.copy(
            primary = text, onPrimary = ground, secondary = colorResource(R.color.agent), secondaryContainer = colorResource(R.color.faint),
            surfaceContainerHighest = ground,
            background = ground, onBackground = text, surface = ground, onSurface = text, onSurfaceVariant = colorResource(R.color.muted),
            outline = colorResource(R.color.muted), outlineVariant = colorResource(R.color.faint), error = colorResource(R.color.alarm),
        ),
        content = content,
    )
}

/** Eine ganze Seite. Auf dem aufgeklappten Display bleibt sie schmal, damit sie lesbar ist. */
@Composable
fun Page(title: String, content: @Composable ColumnScope.() -> Unit) = Look {
    Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
        Column(Modifier.fillMaxSize().safeDrawingPadding().verticalScroll(rememberScrollState()), horizontalAlignment = Alignment.CenterHorizontally) {
            Column(Modifier.widthIn(max = 520.dp).fillMaxWidth().padding(24.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
                Text(title, Modifier.semantics { heading() }, style = MaterialTheme.typography.headlineMedium)
                content()
            }
        }
    }
}

@Composable
fun Box(content: @Composable ColumnScope.() -> Unit) = Card(
    Modifier.fillMaxWidth(),
    shape = RoundedCornerShape(8.dp),
    colors = CardDefaults.cardColors(colorResource(R.color.raised), MaterialTheme.colorScheme.onSurface),
) { Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp), content = content) }

@Composable
fun Head(text: String) = Text(text, Modifier.semantics { heading() }, style = MaterialTheme.typography.titleMedium)

@Composable
fun Hint(text: String, alarm: Boolean = false) =
    Text(text, color = if (alarm) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodyLarge)

@Composable
fun MainButton(label: String, enabled: Boolean = true, press: () -> Unit) =
    Button(press, Modifier.fillMaxWidth().heightIn(min = 52.dp), enabled, shape = RoundedCornerShape(6.dp)) { Text(label) }

@Composable
fun SideButton(label: String, enabled: Boolean = true, press: () -> Unit) =
    OutlinedButton(
        press, Modifier.fillMaxWidth().heightIn(min = 52.dp), enabled, shape = RoundedCornerShape(6.dp),
        colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.onSurface), // Grau saehe er aus wie abgeschaltet.
    ) { Text(label) }
