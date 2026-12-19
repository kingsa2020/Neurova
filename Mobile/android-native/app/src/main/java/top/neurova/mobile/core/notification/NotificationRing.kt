package top.neurova.mobile.core.notification

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/**
 * 通知事件环与白名单过滤（2026-11-23 计划卡 A5；D3 拍板：全量采集 + 端上
 * 白名单授权，隐私控制放在授权层——白名单为空 = 全部放行，配置后仅放行名单内应用）。
 *
 * 上行能力闸（2026-12-01 MOB-A，审计 MOB-01 根修）：上行采集与下行命令必须共用
 * 同一能力闸——采集面默认拒绝，白名单与能力开关叠加生效（与 DeviceAuthStore
 * D4「端上能力默认全关」对齐），堵死「未授权也默默采集上传」的通道。
 *
 * 纯逻辑无框架依赖（JVM 单测覆盖）；NotificationListenerService 是框架胶水。
 */
data class NotificationItem(
    val id: String,          // 去重键：package|title|text|postedAt
    val packageName: String,
    val title: String,
    val text: String,
    val postedAt: Long,
)

object NotificationWhitelist {

    /** 白名单为空 = 全部放行（D3：全量采集，隐私控制放授权层） */
    fun allowed(packageName: String, whitelist: Set<String>): Boolean =
        whitelist.isEmpty() || packageName in whitelist
}

class NotificationBatcher(
    private val maxBatch: Int = 20,
    private val maxPending: Int = 100,
) {
    private val pending = ArrayDeque<NotificationItem>()

    init {
        require(maxBatch > 0) { "maxBatch 必须为正数" }
        require(maxPending >= maxBatch) { "maxPending 不得小于 maxBatch" }
    }

    /** 入批；达到 maxBatch 时返回 true 供监听器立即触发 flush。 */
    @Synchronized
    fun enqueue(item: NotificationItem): Boolean {
        pending.addLast(item)
        while (pending.size > maxPending) pending.removeFirst()
        return pending.size >= maxBatch
    }

    /** 按入队顺序取最多 limit 条；幂等（空集返回空）。 */
    @Synchronized
    fun drain(limit: Int = maxBatch): List<NotificationItem> {
        if (pending.isEmpty()) return emptyList()
        val count = limit.coerceAtLeast(1).coerceAtMost(pending.size)
        val out = ArrayList<NotificationItem>(count)
        repeat(count) { out.add(pending.removeFirst()) }
        return out
    }

    /** 发送失败回填到队首（保持原顺序），超上限丢弃最旧尾部。 */
    @Synchronized
    fun requeue(items: List<NotificationItem>) {
        for (item in items.asReversed()) pending.addFirst(item)
        while (pending.size > maxPending) pending.removeLast()
    }

    @Synchronized
    fun pendingSize(): Int = pending.size
}

class NotificationRing(private val capacity: Int = 100) {

    private val items = ArrayDeque<NotificationItem>()
    private val seen = HashSet<String>()

    @Synchronized
    fun add(item: NotificationItem): Boolean {
        if (!notificationReadEnabled) return false  // MOB-A：能力未开即拒绝采集
        if (!pairingActive) return false            // 审核整改：未配对拒绝采集
        if (item.packageName.isEmpty()) return false
        if (!NotificationWhitelist.allowed(item.packageName, whitelist)) return false
        if (!seen.add(item.id)) return false  // 重复通知不重复入环
        items.addLast(item)
        while (items.size > capacity) {
            val dropped = items.removeFirst()
            seen.remove(dropped.id)
        }
        return true
    }

    @Synchronized
    fun snapshot(limit: Int = 20): List<NotificationItem> =
        items.toList().takeLast(limit.coerceIn(1, capacity))

    /**
     * MOB-D 断线补发：真出队——抽走的条目移出环与去重表（可无限次调用不重发），
     * 重连成功后由 DeviceBridgeService 调用补发；发送失败经 requeue 回填防丢。
     */
    @Synchronized
    fun drainPending(limit: Int = 20): List<NotificationItem> {
        val out = items.toList().takeLast(limit.coerceIn(1, capacity))
        out.forEach { seen.remove(it.id); items.remove(it) }
        return out
    }

    /** drain 后发送失败的回填（MOB-D：出队语义下的防丢通道） */
    @Synchronized
    fun requeue(failed: List<NotificationItem>) {
        for (it in failed) {
            if (items.size + 1 > capacity) break
            if (!seen.add(it.id)) continue
            items.addLast(it)
        }
    }

    @Volatile
    var whitelist: Set<String> = emptySet()

    /** MOB-A：上行采集能力开关（默认关，对齐 DeviceAuthStore D4 口径） */
    @Volatile
    var notificationReadEnabled: Boolean = false

    /**
     * 配对态门（会话审核整改：审计 MOB-01"检查登录、配对或能力"欠账）——
     * 设备未配对时上行采集拒绝；由 DeviceBridgeService 随配对态同步。
     */
    @Volatile
    var pairingActive: Boolean = false

    @Synchronized
    fun size(): Int = items.size
}

object NotificationEvents {

    /** device:event 帧（event_kind=notification_batch，有界条数） */
    fun buildBatchFrame(items: List<NotificationItem>): JsonObject = JsonObject(
        mapOf(
            "type" to JsonPrimitive("device:event"),
            "event_kind" to JsonPrimitive("notification_batch"),
            "items" to JsonArray(items.map { item ->
                JsonObject(
                    mapOf(
                        "id" to JsonPrimitive(item.id),
                        "package" to JsonPrimitive(item.packageName),
                        "title" to JsonPrimitive(item.title),
                        "text" to JsonPrimitive(item.text),
                        "posted_at" to JsonPrimitive(item.postedAt),
                    ),
                )
            }),
        ),
    )

    /** device_notification_read 命令的回执 data（拉取式读数） */
    fun buildReadData(items: List<NotificationItem>): JsonObject = JsonObject(
        mapOf(
            "items" to JsonArray(items.map { item ->
                JsonObject(
                    mapOf(
                        "package" to JsonPrimitive(item.packageName),
                        "title" to JsonPrimitive(item.title),
                        "text" to JsonPrimitive(item.text),
                        "posted_at" to JsonPrimitive(item.postedAt),
                    ),
                )
            }),
        ),
    )
}
