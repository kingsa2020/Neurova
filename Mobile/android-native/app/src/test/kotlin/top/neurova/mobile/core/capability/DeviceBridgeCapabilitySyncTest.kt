package top.neurova.mobile.core.capability

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import top.neurova.mobile.core.notification.NotificationItem
import top.neurova.mobile.core.notification.NotificationRing

/**
 * A-04：能力开关/白名单变更必须能同步进通知事件环（DeviceBridgeService 经
 * DeviceAuthStore.revision 实时调用这里的单一映射）。
 */
class DeviceBridgeCapabilitySyncTest {

    private class FakePreferences : top.neurova.mobile.feature.servers.PreferencesStore {
        val values = HashMap<String, String>()
        override fun readString(key: String): String? = values[key]
        override fun writeString(key: String, value: String) {
            values[key] = value
        }
    }

    @Test
    fun syncReflectsCapabilityAndWhitelistChanges() {
        val store = DeviceAuthStore(FakePreferences())
        val ring = NotificationRing(capacity = 10)
        ring.pairingActive = true

        DeviceBridgeCapabilitySync.apply(store, ring)
        assertFalse("默认未授权时通知环不得采集", ring.notificationReadEnabled)
        assertFalse(ring.add(NotificationItem("1", "com.allowed.app", "t", "x", 1)))

        store.setEnabled("notification_read", true)
        store.setNotificationWhitelist(setOf("com.allowed.app"))
        DeviceBridgeCapabilitySync.apply(store, ring)
        assertTrue(ring.notificationReadEnabled)
        assertEquals(setOf("com.allowed.app"), ring.whitelist)
        assertTrue(ring.add(NotificationItem("2", "com.allowed.app", "t", "x", 1)))
        assertFalse("白名单外应用不得入环", ring.add(NotificationItem("3", "com.other.app", "t", "x", 1)))
    }
}
