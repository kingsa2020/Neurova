package top.neurova.mobile.core.accessibility

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 读屏质量判定判据（2026-12-01 Mika 对照计划卡 V2）：
 * 无障碍树投影够不够用——不够时走截图兜底（Mika 同款策略）：
 * - 可点击节点 >= 3：有足够操作目标；
 * - 或（文本节点 >= 1 且有信息节点）：有内容可读；
 * 全不满足 → 截图兜底。
 */
class ScreenQualityTest {

    private fun node(
        role: String,
        text: String = "",
        label: String = "",
        clickable: Boolean = false,
    ) = ScreenNode(role = role, label = label, text = text, clickable = clickable)

    private fun projection(nodes: List<ScreenNode>) =
        NodeProjector.project(nodes.first().copy(children = nodes.drop(1)))

    @Test
    fun usable_whenEnoughClickables() {
        val root = node("view")
        val proj = projection(listOf(root,
            node("button", clickable = true),
            node("button", clickable = true),
            node("button", clickable = true)))
        assertTrue(ScreenQuality.isUsable(proj))
    }

    @Test
    fun usable_whenHasTextAndInfo() {
        val root = node("view")
        val proj = projection(listOf(root,
            node("text", text = "填写你的姓名"),
            node("text", text = "提交")))
        assertTrue(ScreenQuality.isUsable(proj))
    }

    @Test
    fun notUsable_whenTreeIsEmpty() {
        val proj = projection(listOf(node("view")))
        assertFalse(ScreenQuality.isUsable(proj))
    }

    @Test
    fun notUsable_whenOnlyImages() {
        // canvas/webview 场景：可点击 0、文本只有图片 role
        val root = node("view")
        val proj = projection(listOf(root, node("image"), node("image")))
        assertFalse(ScreenQuality.isUsable(proj))
    }

    @Test
    fun notUsable_whenSingleClickable() {
        val root = node("view", clickable = true)
        val proj = projection(listOf(root))
        assertFalse(ScreenQuality.isUsable(proj))
    }

    @Test
    fun hiddenProjectionIsNeverUsable() {
        val proj = ScreenProjection(nodes = emptyList(), truncated = false, hidden = true)
        assertFalse(ScreenQuality.isUsable(proj))
    }

    @Test
    fun passwordOnlyTextDoesNotCountAsContent() {
        // 密码字段文本被投影打码为 ••••：无真实内容
        val root = node("input", text = "••••")
        val proj = projection(listOf(root))
        assertFalse(ScreenQuality.isUsable(proj))
    }
}