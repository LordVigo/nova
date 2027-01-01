/** Haelt den Prozessor wach, immer mit Zeitgrenze. Noch einmal `hold` verlaengert sie. */
package de.codepopper.nova

import android.content.Context
import android.os.PowerManager

enum class Awake {
    TALK,
    CHECK,
    ALARM;

    private var lock: PowerManager.WakeLock? = null

    @Synchronized fun hold(context: Context, milliseconds: Long) {
        val held = lock ?: context.getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "nova:$name").also {
            it.setReferenceCounted(false)
            lock = it
        }
        held.acquire(milliseconds)
    }

    @Synchronized fun release() {
        lock?.let { if (it.isHeld) it.release() }
    }
}
