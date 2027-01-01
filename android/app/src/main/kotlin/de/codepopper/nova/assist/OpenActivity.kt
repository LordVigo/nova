/** Zwischenschritt fuer „Öffnen“ in der Leiste: laesst bei Bedarf entsperren und holt dann die App. */
package de.codepopper.nova.assist

import android.app.Activity
import android.app.KeyguardManager
import android.content.Intent
import android.os.Bundle
import de.codepopper.nova.MainActivity

/** Startete die Leiste `MainActivity` selbst, entstuende eine zweite App neben der ersten: Was der Assistent oeffnet, bekommt eine eigene Aufgabe. */
class OpenActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val guard = getSystemService(KeyguardManager::class.java)
        if (!guard.isKeyguardLocked) return go()
        guard.requestDismissKeyguard(this, object : KeyguardManager.KeyguardDismissCallback() {
            override fun onDismissSucceeded() = go()
            override fun onDismissCancelled() = finish()
            override fun onDismissError() = finish()
        })
    }

    private fun go() {
        startActivity(Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        finish()
    }
}
