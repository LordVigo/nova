/** Schaltet am Laptop die Einrichtung der MCP-Server frei. Das Geheimnis dafuer gibt das Handy nur nach Fingerabdruck oder PIN heraus.
    Die Seite sieht es nie. */
package de.codepopper.nova

import android.hardware.biometrics.BiometricManager.Authenticators
import android.hardware.biometrics.BiometricPrompt
import android.os.CancellationSignal
import android.util.Log
import androidx.activity.ComponentActivity
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import de.codepopper.nova.core.Laptop
import javax.crypto.Cipher
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject

class Unlocker(private val activity: ComponentActivity, private val laptop: Laptop) {
    private val vault = Vault(activity)
    private var asking: Deferred<String?>? = null
    private var stop: () -> Unit = {}

    /** Ergibt null, wenn der Laptop freigeschaltet hat, sonst einen Satz fuer die Seite. Bittet sie zweimal zugleich, genuegt eine Bestaetigung fuer beides. */
    fun ask(): Deferred<String?> = asking?.takeIf { it.isActive } ?: activity.lifecycleScope.async {
        try {
            val secret = standIn() ?: secret()
            withContext(Dispatchers.IO) { send(secret) }
            null
        } catch (refused: Refused) {
            refused.message
        }
    }.also { asking = it }

    /** Die App ist nicht mehr zu sehen. */
    fun cancel() = stop()

    private suspend fun secret(): String {
        val cipher = withContext(Dispatchers.IO) {
            try {
                vault.unlockCipher()
            } catch (error: Exception) { // Der Schluesselspeicher streikt gerade.
                Log.w(TAG, "Der Schluessel ist nicht zu haben", error)
                throw Refused("Das Handy ist gerade beschäftigt. Versuche es gleich noch einmal.")
            }
        } ?: throw Refused("Richte eine Displaysperre ein und kopple das Handy danach neu.")
        if (!confirmed(cipher)) throw Refused("Ohne Bestätigung lassen sich MCP-Server am Handy nicht einrichten.")
        return withContext(Dispatchers.IO) {
            try {
                vault.unlockSecret(cipher)
            } catch (error: Exception) {
                Log.w(TAG, "Das Geheimnis geht nicht auf", error)
                throw Refused(FAILED)
            }
        }
    }

    private suspend fun confirmed(cipher: Cipher): Boolean {
        if (!activity.lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) return false // Sonst fragte Android ueber einer fremden App.
        val answer = CompletableDeferred<Boolean>()
        val signal = CancellationSignal()
        stop = { if (answer.complete(false)) signal.cancel() } // Die Seite soll nicht darauf warten muessen, dass Android den Abbruch meldet.
        BiometricPrompt.Builder(activity).setTitle("MCP-Server einrichten").setSubtitle("Gilt zehn Minuten")
            .setAllowedAuthenticators(Authenticators.BIOMETRIC_STRONG or Authenticators.DEVICE_CREDENTIAL).build()
            .authenticate(BiometricPrompt.CryptoObject(cipher), signal, activity.mainExecutor, object : BiometricPrompt.AuthenticationCallback() {
                override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                    answer.complete(true)
                }

                override fun onAuthenticationError(code: Int, text: CharSequence?) {
                    Log.i(TAG, "Nicht bestaetigt, Grund $code") // Die Seite sagt immer dasselbe, der Grund steht nur hier.
                    answer.complete(false)
                }
            })
        return answer.await()
    }

    private fun send(secret: String) {
        val body = JSONObject().put("secret", secret).toString().toRequestBody("application/json".toMediaType())
        pinnedClient(laptop.pin).call(laptop.request("/api/unlock").post(body).build(), FAILED).close()
    }

    private companion object {
        const val TAG = "Nova.Unlock"
        const val FAILED = "Das Freischalten hat nicht geklappt. Versuche es noch einmal. Bleibt das so, kopple das Handy neu."
    }
}
