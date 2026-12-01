package top.neurova.mobile.core.accessibility

import android.content.Context
import android.hardware.display.DisplayManager
import android.os.Build
import android.view.Display
import android.view.Surface

/**
 * 虚拟屏作用域（2026-12-01 Mika 对照计划卡 V1；框架胶水，真机验）：
 *
 * - acquire()：Android 14+ 建虚拟屏（同主屏尺寸 + V1 flag 组合），返回 displayId；
 *   低版本降级返回 DEFAULT_DISPLAY（不建屏，前台操作既有行为）；
 * - release()：释放虚拟屏（DESTROY_CONTENT_ON_REMOVAL 使屏上 App 窗口随屏销毁）；
 * - 关键认知：Android 无障碍服务天然跟随焦点——虚拟屏上的 App 获得焦点时，
 *   rootInActiveWindow 自动指向虚拟屏窗口树，无需 displayId 过滤。
 *
 * 每个 taskId 一个作用域（ScreenExecutors 管理），任务结束即释放。
 */
class VirtualDisplayScope(
    private val context: Context,
    private val displayManager: DisplayManager,
    private val sdkInt: Int = Build.VERSION.SDK_INT,
) {
    @Volatile
    private var virtualDisplay: android.hardware.display.VirtualDisplay? = null
    @Volatile
    private var displayId: Int = Display.DEFAULT_DISPLAY

    /** 创建虚拟屏（幂等：重复调用返回同一 displayId） */
    @Synchronized
    fun acquire(): Int {
        if (virtualDisplay != null) return displayId
        if (!VirtualDisplayPolicy.isolationSupported(sdkInt)) {
            return Display.DEFAULT_DISPLAY  // 降级：不建屏
        }
        val size = VirtualDisplayPolicy.sameSizeAsMain(displayManager) ?: run {
            val metrics = context.resources.displayMetrics
            metrics.widthPixels to metrics.heightPixels
        }
        val density = context.resources.displayMetrics.densityDpi
        virtualDisplay = displayManager.createVirtualDisplay(
            "NeurovaAgentDisplay",
            size.first, size.second, density,
            null,  // surface：null = 不渲染到 Surface，屏只承载 App 窗口
            VirtualDisplayPolicy.virtualDisplayFlags(),
        )
        displayId = virtualDisplay?.display?.displayId ?: Display.DEFAULT_DISPLAY
        return displayId
    }

    /** 释放虚拟屏；屏上 App 窗口随屏销毁（flag 已保证） */
    @Synchronized
    fun release() {
        virtualDisplay?.release()
        virtualDisplay = null
        displayId = Display.DEFAULT_DISPLAY
    }

    /** 当前显示目标：虚拟屏 id 或主屏（降级） */
    fun currentDisplayId(): Int = displayId
}