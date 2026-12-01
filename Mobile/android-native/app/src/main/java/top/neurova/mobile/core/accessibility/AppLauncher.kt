package top.neurova.mobile.core.accessibility

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.view.Display

/**
 * 显示目标启动器（2026-12-01 Mika 对照计划卡 V1；框架胶水，真机验）：
 *
 * - launch/openUrl：displayId != DEFAULT_DISPLAY 且 API 26+ 时经
 *   ActivityOptions.setLaunchDisplayId 把 App 启动到指定屏（虚拟屏）；
 *   主屏（DEFAULT_DISPLAY）与低版本走普通 startActivity（既有行为）；
 * - launch_url/open_url 非 http(s) 结构化拒绝（missing_params），不猜意图；
 * - 应用不存在（ActivityNotFoundException）诚实拒绝（app_not_found），
 *   不吞异常冒充成功。
 */
object AppLauncher {

    /** 在指定 display 启动应用（包名直拉） */
    fun launch(context: Context, packageName: String, displayId: Int = Display.DEFAULT_DISPLAY): Boolean {
        if (packageName.isBlank()) return false
        val intent = context.packageManager.getLaunchIntentForPackage(packageName) ?: return false
        return launchOnDisplay(context, intent, displayId)
    }

    /** 在指定 display 启动已解析的 intent（应用名匹配等场景） */
    fun launchOnDisplay(context: Context, intent: Intent, displayId: Int = Display.DEFAULT_DISPLAY): Boolean =
        startOnDisplay(context, intent, displayId)

    /** 在指定 display 打开 URL（http/https 白名单） */
    fun openUrl(context: Context, url: String, displayId: Int = Display.DEFAULT_DISPLAY): Boolean {
        val lower = url.lowercase()
        if (!lower.startsWith("http://") && !lower.startsWith("https://")) return false
        return startOnDisplay(context, Intent(Intent.ACTION_VIEW, Uri.parse(url)), displayId)
    }

    private fun startOnDisplay(context: Context, intent: Intent, displayId: Int): Boolean {
        return try {
            if (displayId != Display.DEFAULT_DISPLAY && Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                val options = android.app.ActivityOptions.makeBasic()
                    .setLaunchDisplayId(displayId)
                    .toBundle()
                context.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), options)
            } else {
                context.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            }
            true
        } catch (_: ActivityNotFoundException) {
            false
        }
    }
}