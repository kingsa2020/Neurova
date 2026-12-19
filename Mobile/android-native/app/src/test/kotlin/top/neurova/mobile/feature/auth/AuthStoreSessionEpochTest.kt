package top.neurova.mobile.feature.auth

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.TimeUnit
import top.neurova.mobile.core.model.ServerProfile
import top.neurova.mobile.core.net.HttpChannel
import top.neurova.mobile.core.store.CredentialStore
import top.neurova.mobile.feature.servers.PreferencesStore
import top.neurova.mobile.feature.servers.ServersStore

/**
 * C10：Android AuthStore 登出竞态——登出后迟到的登录响应不得写回凭据/用户。
 *
 * 登录请求在途时用户登出：logout 递增会话 epoch 并清理；旧登录响应随后返回时
 * 必须被 epoch 丢弃，不得 saveTokens / set user / markConnected。
 */
class AuthStoreSessionEpochTest {

    private class RecordingCredentials : CredentialStore {
        var savedAccess = ""
        var savedRefresh = ""
        var cleared = false
        override fun accessToken(): String = savedAccess
        override fun refreshToken(): String = savedRefresh
        override fun deviceSecret(): String = ""
        override fun pairedIdentity(): Pair<String, String>? = null
        override fun pairedWsUrl(): String = ""
        override fun saveTokens(access: String, refresh: String) {
            savedAccess = access
            savedRefresh = refresh
        }
        override fun savePairedIdentity(pairingId: String, deviceSecret: String) = Unit
        override fun savePairedWsUrl(url: String) = Unit
        override fun clearAuth() {
            savedAccess = ""
            savedRefresh = ""
            cleared = true
        }
        override fun clearPairing() = Unit
        override fun accessToken(serverId: String, origin: String): String = accessToken()
        override fun refreshToken(serverId: String, origin: String): String = refreshToken()
        override fun deviceSecret(serverId: String, origin: String): String = ""
        override fun pairedIdentity(serverId: String, origin: String): Pair<String, String>? = null
        override fun pairedWsUrl(serverId: String, origin: String): String = ""
        override fun saveTokens(serverId: String, origin: String, access: String, refresh: String) =
            saveTokens(access, refresh)
        override fun savePairedIdentity(serverId: String, origin: String, pairingId: String, deviceSecret: String) = Unit
        override fun savePairedWsUrl(serverId: String, origin: String, url: String) = Unit
        override fun clearAuth(serverId: String) = clearAuth()
        override fun bindServer(serverId: String, baseUrl: String) = Unit
        override fun clearServerBinding() = Unit
        override fun clearServer(serverId: String) = Unit
    }

    private class MemoryPreferences : PreferencesStore {
        private val map = mutableMapOf<String, String>()
        override fun readString(key: String): String? = map[key]
        override fun writeString(key: String, value: String) { map[key] = value }
    }

    @Test
    fun logoutDuringLoginDiscardsLateResponse() = runBlocking {
        val server = MockWebServer()
        server.start()
        try {
            val profile = ServerProfile(
                id = "test",
                name = "test",
                baseUrl = server.url("/").toString().trimEnd('/'),
            )
            val credentials = RecordingCredentials()
            val http = HttpChannel({ profile }, credentials, CoroutineScope(Dispatchers.Unconfined))
            val store = AuthStore(http, credentials, ServersStore(MemoryPreferences()))
            server.enqueue(
                MockResponse()
                    .setHeadersDelay(400, TimeUnit.MILLISECONDS)
                    .setBody("""{"access_token":"late-access","refresh_token":"late-refresh"}"""),
            )
            server.enqueue(MockResponse().setBody("{}"))
            server.enqueue(MockResponse().setBody("""{"id":"alice","username":"alice","role":"user"}"""))

            val login = async(Dispatchers.IO) { store.login("alice", "secret") }
            server.takeRequest(2, TimeUnit.SECONDS)
            store.logout()
            login.await()

            assertTrue("logout 应清理本地凭据", credentials.cleared)
            assertEquals("迟到登录响应不得写回 access_token", "", credentials.savedAccess)
            assertEquals("迟到登录响应不得写回 refresh_token", "", credentials.savedRefresh)
            assertNull("迟到登录响应不得回填用户", store.user)
            assertFalse("迟到登录不得标记服务器已连接", store.isAdmin)
        } finally {
            server.shutdown()
        }
    }
}
