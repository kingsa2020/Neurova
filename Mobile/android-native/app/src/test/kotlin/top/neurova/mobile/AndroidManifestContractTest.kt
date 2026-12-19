package top.neurova.mobile

import java.io.File
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * C10 / A-06：AndroidManifest 权限与 POST_NOTIFICATIONS 运行时申请守卫。
 *
 * - BIND_NOTIFICATION_LISTENER_SERVICE 是 service 级 permission，不能写在
 *   <uses-permission>（无效声明）；应由 NotificationListenerService 的
 *   android:permission 声明持有；
 * - Android 13+ POST_NOTIFICATIONS 为运行时权限，声明之外必须在入口申请。
 */
class AndroidManifestContractTest {

    private fun findRepoFile(relative: String): File {
        var dir = File(System.getProperty("user.dir") ?: ".").absoluteFile
        while (dir.parentFile != null) {
            val candidate = File(dir, relative)
            if (candidate.exists()) return candidate
            dir = dir.parentFile!!
        }
        error("找不到 $relative（起点=${System.getProperty("user.dir")}）")
    }

    @Test
    fun notificationListenerPermissionIsOnlyServiceLevel() {
        val manifest = findRepoFile("Mobile/android-native/app/src/main/AndroidManifest.xml").readText()
        assertFalse(
            "BIND_NOTIFICATION_LISTENER_SERVICE 不得作为 uses-permission 声明",
            manifest.contains(
                "<uses-permission android:name=\"android.permission.BIND_NOTIFICATION_LISTENER_SERVICE\"",
            ),
        )
        assertTrue(
            "NotificationListenerService 必须保留 android:permission 服务级权限",
            manifest.contains("android:permission=\"android.permission.BIND_NOTIFICATION_LISTENER_SERVICE\""),
        )
    }

    @Test
    fun postNotificationsRequestedAtRuntime() {
        val activity = findRepoFile(
            "Mobile/android-native/app/src/main/java/top/neurova/mobile/MainActivity.kt",
        ).readText()
        assertTrue(
            "Android 13+ 必须在入口申请 POST_NOTIFICATIONS 运行时权限",
            activity.contains("Manifest.permission.POST_NOTIFICATIONS"),
        )
        assertTrue(
            "运行时权限申请须走 ActivityCompat.requestPermissions",
            activity.contains("ActivityCompat.requestPermissions("),
        )
    }
}
