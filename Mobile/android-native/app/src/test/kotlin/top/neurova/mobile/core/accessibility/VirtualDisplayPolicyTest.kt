package top.neurova.mobile.core.accessibility

import android.os.Build
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 虚拟屏隔离判定判据（2026-12-01 Mika 对照计划卡 V1）：
 * - 隔离只在 Android 14+（API 34，UPSIDE_DOWN_CAKE）生效：虚拟屏有独立焦点，
 *   主屏不受干扰；低版本降级到前台操作（既有行为不变）；
 * - 显示目标解析：隔离生效且有虚拟 displayId → 用虚拟屏；否则回主屏；
 * - createVirtualDisplay 的 flags 固定（公开内容+移除即销毁，与 Mika 同款）。
 */
class VirtualDisplayPolicyTest {

    @Test
    fun isolation_availableOnlyFromAndroid14() {
        assertFalse(VirtualDisplayPolicy.isolationSupported(Build.VERSION_CODES.TIRAMISU)) // 33
        assertFalse(VirtualDisplayPolicy.isolationSupported(30))
        assertTrue(VirtualDisplayPolicy.isolationSupported(Build.VERSION_CODES.UPSIDE_DOWN_CAKE)) // 34
        assertTrue(VirtualDisplayPolicy.isolationSupported(36))
    }

    @Test
    fun resolve_displayUsesVirtualWhenIsolationOn() {
        assertEquals(
            7,
            VirtualDisplayPolicy.resolveDisplayId(
                sdkInt = Build.VERSION_CODES.UPSIDE_DOWN_CAKE,
                virtualDisplayId = 7,
            ),
        )
    }

    @Test
    fun resolve_displayDegradesToMainWhenSdkLow() {
        // 低版本降级：虚拟屏存在也不使用（前台操作既有行为）
        assertEquals(
            android.view.Display.DEFAULT_DISPLAY,
            VirtualDisplayPolicy.resolveDisplayId(
                sdkInt = Build.VERSION_CODES.TIRAMISU,
                virtualDisplayId = 7,
            ),
        )
    }

    @Test
    fun resolve_displayDegradesWhenNoVirtualDisplay() {
        assertEquals(
            android.view.Display.DEFAULT_DISPLAY,
            VirtualDisplayPolicy.resolveDisplayId(
                sdkInt = Build.VERSION_CODES.UPSIDE_DOWN_CAKE,
                virtualDisplayId = null,
            ),
        )
    }

    @Test
    fun flags_arePublicAndOwnContent() {
        // DESTROY_CONTENT_ON_REMOVAL 是 @hide flag（SDK 公开枚举不含），
        // 屏上 App 窗口由 VirtualDisplayScope.release() 显式销毁保证
        assertEquals(
            expectedFlags(),
            VirtualDisplayPolicy.virtualDisplayFlags(),
        )
    }

    private fun expectedFlags(): Int =
        android.hardware.display.DisplayManager.VIRTUAL_DISPLAY_FLAG_PUBLIC or
            android.hardware.display.DisplayManager.VIRTUAL_DISPLAY_FLAG_OWN_CONTENT_ONLY
}