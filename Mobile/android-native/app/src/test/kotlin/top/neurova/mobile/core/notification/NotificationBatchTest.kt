package top.neurova.mobile.core.notification

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * NEW-MOB-2：通知上行批处理缓冲判据。
 *
 * 通知监听器此前每来一条即发一帧 device:event；连续通知爆发产生 N 帧 WS 上行。
 * 批处理器把已通过能力/配对/白名单门的条目按顺序暂存，达到 maxBatch 立即可刷，
 * 定时窗口到期按批 drain（有界、顺序稳定、可重复 drain 不重发）。
 */
class NotificationBatchTest {

    private fun item(id: String, postedAt: Long = 1000L) = NotificationItem(
        id = id,
        packageName = "com.example.app",
        title = "标题",
        text = "正文 $id",
        postedAt = postedAt,
    )

    @Test
    fun enqueueSignalsFlushOnlyWhenBatchReachesMax() {
        val batcher = NotificationBatcher(maxBatch = 3)
        assertFalse(batcher.enqueue(item("n1")))
        assertFalse(batcher.enqueue(item("n2")))
        assertTrue(batcher.enqueue(item("n3")))

        assertEquals(listOf("n1", "n2", "n3"), batcher.drain().map { it.id })
        assertEquals(0, batcher.pendingSize())
        assertTrue(batcher.drain().isEmpty())
    }

    @Test
    fun timerDrainReturnsPartialBatchAndNextBatchKeepsOrder() {
        val batcher = NotificationBatcher(maxBatch = 3)
        batcher.enqueue(item("n1"))
        batcher.enqueue(item("n2"))
        assertEquals(listOf("n1", "n2"), batcher.drain().map { it.id })

        batcher.enqueue(item("n3"))
        batcher.enqueue(item("n4"))
        batcher.enqueue(item("n5"))
        assertEquals(listOf("n3", "n4", "n5"), batcher.drain().map { it.id })
    }

    @Test
    fun drainLimitBoundsSingleFrameSize() {
        val batcher = NotificationBatcher(maxBatch = 5)
        for (i in 1..5) batcher.enqueue(item("n$i"))
        assertEquals(listOf("n1", "n2", "n3"), batcher.drain(limit = 3).map { it.id })
        assertEquals(listOf("n4", "n5"), batcher.drain(limit = 3).map { it.id })
    }
}
