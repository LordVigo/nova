/** Sieht nach, was Erinnerungen und Weckern an diesem Handy im Weg steht. Die Saetze dazu stehen in `Obstacle` in :core. */
package de.codepopper.nova.alarm

import android.app.ActivityManager
import android.app.NotificationManager
import android.app.usage.UsageStatsManager
import android.content.Context
import android.media.AudioManager
import de.codepopper.nova.core.Obstacle

object Hurdles {
    /** Von jedem Faden */
    fun read(context: Context, signal: String): Set<Obstacle> {
        val board = context.getSystemService(NotificationManager::class.java)
        val alarms = NotificationManager.Policy.PRIORITY_CATEGORY_ALARMS
        val undisturbed = when (board.currentInterruptionFilter) {
            NotificationManager.INTERRUPTION_FILTER_NONE -> true
            NotificationManager.INTERRUPTION_FILTER_PRIORITY -> board.consolidatedNotificationPolicy.priorityCategories and alarms == 0
            else -> false
        }
        return mapOf(
            Obstacle.BLOCKED to !board.areNotificationsEnabled(),
            Obstacle.SILENCED to silenced(board, signal),
            Obstacle.HIDDEN to (importance(board, WAKING) < NotificationManager.IMPORTANCE_HIGH),
            Obstacle.SMALL to !board.canUseFullScreenIntent(),
            Obstacle.VOLUME to (context.getSystemService(AudioManager::class.java).getStreamVolume(AudioManager.STREAM_ALARM) == 0),
            Obstacle.UNDISTURBED to undisturbed,
            Obstacle.RESTRICTED to context.getSystemService(ActivityManager::class.java).isBackgroundRestricted,
            Obstacle.ASLEEP to (context.getSystemService(UsageStatsManager::class.java).appStandbyBucket >= UsageStatsManager.STANDBY_BUCKET_RESTRICTED),
        ).filterValues { it }.keys
    }

    private fun silenced(board: NotificationManager, signal: String): Boolean =
        importance(board, channel(signal)) < NotificationManager.IMPORTANCE_DEFAULT || board.getNotificationChannel(channel(signal))?.sound == null

    private fun importance(board: NotificationManager, channel: String): Int =
        if (board.getNotificationChannelGroup(GROUP)?.isBlocked == true) NotificationManager.IMPORTANCE_NONE
        else board.getNotificationChannel(channel)?.importance ?: NotificationManager.IMPORTANCE_NONE
}
