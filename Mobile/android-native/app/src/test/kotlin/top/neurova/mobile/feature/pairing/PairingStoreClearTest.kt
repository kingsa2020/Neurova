package top.neurova.mobile.feature.pairing

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlinx.serialization.json.JsonObject
import top.neurova.mobile.core.net.HttpChannel
import top.neurova.mobile.core.store.CredentialStore

/**
 * 登出清理判据（2026-12-01 MOB-E，审计 P2-21）：
 * - PairingStore.clear() 必须同时删除持久化的长期设备身份（P0-07 后按 serverId 分仓）；
 * - 登出不清登录凭据（access/refresh 保留，供切账号复用）；
 * - AuthStore.logout 语义下配对状态归零，重启 restore() 不得恢复旧配对。
 */
class PairingStoreClearTest {

    /** 可查写的内存凭证仓（记录 remove 动作） */
    private class FakeCredentialStore : CredentialStore {
        val map = mutableMapOf<String, String>()
        var clearPairingCalls = 0
        override fun accessToken(): String = ""
        override fun refreshToken(): String = ""
        override fun deviceSecret(): String = ""
        override fun pairedIdentity(): Pair<String, String>? =
            map["pairing_id"]?.let { it to (map["device_secret"] ?: "") }
        override fun pairedWsUrl(): String = map["ws_url"] ?: ""
        override fun saveTokens(access: String, refresh: String) { map["access"] = access; map["refresh"] = refresh }
        override fun savePairedIdentity(pairingId: String, deviceSecret: String) {
            map["pairing_id"] = pairingId; map["device_secret"] = deviceSecret
        }
        override fun savePairedWsUrl(url: String) { map["ws_url"] = url }
        override fun clearAuth() { map.remove("access"); map.remove("refresh") }
        override fun clearPairing() {
            clearPairingCalls++
            map.remove("pairing_id"); map.remove("device_secret"); map.remove("ws_url")
        }
        override fun accessToken(serverId: String, origin: String): String = accessToken()
        override fun refreshToken(serverId: String, origin: String): String = refreshToken()
        override fun deviceSecret(serverId: String, origin: String): String = deviceSecret()
        override fun pairedIdentity(serverId: String, origin: String): Pair<String, String>? = pairedIdentity()
        override fun pairedWsUrl(serverId: String, origin: String): String = pairedWsUrl()
        override fun saveTokens(serverId: String, origin: String, access: String, refresh: String) =
            saveTokens(access, refresh)
        override fun savePairedIdentity(serverId: String, origin: String, pairingId: String, deviceSecret: String) =
            savePairedIdentity(pairingId, deviceSecret)
        override fun savePairedWsUrl(serverId: String, origin: String, url: String) = savePairedWsUrl(url)
        override fun clearAuth(serverId: String) = clearAuth()
        override fun bindServer(serverId: String, baseUrl: String) = Unit
        override fun clearServerBinding() = Unit
        override fun clearServer(serverId: String) = clearAuth(serverId)
    }

    private fun httpWith(credentials: CredentialStore): HttpChannel = HttpChannel(
        profileProvider = { error("MOB-E 不发真请求") },
        credentials = credentials,
        scope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.Unconfined),
    )

    @Test
    fun clear_removesPersistedPairingIdentity() {
        val credentials = FakeCredentialStore()
        credentials.savePairedIdentity("pair-1", "secret-1")
        credentials.savePairedWsUrl("wss://example/ws")
        val store = PairingStore(httpWith(credentials), credentials)
        assertTrue(store.restore())

        store.clear()

        assertNull(credentials.pairedIdentity())
        assertEquals("", credentials.pairedWsUrl())
        assertEquals(1, credentials.clearPairingCalls)
        assertFalse(store.paired)
        assertEquals("", store.wsUrl)
    }

    @Test
    fun clear_keepsLoginTokensForAccountSwitch() {
        val credentials = FakeCredentialStore()
        credentials.saveTokens("access-1", "refresh-1")
        credentials.savePairedIdentity("pair-1", "secret-1")
        val store = PairingStore(httpWith(credentials), credentials)

        store.clear()

        assertEquals("access-1", credentials.map["access"])
        assertEquals("refresh-1", credentials.map["refresh"])
    }

    @Test
    fun restore_failsAfterClear() = runBlocking {
        val credentials = FakeCredentialStore()
        credentials.savePairedIdentity("pair-1", "secret-1")
        val store = PairingStore(httpWith(credentials), credentials)
        assertTrue(store.restore())

        store.clear()
        // 重启模拟：新建 store 从同一持久化恢复
        val store2 = PairingStore(httpWith(credentials), credentials)
        assertFalse(store2.restore())
    }
}