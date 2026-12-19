package top.neurova.mobile.feature.auth

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import top.neurova.mobile.core.net.HttpChannel
import top.neurova.mobile.core.store.CredentialStore

/**
 * 登出清理钩子判据（2026-12-01 MOB-E，审计 P2-21）：
 * - logout 调用注入的 cleanup（清配对身份）——显式登出与 401 吊销共用清理口径；
 * - logout 仍清登录凭据、user 归零；服务器解绑请求失败不阻断本地清理（runCatching）。
 */
class AuthStoreLogoutCleanupTest {

    private class FakeCredentials : CredentialStore {
        var authCleared = false
        var pairingCleared = false
        override fun accessToken(): String = "access"
        override fun refreshToken(): String = "refresh"
        override fun deviceSecret(): String = ""
        override fun pairedIdentity(): Pair<String, String>? = "pair-1" to "secret"
        override fun pairedWsUrl(): String = "wss://x"
        override fun saveTokens(access: String, refresh: String) = Unit
        override fun savePairedIdentity(pairingId: String, deviceSecret: String) = Unit
        override fun savePairedWsUrl(url: String) = Unit
        override fun clearAuth() { authCleared = true }
        override fun clearPairing() { pairingCleared = true }
        override fun accessToken(serverId: String, origin: String): String = accessToken()
        override fun refreshToken(serverId: String, origin: String): String = refreshToken()
        override fun deviceSecret(serverId: String, origin: String): String = ""
        override fun pairedIdentity(serverId: String, origin: String): Pair<String, String>? = pairedIdentity()
        override fun pairedWsUrl(serverId: String, origin: String): String = pairedWsUrl()
        override fun saveTokens(serverId: String, origin: String, access: String, refresh: String) = Unit
        override fun savePairedIdentity(serverId: String, origin: String, pairingId: String, deviceSecret: String) = Unit
        override fun savePairedWsUrl(serverId: String, origin: String, url: String) = Unit
        override fun clearAuth(serverId: String) { authCleared = true }
        override fun bindServer(serverId: String, baseUrl: String) = Unit
        override fun clearServerBinding() = Unit
        override fun clearServer(serverId: String) = Unit
    }

    @Test
    fun logout_invokesCleanupBeforeClearingState() = runBlocking {
        val credentials = FakeCredentials()
        var cleanupCalls = 0
        val http = HttpChannel(
            profileProvider = { error("不发真请求") },
            credentials = credentials,
            scope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.Unconfined),
        )
        // 生产接线（AppRuntime）：logoutCleanup = { pairing.clear() } → credentials.clearPairing()
        val store = AuthStore(http, credentials, servers = fakeServers()) {
            cleanupCalls++
            credentials.clearPairing()
        }

        store.logout()

        assertEquals(1, cleanupCalls)
        assertTrue(credentials.pairingCleared)
        assertTrue(credentials.authCleared)
        assertNull(store.user)
    }

    private fun fakeServers(): top.neurova.mobile.feature.servers.ServersStore =
        top.neurova.mobile.feature.servers.ServersStore(fakePreferences())

    private fun fakePreferences(): top.neurova.mobile.feature.servers.PreferencesStore =
        object : top.neurova.mobile.feature.servers.PreferencesStore {
            private val map = mutableMapOf<String, String>()
            override fun readString(key: String): String? = map[key]
            override fun writeString(key: String, value: String) { map[key] = value }
        }
}