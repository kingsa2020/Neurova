package top.neurova.mobile.core.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking

class MobileFrameInboxTest {
    @Test
    fun queueSurvivesRestartAndAckIsBatchedByCaller() {
        var stored = ""
        val first = MobileFrameInbox(load = { stored }, save = { stored = it })
        assertTrue(first.enqueue("""{"seq":1}"""))
        assertTrue(first.enqueue("""{"seq":2}"""))
        val deadline = System.nanoTime() + 1_000_000_000L
        while (!stored.contains("\"seq\":2") && System.nanoTime() < deadline) Thread.sleep(10)
        runBlocking { first.close() }
        val restored = MobileFrameInbox(load = { stored }, save = { stored = it })
        assertEquals("""{"seq":1}""", restored.peek())
        runBlocking { restored.ack() }
        assertEquals("""{"seq":2}""", restored.peek())
        runBlocking { restored.ack() }
        assertNull(restored.peek())
        runBlocking { restored.close() }
    }

    @Test
    fun enqueueDoesNotBlockOnSlowDisk() {
        val caller = Thread.currentThread()
        val saveThreads = mutableListOf<Thread>()
        val inbox = MobileFrameInbox(save = {
            saveThreads.add(Thread.currentThread())
            Thread.sleep(180)
        })
        val started = System.nanoTime()
        assertTrue(inbox.enqueue("a"))
        val elapsedMs = (System.nanoTime() - started) / 1_000_000
        assertTrue("OkHttp 读线程被持久化阻塞：${elapsedMs}ms", elapsedMs < 100)
        runBlocking {
            inbox.ack()
            inbox.close()
        }
        assertTrue(saveThreads.isNotEmpty())
        assertTrue(saveThreads.all { it !== caller })
    }

    @Test
    fun ackSuspendsUntilSnapshotIsPersisted() = runBlocking {
        val inbox = MobileFrameInbox(save = { Thread.sleep(120) })
        assertTrue(inbox.enqueue("a"))
        var heartbeats = 0
        val heartbeat = launch {
            while (true) {
                delay(5)
                heartbeats++
            }
        }
        val ack = launch { inbox.ack() }
        delay(20)
        assertTrue("ack 同步写盘阻塞了消费协程", heartbeats >= 2)
        heartbeat.cancel()
        ack.join()
        assertNull(inbox.peek())
        inbox.close()
    }

    @Test
    fun overflowIsRejectedRatherThanSilentlyDroppingNewestFrame() {
        val inbox = MobileFrameInbox(capacity = 2, load = { "" }, save = {})
        assertTrue(inbox.enqueue("a"))
        assertTrue(inbox.enqueue("b"))
        assertFalse(inbox.enqueue("c"))
        assertEquals("a", inbox.peek())
        runBlocking { inbox.close() }
    }
}
