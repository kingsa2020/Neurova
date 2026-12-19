package top.neurova.mobile.core.capability

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * NEW-MOB-1：截屏显示资源生命周期判据。
 *
 * MediaProjectionScreenCapture 每次 capture 新建 ImageReader/VirtualDisplay 且从不
 * release 会导致图形资源泄漏；改为复用同一对资源，安装新资源前释放旧资源，
 * release() 同时释放 VirtualDisplay 与 ImageReader，且重复调用幂等。
 */
class ScreenCaptureLeaseTest {

    @Test
    fun installReleasesPreviousResourcesAndReleaseIsIdempotent() {
        val released = mutableListOf<String>()
        val lease = ScreenCaptureLease<String, String>(
            releaseDisplay = { released += "display:$it" },
            releaseReader = { released += "reader:$it" },
        )

        lease.install("d1", "r1")
        assertEquals("r1", lease.currentReader())
        lease.install("d2", "r2")
        assertEquals(listOf("display:d1", "reader:r1"), released)
        assertEquals("r2", lease.currentReader())

        lease.release()
        assertEquals(listOf("display:d1", "reader:r1", "display:d2", "reader:r2"), released)
        assertNull(lease.currentReader())

        lease.release()
        assertEquals(4, released.size)
    }

    @Test
    fun readerStillReleasedWhenDisplayReleaseThrows() {
        val released = mutableListOf<String>()
        val lease = ScreenCaptureLease<String, String>(
            releaseDisplay = { throw IllegalStateException("display gone") },
            releaseReader = { released += "reader:$it" },
        )
        lease.install("d1", "r1")
        lease.release()
        assertEquals(listOf("reader:r1"), released)
        assertNull(lease.currentReader())
    }
}
