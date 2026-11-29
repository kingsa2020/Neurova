# 远程工具加固实施方案（代号 reference_ag 对照批）

> 状态：**待拍板，未开工**。背景：2026-11-29 对外部远程桌面参照系（代号
> reference_ag，研究背景不入事实源）完成对照研读后，与本仓远程工具面
> （computer_use 四平面 / remote_exec 漏斗 / device_bridge / relay）逐维比对，
> 提炼出的改进立项。本文只写本仓自己的设计与契约；所有 file:line 均为
> 2026-11-29/30 现场核验读数。
>
> 参照系对照报告未入库；本文自包含，不依赖该报告即可开工。

---

## 0. 结论与范围

本仓远程工具的**治理深度**（车道互斥/护栏复核/帧权威/运行时四档/审计）强于一般
远程桌面实现，且诚实性契约已有相当基础：`RemoteDispatchResult.executed` 三态
（`dispatch.py:48-51`）、ActionResult 五档 effect + retry 三值
（`action_result.py:43,84`）、相位化失败与离线 hold（`dispatch.py:226-283`）。
真正的缺口集中在四处：

1. **机制面**：`executed="unknown"` 的"副作用可能已发生"语义藏在 error 文本里，
   且没有操作级幂等层兜底"unknown 后换参重发"；
2. **观察面**：桌面域没有"等画面变化/稳定再行动"的一等工具（浏览器域有
   `browser_wait`，桌面域模型只能盲截图循环或靠 stall_guard 事后提醒）；
3. **凭据面**：存在明文内存存活点与 WS/summary 泄露通道（§B1 现状）；
4. **入口面**：REST 手动操控绕过 desktop 车道与前台租约（`computer.py:423-434`
   直调 manager）——暂停/接管落地的先置断点；
5. **消费面**：新契约的三端（NeurUI/鸿蒙/安卓）适配面缺失，且移动端两工程
   对 `computer_action` 事件**能力不对齐**——安卓已全链路解析、鸿蒙不在事件
   白名单内静默丢弃（§5.0 现状），属消费断点。

批次划分：**P0 = A1/A2/A3**（诚实性结构化、操作幂等缓存、桌面条件等待；
小切口高价值）；**P1 = B1/C1**（凭据面收口、人工暂停/接管）；**P2 = E1**
（监看降载与流式预研）；**消费面 = F/HM/MA 三端适配**（§5，含 HM0 前置
断点修复）。每卡独立可开工，卡间依赖已标注。

### 租户隔离红线（全部卡一律适用）

本方案所有新增落点**必须按 JWT 租户段实施**（与 neuacp 批租户红线同一条
纪律，1eeda80d3），口径单源 `currentUserTenantId()`（`neurova/auth/user_group_model`），
身份单源 `identity_context`（`neurova_request_user_id` 唯一通道，不新增第二份
装 user_id 的 ContextVar）。既有租户设施直接复用、不另建：

| 既有设施 | 位置 | 本方案消费点 |
| --- | --- | --- |
| 远程端点注册表自然键 `(tenantId, ownerId, kind, name)` | `remote_exec/registry.py:71-166` | A2/A3 的远程执行走既有漏斗准入（租户段内查端点），零新增 |
| SSH 端点查询/登记带租户 | `computer_tools.py:1605/1625` | 同上 |
| 凭据桶按用户分目录（AES-256-GCM） | `web_reach/credentials.py:33-55` | B1-b 部署凭据落桶身份、B1-c 新端点 |
| 会话池 per-user 隔离（claim 只复用同用户空闲会话） | `computer_use/session_pool.py:55-72` | A3/C1 的远程平面继承既有隔离 |
| 桌面动作审计 | `security/desktop_audit`（`computer_tools.py:1138-1157`） | C1 暂停/接管事件落审计带租户与属主 |

红线细则：① 新增任何缓存/状态键一律以 `(tenantId, …)` 打头或内嵌（A2 缓存键、
C1 暂停位键）；② 新增 REST 端点一律挂 `get_current_user` 起步、涉及资源归属的
加属主校验（照 `requireAgentOwner` 口径）；③ 跨租户操作（读他租户缓存、夺他
租户会话租约）fail-closed；④ 每卡红绿判据**必须含至少一条跨租户隔离用例**；
⑤ 移动端随 JWT 租户三段隔离（移动执行端计划同款红线），不新增旁路。

---

## 1. 现状基线（已核验）

| 设施 | 位置 | 语义 |
| --- | --- | --- |
| 统一分派漏斗 | `neurova/remote_exec/dispatch.py:149` | 准入→执行体→信封→离线 hold→事件；`transparentExceptions` 原样重抛（:220-225） |
| 结果信封 | `dispatch.py:44-62` | `executed: True/False/"unknown"`；`phase`/`retryable`/`holdAttempts` |
| SSH 相位化载荷单源 | `computer_tools.py:1571-1593` | `_sshNotExecutedEnvelope` 直连异常与漏斗信封共用同一对外形状 |
| ActionResult 契约 | `computer_use/action_result.py` | 五档 effect、`action_sent`、`retry ∈ {reobserve, retry, never}`、`REFUSAL_RETRY_ADVICE` 逐码登记（守卫 `tests/unit/computer_use/test_action_result_retry_contract.py`） |
| 帧权威 | `computer_use/frame_registry.py` | 单当前帧模型：`issueFrame/invalidateFrame/checkFresh`；`stale_frame` 拒点（`computer_tools.py:1195`） |
| 差分原语 | `computer_use/evidence_frames.py:64-101` | `framesDiffer` 三值：True/False/**None（不可判定，不得当 False）**；降采样+通道差阈值 |
| 卡顿熔断 | `computer_use/stall_guard.py` | "连续 N 次截图无变化且其间有注入动作"→ 换策略提醒（缺省开） |
| 截图链 | `computer_tools.py:334-397` | `manager.screenshot()` → base64 → `_emit_computer_event(..., screenshot_base64=...)`；**LLM 结果面只有元信息**，像素不进上下文 |
| 感知喂图闸 | `agent/loops/perception_gate.py` | 三闸（具名感知缺口+视觉能力+每轮限一图）；截图进上下文的唯一路径 |
| 兄弟等待工具 | `browser_tools.py:410-433` | `browser_wait {ms, selector, state, generation}`（DOM 条件） |
| 前台租约 | `computer_tools.py:119-120,1214-1234` | 进程单槽 `_foregroundLease`，owner=会话键，finally 释放，无 TTL、无剥夺入口 |
| 车道互斥 | `computer_use/lane_mutex.py:115-219` | desktop/browser 两把容量-1 锁；对侧 unknown 先拒（本地标记+journal 兜底 :131-162） |
| REST 手动面 | `api/endpoints/computer.py:423-467` | `/computer/click|type|scroll` **直调 manager，不持车道不领租约** |
| WS 事件 | `computer_tools.py:1320-1441` | `_emit_computer_event` 唯一广播口；payload 恒有 tool/params/success/summary/timestamp，按需可选键（:1369-1429） |
| 前端面板 | `NeurUI/src/components/chat/ComputerUsePanel.vue` | 事件驱动只读监视+手动控制区（:243-265 经 REST）；header 按钮组 :136-147 |
| 凭据桶 | `web_reach/credentials.py:28-167` | 按用户分目录 AES-256-GCM；`ssh::<host>` 键；list 脱敏、RDP status 永不回显 token |
| U1 确认卡链 | `ssh_runner.py:95-145` → `dispatch.py` → `computer_tools.py:1731-1788` → `SshHostConfirmCard.vue` → `settings.py:305-336` | 弹卡→专用 REST 确认→落库→轮询续跑；确认值不进对话历史 |

---

## 2. P0 卡

### A1 · `executed="unknown"` 结构化警示

**现状与缺口**。SSH 相位化失败已闭环：`executed=False`（确认未执行、可重试）与
`executed="unknown"`（已获部分输出后中断、`retryable=False`）由
`_sshNotExecutedPayload`（`computer_tools.py:1560-1593`）单源构造。但"unknown"
的**副作用语义只在 error 文本**（"不可盲目重试"字样），没有结构化字段；模型与
上游若要判断必须解析字符串——与"模型可见文本先结构化"的既有纪律（精确拒绝码、
retry 三值）不一致。

**设计**。

1. `_sshNotExecutedEnvelope` 增加字段：`executed == "unknown"` 时恒携带
   `side_effect_possible: true` 且 `retry: "never"`；`executed=False` 时
   `side_effect_possible: false`。存量载荷新增键，消费方向前兼容。
2. 直连异常路径与漏斗路径共用该构造器（现状即单源），一处改两路生效；
   `dispatch.py` 信封本身**不改**（面向审计/前端的契约保持稳定）。
3. 结果面提示文本同步：unknown 场景的 error 文本改为点名
   "输出可能已部分执行；先观察核验（computer_dom_snapshot / computer_screenshot）
   再决定后续"，禁止出现"重试即可"类引导。

**红→绿判据**（新增 `tests/unit/computer_use/test_remote_side_effect_flag.py`）：

- 红灯：构造 `executed="unknown"` 的载荷，断言 `side_effect_possible` 键缺失即失败；
- 绿灯：实现后断言 `side_effect_possible is True and retry == "never"`；
- 反向：`executed=False` 路径断言 `side_effect_possible is False` 且 `retryable` 不受影响；
- A/B：`tests/unit/computer_use/` 现有 SSH 系（test_ssh_exec/test_ssh_phase_errors/
  test_ssh_host_key）零新增失败。

**live-verify**：真后端起服，对登记 SSH 端点执行一条"连接期必失败"的命令（不可达
端口），核对 WS `computer_action` 事件载荷含 `side_effect_possible: true`、
前端 SSH 卡/面板展示不回归。

**影响面**：`computer_tools.py` 单函数 + 新测试文件；无 schema 变更、无前端必改项。

### A2 · 操作幂等缓存（防"unknown 后换参重发"双发）

**现状与缺口**。"不可盲目重试"目前只有**声明面**（`retryable=False`、
`retry=never`、stall_guard 提醒），没有**机制面**：模型在 unknown 结果后重发同一
操作（哪怕换了措辞的相同参数）不会收到"这单已经受理过"的反馈，非幂等动作
（点击/按键/远程命令）存在双发风险。提示面防线再多，也替代不了机制兜底。

**设计**。新模块 `neurova/computer_use/operation_cache.py`（新装配逻辑落独立模块，
不回填任何既有大文件）：

```python
def checkOperation(
    tenantId: str, sessionKey: str, operationId: str, paramsHash: str
) -> Optional[dict]
def storeOperation(
    tenantId: str, sessionKey: str, operationId: str, paramsHash: str, result: dict
) -> None
```

- **缓存键首段=租户**：`(tenantId, sessionKey, operationId)`——租户 A 的 `op-1`
  绝不命中租户 B 的缓存（缓存结果含屏幕截图元数据/命令输出，跨租户命中即数据
  越权）。`tenantId` 在工具执行入口从 `currentUserTenantId()` 现取，不落参。
- 进程内、`threading.RLock`、LRU 128 条、TTL 300 秒（与帧权威同一条"有界留存"
  纪律）；按会话键分桶（`_somSessionKey` 同源，防跨会话串账）。暂不按租户
  划分缓存配额（单租户占满是理论面，登记不做清单，有运行数据再议）。
- 接入：高危工具（`computer_click/key/type/scroll/drag/paste/shell/ssh_exec`）
  执行入口统一**前置查、后置写**——成功与失败结果都入缓存（unknown 语义也入，
  这是兜底的全部意义）。
- 新可选参数 `operation_id`（模型生成，形如 `op-<随机>`）：
  - 缺省不传 → 存量行为逐字节不变（渐进启用，不强制）；
  - 同 ID + 同参数哈希 → 直接返回缓存结果并挂 `cached: true`（模型据此知道
    "这单受理过"，改走观察核验）；
  - 同 ID + 异参数 → 拒绝 `operation_conflict`（新拒绝码，`retry=never`），
    防止"同 ID 换参数"绕过幂等。
- 词表扩展：`REFUSAL_CODES` 增 `operation_conflict`；
  `REFUSAL_RETRY_ADVICE["operation_conflict"] = "never"`。守卫
  `test_action_result_retry_contract.py::test_every_refusal_code_has_retry_advice`
  会在漏登时自动变红——词表扩张自带咬合。
- 归一化层登记：`_COMPUTER_TOOL_PARAM_KEYS` 各高危工具追加 `"operation_id"`；
  执行前归一化不受影响。
- 模型可见文本纪律：工具描述新增 operation_id 说明属模型可见文本改动，
  **先 case 后修**——先提交"无指引时不传 ID / 有指引时 unknown 场景生成稳定 ID"
  的 eval case（机制走 `benchmark/suite_eval.py`，标注来源与成本口径，评测手动跑），
  再改描述。

**红→绿判据**（新增 `tests/unit/computer_use/test_operation_cache.py`）：

- 红灯：同 ID 同参二次调用断言返回 `cached: true`（实现前报 KeyError/字段缺失）；
- **租户隔离**：租户 T1 存入 `(T1, s, op-1)` 后，以租户 T2 身份查同会话键同 ID
  → 必须未命中（跨租户不串账，fail-closed）；
- 同 ID 异参断言 `refusal_code == "operation_conflict"`；
- TTL 过期后同 ID 再调执行（用注入时钟，不真睡 300s）；
- LRU 淘汰后同 ID 再调执行；
- 不传 `operation_id` 的调用走原路径（存量零变化）；
- 缓存命中不产生二次执行副作用（计数器断言执行体只跑一次）。

**live-verify**：真后端对沙箱会话连发两条同 `operation_id` 的 `computer_click`，
第二条结果 `cached: true` 且面板只出现一次真实点击事件。

**影响面**：新模块 + `computer_tools.py` 八个工具入口各两行接入 + 归一化表 +
词表两处 + schema 描述 + 测试；不触碰 `agent_core.py`（尺寸棘轮）与
`remote_exec/`（信封契约不动）。

**D2（拍板）**：operation_id 是否强制？推荐**可选 + 提示词引导**（强制会让
存量调用与不配合的模型全部失败；幂等的收益依赖配合度，提示面引导 + 机制兜底
已足够），强制档留待运行数据再议。

### A3 · `computer_wait` 桌面像素条件等待

**现状与缺口**。浏览器域有 `browser_wait`（DOM 条件），桌面域模型等"弹窗出现/
页面加载完"只能：盲截图循环（M3 教训：空转到步数耗尽）或依赖 stall_guard
**事后**提醒。差分原语 `framesDiffer`（三值语义）与帧权威 `issueFrame` 都是
现成件，缺的只是一等工具把它们接起来。

**设计**。新模块 `neurova/computer_use/screen_wait.py`：

```python
def waitOnScreen(
    screenshotFn: Callable[[], Optional[bytes]],   # manager.screenshot 注入
    condition: str,                                # "changed" | "stable"（封闭集）
    stableMs: int = 500,        # stable 语义：连续无变化的时长
    timeoutMs: int = 5000,      # 上限 25000
    pollIntervalMs: int = 250,  # 上限 1000
    region: Optional[Tuple[int, int, int, int]] = None,  # 截图像素坐标
    sleepFn: Callable[[float], None] = time.sleep,       # 注入可测
) -> Dict[str, Any]
```

- `changed`：基帧与当前帧差分出现 True → matched（"画面终于变了"）；
- `stable`：连续 `stableMs` 相邻采样差分全 False → matched（"画面稳定了"）；
- 差分 `None`（解码失败/缺帧）**诚实处理**：`changed` 不判 matched；
  `stable` 中断当前稳定段并在结果计数 `unverified_intervals`——不把不可判定
  当稳定（与 `framesDiffer` docstring 的"None 不得当 False"同一条纪律）；
- matched 与超时**都签发新帧**（`frame_registry.issueFrame`）：wait 的终帧就是
  新观测帧，模型可立刻对它下坐标（frame_id 回带）；
- 结果面与 `computer_screenshot` **完全同构**：元信息 +
  `{matched, condition, waited_ms, frame_id, screen}`，像素经
  `_emit_computer_event` 推面板（不进 LLM 结果面、不进 perception_gate 喂图闸）；
  超时返回 `{matched: false, wait_timed_out: true, waited_ms, ...}`——超时**不重放、
  不自动重试**，终帧交模型自行判断；
- 工具注册四处：`builtin_tools.py` schema（`{condition, stable_ms?, timeout_ms?,
  region?, poll_interval_ms?}`）、`COMPUTER_USE_TOOLS`（`computer_tools.py:24`）、
  `_COMPUTER_TOOL_PARAM_KEYS`（:127）、`tool_executor_impl.py` 分派表（:275 形态）；
- 车道/租约纪律：wait 是**观察类**（只截图不动输入），与 `computer_screenshot`
  同纪律——不持前台租约、不持 desktop 车道；
- 与 stall_guard 边界：wait 采样**不喂** `stallObserve`（wait 本身是显式"等变化"
  语义，不构成"动作未生效"证据）；`StallGuard` 记账语义不变；
- 提示词纪律：结果面附"视觉匹配不是动作生效的因果确认；需要控件事实用
  computer_dom_snapshot 复核"——与 rules_sections.py:94 的截图纪律同源。

**红→绿判据**（新增 `tests/unit/computer_use/test_screen_wait.py`）：

- 红灯：`condition="stable"` 喂两张相同帧 + 注入时钟推进 `stableMs`，断言 matched
  字段缺失即失败；绿灯实现后通过；
- `changed`：交替两帧 → 首个 True 即 matched；
- 全 `None` 流 → 不 matched 且 `unverified_intervals` 计数如实；
- 超时：永不满足的帧流 + 注入时钟到 `timeoutMs` → `matched=false` 且签发了帧；
- region 裁剪：给 2×2 色块图断言只比对指定区域（区域外变化不触发 changed）；
- 参数钳制：`timeoutMs>25000`/`pollIntervalMs>1000` 被钳到上限；
- 工具注册完整性：schema/分派表/归一化表三处对账（照
  `test_action_refresh_declaration.py` 的 AST 对账风格）。

**live-verify**：真后端沙箱会话：`computer_click` 打开记事本 → `computer_wait
condition=changed timeout=10000` 断言 matched 并拿到新 frame_id → 对新帧坐标
`computer_click` 成功（帧权威不拒）。

**依赖**：无（A3 可独立于 A1/A2 开工）。

---

## 3. P1 卡

### B1 · 凭据面收口（明文存活点 + 泄露通道）

**现状（已核验的三处风险点）**：

1. **WS 载荷全量透传**：`_emit_computer_event`（`computer_tools.py:1364`）把工具
   `params` 全量放进 `computer_action` 载荷，`:255-257` 把命令前 60 字放进
   summary——SSH 命令行**内联凭据**（如 `sshpass -p ...`）会随事件进面板与日志。
   凭据桶值本身不经 params（`computer_tools.py:905-908` 走
   `resolve_ssh_credentials`），桶内无泄露；泄露通道是"命令行内联"形态。
2. **部署线程明文存活**：移动配对 relay 部署链
   `mobile_pairing.py:1406` `body.model_dump()`（含明文 password/key_text）→
   `remote_deploy.py:194` `dict(params)` 作为线程参数传给 `_executeDeploy`——
   明文 dict 在进程内存存活到部署线程结束；`:46-47` 任务表确无凭据字段、
   `:196-197` 审计只记 host（落盘面干净，风险仅在内存存活期）。
3. **正面资产**：U1 确认卡与 SSH 凭据卡已是完整可复用骨架——"needs_* 标记 WS
   弹卡 + 专用 REST 端点 + 后端有限轮询续跑 + 前端组件本地 ref 不落存储"
   （`computer_tools.py:913-926,1790-1808`、`SshCredentialCard.vue:6-67`、
   `ChatPage.vue:732-745` 只缓存元数据无密码字段）。

**设计**（三个独立小卡，可分别开工）：

- **B1-a 命令行内联凭据脱敏**：`_emit_computer_event` 的 params/summary 输出前过
  一层敏感值打码（键名命中 `password/token/secret/key_text/passphrase` 及命令文本
  命中 `sshpass -p`/`--password` 内联形态时，值域替换为 `***`，键保留）。打码只在
  **WS/日志出口**做，不触碰执行路径（模型给的原文参数照常执行——脱敏不是拦截，
  是面板/日志面的卫生）。
- **B1-b 部署凭据只传引用**：`mobile_pairing.py:1406` 改为收到请求即
  `set_ssh_host` 落库（`web_reach/credentials.py:77-92` 现成），`RD.startRemoteDeploy`
  只收 host 引用；`remote_deploy.py` 执行体从凭据桶读（`resolve_ssh_credentials`
  同源）。消灭线程参数明文 dict。**租户/身份段**：落库与读取用同一凭据引用名
  （`ssh-bucket:<uid>:<host>` 形态，uid=发起部署的 user_id——凭据桶按用户分目录
  即租户内隔离）；部署执行在后台线程、无请求上下文，一律凭引用名显式取桶，
  **不得从环境猜身份**（身份单源纪律）；引用名与审计事件（`remote_deploy.py:196`
  现只记 host）补记 tenantId/uid，不记凭据。
- **B1-c 通用敏感值卡**：以 `SshCredentialCard.vue` 为模板抽通用组件
  （GlassCard + `a-input-password` + 提交后组件即毁），后续各类凭据卡（数据库
  连接、API key 类工具）复用同一模式：值永远只走"面板输入 → 专用 REST →
  加密落桶"，不进 chat message、不进 tool params。

**红→绿判据**：B1-a 用假事件载荷断言敏感键值打码、非敏感键原样；B1-b 断言
`startRemoteDeploy` 收到的参数不含凭据字段 + 落库后执行体从桶读通 +
**跨租户断言**（T1 用户部署落桶后，T2 用户按同 host 查凭据 → 未命中，
凭据桶用户目录天然隔离）；B1-c 前端 vitest（组件卸载后值不可达 +
不写 chatStore）。

**live-verify**：真后端跑一次 relay 部署（本机测试服务器），全程 grep 后端日志
确认无明文密码行；面板渲染正常。

### C1 · 人工暂停/接管（会话内控制权切换）

**先置断点（C1-0，独立修复卡）**：REST 手动面 `/computer/click|type|scroll`
（`computer.py:423-467`）**不持 desktop 车道、不领前台租约**——面板手动操控与
agent 注入互不互斥，这是今天就存在的并发洞；且三端点现状鉴权只到
`get_current_user` 路由门（`computer.py:50`），未到资源归属。收口：三个端点补
`get_lane_mutex().hold(DESKTOP_LANE, ...)` + 前台租约（租约语义与工具面同源：
手动操控也是"前台输入"）；**租户段**：作用于远程隔离平面会话的手动操作必须
校验会话属主=当前用户（池 claim 记录 per-user 已隔离，端点侧补一致校验），
本地物理桌面维持登录门（宿主资产，无租户归属）。红→绿：并发断言（agent 持
租约时 REST click 得 `controller_busy`）+ 跨租户断言（他租户会话的手动操作
被拒）。这卡**不依赖拍板、建议先行**。

**暂停（C1-1）**：按 `(tenantId, sessionKey)` 分段的"desktop 暂停位"（独立模块
`computer_use/desktop_pause.py`：RLock + 按键存标志 + owner/tenantId）。落点选
`lane_mutex.hold()`（`lane_mutex.py:200-219`）入口查位——所有 agent 桌面动作
经 `_holdDesktopLane`（`actions.py:33-37`）持车道，一处查位全链生效，无需改每个
工具。语义：暂停位生效时 agent 变更动作结构化拒绝
（新拒绝码 `desktop_paused`，`retry=never`，提示"用户已暂停，等待恢复"）；
**观察类（screenshot/dom_snapshot/wait）照常**——"暂停只停 Agent 控制、监看
继续"是本卡的产品语义核心。**租户边界**：暂停/恢复只作用于本租户会话——
租户 A 的暂停绝不波及租户 B 的会话（admin 亦不例外，跨租户操作走既有
admin 审计通道另案，不在本卡开旁路）。

**接管（C1-2）**：前台租约加"人工持有"态。**租户/物理边界先钉清**：本地
物理桌面（full 档）的鼠标键盘是宿主级单例，跨租户互斥是**物理事实而非缺陷**
（现有进程单槽 `_foregroundLease` 语义保留，注释钉死）；远程隔离平面
（sandbox/rdp）会话 per-user 隔离，租约键显式化为 `(tenantId, sessionKey)`：

- 暂停位生效 → 前端面板"接管"按钮可用 → REST 端点置租约 owner=user 键 +
  暂停位保持（双保险：agent 路径被暂停位拒，即使有旁路也被租约
  `controller_busy` 拒）；
- 面板手动操控（C1-0 收口后走同一租约）以 user owner 重入放行——即人实际
  操控鼠标键盘；
- "交还 Agent"= REST 释放 + 暂停位清除；
- 剥夺入口：**属主或同租户 admin** 可强制释放他人持有的租约（现状
  `_releaseForegroundLease` `computer_tools.py:1228-1234` 仅本人可清——新增
  强制分支，校验"剥夺人与被剥夺会话同租户"（对齐 neuacp 批 A5 验裁决人
  租户的教训），跨租户 fail-closed）。

**事件与三端**：`_emit_computer_event` 增 `paused`/`controller` 可选键
（`computer_tools.py:1393` 后，WS 消费方零新订阅）；三端适配落 §5——
NeurUI= F3（header 按钮 + 状态机）、鸿蒙= HM2（设置页/对话页入口）、
安卓= MA2（"设备"分区入口），暂停/接管三端**同批实施**（键一次定义、
三端消费，防漂移）。控制入口 REST 对齐 `computer.ts` `BASE='/computer'`
形态（pause/takeover/release），移动端经 relay 代理调同源路径。

**审批门**：接管/恢复是否走审批流？推荐**不走**（暂停/接管是用户对自己的
会话行使控制权，属主校验即可；审批流反而抬高门槛）。若产品要求审计，
落 desktop_audit 一条 HIGH 事件即够。**D4（拍板）**：approve 端点
（`governance.py:264-303` 现为 admin-only）是否顺带放宽为属主——与本卡无关，
但同域同类问题，可一并拍板。

**红→绿判据**：暂停位生效时 agent click 拒（`desktop_paused`）且 screenshot 照常；
接管态下 agent 前台动作 `controller_busy`、REST 手动点击放行；交还后 agent 恢复；
**租户隔离**：租户 T1 暂停/接管其会话期间，租户 T2 会话的 agent 动作与手动操作
全部不受影响；T2 用户调用剥夺入口对 T1 会话 → fail-closed 拒绝。
前端 vitest：按钮状态机（idle→paused→takenover→idle）。

**live-verify**：真后端真桌面：agent 执行点击序列中点"暂停"，画面监看继续、
agent 动作拒；接管后手动移动鼠标真实生效；交还后 agent 续跑。

**规模提示**：本卡涉及后端两模块 + REST 三端点改造 + 前端面板与 API 层，
工程量显著大于 P0 三卡，**D3（拍板）**：是否本迭代纳入。

---

## 4. P2 卡

### E1 · 监看降载与流式预研

**现状**：截图全屏 PNG 无压缩参数（`computer_use/__init__.py:420-427`
`ImageGrab.grab(all_screens=True)` → `img.save(buf, format="PNG")`）→ base64
（体积 ×1.33）→ JSON 文本 WS 帧（`session_sync.py:95`）→ 前端 data URL 整体替换
（`useComputerPanel.ts:404-476`，无节流）。仓内二进制帧唯一先例是 ASR 流
（`audio.py:751-763` 原始 `receive()` bytes + 单帧 1MiB + 累计 15 分钟双守卫）；
relay 数据面 WS 是逐帧泵（`relay/app.py:510-525`）、HTTP 面是体缓冲（:439-461，
≤4MB）。

**分期**：

- **E1-0 服务端降载（低成本，建议随 P1 批先做）**：`screenshot()` 增 JPEG
  quality/降采样可选参数（缺省行为不变），补拍路径传降档参数——面板是"看变化"
  不是"看细节"，质量换带宽划算；
- **E1-1 前端节流**：`handleComputerAction`（`useComputerPanel.ts:399`）入口
  丢帧/合帧（busy 期间只保留最新一张），不改订阅层；
- **E1-2 二进制帧通道（预研，不实施）**：复制 `audio.py` 的原始帧形态做屏幕
  WS——**鉴权沿用既有 WS 会话归属校验（租户段），实施时先核验
  `session_sync.py` 的 WS 归属判定覆盖租户校验，缺口先补再开通道**（对齐
  neuacp 批 A9c"WS 订阅腿验归属"同一纪律）；
  **E1-3 relay 帧协议扩展（预研）**：`_absorbChunk`（`relay/app.py:527-549`
  现只认 text/base64）加二进制分支。这两步涉及编解码选型（现成 WebRTC 方案 vs
  自研管线），**D5（拍板）**：是否立项。红线：不自研全套编解码栈——与
  Agent 编排主线错位，真要流式先评估成熟方案。

---

## 5. 前端与移动端适配（F / HM / MA 卡）

> 后端各卡的新字段与新状态，只有接上消费面才形成"写入 → 读取 → 反馈"闭环
> （§2 协作红线）。本节按平台分三块：NeurUI（F 卡）、鸿蒙（HM 卡）、安卓
> （MA 卡）；每项标注所属后端卡。移动端事件链现状与改动面为 2026-11-30
> 现场勘察读数（file:line 均已核验）。

### 5.0 移动端事件链现状（两工程不对齐，HM0 是前置断点）

移动端两工程都不直连 `/api/v1/sync/ws/{session_id}`，走配对/中继后的移动 WS
通道（`/api/v1/mobile/ws`，relay 形态 `/t/<routeId>/…`）。`computer_action`
到达移动端须经后端移动 WS 转发；**安卓已全链路到位、鸿蒙缺白名单**：

| 环节 | 安卓（Mobile/android-native） | 鸿蒙（Mobile/harmony） |
| --- | --- | --- |
| WS 通道 | `core/net/MobileWsChannel.kt:263`（okhttp，Bearer ticket :663-667，relay 判定 :672-680） | `libs/adapters/WebSocketAdapter.ets:187`（relay 判定 :193） |
| 分发 | `dispatchFrame` when `:478`，**computer_action 分支已有**（:549-577，载荷三形容错 → `Event.ComputerAction` + 可选 `HostConfirmationRequired`/`ApprovalRequired`） | `typeToEvent` switch `:561-617`，**无 computer_action 分支**——default :616-617 debug 日志后静默丢弃 |
| 事件枚举 | sealed interface `:74-119`（ComputerAction :100、HostConfirmationRequired :109、ApprovalRequired :112） | 类型联合 `libs/types/index.ets:222` 起（无桌面动作事件型） |
| 控制器消费 | `ChatSessionController.kt:253-305`——ComputerAction :286 是**空扩展位**（注释"载荷已由通道解析成卡事件，这里只留扩展位"） | 无 |
| 卡片 UI | `ToolActionCards.kt:39`（主机确认卡）/:79（审批卡），内联于 `ChatScreen.kt:182-202`；审批裁决 `ToolActionRepository.kt:37-50`（POST approve\|reject） | 工具卡 :2845-2887、主机确认卡 :2955 起（parseHostConfirmationCard :958-983）、审批卡 approvalHandler :1033-1054 |
| base64 图渲染 | `AigcScreen.kt:385-420`（Base64 → BitmapFactory → Image，无 Coil 依赖） | `ChatPage.ets:2406-2410`（`Image('data:'+mime+';base64,'+content)` 原生 data URL） |
| 测试先例 | `core/protocol/ToolActionEventsTest.kt`（同域）、`core/net/MobileWsChannelContractTest.kt`（MockWebServer WS 契约） | `ohosTest/ets/test/AgentComputerPage.test.ets`（action 图标映射含 click/type/scroll/screenshot——桌面域先例，ViewHelper 静态方法模式） |

**结论**：安卓适配=「把已解析的事件接上展示 UI + 控制入口」；鸿蒙适配起点是
**HM0 白名单补缺**（不补，鸿蒙用户对桌面操作永远只看到文本气泡、看不到主机
确认卡与截图）。

### 5.1 NeurUI 适配（F 卡，PC 前端）

| 卡 | 所属 | 内容 | 落点 |
| --- | --- | --- | --- |
| F1 | A1+A2 | 动作日志徽标批：`extractActionResult`（`useComputerPanel.ts:287-305`）增 `side_effect_possible` 提取；entry 增 `cached` 字段（`payload.cached === true`）；条目渲染"可能已执行"/"已受理（缓存）"徽标；`actionResultText`（:380-387）拼接同步 | `useComputerPanel.ts` + `ComputerUsePanel.vue` 日志行 |
| F2 | A3 | `computer_wait` **零必改**——事件字段与 screenshot 完全同构，终帧走既有 screenshot 渲染、摘要走 `describeComputerAction`；可选增强：`matched`/`wait_timed_out` 徽标 | 无必改；可选 `ComputerUsePanel.vue` |
| F3 | C1 | 暂停/接管：header 按钮组（`ComputerUsePanel.vue:141-146` 现有刷新/最小化/关闭三键）增"暂停/接管/交还"；`state.paused`/`state.controller` 状态机（busy/idle 衍生模式已有 :389-397）；消费 `paused`/`controller` WS 可选键；REST 调 `api/modules/computer.ts`（`BASE='/computer'` 形态追加 pause/takeover/release） | `ComputerUsePanel.vue` + `useComputerPanel.ts` + `computer.ts` |
| F4 | B1-c | 通用敏感值卡 `SensitiveValueCard`：从 `SshCredentialCard.vue:6-67` 抽组件（GlassCard + `a-input-password` + 提交后即毁、不落 chatStore）；SSH 双卡改引用为第一消费方（回归验证） | 新组件 + `SshCredentialCard.vue`/`SshHostConfirmCard.vue` 收口 |
| F5 | E1-1 | 面板节流：`handleComputerAction`（`useComputerPanel.ts:399`）入口丢帧/合帧——busy 期间只保留最新一张截图；不改订阅层 | `useComputerPanel.ts` 单函数 |

**前端门**（每卡提交前全过）：`npm run test`（vitest，现有
`useComputerPanel.test.ts`/`SshCredentialCard.test.ts`/`SshHostConfirmCard.test.ts`
扩展）、`npx vue-tsc --noEmit`；i18n 新键落 `computerPanel.*` 段 ×11 locale
（`ar-SA…zh-CN.ts`，`locale-consistency.test.ts` 守卫咬合）；颜色一律走
`variables.css` 令牌（`themes.test.ts` 禁硬编码色值）。

### 5.2 鸿蒙适配（HM 卡，Mobile/harmony）

| 卡 | 所属 | 内容 | 落点 |
| --- | --- | --- | --- |
| **HM0** | 前置断点 | **事件白名单补缺**：`typeToEvent`（`WebSocketAdapter.ets:561`）加 `computer_action` case + `types/index.ets:222` 类型联合增桌面动作事件型 + 载荷解析（对齐安卓 `ToolActionEvents.kt:47` 的三形容错口径，解析函数收敛进可测模块） | `WebSocketAdapter.ets` + `types/index.ets` + 新解析模块 |
| HM1 | A1/A2/A3 消费 | 桌面动作卡：仿工具卡形态（`ChatPage.ets:2845-2887` ToolCallView）——摘要 + success/错误 + 徽标（可能已执行/缓存/等待结果）+ 截图缩略（`Image` data URL 写法复用 :2406-2410）；`ChatPage` bus.on 订阅对（:344-355/:829-1100 现有模式） | `ChatPage.ets` + `ActionCardModels.ets:33-130` 加卡模型 |
| HM2 | C1 | 暂停/接管入口：设置页仿 device_bridge 分组（`SettingPage.ets:256-268`）加 `desktop_ops` 分组（面板开关 toggle + 暂停/接管 action 项）；或对话页内联（随 HM1 卡片走）——实施时二选一，避免两处入口漂移 | `SettingPage.ets` 或 `ChatPage.ets` |
| HM3 | B1-a 消费 | 主机确认/凭据卡对齐：鸿蒙主机确认卡已有（:958-983/:2955）；凭据卡（needs_credential）安卓有事件分支 :589-598 透传、鸿蒙 `chat:tool_result` 已消费 :572——补 needs_credential 成卡（对齐 SshCredentialCard 交互：值只进专用 REST，不进消息流） | `ChatPage.ets` + `ActionCardModels.ets` |

**测试**：ohosTest hypium，逻辑收敛进 ViewHelper/解析函数再测静态方法
（`AgentComputerPage.test.ets` 先例）——新增 `ComputerActionParsing.test.ets`
（HM0 解析三形容错）、`DesktopActionCard.test.ets`（HM1 徽标映射）。

### 5.3 安卓适配（MA 卡，Mobile/android-native）

| 卡 | 所属 | 内容 | 落点 |
| --- | --- | --- | --- |
| MA0 | 无（通道已通） | **无需补事件链**——`MobileWsChannel.kt:549-577` 已解析，本卡只做确认性契约测试（新帧字段 paused/controller 透传断言） | `MobileWsChannelContractTest.kt` 追加 |
| MA1 | A1/A2/A3 消费 | 接上空扩展位：`ChatSessionController.kt:286-288` 消费 `Event.ComputerAction` → 状态（最近动作摘要/截图字节）；UI 加桌面动作卡（主机确认/审批卡内联模式 `ChatScreen.kt:182-202` 同款）+ 截图渲染（`Base64.getDecoder()` + `BitmapFactory.decodeByteArray` 复用 `AigcScreen.kt:399-404` 管线）；可选并入 TurnProgressStrip（`ChatScreen.kt:302-343` label when 加一条） | `ChatSessionController.kt` + `ChatScreen.kt` + `ToolActionCards.kt` |
| MA2 | C1 | 暂停/接管入口：`ProfileTabScreen.kt` "设备"分区（:134-145，device_bridge InfoRow 先例 :141-145）后加"桌面操作"行 → 二级操作（暂停/接管/交还，调 REST `/computer/*` 经 relay 代理同源路径） | `ProfileTabScreen.kt` |

**测试**：JVM JUnit（`src/test/kotlin`，无 instrumented 目录）——
`ToolActionEventsTest.kt` 同域扩展（side_effect_possible/cached/paused 字段解析）、
`MobileWsChannelContractTest.kt` MockWebServer 追加新帧型契约。

### 5.4 三端共同纪律

1. **租户隔离随 JWT 自动**：三端 REST 调用一律带既有鉴权（NeurUI api client、
   移动端 relay 代理同源路径），租户段在服务端 `currentUserTenantId()` 现取，
   三端**不自行传 tenant_id 参数**（客户端传租户=可伪造面，禁止）；移动端按
   移动执行端计划的租户三段隔离红线执行，不新增旁路。
2. **帧协议单源**：`paused`/`controller`（C1）与 `side_effect_possible`/`cached`
   （A1/A2）都是 `_emit_computer_event` 载荷新可选键，后端移动 WS 转发面透传即达；
   实施时须验证转发点无字段白名单截断（若有，白名单加键并同步 `tunnel/protocol.py`
   帧族登记——帧族单源纪律，不建第二份转发定义）。
2. **凭据四可见面零明文**（移动执行端计划同款红线）：移动端任何卡不得让凭据值
   进消息流/日志/状态存储——HM3/MA 的凭据交互一律"面板输入 → 专用 REST"。
3. **i18n**：鸿蒙新键落 `base/element/string.json` + zh_CN/en_US（其余 locale 按
   同步策略补齐）；安卓落 `values/strings.xml` + `values-zh/strings.xml`。两端
   现状大量中文硬编码字面量——**新增条目跟资源文件走，不延续硬编码**（不追存量）。
4. **不建第二事件通道**：移动端桌面动作一律消费既有移动 WS 转发帧；不为桌面
   操作新开 WS 订阅或轮询 REST（截图走既有转发，面板手动刷新才调 REST）。
5. **纯消费端定位**：移动端适配只做"监看 + 控制 + 裁决"，不把移动端变成
   桌面操作的发起执行端（`computer_*` 工具执行面仍在 PC/后端）——与移动执行端
   计划（device_* 是"手机被控"）方向相反，勿混。

## 6. 待拍板项

| 编号 | 问题 | 选项与影响面 | 推荐 |
| --- | --- | --- | --- |
| D1 | P0 批范围 | A1+A2+A3 全做 / 只做 A3 / 只做 A1+A2。全做≈后端 3 新模块+2 既有文件接入，测试 3 份；A3 用户体验增益最直接，A1 最小 | 全做（A1 半天内，A2/A3 各一天量级） |
| D2 | operation_id 强制度 | 可选+提示词引导（存量零破坏）/ 高危工具强制（模型不配合即全拒，存量破坏） | 可选+引导 |
| D3 | C1 是否本迭代纳入 | 纳入（后端+三端 + C1-0 先置修复）/ 只做 C1-0（收口既有并发洞）/ 全部延后 | **至少做 C1-0**（既有断点，不依赖拍板）；C1-1/C1-2 产品拍板 |
| D4 | approve 端点 admin→属主放宽 | 放宽（属主可批自己的 desktop_review 单）/ 维持 admin-only | 随 C1 拍板；不动 C1 则维持现状 |
| D5 | E1-2/E1-3 流式立项 | 立项预研 / 只做 E1-0+E1-1 降载 / 不做 | 先做 E1-0+E1-1（两天量级），E1-2/E1-3 等产品定位明确 |
| D6 | HM0 白名单补缺时机 | 随批一先行 / 随移动消费面批做 / 延后。不补则鸿蒙对桌面操作只有文本气泡（主机确认卡、截图全部收不到）——两端能力不对齐的既有断点 | **随批一先行**（半天量级，与后端 P0 卡零耦合，`AgentComputerPage.test.ets` 先例照抄） |
| D7 | 移动消费面（HM1/MA1/HM3）是否本迭代 | 本迭代做（安卓接入近零成本——通道/枚举/控制器全在，只补 UI；鸿蒙依赖 HM0）/ 延后只留 HM0 | 本迭代做 MA1（安卓），HM1 随 HM0 后视进度；HM3（凭据卡对齐）随 B1-c 同批 |

## 7. 不做清单（防重复建设与漂移）

1. **不合并** ActionResult 与 RemoteDispatchResult 两套契约——前者面向模型结果面、
   后者面向审计/前端信封，服务两个读面；A1 只在工具层投影，信封不动。
2. **不自研流式编解码栈**；九端矩阵、虚拟显示器、无人值守服务等参照系能力
   与本仓主线错位，不立项。
3. **不新造审批流**——C1 复用 desktop_audit 审计面，不走 ApprovalManager。
4. **`computer_wait` 不进 perception_gate 喂图闸**——喂图闸是"快照失败的兜底"，
   wait 的终帧走面板事件即可；模型要看图走既有 screenshot 链。
5. **operation_cache 不做跨进程持久化**——重启即重置幂等上下文，无害（重启后
   也不存在"unknown 悬案"的内存态）。
6. **打码不碰执行路径**——B1-a 只在 WS/日志出口脱敏，模型原文参数照常执行。
7. **移动端不建第二事件通道**——桌面动作只消费既有移动 WS 转发帧，不开新订阅
   或轮询；`paused`/`controller`/`side_effect_possible`/`cached` 都是载荷可选键，
   转发面透传即达，不在帧族之外定义第二份转发。
8. **移动端不追硬编码存量**——i18n 新键跟资源文件走（§5.4），已有的中文硬编码
   字面量不在本批清理（另批统一收口，避免本批范围膨胀）。
9. **不建租户外共享状态**——A2 缓存与 C1 暂停位/远程平面租约键一律内嵌租户段；
   不做"全局共享缓存+租户字段过滤"的形态（过滤写漏一处即越权，键段隔离天然
   fail-closed）。
10. **客户端不传租户参数**——租户段一律服务端 `currentUserTenantId()` 现取；
    三端 UI/移动端不新增任何 tenant_id 传参（可伪造面）。

## 8. 实施顺序与批次建议

```
批一（P0，三卡可并行）：A1 → A2 → A3          每卡独立红→绿+live-verify+--only 提交
     并行零耦合卡：F1（徽标，随 A1/A2 同批收口）、HM0（白名单补缺，D6 推荐先行）
批二（P1 小卡）：C1-0（先置修复）→ B1-b → B1-a → E1-0 → F5（面板节流）
批三（P1 大卡，D3 拍板后）：C1-1 → C1-2 → F3 + HM2 + MA2（暂停接管三端同批——
     paused/controller 键一次定义、三端消费，防漂移）→ B1-c + F4（敏感值卡同批）
批四（移动消费面，D6/D7 拍板后）：HM1 → MA1 → HM3（凭据卡随 B1-c）
批五（P2，D5 拍板后）：E1-2/E1-3 预研报告另立
```

共享文件 A/B 纪律：后端 `computer_tools.py`（A1/A2/A3/C1 都碰）与前端
`useComputerPanel.ts`（F1/F3/F5 都碰）是多卡共用文件——批内逐卡
`git commit --only` 点名提交，A/B 失败集合逐行比对零新增；若并行会话持有
在途改动，改用 hunk 级过滤 patch 暂存（勿 --only 卷入）。

**租户隔离门**：每卡提交说明的红→绿输出必须含跨租户用例实测原文（§0 红线
细则④）；live-verify 在多租户形态下至少跑两个租户（手工签 JWT 各带不同
tenant_id 的 sub），证明互不串账。

提交纪律：每卡 Conventional Commits 单提交，正文含红灯/绿灯/live-verify 原文与
净 LOC 去向；模型可见文本改动（工具描述、STALL_HINT 类提示）附先 case 后修的
eval case 记录。

## 9. 执行记录（2026-11-30）

**已实施（批一 + 批二，10 卡 10 提交，本地 main）**：

| 卡 | 提交 | 内容 |
| --- | --- | --- |
| A1 | `837fffa51` | `_sshNotExecutedEnvelope` 增 `side_effect_possible`/`retry=never` 结构化字段；live-verify 12/12（真 socket 拒连两路） |
| A2 | `18c99b4ac` | `operation_cache.py` 幂等缓存（键首段=租户、LRU128/TTL300s、operation_conflict 词表）；live-verify 7/7 |
| A3 | `0d1edc61a` | `screen_wait.py` + `computer_wait` 工具（changed/stable、None 诚实计数、终帧签发）；live-verify 9/9（真桌面 stable 1.7s/changed 1.4s） |
| F1 | `e6ad915d4` | 面板徽标（sideEffectPossible/cached 提取+渲染）；vitest 2979 全绿 |
| HM0 | `c56215b6c` | 鸿蒙 `computer_action` 白名单补缺+解析模块+U1 卡消费；Node harness 14/14；双编译错误归零 |
| C1-0 | `e951c13ef` | REST 手动面 gate（租约+desktop 车道）；租约单源化 `foreground_lease.py`；4/4 |
| B1-b | `334a52969` | 部署凭据只经桶（线程参数净化、undeploy 落桶、审计 metadata 租户）；12/12 |
| B1-a | `3143b7780` | WS/summary 出口打码 `emit_masking.py`（键名+内联形态，出口拷贝）；真链实证 |
| E1-0 | `eeb7a7f68` | screenshot 降载参数（jpeg_quality/max_edge，缺省零变化）+补拍降档；真桌面压缩比 2.3x |
| F5 | `4bf8e428a` | 面板截图内存预算（最近 3 张，data URL GC）；vitest 2979 全绿 |

**偏离说明**：
1. `computer_wait` 的模型行为 eval case（先 case 后修）移交基准评测批手动跑
   （本笔为新增工具注册，判据由注册完整性测试+纯函数测试钉住）——§2 A3 同款。
2. 审计租户段走 `AuditLogEntry.metadata`（零 schema 扩展），不新增 tenant_id 列。
3. HM0 真机验收移交（本机 hdc 无在线设备）；活体证据=Node 直跑真模块断言链
   + ArkTS 编译器双构建（主源/ohosTest 错误归零）。
4. E1-0 实测压缩比 2.3x（低于预估的一个量级——PNG 截图本身复杂度中等）；
   预览通道降载收益成立，进一步压缩待 E1-2/E1-3 流式预研。
5. 实施期新坑两则（已钉进对应测试注释）：A2 集成 fixture 裸改
   `os.environ` 会泄漏进程级 guardrail 开关（lane 互斥直通穿透后续测试），
   必须用 `patch.dict` 作用域化；B1-a 的 session_id 必须在 `asyncio.run` 之前
   的调用线程设置（fixture 级 ContextVar 会被构造链 context 快照恢复丢掉）。

**待实施**：批三（C1-1/C1-2/F3/HM2/MA2/B1-c/F4，D3 拍板后）、批四
（HM1/MA1/HM3，D7）、批五（E1-2/E1-3 预研，D5）。C1-0 先置断点已随批二清偿。

## 10. 执行记录（批三，2026-11-30，D3/D4/D7/D5 拍板后）

**已实施（8 卡 8 提交）**：

| 卡 | 提交 | 内容 |
| --- | --- | --- |
| C1-1 | （暂停位批） | `desktop_pause.py` 暂停位单源（键=(tenantId,sessionId)）+ actions 咽喉查位（观察类/REST 手动面照常）；词表 desktop_paused；跨租户不可见 |
| C1-2+D4 | （控制权端面批） | 四端点 desktop/pause\|resume\|takeover\|release（属主/admin，list_sessions sidecar 反查）；takeover 双闸（暂停位+租约 manual 持有）；release 强制剥夺（foreground_lease.forceRelease）；状态广播 computer_action 帧 paused/controller **恒带布尔**；D4 审批端点放宽属主 |
| F3 | （面板批） | 面板 header 状态机按钮组（⏸▶✋↩）+ sessionId props 链（ChatPage→RightDock→ComputerTab→Panel）+ i18n 四键 ×11；desktop_control 帧不进日志 |
| F4 | （棘轮批） | SSH 凭据卡卫生棘轮（零 localStorage/零 @/stores）；**B1-c 裁决缩水**：通用敏感值卡不抽（无真实第二消费方，抽即零消费死码），HM3 落地后议 |
| MA2 | （仓库层批） | DesktopControlRepository 四动作封装（MockWebServer 契约 3 用例绿）；UI 按钮移交批四与 MA1 同域成型（偏离登记） |

**待实施**：HM2（鸿蒙入口）、MA2 UI 按钮 + 批四（HM1/MA1/HM3，D7 已拍板全做）。
D5 不立项（E1-2/E1-3 关闭）；E1-1 已随 F5 覆盖（截图预算+降载）。

## 11. 执行记录（批四，2026-11-30，D7 拍板全做）

| 卡 | 提交 | 内容 |
| --- | --- | --- |
| MA1+MA2-UI | `2468665a5` | 安卓：ToolActionEvents 增 DesktopActionView/parse；ChatSessionController 空位消费→三状态+desktopControlAction；AppRuntime 装配；ChatScreen DesktopControlBar（⏸▶按钮+动作摘要行）；gradle 编译 0 错，205 用例 1 失败经 A/B 回退实证预存（HttpChannelServerCredentialTest，与本笔零交集） |
| HM1+HM2+HM3 | （鸿蒙批） | DesktopApi 模块（四端点+凭据提交）入 ApiFacade；ChatPage 全量解析进状态（动作摘要行/控制条/凭据卡弹层）；解析扩展 paused/controller 三值；Node harness 18/18；ArkTS 双构建本笔文件零错（AuthStore 预存如实保留） |

**批次完结**：批一至批四全部落地（21 卡 21 提交）；D1–D7 全部拍板并清偿；
D5 关闭（E1-2/E1-3 不立项，E1-1 由 F5 覆盖）。真机/真渲染验收移交项：
HM0/HM1 渲染与 MA1 渲染（本机无设备，口径同 HM0）。

