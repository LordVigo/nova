/** Einrichtung: das Handy mit dem Laptop koppeln, ihm eine neue Adresse sagen und nachsehen, ob Nova alles darf. */
package de.codepopper.nova.setup

import android.app.Application
import android.content.Intent
import android.os.Bundle
import android.util.Log
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.KeyboardType
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.google.android.gms.common.moduleinstall.ModuleInstall
import com.google.android.gms.common.moduleinstall.ModuleInstallRequest
import com.google.mlkit.common.MlKitException
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import de.codepopper.nova.Core
import de.codepopper.nova.MainActivity
import de.codepopper.nova.Pairing
import de.codepopper.nova.Vault
import de.codepopper.nova.core.Address
import de.codepopper.nova.core.Line
import de.codepopper.nova.core.NoLink
import de.codepopper.nova.core.PairLink
import de.codepopper.nova.core.checkOf
import java.io.IOException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

sealed interface Step {
    data object Start : Step
    data object ByHand : Step

    /** Dem Handy fehlt nur der Beweis, dass es der richtige Rechner ist. Den liefert der Nutzer. */
    data class Compare(val link: PairLink) : Step
    data object NewAddress : Step

    /** Gekoppelt. Was fehlt noch, damit alles geht? */
    data object Check : Step
    data object Done : Step
}

/** Uebersteht das Auf- und Zuklappen, auch mitten im Koppeln. */
class SetupModel(app: Application) : AndroidViewModel(app) {
    private val pairing = Pairing(app)
    var step by mutableStateOf<Step>(Step.Start)
    var busy by mutableStateOf(false)
        private set
    var problem by mutableStateOf("")

    fun go(to: Step) {
        problem = ""
        step = to
    }

    fun scanned(text: String) = work {
        pairing.pair(PairLink.read(text))
        Step.Check
    }

    fun typed(address: String, code: String) = work {
        val (host, port) = Address.read(address)
        val digits = code.filterNot(Char::isWhitespace)
        if (!Regex("[0-9]{6}").matches(digits)) throw NoLink("Der Code hat sechs Ziffern.")
        Step.Compare(PairLink(host, port, digits, pairing.pin(Address(host, port)), ""))
    }

    fun compared(link: PairLink) = work {
        pairing.pair(link)
        Step.Check
    }

    fun moved(address: String) = work {
        pairing.move(Address.read(address))
        Step.Done
    }

    private fun work(job: () -> Step) {
        if (busy) return
        busy = true
        problem = ""
        viewModelScope.launch {
            try {
                step = withContext(Dispatchers.IO) { job() }
            } catch (error: NoLink) {
                problem = error.message.orEmpty()
            } catch (error: IOException) {
                problem = error.message.orEmpty()
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) { // Meist streikt der Schluesselspeicher. Ein Absturz naehme den Kern mit, samt laufendem Gespraech.
                Log.w("Nova", "Einrichtung misslungen", error)
                problem = "Das Handy konnte das nicht speichern. Versuche es noch einmal, beim Koppeln mit einem neuen Code."
            } finally {
                busy = false
            }
        }
    }
}

class SetupActivity : ComponentActivity() {
    private val model by viewModels<SetupModel>()
    private val checks = Checks(this)
    private val scanner by lazy {
        GmsBarcodeScanning.getClient(this, GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).enableAutoZoom().build())
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        if (savedInstanceState == null) {
            when (intent.getStringExtra(PAGE)) {
                NEW_ADDRESS -> model.go(Step.NewAddress)
                CHECKS -> model.go(Step.Check)
            }
            // Der Scanner gehoert zu den Google-Diensten und wird beim ersten Mal nachgeladen. Schlaegt das fehl, bleibt „Von Hand eingeben“.
            ModuleInstall.getClient(this).installModules(ModuleInstallRequest.newBuilder().addApi(scanner).build())
        }
        setContent { Screen() }
    }

    @Composable
    private fun Screen() {
        BackHandler(model.step is Step.ByHand || model.step is Step.Compare) { model.go(Step.Start) }
        LaunchedEffect(model.step) { if (model.step == Step.Done) open() }
        when (val step = model.step) {
            Step.Start, Step.Done -> Start()
            Step.ByHand -> ByHand()
            is Step.Compare -> Compare(step.link)
            Step.NewAddress -> NewAddress()
            Step.Check -> checks.Show(::open)
        }
    }

    @Composable
    private fun Start() = Page("Mit dem Laptop verbinden") {
        Hint("Nova läuft auf deinem Laptop. Dieses Handy wird ein Fenster in dasselbe Gespräch.")
        Box {
            Text("1. Öffne am Laptop die Seite von Nova.")
            Text("2. Drücke dort auf „Handy verbinden“.")
            Text("3. Scanne den Code, der dann erscheint.")
        }
        State()
        MainButton("Code scannen", !model.busy, ::scan)
        SideButton("Von Hand eingeben", !model.busy) { model.go(Step.ByHand) }
        val shown by Core.shown.collectAsState()
        if (Vault.isPaired(this@SetupActivity) && shown.line == Line.UNPAIRED) {
            Hint("Der Laptop kennt dieses Handy nicht mehr. Kopple es neu.")
        } else if (Vault.isPaired(this@SetupActivity)) {
            Hint("Das Handy ist schon gekoppelt. Hat der Laptop nur eine andere Adresse, musst du nicht neu koppeln.")
            SideButton("Adresse ändern", !model.busy) { model.go(Step.NewAddress) }
            SideButton("Zurück zu Nova", !model.busy, ::open)
        }
    }

    @Composable
    private fun ByHand() = Page("Von Hand eingeben") {
        var address by rememberSaveable { mutableStateOf("") }
        var code by rememberSaveable { mutableStateOf("") }
        Hint("Beides steht am Laptop im Fenster „Handy verbinden“.")
        Field("Adresse, zum Beispiel 192.168.178.30", address, KeyboardType.Uri) { address = it }
        Field("Code mit sechs Ziffern", code, KeyboardType.Number) { code = it }
        State()
        MainButton("Weiter", !model.busy && address.isNotBlank() && code.isNotBlank()) { model.typed(address, code) }
    }

    @Composable
    private fun Compare(link: PairLink) = Page("Ist das dein Laptop?") {
        Hint("Unter ${link.address} hat ein Rechner geantwortet. Vergleiche sein Prüfzeichen mit dem am Laptop, es steht dort neben dem Code.")
        Box { Text(checkOf(link.pin), style = MaterialTheme.typography.headlineSmall, fontFamily = FontFamily.Monospace) }
        State()
        MainButton("Es ist dasselbe, koppeln", !model.busy) { model.compared(link) }
        SideButton("Es ist ein anderes", !model.busy) {
            model.go(Step.Start)
            model.problem = "Dann antwortet unter dieser Adresse ein anderer Rechner. Es wurde nichts gekoppelt."
        }
    }

    @Composable
    private fun NewAddress() = Page("Neue Adresse") {
        var address by rememberSaveable { mutableStateOf("") }
        Hint("Sie steht am Laptop im Fenster „Handy verbinden“. Die Kopplung bleibt bestehen.")
        Field("Adresse, zum Beispiel 192.168.178.30", address, KeyboardType.Uri) { address = it }
        State()
        MainButton("Übernehmen", !model.busy && address.isNotBlank()) { model.moved(address) }
        SideButton("Neu koppeln", !model.busy) { model.go(Step.Start) }
    }

    @Composable
    private fun Field(label: String, value: String, keyboard: KeyboardType, change: (String) -> Unit) =
        OutlinedTextField(
            value, change, Modifier.fillMaxWidth(), label = { Text(label) }, singleLine = true, keyboardOptions = KeyboardOptions(keyboardType = keyboard),
        )

    @Composable
    private fun State() {
        if (model.busy) LinearProgressIndicator(Modifier.fillMaxWidth())
        if (model.problem.isNotEmpty()) Hint(model.problem, alarm = true)
    }

    private fun scan() {
        model.problem = ""
        scanner.startScan().addOnSuccessListener { model.scanned(it.rawValue.orEmpty()) }.addOnFailureListener { error ->
            val code = (error as? MlKitException)?.errorCode
            Log.i("Nova.Setup", "Scanner: $code, ${error.message}")
            // Schliesst man den Scanner mit der Zurueck-Geste, meldet er einen inneren Fehler, nur beim Kreuz einen Abbruch.
            if (code != MlKitException.CODE_SCANNER_CANCELLED && code != MlKitException.INTERNAL) {
                model.problem = "Der Scanner ist noch nicht bereit, er kommt beim ersten Mal von Google. " +
                    "Versuche es gleich noch einmal, oder gib den Code von Hand ein."
            }
        }
    }

    private fun open() {
        startActivity(Intent(this, MainActivity::class.java))
        finish()
    }

    companion object {
        const val PAGE = "page"
        const val NEW_ADDRESS = "address"
        const val CHECKS = "checks"
    }
}
