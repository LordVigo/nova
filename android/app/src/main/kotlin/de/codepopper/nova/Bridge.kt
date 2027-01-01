/** Nachrichten zwischen Seite und App. Android laesst nur die Seite des Laptops herein und nur aus dem Hauptrahmen. */
package de.codepopper.nova

import android.annotation.SuppressLint
import android.webkit.WebView
import androidx.webkit.JavaScriptReplyProxy
import androidx.webkit.WebMessageCompat
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import de.codepopper.nova.core.Laptop
import de.codepopper.nova.core.answer
import org.json.JSONObject

/** Sagt der Seite, wie ihre Frage ausging. `error` ist ein Satz fuer den Nutzer, null heisst: Es hat geklappt. */
typealias Answer = (type: String, error: String?) -> Unit

/** Gegenstueck zu windows/web/js/app.js. Muss vor dem Laden angelegt werden, sonst fehlt der Seite `window.NovaApp`. */
@SuppressLint("RequiresFeature") // Das prueft gleich die erste Zeile, und ohne kommt es gar nicht so weit.
class Bridge(web: WebView, laptop: Laptop, private val act: (type: String, message: JSONObject, answer: Answer) -> Unit) {
    private var page: JavaScriptReplyProxy? = null // Gibt es erst, wenn die Seite sich gemeldet hat, und nach jedem Neuladen einen anderen.

    init {
        check(WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) { "Der WebView ist zu alt." }
        WebViewCompat.addWebMessageListener(web, "NovaApp", setOf(laptop.origin)) { _, message, _, isMainFrame, reply ->
            if (isMainFrame && message.type == WebMessageCompat.TYPE_STRING) {
                page = reply
                runCatching { JSONObject(message.data.orEmpty()) }.getOrNull()?.let {
                    // Immer an die Seite, die gefragt hat, nie an `page`: Nach dem Neuladen zaehlt die naechste ihre Fragen wieder von vorn.
                    act(it.optString("type"), it) { type, error -> reply.postMessage(answer(type, it.optInt("n"), error)) }
                }
            }
        }
    }

    fun tell(type: String, vararg fields: Pair<String, Any?>) {
        page?.postMessage(JSONObject(mapOf("type" to type, *fields)).toString())
    }
}
