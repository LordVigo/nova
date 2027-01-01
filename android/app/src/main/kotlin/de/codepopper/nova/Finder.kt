/** Sucht den Laptop im eigenen WLAN unter seinem Namen, wenn er unter der gemerkten Adresse nicht mehr antwortet. */
package de.codepopper.nova

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.util.Log
import de.codepopper.nova.core.Address
import de.codepopper.nova.core.Laptop
import de.codepopper.nova.core.NameSearch
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.SocketTimeoutException
import java.util.concurrent.Executors
import kotlin.random.Random

/** Fragt und wartet auf einem eigenen Faden. Gibt es eine neue Adresse, uebernimmt sie `Pairing` wie von Hand eingetragen. */
class Finder(private val context: Context, private val found: () -> Unit) {
    private val aside = Executors.newSingleThreadExecutor()

    fun find(laptop: Laptop) = aside.execute {
        try {
            if (home() && ask(laptop.computer).any { it != laptop.address && move(laptop, it) }) found()
        } catch (error: Exception) { // Hier faengt sie sonst niemand, und der ganze Kern waere weg.
            Log.w(TAG, "Suche gescheitert", error)
        }
    }

    fun shutdown() = aside.shutdown()

    /** Nur im WLAN oder am Kabel. Mobilfunk und VPN geben solche Fragen nicht weiter. */
    private fun home(): Boolean {
        val manager = context.getSystemService(ConnectivityManager::class.java)
        val net = manager.getNetworkCapabilities(manager.activeNetwork) ?: return false
        return !net.hasTransport(NetworkCapabilities.TRANSPORT_VPN) &&
            (net.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) || net.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET))
    }

    /** Dreimal, denn im WLAN gehen Rundrufe oft verloren. */
    private fun ask(computer: String): List<String> {
        val question = NameSearch.question(computer, Random.nextInt(0x10000)) ?: return emptyList()
        val data = ByteArray(1_500)
        DatagramSocket().use { socket ->
            repeat(3) {
                socket.send(DatagramPacket(question, question.size, InetAddress.getByName(NameSearch.GROUP), NameSearch.PORT))
                val end = System.nanoTime() + WAIT * 1_000_000
                while (true) {
                    val left = (end - System.nanoTime()) / 1_000_000
                    if (left <= 0) break
                    socket.soTimeout = left.toInt()
                    val answer = DatagramPacket(data, data.size)
                    try {
                        socket.receive(answer)
                    } catch (_: SocketTimeoutException) {
                        break
                    }
                    NameSearch.answer(data.copyOf(answer.length), question).let { if (it.isNotEmpty()) return it }
                }
            }
        }
        return emptyList()
    }

    private fun move(laptop: Laptop, address: String): Boolean = try {
        Pairing(context).move(Address(address, laptop.port))
        Diary.note("Der Laptop hat eine neue Adresse: $address")
        true
    } catch (error: IOException) {
        Log.i(TAG, "$address ist er nicht: $error")
        false
    }

    private companion object {
        const val TAG = "Nova.Finder"
        const val WAIT = 1_000L
    }
}
