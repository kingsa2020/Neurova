package top.neurova.mobile.core.notification

import android.os.Handler
import android.os.Looper
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import java.util.concurrent.atomic.AtomicBoolean
import top.neurova.mobile.core.AppRuntime

/**
 * 通知监听器（2026-11-23 计划卡 A5）：采集本机通知 → 事件环 → 经应用级 WS
 * 以 device:event 帧上报（有界批次）；同时供 device_notification_read 拉取。
 *
 * 白名单（D3）：默认全量采集，用户可在授权页配置应用白名单；
 * 用户未授权通知监听权限时本服务不会被系统拉起（能力自然降级）。
 *
 * NEW-MOB-2：短窗口防抖批处理（300ms 或凑满 20 条即发），通知爆发由 N 帧压成批帧；
 * 发送失败回填批缓冲等待下一条/下轮触发，事件环仍保留供拉取与重连补发。
 */
class NeurovaNotificationListener : NotificationListenerService() {

    private val mainHandler = Handler(Looper.getMainLooper())
    private val batcher = NotificationBatcher(maxBatch = MAX_BATCH, maxPending = MAX_PENDING)
    private val flushScheduled = AtomicBoolean(false)
    private val flushRunnable = Runnable { flushBatch() }

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        if (sbn == null) return
        val extras = sbn.notification?.extras ?: return
        val title = extras.getCharSequence(android.app.Notification.EXTRA_TITLE)?.toString().orEmpty()
        val text = extras.getCharSequence(android.app.Notification.EXTRA_TEXT)?.toString().orEmpty()
        val packageName = sbn.packageName.orEmpty()
        val item = NotificationItem(
            id = "${packageName}|${sbn.id}|${sbn.postTime}|$title|$text",
            packageName = packageName,
            title = title,
            text = text,
            postedAt = sbn.postTime,
        )
        val accepted = NotificationRingHolder.ring.add(item)
        if (!accepted) return
        val full = batcher.enqueue(item)
        if (full) {
            mainHandler.removeCallbacks(flushRunnable)
            flushScheduled.set(true)
            mainHandler.post(flushRunnable)
        } else if (flushScheduled.compareAndSet(false, true)) {
            mainHandler.postDelayed(flushRunnable, FLUSH_DELAY_MS)
        }
    }

    private fun flushBatch() {
        flushScheduled.set(false)
        val runtime = AppRuntime.instanceOrNull() ?: return
        val items = batcher.drain(MAX_BATCH)
        if (items.isEmpty()) return
        val frame = NotificationEvents.buildBatchFrame(items)
        if (!runtime.ws.sendDeviceFrame(frame)) {
            batcher.requeue(items)
            return
        }
        // 满批触发时可能仍有溢出条目：继续按窗口排下一批，不静默遗留
        if (batcher.pendingSize() > 0 && flushScheduled.compareAndSet(false, true)) {
            mainHandler.postDelayed(flushRunnable, FLUSH_DELAY_MS)
        }
    }

    override fun onDestroy() {
        mainHandler.removeCallbacks(flushRunnable)
        flushScheduled.set(false)
        super.onDestroy()
    }

    companion object {
        private const val MAX_BATCH = 20
        private const val MAX_PENDING = 100
        private const val FLUSH_DELAY_MS = 300L

        /** 拉取式读数（device_notification_read 命令的端上数据源） */
        fun snapshot(limit: Int): List<NotificationItem> =
            NotificationRingHolder.ring.snapshot(limit)
    }
}

/** 进程级共享事件环（监听器与执行器/服务都取这里） */
object NotificationRingHolder {
    val ring = NotificationRing(capacity = 100)
}

/** device_notification_read 命令的端上执行器：从事件环拉取最近通知 */
class NotificationReadExecutor(private val defaultLimit: Int = 20) :
    top.neurova.mobile.core.capability.DeviceActionExecutor {

    override val action = "notification_read"

    override suspend fun execute(payload: kotlinx.serialization.json.JsonObject): top.neurova.mobile.core.capability.ExecuteOutcome {
        val requested = payload["limit"]?.toString()?.trim('"')?.toIntOrNull() ?: defaultLimit
        val items = NotificationRingHolder.ring.snapshot(requested)
        return top.neurova.mobile.core.capability.ExecuteOutcome.ok(
            NotificationEvents.buildReadData(items),
        )
    }
}
