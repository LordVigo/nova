/** Koppeln und die Adresse des Laptops aendern. Wartet auf das Netz, also nie auf dem Hauptfaden aufrufen. */
package de.codepopper.nova

import android.annotation.SuppressLint
import android.content.Context
import android.os.Build
import android.provider.Settings
import de.codepopper.nova.core.Address
import de.codepopper.nova.core.Laptop
import de.codepopper.nova.core.PairLink
import de.codepopper.nova.core.Wire
import de.codepopper.nova.core.digest
import java.io.IOException
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody

/** Es hat nicht geklappt. Die Meldung ist ein Satz fuer den Nutzer. */
class Refused(message: String) : IOException(message)

class Pairing(private val context: Context) {
    private val vault = Vault(context)

    /** Der Code geht nur an den Rechner mit dem erwarteten Fingerabdruck. Bei jedem anderen scheitert schon der Handschlag. */
    fun pair(link: PairLink): Laptop {
        val body = buildJsonObject {
            put("code", link.code)
            put("name", Settings.Global.getString(context.contentResolver, Settings.Global.DEVICE_NAME) ?: Build.MODEL)
            put("kind", "app")
            put("install", install())
        }.toString().toRequestBody("application/json".toMediaType())
        val (status, answer) = ask(link.pin, Request.Builder().url("${link.origin}/api/pair").header("Origin", link.origin).post(body).build())
        if (status != 200) {
            throw Refused(answer.text("error").ifEmpty { "Der Laptop hat abgelehnt ($status). Drücke am PC auf „Neuer Code“ und versuche es noch einmal." })
        }
        val laptop = Laptop(answer.text("id"), link.address, link.port, link.pin, answer.text("token"), answer.text("computer"))
        if (laptop.id.isEmpty() || laptop.token.isEmpty()) throw Refused("Der Laptop hat unvollständig geantwortet. Läuft dort die neueste Nova?")
        vault.keep(laptop)
        vault.keepUnlock(answer.text("unlock"))
        settle()
        return laptop
    }

    /** Fingerabdruck dessen, der unter der Adresse antwortet. Geschickt wird ihm nichts. Ob er stimmt, vergleicht der Nutzer mit dem PC. */
    fun pin(address: Address): String {
        try {
            pinnedClient(null).newCall(Request.Builder().url(address.origin).build()).execute().close()
        } catch (error: IOException) {
            error.stranger()?.let { return it.seen }
            throw Refused(AWAY)
        }
        throw Refused("Dieser Rechner lässt sich nicht prüfen.") // Kann nicht sein: Ohne Fingerabdruck scheitert jeder Handschlag.
    }

    /** Derselbe Laptop unter einer neuen Adresse. Gekoppelt bleibt er. */
    fun move(address: Address): Laptop {
        val before = vault.laptop() as? Known.Found ?: throw Refused("Das Handy ist nicht gekoppelt.")
        val laptop = before.laptop.copy(address = address.host, port = address.port)
        ask(laptop.pin, laptop.request("/").build())
        if (vault.laptop() != before) throw Refused("Das Handy wurde inzwischen neu gekoppelt.") // Sonst waere die neue Kopplung wieder weg.
        vault.keep(laptop)
        settle()
        return laptop
    }

    private fun settle() {
        StopMark.clear(context)
        Core.engine?.moved() ?: Standby.start(context)
    }

    private fun ask(pin: String, request: Request): Pair<Int, JsonObject> = try {
        pinnedClient(pin).newCall(request).execute().use { answer ->
            answer.code to (runCatching { Wire.parseToJsonElement(answer.body.string()) as? JsonObject }.getOrNull() ?: JsonObject(emptyMap()))
        }
    } catch (error: IOException) {
        throw Refused(if (error.stranger() != null) "Das ist nicht dein Laptop. Unter dieser Adresse antwortet ein anderer Rechner." else AWAY)
    }

    private fun JsonObject.text(name: String) = (this[name] as? JsonPrimitive)?.contentOrNull.orEmpty()

    /** Daran erkennt der Laptop dieses Handy beim naechsten Koppeln wieder, statt es ein zweites Mal aufzuschreiben. */
    @SuppressLint("HardwareIds") // Geht nur als Pruefsumme und nur an den eigenen Laptop.
    private fun install() = digest("${Settings.Secure.getString(context.contentResolver, Settings.Secure.ANDROID_ID)}/${context.packageName}".toByteArray())

    private companion object {
        const val AWAY = "Der Laptop antwortet nicht. Läuft Nova dort, und ist das Handy im selben WLAN oder im VPN?"
    }
}
