# Mika 移动端屏幕操作对照实施方案

> 日期：2026-12-01
> 对照对象：wangzan101/Mika（Apache-2.0，10.5k stars，Android AI Agent）
> 本仓移动端：Mobile/android-native（Kotlin + Compose，无障碍读屏+手势注入）
> 定位差异：Mika = 端上自主 Agent；本仓 = PC 后端远程遥控客户端

---

## 0. 结论

Mika 对本仓安卓端有**三条可落地借鉴**：

| 编号 | 借鉴点 | 价值 | 工作量 | 前提 |
|------|--------|------|--------|------|
| V1 | 虚拟屏隔离——后台操作不劫持主屏 | 核心体验差距 | 中 | Android 14+ |
| V2 | 截图兜底——无障碍树读不到时走截图+OCR | 补盲区 | 小 | MediaProjection 权限 |
| V3 | 动作单一入口纪律强化——ResourceScheduler 独占调度 | 防未来漂移 | 小 | 无 |

三条独立可分优先级做，V1 > V2 > V3。

---

## 1. 现状基线

### 1.1 本仓安卓端屏幕操作链路

```
后端 device:execute 帧
  → DeviceCommandDispatcher.handleFrame()
    → GateCheck（ExecutorGate 武装窗口 60s）
    → ScreenObserveExecutor / ScreenGestureExecutor
      → ExecutorAccessibilityService.snapshot()      // 读屏
      → GesturePlanner.plan()                        // 纯逻辑规划
      → ExecutorAccessibilityService.dispatchTap()   // 手势注入
```

关键文件：

| 文件 | 职责 |
|------|------|
| `core/accessibility/ExecutorAccessibilityService.kt` | 无障碍服务胶水层：读屏转换 + 手势注入 |
| `core/accessibility/ScreenModel.kt` | 纯数据模型：ScreenNode + NodeProjector 投影 |
| `core/accessibility/GesturePlanner.kt` | 纯逻辑规划器：op 词表封闭 + 参数校验 |
| `core/accessibility/Guards.kt` | 敏感应用隐身 + 凭据防线 |
| `core/accessibility/ExecutorGate.kt` | 武装窗口（60s 闲置自动解除） |
| `core/capability/ScreenExecutors.kt` | 能力出口：screen_observe / screen_gesture |
| `core/capability/DeviceCommandDispatcher.kt` | 命令派发咽喉 + 后台闸 + 重放去重 |

### 1.2 Mika 的屏幕操作链路

```
用户输入 → TaskService → TaskCenter → TaskRun → AgentLoop
  → SurfaceLayer（读写屏的唯一端口）
    → PhoneOcr / 无障碍树读屏（TreeQuality 判定）
    → ActionExecutor（唯一动作入口，internal 构造函数）
    → ResourceScheduler（手机座位 1-3 独占协调）
  → 背景虚拟屏（Android 14+ 独立焦点）
    → WindowContainerTransaction.moveRootTaskToDisplay
    → SettleBehind（任务结束 App 去留规则）
```

### 1.3 差距清单

| 维度 | 本仓现状 | Mika 做法 | 差距 |
|------|----------|-----------|------|
| 屏幕隔离 | 操作当前前台屏幕 | 独立虚拟屏，主屏不受干扰 | **核心差距** |
| 读屏兜底 | 仅无障碍树投影 | 先读树，不够再截图+OCR | 有盲区 |
| 动作入口 | ScreenExecutors object 单例 | ActionExecutor internal 构造 | 无（已足够） |
| 资源调度 | 无（单任务串行） | ResourceScheduler 座位独占 | 未来扩展 |
| 手势注入 | dispatchGesture | 同 | 无 |
| 凭据防线 | 规划层+执行层双保险 | 同 | 无 |

---

## 2. V1：虚拟屏隔离

### 2.1 问题

当前 `ExecutorAccessibilityService` 操作的是 `rootInActiveWindow`——即**当前前台屏幕**。Agent 任务执行时，用户手机屏幕被劫持：Agent 在读屏/点击，用户看不到自己在用什么。

Mika 的方案：在 Android 14+ 的独立虚拟屏上开 App 操作任务，主屏不受干扰。

### 2.2 技术方案

#### 2.2.1 虚拟屏创建

```kotlin
// 新增：core/accessibility/VirtualDisplayScope.kt

class VirtualDisplayScope(
    private val context: Context,
    private val displayManager: DisplayManager,
) {
    private var virtualDisplay: VirtualDisplay? = null
    private var displayId: Int = Display.DEFAULT_DISPLAY

    /**
     * 创建虚拟屏（与主屏同尺寸），返回 displayId。
     * Android 14+ 有独立焦点；低版本返回 DEFAULT_DISPLAY（降级到前台操作）。
     */
    fun acquire(): Int {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            return Display.DEFAULT_DISPLAY  // 降级：操作主屏
        }
        val metrics = context.resources.displayMetrics
        val display = displayManager.createVirtualDisplay(
            "NeurovaAgentDisplay",
            metrics.widthPixels, metrics.heightPixels, metrics.densityDpi,
            null,  // surface: null = 不渲染到 Surface，只做 Display
            DisplayManager.VIRTUAL_DISPLAY_FLAG_PUBLIC or
            DisplayManager.VIRTUAL_DISPLAY_FLAG_OWN_CONTENT_ONLY or
            DisplayManager.VIRTUAL_DISPLAY_FLAG_DESTROY_CONTENT_ON_REMOVAL,
        )
        displayId = display.displayId
        virtualDisplay = display
        return displayId
    }

    fun release() {
        virtualDisplay?.release()
        virtualDisplay = null
        displayId = Display.DEFAULT_DISPLAY
    }

    fun currentDisplayId(): Int = displayId
}
```

#### 2.2.2 无障碍服务适配虚拟屏

`AccessibilityService` 默认只读主屏。要读虚拟屏上的窗口，需用 `rootInDisplay`（Android 14+）或通过 `AccessibilityNodeInfo` 的 displayId 过滤。

```kotlin
// 修改：ExecutorAccessibilityService.kt

class ExecutorAccessibilityService : AccessibilityService() {

    @Volatile
    private var targetDisplayId: Int = Display.DEFAULT_DISPLAY

    fun setTargetDisplay(displayId: Int) {
        targetDisplayId = displayId
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event?.eventType == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) {
            // 只记录目标屏上的前台包名
            if (event.displayId == targetDisplayId || targetDisplayId == Display.DEFAULT_DISPLAY) {
                currentWindowPackage = event.packageName?.toString().orEmpty()
            }
        }
    }

    /**
     * 读屏：优先读目标虚拟屏的窗口树。
     * Android 14+ rootInDisplay 不可用时降级到 rootInActiveWindow。
     */
    fun snapshot(): ScreenProjection {
        if (SensitiveAppGuard.isHidden(currentWindowPackage)) {
            return ScreenProjection(nodes = emptyList(), truncated = false,
                hidden = true, hiddenReason = "sensitive_app")
        }
        val root = rootInActiveWindow ?: return ScreenProjection(
            nodes = emptyList(), truncated = false, hidden = false)
        // 如果目标屏不是主屏，需在 rootInActiveWindow 树中过滤 displayId
        val filtered = if (targetDisplayId != Display.DEFAULT_DISPLAY) {
            filterByDisplay(root, targetDisplayId)
        } else {
            root
        }
        val converted = convert(filtered, 0) ?: return ScreenProjection(
            nodes = emptyList(), truncated = false, hidden = false)
        return NodeProjector.project(converted)
    }

    private fun filterByDisplay(node: AccessibilityNodeInfo, displayId: Int): AccessibilityNodeInfo? {
        // AccessibilityNodeInfo 没有直接 displayId 字段；
        // 实际方案：用 findFocus + displayId 过滤，或通过 WindowManager 获取指定屏的 root
        // Android 14+ 可用 getRootInDisplay(displayId)（需 @hide API 或反射）
        // 降级方案：如果虚拟屏上的 App 拿到焦点，rootInActiveWindow 会指向它
        return node  // 简化：虚拟屏 App 获得焦点时 rootInActiveWindow 自动指向它
    }
}
```

**关键认知**：Android 的无障碍服务**天然跟随焦点**——当虚拟屏上的 App 获得焦点时，`rootInActiveWindow` 会自动指向虚拟屏上的窗口树。不需要额外的 displayId 过滤。核心工作是让虚拟屏上的 App 获得焦点。

#### 2.2.3 在虚拟屏上启动 App

```kotlin
// 新增：core/accessibility/AppLauncher.kt

object AppLauncher {

    /**
     * 在指定 display 上启动 App。
     * Android 14+ 可通过 ActivityOptions.setLaunchDisplayId 指定。
     * 低版本降级到默认 display。
     */
    fun launch(
        context: Context,
        packageName: String,
        displayId: Int = Display.DEFAULT_DISPLAY,
    ): Boolean {
        val intent = context.packageManager.getLaunchIntentForPackage(packageName)
            ?: return false

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE &&
            displayId != Display.DEFAULT_DISPLAY) {
            val options = ActivityOptions.makeBasic()
                .setLaunchDisplayId(displayId)
                .toBundle()
            context.startActivity(intent, options)
            return true
        }
        context.startActivity(intent)
        return true
    }

    /**
     * 在虚拟屏上打开 URL。
     */
    fun openUrl(
        context: Context,
        url: String,
        displayId: Int = Display.DEFAULT_DISPLAY,
    ): Boolean {
        val intent = Intent(Intent.ACTION_VIEW, Uri.parse(url))
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE &&
            displayId != Display.DEFAULT_DISPLAY) {
            val options = ActivityOptions.makeBasic()
                .setLaunchDisplayId(displayId)
                .toBundle()
            context.startActivity(intent, options)
            return true
        }
        context.startActivity(intent)
        return true
    }
}
```

#### 2.2.4 任务窗口与虚拟屏生命周期

```kotlin
// 修改：core/capability/ScreenExecutors.kt

object ScreenExecutors {

    val gate = ExecutorGate()

    // V1 新增：虚拟屏作用域（每个 taskId 一个）
    private val displayScopes = mutableMapOf<String, VirtualDisplayScope>()

    /**
     * 命令到达时：确保该 taskId 的虚拟屏已创建。
     * Android 14+ 走虚拟屏；低版本降级到主屏。
     */
    private fun ensureDisplay(
        taskId: String,
        context: Context,
        displayManager: DisplayManager,
    ): Int {
        displayScopes[taskId]?.let { return it.currentDisplayId() }
        val scope = VirtualDisplayScope(context, displayManager)
        val displayId = scope.acquire()
        displayScopes[taskId] = scope
        ExecutorAccessibilityService.active?.setTargetDisplay(displayId)
        return displayId
    }

    /**
     * 任务结束时释放虚拟屏。
     */
    fun releaseDisplay(taskId: String) {
        displayScopes.remove(taskId)?.release()
        if (displayScopes.isEmpty()) {
            ExecutorAccessibilityService.active?.setTargetDisplay(Display.DEFAULT_DISPLAY)
        }
    }
}
```

### 2.3 降级策略

| API 级别 | 行为 |
|----------|------|
| Android 14+（API 34） | 虚拟屏隔离，主屏不受干扰 |
| Android 12-13（API 31-33） | 降级到前台操作（当前行为不变） |
| Android 10-11（API 29-30） | 降级到前台操作 |
| Android 9-（API < 29） | 降级到前台操作 |

降级不引入新行为，`VirtualDisplayScope.acquire()` 直接返回 `DEFAULT_DISPLAY`。

### 2.4 后端协议适配

后端 `DEVICE_CAPABILITIES` 词表已含 `screen_observe` / `screen_gesture`，无需新增能力项。但可选新增 `virtual_display` 能力声明，让后端知道端上支持虚拟屏隔离（用于 UI 提示或任务编排优化）：

```python
# neurova/tunnel/protocol.py DEVICE_CAPABILITIES 可选新增
"virtual_display",  # 端上支持 Android 14+ 虚拟屏隔离
```

### 2.5 测试策略

| 层 | 测试 | 方式 |
|----|------|------|
| JVM 单测 | VirtualDisplayScope.acquire/release 纯逻辑 | `app/src/test/kotlin/` |
| JVM 单测 | AppLauncher.displayId 选择逻辑 | 同上（mock ActivityOptions） |
| 真机 | Android 14+ 虚拟屏上操作 App，主屏不受干扰 | 真机手测 |
| 真机 | 降级路径：Android 13 设备操作仍走前台 | 真机手测 |
| 真机 | 虚拟屏释放后 App 窗口销毁 | 真机手测 |

### 2.6 影响面

| 文件 | 改动类型 |
|------|----------|
| `core/accessibility/VirtualDisplayScope.kt` | 新增 |
| `core/accessibility/AppLauncher.kt` | 新增 |
| `core/accessibility/ExecutorAccessibilityService.kt` | 修改：加 targetDisplayId |
| `core/capability/ScreenExecutors.kt` | 修改：加 displayScopes 管理 |
| `neurova/tunnel/protocol.py` | 可选：新增 virtual_display 能力项 |

---

## 3. V2：截图兜底

### 3.1 问题

当前读屏走 `AccessibilityNodeInfo` 树投影。Canvas、WebView、游戏引擎等场景下无障碍树可能为空或内容极少（如 Flutter 渲染的界面只有一个 `android.view.View` 节点）。Mika 的方案：先读树，`TreeQuality` 判定不够时走截图 + OCR。

### 3.2 技术方案

#### 3.2.1 TreeQuality 判定

```kotlin
// 新增：core/accessibility/ScreenQuality.kt

object ScreenQuality {

    /**
     * 判定无障碍树投影是否"够用"。
     * 标准：
     * - 可点击节点 >= 3：有足够的操作目标
     * - 文本节点 >= 1：有内容可读
     * - 非密码、非全屏图片节点 > 0：有信息
     *
     * 全不满足 → 判定不够用，走截图兜底。
     */
    fun isUsable(projection: ScreenProjection): Boolean {
        if (projection.hidden) return false
        val clickableCount = projection.nodes.count { it.clickable }
        val textCount = projection.nodes.count { it.text.isNotEmpty() && it.role != "image" }
        val infoCount = projection.nodes.count {
            it.role != "image" && !it.isPassword && (it.label.isNotEmpty() || it.text.isNotEmpty())
        }
        return clickableCount >= 3 || (textCount >= 1 && infoCount > 0)
    }
}
```

#### 3.2.2 截图采集

```kotlin
// 新增：core/accessibility/ScreenCapture.kt

class ScreenCapture(private val context: Context) {

    private var mediaProjection: MediaProjection? = null
    private var projectionCallback: MediaProjection.Callback? = null

    /**
     * 请求 MediaProjection 权限（需用户弹窗授权一次）。
     * 返回 true 表示权限已授予，可开始截屏。
     */
    fun requestPermission(activity: Activity, requestCode: Int) {
        val projectionManager =
            context.getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        activity.startActivityForResult(
            projectionManager.createScreenCaptureIntent(),
            requestCode,
        )
    }

    /**
     * 从 ActivityResult 启动 MediaProjection。
     */
    fun start(resultCode: Int, data: Intent) {
        val projectionManager =
            context.getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        mediaProjection = projectionManager.getMediaProjection(resultCode, data)
    }

    /**
     * 截取当前屏幕，返回 PNG 字节。
     * 仅截取目标 display（Android 14+ 可指定 displayId）。
     */
    fun capture(displayId: Int = Display.DEFAULT_DISPLAY): ByteArray? {
        val projection = mediaProjection ?: return null
        val metrics = context.resources.displayMetrics
        val bitmap = Bitmap.createBitmap(metrics.widthPixels, metrics.heightPixels, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bitmap)
        projection.createVirtualDisplay(
            "NeurovaScreenCapture",
            metrics.widthPixels, metrics.heightPixels, metrics.densityDpi,
            Surface(canvas),
            DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
        )
        // 等待一帧渲染
        Thread.sleep(100)
        val stream = ByteArrayOutputStream()
        bitmap.compress(Bitmap.CompressFormat.PNG, 90, stream)
        return stream.toByteArray()
    }

    fun stop() {
        mediaProjection?.stop()
        mediaProjection = null
    }
}
```

#### 3.2.3 截图执行器

```kotlin
// 新增：core/capability/ScreenCaptureExecutor.kt

class ScreenCaptureExecutor(
    private val capture: ScreenCapture,
    private val quality: ScreenQuality = ScreenQuality,
) : DeviceActionExecutor {

    override val action = "screen_capture"

    override suspend fun execute(payload: JsonObject): ExecuteOutcome {
        val bytes = capture.capture()
            ?: return ExecuteOutcome.error("capture_failed", "截图采集失败（未授权或已停止）")
        val b64 = Base64.encodeToString(bytes, Base64.NO_WRAP)
        return ExecuteOutcome.ok(JsonObject(mapOf(
            "screenshot_b64" to JsonPrimitive(b64),
            "width" to JsonPrimitive(capture.width),
            "height" to JsonPrimitive(capture.height),
        )))
    }
}
```

#### 3.2.4 读屏兜底集成

```kotlin
// 修改：ScreenObserveExecutor

class ScreenObserveExecutor(
    private val capture: ScreenCapture? = null,
) : DeviceActionExecutor {

    override val action = "screen_observe"

    override suspend fun execute(payload: JsonObject): ExecuteOutcome {
        val check = serviceOrRefusal()
        val service = check.service
        if (service == null) return check.refusal ?: ExecuteOutcome.error("executor_error", "未武装")

        val projection = service.snapshot()

        // V2：截图兜底——无障碍树不够用时补截图
        if (ScreenQuality.isUsable(projection).not() && capture != null) {
            val bytes = capture.capture()
            if (bytes != null) {
                val b64 = Base64.encodeToString(bytes, Base64.NO_WRAP)
                return ExecuteOutcome.ok(NodeProjector.toPayload(projection).let { base ->
                    base.toMutableMap().apply {
                        put("screenshot_b64", JsonPrimitive(b64))
                        put("fallback", JsonPrimitive("capture"))
                    }
                })
            }
        }

        return ExecuteOutcome.ok(NodeProjector.toPayload(projection))
    }
}
```

### 3.3 后端协议适配

后端 `DEVICE_CAPABILITIES` 新增：

```python
"screen_capture",  # 截屏兜底（无障碍树不够用时）
```

### 3.4 测试策略

| 层 | 测试 | 方式 |
|----|------|------|
| JVM 单测 | ScreenQuality.isUsable 各场景判定 | 纯逻辑单测 |
| 真机 | Canvas App 读屏为空时触发截图兜底 | 真机手测 |
| 真机 | 正常 App 读屏走无障碍树不触发截图 | 真机手测 |

### 3.5 影响面

| 文件 | 改动类型 |
|------|----------|
| `core/accessibility/ScreenQuality.kt` | 新增 |
| `core/accessibility/ScreenCapture.kt` | 新增 |
| `core/capability/ScreenCaptureExecutor.kt` | 新增 |
| `core/capability/ScreenExecutors.kt` | 修改：ScreenObserveExecutor 加兜底 |
| `neurova/tunnel/protocol.py` | 修改：DEVICE_CAPABILITIES 新增 screen_capture |

---

## 4. V3：动作入口纪律强化

### 4.1 问题

当前 `ScreenExecutors` 是 `object` 单例，`DeviceCommandDispatcher` 通过构造注入执行器列表。结构已经合理，但缺少 Mika 的 `ResourceScheduler` 独占调度——如果未来支持多任务并发操作设备，会冲突。

### 4.2 技术方案（轻量版）

```kotlin
// 新增：core/capability/ResourceScheduler.kt

class ResourceScheduler(
    private val maxSeats: Int = 1,  // 当前只需 1 个座位
) {
    private val seats = mutableMapOf<String, String>()  // taskId → resourceName

    /**
     * 占用一个操作座位。已被其他 taskId 占用时拒绝。
     */
    fun acquire(taskId: String, resource: String = "screen"): Boolean {
        if (seats.size >= maxSeats) return false
        if (seats.values.contains(resource)) return false
        seats[taskId] = resource
        return true
    }

    fun release(taskId: String) {
        seats.remove(taskId)
    }

    fun isHeld(resource: String = "screen"): Boolean = seats.values.contains(resource)
}
```

集成到 `DeviceCommandDispatcher`：

```kotlin
// 修改：DeviceCommandDispatcher

class DeviceCommandDispatcher(
    private val executors: Map<String, DeviceActionExecutor>,
    private val appStateProvider: () -> String = { "foreground" },
    private val dedupCapacity: Int = DEFAULT_DEDUP_CAPACITY,
    private val gate: ExecutorGate = ExecutorGate(),
    private val scheduler: ResourceScheduler = ResourceScheduler(),
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private fun executeNow(command: DeviceCommand): JsonObject {
        // ... 原有 gate 检查 ...
        if (command.action in DeviceCapabilities.SCREEN_ACTIONS && !scheduler.acquire(command.taskId)) {
            return DeviceBridgeEvents.buildResult(
                command.commandId, "error", JsonObject(emptyMap()),
                errorPayload("resource_busy", "屏幕操作被其他任务占用"),
            )
        }
        // ... 原有执行逻辑 ...
    }
}
```

### 4.3 测试策略

| 层 | 测试 | 方式 |
|----|------|------|
| JVM 单测 | ResourceScheduler.acquire/release 独占语义 | 纯逻辑单测 |

### 4.4 影响面

| 文件 | 改动类型 |
|------|----------|
| `core/capability/ResourceScheduler.kt` | 新增 |
| `core/capability/DeviceCommandDispatcher.kt` | 修改：加 scheduler |

---

## 5. 实施顺序

```
V3（ResourceScheduler，半小时）→ V2（截图兜底，半天）→ V1（虚拟屏，1-2 天）
```

V3 最简单且不影响现有行为，单独提一笔。V2 改变 ScreenObserveExecutor 行为，需 A/B 回归。V1 改动面最大，单独一批。

---

## 6. 风险与缓解

| 风险 | 概率 | 影响 | 缓解 |
|------|------|------|------|
| VirtualDisplay API 在某些 ROM 上不可用 | 中 | 降级到前台操作 | acquire() try-catch 降级 |
| MediaProjection 权限弹窗打断用户 | 中 | UX 差 | 首次使用时引导授权，后续静默 |
| 虚拟屏上 App 不响应无障碍事件 | 低 | 读屏为空 | V2 截图兜底接住 |
| 手势坐标在虚拟屏与主屏间偏移 | 低 | 点击错位 | 虚拟屏与主屏同尺寸，坐标一致 |

---

## 7. 不借鉴项（明确排除）

| Mika 特性 | 排除理由 |
|-----------|----------|
| 无线调试配对启动 phone helper | 本仓已有 mobile_pairing 三档（直连/中继/自定义） |
| 端上多 Provider 直连 | 本仓走 PC 后端统一调度，端上不需要直连 |
| Linux 沙箱 | 后端已有完整沙箱，移动端远程调用即可 |
| 无服务端架构 | 本仓是客户端-服务端架构 |
| 技能自学习 | 属功能扩展非架构借鉴，另批规划 |

---

## 8. 鸿蒙端可行性核查（2026-12-01，OpenHarmony 官方文档逐条核验）

> 核验来源：OpenHarmony 官方文档仓（gitee.com/openharmony/docs 的 GitHub 镜像），
> API 参考以 `zh-cn/application-dev/reference/` 为准。HarmonyOS NEXT 与 OpenHarmony
> API 版本号同源对照（API 16 ≈ HarmonyOS 5.0.x 起步档，API 21+ 对应 5.1/6.0 档）。

### 8.1 逐项结论

| 能力 | 鸿蒙 API | 三方应用可用性 | 依据 |
|------|----------|----------------|------|
| **V1 虚拟屏创建** | `display.createVirtualScreen`（API 16+） | ✅ 可申请 | 受限开放权限 `ohos.permission.ACCESS_VIRTUAL_SCREEN`（system_basic + system_grant，ACL 声明；`restricted-permissions.md` 收录） |
| **V1 虚拟屏销毁/渲染** | `destroyVirtualScreen` / `setVirtualScreenSurface`（API 16+） | ✅ 同上 | 同上 |
| **V1 虚拟屏焦点** | `VirtualScreenConfig.supportsFocus`（API 22+） | ✅ 参数自带 | `js-apis-display.md` VirtualScreenConfig |
| **V1 把其他 App 启动到虚拟屏** | 无公开 API | ❌ **不可行** | 无障碍通道 `startAbility`（12+）标注「系统接口」；公开 `startAbility` 无 displayId 落屏参数 |
| **V1 跨应用读屏** | `getRootInActiveWindow` / `getAccessibilityWindowsSync` / `getElements`（18+/20+） | ❌ **仅系统应用** | 全部标注「系统接口：此接口为系统接口」+ 需 `ACCESSIBILITY_EXTENSION_ABILITY`（`js-apis-inner-application-accessibilityExtensionContext-sys.md`） |
| **V1 节点操作（点击/设文本）** | `AccessibilityElement.executeAction`（20+） | ❌ **仅系统应用** | 同上 |
| **V1 手势注入** | `injectGesture` / `injectGestureSync` | ❌ **不可行** | API 12 起废弃，文档原文「**系统不再开放相关能力**」（公开版 `accessibilityExtensionContext.md`） |
| **V2 全屏截屏** | `screenshot.capture({displayId})`（API 14+） | ✅ 完全开放 | `ohos.permission.CUSTOM_SCREEN_CAPTURE`：**normal 级 + user_grant（用户弹窗）**，API 21 起支持 Phone（`permissions-for-all-user.md`） |
| **V2 按屏截取** | `capture` 的 `CaptureOption.displayId` | ✅ 可指定屏 | 可截虚拟屏（含自建虚拟屏） |
| **V2 区域截屏** | `screenshot.pick`（API 14+） | ✅ 同权限 | 同上 |

### 8.2 平台级差异（与 Android 对照）

**鸿蒙把「跨应用自动化」三件套整体收归系统侧**，这是与 Android 的本质差异：

1. Android 的 `AccessibilityService` 对三方开放读屏 + 手势注入（本仓安卓端 V1/V2 的地基）；
2. 鸿蒙 `AccessibilityExtensionAbility` 框架本身公开（API 9+），但**现行读屏/节点操作/手势注入接口全部为系统接口**；
   公开文档保留的是 API 12 废弃桩，措辞为「系统不再开放相关能力」；
3. 手势/输入注入在公开 input-kit（`@ohos.multimodalInput`）也只有监听（`INPUT_MONITORING`）与拦截
   （`INTERCEPT_INPUT_EVENT`，均为受限开放权限），**无注入面**。

### 8.3 鸿蒙端落地边界

| 项 | 结论 |
|----|------|
| V1 虚拟屏隔离（Mika 式后台操作 App） | **三方应用不可行**——虚拟屏能建能截，但「其他 App 上屏」与「控制它」两环均为系统接口/无 API |
| V2 截屏兜底 | **可行**——`screenshot.capture` 三方开放，normal 级用户弹窗授权；截图无端上 OCR，走后端多模态模型读图（后端已有多模态链路） |
| 跨 App 读屏+手势（screen_observe/screen_gesture 等价物） | **三方不可行**，平台级限制；仅系统应用/MDM/企业类应用通道存在 |
| 本仓鸿蒙端现状影响 | `BACKGROUND_UNSAFE_ACTIONS` 里声明的 screen_observe/screen_gesture 在鸿蒙端保持 `unsupported_method` 诚实拒绝（现状即终态），除非未来走系统应用或 MDM 通道 |

### 8.4 可落地的鸿蒙端增量（若拍板）

仅一项有意义：**鸿蒙端 `screenshot.capture` 截屏上报**（对齐安卓端 V2）——
后端下发 `screen_capture` 命令 → 鸿蒙端弹窗授权一次 → 截当前屏（或指定 displayId）→
base64 回传 → 后端多模态模型读图。此能力让鸿蒙端从「无屏幕感知」升级为「有截屏感知」，
虽不能操作，但 agent 至少能看见用户屏幕并给出下一步建议（人在环回显）。

依赖约束：
- API 21 起才支持 Phone 截屏（API 14-20 仅平板/2in1）；本仓 harmony 工程 compileSdk 26.0.0，版本满足；
- 权限申请走 ACL 声明 + 运行时 `requestPermissionsFromUser` 弹窗；
- 隐私红线：截屏内容含全屏敏感信息，须复用安卓端 M3 凭据防线思路——回传前不做端上脱敏的话，
  必须标注「不可信结果声明」并在后端落敏感值打码。

### 8.5 小艺（HarmonyOS 7.0 / API 24-26）操作 App 的机制解剖（2026-12-01 补充核验）

> 核验来源：OpenHarmony 官方文档仓 `apis-ability-kit` 的 Agent 系列与意图框架文档。
> HarmonyOS 7.0 对应 API 24-26 档（AgentCard 文档出现「API 版本 26.0.0」表述）。

小艺能操作 App，靠的是**三条通道叠加**，其中 GUI 自动化通道是三方应用拿不到的那条：

**通道一 · 结构化意图（主路径，API 11+ 公开）**——`insightIntent` 意图框架：
App 把自身能力声明为结构化意图（打开页面/后台执行/拉起 UIExtension 三种 ExecuteMode），
小艺拿到用户指令后**直接结构化调用意图**，不碰 UI、不需要读屏。
App 侧开发面：`InsightIntentDecorator`（装饰器声明）、`InsightIntentEntryExecutor`（执行器）、
`insightIntentProvider`（提供方）——全部三方可用。

**通道二 · 智能体运行时（API 24 新增）**——`AgentExtensionAbility` 框架：
App 可实现 `AgentExtensionAbility` 并在 `agent_config.json` 里配置 **AgentCard**（智能体「名片」：
agentId/name/description/skills/defaultInputModes/defaultOutputModes/capabilities——结构与 A2A 协议
AgentCard 同构），通过 `AgentHostProxy`（sendData/authorize IPC）与宿主双向通信。
**但宿主侧（发现/连接/编排）全被钉成系统接口**：`agentManager.getAllAgentCards`（需
`GET_AGENT_CARD`）、`connectAgentExtensionAbility`（需 `CONNECT_AGENT`）、`registerAgentCard`
（需 `MODIFY_AGENT_CARD`）均标注「此接口为系统接口」——**三方应用只能当被编排的 Server，
不能当编排别人的 Client（宿主）**。小艺是唯一内置宿主。

**通道三 · GUI 自动化（兜底路径，系统专属）**——小艺是系统应用，独占 §8.1 已核验的
系统接口级无障碍读屏（`getRootInActiveWindow`/`executeAction`）+ 手势注入
（API 12 起「系统不再开放」），配合系统级多模态模型理解屏幕。意图和智能体都没覆盖的 App，
小艺退回「像人一样看屏幕点按钮」的 GUI 模式。

**对 Neurova 的启示（与 neuacp/ACP 战略同构）**：

| 通道 | 三方可用性 | Neurova 可做的事 |
|------|-----------|------------------|
| InsightIntent 意图注册 | ✅ API 11+ 公开 | 把 Neurova 核心能力（对话问答、记忆检索、任务创建）声明为意图，小艺可结构化调起——「问智星」直达，不经任何 UI 交互 |
| AgentExtensionAbility 智能体注册 | ✅ 注册侧公开 | 把 Neurova agent 注册为鸿蒙智能体（AgentCard 声明 skills/inputModes），被小艺编排；「操作其他 App」那一环由小艺的系统 GUI 通道完成，Neurova 只出大脑 |
| agentManager 宿主编排 | ❌ 系统接口 | **不可行**——Neurova 想在鸿蒙上当「编排其他智能体/操作其他 App 的总控」没有合法通道，与 §8.1 结论闭环 |
| GUI 自动化操作其他 App | ❌ 系统专属 | 维持 §8.3：`unsupported_method` 诚实拒绝即终态 |

**战略结论**：在鸿蒙生态里，Neurova 的正确姿态是「被编排的智能体 Provider」而非「编排者」——
与安卓端（自己当编排者、无障碍当手）形成镜像分工。若拍板立项，AgentExtensionAbility 注册
（API 24+，AgentCard + agent_config.json + HostProxy IPC）是一张独立卡，
InsightIntent 意图声明（API 11+）是门槛更低的先行卡，两者都不触碰系统接口红线。

### 8.6 「自研大脑 + 借小艺之手」路线评估（2026-12-01，回应"与小艺直接交互操作 App"命题）

> 命题：Neurova 不自己操作 App，改为与小艺直接交互、调用小艺的执行能力（skill）完成操作。
> 核验补充：`agentConstant.md`（公开面仅 `AgentCardType` 枚举，APP 类型=三方、LOW_CODE=系统应用专属）、
> `AgentExtensionContext`（公开面仅读自身 agentCard）、`startAbilityByType` 垂类面板
> （仅导航/金融/邮件/航班/快递五类，无 AI 助手类型）。

**判定：主动调用小艺——不可行；反向接入小艺调用链——可行且是唯一合法形态。**

**主动方向（Neurova → 小艺）全部堵死，逐条证据**：

| 尝试通道 | 结论 | 证据 |
|----------|------|------|
| 编排小艺（当宿主调智能体） | ❌ | `agentManager.connectAgentExtensionAbility` 需 `CONNECT_AGENT` 且「此接口为系统接口」——宿主资格系统专属 |
| 请求宿主执行 GUI 动作（反向委托） | ❌ | `AgentHostProxy` 公开面只有 `sendData`（发数据）与 `authorize`（发认证请求），**无「请求宿主执行动作/工具」接口**——即使被小艺编排，Neurova 也不能在会话中命令小艺去点按钮 |
| 拉起系统 AI 助手垂类面板 | ❌ | `startAbilityByType` 垂类仅 navigation/finance/mail/flight/express，无 assistant 类型 |
| 语音/唤醒通道交互 | ❌ | `@ohos.ai.intelligentVoice` 整模块「系统接口」 |
| 手势注入自代劳 | ❌ | §8.1 已证：API 12 起「系统不再开放相关能力」 |
| 隐式 Want 拉起小艺 UIAbility | ⚠️ 不算编排 | 至多把用户领到小艺界面；无参数契约、无结果回流，非文档化契约面，随时可被收紧——不可当架构，至多 P3 实验卡真机验证 |

**合法形态（小艺 → Neurova，被动接入）**：把 Neurova 插进小艺的调用链，让编排方向倒过来——

```
用户对小艺说「用智星帮我处理 X」
  → 小艺（宿主，GUI 特权在握）经 agentManager 发现 Neurova 的 AgentCard
  → connectAgentExtensionAbility 连上 Neurova 的 AgentExtensionAbility
  → Neurova 出大脑：理解任务、规划步骤、经 AgentHostProxy.sendData 回传结果/追问
  → 需要「点开某 App 操作」的环节：小艺用自己的系统级 GUI 通道执行（宿主职权）
  → 全程 Neurova 零系统权限要求，合规
```

该形态下「操作 App」这一环天然归小艺——**这正是"调用小艺 skill"在本平台上唯一成立的方向**：
不是 Neurova 调小艺，而是 Neurova 把自己做成小艺可编排的智能体，GUI 执行力由宿主供给。
AgentCard 的 `skills`/`defaultInputModes`/`defaultOutputModes`/`provider`/`documentationUrl` 字段
即为这类生态分发设计（LOW_CODE 卡片类型则证明华为同时运营低代码智能体上架通道，系统应用专属）。

**落地两卡（若拍板，均不触系统接口红线）**：
- **HM-A 先行卡 · InsightIntent 意图声明**（API 11+，公开）：把「问智星/记到智星/查智星记忆」等
  能力声明为意图，小艺与系统入口可结构化调起 Neurova；改动面小、真机验证快。
- **HM-B 完整卡 · AgentExtensionAbility 智能体注册**（API 24+，公开）：实现
  AgentExtensionAbility + agent_config.json（AgentCard 声明 skills 与输入输出模式）+
  AgentHostProxy IPC 服务端逻辑；让小艺可发现/连接/编排 Neurova。
  约束：compileSdk 需升到 API 24 档（本仓 harmony 工程 26.0.0 满足）；真机需鸿蒙 7.0+ 档系统。
- **P3 实验卡（可选） · 隐式拉起小艺**：真机验证小艺入口 ability 是否 exported 且接受指令参数、
  有无回调——纯侦察性质，验证结果只决定「能否把用户引导到小艺」这一 UX 增强，不进架构。

**明确不做**：任何依赖系统接口/系统权限（CONNECT_AGENT、注入手势、intelligentVoice）的调用路径；
把「隐式拉起小艺」当任务执行主通道（无契约、无回流、随时失效）。

---

## 9. 并入：全仓审计未修复移动端项（源自 2026-11-25 审计报告 §17.3 未修清单）

> 来源：[全仓逐文件审计报告_2026-11-25.md](../05-reports/全仓逐文件审计报告_2026-11-25.md)
> §17.3 未修清单点名「MOB-01/02/03、DEAD-12、P2-21、P2-25 需 Mobile 构建/真机环境，随移动端批次处理」。
> 本节把 6 项未修复发现全文并入本计划，作为移动端批次的必修项，与 V1/V2/V3 及 HM 卡同批排期。
> 注：审计中的移动端 P0-07（跨服务器复用 token）、P2-22/23/24（SSE 退役/WS 可靠性/屏幕执行器
> 显式任务窗口）已修复，不在并入范围；其中 P2-24 的「显式任务窗口」即本计划 V1 所描述的
> ExecutorGate 任务窗口机制，已与后端 start/renew/end 单任务互斥、120s 上限咬合。

### 9.1 MOB-01 安卓通知监听绕过能力闸（P1）

- 状态：静态确认（未修复）。
- 位置：`Mobile/android-native/app/src/main/java/top/neurova/mobile/core/notification/NeurovaNotificationListener.kt:15-39`；
  `NotificationRing.kt:23-25`；`DeviceBridgeService.kt:72-99`。
- 证据：收到通知直接入环并 sendDeviceFrame，不检查登录、配对或 `notification_read` 能力；白名单空白时全放行。
  下行 command 有能力检查，形成上行/下行不对称的反证。
- 影响：未授权采集/上传通知文本。
- 修复要点：上行与下行共用同一能力闸（与 `DeviceCommandDispatcher` 的 BACKGROUND_UNSAFE 检查同源）；
  默认拒绝，白名单显式授权；入环前校验配对身份有效。
- 卡建议：**MOB-A**（安卓，依赖 V3 的资源调度/能力闸单源，可在其后实施）。

### 9.2 MOB-02 鸿蒙长期凭据明文持久化（P1）

- 状态：静态确认（未修复）。
- 位置：`Mobile/harmony/entry/src/main/ets/libs/adapters/StorageAdapter.ets:38-57`；
  `libs/state/stores/AuthStore.ets:93-105,118-122,186-201`。
- 证据：普通 preferences 明文存 device_secret、refresh_token、wsToken；logout 异步清除失败只记日志。
- 影响：设备失陷后长期凭据泄露；登出不保证清除。
- 修复要点：鸿蒙凭据迁到系统安全存储（HUKS keystore 或 `ohos.security.huks`，
  与安卓 SecureVaultCredentialStore 的加密分仓对齐——两端凭据管线单源设计）；
  清除失败显式重试或提示，不静默吞。
- 卡建议：**MOB-B**（鸿蒙，独立成卡；修完 HM-B 智能体卡之前必须完成，因被编排智能体
  的 authorize 握手依赖凭据安全）。

### 9.3 MOB-03 鸿蒙设备桥无逐能力开关（P1）

- 状态：静态确认（未修复）。
- 位置：`Mobile/harmony/entry/src/main/ets/.../DeviceBridgeService.ets:23-25,46-67,84-92`。
- 证据：固定宣称并注册 open_url/clipboard/device_env，无逐能力开关；hello 恒报 foreground。
- 影响：能力关闭不生效，服务端状态失真（与后端能力协商形同虚设）。
- 修复要点：按授权逐个注册执行器，hello 报真实状态（对齐安卓端 hello 宣称 CLAIMED 子集的机制）；
  能力词表与后端 `tunnel/protocol.py` DEVICE_CAPABILITIES 单源对齐。
- 卡建议：**MOB-C**（鸿蒙；与 §8.4 截屏上报卡天然合并——截屏执行器注册时一并做逐能力开关）。

### 9.4 DEAD-12 安卓 drainPending() 无生产调用（未接线）

- 状态：静态确认（未修复）。
- 位置：`Mobile/android-native/app/src/main/java/top/neurova/mobile/core/notification/NotificationRing.kt:50-54`。
- 证据：断线期间通知事件无可靠补发路径；现有快照读取不能替代待发送队列语义。
- 影响：通知在断线窗口内丢失或重复。
- 处置二选一（教义第 7 条先比后合）：重连后调用 drainPending 并去重（补生产接线），
  或删除与推送链重复的方法（退役清理）。倾向前者——推送链已有发送队列语义，删则断线窗口丢通知。
- 卡建议：**MOB-D**（安卓，小卡；与 MOB-A 能力闸同文件域可同批）。

### 9.5 P2-21 安卓 logout 不清 pairing/device identity（P2）

- 状态：静态确认（未修复）。
- 位置：`PairingStore.kt:128-169`；`HttpChannel.kt:93-130`；`AppRuntime.kt:45-48`。
- 证据：`PairingStore.clear()` 只清内存字段，不删安全存储中的长期设备身份；生产代码无 clear() 调用；
  HTTP 重放再次 401 才清登录 token，refresh 自身失败直接抛出；`onAuthFailure` 无生产赋值。
- 影响：账号切换或认证失效后，旧设备身份与配对地址可能继续恢复。
- 修复要点：登出、refresh 失败、重放 401 走统一清理入口，按账号/服务器粒度删状态
  （与 P0-07 已修的按 serverId 分仓凭据同批收口，形成「凭据+配对+服务器档案」三维清理）。
- 卡建议：**MOB-E**（安卓，可与 MOB-A 同批）。

### 9.6 P2-25 移动端明文流量与签名配置（P2，部分产品取舍）

- 状态：静态确认，部分为产品取舍（未修复）。
- 位置：`Mobile/android-native/app/src/main/res/xml/network_security_config.xml:15`；安卓 build；鸿蒙 build-profile。
- 事实：全局允许明文；发布签名配置未完整落地。
- 影响：发布安全与供应链风险。
- 修复要点：生产禁明文（`cleartextTrafficPermitted=false`，域名白名单走 Network Security Config）；
  签名配置进入 CI 密钥管理（signing/ 目录现为本地材料，不得进制品链路）。
- 卡建议：**MOB-F**（两平台各半，独立成卡；发布前必清项）。

### 9.7 排期总表

| 卡 | 平台 | 项 | 依赖 | 优先级 |
|----|------|----|------|--------|
| MOB-A | 安卓 | MOB-01 通知能力闸 | V3 能力闸单源 | 高 |
| MOB-B | 鸿蒙 | MOB-02 凭据安全存储 | 无 | 高 |
| MOB-C | 鸿蒙 | MOB-03 逐能力开关 + §8.4 截屏上报 | 无 | 高 |
| MOB-D | 安卓 | DEAD-12 drainPending 接线 | MOB-A 同域 | 中 |
| MOB-E | 安卓 | P2-21 登出清理 | MOB-A 同域 | 中 |
| MOB-F | 双端 | P2-25 明文禁运+签名 | 无（发布前必清） | 发布门 |

排期原则：MOB-A/B/C 先（安全闸与凭据地基），MOB-D/E 随（同文件域顺修），
MOB-F 独立（发布门）。全部 6 项与 §2/§3/§8 的 V/HM 卡不冲突，可并行批次推进；
每卡沿用本仓红后转绿 + live-verify（真机）纪律。
---

## 10. 实施记录（2026-12-01 当日全量落地，本地未推）

十二卡 + 审核整改全部完成（14 笔提交，逐卡红→绿+提交号回写）：

| 卡 | 提交 | 状态 |
|----|------|------|
| V3 ResourceScheduler | `ff0563006` | ✅ 240 tests 基线零新增失败 |
| MOB-A 通知能力闸 | `17a9becf1` | ✅ |
| MOB-D drainPending 接线 | `d879b66ce` | ✅ |
| MOB-E 登出清配对身份 | `3d0738d23` | ✅ |
| MOB-F 明文禁运+签名 | `39ac2e462` | ✅ release 无凭据诚实失败实测 |
| V2 截图兜底 | `e577b6c3c` | ✅ |
| V1 虚拟屏隔离 | `063b7bb59` | ✅ 中途根修 enrichedPayload 强转（§2.2 骨架的 displayId 注入） |
| MOB-B huks 加密仓 | `e5e42f0ca` | ✅ 信封格式 Node 可测（155 passed） |
| MOB-C 逐能力开关+截屏 | `dbdaab0c3` | ✅ |
| HM-A InsightIntent | `c1252daee` | ✅ 三意图注册表+装饰器 |
| **审核整改** P1 词表 | `e506ba05f` | ✅ screen_capture 入 DEVICE_CAPABILITIES（消 UNKNOWN_CAPABILITY 拒 hello）；帧型测试失败为预存（A/B 实证） |
| HM-B AgentExtensionAbility | `b4430de0b` | ✅ 名片/任务协议 Node 可测（151 passed）；agent_config.json+注册（type 值真机档核验） |
| **审核整改** MOB-A 配对门 | `2176b8906` | ✅ pairingActive 双门（240 tests 零新增） |
| **审核整改** MOB-B 登出重试 | `a9086eacf` | ✅ evaluateClearResidue+重清一次+显式上报（155 passed） |

**当日审核发现并整改**：P1 词表不一致（HM 宣称集 vs 后端封闭集）、MOB-A 配对校验欠账、MOB-B 登出重试欠账——三笔整改提交见上表。

**偏离记录**：V1 的 DESTROY_CONTENT_ON_REMOVAL 为 @hide（release() 显式销毁替代）；V2 用 ImageReader 替代计划骨架的 Thread.sleep 轮询（改进）；Android 侧截图并入 screen_observe 兜底（未单列 screen_capture 执行器，词表能力由鸿蒙端宣称）。

**真机档待验清单**（发布门前必清）：虚拟屏建屏/焦点跟随/屏毁（Android 14+）、MediaProjection 截屏授权链、huks 加解密、InsightIntent 装饰器发现、AgentExtensionAbility 宿主连接（含 module.json5 type 值）、鸿蒙 screenshot.capture。

**测试终态**：Android 240 tests / 1 预存失败（sameServerIdOriginChangeDoesNotJoinRefresh，全程零新增）；Harmony Node 直跑 155 passed / 0 failed。
