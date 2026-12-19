package top.neurova.mobile

import java.io.File
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** A-10：安卓设置/管理域体检引导、删除确认与过期注释收口。 */
class AndroidA10SettingsContractTest {

    private fun findRepoFile(relative: String): File {
        var dir = File(System.getProperty("user.dir") ?: ".").absoluteFile
        while (dir.parentFile != null) {
            val candidate = File(dir, relative)
            if (candidate.exists()) return candidate
            dir = dir.parentFile!!
        }
        error("找不到 $relative（起点=${System.getProperty("user.dir")}）")
    }

    private fun read(relative: String): String = findRepoFile(relative).readText()

    @Test
    fun batteryHealthRowOpensBatteryOptimizationSettings() {
        val health = read("Mobile/android-native/app/src/main/java/top/neurova/mobile/core/capability/DeviceHealthChecks.kt")
        assertTrue(
            "DeviceHealthChecks 必须提供电池优化白名单设置 action",
            health.contains("ACTION_BATTERY_OPTIMIZATION_SETTINGS"),
        )
        val screen = read("Mobile/android-native/app/src/main/java/top/neurova/mobile/feature/devicebridge/DeviceBridgeScreen.kt")
        assertTrue(
            "DeviceBridgeScreen 必须把 battery 体检行映射到电池优化设置页",
            Regex(""""battery"\s*->\s*DeviceHealthChecks\.ACTION_BATTERY_OPTIMIZATION_SETTINGS""")
                .containsMatchIn(screen),
        )
    }

    @Test
    fun serverDeleteRequiresConfirmationAndKeepsLastProfile() {
        val screen = read("Mobile/android-native/app/src/main/java/top/neurova/mobile/feature/profile/ServerManageScreen.kt")
        assertTrue("删除档案前必须弹二次确认", screen.contains("pendingDelete"))
        assertTrue("确认框须调用 runtime.servers.remove", screen.contains("runtime.servers.remove("))
        assertTrue(
            "最后一个档案的删除入口必须禁用",
            screen.contains("profiles.size > 1") || screen.contains("profiles.size <= 1"),
        )
    }

    @Test
    fun profileTabCommentNoLongerClaimsUnwiredMarketSettings() {
        val profile = read("Mobile/android-native/app/src/main/java/top/neurova/mobile/feature/profile/ProfileTabScreen.kt")
        assertFalse(
            "ProfileTabScreen 页头不得再写与实际入口不符的 市场/设置 P8 占位描述",
            profile.contains("用户/组/市场/设置") && profile.contains("P8"),
        )
        assertTrue("页头注释须准确说明当前实际接入的入口", profile.contains("演化状态"))
    }
}
