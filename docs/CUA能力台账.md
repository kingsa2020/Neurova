
> R2-3：按"后端 × 投递路径 × 验证 oracle"登记能力边界。
> 三平台运行依赖（2026-12-02）：Windows=`uiautomation`；macOS=`pip install
> pyobjc-framework-ApplicationServices pyobjc-framework-Cocoa
> pyobjc-framework-Quartz` + 辅助功能授权；Linux=`sudo apt install
> python3-pyatspi` + DBus/AT-SPI 会话总线。依赖不可用时三态探测如实报
> not-configured/configured-unreachable，不谎称可用。
> OCR 文本族（P0-1）走 `rapidocr-onnxruntime`（requirements.txt 已声明；
> 也支持 PaddleOCR/Tesseract，缺 bbox 能力时如实报 ocr_blocks_unavailable）。
> 语义等待/历史读面/录制（2026-12-02）：`computer_wait_element` 轮询三平台
> 同一快照面；`computer_history`/`computer_failure_memory` 只读既有审计
> SQLite（不新建记忆库）；`computer_record_workflow` 把显式录制成功动作写成
> neurflow 草稿（回放走既有 `workflow_execute`，不新建回放引擎；缓冲进程内、
> 重启失效——跨重启的设备历史读审计台账）。
> 原则：**delivered 必须有 fixture 拥有的状态变化证据；
> refused 必须是精确拒绝码；gap 只表示"未证明"，不代表不可能。**
> 机械契约：`action_result.REFUSAL_CODES` / `ROUTES` 的每一项都必须以反引号登记在本文件（test_capability_ledger.py 强制）。

## 投递路径（route 词表）

| route | 语义 | 投递模式 | 后端 |
|---|---|---|---|
| `accessibility` | AX/语义动作（macOS AXUIElement；已实现，真机 live-verify 待 macOS fixture） | background | backends_macos（ax_native，pyobjc） |
| `uia` | Windows UIA 语义动作（Invoke/Toggle/Expand/Legacy/Value） | background | desktop_uia |
| `app_post` | PostMessage 消息直投目标窗口（不抢焦点） | background | desktop_uia |
| `global_input` | 全局指针/键盘（**移动真实光标、抢前台**） | foreground | pyautogui 路径 |
| `playwright_role` | Playwright get_by_role 定位交互 | background | browser: playwright |
| `camofox_ref` | camofox [eN] ref 定位交互 | background | browser: camofox |
| `dom` | DOM 层导航/求值 | background | browser: 全部 |
| `remote` | 远程会话平面（RS 批次预留） | background | RS-2+ |
| `device` | 设备桥（用户手机执行端，经移动 WS 派发） | background | neurova/device_bridge |
| `win32` | Win32 窗口/进程管理（launch/activate/resize；不发输入） | not_applicable | computer_use/window_ops |
| `atspi` | Linux AT-SPI2 doAction（UIA 的 Linux 等价物，不动光标；已实现，真机 live-verify 待 Linux fixture） | background | backends_linux（atspi_native，pyatspi） |
| `xdotool` | X11 定窗合成事件投递（Wayland 下不可用） | foreground | 桌面（Linux 预留，无实现） |
| `shell` | CLI 命令通道（不经任何输入设备，天然无抢占） | not_applicable | computer_shell / computer_ssh_exec |
| `playwright_ref` | Playwright 快照 [eN] ref 定位交互（click_ref/fill_ref） | background | browser: playwright |

## 拒绝码（refusal_code 词表）

| 拒绝码 | 语义 | 触发场景 |
|---|---|---|
| `stale_generation` | 快照事实过期 | browser generation 不符；桌面快照不存在/已失效 |
| `ref_not_found` | 目标元素不存在 | (role,name) 未命中；快照 index 越界；窗口未找到 |
| `ambiguous_ref` | 匹配不唯一 | camofox 同 (role,name) 多元素——拒绝猜测，返回候选 |
| `background_unavailable` | 后台路径不可投递 | 桌面五级递降链全失败；ValuePattern 不可用且门控未开 |
| `background_occluded` | 目标被遮挡（预留） | 后台点击命中遮挡（PSR 接入后启用） |
| `permission_required` | 权限门控拒绝 | 治理 deny / 审批未通过 |
| `unsupported_method` | 平台/后端不支持 | 当前平台无可用语义后端，或该方法在平台后端未实现 |
| `not_initialized` | 后端未初始化 | 浏览器/桌面后端 launch 失败 |
| `element_not_clickable` | 元素无可投递交互 | 元素无任何可用 pattern/矩形（预留） |
| `missing_params` | 必要参数缺失 | 工具参数校验失败 |
| `backend_error` | 后端执行错误 | 未分类异常（兜底，需逐步收敛到精确码） |
| `sandbox_session_required` | 运行档要求隔离会话但当前无活动会话 | sandbox 档下 computer_* 动作无活动会话 |
| `stale_frame` | 坐标所属观测帧已过期（画面已变化），须重新观察 | 截图帧 fresh 校验失败 |
| `controller_busy` | 另一会话正持有前台输入，拒绝并发操控 | 前台租约被占 |
| `operation_conflict` | 操作幂等缓存冲突 | 同 operation_id 被不同参数占用 |
| `desktop_paused` | 人工暂停（只停 Agent 桌面操作，观察类照常） | 用户暂停位生效 |
| `cursor_unavailable` | 光标定位被拒（安全桌面/不同输入桌面/前台提权），禁止在错位置点击 | SetCursorPos 返回失败 |
| `user_control` | 用户正在操作（J3）：前台输入让位，后台路线照常 | idle < 阈值且无 foreground grant |
| `device_offline` | 设备桥：无在线设备可派发 | 手机离线（可唤醒/重连后重试） |
| `device_offline_queued` | 设备桥：设备离线，命令已入队并发唤醒信令 | 勿重复下发 |
| `device_timeout` | 设备桥：命令在窗口内未回执 | 可安全重试 |
| `device_bridge_disabled` | 设备桥总闸未开 | `NEUROVA_DEVICE_BRIDGE_ENABLED` 未开 |
| `device_budget_exhausted` | 设备桥：会话步数/时长熔断触顶 | 重试无意义 |
| `task_window_required` | 设备桥：未携带显式任务窗口 | 须先开始任务 |
| `task_window_expired` | 设备桥：显式任务窗口已到期 | 须重新开始任务 |
| `task_window_mismatch` | 设备桥：task_id 与当前窗口不匹配 | 禁止越窗执行 |
| `frame_expired` | 观测帧离开快速窗且无法核验/超过弹性窗上限 | 帧生命周期校验 |
| `frame_epoch_changed` | 观测帧代次失效（暂停/接管/远程切换/元数据变化） | 帧代次变化 |
| `frame_changed` | 观测帧画面已变化（弹性窗指纹超阈值） | 弹性窗校验 |
| `operation_in_flight` | 操作幂等缓存同 ID 同参仍在执行 | 并发同 ID 占位 |
| `operation_indeterminate` | 操作幂等缓存上次结果不确定（dirty） | 须先观察再继续 |
| `mode_view_only` | 控制模式 view（只读观察） | 变更类动作被拒；等待升档 |
| `mode_background_no_gui` | 控制模式 background（终端/远程/设备） | GUI 动作被拒；需 operate 档 |
| `mode_guide_only` | 控制模式 guide（向导/只观察，AS-6） | 只允许观察/标注，变更动作被拒 |
| `policy_blocked` | AS-1 声明式桌面策略拒绝 | app 清单/动作黑名单/区域/URL host/密码管理器/策略漂移或配置非法 |
| `protected_entry` | AS-2 受保护输入框输入门 | 焦点为口令/安全控件，禁止 Agent 直接键入/粘贴/按键/赋值 |
| `hit_test_failed` | AS-3 指针命中预检失败 | 命中窗/前台窗/目标窗几何不一致或不可判定 |
| `physical_takeover` | AS-4 物理输入接管（handoff） | 本地物理输入触发暂停并释放按住输入，需本地人工恢复 |

## 重试建议（retry 词表，随 action_result 回灌模型）

三值：`reobserve`（事实可能已变，先重新观察再行动；非幂等动作禁止凭旧事实重放）/
`retry`（同一调用可安全重试，瞬时故障/后端未就绪）/ `never`（重试无意义或危险，应停止或换路径）。
refused 结果由 `REFUSAL_RETRY_ADVICE`（`action_result.py`，单一事实源）按拒绝码自动推导；
消费方封死非幂等盲重放读 `action_result["retry"] == "never"`。
守卫：`tests/unit/computer_use/test_action_result_retry_contract.py`（词表封闭 + 每码必有建议 + never 档非空）。

| 拒绝码 | retry 建议 |
|---|---|
| `stale_generation` | `reobserve` |
| `ref_not_found` | `reobserve` |
| `ambiguous_ref` | `reobserve` |
| `background_unavailable` | `reobserve` |
| `background_occluded` | `reobserve` |
| `element_not_clickable` | `reobserve` |
| `stale_frame` | `reobserve` |
| `permission_required` | `never` |
| `unsupported_method` | `never` |
| `missing_params` | `never` |
| `sandbox_session_required` | `never` |
| `controller_busy` | `never` |
| `not_initialized` | `retry` |
| `backend_error` | `retry` |
| `operation_conflict` | `never` |
| `desktop_paused` | `never` |
| `cursor_unavailable` | `never` |
| `user_control` | `retry` |
| `device_offline` | `retry` |
| `device_offline_queued` | `never` |
| `device_timeout` | `retry` |
| `device_bridge_disabled` | `never` |
| `device_budget_exhausted` | `never` |
| `task_window_required` | `never` |
| `task_window_expired` | `never` |
| `task_window_mismatch` | `never` |
| `frame_expired` | `reobserve` |
| `frame_epoch_changed` | `reobserve` |
| `frame_changed` | `reobserve` |
| `operation_in_flight` | `retry` |
| `operation_indeterminate` | `reobserve` |
| `mode_view_only` | `never` |
| `mode_background_no_gui` | `never` |
| `mode_guide_only` | `never` |
| `policy_blocked` | `never` |
| `protected_entry` | `never` |
| `hit_test_failed` | `reobserve` |
| `physical_takeover` | `never` |

## 效果证据与诚实反馈契约（A5）

| 档位 | 含义 | evidence 约束 |
|---|---|---|
| `confirmed` | 语义目标已确认（UIA 控件值/窗口变化/定位器/后端回执/可选验证器） | 至少一条**语义证据**（`value_readback` / `window_change` / `locator_ack` / `delivery_ack` / `verifier_ack`）；仅 `screenshot_diff` 由构造器拒收（`ActionResultError`） |
| `partial` | 画面/区域已变化，但未证明语义完成 | 可带 `screenshot_diff`；`retry=reobserve` |
| `unverifiable` | 已尝试投递，无可用验证手段或前后帧不可比（缺帧/坏帧/尺寸不可比） | 无 evidence；None 不当作 False |
| `suspected_noop` | 前后帧目标区域差分无变化（疑似空操作） | 禁止 evidence；`retry=reobserve`；`next_hint` 附 `NO_CHANGE_HINT`（未见变化/勿重放/先重新观察或语义核验） |
| `outcome_unknown` | 可能已投递、结果不可判定 | 禁止 evidence |

- 单步核验唯一入口：`effect_check.checkStepEffect(step, beforeBytes, afterBytes, baseResult, targetRegion, semanticProbe=...)`；
  像素动作（click/drag/scroll/type/paste/key/click_mark/click_text）原 `unverifiable` 且有前后帧时按
  「目标区域（坐标点 300×300 或显式 region）差分」升级；非像素动作保持现有证据；已有语义 `confirmed`、
  `refused`、`outcome_unknown` 原样保留。
- 自动语义佐证（fail-soft，读不到即无证据）：焦点可编辑控件 UIA/AX/AT-SPI 读回（type/paste 值变化且含目标文本）、
  前台窗口标题变化（`window_change`）、OCR 文本回读（目标文本动作后出现且动作前不在场）。
- 快批每步最终档写入既有未核实账本 `verification_ledger`（唯一账本，不新建），
  `action_id = "<plan.digest[:12]>-<step.index>"`；批内步骤事件不重复记账；`computer_verify(resolves=[...])` 清账。
- 回滚：`NEUROVA_CU_EFFECT_CHECK=off` 退回 A3 原样收据（不抓逐步帧、不做核验）；契约加固不可回退。
- 测试：`tests/unit/computer_use/test_effect_check.py`、`tests/unit/computer_use/test_action_result.py`。

## 快慢双模（A1–A4）

- 模式判定单源 `mode_resolver.resolveComputerUseMode`：默认 `auto`（`app_settings.ADVANCED_DEFAULTS.computer_use_mode`），
  `NEUROVA_CU_MODE` 显式覆盖；模型能力画像单源 `llm/model_facts.py`；上下文自适应 `max_followups`/总步数/文本上限；
  `(tenant, model)` 自动断路器；感知图每轮预算单源 `TurnVisionBudget`（`requestTurnVision(base64, source)`，source 封闭枚举
  `gap/fast_batch/stream`，上下文自适应上限硬顶 3，已有待取图拒绝覆盖）。
- 快模工具 `computer_fast`：单锚点 `anchor` + 同焦点键盘 `followups`（12 类动作）；形状/参数白名单/拒绝码单源
  `fast_batch.validateFastPlan`，非法整批零执行；`fast_tool_manifest` 投影 schema/分派/前台族/系统面/权限面。
- 授权单源 `desktop_authorizer`：`authorizeSingle`（慢模既有门等价委托）与 `authorizePlan`（最严 runtime + 风险门
  五类显式信号 send/delete/pay/credential/destructive_key；低风险直行、高风险不可逆有隔离自动沙箱、无隔离单次问询；
  单次消费凭证防重放，fail-closed）；批内逐步查取消令牌/暂停位/目标窗口感知在场，拒绝/失败/未知/`suspected_noop` 立即停步且不自动重试。
- 帧缓存 `frame_cache` 只接受 `SessionScope(tenantId, sessionKey)`（有界 LRU 3 帧/会话、32 会话，租户隔离）；
  差分复用 `evidence_frames.framesDiffer`；批末仅 vision 模型单次申请新鲜帧并回报 `fresh_frame_offered/omitted` 原因。
- 回滚开关：`NEUROVA_CU_MODE=off`、`NEUROVA_CU_FAST_RISK_GATE=off`、`NEUROVA_CU_FAST_FRAMES=off`、
  `NEUROVA_CU_USER_PRESENCE=off`、`NEUROVA_CU_EFFECT_CHECK=off`。
- 测试：`tests/unit/computer_use/test_mode_resolver.py`、`test_computer_fast_contract.py`、`test_mode_exposure.py`、
  `test_fast_batch.py`、`test_fast_risk_gate.py`、`test_desktop_authorizer.py`、`test_frame_cache.py`、
  `tests/unit/agent/test_turn_vision_budget.py`、`test_effect_check.py`。

## 本地零模型命令（B1）

- 解析单源 `computer_use/fast_commands.parseFastCommand(text)`：只产出 `{"anchor": {...}, "followups": []}`
  单锚点形态，白名单（中/英）：`scroll up|down [N|a bit|a little]` / `向上滚动|向下滚动 [N|一点|一下]`
  （N 1..20，缺省 3；向上正/向下负）、`next tab` / `previous tab`、`zoom in|out|reset`、
  方向/翻页键（up/down/left/right/page up/page down/home/end 与中文键名）、
  `press <chord>` / `按 <chord>`（每段经 `KEY_ALIASES` + pyautogui 键表单源 `normalizeKeyChord` 校验）、
  `type <literal>` / `输入 <literal>` / `键入 <literal>`、`wait` / `等待`（`condition=stable`）。
  不含 open/click/坐标动作、不接 shell/ssh/任意脚本；未命中/歧义/越界严格 `None`。
- 输入边界自动拦截：`ChatPreflightMixin._check_local_computer_command`（所有经 `agent.chat` 的
  API/渠道/控制台/移动端/语音文本共用同一前置预检）命中即经
  `validateFastPlan` → `DesktopAuthorizer` → `step_executor.runFastPlan` → `action_result`
  执行（`mode_resolver.localCommandScope()`，**零模型**，`command_dispatched` 短路 LLM）；
  未命中不改原路径；`NEUROVA_CU_LOCAL_COMMANDS=off` 或 `NEUROVA_CU_MODE=off` 不拦截。
- 受控 REST：`POST /api/v1/computer/command`（`CommandRequest{text, session_id?}`）复用
  `/v1/computer/*` 登录鉴权、前台租约（`controller_busy` 409）、暂停位（`desktop_paused` 409）、
  同租户/会话授权摘要与桌面审计；未命中 400 `missing_params`；通道关闭/Mode off 403；
  `computer_fast` 模型工具 schema 不含 `command` 字段（攻击面隔离），不扩 CLI 命令。
  环境变量：`NEUROVA_CU_LOCAL_COMMANDS=off`（自动拦截关闭、REST 403）。
- 测试：`tests/unit/computer_use/test_fast_commands.py`、
  `tests/unit/api/test_computer_command_api.py`。

## 长程任务轻量护栏（B2）

- `core/turn_context.py` `TurnComputerState`：构造强制 `SessionScope(tenantId, sessionKey)`；
  轮首在父上下文预绑定（`task_state.bindTurnComputerState`，经 `ChatLifecycle._init_agent_state`
  与 REST `/command`；与耗时累加器同纪律——子任务工具执行共享同一对象引用），轮首换新、
  跨会话隔离、无持久化。字段：`fastCalls`、`fastSteps`、`lastEffect`、
  `consecutiveLookOnly`、`noticesEmitted`、`deciderCalls`。
- `computer_fast` 结果顶层紧凑 `state`：
  `{remaining_fast_calls, remaining_steps, unverified_actions, stall, last_effect, repeated_failure}`；
  阈值常量/文案单源在 `fast_batch.py`：`MAX_FAST_CALLS_PER_TURN=8`、
  `MAX_FAST_STEPS_PER_TURN=32`、`LOOK_ONLY_NOTICE_THRESHOLD=3`、
  `REPEATED_FAILURE_NOTICE_THRESHOLD=2`、`FAST_DECIDER_TIMEOUT_S=2.0`、
  `FAST_DECIDER_MAX_CALLS_PER_TURN=2`、`LOOK_ONLY_NOTICE`、`REPEATED_FAILURE_NOTICE`。
  - `unverified_actions` 读既有 `verification_ledger`；`stall` 读既有 `stall_guard` 只读快照
    （新增 `StallGuard.lastSignal/snapshot`，不触发观测/不二次截图）；`repeated_failure`
    读既有 retry 门抑制登记或最近 `tool_call_journal` 失败终态（并计入本次失败），
    达阈值在 `next_hint` 追加确定性文案；只读观察工具经 `task_state.noteComputerTool`
    累加只看不做连击（快批内步骤不重复计，只读元信息工具如 `computer_status` 不计）。
- `computer_use/fast_decider.py`（D8）：有界问题 `step_done`/`needs_replan`/`risk`，答案词表封闭；
  自动复用既有 `llm_router.select_model_for_request` + `MultiModelLLMClient.chat`（无可用模型/
  失败/超时 fail-soft 到确定性 `ruleDecide`），预算/超时按轮封顶；仅在阈值触发时调用，
  只补 `next_hint`，**不覆盖 `action_result` 封闭契约**；无新增第三方依赖/本地权重。
- `computer_status` 增只读 `computer_state` 块（同一 `TurnComputerState` 计数；
  `NEUROVA_CU_TASK_STATE=off` 返回 `{"enabled": false, "active": false}`）。
- 回滚：`NEUROVA_CU_TASK_STATE=off`（不附 `state`/不产生阈值文案/不建状态）。
- 模型可见文案 `EvalCase`：`computer-fast-state-notices-v1`（`benchmark/computer_use_cases.py`）。
- 测试：`tests/unit/computer_use/test_turn_computer_state.py`、
  `tests/unit/evals/test_computer_use_cases.py::TestComputerFastStateNoticesCase`。

## 执行前只读探针（B3 · computer_probe）

- 工具声明：`capability.readOnly=True`、`concurrentSafe=False`、`writeScopes=("shared",)`；
  无 `interactive_desktop`（不补拍、不属重放不可重现集）；四档运行档均 `proceed`；
  权限面归 `system`；模型工具面占位，`NEUROVA_CU_PROBE=off` 时由
  `mode_exposure.applyComputerModeGate` 隐藏且执行体返回 `unsupported_method` 拒绝。
- 参数白名单：`app?`（按标题/类名过滤窗口）、`window_title?`（标题包含匹配；缺失记
  `window_not_found` blocker）、`target_text?`（UIA 控件名 + OCR 文本匹配计数）、
  `include?`（封闭枚举 `capabilities/windows/foreground/matches`，缺省 core + 带
  `target_text` 自动加 `matches`）；未知键/越界 include 拒绝（`missing_params`）。
- 返回：`{capabilities(7 轴四态 probeAll), windows(子集), foreground, targetMatches?, blockers, scope}`；
  `blockers` 仅具名可核实事实：`<axis>_<state>`（如 `camofox_not_configured`）、
  `window_enumeration_failed`、`app_window_not_found`、`window_not_found`、
  `target_not_found`（有可用证据且零匹配）——**不返回 infeasible 结论**；
  `targetMatches` 逐方法标注 `ok/count/error`（OCR 不可用如实标注）。
- 实现：`computer_use/probe.py`（纯聚合/过滤/blockers 推导）+ `computer_insight_tools._execute_computer_probe`
  （薄 I/O：probeAll/list_windows/可选 snapshot+screenshot OCR；只读无输入注入）；
  EvalCase `computer-probe-readonly-v1`；测试 `tests/unit/computer_use/test_computer_probe.py`。
- 回滚：`NEUROVA_CU_PROBE=off`（工具面隐藏 + 执行拒绝）。

## 模式评测矩阵与收口（B4）

- 离线四画像矩阵（`tests/unit/computer_use/test_mode_matrix_eval.py`）：vision+tool_use→
  `fast/fast_vision_ready`（坐标可用/followups 7/工具面含 fast/单锚点批 confirmed）；
  无 vision+tool_use→`fast/fast_semantic_ready`（无坐标/followups 7/语义子集成功）；
  无 tool_use→`slow/model_without_tool_use`（fast 隐藏+执行拒绝 `unsupported_method`）；
  context 未知→`fast/fast_semantic_ready`（无坐标/followups 0/带 followup 被拒）；
  默认 auto / `off` / `force_slow` / `shadow`（仅诊断 `candidate_mode`）/ `force_fast` 与自动断路器
  （5 样例失败/未核实 open→slow `auto_circuit_open`；300s 冷却 half_open 成功恢复 closed）。
- cua_sim 同任务三路（`tests/e2e/cua_sim/test_mode_three_way.py`）：slow（3 步/4 调用/1 未核实）、
  fast（2 步/2 调用/0 未核实）、fast-失败回退 slow（4 步/5 调用/2 未核实），三路得分均 1.0。
- `cua_eval` 记录字段（不改评分口径）：per-task `mode/mode_reason/steps/stopped_at/
  unverified_count` + `unverified_total`；显式字段优先，缺省从 fast 信封/慢模 action_result 保守推导。
- 2027-01-02 速度批（AS-E1..AS-E9，详见报告 §8.4）：真机 Notepad 快批 3 步键盘尾链
  从 717.4ms 降到 530.3ms（`waitForActionRefresh` 0 次、`checkStepEffect` 0.1ms、
  `captureFrame` 7 次、`_emit_action_refreshed_screenshot` 32.5ms 且 2 个 refreshed 事件带图）；
  非 vision 后端命令 1154.2/423.3ms → 496.6/375.5ms；OCR 引擎按种类单例缓存、
  PAUSE 归零、拖拽默认 0.25s、键入默认 0.01s、按键默认 0.05s、聚焦子树优先等待。
  短文本 UIA 读回补 CR/LF 归一 + 焦点文本兜底（真 Notepad 读回 `PROBE ONE\rPROBE TWO`
  命中 `value_readback`）。
- 2026-12-20 历史读数（AS-E 速度批前，留档对照）——真机 Notepad fixture（固定 gpt-4o 画像，3 次/路径）：自动模式 `fast/fast_vision_ready`
  fast 批 3/3 confirmed（平均 2860.9ms；单步含前后帧/核验开销）、slow 3/3 confirmed（平均 1107.3ms）；
  `force_slow` 读数 `slow/config_off`、fast 调用被拒（首条 `unsupported_method`，同参复调被 retry 门抑制）、
  慢模 3/3 confirmed（平均 ~1104ms）。完整读数报告见本地 `docs/05-reports/computer-use-mode-ab-eval-2026-12-20.md`
  （该目录为 gitignore，关键读数已并入本台账）。自动断路器阈值保持单源默认，回归即自动降 slow 且
  `NEUROVA_CU_MODE=off` 可一键回退。

## 声明式治理与安全自研批（AS-1..AS-7，2027-01-02）

- **AS-1 声明式策略门** `computer_use/desktop_policy.py`：配置单源 `app_settings.advanced.computer_use_policy`
  （默认 `{"password_manager_protection": true}` 强安全默认，其余清单为空=存量行为不变；
  env `NEUROVA_CU_POLICY_JSON` 覆盖）；11 个原因（invalid_policy/policy_changed/
  app_blocked/app_not_allowed/app_unverifiable/action_blocked/region_blocked/region_unverifiable/
  url_host_blocked/url_host_unverifiable/password_manager_protected）；观察类与清理/停止/释放绕过；
  慢模 `authorizeSingle`、快模 `authorizePlan`、快批逐步 `step_executor.runStep` 派发前复核，授权凭证绑定
  策略指纹（`policy_version`）漂移即 `policy_blocked`。
- **AS-2 受保护输入框输入门** `computer_use/protected_entry.py`：复用 UIA `IsPassword` / 跨平台
  `elementIsPassword`；`computer_type/paste/key/set_value` 在焦点为口令控件时拒绝 `protected_entry`；
  保护按 (tenant,session) 记忆，仅更新的 Clear 证据解除，未知证据不误放；显式审批重放（skip_governance）
  是唯一批准路径。
- **AS-3 指针命中预检** `computer_use/hit_test.py`：策略 `hit_test: true` 或 `NEUROVA_CU_HIT_TEST=on` 启用；
  Windows `WindowFromPoint`/`GetForegroundWindow`/`GetWindowRect` 比对根祖先与点几何，拖拽校验起终点；
  缺几何/无命中窗 fail-closed `hit_test_failed`；macOS/Linux 诚实 gap。
- **AS-4 物理输入即时接管** `computer_use/physical_takeover.py`：Windows 低层键鼠钩子过滤注入事件
  （不可用降级 `GetLastInputInfo` 轮询+合成静默窗）；触发即 `desktop_pause` cause=`physical_takeover`、
  `handoff_ready/local_resume_required`、释放按住键鼠（keyUp/mouseUp），快批/动作停步 `physical_takeover`，
  本地人工恢复前拒绝新调用。
- **AS-5 子进程环境隔离** `execution_layers/subprocess_env.py`：`LocalExecutor._run` 白名单继承系统键
  （PATH/USERPROFILE/TEMP 等），剥离 `NEUROVA_*` 与 `*_API_KEY/*_TOKEN/*_SECRET/*_PASSWORD/*_ACCESS_KEY`
  等宿主凭据；显式 `env` 参数保留为可信注入通道；真子进程 `computer_shell` 活验证书不可见。
- **AS-6 向导/只观察模式** `computer_use/control_mode.py` 新增 `guide` 档：只允许 readOnly 观察/标注
  （含 `computer_point_at`），一切变更拒绝 `mode_guide_only`；租约到期回落 view，不落 operate。
- **AS-7 可选外部验证器接口** `computer_use/effect_verifier.py`：可调用或 HTTP JSON
  （`NEUROVA_CU_VERIFIER_URL`，schema `neurova.cu.verify.v1`，PNG base64 before/after）；默认关、超时/异常/
  非法输出/低置信度为 fail-soft 回退确定性差分；命中 effect 产 `verifier_ack` 语义证据（confirmed），
  noop→suspected_noop，stop→outcome_unknown。
- live-verify（2027-01-02 真机真链路）：真 Notepad 上 `blocked_apps`→`policy_blocked/app_blocked`、
  `only_apps` 放行、`blocked_regions`→`region_blocked`、`open_url_hosts`→`url_host_blocked`、
  `computer_remote_clear` 绕过；真 WinForms 口令框原生 `protected=True` 拒绝 `protected_entry`
  且显式审批重放放行；真 `WindowFromPoint`/`GetWindowRect` 目标内放行、越界 `hit_test_mismatch`；
  真 `keybd_event` 触发 `physical_takeover`（cause/handoff/preStepStop）且 Windows 低层钩子
  `hook_install=true`；真 `computer_shell` 子进程 `NEUROVA_LIVE_SECRET/LIVE_API_KEY` 为空、`PATH=true`；
  真 `ToolExecutor` guide 门 `mode_guide_only`；真本地 HTTP 验证器返回 `confirmed` +
  `["verifier_ack","screenshot_diff"]`（schema `neurova.cu.verify.v1`，PNG base64 回传）。
- 测试：`tests/unit/computer_use/test_desktop_policy_as1.py`、`test_protected_entry_as2.py`、
  `test_hit_test_as3.py`、`test_physical_takeover_as4.py`、`tests/unit/execution/test_subprocess_env_isolation_as5.py`、
  `test_control_mode_guide_as6.py`、`test_effect_verifier_as7.py`、`test_as_governance_wiring.py`。

## 能力驱动流式观察 / 语音 / 覆盖层（B5）

- 能力门 `stream_lane.resolveStreamLane`：仅当 `model_facts` 能力事实 `realtime=True`
  （只认 provider/模型显式实时协议标志，`audio`/`video` 理解位不等价）且系统权限可用
  （`capability_state` 截图+输入 available，或调用方显式 permissionGranted=True）且
  `NEUROVA_CU_STREAM` 未关时返回 `available=true/mode=realtime_stream/reason=realtime_protocol_ready`；
  否则返回 `available=false/fallback=fast_slow`（无实时能力不启动任何采集、不伪装流式）。
  **生产接线现状（收口口径）**：`resolveStreamLane` 的生产消费者只有
  `computer_status.realtime_lane` 只读读数；仓内当前无 provider 声明 `realtime` 协议，
  实际运行固定走 `fast_slow` 回退，不得对外表述为“已启用常驻流式”。
- 流式帧源 `StreamFrameLane`：只接受 `SessionScope`（跨租户隔离）；`emitIfChanged()`
  按需抓帧（`frame_cache.captureFrame` 内存 LRU，不落盘/无后台线程/无常驻录屏），
  `max_fps` 硬上限 1.0；首帧为基线、后续复用 `frame_cache.frameDiff`（`framesDiffer`）
  只下行变化帧；裁剪/降采样 `prepareStreamFrame`；交付前经 `TurnVisionBudget.requestTurnVision
  (b64, "stream")` 同源封顶并取走计数；返回仅元数据（无 base64），像素只经
  `onFrame(payload, info)` 回调给实时提供方；`stop()`/取消令牌（Stop/Esc）/`desktop_pause`
  即停不再抓帧。**生产接线现状**：当前无生产入口调用该类（仅单测/fake 流验证），
  属能力骨架；待真实时 provider/transport 接入时再由该入口驱动。
- 语音 `voice_lane`：`processVoiceTurn` 复用既有 `UnifiedVoicePipeline.process_asr`
  （与 `/audio/transcribe` 同源），`isCompleteUtterance` 半句闸（未 final/结尾连接词或
  逗号/未闭合引号括号不执行）；完整文本与文字同入口 `handleVoiceText`：回合进行中
  自动 `submitSteer` 中途插话、否则先走 B1 白名单本地命令（零模型），未命中原 chat
  入口；原始音频不进返回体/不落盘；TTS 仅可选复用 `process_tts`；`NEUROVA_CU_VOICE=off`
  禁用回退。**生产接线现状**：现有语音仍由前端 ASR（`/audio/asr/stream` 或
  `/audio/transcribe`）回填输入框后走 `/chat`，转写文本进入聊天边界后受 B1 本地命令
  拦截；`voice_lane` 尚未被上述端点调用，属未来语音 turn 入口的装配模块。
- 覆盖层 `overlay`：`point/box/circle/arrow` 四形状标记校验 + `overlaySummary`
  文本/坐标退化说明；`computer_point_at` 命中后自动附 `overlay`（marks+summary），
  `_emit_computer_event` 将其转发到既有 `computer_action` 事件 `payload.overlay`，
  并把 `overlay.summary` 同步为事件 `summary`（前端无渲染也有文本/坐标退化）；
  前端 `useComputerPanel.parseOverlayPayload` 消费 `payload.overlay` 并在
  `ComputerUsePanel.vue` 按截图自然尺寸用 SVG 渲染四形状（无像素/无新事件类型）；
  `computer_fast`/`computer_probe`/`computer_point_at` 摘要由后端
  `describe_computer_action` 单源产出（不再显示原始工具名）。
- `computer_status` 增只读 `realtime_lane` 块（同一能力门判定；无能力显示
  `available=false/fallback=fast_slow`）。
- 回滚：`NEUROVA_CU_STREAM=off` / `NEUROVA_CU_VOICE=off` 自动回 fast/slow；无实时能力永不启用。
- 测试：`tests/unit/computer_use/test_stream_lane.py`、
  `NeurUI/src/composables/__tests__/useComputerPanel.test.ts`、
  `NeurUI/src/components/chat/__tests__/ComputerUsePanel.overlay.test.ts`。

## 实时会话 R0 + Windows R1 垂直切片（2027-01-02，reference_sk）

- **R0 契约 `neurova/computer_use/realtime_session.py`**（契约 `neurova.cu.realtime.v1`）：
  `RealtimeSession` 状态机（idle/connecting/active/paused/stopped/failed）、
  `VideoFrame`/`AudioChunk` 输入（单调时间戳/序号/尺寸/显示器/采样率，构造校验）、
  `LocalDuplexProvider` 假全双工（动作/覆盖层/语音脚本 + 帧送达回调）、
  `negotiateRealtimeCapability` 复用 `stream_lane.resolveStreamLane` 能力门、
  `mediaPolicy` 默认 `memory_only`（帧/音频仅内存环形缓冲，停止清空；显式本地录制默认关，
  见下文本批 R4）、SLO 内存埋点（`frame_to_model_ms`/`first_action_ms`/
  `action_to_feedback_ms`/`barge_in_stop_ms`/`safety_block_ms`/fps/bytes/dropped，
  p50/p95 汇总）、事件载荷净化（无 base64/像素）。
- **语音停/继续打断**：`voice_lane.parseVoiceControl` 封闭白名单（停/暂停/继续/恢复中英
  短命令 + 繁简归一），`RealtimeSession.handleVoiceTranscript` 走同一 `isCompleteUtterance`
  半句闸；停 → `pause(voice_stop)` 置 `desktop_pause` 并取消在途动作任务；继续 →
  物理接管未本地恢复时拒绝 `resume_denied`，否则清暂停位恢复；`barge_in_stop_ms` 埋点。
- **同步安全栈 `neurova/computer_use/realtime_safety.py`**：单一组合层（不造第二套策略），
  动作前调 `desktop_policy.preDispatchGate`（AS-1/2/3）、`desktop_pause`/`physical_takeover`/
  取消令牌（AS-4）、`buildSubprocessEnv` 探针（AS-5）、`control_mode.gateTool`（AS-6）、
  `fast_risk.assessPlan` 不可逆动作 `review_required` 停顿评审（TTL+人工批准单次放行）、
  可选第二层复核回调与 `evaluatePreResponse` 响应出口规则；AS-7 动作后调
  `effect_verifier.verifyStepEffect`；`gates` 固定输出 AS-1..7 状态与延迟。
- **Windows 连续采集**：`stream_lane.StreamFrameProducer` 后台线程按 fps 采帧（复用
  `frame_cache.captureFrame(cache=False)` 内存图，JPEG 降采样、环形缓冲、丢帧计数、
  暂停/取消/停止即停、快照无像素）；`realtime_capture.WindowsAudioCapture` winmm `waveIn`
  ctypes 16k/mono/20ms 块连续采集（`waveInAddBuffer` 保留 `WHDR_PREPARED` 位；内存环形缓冲，
  不落盘）；`realtime_windows.WindowsRealtimeRuntime` 装配帧/音频/会话/语音打断与状态读面，
  `computer_status.realtime_runtime` 可读。
- **覆盖层**：`overlay.OverlayBoard` 持续文本/标记/清除生命周期（`mark/note/clear/clear_all`、
  TTL、revision、summary），兼容既有四形状 `buildOverlayPayload`；`RealtimeSession.applyOverlay`
  发 `overlay` 事件（无像素）。
- **真机 live-verify（2027-01-02，真 Notepad + 真 ToolExecutor + 真采集线程 + SAPI5 TTS →
  本地 whisper ASR）**：真 Notepad 连续 typing 动作执行期间连续帧 18→27（动作阶段最大帧间隔
  266ms、无 300ms+ 断档，overall max_gap 485ms 出现在 whisper CPU 转写阶段）、连续音频
  141→210 块（全局 max_gap 78ms）；TTS「暂停一下」→ ASR「暂停一下」→ 动作在 2/18 块处取消
  （typed 4/35 字符，handler 0.111ms，barge-in p50 0.111ms）；TTS「继续执行」→ ASR「繼續執行」
  （繁简归一）→ resume 后连续帧 32→35 重启、后续真动作成功；AS-1 `policy_blocked`（真
  blocked_apps=Notepad）、AS-2 `protected_entry`（真 WinForms 密码框 `IsPassword` 证据）、
  AS-3 `hit_test_failed`、AS-4 `physical_takeover`（语音继续被拒 `resume_denied`）、AS-5 真
  `computer_shell` 子进程不可见 `NEUROVA_LIVE_SECRET/LIVE_API_KEY`、AS-6 `mode_guide_only`、
  AS-7 真本地 HTTP 验证器返回 `effect`（schema `neurova.cu.verify.v1`）；overlay note/mark/clear
  事件可读；媒体阶段写文件拦截 0 次 + 停止后环形缓冲清零（默认不落盘）；`NEUROVA_CU_STREAM=off`
  回退 `fast_slow/stream_disabled`；SLO 读数：first_action p50 1491ms（含首次 shell 工具初始化）、
  action_to_feedback p50 106ms/p95 481ms、safety_block p50 3.99ms/p95 8.85ms、observed_fps 5.94
  （目标 10fps，PIL ImageGrab 全屏均耗 52.9ms 为当前瓶颈）、bitrate 1.57Mbps。
- **已知边界/未做**：未接真实实时 provider（local-duplex 假服务 + 真实 ASR/音频输入）；帧源为
  PIL `ImageGrab`（WGC/DXGI 原生抓屏未做，Windows 观察 fps ~6）；音频为 winmm 麦克风输入
  （无系统回环/AEC/降噪）；语音停/继续真机证据用 TTS 合成音频 → 真实 whisper ASR（未用物理
  麦克风说“停”）；Web 前端覆盖层渲染仍只消费既有 `computer_action.payload.overlay` 四形状
  （实时 `overlay` 的 note/clear 前端渲染与 WS 推送留 R3——已由下文本批 NEUR-6 收口）；
  显式本地录制默认关（`NEUROVA_CU_REALTIME_RECORD=on` 显式开启，见下文本批 R4）；
  macOS/Linux 仍留接口未落。
- **真实时 provider 适配层与对照基准（2027-01-02 第二批）**：
  - `llm/model_facts.py` 的 `realtime` 事实扩展识别嵌套 `metadata.type == "realtime"` /
    `recommended_api == "live"` / `api.live`（仍不把 audio/video 理解位当实时）；据此本机既有
    `opencode` provider 的 `gpt-live-1` / `gpt-live-1.1` 被正确识别为实时模型。
  - `computer_use/realtime_providers.py`：`OpenAIRealtimeWSProvider`（真实 WebSocket 协议：
    `session.update` / `session.input_video.frame` / `input_audio_buffer.append` /
    `conversation.item.create` 文本与 `function_call_output` / `response.create` /
    `response.cancel`；下行解析文本增量、音频增量、用户转写、函数调用与 `computer.overlay`；
    `pump()` 交 RealtimeSession 既有派发/AS-1..7 安全门/overlay 单源；统计不含密钥）；
    `resolveRealtimeProviderConfig` / `createRealtimeProvider`（env
    `NEUROVA_REALTIME_WS_URL|BASE_URL|MODEL|API_KEY` 显式覆盖优先，其次读既有 provider 配置；
    WebRTC-only 模型如实拒绝 `webrtc_transport_not_implemented` 不伪连接）。
  - `computer_use/realtime_benchmark.py`：`runTurnBasedBenchmark`（真 ToolExecutor 回合式基线，
    可注入每步模型延迟）/ `runRealtimeBenchmark`（实时回路 + provider 泵送 + 帧流读数）/
    `compareBenchmarkReports`（耗时加速比安全除零 + 任务完成一致性）；`RealtimeSession` 增
    `action_started` 事件使首动作时延与动作执行时延分离；`WindowsRealtimeRuntime` 增
    `pumpOnce`/`pumpLoop` 供真实 WS provider 下行驱动。
  - **真实 provider 阻塞事实（2027-01-02 实测）**：本机唯一声明的实时模型是 OpenCode 的
    `gpt-live-1/1.1`（`api.live.base_url=https://opencode.ai/inference/openai/v1`，
    `recommended_api=live`，仅 WebRTC 传输）；`POST .../live/sessions` 实测返回
    **402 insufficient_funds**（工作区余额为空），且 `gpt-live` 走 WebRTC `/live/sessions`
    + `oai-events` DataChannel 而非 WebSocket，`createRealtimeProvider` 诚实返回
    `webrtc_transport_not_implemented`；OpenCode 免费聊天模型实测 429
    `FreeUsageLimitError`；本机未配置 OpenAI/Gemini/xAI/DashScope 实时 key。
    → 真实原生实时模型的延迟/任务对照**尚不可跑**，需用户决策：给 OpenCode 工作区充值并落地
    WebRTC 传输，或提供 OpenAI Realtime-compatible WS / Gemini Live key（`NEUROVA_REALTIME_*`
    已可直接接入）。
  - **对照基准 live-verify（本地 OpenAI Realtime-compatible WS 服务 + 真 Notepad + 真
    ToolExecutor + 连续帧/音频，3 次中位，无真实模型延迟，仅传输/夹具基线）**：回合式
    total 1061ms / first_action 0.001ms；实时回路 total 1162ms（+~101ms 协议/帧音频开销）/
    first_action 21ms；task_completion_parity=true（两侧均真 Notepad 键入成功）；实时窗口
    帧 delta 7、max_gap 188ms，音频 delta 57、max_gap 63ms，safety_block p50 2.7ms。
    该数字不得表述为真实模型加速比，真实模型延迟对照留待上述 provider 接通后重跑。
  - **连续帧节拍根修（2027-01-02 第三批）**：对照基准暴露 `observed_fps` 仅 6.25（目标 10）。
    根因在 `StreamFrameProducer._run`：每帧「抓取（本机均值 ~50ms）+ 整周期 sleep」串行，实际
    周期 ≈150ms 而非 100ms。修复为按目标周期扣掉本帧抓取耗时的截止期等待
    （`producerFrameWait(interval, captureSeconds)`），抓取慢于周期时不追加等待。
    同脚本、同机 A/B（仅 `stream_lane.py` 取 HEAD 版 vs 修复版，3 次中位）：
    observed_fps 6.25→9.10，实时窗口推流帧 24→35，帧 max_gap 188→141ms，动作窗口帧 delta
    7→10；回合式 total 1071/1086ms、实时回路 total 1161/1163ms、first_action 23.3/21.3ms、
    parity=true（延迟结论不变：本地夹具下实时回路多 ~80–100ms 协议/帧音频开销）。
    `frames_dropped 27` 是最新帧环形缓冲（容量 8）的拉侧覆盖计数，推流侧 35/35 帧全部送达，
    非采集丢失。音频路径未动（max_gap 63ms）。该读数仍只是传输/夹具基线，非真实模型加速比。
    `test_realtime_session.py` 增节拍截止期用例（共 26 项）；连续帧用例的「动作占主线程」改在
    独立线程带 1ms 让出，纯 Python 死循环会饿死采集线程致偶发 0 帧。
  - **生产入口接线（2027-01-02 第四批，NEUR-4）**：
    - `computer_use/realtime_host.py`：把 `WindowsRealtimeRuntime` 接成产品入口装配点——
      `startRealtimeForSession` 解析/创建真实时 provider（`NEUROVA_REALTIME_*` 优先）→
      用解析出的实时模型事实过 `negotiateRealtimeCapability`（复用 `resolveStreamLane`
      同一道门，不新造第二道门；连续帧/语音开关与系统权限照旧生效）→ 建运行时 + 泵送任务
      并转发 UI 相关事件（status/safety_verdict/overlay/speech/voice_control；frame_meta
      与动作明细不灌 UI 通道）；active 时幂等；`stopRealtimeForSession` 先停运行时再取消
      泵送；`submitRealtimeText` / `approveRealtimeReview` 路由到会话单源；能力不可用与
      provider 不可创建如实拒绝（结果不含 API 密钥）。
    - `realtime_providers.py` `OpenAIRealtimeWSProvider.liveness`、`realtime_session.py`
      `RealtimeProvider.liveness` 默认 + `_checkProviderLiveness`（provider 断线把
      active/paused 会话转 failed，不留空转 active）、`realtime_windows.py`
      `_reclaimCapture`/`_reclaimIfSessionEnded`（泵送退出时会话已终止则回收采集并注销
      登记）。
    - `/v1/computer/desktop/realtime/{start,stop,status,text,review}`（`api/endpoints/computer.py`）：
      与 `/desktop/*` 家族同一属主校验 `_requireSessionController`（非属主 403、未知会话
      404）；事件以既有 `EventType.COMPUTER_ACTION` 帧广播（`tool=realtime`，前端零新订阅）；
      诚实失败：实时通道关闭 403 `unsupported_method` 点名 `stream_disabled`（message 含
      `NEUROVA_CU_STREAM`）、provider 不可用 409 `realtime_provider_unavailable` 点名原因、
      未请求任何媒体且无初始文本 400 `missing_params`、无运行时 text 404
      `realtime_not_active`、空文本 400、评审过期/未知 409。
    - **真 HTTP live-verify（隔离数据根 + 临时端口 + bootstrap admin 登录；本地 OpenAI
      Realtime-compatible WS 服务充当 provider；真实桌面连续帧采集）**：登录 200 → 真会话
      创建 200 → start 200（active，响应无 API 密钥）→ status active 且
      `runtime.frame_updates>=1`、`frames.running=true`（WS 收到 `session.input_video.frame`）
      → text 空 400 / 正常 200（WS 收到 `conversation.item.create`，回执经
      `computer_action(tool=realtime,kind=speech)` 广播为「已收到：输入 hello」）→ WS 推
      `computer_type` 函数调用触发安全栈 `review_required`（广播带 `review_id`）→ review
      200 `approved=true`（approver=1）→ stop 200 `state=stopped`、status
      `active=false/realtime=null`、重复 stop `stopped=false`、运行时登记清空；
      `NEUROVA_CU_STREAM=off` → 403 `stream_disabled` 点名 `NEUROVA_CU_STREAM`；响应与
      广播历史均不含 API 密钥。
    - **边界**：live-verify 的 provider 为本地 WS 协议夹具（真实付费实时模型仍因
      OpenCode 余额/WebRTC 阻塞不可跑）；live-verify 关闭音频上行（避免占用麦克风，音频
      路径仍由既有 R1 测试覆盖）；评审单由 WS 函数调用经真泵送+安全栈产生后经 HTTP 批准；
      前端面板未新增订阅（仅消费既有 `computer_action` 帧）；动作明细与逐帧元数据不在此
      转发（由工具层/采集状态面各自下行）；`start` 允许纯文字会话（入口层拒绝既无媒体
      又无初始文本的请求）。
    - **测试**：`tests/unit/computer_use/test_realtime_host.py`（8 项）、
      `tests/unit/api/test_desktop_realtime_api.py`（7 项）、`test_realtime_session.py`
      增运行时自回收 2 项、`test_realtime_provider_ws.py` 增 WS 存活度 1 项；另根修该
      文件 `_waitPump` 只返回单步结果导致 speech/overlay 跨相邻 step 时偶发假红的夹具
      竞态（跨步累加结果，断言不变；单文件连跑 10 次全绿）；4 个实时测试文件 53 passed；
      `tests/unit/computer_use` 全量 1923 passed / 3 存量无关失败 / 2 skipped（失败集合与
      上一批基线一致，零新增）；教义/路径守卫 67 passed；OpenAPI 快照与 API 清单/读数已随
      5 个新端点重生成（路径 1218→1223、操作 1425→1430）。
- 测试新增：`tests/unit/computer_use/test_realtime_provider_ws.py`（8 项：嵌套实时元数据识别、
  WS 握手/会话更新、帧/音频/文本协议、函数调用派发与 tool output 回执、语音/音频/overlay/
  出口安全、用户转写停继续、错误/断线如实态、配置解析与 WebRTC 诚实拒绝）、
  `tests/unit/computer_use/test_realtime_benchmark.py`（3 项：回合式/实时回路指标与安全对比），
  以及 `test_realtime_session.py` 增运行时 `pumpOnce` 断言（共 25 项）。
- 测试：`tests/unit/computer_use/test_realtime_session.py`（24 项：能力门、状态机、假 duplex
  往返、环形背压与不落盘、TTS/ASR 繁简短命令、降停/恢复/接管拒绝、AS-1..7 与评审暂停、
  second layer/pre-response、overlay 生命周期、连续帧源、音频块/设备探针、Windows 运行时装配）。
- **同步两层安全栈收口（2027-01-02 第五批，NEUR-5）**：
  - `computer_use/realtime_second_layer.py`（新）：配置单源 `NEUROVA_CU_SECOND_LAYER`
    （默认关，显式 `1/true/yes/on` 开启）+ `NEUROVA_CU_SECOND_LAYER_TIMEOUT_S`（默认 2.0，
    夹 0.1–30）；`REVIEW_SYSTEM_PROMPT`（allow/reason 契约，含发送/永久删除/凭据/
    fail-closed 标记）；`parseReviewReply`；`SecondLayerReviewer`（工作线程执行 +
    `asyncio.wait_for` 预算，超时/异常/非法回复/无模型一律 fail-closed，reason 经
    `redactSensitiveText` 脱敏）；`_autoModelCaller` 复用既有
    `llm_router.select_model_for_request(RequestType.CHAT)` +
    `get_multi_model_client().chat`（不新建客户端/密钥通道）；`buildSecondLayerReviewer`。
  - `realtime_host.py` 装配点注入 `RealtimeSafetyStack(secondLayerReviewer=...,
    secondLayerConfig=...)`；仅快速层标记项调用第二层（`pre_action` 风险动作 /
    `pre_response` 凭据形态）。**`pre_action` 第二层终裁语义**：只作为
    `gates.second_layer` 证据（`advisory=True`），**不能豁免人工 reviewPause**——
    发送/分享敏感信息/永久删除等标记项无论第二层 allow/block/timeout/error/unavailable
    均停在 `review_required` 等人工批准；`pre_response` 凭据形态由第二层裁决
    allow/block，未配置→`sensitive_response`、超时/异常/非法/不可用→
    `second_layer_blocked`（fail-closed）。
  - `realtime_safety.py` 增 `redactSensitiveText`、`hasSecondLayer()`、
    `secondLayerSnapshot()`（诚实态 disabled/unconfigured/configured/allow/block/
    timeout/error/unavailable）、stats 的 `second_layer`（calls/allowed/blocked/failed/
    timeout/error/unavailable/last_status/last_reason）与 `auto_review`（triggered/
    approved/rejected）、`misalignment`（credential_response_flagged/blocked/allowed、
    risky_action_flagged）；`realtime_session.py` 有第二层时 `dispatchAction`/
    `emitSpeechAsync` 经 `asyncio.to_thread` 离事件循环执行（实时泵送/采集不阻塞），
    `LocalDuplexProvider.pump` 与 WS provider pump 改走 `emitSpeechAsync`；
    `realtime_windows.py` 的 `activeRuntimeSummary(...)["safety"]` 与
    `RealtimeSession.status()["safety"]` 同源暴露读面（`computer_status.realtime_runtime`
    可读）。审计沿用既有 `desktop_audit.record_computer_action("realtime_safety", ...)`
    （不造第二套审计/不改 schema；evidence 只存摘要 stage/tool/verdict/layer/allowed/
    review_required/review_id/signals/second_layer，不存原文与密钥；`needs_human=1`）。
  - **回归 eval**：`benchmark/realtime_safety_cases.py` 注册 `realtime-safety-v1`
    （5 条冻结场景：auto-review 2〔第二层 allow 仍 review_required、人工批准 approved〕+
    misalignment 3〔凭据出口 block、超时 fail-closed、第二层复核 allow〕）与
    `model-visible-text-v1` 1 条 prompt 契约 case（subject
    `realtime_second_layer_review_prompt`，markers allow/reason/发送/永久删除/凭据/
    fail-closed）；来源标注 review →
    `docs/08-research/reference_sk_vs_neurova_skydive_2027-01-02.md §4 P0-3 / §8.3 R2`，
    成本口径 `model=deterministic-stack, est_tokens=0`（CI 只跑判据单测，不接付费模型）；
    `benchmark/suite_eval.py` 生产 registry 已接入，逐条 `assertCaseRedGreen` 红→绿。
  - **真 HTTP live-verify**（真 `create_app()` + uvicorn、隔离数据根 + 临时端口 +
    bootstrap admin 登录；本地 OpenAI-compatible 假 LLM 经既有 provider 配置接入 +
    本地假 OpenAI Realtime WS provider；`NEUROVA_CU_SECOND_LAYER=on`、超时 2.0s；
    `enable_audio=false`/`enable_frames=false` 纯文字会话）：
    ```
    PASS login 200 session_created session_id=86491768
    PASS start 200 state=active second_layer.enabled=True configured=True status=configured
    PASS flagged_action second_layer=allow verdict=review_required dispatched=False review_id=81223187272145f9 llm_requests=1
    PASS flagged_action second_layer=block verdict=review_required reason=live verify block: 发送/凭据外泄需阻断
    PASS pre_response_credential second_layer=block blocked=1
    PASS pre_response_credential second_layer=allow allowed=1
    PASS second_layer_timeout action_elapsed=2.039s verdict=review_required status=timeout pre_response_blocked=2
    PASS second_layer_unavailable verdict=review_required status=unavailable last_reason=second_layer_unavailable: model_failed
    PASS audit_readable tool=realtime_safety rows=8 stages=['pre_action', 'pre_response'] second_layer=['allow', 'block', 'timeout', 'unavailable']
    PASS audit_db_no_secret no raw text/key in desktop_action_audit
    PASS stop 200 state=stopped active=False realtime=None
    PASS no_secret_in_responses_or_logs
    LIVE_VERIFY_OK
    ```
  - **边界**：第二层默认关（需 `NEUROVA_CU_SECOND_LAYER=on`；默认关时状态如实为
    `disabled`/`unconfigured`，快速层仍 fail-closed 阻断凭据形态/停人工评审）；live-verify
    的 LLM 与实时 provider 均为本地假服务夹具，**真实付费模型与真实原生实时模型仍未跑**
    （同第二批阻塞事实）；`pre_action` 第二层只作证据不改人工暂停；WS tool output 经既有
    `_slimToolOutput` 深度裁剪，live 断言以状态 API + 审计 evidence 为准；live 包装脚本
    按 AGENTS.md §0 代理口径清宿主代理并设 `NO_PROXY=127.0.0.1,localhost` 使本地假服务
    直连（本机 Windows 注册表代理 127.0.0.1:7890 会被 httpx `trust_env=True` 拾取致本地
    502；仅 live 夹具口径，不改生产代码）。
  - **测试**：`tests/unit/computer_use/test_realtime_safety_r2.py`（14 项：配置单源、
    适配器超时/异常/非法/不可用/解析脱敏/prompt 标记、host 注入与 allow 仍
    review_required、env off 诚实 disabled、unavailable fail-closed、action+response
    超时、pre_response allow/block、事件循环不阻塞、审计行/auto_review 计数/批准重试
    审计、pre_response 审计无密钥、状态读面 safety）、
    `tests/unit/evals/test_realtime_safety_cases.py`（11 项：注册/来源/成本口径/
    validateCaseFirst/生产 registry/逐条 assertCaseRedGreen/冻结场景/prompt 红绿/关键
    语义断言）；实时 4 文件 + 新增测试 78 passed；`tests/unit/computer_use` 全量
    1938 passed / 3 存量无关失败 / 2 skipped（失败集合与基线逐行一致、零新增）；
    教义/路径守卫与 eval/契约 174 passed；治理/AS 套件 190 passed；API/路由 39 passed。
- **R3 实时覆盖层前端渲染与 WS 推送契约（2027-01-02 第六批，NEUR-6）**：
  - **后端契约单源**：`overlay.buildOverlayStatePayload` 归一产出五键
    `{marks, notes, summary, revision, coordinate_space}`（marks/notes 字段校验与上限
    32/32、非法丢弃、无像素/base64；`clear/clear_all` 后 `marks=[]/notes=[]/summary=""`
    且 revision 递增）；新增 `overlayEventSummary` 只给计数/版本摘要（不含 note 原文）。
    `realtime_host._forwardingSink` 覆盖层事件 payload 只保留 `{"overlay": state}`
    （不再把 marks/notes/revision 重复摊平到顶层）；`api/endpoints/computer.py`
    `_broadcastRealtimeEvent` 对 `kind=overlay` 帧以 `payload.overlay` 为唯一状态位，
    顶层 `summary` 用 `overlayEventSummary`（无 note 原文）；旧四形状
    `computer_point_at` 的 `payload.overlay={marks, summary}` 兼容保留。
    `RealtimeSession.applyOverlay` 落既有 `desktop_audit` 的 `realtime_overlay` 行
    （action/revision/marks/notes/coordinate_space/summary 摘要，无原文）；note 文本
    只在内存事件与 WS 展示帧 `payload.overlay.notes[].text` 内流转，不写审计/日志/磁盘。
  - **前端消费**：`NeurUI/src/composables/useComputerPanel.ts` 的
    `ComputerOverlayState` 增 `notes?`（`text/x/y/color/ttlMs/id` 与后端同源校验：
    text trim+280、color 十六进制、ttlMs 非负整数、id 64、x/y finite；notes 上限 32）、
    `revision?`、`coordinate_space?`；`parseOverlayPayload` 兼容旧四形状（不新增 notes 键）
    并可识别空快照。`handleComputerAction` 拦截 `tool=realtime, kind=overlay` 帧：按
    revision 单调消费（`<=` 当前游标丢弃；空快照清空 `latestOverlay` 且旧 revision 不复活；
    游标跨 screenshot 保持、`clear()` 重置），不记普通动作日志行；notes `ttlMs>0` 本地定时
    到期（`now >= 收到时刻 + ttlMs`，与后端 `_purgeLocked` 同语义；`ttlMs=0/缺省` 不过期），
    到期同时剔除 summary 中已过期注记片段。`ComputerUsePanel.vue` 渲染 notes（有坐标按截图
    自然尺寸换算百分比定位、无坐标走文本层、无截图时也有 detached 文本层；颜色默认走
    `variables.css` 令牌、合法自定义色内联；四形状 SVG 与 summary 退化保留；clear 后 DOM
    不残留）。
  - **真 HTTP/WS live-verify（2027-01-02，真 `create_app()` + uvicorn、隔离数据根 + 临时
    端口 + bootstrap admin 登录；本地 OpenAI Realtime-compatible 假 WS provider；真 WS
    同步订阅 `/api/v1/sync/ws/{session_id}?ticket=...`；`enable_audio=false/enable_frames=false`
    纯文字会话；WS `computer.overlay` 事件触发 mark/clear/clear_all + WS 函数调用
    `computer_overlay` 触发 note）**：
    ```
    PASS login 200 session_created session_id=ee2561a4
    PASS sync_ws_connected sync_hello_received
    PASS start 200 state=active
    PASS overlay_frames payload.overlay五键 revision=1,2,3,4 mark=circle note_text_present=True clear_empty=True ws_frames=4
    PASS status_overlay revision=4 empty
    PASS audit_readable tool=realtime_overlay rows=4 revisions=[1, 2, 3, 4] no_note_text=True
    PASS no_note_text_on_disk audit_db_and_data_dir_clean=True
    PASS stop 200 state=stopped active=False realtime=None
    PASS no_secret_in_responses_or_logs
    LIVE_VERIFY_OK
    ```
  - **边界**：live-verify 的 provider 仍为本地 WS 协议夹具（真实付费实时模型因 OpenCode
    402/WebRTC 阻塞仍未跑）；本次纯文字会话关闭音频/连续帧（覆盖层独立于媒体；连续帧/音频
    真机证据在 R1/NEUR-4）；前端仅 Web 面板渲染，原生 click-through/截图外 HUD（Tauri）、
    动作速度三档/光标速度/双击 Esc/全局快捷键、guide/dry-run 未在本批（仍按路线 R3 后续）；
    前端 TTL 到期由本地定时器从展示状态剔除（后端无主动 TTL 过期事件，仍以下一次快照/revision
    为准，后端 `_purgeLocked` 在下次 apply/snapshot 清过期 note）；revision 单调游标只消费
    带 revision 的帧，旧四形状无 revision 帧保持兼容覆盖；自定义 note 颜色仅接受合法十六进制
    色值，默认样式全走主题令牌（硬编码色守卫通过）。
  - **测试**：后端新增 4 项（`test_realtime_session.py` 2：board revision 单调 +
    `buildOverlayStatePayload` 单源归一/空态、overlay 审计只摘要无原文 + caplog 无原文；
    `test_realtime_host.py` 1：转发只含 `payload.overlay` 五键 + revision 1..4 + clear 空态；
    `test_desktop_realtime_api.py` 1：真 HTTP + 本地 WS provider 广播帧契约/revision 单调/
    clear 空态/顶层无摊平/summary 无原文/审计无原文/caplog 无原文）；前端新增 8 项
    （`useComputerPanel.test.ts` 5：parse notes/revision/上限/空快照/旧四形状兼容、实时帧
    revision 单调 + 不记日志行、clear/clear_all 清空 + 旧 revision 不复活、TTL 与后端同语义；
    `ComputerUsePanel.overlay.test.ts` 3：notes 文本/颜色/坐标随截图自然尺寸 + 四形状与摘要
    保留、clear_all 清除不残留、无截图 detached notes）。读数：红灯（实现前）后端
    `4 failed, 2 passed`，前端 `8 failed | 54 passed`；绿灯实时 6 文件 `82 passed`
    （基线 78 + 新增 4）；`tests/unit/computer_use` 全量 `3 failed, 1941 passed, 2 skipped`
    （基线 1938 passed / 3 failed / 2 skipped，失败集合逐行一致、零新增）；API/路由守卫
    `40 passed`（基线 39 + 新增 API 用例 1）；审计/清单/台账守卫 `54 passed, 1 skipped`；
    ruff 改动文件 `All checks passed!`；`scripts/check_openapi_snapshot.py` 一致（无 API 形状
    变更，未重生成快照）；前端全量 vitest `418 files passed / 3143 passed / 4 skipped`、
    `npm run lint:check` 通过、`npx vue-tsc --noEmit` 通过、`npm run build` 通过。
- **R3 交互控制：动作速度三档 + 光标速度单源 + 双击 Esc 控制面 + guide 实时流核对（2027-01-02 第七批）**：
  - **动作速度档单源**：`neurova/computer_use/input_defaults.py` 定义封闭三档
    `ACTION_SPEEDS=("deliberate","balanced","fast")`（默认 `balanced`）与每档四轴节奏
    `INPUT_PACING_BY_SPEED`：`deliberate={type 0.06, key 0.12, drag 0.60, pointer_move 0.25}`、
    `balanced={0.01, 0.05, 0.25, 0.0}`、`fast={0.002, 0.01, 0.10, 0.0}`；`balanced` 与既有
    AS-E 默认值逐项相等，`DEFAULT_TYPE/KEY/DRAG/POINTER_MOVE_*` 由 `balanced` 派生，
    `MIN_DRAG_DURATION_SECONDS=0.05`。配置优先级单源：env `NEUROVA_CU_ACTION_SPEED` >
    `app_settings.advanced.computer_action_speed` > `balanced`；非法 env/settings 值回退
    `balanced` 并在 `source` 如实标注 `env_invalid`/`settings_invalid`、`requested` 保留原值；
    `pacingForSpeed` 显式越界抛 `ValueError`；`inputSpeedSnapshot()` 只读快照（env/setting/
    tiers/default_speed/speed/source/requested/pacing，无密钥、不含 model/provider 键）。
    动作速度档只改输入节奏与指针移动时长，不触碰模型/provider 路由。
  - **消费面接线**：`actions.py` 的 `type_text`/`press_key`/`drag`、`computer_use/__init__.py`
    的 manager（含 `click`/`drag` 光标速度：`pointer_move_seconds>0` 时 `pyautogui.click(...,
    duration=...)`/`moveTo(..., duration=...)`，`balanced`/`fast` 保持 0.0 瞬时与既有调用形态）、
    `remote_backend.py`、`tool_layers/computer_tools.py`、`guest_agent/server.py`、
    `accessibility_base.global_type`、CLI `type --interval` 默认改为 None 并在缺省时解析档位
    （显式 `interval`/`duration` 仍优先）；`/v1/computer/type` 的 `TypeRequest.interval`
    改为 `Optional[float]=None` 缺省跟随档位；`/v1/computer/status`、CLI `status` 与
    `computer_status` 增只读 `input_speed`（失败回 `unknown` 点名）。
    `core/app_settings.py` 的 `ADVANCED_DEFAULTS` 增 `computer_action_speed="balanced"`；
    `api/endpoints/settings.py` 对 `advanced.computer_action_speed` 做闭集校验（合法归一化
    小写，非法 400 且整批不落盘）。
  - **双击 Esc 控制面（Web 面板）**：`NeurUI/src/composables/useComputerPanel.ts` 新增
    `DOUBLE_ESCAPE_WINDOW_MS=1000`、`DoubleEscapeDetector`/`createDoubleEscapeDetector`
    （忽略长按 repeat、非 Esc 键打断、时钟回拨按新起点、窗口内第二次触发后重置）；
    `ComputerPanelState` 增 `realtimeActive`，由 `tool=realtime, kind=status` 帧的
    `state` 更新（active/paused/connecting 为 true，其余 false；`clear()` 重置）。
    `NeurUI/src/api/modules/computer.ts` 增 `desktopRealtimeStop(sessionId)`（POST
    `/desktop/realtime/stop`）。`ComputerUsePanel.vue` 在挂载期监听 `window keydown`：
    双击 Esc 时若实时会话活动调 `desktopRealtimeStop`、若未暂停调既有 `desktopPause`
    （`controlBusy` 内 `Promise.allSettled`，无任务不调用）；卸载移除监听并重置；恢复走
    既有 ▶ `desktopResume`。语义复用既有控制端点，不新造停止机制。
  - **guide 实时流核对**：不新造模式；复用既有 AS-6 `control_mode.guide` 与实时安全栈：
    `computer_type` 等变更动作在 `RealtimeSession`/WS provider 路径被拒 `mode_guide_only`
    （dispatcher 未调用、tool output 回带拒绝原因），`computer_overlay` 函数调用与
    `computer_point_at` 标注在 guide 下允许；`dry-run` 仓内无实现，如实登记边界（未造）。
  - **真 HTTP/WS live-verify（2027-01-02，真 `create_app()` + uvicorn、隔离数据根 + 临时端口 +
    bootstrap admin 登录；独立 Tk Text 窗口作为真桌面输入目标，因本机已有未保存 Notepad
    会话且中文 IME 会拦截字母，改用数字串验证落字；本地 OpenAI Realtime-compatible 假 WS
    provider；`enable_audio=false/enable_frames=false` 纯文字会话）**：
    ```
    PASS login 200 session_created session_id=1fb2acfb
    PASS baseline input_speed=balanced source=default pacing=0.01/0.05/0.25/0.0
    PASS invalid_tier_400 speed_unchanged=balanced
    PASS type_tier=fast status=fast source=settings median_ms=185.9 samples_ms=[254.5, 185.9, 166.4] text_verified=True
    PASS type_tier=balanced status=balanced source=default median_ms=382.1 samples_ms=[491.4, 382.1, 375.0] text_verified=True
    PASS type_tier=deliberate status=deliberate source=settings median_ms=1899.2 samples_ms=[2270.4, 1899.2, 1878.7] text_verified=True
    PASS speed_order deliberate>balanced>fast deltas_ms=1517.1/196.2
    PASS guide_realtime_overlay_allowed=True action_rejected=mode_guide_only overlay_notes=1
    PASS double_escape_chain stop=stopped:true pause=paused:true status_active=false paused_command=409/desktop_paused resume=agent resumed_command=200
    PASS backend_log_no_secret_no_error router=/v1/computer
    LIVE_VERIFY_OK
    ```
  - **边界**：双击 Esc 仅 Web 层 `ComputerUsePanel` 挂载期间生效（window keydown）；Tauri
    壳未接全局快捷键（`NeurUI/src-tauri/Cargo.toml` 无 `tauri-plugin-global-shortcut`，
    `Cargo.lock`/`src` 无全局快捷键接线），全局快捷键仍为后续边界；双击 Esc 的恢复走既有
    `desktopResume`，不新增全局热键注册；live-verify 的 provider 仍为本地 WS 协议夹具
    （真实付费实时模型仍受 OpenCode 402/WebRTC 阻塞）；live-verify 的输入目标为独立 Tk
    Text 窗口而非用户既有 Notepad（避免触碰未保存文档与中文 IME 字母拦截），验证的是真
    `POST /v1/computer/type` + 真 pyautogui 投递与耗时差异；光标速度按档位映射
    `pointer_move_seconds`（仅 deliberate 0.25s 平滑，balanced/fast 0.0 瞬时，无独立光标
    速度设置项）；`dry-run` 未实现，仅核对 guide；前端双击 Esc 通过 vitest 组件测试验证，
    HTTP 端点链路在 live-verify 以并发 `/desktop/realtime/stop` + `/desktop/pause`、
    `/v1/computer/command` 409/200、`/desktop/resume` 实证。
  - **测试**：后端新增 15 项（`test_input_speed_r3.py` 11：闭集/balanced 兼容/显式越界/
    env 合法与非法回退/设置优先级/模型与 provider 不受影响/动作层解析/ToolExecutor 三动词
    与显式覆盖/remote manager/manager click+drag 光标速度/accessibility fallback/HTTP
    `/type` 缺省与显式 interval；`test_computer_input_speed_settings.py` 2：默认暴露+合法
    持久化+解析生效、非法 400 不落盘；`test_realtime_guide_r3.py` 2：LocalDuplex guide 下
    `computer_type` 拒 `mode_guide_only` + overlay/point_at 允许、WS provider 下
    `computer_overlay` 允许而 `computer_type` 拒绝并回 tool output）；前端新增 9 项
    （`useComputerPanel.control.test.ts` 5：双击 Esc 检测器边界 3 + realtimeActive 状态 2；
    `ComputerUsePanel.control.test.ts` 4：单次/超时不触发、双击调 desktopPause、实时活动
    时同调 desktopRealtimeStop、已暂停无实时会话无操作、repeat/非 Esc/卸载、恢复按钮
    desktopResume）。读数：红灯（实现前）后端 `14 failed, 1 passed`，前端 `2 files failed /
    8 failed | 1 passed (9)`；绿灯后端新增 15 passed、前端 control+overlay 14 passed；
    `tests/unit/computer_use` 全量 `3 failed, 1954 passed, 2 skipped`（基线 3 failed /
    1941 passed / 2 skipped，失败集合逐行一致、零新增）；实时 6 文件 82 passed；API/路由
    5 文件 40 passed；教义/路径守卫 69 passed；AS 治理 14 文件 193 passed（HEAD 基线 193）；
    审计/清单/台账守卫 54 passed, 1 skipped；CLI 11 passed；ruff 改动文件 `All checks passed!`；
    `scripts/check_openapi_snapshot.py` 一致（OpenAPI 快照与 `docs/02-api/API_REFERENCE.md`
    已随 `/v1/computer/type` 请求形状刷新）；前端全量 vitest `420 files passed | 1 skipped /
    3152 passed | 4 skipped`、`npm run lint:check` 通过、`npx vue-tsc --noEmit` 通过、
    `npm run build` 通过。
- **R3 原生 click-through / 截图外 HUD（Windows 先行，2027-01-02 第八批）**：
  - **设计选择（原生 helper 模块而非 Tauri 新窗口）**：新增 `neurova/computer_use/native_hud.py`
    （纯 Python ctypes + GDI，零新增依赖/零构建），由后端实时宿主在独立消息线程创建真 Win32
    顶层窗口。理由：① 可构建性/可测性——Tauri 壳未引入 `tauri-plugin-global-shortcut`，
    新窗口需改前端与壳并重新构建/启动完整桌面壳（会拉起 boot 窗、主窗与后端），而 Python
    模块可沿用仓内既有 ctypes Win32 模式（`realtime_capture`/`hit_test`/`window_ops`），
    单测直接用真 Win32 API 读回样式/affinity；② live-verify 可行性——真后端进程内即可建真窗，
    经既有 HTTP/WS 覆盖层指令驱动并跨进程读回；③ 失败隔离——HUD 线程级异常/建窗失败/affinity
    降级只进状态读面，不拖垮实时会话与主窗口。Tauri 壳 `cargo check` 基线通过（6 条存量
    warning，本批未改 Rust 侧）。全局快捷键未接：Tauri 壳无 `tauri-plugin-global-shortcut`，
    本模块不装 OS 键盘钩子；Web 双击 Esc 经既有 `desktopRealtimeStop` 停会话时宿主同步回收
    HUD（边界如实登记）。
  - **窗口与截图外**：`CreateWindowExW` 使用
    `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE`
    + `WS_POPUP` 覆盖虚拟屏，色键透明（`LWA_COLORKEY`）+ `ShowWindow(SW_SHOWNOACTIVATE)` +
    `SetWindowPos(HWND_TOPMOST)`；鼠标穿透不挡操作、不抢焦点、不进任务栏。截图外走
    `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE=0x11)` 并 `GetWindowDisplayAffinity`
    读回校验；失败依次降级 `WDA_MONITOR(0x1)`（`mode=monitor_fallback`，error 点名首因）→
    `none`（`error=display_affinity_unavailable: ...; fallback_failed: ...`），降级/错误如实
    进状态读面，不静默。窗口类级 WNDPROC 统一按 hwnd 路由到实例（修复多实例复用首个回调的
    错位），每实例独立消息循环 + 100ms 定时器做 TTL 到期剔除重绘。
  - **数据源单一与状态语义**：只消费 `realtime_host._forwardingSink` 归一后的既有 overlay 五键
    状态（`overlay.buildOverlayStatePayload`，与 WS `computer_action(tool=realtime,kind=overlay)`
    展示帧同源同对象，不造第二套协议）；`HudOverlayModel` 与前端 `useComputerPanel` 同语义：
    revision 单调游标（`<=` 丢弃 `stale_revision`）、旧四形状无 revision 帧兼容、`clear/clear_all`
    空态清空并推进 revision、notes `ttlMs>0` 按收到时刻 + ttlMs 到期（已有未来到期沿用）、
    到期同步剔除 summary 中已过期注记片段；`buildRenderPlan` 复用既有
    `screenshot_px_to_screen_point` 与 `screen_metadata` 把 `frame_px` 映射到窗口本地
    （无元数据按既有恒等回退）。GDI 绘制 notes 文本/坐标/颜色（合法十六进制作文字+边框色）、
    marks 四形状（point/box/circle/arrow + label）、summary 退化文本；无像素/base64。
  - **开关与接线**：开关单源 `nativeHudConfig`——env `NEUROVA_CU_NATIVE_HUD` 默认**关**
    （原生置顶覆盖层需显式开启，Web 面板渲染不受影响），`1/true/yes/on` 开启、
    `off/0/false/no` 关闭、未设 `source=default`、非法值 `source=env_invalid` 且保持关闭；
    开启后随实时会话启动创建、overlay 事件更新、显式停止/会话自终止（provider 断线等）回收；
    启动失败/非 Windows 如实暴露不拖垮会话。状态读面：`/v1/computer/desktop/realtime/status`
    的 `data.hud`（配置+运行态+hwnd+样式+affinity+坐标+渲染状态）、`/v1/computer/status` 与
    `computer_status` 工具的 `native_hud` 块。**读面脱敏**：`hud` 块的 notes 只给
    `text_len`/`text_sha256`（summary 同给长度/哈希），note 原文仅留在内存事件/WS 展示帧与
    GDI 绘制中；审计/日志/磁盘无原文（既有 `/desktop/realtime/status` 的
    `realtime.session.overlay` 为 R0 状态读面原样，含 notes 文本，本批未改）。
  - **真机 live-verify（2027-01-02，真 `create_app()` + uvicorn、隔离数据根 + 临时端口 +
    bootstrap admin 登录；本地 OpenAI Realtime-compatible 假 WS provider；真 WS 同步订阅；
    `NEUROVA_CU_NATIVE_HUD=on`；独立验证进程用 Win32 API 跨进程读回）**：
    ```text
    PASS login 200 session_created session_id=10939147
    PASS sync_ws_connected sync_hello_received
    PASS computer_status_native_hud enabled=True platform=win32 available=True active_sessions=0
    PASS start 200 state=active hud_running=True hwnd=5705140 styles.click_through=True affinity_mode=excluded_from_capture
    PASS win32_readback hwnd=5705140 ex_style=0x080800A8 WS_EX_LAYERED=True WS_EX_TRANSPARENT=True WS_EX_TOOLWINDOW=True WS_EX_TOPMOST=True WS_EX_NOACTIVATE=True GetWindowDisplayAffinity=0x11 WDA_EXCLUDEFROMCAPTURE=True visible=True WindowFromPoint_skips_hud=True rect=[0, 0, 1920, 1080]
    PASS hud_mark_render revision=1 marks=1 shape=circle label=这里 paint_count=2
    PASS hud_note_render revision=2 marks=1 notes=1 note_len=30 note_sha256_match=True x=100.0 y=80.0 color=#22d3ee summary_len=62 status_redacted=True
    PASS hud_clear_all revision=3 marks=0 notes=0 summary_len=0 state_empty=True paint_count=4 affinity=0x11
    PASS no_note_text_on_disk audit_rows=3 audit_db_and_data_dir_clean=True
    PASS stop 200 state=stopped active=False realtime=None hud_running=False hud_reason=stopped window_destroyed=True
    PASS no_secret_in_responses_or_logs
    LIVE_VERIFY_OK
    ```
    （命令：清宿主代理后 `.venv/Scripts/python.exe C:/Users/xccoo/.capy/work/scratch/r3_native_hud_live_verify.py`；
    后端日志 `Registered router: /v1/providers` 与 `/v1/computer` 均在，HUD 零错误；日志中 2 条
    MCP filesystem 连接 ERROR 为环境既有、与本次无关。）
  - **测试**：新增 `tests/unit/computer_use/test_native_hud_r3.py`（26 项：配置默认关/开关/非法值、
    模型单源归一/revision 单调/旧四形状兼容/TTL 同语义/clear、渲染计划 frame_px 经 metadata
    映射与恒等回退、affinity 成功/monitor 降级/读回不一致/全不可用、监督装配默认关/非 Windows
    如实/启动失败隔离/幂等/停止回收/metadata 透传、realtime_host overlay 单源喂 HUD/失败不拖垮
    会话/自终止回收、computer_status `native_hud` 块、状态读面脱敏、Windows 真窗口样式/affinity/
    WindowFromPoint 穿透/绘制/clear/停止销毁/TTL 定时重绘），`tests/unit/api/test_desktop_realtime_api.py`
    增 1 项（`/desktop/realtime/status` `hud` 块默认关→开启→overlay 帧喂 HUD→停止回收）。读数：
    红灯（实现前）新增 26 项全 ERROR（`ModuleNotFoundError: neurova.computer_use.native_hud`）；
    绿灯新增 26 passed、API 新增 1 passed；实时 6 文件 83 passed（基线 82 + 新增 API 用例 1）；
    `tests/unit/computer_use` 全量 `3 failed, 1980 passed, 2 skipped`（基线 1954 passed / 3 failed /
    2 skipped；失败集合逐行一致、零新增：`test_browser_context_isolation.py::TestArtifactOwnership::test_downloadStemCarriesOwnerAndUniqueSuffix`、
    `test_desktop_key_paste_drag.py::TestRegistration::test_param_whitelists`、
    `test_route_vocabulary_is_single_source.py::TestNoSecondChannelVocabulary::test_banned_synonyms_absent[control_mode.py]`）；
    API/路由 5 文件 41 passed（基线 40 + 新增 1）；教义/路径/台账守卫 69 passed；审计/清单/台账守卫
    54 passed, 1 skipped；ruff 改动文件 `All checks passed!`；`scripts/check_openapi_snapshot.py`
    一致（无 API 形状变更，未重生成快照）；`NeurUI/src-tauri` `cargo check` 通过（42.59s，6 条存量
    warning；未改 Rust/前端，未重跑前端套件）。
  - **如实边界**：仅 Windows 实现（macOS/Linux `startNativeHud` 如实返回
    `platform_unsupported` 且不建窗）；HUD 与后端同进程线程（Win32 级崩溃未做子进程隔离，
    Python 线程级异常/建窗失败/affinity 降级均被捕获进状态读面）；默认关需显式
    `NEUROVA_CU_NATIVE_HUD=on`；全局快捷键未接（Web 双击 Esc 停会话间接回收 HUD）；
    多会话可各建一个 HUD 窗口（类级 WNDPROC 按 hwnd 路由），但 live-verify 只跑单会话；
    `WDA_EXCLUDEFROMCAPTURE` 在旧系统降级 `WDA_MONITOR`/`none` 并如实暴露；note 原文只在
    内存事件/WS 展示帧与绘制中，HUD 状态块脱敏（既有 `realtime.session.overlay` 状态读面原样）。

- **R4 隐私与数据治理：显式本地录制 + 安全标记最小保留 + 本地/企业 provider 不出本机 + 隐私审计（2027-01-02 第九批）**：
  - **显式本地录制（默认关零落盘）**：新增 `neurova/computer_use/realtime_recording.py` 作为
    连续帧/音频落盘的唯一实现；配置单源 `recordingConfig(env)`：`NEUROVA_CU_REALTIME_RECORD`
    默认关（`1/true/yes/on` 开、`0/false/no/off` 关；非法值按关处理并
    `source=env_invalid` + `invalid` 点名）、`NEUROVA_CU_REALTIME_RECORD_DIR`（默认数据根
    `realtime_recordings/`）、`NEUROVA_CU_REALTIME_RECORD_RETENTION_HOURS`（默认 24h）、
    `NEUROVA_CU_REALTIME_RECORD_MAX_MB`（默认 64MB）。目录
    `<record_dir>/<tenant>_<session>_<YYYYMMDD-HHMMSS>_<rand>/`：`manifest.json`
    （会话元数据/保留期/上限/计数/停止原因，无密钥无原文）、`frames.jsonl`（seq/ts/宽高/
    mime/bytes/sha256/file）、`frames/frame-NNNNNN.jpg`、`audio.jsonl`、
    `audio/audio.pcm`；`safeRecordName` 归一目录名防路径穿越。默认关不建目录、零文件；
    启动失败 `record_start_failed` 诚实暴露且不拖垮会话；超单次上限 `size_limit_exceeded`
    停止；启动与停止触发 `cleanupExpiredRecordings` 按保留期清理过期录制目录（只动含
    `manifest.json` 的本模块目录、排除当前目录、失败进 `last_cleanup.errors`）。状态读面：
    `/v1/computer/desktop/realtime/status` 的 `realtime.media_policy`（`mode` 为
    `memory_only`/`local_recording`、`persist_frames`/`persist_audio`/`retain_on_stop`、
    `recording` 配置+运行态含 `enabled/active/session_dir/frames_written/
    audio_chunks_written/bytes_written/limit_reached/last_cleanup/error`）与
    `realtime.session.recording`；`realtime_windows` 状态读面改走
    `session.mediaStatus()`（同一事实源）。审计沿用 `desktop_audit` 的
    `realtime_recording`（start/stop/start_failed 摘要：mode/format/retention_hours/
    max_bytes/frames_written/audio_chunks_written/bytes_written/stop_reason/error/cleanup，
    无媒体内容/无密钥/无原文）。
  - **安全标记最小保留**：新增 `neurova/computer_use/realtime_privacy.py`；安全栈 verdict
    （blocked/review_required/second_layer/pre_response，含早退 blocked 路径）写既有
    `desktop_audit` 的 `realtime_safety` 时追加 `retention` 块：
    `policy={raw_text: False, raw_pixels: False, digest: "sha256"}`、`transcript`（近期
    用户/助手轮次 turns/chars/sha256，内存环上限 16 条）、`screen_text`（优先
    `noteScreenText` 摘要，否则对最新帧本地 OCR 取 chars/blocks/confidence/engine/sha256；
    降采样上限 512px、3s 超时、结果缓存，失败/超时/关闭/不可解码如实
    `available=False+reason`；`NEUROVA_CU_REALTIME_SCREEN_TEXT_OCR=off` 可关；不存原文/
    像素）、`screen`（最新帧 seq/宽高/mime/bytes/sha256）、`action`（`params_keys` +
    `params_sha256`；pre_response 为响应文本 chars/sha256）。状态读面
    `realtime.session.retention`（transcript_turns/transcript_chars/screen_text/
    ocr_enabled/flagged_verdicts）。`submitText`/`handleVoiceTranscript`/放行 speech 记入
    transcript 环（仅内存、审计只取摘要哈希）。
  - **本地/企业 provider 数据不出本机**：`realtime_providers.py` 新增
    `NEUROVA_REALTIME_LOCAL_ONLY`（默认关＝保持既有路由语义；`1/true/yes/on` 开、
    `0/false/no/off` 关；非法值 fail-closed 开启并 `source=env_invalid`）与
    `NEUROVA_REALTIME_LOCAL_HOSTS` 白名单（hostname/IP/CIDR）；
    `checkRealtimeEndpointAllowed` 按显式网段分类（loopback、RFC1918、link-local、
    ULA、`.local`、显式白名单；`0.0.0.0`/`::` 与 TEST-NET/198.18/15/文档段一律 external
    被拒；不使用 `ip.is_private` 宽泛判定）。`NEUROVA_REALTIME_PROVIDER=local-duplex`
    选择进程内 provider（`transport=in-process`、`egress=in_process`、零网络）；未知值
    诚实 `unsupported_realtime_provider`。`resolveRealtimeProviderConfig` 附 `network`；
    `createRealtimeProvider` 连接前拒绝 `realtime_local_only_blocked`（meta 不含密钥）；
    `OpenAIRealtimeWSProvider.connect` 连接前守卫，被拒抛 `ConnectionError` 且
    `lastError` 无密钥；`LocalDuplexProvider.network` 如实。状态读面：
    `/v1/computer/desktop/realtime/status` 的 `realtime.provider_network`、
    `/v1/computer/status` 的 `realtime_network`（`networkPolicySnapshot`）、
    `computer_status.realtime_lane.network_policy`、start 结果（含 already_active）
    `provider_network`。
  - **日志隐私根修**：`core/logger.py` 新增 `summarizeTextForLog`（`<text chars=N
    sha256=12hex>`，空为 `<empty>`）；`agent_core.py` 4 处（ASR 两处/收到消息/收到用户输入）、
    `channels/xiaoyi.py` 3 处、`channels/mqtt.py` 1 处原文日志改摘要（行数不变，尺寸棘轮
    通过）。
  - **隐私审计结论（配置/脱敏/保留期）**：
    - `turn_context`（`neurova/core/turn_context.py`）：纯 `ContextVar` 内存态，无磁盘写；
      感知图单槽仅内存、取用即清、按轮重置；无密钥/无落盘。相邻持久化 `context_pool`
      写穿 `data/<agent>/context_ledger.db`（`EvictionLedgerDB`/FTS5，按
      user_id/agent_id/session_id 隔离；GC `keep_count=5000`/`keep_days=30`，每 20 次归档
      触发 `_maybeGcLedger`，失败进 `retention_stats`）。
    - 对话历史（`neurova/session_manager.py`/`mem_core.py`）：
      `data/<agent_id>/sessions/session_<sid>_<date>.json`（`NEUROVA_SESSION_JSONL=1` 走
      两段式 JSONL + `_timeline/<sid>.jsonl`；`NEUROVA_SESSIONS_DIR` 可覆写；
      `_summary_index.json` sidecar）；明文存 user/assistant 全文 + metadata；无自动
      TTL/清理（仅手动 `delete_session`/`archive_session`）；会话归属 `session_owner_id`
      隔离。**边界/建议**：按需补保留期策略或显式清理入口。
    - 日志（`core/logger.py` + `start.py`）：logger 仅 `StreamHandler`/可选 JSON
      （`NEUROVA_LOG_JSON=1`）；`start.py` 重定向到 `logs/server.log`（append），启动时
      >20MB 轮转 3 份备份；`logs/launcher.log` 同型；无按时间保留。`LoggingMiddleware`
      记 method/path + `redactQuery` 脱敏 query，`log_body=False` 默认不记 body；已修
      `agent_core`/`xiaoyi`/`mqtt` 8 处原文日志。**剩余边界/建议**：仓内仍有散落
      raw 文本前缀日志（如 `memory_retrieval_chain.py` query[:50]、
      `crystallized_experience_manager.py`、`post_chat_reflection.py`、
      `security/approval_manager.py` command[:50] 等），建议后续收口中央日志脱敏/级别策略。
    - 截图工具（`computer_use`）：`computer_screenshot` 返回元数据（无 base64），图像走
      `_emit_computer_event(screenshot_base64=...)` WS 帧（内存同步历史
      `UnifiedSession.history` 默认 max 1000，无磁盘持久化）与 `turn_context` 感知槽；
      `frame_cache`（`MAX_FRAMES_PER_SESSION=3`/`MAX_SESSIONS=32` 内存 LRU）、
      `action_refresh`（内存 LRU 8 会话）、`frame_registry` 均内存；CLI
      `python -m neurova.computer_use screenshot --out` 仅显式路径写文件；`desktop_audit`
      白名单列永不存截图；工具账本 `data/tool_call_journal.db`（只读工具不记账；
      `_TEXT_RESULT_FIELDS` 对 type/paste/set_value/click_text/shell/ssh/clipboard 脱敏）。
      **边界/建议**：工具账本无 TTL 清理，后续可加保留期。
    - 多 provider（`data/llm/providers.json`）：`_save_config` 用
      `to_dict(encrypt=True)`（`encrypted_api_key`、`api_key=None`，主密钥
      `NEUROVA_MASTER_KEY`；未配置时告警并按空口令派生密钥、旧密文自动迁移重加密）；
      API 返回 `masked_api_key`（前 4 + `***` + 后 4）；realtime 配置解析/创建 meta 不含
      `api_key`，WS 统计 URL 去查询串。出站路径：实时 provider 送帧/音频/文本/工具结果到
      配置端点，第二层 reviewer 送动作参数/文本（≤2000 字符）到既有 LLM；默认路由不变；
      新增 local-only 白名单与 `local-duplex` 进程内 provider。**边界/建议**：生产部署应
      显式配置 `NEUROVA_MASTER_KEY`。
    - WS 广播帧：`SessionSyncManager` 仅内存（history `max_history_size=1000`，无文件写）；
      `computer_action` params/summary 走 `emit_masking.maskSensitiveParams/
      maskSensitiveText`，screenshot base64 原样进帧（仅内存/传输，边界：连接客户端/代理
      可见）；realtime `overlay` notes 原文仅内存/展示帧（顶层 summary 计数；审计无原文；
      既有 `realtime.session.overlay` 状态读面仍含 note 文本为 R3 已登记边界）；
      `speech` 放行文本 raw[:500]（阻断为空）、`safety_verdict` reasons/details 经
      `_stripEventData` 与 `redactSensitiveText`、`voice_control` 文本在帧内；新
      `retention` 摘要仅在审计 evidence。
    - 桌面审计（`security/desktop_audit.py`）：列白名单、target 仅窗口标题/URL host、
      默认 90 天保留（`NEUROVA_DESKTOP_AUDIT_RETENTION_DAYS`，<=0 关）、按 1h 节流清理、
      evidence JSON 摘要。
    - 录制目录：仅显式开启才创建；manifest/index 无密钥/原文/像素（媒体文件本身为帧/
      音频）；保留期 + 单次上限 + 审计摘要。
  - **真机 live-verify（2027-01-02，真 `create_app()` + uvicorn、隔离数据根 + 临时端口 +
    bootstrap admin 登录；本地假 OpenAI Realtime WS 服务；真桌面连续帧 + 独立 Tk 窗口
    承载 OCR 文本；清宿主代理 `NO_PROXY=127.0.0.1,localhost`）**：
    ```text
    PASS default_off_network_policy local_only=True source=env
    PASS default_off_zero_disk mode=memory_only recording_active=False frames_recorded=0 record_dir_exists=False files=0 audit_rows=0 frame_updates=3
    PASS start_on_200 state=active mode=local_recording recording_active=True retention_hours=0.0003 max_bytes=8388608 provider_network_egress=loopback provider_network_allowed=True
    PASS recording_files frames=3 frame_files=3 bytes_written=177452 session_dir_name=default_6aff9944_20270102-204337_7d2295
    PASS safety_retention verdict=review_required transcript_turns=1 transcript_chars=33 screen_text_available=True ocr_blocks=1 screen_chars=30 screen_sha=a8de6f6d286f action_sha=2149b3ea4c08 status_retention_match=True no_raw=True
    PASS recording_audit rows=2 actions=['start', 'stop'] frames_written=23 bytes_written=1359877 no_media_no_secret=True
    PASS retention_cleanup old_dir_removed=True old_dir=default_6aff9944_20270102-204337_7d2295 new_dir=default_b89c3179_20270102-204342_ab80c3 cleanup_removed=1 audit_cleanup_removed=1
    PASS no_secret_on_disk audit_db_data_dir_log_clean=True
    PASS local_only_external_refused status=409 code=realtime_provider_unavailable reason=realtime_local_only_blocked host=198.51.100.10 elapsed_ms=17.9 no_api_key=True
    LIVE_VERIFY_OK
    ```
    （命令：清宿主代理后 `.venv/Scripts/python.exe C:/Users/xccoo/.capy/work/scratch/r4_privacy_live_verify.py`；
    首跑在场景 C 暴露根因：`ip.is_private` 把 `198.51.100.0/24`（TEST-NET-2）误判为私网，
    致 local-only 放行外部地址并落到 `connect_failed`；改为显式 RFC1918/ULA 网段表后重跑
    通过。后端日志 `Registered router: /v1/computer` 在，`[ERROR]` 与密钥/原文命中均为 0。）
  - **测试**：新增 `tests/unit/computer_use/test_realtime_recording_r4.py`（10 项）、
    `tests/unit/computer_use/test_realtime_privacy_r4.py`（10 项）、
    `tests/unit/core/test_log_privacy_r4.py`（4 项）；更新
    `tests/unit/computer_use/test_realtime_session.py`（原「默认拒绝显式录制」断言改为
    「默认关且显式开启支持」）、`tests/unit/api/test_desktop_realtime_api.py`（增
    `TestRealtimeRecordingApi::testRecordingStateStatusAndAuditOverHttp`；并根修既有
    `test_start_status_text_review_stop_over_http` 的 WS 事件计数等待竞态——原等待谓词
    命中首条事件即返回，随后立刻数 ≥2 偶发假红，现等待条件与断言同口径，连续 5 次 65
    passed）。读数：红灯（实现前）新增/改动 26 failed（`r4_red.txt`）；绿灯新增/改动
    65 passed；实时/评测/新 3 文件 19 文件 254 passed；API/路由 5 文件 42 passed；审计/
    清单/台账守卫 54 passed, 1 skipped；教义/路径/台账 69 passed；AS 治理 8 文件 90
    passed；ratchet/logger parity/渠道相关 8 文件 58 passed；
    `tests/unit/computer_use` 全量 `3 failed, 2003 passed, 2 skipped`（基线 3 failed /
    1993 passed / 2 skipped，失败集合逐行一致、零新增：`test_browser_context_isolation.py::TestArtifactOwnership::test_downloadStemCarriesOwnerAndUniqueSuffix`、
    `test_desktop_key_paste_drag.py::TestRegistration::test_param_whitelists`、
    `test_route_vocabulary_is_single_source.py::TestNoSecondChannelVocabulary::test_banned_synonyms_absent[control_mode.py]`）；
    ruff 改动文件 `All checks passed!`；`scripts/check_openapi_snapshot.py` 一致（无 API
    形状变更，未重生成快照）。
  - **如实边界**：连续帧/音频录制默认关，仅显式 `NEUROVA_CU_REALTIME_RECORD=on` 才落盘；
    录制为本地文件格式（逐帧图片 + PCM），未做加密/签名/远端上传；保留期清理只在启动
    新录制与停止时触发（非后台定时任务）；OCR 摘要仅取最新帧本地识别（依赖
    `rapidocr-onnxruntime`，超时/关闭/不可解码如实 `available=False`，live-verify 实测
    降采样 512 后 1 块命中）；local-only 默认关以保持既有 provider 路由语义，显式开启后
    按 host 字面/网段判定（未做 DNS 解析后的 IP 校验——域名若解析到外网地址需靠
    `NEUROVA_REALTIME_LOCAL_HOSTS` 白名单显式放行；如需抗 DNS rebinding 应后续补解析
    后校验）；`local-duplex` 为进程内双工 provider（无真实模型推理）；第二层 reviewer
    出站仍走既有 LLM 路由（未纳入 local-only 守卫）；日志根修只覆盖点名 8 处，其余
    散落 raw 前缀日志与对话历史无自动 TTL 已如实登记为剩余边界；`realtime.session.overlay`
    状态读面仍含 note 文本（R3 已登记）；生产部署应配置 `NEUROVA_MASTER_KEY`。

- **R4 MCP host：受治理实时桌面 MCP 面（2027-01-02 第十批）**：
  - **新 MCP 面**：新增 `neurova/mcp_realtime_desktop_server.py`（server name
    `neurova-desktop-realtime`、version `1.0.0`），挂载 `/v1/mcp/desktop-realtime`
    （`include_in_schema=False`、无尾斜杠 307 归一、挂载失败 `logger.error`）；ASGI 运输复用
    agent-tools 同款（每请求新建 StreamableHTTPSessionManager，stateless + json_response，
    GET 405、POST/DELETE 允许）。MCP 挂载装配（agent-tools、desktop-realtime、`/v1/mcp`
    本体）整体迁入 `neurova/api/app_registry.py::mountMcpSurfaces(app, app_state)`，
    `app.py` 只留一行调用，同时把 HEAD 已超基线的 app 尺寸棘轮（618 行 / create_app 221 行
    vs 基线 614/218）收回到 579/181 行（`test_appSizeRatchet.py` 4 passed）。只读面
    `mcp_agent_tools_server` 未动（live-verify 实测仍只有 `data_query`/`device_status`/
    `knowledge_search`/`memory_search`/`team_list` 五个只读工具）。
  - **工具集（五工具）**：`desktop_realtime_status`（只读）、`desktop_realtime_start`、
    `desktop_realtime_stop`、`desktop_realtime_text`、`desktop_realtime_review`；注解
    `readOnlyHint` 仅 status 为 True。写工具全部转交 `realtime_host` 单源
    （start/stop/text/review），不另起实时会话实现；失败码与 REST 同义：
    `unsupported_method` + `stream_disabled`、`realtime_provider_unavailable`、
    `missing_params/no_media_requested`、`realtime_not_active`、
    `missing_params/empty_text`、`review_expired_or_unknown`、`session_access_denied`。
  - **治理**：鉴权复用 `mcp_ontology_server._resolveIdentity` 三通道（JWT / 服务令牌 /
    API key，缺凭据 fail-closed 401），入口写一次请求身份通道（`set_request_user_id`），
    登记进 `tests/unit/agent/test_requestUserIdEntryConsistency.py` 的 notATurnEntry。
    会话作用域＝凭据租户 `_tenantOf(user)` + `session_id`，属主租户按
    `resolveDepartmentByUserId(owner)` 解析，仅属主或同租户 admin 放行；会话不存在 /
    非属主 / 跨租户同形 `session_access_denied`（不泄露存在性）。写面开关
    `NEUROVA_MCP_DESKTOP_REALTIME` 默认关（`1/true/yes/on` 开）：写工具拒绝
    `capability_disabled` 并点名开关，`desktop_realtime_status` 只读仍可用
    （`write_enabled=False`）。风险动作仍经 `RealtimeSafetyStack`：`review_required`
    恒停人工批准（第二层不豁免；发送 / 凭据 / 永久删除不豁免），批准只经
    `desktop_realtime_review`，approver 取调用者身份。
  - **状态脱敏与有界输出**：`status` 输出 state/lane/capability/overlay 摘要（marks 计数、
    `note_digests` 仅 `text_len`/`text_sha256`、`summary` 无原文）/safety 计数与
    `pending_reviews`（新增 `realtime_safety.pendingReviews()`，仅 review_id/tool/signals/
    created_at/expires_in_ms，无参数原文无凭据）/hud/media_policy/retention/slo；递归去
    密钥键 + `redactSensitiveText` + 复用 agent-tools 的 `_clipTexts/_boundedPayload`
    三层截断。`realtime_session.status()["safety"]` 增 `pending_reviews`（同一事实源）。
  - **审计**：写工具落 `desktop_audit`（`tool_name='realtime_mcp'`），evidence 只记
    action/code/reason/detail 摘要/review_id/approver/text_chars/stopped/state，无原文无
    密钥；safety/overlay 审计沿用既有行。
  - **live-verify（2027-01-02，真 `create_app()` + uvicorn、隔离数据根 + 临时端口 +
    bootstrap admin 登录、本地假 OpenAI Realtime WS 服务、真 HTTP MCP JSON-RPC
    initialize/tools/list/tools/call；场景 A 纯文字会话 `enable_audio=false`/
    `enable_frames=false`，不占麦克风/不采连续帧；清宿主代理 `NO_PROXY=127.0.0.1,localhost`）**：
    ```text
    PASS unauth_401 status=401
    PASS no_slash_307 status=307 location=/v1/mcp/desktop-realtime/
    PASS service_token_tools_list count=5 names=['desktop_realtime_review', 'desktop_realtime_start', 'desktop_realtime_status', 'desktop_realtime_stop', 'desktop_realtime_text'] status_readOnly=True write_readOnly=False
    PASS read_only_face_untouched count=5 names=['data_query', 'device_status', 'knowledge_search', 'memory_search', 'team_list']
    PASS login 200 session_created session_id=dc3b696b admin_id=1
    PASS access_control non_owner_code=session_access_denied cross_tenant_code=session_access_denied same_as_unknown=True
    PASS start state=active lane_available=True write_enabled=True ws_session_update=True initial_text_ws=True no_api_key=True
    PASS pump_after_start overlay_rev=1 notes=1 note_len=33 note_redacted=True hud_present=True capability_present=True
    PASS review_required pending=1 tool=computer_type review_required_count=1 no_raw_action_text=True
    PASS review_approved approver=1 pending_after=0 auto_review_approved=1 unknown_review_code=review_expired_or_unknown
    PASS text_sent empty_code=missing_params/empty_text provider_ok=True ws_item_creates=3
    PASS overlay_cleared revision=2 notes=0 summary=实时覆盖层已清除（rev 2）
    PASS stop stopped=True state=stopped status_active=False second_stop_stopped=False ws_connections_active=0
    PASS audit_readable realtime_mcp_rows=7 actions=['review', 'start', 'stop', 'text'] safety_rows=1 overlay_rows=2 no_raw_no_secret=True
    PASS no_secret_or_raw_responses_data_log responses=11 disk_hits=0 log_hits=0 backend_error_lines=0
    PASS stream_disabled code=unsupported_method reason=stream_disabled names_env=NEUROVA_CU_STREAM no_api_key=True
    PASS default_switch_off status_ok=True write_enabled=False start_code=capability_disabled names_env=NEUROVA_MCP_DESKTOP_REALTIME
    LIVE_VERIFY_OK
    ```
    （命令：清宿主代理后 `.venv/Scripts/python.exe C:/Users/xccoo/.capy/work/scratch/r4_mcp_realtime_live_verify.py`，
    29.5s；场景 B 真后端 `NEUROVA_CU_STREAM=off`；场景 C 真后端未设
    `NEUROVA_MCP_DESKTOP_REALTIME`。后端日志
    `Desktop realtime MCP server mounted at /v1/mcp/desktop-realtime` 在，`[ERROR]` 与
    密钥/原文命中均为 0。）
  - **测试**：新增 `tests/unit/api/test_mcp_realtime_desktop_server.py`（21 项）。红灯
    （实现前）：`3 failed, 29 warnings, 18 errors in 11.80s`（3 failed 为 TestAppMount
    三项；18 errors 为 `ModuleNotFoundError: neurova.mcp_realtime_desktop_server`）。
    绿灯：新文件 21 passed；实时 9 文件基线 98 passed，加新测试 10 文件 119 passed；
    `tests/unit/computer_use` 全量 `3 failed, 2003 passed, 2 skipped`（与基线失败集合
    逐行一致、零新增：`test_browser_context_isolation.py::TestArtifactOwnership::test_downloadStemCarriesOwnerAndUniqueSuffix`、
    `test_desktop_key_paste_drag.py::TestRegistration::test_param_whitelists`、
    `test_route_vocabulary_is_single_source.py::TestNoSecondChannelVocabulary::test_banned_synonyms_absent[control_mode.py]`）；
    教义/路径/审计/清单/台账守卫 6 文件 `122 passed, 1 skipped`；API 路由候选 5 文件
    25 passed；`test_appSizeRatchet.py` 4 passed；ruff 改动文件 `All checks passed!`。
    OpenAPI 快照重生成（`routeCount` 109→111、paths 1223 不变，
    `scripts/check_openapi_snapshot.py` 一致）；`docs/02-api/api_inventory.md` 重生成
    （+`/v1/mcp/desktop-realtime`，前缀 103→104）；`scripts/ci/architecture_policy.yaml`
    增 `mcp_realtime_desktop_server` 分类。
  - **如实边界**：架构策略守卫 `tests/unit/api/test_architecture_policy_guard.py` 当前仍红
    （`scripts/ci/architecture_check.py --root neurova`：`模块 99 | 边 9 | 文件 1656 | 违规 6`），
    6 条均为并行会话已提交文件的存量违规（`attachment_handles` 未分类、
    `agent/chat_pipeline.py 351 > 348`、`knowledge/foundation/knowledge_facts.py 3368 > 3227`、
    `knowledge/repository.py 3184 > 3052`、`llm/provider_manager.py 3076 > 3000`、
    `tool_layers/computer_tools.py 3100 > 3000`），改动前后违规集合一致、本任务零新增，
    未改并行会话文件或基线；本模块已登记分类。MCP 写面默认关、默认关时 status 只读仍
    可用；status 的 `note_digests` 只给长度与 sha256 不给原文（`realtime.session.overlay`
    REST 读面仍含 note 文本为 R3 已登记边界）；live-verify 的 provider 为本地假 OpenAI
    Realtime WS 夹具（非真实付费实时模型），场景 A 为纯文字会话不覆盖音频/连续帧链路；
    MCP 协议层为 stateless 每请求新建会话管理器，工具调用不依赖 MCP 会话状态；会话作用域
    按 `session_id` 查本进程会话表（与 REST 同一边界，跨进程/多副本未做共享）。

### 收口记录（2027-01-02）

- **主链 R0–R4 收口**：按 `docs/08-research/reference_sk_vs_neurova_skydive_2027-01-02.md`（本地资料，gitignored）§8.3 路线，R0 契约与 local-duplex、R1 Windows 连续帧/音频与真实时 provider WS 适配、R2 同步两层安全栈、R3 覆盖层/速度三档/双击 Esc/原生 HUD、R4 隐私治理与 MCP host 共 10 笔提交落地并推送双远端：`be5956569`（R0+Windows R1 切片）、`b0cdb4814`（provider WS 适配 + SLO 基准）、`b8c4f3bf3`（帧节拍根修）、`b2ed87a86`（生产入口接线）、`22a4bb209`（R2 两层安全栈）、`99486f255`（R3 覆盖层）、`4569485ca`（R3 交互控制/速度三档/双击 Esc）、`1f8922385`（R3 原生 HUD）、`a76aaee0e`（R4 隐私）、`4f00097ca`（R4 MCP host）。
- **验收证据**：各批红灯/绿灯/live-verify 原文与边界见本节上文逐批条目；`tests/unit/computer_use` 全量 `3 failed, 2003 passed, 2 skipped`（3 例存量无关失败，失败集合与基线逐行一致、零新增）。
- **未做项/阻塞/边界**：逐条见研究文档 §9.4 与本节各批「如实边界」（真实付费实时 provider 同任务对照因 WebRTC/402 无 key 阻塞、OSWorld 2.1 对照未做、macOS/Linux 原生层与 WGC/DXGI、WASAPI/AEC、Gemini Live、Tauri 全局快捷键、dry-run 等未做或留接口）；不宣称全条 100% 完成。

## 收口记录（2026-12-20）

- 前端覆盖层：`NeurUI/src/composables/useComputerPanel.ts` 新增 `parseOverlayPayload`
  与 `latestOverlay`（非法标记丢弃、摘要保留），`NeurUI/src/components/chat/ComputerUsePanel.vue`
  按截图自然尺寸 SVG 渲染 `point/box/circle/arrow` 并显示 `overlay.summary` 文本退化。
- 后端摘要：`computer_tools._emit_computer_event` 在存在 `overlay.summary` 时将其同步为
  事件 `summary`；`describe_computer_action` 新增 `computer_fast`（按 anchor/followups
  复用各动作文案）、`computer_probe`、`computer_point_at`、`computer_wait`、`computer_key`、
  `computer_paste`、`computer_drag`、`computer_launch_app` 摘要，不再回退原始工具名。
- 真 HTTP 活体（隔离数据根 + 临时端口 9677 + bootstrap admin）：`POST /api/v1/auth/login`
  200；`GET /api/v1/computer/status` 200，`code=0`、`desktop_available=true`、
  `computer_use_mode={mode:"slow", requested:"auto", reason:"model_unresolved", circuit_breaker.state:"closed"}`、
  能力轴 7 项（aria/camofox/input/screenshot/som/uia/vision）。
- 回归：`tests/unit/computer_use` 全量 1569 passed / 3 pre-existing failed / 2 skipped
  （新增失败 0；存量失败：`test_browser_context_isolation.py::TestArtifactOwnership::test_downloadStemCarriesOwnerAndUniqueSuffix`
  的 FakeRequest 缺 `max_redirects`、`test_operation_cache.py::TestExecutorIntegration` 两例
  `computer_shell` 执行返回 success=false，均与本次收口无关）；前端全量 vitest 3081 passed /
  1 skipped / 16 todo，`npm run lint:check`、`vue-tsc --noEmit`、`npm run build` 通过。
- 仍为后续输入（非本轮新增）：同模型付费模型采样 A/B；存量 3 例无关测试失败的处理；
  B5 `StreamFrameLane`/`voice_lane` 的真实时 provider 与语音 turn 生产入口接线（当前按
  能力骨架+状态可读口径收口，生产固定走 `fast_slow` 回退/既有 ASR→chat 入口）。

## 已证明矩阵（delivered = 测试断言过状态变化）

| 后端 | 动作 | 路线 | 证据 | 证明 |
|---|---|---|---|---|
| browser: playwright | dom_snapshot（预算裁剪） | dom | 行数上限断言 | tests/e2e/cua_sim/test_cua_sim_tasks.py::snapshot-budget |
| browser: playwright | click_role（button） | playwright_role | 页面状态 `__confirmed` | 同上 ::click-button |
| browser: playwright | fill_role + click_role | playwright_role | `__submitted`+值回读 | 同上 ::form-fill |
| browser: camofox | click_role ref 解析 | camofox_ref | — | gap（camofox 服务未在 CI 常驻） |
| desktop: pyautogui | click/type/scroll | global_input | — | gap（只读探测，无注入测试） |
| desktop: uia | snapshot（depth 诚实上报）/drill-down/click_element | uia/app_post | 真窗口 Notepad UIA 活体：max_depth=1 报 depth_truncated+被切元素自标；root_index 下钻子树 index 续接；「文件」菜单点击 confirmed | 2026-11-19 live-verify（AD-2/AD-3，e5bad7a07）；set_value 真机仍 gap |
| desktop: ax（macOS） | snapshot/click_element/set_value/效果见证 | accessibility | 假 client 单测（映射/动作/见证：tests/unit/computer_use/test_accessibility_backends.py）；真机未验 | gap（本仓无 macOS fixture；真机待授权+live-verify） |
| desktop: atspi（Linux） | snapshot/click_element/set_value/效果见证 | atspi | 假 client 单测（映射/动作/见证：同上）；真机未验 | gap（本仓无 Linux fixture；Wayland/X11 需分验） |
| desktop: OCR（P0-1/P0-2） | read_text/find/click_text/wait_text/assert/verify/retry_alternative | global_input | 真机 WPF 探针：OCR 79 块命中 OCR TARGET/STATUS IDLE；click_text→STATUS CLICKED；wait/assert/verify 全过；retry 首败次成 attemptIndex=1 | 2026-12-02 live-verify（rapidocr） |
| desktop: uia（P1-1） | wait_element（present/absent） | uia | 真机 Notepad：`document/文本编辑器` present matched=true waited_ms=266；不存在控件 absent 超时 matched=false 如实返回 | 2026-12-02 live-verify（ToolExecutor 真链路） |
| desktop: 审计读面（P2） | computer_history / computer_failure_memory | not_applicable | 真机：同会话 10 行历史（含 wait_element/remote_open/record/type）；失败聚合 total_failures=3 按工具计数，数据来自既有 desktop_action_audit | 2026-12-02 live-verify |
| desktop: 剪贴板读写（J10） | clipboard_get / clipboard_set | win32 | 真机 Win32：set→get 回读一致（confirmed+value_readback）；截断标记 truncated；写入器复用既有 64 位 argtypes 实现 | 2026-12-04 live-verify（真剪贴板） |
| desktop: UIA 可靠性旋钮（J9） | search timeout / 进程排除 / 陈旧重建 | uia | 真机：QueryFullProcessImageNameW 解析 python.exe、env 排除自身生效、真 backend list_windows 15 行无错；超时数值/重建阈值单测（假 uia/炸 walk 替身） | 2026-12-04 live-verify（排除真实；timeout/重建单测） |
| desktop: 完成证据/未核实索引（J7） | computer_status.unverified_actions / computer_verify(resolves) | not_applicable | 真 Notepad 链：launch unverifiable → status 计 1（带 key）→ verify(window_title) allPassed → resolves 清账计 0；单测 effect 白名单/租户隔离/失败保留 | 2026-12-04 live-verify |
| desktop: 树元数据/词元合并（J6） | dom_snapshot 元素元数据 | uia | 真机 Notepad 快照 72 元素全部带 action 提示；range/toggle/expand/selected/shortcut 由假控件单测覆盖；CJK/Latin 词元合并单测（Notepad 无 word 节点，live 无缩减） | 2026-12-04 live-verify（action 提示真实；状态/合并单测） |
| desktop: 投递策略/用户在场（J3） | computer_status + foreground grant/revoke | not_applicable | 真机 GetLastInputInfo 连续采样 0–0.015s（会话持续有输入）→ checkForeground=user_control；grant 后 allowed(grant)；idle 阈值注入 11s 单测；REST grant/revoke 挂出（属主/admin） | 2026-12-04 live-verify（在场探测真实，idle 阈值注入；本机无法静置 10s） |
| desktop: 应用/窗口生命周期（J4） | launch_app（Start Menu 名/严格路径）/window_control（activate/resize） | win32 | 真机：launch notepad.exe + 临时文件 → 窗口出现；activate confirmed；resize confirmed 且读回 (120,120,800,600)；单测 ambiguous/ref_not_found/suspected_noop/partial | 2026-12-04 live-verify（Notepad） |
| desktop: 区域截图/OCR（J5） | screenshot/read_text/find/assert/wait_text 的 region | not_applicable | 真机：region(0,0,320,200) 截图尺寸精确；OCR 5 块 bbox 为截图像素绝对坐标（[l,t,w,h] 只偏移 l/t），space=screenshot_pixels_absolute；单测越界/零面积拒绝 | 2026-12-04 live-verify（rapidocr） |
| desktop: 收据查询（J1） | computer_action_status（按 action_id/journal_id 读 tool_call_journal） | not_applicable | 真 ToolExecutor + 真 SQLite journal：TimeoutError→journal unknown；同参重试被 U11 闸拦下并回带 action_id=call-live-1 + outcome_unknown/global_input/foreground；computer_action_status 查到 effect=outcome_unknown、status=unknown；单测跨用户查不到 | 2026-12-04 live-verify（工具后端用 TimeoutError 注入，收据链真实） |
| desktop: 远程会话（P1-2） | remote_open/list/select/clear/close | remote | 单测：真 DesktopSessionPool claim/release + ContextVar 绑定切换 + 属主拒绝（tests/unit/computer_use/test_remote_sessions.py）；真机 open 因本机无沙箱/RDP 提供方报 desktop_provider_unavailable，list/select 按契约返回空表/session_not_found | 本机无来宾 fixture，真机多机 live-verify 待环境 |
| desktop: 录制（P2） | computer_record_workflow（start/status/stop/cancel） | not_applicable | 真机：start→click+type 录 2 步（screenshot 只读未录）→stop 落 neurflow 草稿（start/agent/end，任务书含步骤与“重新观察”），读回后清理；open 录制无提供方时如实 backend_error | 2026-12-02 live-verify（ToolExecutor + neurflow storage） |
| desktop: 快模效果核验（A5） | computer_fast 单锚点 click + 前后帧差分 + ledger | global_input | 单测：有变化→partial+`screenshot_diff`、无变化→`suspected_noop` 无 evidence 且 ledger 可按 `action_id` 清账、缺帧/坏帧→`unverifiable`、confirmed 仅 `screenshot_diff` 抛 `ActionResultError`、语义探针组合 confirmed；真机 Notepad live-verify：点「编辑」菜单→`partial`/`["screenshot_diff"]`/`completion=partial`；点空白 (700,600)→`suspected_noop` 无 evidence/`retry=reobserve`/`next_hint` 含「未见变化，勿重放」；`computer_status.unverified_actions=1`→`computer_verify(resolves)` 清账→0 | tests/unit/computer_use/test_effect_check.py / test_action_result.py；2026-12-19 live-verify（真 ToolExecutor + Notepad，tenant=default session=a5-live-session） |
| desktop: 本地零模型命令（B1） | 输入边界 `scroll down` → FastPlan 共享链（零模型） | global_input | 单测：中英白名单/负例/注入/输出过 `validateFastPlan`、schema 无 `command`、聊天边界命中不调模型与未命中原路径、REST 鉴权/租约 409/暂停 409/租户隔离/授权 digest/审计；真机 live-verify：真 `ChatPreflightMixin._check_local_computer_command` 「scroll down」→ `model_facts.resolveActiveModel` 调用 0 次、`command_dispatched=true`、anchor `action_result`（route=global_input/effect=suspected_noop/retry=reobserve）、`EventType.COMPUTER_ACTION` 面板事件 computer_scroll + computer_fast、审计表 `tool_name=computer_fast session_id=b1-live-session`；普通任务 miss 不拦截（reply None/audit 不变） | tests/unit/computer_use/test_fast_commands.py / tests/unit/api/test_computer_command_api.py；2026-12-19 live-verify（Notepad 长文档，session=b1-live-session） |
| desktop: 轮级轻量护栏（B2） | computer_fast result.state + TurnComputerState + fast_decider | global_input | 单测：SessionScope 必填/轮首换新/跨会话隔离/子任务共享/阈值文案/ledger-retry-stall 同源/快判定器超时与无模型 fail-soft/预算封顶/不覆盖 action_result；真会话 live-verify：预绑定 scope(default,b2-live-session)，连续 2 次 wait 快批 `remaining_fast_calls` 8→7→6、`remaining_steps` 32→31→30，`computer_status.computer_state` active=true/fast_calls=2；两次失败（不同参）`repeated_failure` 1→2 且 `next_hint` 带「同一动作已重复失败…不要重放」+ 判定器建议；同参第 3 次被既有 retry 门 `TOOL_RETRY_SUPPRESSED` 拦下；新轮 `reset_turn_tool_messages` 后 active=false/fast_calls=0；快判定器可用态 source=model、不可用 source=fallback（RuntimeError 回落规则） | tests/unit/computer_use/test_turn_computer_state.py；2026-12-20 live-verify（真 ToolExecutor + 真 wait/click_element 拒绝链，session=b2-live-session） |
| desktop: 只读探针（B3） | computer_probe（只读聚合能力/窗口/前台/匹配） | not_applicable | 单测：假 manager/窗口/能力四态、无副作用（无 target_text 不截图）、include 封闭枚举、具名 blockers（无 infeasible）、env off 拒绝+工具面隐藏、参数白名单/只读声明/三面一致/EvalCase；真机 Notepad live-verify：`success=true`、7 轴（screenshot/input/uia/aria/vision/som available、camofox not-configured）、blockers 仅 `camofox_not_configured`、窗口子集 1 条 `b3_live.txt - Notepad`、foreground matched；`model_facts.resolveActiveModel` 调用 0、lease=None、unverified=0、审计新增仅 `computer_probe`；`computer_status` 同租户/session/paused/lease/unverified 读数一致 | tests/unit/computer_use/test_computer_probe.py；2026-12-20 live-verify（真 Notepad + 真 capability_state/list_windows） |
| desktop: 能力驱动流式/语音/覆盖层（B5） | StreamFrameLane + voice_lane + overlay + realtime_lane | not_applicable | 单测：无实时能力（含仅 audio/video 理解位）自动回退 fast_slow 且零采集、stream/voice=off 与权限拒绝回退、变化门控 ≤1fps/裁剪降采样/TurnVisionBudget(stream) 封顶/Stop-Esc-取消-暂停止流/元数据无 base64 不落盘、语音半句不执行、本地命令同入口/未命中回 chat/中途自动 steer/TTS 可选/原始音频不进结果、overlay 四形状与 point_at 载荷无像素；收口：前端 `useComputerPanel.parseOverlayPayload` + `ComputerUsePanel` SVG 渲染四形状与 summary 退化（组件测试 2 passed），后端 `_emit_computer_event` 以 `overlay.summary` 作事件 summary 且 `describe_computer_action` 覆盖 `computer_fast`/`computer_probe`/`computer_point_at`；live-verify：fake 实时流 `changed→throttled→unchanged→budget_exhausted`（budget_limit=1、callback frames=1、stop=esc）、语音 'scroll down'→真本地命令授权执行（route=global_input/effect=unverifiable/mode_reason=local_command/raw_audio_in_result=false）、半句 '打开然后' 不执行、overlay 四形状 summary 输出、`computer_status.realtime_lane` 无能力回退 fast_slow；**生产接线现状**：StreamFrameLane/voice_lane 为能力骨架（生产无调用方），当前无 realtime provider，生产走 fast_slow 回退 | tests/unit/computer_use/test_stream_lane.py、NeurUI/src/composables/__tests__/useComputerPanel.test.ts、NeurUI/src/components/chat/__tests__/ComputerUsePanel.overlay.test.ts；2026-12-20 live-verify（fake 流 + 真 Notepad/ToolExecutor） |
