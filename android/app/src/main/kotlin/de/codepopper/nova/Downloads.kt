/** Holt Dateien, die Nova geschrieben hat, nach „Downloads“ und oeffnet sie. Eine Berechtigung braucht die App dafuer nicht. */
package de.codepopper.nova

import android.content.ActivityNotFoundException
import android.content.Intent
import android.net.Uri
import android.os.Environment
import android.provider.MediaStore
import android.provider.MediaStore.MediaColumns
import android.util.Log
import androidx.activity.ComponentActivity
import androidx.core.content.contentValuesOf
import androidx.lifecycle.Lifecycle
import de.codepopper.nova.core.Laptop
import de.codepopper.nova.core.fileName
import de.codepopper.nova.core.isNovaFile
import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody
import okhttp3.ResponseBody.Companion.toResponseBody
import org.json.JSONObject

/** Gilt fuer eine geladene Seite. Unter der Nummer, mit der sie eine Datei bestellt hat, laesst sie sie spaeter oeffnen. */
class Downloads(private val activity: ComponentActivity, private val laptop: Laptop) {
    private val resolver = activity.contentResolver
    private val views = mutableMapOf<Int, Intent>()

    /** Ergibt null, wenn die Datei in „Downloads“ liegt, sonst einen Satz fuer die Seite. */
    suspend fun fetch(number: Int, path: String, name: String): String? = try {
        if (!isNovaFile(path)) throw Refused("Herunterladen lassen sich nur Dateien, die Nova geschrieben hat.")
        views[number] = withContext(Dispatchers.IO) {
            val patient = pinnedClient(laptop.pin).newBuilder().readTimeout(60, TimeUnit.SECONDS).build() // PDF und Word entstehen erst jetzt.
            patient.call(laptop.request(path).build(), "Die Datei lässt sich gerade nicht erzeugen. Einzelheiten stehen am PC in logs/agent.log.")
                .use { keep(it.body, name) }
        }
        null
    } catch (refused: Refused) {
        refused.message
    }

    /** Oeffnet, was unter dieser Nummer heruntergeladen wurde. Ergibt null oder einen Satz fuer die Seite. */
    fun open(number: Int): String? {
        val view = views[number] ?: return GONE
        // Zweimal getippt, sonst laege sie zweimal uebereinander: Fuer die andere App haelt Android diese hier schon an.
        if (activity.lifecycle.currentState != Lifecycle.State.RESUMED) return null
        try {
            activity.startActivity(view)
        } catch (_: ActivityNotFoundException) {
            return "Auf dem Handy gibt es keine App, die das öffnet. Die Datei liegt in „Downloads“."
        } catch (_: SecurityException) { // Der Nutzer hat sie inzwischen geloescht, dann darf die App sie nicht mehr weiterreichen.
            return GONE
        }
        return null
    }

    /** Andere Apps sehen die Datei erst, wenn sie ganz da ist. */
    private fun keep(body: ResponseBody, name: String): Intent {
        // Mit „charset“ dahinter erkennt Android die Endung nicht.
        val type = body.contentType()?.let { "${it.type}/${it.subtype}" } ?: "application/octet-stream"
        var target: Uri? = null
        try {
            val row = contentValuesOf(
                MediaColumns.DISPLAY_NAME to fileName(name), MediaColumns.MIME_TYPE to type,
                MediaColumns.RELATIVE_PATH to Environment.DIRECTORY_DOWNLOADS, MediaColumns.IS_PENDING to 1,
            )
            target = resolver.insert(MediaStore.Downloads.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY), row)!!
            resolver.openOutputStream(target)!!.use { body.byteStream().copyTo(it) }
            resolver.update(target, contentValuesOf(MediaColumns.IS_PENDING to 0), null, null)
            return Intent(Intent.ACTION_VIEW).setDataAndType(target, type).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        } catch (error: Exception) { // Der Speicher ist voll, oder es gibt den Namen schon zu oft.
            Log.w(TAG, "Nicht abgelegt", error)
            target?.let { resolver.delete(it, null, null) }
            throw Refused("Die Datei ließ sich nicht in „Downloads“ ablegen. Versuche es noch einmal, oder schaffe dort Platz.")
        }
    }

    private companion object {
        const val TAG = "Nova.Downloads"
        const val GONE = "Die Datei ist nicht mehr da. Lade sie noch einmal herunter."
    }
}

/** Ein Aufruf beim Laptop, auch fuer Unlocker.kt. Klappt er nicht, steht in `Refused`, was zu tun ist.
    Die Antwort ist schon ganz gelesen, sonst hielte `keep` einen Abriss mittendrin fuer einen vollen Speicher. */
fun OkHttpClient.call(request: Request, otherwise: String): Response {
    val answer = try {
        newCall(request).execute().use { it.newBuilder().body(it.body.bytes().toResponseBody(it.body.contentType())).build() }
    } catch (error: IOException) {
        throw Refused(
            if (error.stranger() != null) "Unter der Adresse deines Laptops antwortet ein anderer Rechner. Versuche es zu Hause oder im VPN noch einmal."
            else "Der Laptop antwortet nicht. Läuft Nova dort, und ist das Handy im selben WLAN oder im VPN?",
        )
    }
    if (answer.isSuccessful) return answer
    throw Refused(runCatching { JSONObject(answer.use { it.body.string() }).getString("error") }.getOrDefault(otherwise))
}
