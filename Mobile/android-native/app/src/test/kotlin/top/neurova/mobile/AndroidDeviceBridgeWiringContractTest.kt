package top.neurova.mobile

import java.io.File
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * A-04 / A-05 接线守卫：
 * - 能力/白名单变更经 revision 实时同步通知环，界面可编辑白名单与敏感名单；
 * - 无障碍隐身判定传入 DeviceAuthStore 附加敏感名单；
 * - MediaProjection 授权入口/启动真实接线到界面与服务共用的采集器。
 */
class AndroidDeviceBridgeWiringContractTest {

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

    private fun assertContains(text: String, needle: String, message: String) {
        assertTrue(message, text.contains(needle))
    }

    @Test
    fun capabilityChangesSyncNotificationRingLive() {
        val service = read("Mobile/android-native/app/src/main/java/top/neurova/mobile/core/service/DeviceBridgeService.kt")
        assertContains(service, "runtime.deviceAuth.revision.collect", "服务必须实时订阅授权仓 revision 同步通知环")
        assertContains(service, "DeviceBridgeCapabilitySync.apply(", "服务必须经单一映射同步能力/白名单到通知环")
    }

    @Test
    fun screenEditsWhitelistSensitiveAndRequestsProjection() {
        val screen = read("Mobile/android-native/app/src/main/java/top/neurova/mobile/feature/devicebridge/DeviceBridgeScreen.kt")
        assertContains(screen, "setNotificationWhitelist(", "授权页必须可写通知白名单")
        assertContains(screen, "addSensitivePackage(", "授权页必须可追加敏感应用")
        assertContains(screen, "sensitiveExtras()", "授权页必须展示已配置的敏感应用")
        assertContains(screen, "rememberLauncherForActivityResult", "授权页必须注册 MediaProjection 授权结果")
        assertContains(screen, "requestPermission(", "授权页必须可发起 MediaProjection 授权")
        assertContains(screen, "screenCapture.start(", "授权成功后必须启动截图采集器")
    }

    @Test
    fun accessibilityGuardUsesConfiguredSensitiveExtras() {
        val service = read(
            "Mobile/android-native/app/src/main/java/top/neurova/mobile/core/accessibility/ExecutorAccessibilityService.kt",
        )
        assertTrue(
            "SensitiveAppGuard.isHidden 必须传入 DeviceAuthStore.sensitiveExtras()",
            Regex("""SensitiveAppGuard\.isHidden\(\s*currentWindowPackage\s*,\s*[^)]+\)""").containsMatchIn(service),
        )
        assertContains(service, "sensitiveExtras()", "无障碍服务必须读取用户附加敏感名单")
    }

    @Test
    fun serviceUsesSharedScreenCaptureInstance() {
        val runtime = read("Mobile/android-native/app/src/main/java/top/neurova/mobile/core/AppRuntime.kt")
        assertContains(runtime, "val screenCapture", "AppRuntime 必须持有共享截屏采集器单例")
        val service = read("Mobile/android-native/app/src/main/java/top/neurova/mobile/core/service/DeviceBridgeService.kt")
        assertContains(service, "runtime.screenCapture", "设备桥服务必须使用 AppRuntime 共享采集器")
        val capture = read("Mobile/android-native/app/src/main/java/top/neurova/mobile/core/capability/MediaProjectionScreenCapture.kt")
        assertContains(capture, "fun isAuthorized()", "采集器必须暴露授权状态供界面展示")
    }
}
