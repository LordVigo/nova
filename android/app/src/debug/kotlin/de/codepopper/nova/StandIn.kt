/** Was im Entwicklungsbau an die Stelle von Finger oder PIN tritt. Den Alltags-Bau bedient die Fassung in src/release. */
package de.codepopper.nova

import de.codepopper.nova.debug.UnlockHook

fun standIn(): String? = UnlockHook.take()
