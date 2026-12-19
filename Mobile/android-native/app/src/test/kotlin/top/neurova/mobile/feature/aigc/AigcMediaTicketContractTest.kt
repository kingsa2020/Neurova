package top.neurova.mobile.feature.aigc

import java.io.File
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * C8 残余 / A-08：AIGC 产物 URL 不再拼接登录 JWT（?access_token=），
 * 统一先 GET /generation/files/{name}/ticket 换 60s 单文件票据再拼 ?ticket=。
 */
class AigcMediaTicketContractTest {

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
    fun repositoryResolvesTicketInsteadOfLoginToken() {
        val repo = findRepoFile(
            "Mobile/android-native/app/src/main/java/top/neurova/mobile/feature/aigc/AigcRepository.kt",
        ).readText()
        assertFalse("AigcRepository 不得再拼接 access_token", repo.contains("access_token="))
        assertTrue("取票端点必须为 /generation/files/{name}/ticket", repo.contains("/generation/files/"))
        assertTrue("取票路径必须带 /ticket 后缀", repo.contains("/ticket\""))
        assertTrue("产物 URL 必须拼接 ticket 查询参数", repo.contains("ticket="))
    }

    @Test
    fun screenUsesRepositoryTicketResolutionNotRawAccessToken() {
        val screen = findRepoFile(
            "Mobile/android-native/app/src/main/java/top/neurova/mobile/feature/aigc/AigcScreen.kt",
        ).readText()
        assertFalse("AigcScreen 不得再读取登录 accessToken 拼 URL", screen.contains("accessToken()"))
        assertFalse("AigcScreen 不得出现 access_token 查询参数", screen.contains("access_token="))
        assertTrue("AigcScreen 必须通过仓库 resolveMediaUrl 换票", screen.contains("repo.resolveMediaUrl("))
    }

    @Test
    fun noAndroidSourceBuildsMediaUrlWithAccessTokenQuery() {
        val root = findRepoFile("Mobile/android-native/app/src/main/java")
        val offenders = root.walkTopDown()
            .filter { it.isFile && it.extension == "kt" }
            .filter { it.readText().contains("access_token=") }
            .map { it.name }
            .toList()
        assertTrue("安卓主源码仍存在 access_token= 拼接：$offenders", offenders.isEmpty())
    }
}
