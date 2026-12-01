package top.neurova.mobile.core.capability

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 屏幕操作独占调度判据（2026-12-01 Mika 对照计划卡 V3）：
 * - 资源空时可获取；已被其他 task 占用时拒绝（resource_busy 语义）；
 * - 同一 task 重复获取同资源幂等成功；
 * - 释放后座位回空，他 task 可再获取；
 * - 多座位预算内不同资源可并行（maxSeats>1）；
 * - 空白 taskId/resource 拒绝获取。
 */
class ResourceSchedulerTest {

    @Test
    fun acquire_succeedsWhenResourceIsFree() {
        val scheduler = ResourceScheduler()
        assertTrue(scheduler.acquire("task-1"))
        assertTrue(scheduler.isHeld())
    }

    @Test
    fun acquire_refusesWhenHeldByAnotherTask() {
        val scheduler = ResourceScheduler()
        assertTrue(scheduler.acquire("task-1"))
        assertFalse(scheduler.acquire("task-2"))
        assertTrue(scheduler.isHeld())
    }

    @Test
    fun acquire_isIdempotentForSameTask() {
        val scheduler = ResourceScheduler()
        assertTrue(scheduler.acquire("task-1"))
        assertTrue(scheduler.acquire("task-1"))
        assertFalse(scheduler.acquire("task-2"))
    }

    @Test
    fun release_freesSeatForOtherTask() {
        val scheduler = ResourceScheduler()
        assertTrue(scheduler.acquire("task-1"))
        scheduler.release("task-1")
        assertFalse(scheduler.isHeld())
        assertTrue(scheduler.acquire("task-2"))
    }

    @Test
    fun release_unknownTaskIsNoop() {
        val scheduler = ResourceScheduler()
        scheduler.release("never-acquired")
        assertFalse(scheduler.isHeld())
    }

    @Test
    fun acquire_twoSeatsAllowDifferentResources() {
        val scheduler = ResourceScheduler(maxSeats = 2)
        assertTrue(scheduler.acquire("task-1", resource = "screen"))
        assertTrue(scheduler.acquire("task-2", resource = "focus"))
        assertTrue(scheduler.isHeld("screen"))
        assertTrue(scheduler.isHeld("focus"))
    }

    @Test
    fun acquire_refusesBlankTaskIdOrResource() {
        val scheduler = ResourceScheduler()
        assertFalse(scheduler.acquire(""))
        assertFalse(scheduler.acquire("task-1", resource = ""))
    }
}