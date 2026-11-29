package top.neurova.mobile.feature.desktop

import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import top.neurova.mobile.core.net.HttpChannel

/**
 * 桌面控制权仓库（MA2，加固批）：人工暂停/接管/交还——
 * POST /computer/desktop/{pause|resume|takeover|release}，body {session_id}
 * （后端 computer.py C1-2 四端点同源）。经既有 HttpChannel：Bearer 注入 +
 * 信封解包；非 2xx 抛 ChannelHttpException，不吞不降级。
 *
 * 暂停语义：只停 Agent 控制、监看继续；takeover 额外人工持有前台租约；
 * release 强制剥夺任意持有者交还 Agent（归属校验在后端端点层）。
 */
class DesktopControlRepository(private val http: HttpChannel) {

    suspend fun desktopControl(action: String, sessionId: String): JsonElement {
        require(action in ACTIONS) { "非法桌面控制动作: $action（允许 $ACTIONS）" }
        return http.unwrapData(
            http.postJson(
                "/computer/desktop/$action",
                JsonObject(mapOf("session_id" to JsonPrimitive(sessionId))),
            ),
        )
    }

    companion object {
        val ACTIONS = setOf("pause", "resume", "takeover", "release")
    }
}
