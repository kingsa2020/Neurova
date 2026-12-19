package top.neurova.mobile.core.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.compose.runtime.snapshotFlow
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import top.neurova.mobile.R
import top.neurova.mobile.core.AppRuntime
import top.neurova.mobile.core.capability.AppStateTracker
import top.neurova.mobile.core.capability.AndroidDeviceExecutors
import top.neurova.mobile.core.capability.DeviceBridgeCapabilitySync
import top.neurova.mobile.core.capability.DeviceCapabilities
import top.neurova.mobile.core.capability.DeviceCommandDispatcher
import top.neurova.mobile.core.capability.MediaProjectionScreenCapture
import top.neurova.mobile.core.capability.ScreenExecutors
import top.neurova.mobile.core.net.MobileWsChannel
import top.neurova.mobile.core.notification.NotificationEvents
import top.neurova.mobile.core.notification.NotificationRingHolder
import top.neurova.mobile.core.protocol.DeviceBridgeEvents
import top.neurova.mobile.core.push.PushTokenRegistrar

/**
 * 设备桥前台服务（2026-11-23 计划卡 A1/A5/A7）：应用级 WS 常连的承载者。
 *
 * - 退后台不断连（前台服务 + 常驻通知），执行端指令随时可达；
 * - 收 `device:execute` → 授权双检（D4：端上逐能力开关）→ 派发器执行
 *   （能力路由/后台闸/幂等去重）→ 同一 socket 回 `device:result`；
 *   AUTHED 时上报 `device:hello` 能力快照（仅含用户开启的子集）；
 * - 通知事件环白名单随授权页同步（A5）；命令执行时更新常驻通知进度（A7）；
 * - 复用 AppRuntime 的单一 WS 通道与配对装配——不另起第二套连接。
 */
class DeviceBridgeService : Service() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private var jobs: List<Job> = emptyList()
    private var executedSteps = 0
    private var screenCapture: MediaProjectionScreenCapture? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        ensureChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val runtime = AppRuntime.instanceOrNull() ?: AppRuntime.instance(this)
        startForeground(NOTIFICATION_ID, buildNotification())
        startBridge(runtime)
        return START_STICKY
    }

    override fun onDestroy() {
        ScreenExecutors.gate.disarm()
        screenCapture?.release()
        screenCapture = null
        jobs.forEach { it.cancel() }
        jobs = emptyList()
        scope.cancel()
        super.onDestroy()
    }

    private fun startBridge(runtime: AppRuntime) {
        if (jobs.isNotEmpty()) return
        val channel = runtime.ws
        val capture = runtime.screenCapture
        screenCapture = capture
        val dispatcher = DeviceCommandDispatcher(
            executors = AndroidDeviceExecutors.all(this, capture),
            appStateProvider = { AppStateTracker.current },
            gate = ScreenExecutors.gate,
        )
        val coordinator = DeviceBridgeCommandCoordinator(
            isCapabilityEnabled = { runtime.deviceAuth.isEnabled(it) },
            gate = ScreenExecutors.gate,
            dispatcher = dispatcher,
            onActivity = { taskId ->
                channel.sendDeviceFrame(DeviceBridgeEvents.buildTask(
                    "renew", taskId, AppStateTracker.current,
                ))
            },
            // V1：任务激活建虚拟屏显示作用域，结束即释放（主屏不被劫持）
            onTaskActive = { taskId -> ScreenExecutors.onTaskActive(taskId, this) },
            onTaskEnded = { taskId -> ScreenExecutors.onTaskEnded(taskId) },
        )
        // A5/MOB-A：通知白名单与上行能力闸随授权仓同步（空 = 全量采集；默认关）
        DeviceBridgeCapabilitySync.apply(runtime.deviceAuth, NotificationRingHolder.ring)

        // 配对就绪即连（幂等入口，2026-11-23 批三根修）：pairing.restore() 在 UI 层
        // 异步完成——冷启动时服务可能先于配对恢复跑到这里，空 wsUrl/空票不得把通道
        // 钉死在 FAILED；等 paired+wsUrl 就绪再发起，重复触发由 connectIfIdle 挡住。
        jobs = listOf(
            scope.launch {
                // A-04：授权页切能力/改白名单后即时同步通知环，不等下次服务重启
                runtime.deviceAuth.revision.collect {
                    DeviceBridgeCapabilitySync.apply(runtime.deviceAuth, NotificationRingHolder.ring)
                }
            },
            scope.launch {
                channel.events.collect { event ->
                    when (event) {
                        is MobileWsChannel.Event.DeviceTaskArrived -> coordinator.onTask(event.window)
                        is MobileWsChannel.Event.DeviceCommandArrived -> {
                            executedSteps += 1
                            updateProgressNotification(event.command.action, executedSteps)
                            channel.sendDeviceFrame(coordinator.handle(event.command))
                        }
                        else -> Unit
                    }
                }
            },
            scope.launch {
                channel.state.collect { state ->
                    // hello 构造收口 AppRuntime.sendDeviceHello（连接/授权变更同一出口）
                    if (state == MobileWsChannel.State.AUTHED) {
                        // MOB-D：重连成功后补发断线期间积压的通知（发失败的回填防丢）
                        resendPendingNotifications(runtime)
                        runtime.sendDeviceHello()
                    }
                }
            },
            scope.launch {
                snapshotFlow {
                    runtime.pairing.paired && runtime.pairing.wsUrl.isNotBlank()
                }.collect { ready ->
                    // 审核整改（MOB-01 欠账）：配对态同步进通知环——未配对停采
                    NotificationRingHolder.ring.pairingActive = ready
                    if (ready) channel.connectIfIdle()
                }
            },
            scope.launch {
                // B7 遗留清偿：登录态就绪即上报 FCM 推送令牌（Firebase 未配置时
                // 注册器如实跳过，零崩溃；凭据到位后自动生效）
                snapshotFlow { runtime.auth.user != null }
                    .collect { loggedIn ->
                        if (loggedIn) {
                            runCatching {
                                PushTokenRegistrar.registerIfNeeded(applicationContext, runtime)
                            }
                        }
                    }
            },
        )
    }

    /**
     * MOB-D 断线补发：AUTHED 重连成功后抽发送断线期间积压的通知（drain 真出队），
     * 发送失败回填环防丢；能力关闭时不动（环未授权采集即为空，双保险）。
     */
    private fun resendPendingNotifications(runtime: AppRuntime) {
        val ring = NotificationRingHolder.ring
        if (!runtime.deviceAuth.isEnabled("notification_read")) return
        val pending = ring.drainPending(limit = 10)
        if (pending.isEmpty()) return
        val frame = NotificationEvents.buildBatchFrame(pending)
        if (!runtime.ws.sendDeviceFrame(frame)) {
            ring.requeue(pending)
        }
    }

    private fun updateProgressNotification(action: String, steps: Int) {
        val manager = getSystemService(NotificationManager::class.java) ?: return
        manager.notify(
            NOTIFICATION_ID,
            NotificationCompat.Builder(this, CHANNEL_ID)
                .setSmallIcon(R.mipmap.ic_launcher)
                .setContentTitle(getString(R.string.device_bridge_notification_title))
                .setContentText(getString(R.string.device_bridge_notification_running, "$action #$steps"))
                .setOngoing(true)
                .build(),
        )
    }

    private fun ensureChannel() {
        val manager = getSystemService(NotificationManager::class.java) ?: return
        if (manager.getNotificationChannel(CHANNEL_ID) == null) {
            manager.createNotificationChannel(
                NotificationChannel(
                    CHANNEL_ID,
                    "设备桥",
                    NotificationManager.IMPORTANCE_LOW,
                ),
            )
        }
    }

    private fun buildNotification(): Notification =
        NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle(getString(R.string.device_bridge_notification_title))
            .setContentText(getString(R.string.device_bridge_notification_idle))
            .setOngoing(true)
            .build()

    companion object {
        const val CHANNEL_ID = "device_bridge"
        const val NOTIFICATION_ID = 1001
    }
}
