/** Wem die App traut: genau einem Schluessel, dem des gekoppelten Laptops. Eine Ausnahme gibt es nicht. */
package de.codepopper.nova

import android.annotation.SuppressLint
import de.codepopper.nova.core.Laptop
import de.codepopper.nova.core.Trouble
import de.codepopper.nova.core.fingerprint
import de.codepopper.nova.core.samePin
import java.net.Proxy
import java.net.Socket
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLEngine
import javax.net.ssl.X509ExtendedTrustManager
import okhttp3.ConnectionPool
import okhttp3.ConnectionSpec
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.TlsVersion

/** Ein anderer Rechner als der gekoppelte. `seen` ist sein Fingerabdruck, den braucht nur das Koppeln von Hand. */
class StrangerException(val seen: String) : CertificateException("Das ist nicht dein Laptop.")

fun Throwable.stranger(): StrangerException? = generateSequence(this) { it.cause }.filterIsInstance<StrangerException>().firstOrNull()

/** Ohne `pin` traut sie niemandem und meldet nur, wer sich gezeigt hat. Dass er seinen Schluessel wirklich besitzt, beweist TLS selbst. */
@SuppressLint("CustomX509TrustManager") // Der Laptop stellt sein Zertifikat selbst aus. Geprueft wird sein Schluessel aus dem QR-Code.
class Trust(private val pin: String?) : X509ExtendedTrustManager() {
    private fun check(chain: Array<out X509Certificate>?) {
        val first = chain?.firstOrNull() ?: throw CertificateException("Der Laptop hat kein Zertifikat geschickt.")
        val seen = fingerprint(first.publicKey)
        if (pin == null || !samePin(pin, seen)) throw StrangerException(seen)
    }

    override fun checkServerTrusted(chain: Array<out X509Certificate>?, kind: String?) = check(chain)
    override fun checkServerTrusted(chain: Array<out X509Certificate>?, kind: String?, socket: Socket?) = check(chain)
    override fun checkServerTrusted(chain: Array<out X509Certificate>?, kind: String?, engine: SSLEngine?) = check(chain)
    override fun checkClientTrusted(chain: Array<out X509Certificate>?, kind: String?): Unit = throw CertificateException()
    override fun checkClientTrusted(chain: Array<out X509Certificate>?, kind: String?, socket: Socket?): Unit = throw CertificateException()
    override fun checkClientTrusted(chain: Array<out X509Certificate>?, kind: String?, engine: SSLEngine?): Unit = throw CertificateException()
    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray() // Nie null, OkHttp liest es.
}

/** Je Fingerabdruck ein eigener: Eine wieder aufgenommene TLS-Sitzung fragt nicht noch einmal, ein austauschbarer waere also eine Luecke. */
fun pinnedClient(pin: String?): OkHttpClient {
    val trust = Trust(pin)
    val tls = SSLContext.getInstance("TLS").apply { init(null, arrayOf(trust), null) }
    return OkHttpClient.Builder()
        .sslSocketFactory(tls.socketFactory, trust)
        .connectionSpecs(listOf(ConnectionSpec.Builder(ConnectionSpec.RESTRICTED_TLS).tlsVersions(TlsVersion.TLS_1_3).build()))
        .proxy(Proxy.NO_PROXY)
        .connectTimeout(5, TimeUnit.SECONDS)
        .connectionPool(ConnectionPool(0, 1, TimeUnit.SECONDS)) // Nach einem Netzwechsel waere eine aufgehobene Verbindung tot.
        .followRedirects(false)
        .followSslRedirects(false) // Sonst wanderte das selbst gesetzte Cookie mit.
        .minWebSocketMessageToCompress(Long.MAX_VALUE) // Sonst packte OkHttp jedes Tonstueck ab 1.024 Byte.
        .build()
}

/** So meldet sich ein gekoppeltes Geraet an. Beides vergleicht PhoneGuard in windows/agent/server.py. */
fun Laptop.request(path: String): Request.Builder = Request.Builder().url("$origin$path").header("Cookie", "agent_device=$token").header("Origin", origin)

/** Warum die Verbindung nicht zustande kam. Nur beim Scheitern selbst ist der Text der Ablehnung noch lesbar. */
fun trouble(error: Throwable, answer: Response?): Trouble = when {
    error.stranger() != null -> Trouble.STRANGER
    answer?.code == 403 && "\"error\"" in answer.peekBody(2_000).string() -> Trouble.UNPAIRED // Am PC entfernt
    else -> Trouble.AWAY // Auch 403 ohne Text: Dann stimmt nur die Adresse nicht.
}
