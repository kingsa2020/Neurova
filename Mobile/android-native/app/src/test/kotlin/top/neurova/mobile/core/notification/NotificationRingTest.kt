package top.neurova.mobile.core.notification

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 通知采集判据（2026-11-23 计划卡 A5；D3 拍板：全量采集+白名单授权；
 * 2026-12-01 MOB-A 上行能力闸：能力未开默认拒绝，白名单配置后仅放行名单内应用）：
 * - 事件环有界（容量截断最旧）、按 id 去重、空包名拒收；
 * - 上行能力默认关，开启后与白名单叠加生效（白名单为空 = 放行已授权应用）；
 * - device:event 批次帧与 device_notification_read 回执形状固定。
 */
class NotificationRingTest {

    private fun item(
        id: String,
        packageName: String = "com.example.app",
        title: String = "标题",
        text: String = "正文",
        postedAt: Long = 1000L,
    ) = NotificationItem(id = id, packageName = packageName, title = title,
        text = text, postedAt = postedAt)

    /** 采集可进行前提：能力开 + 已配对（双门全开） */
    private fun ringForIngest(capacity: Int = 5): NotificationRing =
        NotificationRing(capacity).apply {
            notificationReadEnabled = true
            pairingActive = true
        }

    @Test
    fun ring_isBoundedAndDropsOldest() {
        val ring = ringForIngest(capacity = 3)
        for (i in 1..5) {
            ring.add(item(id = "n$i", postedAt = i.toLong()))
        }
        val snapshot = ring.snapshot(limit = 10)
        assertEquals(listOf("n3", "n4", "n5"), snapshot.map { it.id })
    }

    @Test
    fun ring_deduplicatesById() {
        val ring = ringForIngest(capacity = 5)
        assertTrue(ring.add(item(id = "dup")))
        assertFalse(ring.add(item(id = "dup")))
        assertEquals(1, ring.size())
    }

    @Test
    fun ring_rejectsEmptyPackage() {
        val ring = NotificationRing(capacity = 5)
        assertFalse(ring.add(item(id = "n1", packageName = "")))
    }

    @Test
    fun whitelist_emptyMeansAllowAll_configuredMeansOnlyListed() {
        val ring = ringForIngest(capacity = 5)
        assertTrue(ring.add(item(id = "a", packageName = "com.any.app")))

        ring.whitelist = setOf("com.allowed.app")
        assertFalse(ring.add(item(id = "b", packageName = "com.any.app")))
        assertTrue(ring.add(item(id = "c", packageName = "com.allowed.app")))
    }

    // ── 上行能力闸（2026-12-01 MOB-A：上行采集默认拒绝，对齐下行能力闸）──

    @Test
    fun ring_refusesIngestWhenNotificationCapabilityDisabled() {
        val ring = NotificationRing(capacity = 5)
        // 默认（未授权 notification_read）→ 采集直接拒绝
        assertFalse(ring.add(item(id = "n1")))
        assertEquals(0, ring.size())
    }

    @Test
    fun ring_allowsIngestWhenNotificationCapabilityEnabled() {
        val ring = ringForIngest()
        assertTrue(ring.add(item(id = "n1")))
        assertEquals(1, ring.size())
    }

    @Test
    fun ring_togglesCapabilityGate() {
        val ring = ringForIngest()
        assertTrue(ring.add(item(id = "n1")))
        // 关闭后新通知拒绝（历史数据仍在环，符合"能力关闭即停采"语义）
        ring.notificationReadEnabled = false
        assertFalse(ring.add(item(id = "n2")))
        assertEquals(1, ring.size())
        assertEquals(listOf("n1"), ring.snapshot(10).map { it.id })
    }

    @Test
    fun ring_gateAndWhitelistStack() {
        val ring = ringForIngest()
        ring.whitelist = setOf("com.allowed.app")
        assertFalse(ring.add(item(id = "a", packageName = "com.any.app")))
        assertTrue(ring.add(item(id = "b", packageName = "com.allowed.app")))
    }

    // ── 配对态校验（2026-12-01 会话审核整改：审计 MOB-01"检查登录、配对"欠账）──

    @Test
    fun ring_refusesIngestWhenPairingInactive() {
        // 能力已开但设备未配对：上行采集必须拒绝（审计原文"检查登录、配对或能力"）
        val ring = ringForIngest()
        ring.pairingActive = false
        assertFalse(ring.add(item(id = "n1")))
        assertEquals(0, ring.size())
    }

    @Test
    fun ring_allowsIngestWhenPairedAndCapable() {
        val ring = ringForIngest()
        ring.pairingActive = true
        assertTrue(ring.add(item(id = "n1")))
        assertEquals(1, ring.size())
    }

    @Test
    fun ring_stopsIngestWhenPairingDrops() {
        val ring = ringForIngest()
        ring.pairingActive = true
        assertTrue(ring.add(item(id = "n1")))
        // 配对解除后停采（能力关闭=停采语义与 MOB-A 一致；历史数据保留）
        ring.pairingActive = false
        assertFalse(ring.add(item(id = "n2")))
        assertEquals(1, ring.size())
    }

    // ── 断线补发（2026-12-01 MOB-D：drain 真出队语义）──

    @Test
    fun drainPending_removesDrainedItems() {
        val ring = ringForIngest(capacity = 5)
        ring.add(item(id = "n1"))
        ring.add(item(id = "n2"))
        val drained = ring.drainPending(limit = 10)
        assertEquals(listOf("n1", "n2"), drained.map { it.id })
        assertEquals(0, ring.size())  // 出队即移出，可重复 drain 不重发
        assertEquals(emptyList<NotificationItem>(), ring.drainPending())
    }

    @Test
    fun drainPending_respectsLimitAndKeepsOverflow() {
        val ring = ringForIngest(capacity = 5)
        for (i in 1..4) ring.add(item(id = "n$i"))
        val drained = ring.drainPending(limit = 2)
        assertEquals(listOf("n3", "n4"), drained.map { it.id })
        assertEquals(2, ring.size())
    }

    @Test
    fun batchFrame_hasFixedShape() {
        val frame = NotificationEvents.buildBatchFrame(listOf(item(id = "n1")))
        assertEquals("device:event", frame["type"]?.toString()?.trim('"'))
        assertEquals("notification_batch", frame["event_kind"]?.toString()?.trim('"'))
        assertTrue(frame["items"].toString().contains("com.example.app"))
    }

    @Test
    fun readData_carriesItemsForPullTool() {
        val data = NotificationEvents.buildReadData(listOf(item(id = "n1", title = "t")))
        assertTrue(data["items"].toString().contains("\"t\""))
    }
}
