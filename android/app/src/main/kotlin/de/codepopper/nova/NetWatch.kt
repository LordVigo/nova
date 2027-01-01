/** Meldet, wenn das Handy das Netz wechselt. Bindet nie eine Verbindung an ein Netz: Sonst ginge sie am VPN vorbei. */
package de.codepopper.nova

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.os.Handler
import de.codepopper.nova.core.NetJudge
import de.codepopper.nova.core.NetKey
import de.codepopper.nova.core.NetStep

class NetWatch(context: Context, private val handler: Handler, private val act: (NetStep) -> Unit) : ConnectivityManager.NetworkCallback() {
    private val manager = context.getSystemService(ConnectivityManager::class.java)
    private val judge = NetJudge()
    private var due = NetStep.NONE

    fun start() = manager.registerDefaultNetworkCallback(this, handler)

    fun stop() = manager.unregisterNetworkCallback(this)

    override fun onCapabilitiesChanged(network: Network, networkCapabilities: NetworkCapabilities) {
        val carriers = CARRIERS.filter(networkCapabilities::hasTransport).toSet()
        tell(judge.seen(NetKey(network.networkHandle, networkCapabilities.hasTransport(NetworkCapabilities.TRANSPORT_VPN), carriers)))
    }

    override fun onBlockedStatusChanged(network: Network, blocked: Boolean) = tell(judge.blocked(blocked))
    override fun onLost(network: Network) = tell(judge.lost())

    /** Mehrere Meldungen kurz nacheinander sind ein einziger Wechsel. */
    private fun tell(step: NetStep) {
        if (step == NetStep.NONE) return
        if (step != NetStep.CHECK || due != NetStep.REPLACE) due = step
        handler.removeCallbacksAndMessages(this)
        handler.postDelayed({
            val now = due
            due = NetStep.NONE
            act(now)
        }, this, SETTLE)
    }

    private companion object {
        const val SETTLE = 300L
        val CARRIERS = listOf(NetworkCapabilities.TRANSPORT_CELLULAR, NetworkCapabilities.TRANSPORT_WIFI, NetworkCapabilities.TRANSPORT_ETHERNET)
    }
}
