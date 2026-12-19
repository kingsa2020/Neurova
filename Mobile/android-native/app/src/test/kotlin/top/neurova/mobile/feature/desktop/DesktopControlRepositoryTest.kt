package top.neurova.mobile.feature.desktop

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import top.neurova.mobile.core.model.ServerProfile
import top.neurova.mobile.core.net.ChannelHttpException
import top.neurova.mobile.core.net.HttpChannel
import top.neurova.mobile.core.store.CredentialStore

/**
 * 桌面控制权仓库契约（MA2，加固批）：desktop pause/resume/takeover/release
 * 走既有 HttpChannel（Bearer 注入 + 信封解包），端点与后端 computer.py 同源：
 *   POST /api/v1/computer/desktop/{pause|resume|takeover|release}，body {session_id}
 * 失败面诚实：非 2xx 抛 ChannelHttpException，不吞不降级。
 */
class DesktopControlRepositoryTest {

    private lateinit var server: MockWebServer

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
    }

    @After
    fun tearDown() {
        runCatching { server.shutdown() }
    }

    private fun newRepo(): DesktopControlRepository {
        val profile = ServerProfile(
            id = "test",
            name = "test",
            baseUrl = server.url("/").toString().trimEnd('/'),
        )
        val http = HttpChannel({ profile }, FakeCredentials(), CoroutineScope(Dispatchers.Unconfined))
        return DesktopControlRepository(http)
    }

    @Test
    fun `pause posts session_id to desktop path`() = runTest {
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """{"code":0,"data":{"session_id":"s1","paused":true,"controller":"user"}}""",
            ),
        )
        val out = newRepo().desktopControl("pause", "s1")
        val recorded = server.takeRequest()
        assertEquals("/api/v1/computer/desktop/pause", recorded.path)
        val body = recorded.body.readUtf8()
        assertTrue("body 含 session_id", body.contains("\"session_id\":\"s1\""))
        assertEquals("user", out pObj "controller")
    }

    @Test
    fun `resume takeover release hit their own paths`() = runTest {
        val repo = newRepo()
        for (action in listOf("resume", "takeover", "release")) {
            server.enqueue(MockResponse().setResponseCode(200).setBody("""{"code":0,"data":{}}"""))
            repo.desktopControl(action, "s2")
            assertEquals("/api/v1/computer/desktop/$action", server.takeRequest().path)
        }
    }

    @Test
    fun `http error surfaces as ChannelHttpException`() = runTest {
        server.enqueue(MockResponse().setResponseCode(403).setBody("""{"detail":"no"}"""))
        try {
            newRepo().desktopControl("pause", "s3")
            throw AssertionError("403 必须抛 ChannelHttpException，不吞")
        } catch (e: ChannelHttpException) {
            assertEquals(403, e.code)
        }
    }
}

// unwrapData 已解包 envelope 返回 data 部分——直接取键
private infix fun Any.pObj(key: String): String {
    val obj = this as kotlinx.serialization.json.JsonObject
    return (obj[key] as kotlinx.serialization.json.JsonPrimitive).content
}

private class FakeCredentials : CredentialStore {
    override fun accessToken(): String = "jwt-test"
    override fun refreshToken(): String = ""
    override fun deviceSecret(): String = ""
    override fun pairedIdentity(): Pair<String, String>? = null
    override fun pairedWsUrl(): String = ""
    override fun saveTokens(access: String, refresh: String) = Unit
    override fun savePairedIdentity(pairingId: String, deviceSecret: String) = Unit
    override fun savePairedWsUrl(url: String) = Unit
    override fun clearAuth() = Unit
    override fun clearPairing() = Unit
    override fun accessToken(serverId: String, origin: String): String = accessToken()
    override fun refreshToken(serverId: String, origin: String): String = ""
    override fun deviceSecret(serverId: String, origin: String): String = ""
    override fun pairedIdentity(serverId: String, origin: String): Pair<String, String>? = null
    override fun pairedWsUrl(serverId: String, origin: String): String = ""
    override fun saveTokens(serverId: String, origin: String, access: String, refresh: String) = Unit
    override fun savePairedIdentity(serverId: String, origin: String, pairingId: String, deviceSecret: String) = Unit
    override fun savePairedWsUrl(serverId: String, origin: String, url: String) = Unit
    override fun clearAuth(serverId: String) = Unit
    override fun bindServer(serverId: String, baseUrl: String) = Unit
    override fun clearServerBinding() = Unit
    override fun clearServer(serverId: String) = Unit
}
