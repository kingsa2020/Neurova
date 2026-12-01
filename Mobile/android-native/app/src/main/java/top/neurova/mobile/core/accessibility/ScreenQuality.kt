package top.neurova.mobile.core.accessibility

/**
 * 读屏质量判定（2026-12-01 Mika 对照计划卡 V2，Mika TreeQuality 同款策略）：
 * 无障碍树投影"够不够用"——不够时走截图兜底（见 ScreenObserveExecutor）。
 *
 * 判定标准（保守优先：拿不准就截图）：
 * - 可点击节点 >= 3：有足够操作目标；
 * - 或（文本节点 >= 1 且有信息节点）：有内容可读。
 * 全不满足（含 hidden 投影、只图片、纯打码密码）→ 判定不够用。
 *
 * 纯逻辑无框架依赖（JVM 单测覆盖）。
 */
object ScreenQuality {

    fun isUsable(projection: ScreenProjection): Boolean {
        if (projection.hidden || projection.nodes.isEmpty()) return false
        val clickableCount = projection.nodes.count { it.clickable }
        if (clickableCount >= MIN_CLICKABLES) return true
        val textCount = projection.nodes.count {
            it.text.isNotEmpty() && it.role != "image"
        }
        val infoCount = projection.nodes.count {
            it.role != "image" &&
                !it.text.isBlank() && // 内容节点必须带真实文本
                isRealContentText(it.text)
        }
        return textCount >= 1 && infoCount > 0
    }

    /** 打码文本（••••）不算真实内容 */
    private fun isRealContentText(text: String): Boolean =
        !text.all { it == '•' }

    private const val MIN_CLICKABLES = 3
}