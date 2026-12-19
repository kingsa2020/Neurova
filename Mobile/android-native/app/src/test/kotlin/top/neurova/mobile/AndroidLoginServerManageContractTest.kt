package top.neurova.mobile

import java.io.File
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * A-01：登录门控里的"档案管理"入口不得是空操作。
 *
 * 未登录用户必须能进入 ServerManageScreen 新增/切换服务器档案；否则首启默认档案
 * 不可达时会被困在登录页（原 onOpenServers = {}）。
 */
class AndroidLoginServerManageContractTest {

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
    fun loginGateOpensServerManageScreen() {
        val root = findRepoFile(
            "Mobile/android-native/app/src/main/java/top/neurova/mobile/app/NeurovaAppRoot.kt",
        ).readText()
        val loginBranch = root.substringAfter("Gate.LOGIN ->").substringBefore("Gate.PAIRING ->")
        assertFalse(
            "登录门控 onOpenServers 不得是空操作",
            Regex("""onOpenServers\s*=\s*\{\s*(?:/\*.*?\*/\s*)?\}""", RegexOption.DOT_MATCHES_ALL)
                .containsMatchIn(loginBranch),
        )
        assertTrue("登录门控 onOpenServers 必须打开服务器档案管理状态", loginBranch.contains("onOpenServers = { showLoginServers = true }"))
        assertTrue("未登录分支必须可渲染 ServerManageScreen", loginBranch.contains("ServerManageScreen("))
        assertTrue("登录态档案页返回必须关闭该页", loginBranch.contains("showLoginServers = false"))
        assertTrue("系统返回键在登录态档案页应返回登录页", loginBranch.contains("BackHandler"))
    }
}
