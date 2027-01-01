/** Was die App vom Laptop weiss, verschluesselt mit einem Schluessel, der das Handy nie verlaesst. */
package de.codepopper.nova

import android.content.Context
import android.os.UserManager
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyPermanentlyInvalidatedException
import android.security.keystore.KeyProperties
import android.util.AtomicFile
import androidx.annotation.WorkerThread
import de.codepopper.nova.core.Laptop
import de.codepopper.nova.core.Wire
import java.io.File
import java.io.IOException
import java.security.GeneralSecurityException
import java.security.InvalidKeyException
import java.security.KeyFactory
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.PrivateKey
import java.security.ProviderException
import java.security.UnrecoverableKeyException
import java.security.spec.MGF1ParameterSpec
import java.security.spec.X509EncodedKeySpec
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.OAEPParameterSpec
import javax.crypto.spec.PSource

sealed interface Known {
    /** Vor dem ersten Entsperren, oder der Schluesselspeicher streikt gerade: wieder fragen, nie loeschen. */
    data object Later : Known

    /** Nicht gekoppelt, oder der Schluessel ist weg */
    data object Nobody : Known
    data class Found(val laptop: Laptop) : Known
}

/** Alles ausser `isPaired` fragt den Schluesselspeicher und kann dauern, also nie auf dem Hauptfaden. */
@WorkerThread
class Vault(context: Context) {
    private val app = context.applicationContext
    private val keys by lazy { KeyStore.getInstance(STORE).apply { load(null) } }

    fun laptop(): Known = try {
        if (!app.getSystemService(UserManager::class.java).isUserUnlocked) Known.Later
        else Known.Found(Wire.decodeFromString(Laptop.serializer(), unseal(file(LAPTOP).readBytes())))
    } catch (error: Exception) { // Nur diese drei gehen von selbst vorbei.
        if (error is ProviderException || error is UnrecoverableKeyException || error is InvalidKeyException) Known.Later else Known.Nobody
    }

    fun keep(laptop: Laptop) {
        val key = keys.getKey(LAPTOP, null) as? SecretKey ?: KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, STORE).run {
            // Ohne Anmeldung und ohne setUnlockedDeviceRequired: Der Dienst verbindet sich auch bei gesperrtem Handy.
            init(
                KeyGenParameterSpec.Builder(LAPTOP, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT).setKeySize(256)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build(),
            )
            generateKey()
        }
        // Den Anfangswert waehlt der Schluesselspeicher, einen eigenen lehnt er ab.
        val cipher = Cipher.getInstance(AES).apply { init(Cipher.ENCRYPT_MODE, key) }
        write(LAPTOP, cipher.iv + cipher.doFinal(Wire.encodeToString(Laptop.serializer(), laptop).toByteArray()))
    }

    private fun unseal(bytes: ByteArray): String {
        val key = keys.getKey(LAPTOP, null) as? SecretKey ?: throw NoSuchElementException(LAPTOP) // Hier nie einen neuen anlegen
        return String(Cipher.getInstance(AES).apply { init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, bytes, 0, IV)) }.doFinal(bytes, IV, bytes.size - IV))
    }

    /** Damit laesst sich spaeter die MCP-Einrichtung freischalten, aber nur nach Fingerabdruck oder PIN.
        false: Es gibt keine Displaysperre, oder der Schluesselspeicher streikt. Dann bleibt sie zu, das Koppeln gilt trotzdem. */
    fun keepUnlock(secret: String): Boolean = try {
        val pair = KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_RSA, STORE).run {
            initialize(
                KeyGenParameterSpec.Builder(UNLOCK, KeyProperties.PURPOSE_DECRYPT).setKeySize(2048).setDigests(KeyProperties.DIGEST_SHA256)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_RSA_OAEP).setUserAuthenticationRequired(true)
                    .setUserAuthenticationParameters(0, KeyProperties.AUTH_BIOMETRIC_STRONG or KeyProperties.AUTH_DEVICE_CREDENTIAL).build(),
            )
            generateKeyPair()
        }
        // Als gewoehnlicher Schluessel, damit sicher nicht der Schluesselspeicher rechnet. Verschluesseln braucht keine Anmeldung.
        val lock = KeyFactory.getInstance("RSA").generatePublic(X509EncodedKeySpec(pair.public.encoded))
        write(UNLOCK, Cipher.getInstance(RSA).apply { init(Cipher.ENCRYPT_MODE, lock, OAEP) }.doFinal(secret.toByteArray()))
        true
    } catch (error: Exception) {
        if (error !is GeneralSecurityException && error !is ProviderException) throw error
        file(UNLOCK).delete()
        false
    }

    /** Geht erst auf, wenn `BiometricPrompt` den Nutzer erkannt hat. null: Beim Koppeln gab es keine Displaysperre, oder sie wurde seither entfernt. */
    fun unlockCipher(): Cipher? = try {
        (keys.getKey(UNLOCK, null) as? PrivateKey)?.let { key -> Cipher.getInstance(RSA).apply { init(Cipher.DECRYPT_MODE, key, OAEP) } }
    } catch (_: KeyPermanentlyInvalidatedException) {
        null
    }

    fun unlockSecret(cipher: Cipher): String = String(cipher.doFinal(file(UNLOCK).readBytes()))

    private fun file(name: String) = File(app.noBackupFilesDir, name)

    /** Gelesen wird mit `File`, nicht mit `AtomicFile.openRead`: Das loescht eine Datei, die gerade jemand schreibt. */
    private fun write(name: String, bytes: ByteArray) = AtomicFile(file(name)).run {
        val out = startWrite()
        try {
            out.write(bytes)
            finishWrite(out)
        } catch (error: IOException) {
            failWrite(out)
            throw error
        }
    }

    companion object {
        /** Ohne Schluesselspeicher, also auch auf dem Hauptfaden erlaubt. Vor dem ersten Entsperren immer false. */
        fun isPaired(context: Context) = File(context.noBackupFilesDir, LAPTOP).exists()

        private const val STORE = "AndroidKeyStore"
        private const val LAPTOP = "laptop"
        private const val UNLOCK = "unlock"
        private const val IV = 12
        private const val AES = "AES/GCM/NoPadding"
        private const val RSA = "RSA/ECB/OAEPWithSHA-256AndMGF1Padding"

        // MGF1 mit SHA-1 ist Absicht und muss auf beiden Seiten stehen: Etwas anderes kann der Schluesselspeicher erst ab Android 15.
        private val OAEP = OAEPParameterSpec("SHA-256", "MGF1", MGF1ParameterSpec.SHA1, PSource.PSpecified.DEFAULT)
    }
}
