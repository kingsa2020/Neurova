package top.neurova.mobile.core.capability

import top.neurova.mobile.core.notification.NotificationRing

/**
 * 设备桥授权 → 通知事件环的单一映射（A-04）。
 * 由 DeviceBridgeService 在启动及 DeviceAuthStore.revision 每次推进时调用，
 * 避免授权页开关/白名单变化后通知环仍停在启动时快照。
 */
object DeviceBridgeCapabilitySync {

    const val NOTIFICATION_READ_CAPABILITY = "notification_read"

    fun apply(auth: DeviceAuthStore, ring: NotificationRing) {
        ring.whitelist = auth.notificationWhitelist()
        ring.notificationReadEnabled = auth.isEnabled(NOTIFICATION_READ_CAPABILITY)
    }
}
