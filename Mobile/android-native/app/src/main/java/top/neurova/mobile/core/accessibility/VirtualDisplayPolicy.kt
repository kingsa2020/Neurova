package top.neurova.mobile.core.accessibility

import android.hardware.display.DisplayManager
import android.os.Build
import android.view.Display

/**
 * 虚拟屏隔离策略（2026-12-01 Mika 对照计划卡 V1）：
 *
 * Mika 在 Android 14+ 的独立虚拟屏上运行任务，主屏不受干扰。本仓的
 * ExecutorAccessibilityService 操作当前前台屏幕——Agent 任务执行时用户
 * 手机屏幕被劫持。隔离只在 Android 14+（虚拟屏有独立焦点）生效：
 * - isolationSupported：API 34（UPSIDE_DOWN_CAKE）起 true；
 * - resolveDisplayId：隔离生效且有虚拟 displayId → 用虚拟屏；否则回主屏
 *   （低版本降级到前台操作，既有行为不变，不引入新失败面）；
 * - virtualDisplayFlags：公开内容 + 自带内容（DESTROY_CONTENT_ON_REMOVAL 是
 *   @hide flag 不走公开面，屏上 App 窗口由 release() 显式销毁，语义对齐）。
 *
 * 纯逻辑无框架依赖（JVM 单测覆盖）；DisplayManager 调用是框架胶水
 * （VirtualDisplayScope），只上真机验。
 */
object VirtualDisplayPolicy {

    /** 隔离能力档位：Android 14+（API 34）虚拟屏有独立焦点，不抢主屏输入 */
    fun isolationSupported(sdkInt: Int): Boolean =
        sdkInt >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE

    /**
     * 显示目标解析：隔离生效且已建虚拟屏 → 虚拟屏；否则主屏。
     * 降级不引入新行为——低版本与未建屏时与既有前台操作完全一致。
     */
    fun resolveDisplayId(sdkInt: Int, virtualDisplayId: Int?): Int =
        if (isolationSupported(sdkInt) && virtualDisplayId != null) {
            virtualDisplayId
        } else {
            Display.DEFAULT_DISPLAY
        }

    /**
     * 虚拟屏 flags（公开面）：公开（可承载其他 App 窗口）+ 自带内容。
     * DESTROY_CONTENT_ON_REMOVAL 为 @hide flag（SDK 公开枚举不含），
     * 屏上 App 窗口的随屏销毁改由 VirtualDisplayScope.release() 显式保证
     * （任务结束即 release，与 Mika 的语义对齐，实现走公开 API）。
     */
    fun virtualDisplayFlags(): Int = DisplayManager.VIRTUAL_DISPLAY_FLAG_PUBLIC or
        DisplayManager.VIRTUAL_DISPLAY_FLAG_OWN_CONTENT_ONLY

    /** 虚拟屏初始尺寸取主屏度量（与 Mika 同款：同尺寸屏） */
    fun sameSizeAsMain(displayManager: DisplayManager): Pair<Int, Int>? = runCatching {
        val display = displayManager.getDisplay(Display.DEFAULT_DISPLAY) ?: return null
        val metrics = android.util.DisplayMetrics()
        @Suppress("DEPRECATION")
        display.getRealMetrics(metrics)
        metrics.widthPixels to metrics.heightPixels
    }.getOrNull()
}