/** Was Novas Seite die App herunterladen laesst, und wie die App ihr antwortet. */
package de.codepopper.nova.core

import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/** Genau eine Kennung. Nach „..“ zu suchen genuegte nicht: Auch „%2e%2e“ fuehrt bei OkHttp einen Ordner hinauf. */
private val FILE = Regex("""/api/files/[A-Za-z0-9_-]+(\?.*)?""")

/** Eine Datei, die Nova geschrieben hat? Etwas anderes holt die App nicht, denn jeder Abruf traegt den Schluessel dieses Handys. */
fun isNovaFile(path: String): Boolean = FILE.matches(path)

/** So heisst die Datei in „Downloads“. Andere Zeichen, die dort nicht gehen, ersetzt Android. */
fun fileName(name: String): String = name.split('/', '\\').last().trimStart('.').ifEmpty { "Nova" }

/** Antwort auf die Frage mit der Nummer `n`. `error` ist ein Satz fuer den Nutzer, null heisst: Es hat geklappt. */
fun answer(type: String, n: Int, error: String?): String = buildJsonObject {
    put("type", type)
    put("n", n)
    put("ok", error == null)
    if (error != null) put("error", error)
}.toString()
