/** Laesst im WebView nur den gekoppelten Laptop zu. Alles andere geht an den Browser oder gar nicht. */
package de.codepopper.nova

import android.annotation.SuppressLint
import android.graphics.Bitmap
import android.net.Uri
import android.net.http.SslError
import android.util.Log
import android.webkit.RenderProcessGoneDetail
import android.webkit.SslErrorHandler
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.core.net.toUri
import de.codepopper.nova.core.Laptop
import de.codepopper.nova.core.fingerprint
import de.codepopper.nova.core.samePin

fun Laptop.owns(uri: Uri) = uri.scheme in setOf("https", "wss") && uri.host == address && (if (uri.port > 0) uri.port else 443) == port

class PinnedWebClient(private val laptop: Laptop, private val screen: Screen) : WebViewClient() {
    interface Screen {
        fun appeared()

        /** `stranger`: Es antwortet jemand, aber es ist nicht der gekoppelte Laptop. */
        fun failed(stranger: Boolean)
        fun outside(address: Uri)
        fun crashed(view: WebView)
    }

    private var failed = false // Bleibt gesetzt: Nach einem Fehler baut der naechste Versuch einen neuen WebView.

    /** Kommt fuer die Seite. Fuer `wss:` fragt Chromium danach nicht noch einmal, es merkt sich die Antwort bis `clearSslPreferences`. */
    @SuppressLint("WebViewClientOnReceivedSslError") // Geprueft wird der Schluessel, nicht der Aussteller.
    override fun onReceivedSslError(view: WebView, handler: SslErrorHandler, error: SslError) {
        val certificate = error.certificate.x509Certificate
        val known = certificate != null && laptop.owns(error.url.toUri()) && samePin(laptop.pin, fingerprint(certificate.publicKey))
        Log.i(TAG, "Zertifikat von ${error.url.toUri().run { "$scheme://$authority" }}: ${if (known) "der Laptop" else "fremd"}")
        if (known) return handler.proceed()
        handler.cancel()
        fail(stranger = true)
    }

    override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
        if (!request.isForMainFrame) return
        Log.i(TAG, "Seite nicht geladen: ${error.description}")
        fail(stranger = false)
    }

    override fun onReceivedHttpError(view: WebView, request: WebResourceRequest, errorResponse: WebResourceResponse) {
        if (!request.isForMainFrame) return
        Log.i(TAG, "Der Laptop antwortet mit ${errorResponse.statusCode}")
        fail(stranger = false)
    }

    override fun onPageStarted(view: WebView, url: String, favicon: Bitmap?) = Log.d(TAG, "Seite wird geladen").let {}

    override fun onPageCommitVisible(view: WebView, url: String) {
        if (!failed) screen.appeared()
    }

    override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
        if (laptop.owns(request.url)) return false
        // „Seite öffnen“ in einer Rueckfrage. Auch ohne TLS, denn der Laptop laesst dort beides zu, und sonst geschaehe beim Druecken nichts.
        if (request.hasGesture() && request.url.scheme in setOf("https", "http")) screen.outside(request.url)
        return true
    }

    /** false wuerde den ganzen Prozess beenden. */
    override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
        Log.w(TAG, "Die Anzeige ist beendet, abgestuerzt: ${detail.didCrash()}")
        screen.crashed(view)
        return true
    }

    private fun fail(stranger: Boolean) {
        if (failed) return
        failed = true
        screen.failed(stranger)
    }

    private companion object {
        const val TAG = "Nova.Web"
    }
}
