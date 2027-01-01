/** Novas Webseite, geladen vom Laptop. Laeuft im eigenen Prozess „:ui“ und weiss vom Kern nur, wer der Laptop ist und was dem Handy fehlt. */
package de.codepopper.nova

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.content.res.Configuration
import android.net.Uri
import android.os.Bundle
import android.os.IBinder
import android.os.RemoteException
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.webkit.CookieManager
import android.webkit.PermissionRequest
import android.webkit.WebChromeClient
import android.webkit.WebView
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts.RequestPermission
import androidx.core.graphics.Insets
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsCompat.Type
import androidx.core.view.updatePadding
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import de.codepopper.nova.core.API
import de.codepopper.nova.core.Act
import de.codepopper.nova.core.Laptop
import de.codepopper.nova.core.Line
import de.codepopper.nova.core.Shown
import de.codepopper.nova.core.Wire
import de.codepopper.nova.core.words
import de.codepopper.nova.setup.AppActivity
import de.codepopper.nova.setup.AwayActivity
import de.codepopper.nova.setup.SetupActivity
import java.util.concurrent.Executors
import kotlinx.coroutines.launch
import org.json.JSONObject

class MainActivity : ComponentActivity(), PinnedWebClient.Screen {
    private lateinit var frame: FrameLayout
    private val aside = Executors.newSingleThreadExecutor()
    private var laptop: Laptop? = null
    private var web: WebView? = null
    private var bridge: Bridge? = null
    private var unlocker: Unlocker? = null
    private var downloads: Downloads? = null
    private var hint = "" // Was dem Handy fehlt. Die Seite zeigt es ganz oben.
    private val crashes = mutableListOf<Long>()
    private val tooLong = Runnable { failed(stranger = false) }
    private var waiting: View? = null // „Nova verbindet sich“, steht hinter dem WebView.
    private val slow = Runnable { showWaiting() } // Kaeme es sofort, blitzte es bei jedem Oeffnen auf.
    private var asked: PermissionRequest? = null // Die Seite will filmen und wartet auf den Nutzer.
    private var asking = false // Android fragt ihn gerade. Eine zweite Frage zugleich lehnte es ungesehen ab.
    private val askCamera = registerForActivityResult(RequestPermission()) { allowed ->
        asking = false
        asked?.run { if (allowed) grant(resources) else deny() }
        asked = null
    }

    /** Eingeschaltet nur, solange die Seite einen Dialog oder das Menue offen hat. Sonst gilt die Geste des Systems samt ihrer Vorschau. */
    private val back = object : OnBackPressedCallback(false) {
        override fun handleOnBackPressed() {
            bridge?.tell("back")
        }
    }

    /** Besteht nur, solange die App zu sehen ist. Daran erkennt der Kern, dass er das Mikrofon oeffnen darf. */
    private val core = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName, binder: IBinder) { // Kommt auf `aside`, der Aufruf wartet auf den Kern.
            val (said, hint) = try {
                ICore.Stub.asInterface(binder).run {
                    wake()
                    laptop() to hint()
                }
            } catch (error: RemoteException) {
                return Unit.also { Log.w(TAG, "Der Kern ist weg", error) } // Android verbindet von selbst neu.
            } catch (error: IllegalStateException) { // Der Schluesselspeicher streikt gerade.
                return runOnUiThread { failed(stranger = false) }
            }
            runOnUiThread {
                know(if (said.isEmpty()) null else Wire.decodeFromString(Laptop.serializer(), said))
                if (hint != this@MainActivity.hint) bridge?.tell("hint", "text" to hint)
                this@MainActivity.hint = hint
            }
        }

        override fun onServiceDisconnected(name: ComponentName) = Unit
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        frame = FrameLayout(this)
        setContentView(frame)
        paint()
        ViewCompat.setOnApplyWindowInsetsListener(frame, ::fit) // Am Behaelter: Am WebView ersetzte er dessen eigene Verarbeitung.
        onBackPressedDispatcher.addCallback(this, back)
    }

    override fun onStart() {
        super.onStart()
        web?.onResume()
        bindService(Intent(this, CoreService::class.java), Context.BIND_AUTO_CREATE, aside, core)
    }

    /** Der Kern hat den Laptop unter einer neuen Adresse gefunden, waehrend die Seite zu sehen ist. */
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        if (!lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) return
        unbindService(core)
        bindService(Intent(this, CoreService::class.java), Context.BIND_AUTO_CREATE, aside, core)
    }

    override fun onStop() {
        unbindService(core)
        unlocker?.cancel()
        web?.onPause()
        super.onStop()
    }

    override fun onDestroy() {
        close()
        aside.shutdown()
        super.onDestroy()
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        enableEdgeToEdge() // Die Symbole der Statusleiste richten sich nach hell und dunkel.
        paint()
    }

    private fun know(now: Laptop?) {
        if (isFinishing || !lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) return
        if (now == null) leave(SetupActivity::class.java) else if (web == null || now != laptop) open(now)
    }

    /** Die Tastatur verkleinert den Behaelter. Leisten und Kerbe regelt die Seite mit env(). */
    private fun fit(view: View, insets: WindowInsetsCompat): WindowInsetsCompat {
        val keyboard = insets.getInsets(Type.ime()).bottom
        view.updatePadding(bottom = keyboard)
        val rest = WindowInsetsCompat.Builder(insets).setInsets(Type.ime(), Insets.NONE)
        if (keyboard > 0) {
            for (type in intArrayOf(Type.navigationBars(), Type.displayCutout())) {
                val old = insets.getInsets(type)
                rest.setInsets(type, Insets.of(old.left, old.top, old.right, 0)) // Liegt schon unter der Tastatur.
            }
        }
        return rest.build()
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun open(laptop: Laptop) {
        close()
        this.laptop = laptop
        val version = WebView.getCurrentWebViewPackage()?.versionName?.substringBefore('.')?.toIntOrNull() ?: 0
        if (version < OLDEST_WEBVIEW) return leave(AwayActivity::class.java, AwayActivity.OLD_WEBVIEW)
        val web = WebView(this) // Mit dieser Activity: An ihrem Thema haengt, ob die Seite hell oder dunkel ist.
        this.web = web
        web.visibility = View.INVISIBLE // Bis `appeared`, sonst blitzt es weiss.
        web.settings.run {
            javaScriptEnabled = true
            domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = false
            allowFileAccess = false
            allowContentAccess = false
            setGeolocationEnabled(false)
        }
        web.setRendererPriorityPolicy(WebView.RENDERER_PRIORITY_IMPORTANT, true) // Verdeckt darf Android ihn beenden.
        web.webViewClient = PinnedWebClient(laptop, this)
        web.webChromeClient = Eyes(laptop)
        bridge = Bridge(web, laptop, ::act)
        unlocker = Unlocker(this, laptop)
        frame.addView(web, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        paint()
        web.clearSslPreferences() // Sonst gaelte ein frueher angenommenes Zertifikat ungefragt weiter.
        frame.postDelayed(tooLong, PATIENCE)
        frame.postDelayed(slow, 1_000)
        val cookies = CookieManager.getInstance()
        cookies.removeAllCookies { // Es gibt nur unseres, vielleicht noch unter der alten Adresse.
            cookies.setCookie("${laptop.origin}/", "agent_device=${laptop.token}; Path=/; Max-Age=31536000; Secure; HttpOnly; SameSite=Lax") { taken ->
                if (this.web === web) if (taken) web.loadUrl("${laptop.origin}/") else failed(stranger = false)
            }
        }
    }

    private fun close() {
        frame.removeCallbacks(tooLong)
        hideWaiting()
        val old = web ?: return
        web = null
        bridge = null
        unlocker?.cancel()
        asked = null
        back.isEnabled = false
        frame.removeView(old) // Erst aushaengen, dann zerstoeren.
        old.destroy()
    }

    private fun showWaiting() {
        val color = getColor(R.color.text)
        waiting = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(TextView(context).apply {
                text = words(Shown(Line.CONNECTING)).title
                textSize = 20f
                setTextColor(color)
            })
            addView(ProgressBar(context, null, android.R.attr.progressBarStyleHorizontal).apply {
                isIndeterminate = true
                indeterminateTintList = ColorStateList.valueOf(color)
            })
            frame.addView(this, 0, FrameLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT, Gravity.CENTER))
        }
    }

    private fun hideWaiting() {
        frame.removeCallbacks(slow)
        waiting?.let(frame::removeView)
        waiting = null
    }

    private fun paint() = getColor(R.color.ground).let {
        frame.setBackgroundColor(it)
        web?.setBackgroundColor(it)
    }

    /** Was die Seite will. Auf alles mit einer Nummer bekommt sie genau eine Antwort. */
    private fun act(type: String, message: JSONObject, answer: Answer) {
        when (type) {
            "ready" -> bridge?.run {
                frame.removeCallbacks(tooLong) // Erst jetzt: Fehlt der Seite ein Skript, ist sie zwar zu sehen, aber kein Knopf tut etwas.
                back.isEnabled = false // Die Seite ist frisch geladen, offen ist dort nichts mehr.
                downloads = laptop?.let { Downloads(this@MainActivity, it) }
                tell("app", "api" to API, "version" to packageManager.getPackageInfo(packageName, 0).versionName)
                tell("hint", "text" to hint)
            }
            "back" -> back.isEnabled = message.optBoolean("open")
            "openApp" -> startActivity(Intent(this, AppActivity::class.java))
            "end" -> NovaService.start(this, Act.END) // Den Knopf zeigt die Seite, wenn der Laptop fehlt. Der Kern merkt es sich, bis er wieder da ist.
            "openSetup" -> when (message.optString("reason")) {
                "pairing" -> leave(SetupActivity::class.java)
                "camera" -> startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null)))
                else -> startActivity(Intent(this, SetupActivity::class.java).putExtra(SetupActivity.PAGE, SetupActivity.CHECKS))
            }
            "unlock" -> unlocker?.run { lifecycleScope.launch { answer("unlocked", ask().await()) } }
            "download" -> downloads?.run {
                lifecycleScope.launch { answer("downloaded", fetch(message.optInt("n"), message.optString("path"), message.optString("name"))) }
            }
            "open" -> downloads?.let { answer("opened", it.open(message.optInt("file"))) }
        }
    }

    /** Die Seite darf filmen, aber nie mithoeren: Das Mikrofon gehoert dem Kern. Gefragt wird erst, wenn sie die Kamera wirklich braucht. */
    private inner class Eyes(private val laptop: Laptop) : WebChromeClient() {
        override fun onPermissionRequest(request: PermissionRequest) {
            val film = arrayOf(PermissionRequest.RESOURCE_VIDEO_CAPTURE)
            when {
                !laptop.owns(request.origin) || !request.resources.contentEquals(film) -> request.deny()
                checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED -> request.grant(film)
                else -> {
                    asked?.deny()
                    asked = request
                    if (!asking) askCamera.launch(Manifest.permission.CAMERA)
                    asking = true
                }
            }
        }

        override fun onPermissionRequestCanceled(request: PermissionRequest) {
            if (asked === request) asked = null
        }
    }

    override fun appeared() {
        hideWaiting()
        web?.visibility = View.VISIBLE
    }

    override fun failed(stranger: Boolean) {
        if (isFinishing) return
        frame.post(::close) // Nicht mitten in einem Rueckruf des WebView
        if (!lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) return // Verdeckt oeffnet Android nichts. Beim Zurueckkehren versucht `know` es neu.
        leave(AwayActivity::class.java, if (stranger) AwayActivity.STRANGER else "")
    }

    override fun outside(address: Uri) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, address))
        } catch (error: ActivityNotFoundException) {
            Log.w(TAG, "Kein Browser", error)
        }
    }

    override fun crashed(view: WebView) {
        if (view !== web) return
        close()
        val now = SystemClock.elapsedRealtime()
        crashes += now
        if (crashes.count { now - it < 60_000 } > 3) return failed(stranger = false)
        if (lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) laptop?.let(::open) // Verdeckt baut erst `know` neu, beim Zurueckkehren.
    }

    /** Diese Seite schliesst sich, sonst schickte einen die Zurueck-Geste im Kreis. Die andere oeffnet sie wieder, sobald es geht. Liegt sie schon darunter,
        kommt sie nach vorn, die Einrichtung mitten in dem, was dort gerade geschieht. */
    private fun leave(to: Class<out Activity>, reason: String = "") {
        val keep = if (to == SetupActivity::class.java) Intent.FLAG_ACTIVITY_SINGLE_TOP else 0
        startActivity(Intent(this, to).putExtra(REASON, reason).addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or keep))
        finish()
    }

    companion object {
        const val REASON = "reason"
        private const val TAG = "Nova.Main"
        private const val OLDEST_WEBVIEW = 144 // Aeltere melden der Seite keine Raender fuer Leisten und Kerbe.
        private const val PATIENCE = 15_000L // Von sich aus wartete der WebView weit laenger auf einen Laptop, der aus ist.
    }
}
