/** Laeuft in jedem Prozess der App als Erstes. */
package de.codepopper.nova

import android.app.Application
import android.webkit.WebView
import de.codepopper.nova.alarm.AlarmPlanner

class NovaApplication : Application() {
    /** Nur im Kern benutzen. */
    val planner by lazy { AlarmPlanner(this) }

    override fun onCreate() {
        super.onCreate()
        // Ein Update des WebView beendet jeden Prozess, der ihn geladen hat. Der Kern darf dabei nicht mitten im Gespraech verschwinden.
        if (getProcessName() == packageName) WebView.disableWebView()
    }
}
