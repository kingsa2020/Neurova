# computer_use 联合加固实施计划（参照系 AI × AJ 合流，2026-12-04）

> **状态：方案备稿，待拍板；未过评审前不动生产代码。**
> 依据：2026-12-04 对两份外部参照系的源码级研读（代号 **AI**＝Windows 桌面控制型，
> 21 工具、人机共用控制；**AJ**＝通用 CUA 全栈型，代码动作 + 持久账本 + 评测矩阵）
> ＋ 2026-11-25 本仓 OSWorld 子集 50 失败分析
> （[osworld_failure_analysis_2026-11-25.md](../08-research/osworld_failure_analysis_2026-11-25.md)）
> ＋ 2026-12-04 本仓现场代码核验。
> 纪律：AGENTS.md §1 修复教义 R1–R7、§2 协作红线；两份参照系**仅作背景，不可作事实源**，
> 文中一切落点以本仓代码实测为准；代码/提交信息不得出现第三方项目名。

---

## 0. 范围与原则

### 0.1 范围

- **本仓落点**：`neurova/computer_use/`、`neurova/tool_layers/computer_*.py`、
  `neurova/builtin_tool_schemas.py`、`neurova/core/tool_call_journal.py`、
  `neurova/benchmark/cua_eval.py`、`neurova/context/rules_sections.py`、
  `docs/CUA能力台账.md` 与对应测试。
- **不改**：OSWorld harness/VM（外部基准设施，留在 `F:/osworld`）；移动端与浏览器
  既有投递链（除非本计划点名的共享契约）；跨设备 SDK 结构（AJ 的一统设备词汇是长期
  方向，不在本批）。
- **产出**：J1–J10 十张可独立提交的卡；每卡带红→绿验收、live-verify、净 LOC 与
  影响面；按批次推进，批内可并行、批间有依赖。

### 0.2 原则（逐条对应教义）

1. **R1 根因处修**：收据/策略/能力都在产生事实的层修（journal、投递链、UIA 后端），
   不在工具结果面补 None。
2. **R2 禁表面抹除**：未知就是未知（`outcome_unknown`），失败就是失败；不把
   “没验证”写成成功。
3. **R3 先红后绿**：每卡先提交失败测试并实证红灯，再最小实现转绿；模型可见文本
   （工具描述/提示词）按测试纪律先 case 后修。
4. **R4 live-verify**：每卡必须跑真实桌面链路（9527 真后端或本机 UI 活体），不以
   单测全绿代替。
5. **R5 全命中点扫荡**：同一契约的消费方/生产方一并修（如新增拒绝码必须同步
   `action_result`、retry 建议、CUA 能力台账、审计与前端）。
6. **R6 单一事实源**：**不新建第二套动作账本**（复用 `core/tool_call_journal`）、
   **不新建第二套计划系统**（复用 `planning`）、**不新建第二套路线词表**
   （扩 `action_result.ROUTES` 并登记台账）。
7. **R7 先比后合**：树元数据/词元合并先做 opt-in 对照，不直接替换现有快照口径。

**租户红线**（每卡判据必含）：新增状态键一律 `(tenantId, sessionKey, ...)` 三段；
查询/写入跨租户 fail-closed；live-verify 双租户互不串账。

### 0.3 开工前核验（复算本计划的事实基线）

```bash
# 解释器只用项目 .venv（AGENTS.md §0/§4）
.venv/Scripts/python.exe -c "from neurova.computer_use import action_result as ar; \
print(len(ar.ROUTES), len(ar.DELIVERIES), len(ar.EFFECTS), len(ar.REFUSAL_CODES))"
# 期望：13 4 5 24（本计划 §1.1 的读数）

.venv/Scripts/python.exe -m pytest \
  tests/unit/computer_use/test_action_result.py \
  tests/unit/computer_use/test_action_result_retry_contract.py \
  tests/e2e/cua_sim/test_capability_ledger.py -q
# 期望：全绿（当前基线）

# 缺口复算（应分别在下列文件/目录有命中；无命中＝本计划需更新）
grep -rn "GetLastInputInfo\|SetForegroundWindow" neurova/ || true
grep -rn "computer_launch_app\|computer_window_control\|computer_clipboard" neurova/ || true
.venv/Scripts/python.exe -c "from neurova.builtin_tool_schemas import COMPUTER_SCHEMAS as S; \
print(sorted(S['computer_screenshot']['parameters']['properties']))"
# 期望：[]（截图当前无参数；J5 后应含 region）
```

若任一读数与 §1.1/§1.2 不符，先更新本计划再开工（事实源以现场为准）。

---

## 1. 现状审计（2026-12-04 现场核验）

### 1.1 本仓已有设施（可复用，不重造）

| 设施 | 落点 | 现能力 |
|---|---|---|
| 动作收据契约 | `neurova/computer_use/action_result.py:20` | `ROUTES` 13 条、`DELIVERIES` 4 档、`EFFECTS` 5 态（`confirmed/partial/unverifiable/suspected_noop/refused`）、`REFUSAL_CODES` 24 码、`RETRY_MODES` 三值 + 每码建议 |
| 持久工具账本 | `neurova/core/tool_call_journal.py:264` | SQLite（WAL）、`running/succeeded/failed/unknown/cancelled`、同 key 重放封锁、stale running 600s 判 unknown、`hasUnknown` 供车道互斥 |
| 请求级幂等 | `neurova/computer_use/operation_cache.py:89` | 模型可选 `operation_id`，同 ID 同参回缓存、同 ID 异参 `operation_conflict`；LRU 128 / TTL 300s |
| 观测帧权威 | `neurova/computer_use/frame_registry.py:34` | 截图/SOM 签发新帧、变更动作失效旧帧、`stale_frame` 拒绝 |
| 桌面快照 | `neurova/computer_use/desktop_uia.py:179` | UIA 树 + drill-down + skeleton + surfaces；`:968` walk；`:1309` 元素事实 |
| 语义投递链 | 同上 `:498` | Invoke/Toggle/Expand/Legacy/PostMessage/全局点击五级递降；`:804` 前台租约/暂停门 |
| 人机互斥 | `foreground_lease.py` / `desktop_pause.py` / `lane_mutex.py` | 前台单槽租约、租户/会话暂停位、desktop/browser 车道 |
| 观察族 | `computer_tools.py:412/477/1324` | 截图、像素等待、SOM 编号；OCR 族 `computer_ocr_tools.py:148` |
| 审计/历史 | `computer_insight_tools.py:38/78` | `computer_history` 与 `computer_failure_memory`（只读既有审计） |
| 评测器械 | `neurova/benchmark/cua_eval.py:54/147/195/329/418` | 动作白名单 + `invalid_action`、单阶段/规划器两阶段适配、多 run 聚合 |
| 桌面纪律 | `neurova/context/rules_sections.py:82` | 观察优先阶梯、快照过期、完成前核验、敏感禁区 |
| 能力台账 | `docs/CUA能力台账.md` | 路线/拒绝码/重试词表 + 覆盖守卫 `tests/e2e/cua_sim/test_capability_ledger.py` |

### 1.2 真缺口（本计划只做这些）

| # | 缺口 | 现场证据 | 影响 |
|---|---|---|---|
| G1 | 未知结果没有进入动作收据 | `tool_call_journal` 拦截返回 `tool_result_unknown`，但不带 `action_result`；`EFFECTS` 无 `outcome_unknown` | 模型看到“错误”却不知道副作用是否发生；无法按统一契约恢复 |
| G2 | 没有按动作 ID 查询收据的通道 | journal 只有 `get_by_key`；`computer_history` 读审计，不读 journal | 跨轮/重启后无法核对“上一单到底怎么了” |
| G3 | 光标定位失败可能静默错点 | `desktop_uia.py:1202/1235` 直接用 pyautogui，未校验 `SetCursorPos` | UAC 安全桌面/提权窗口下可能点错位置并报成功 |
| G4 | 无物理输入在场检测 | 全仓无 `GetLastInputInfo`/低级 hook；暂停只有 REST 显式调用 | 用户在用时 Agent 仍可抢前台；与“人机共用”产品红线冲突 |
| G5 | 无投递策略参数 | 工具面不暴露 `delivery=background/foreground`；五级递降自动择路 | 无法按“后台优先、前台需授权”策略约束；观测与投递混在一层 |
| G6 | 无 App/窗口生命周期 | 35 个 `computer_*` 无 launch/activate/resize；`grep SetForegroundWindow` 零命中 | OSWorld `multi_apps` 1/5、`vs_code` 2/5 的直接短板 |
| G7 | 截图/OCR 无区域参数 | `builtin_tool_schemas.py:6` 无参数；OCR 全屏 | 大屏/多屏 token 与 OCR 成本高、无关区域干扰 |
| G8 | 树元数据偏薄、CJK 词节点膨胀 | `_element_info` 只有 value + pattern 布尔；`walk` 无词元合并/零面积过滤 | 滑块/复选框状态靠猜；Electron/CJK 树 token 爆 |
| G9 | 完成证据只落在评测行级 | `done_without_verify` 在 `cua_eval`；生产 prompt 只有一句“先截图核对”；无未核实动作索引 | M2 假 DONE（30%）缺结构化阻断 |
| G10 | 评测无代码动作车道 | `cua_eval.py:54` 白名单外一律 `invalid`；参照系 AJ 报告同基准 +19.6 分/步数 −53% | M1/M4 可能被“车道缺失”放大，无法用本仓数据证伪/证实 |
| G11 | UIA 可靠性旋钮不足 | `uiautomation` 只有 `SetGlobalSearchTimeout`；无事务超时/进程排除/陈旧客户端重建 | 卡死应用可能拖住整次快照；桌面切换/睡眠恢复后 COM 陈旧 |
| G12 | 剪贴板只能写不能读 | 只有 `computer_paste`（写+Ctrl+V）；无 get/set | 无法核对剪贴板内容、无法先写后由其他应用消费 |

### 1.3 两份参照系的互补结论（机制层）

| 层 | 参照系 AI（设备/共处） | 参照系 AJ（系统/评测） | 本仓落点 |
|---|---|---|---|
| 动作空间 | 21 个固定工具 | Python 程序（pyautogui+bash+API），可批量 | 35 工具；缺 code 车道 |
| 观察 | Snapshot/Screenshot：树+标注图+区域/多屏 | AX/vision 分离；观察必须交付；陈旧拒绝 | 树+OCR+SOM；帧权威已有；缺区域 |
| 窗口/应用 | launch/switch/resize（本地化名） | apps.get/launch、windows.get/activate | 只能 list |
| 人机共用 | 控制权状态机 + 物理接管 + 空闲回收 | 默认后台、前台授权 | 显式暂停/租约；缺在场检测 |
| 回执诚实 | 光标失败显式报错 | journal 阶段机 + 8 态分类；未知不重放 | 有 journal/收据，缺 unknown 态与查询 |
| 工作组织 | — | todo 五态 + 未核实索引 | planning 有；缺完成证据门 |
| 平台可靠性 | UIA 超时/进程排除/陈旧重建 | 稳定等待 | 部分 |
| 评测方法 | — | FeatureConfig 开关矩阵 + 轨迹 + 配置/预算 | 多 run 有；缺矩阵与轨迹 |

**综合判断**：本仓不缺“大机制”，缺的是把已有零件按**同一契约**收口，再补 5 个设备能力。
因此本计划以“四统一”为骨架，不以“搬工具”为骨架。

---

## 2. 目标架构：四统一

### 2.1 统一目标身份

- **事实**：任何动作必须引用一个“已交付的观察”产生的目标身份：
  `generation`（快照世代）+ `runtime_id`（元素稳定 id）+ `frame_id`（截图/SOM 帧）
  + `window hwnd`（窗口）。
- **规则**：
  - 元素动作必须带 `index` 或 `runtime_id`，且快照世代未变；变了 → `stale_generation`。
  - 像素动作带 `frame_id` 时，帧必须是会话当前帧；否则 → `stale_frame`。
  - 窗口动作按 `hwnd` + 进程身份寻址；窗口重建/标题变化不自动迁移，要求重新列出。
- **现状**：generation（`desktop_uia.py:659`）、`runtime_id`、`frame_registry` 已有；
  本计划只加“窗口生命周期”动作（J4）并复用同一身份，不另建身份体系。

### 2.2 统一投递策略（人机共用）

单一状态机（每 `(tenantId, sessionKey)` 一份，模块 `delivery_policy.py` 待建）：

```text
                 ┌──────────────┐
 观察（截图/树/OCR）│ observe_only │ 永远允许
                 └──────┬───────┘
                        │ 变更动作
                        ▼
        ┌───────────────────────────────┐
        │ background_ok（默认）          │  UIA/PostMessage 等后台路线允许
        └──────┬───────────────┬────────┘
               │ 需要前台      │ 用户在场（idle < 阈值）
               ▼               ▼
   ┌──────────────────┐  ┌──────────────────┐
   │ foreground_grant │  │ user_active      │  前台输入拒绝 user_control；
   │ （显式授权/TTL）  │  │ （只挡前台）      │  后台路线照常
   └────────┬─────────┘  └──────────────────┘
            │ 授权且用户空闲
            ▼
   ┌──────────────────┐
   │ foreground_ok    │  global_input 允许
   └──────────────────┘
   另有 paused（既有 desktop_pause）与 unavailable（探测失败 fail-open，不阻断）
```

- **后台优先**：五级递降链在最后的 `global_click/global_type` 之前查策略；用户在场
  且无授权 → 不降级到前台，返回 `user_control`（而不是静默抢焦点）。
- **授权来源**：显式 REST `/desktop/takeover` 已有“人工接管”语义；新增“让 Agent 前台
  操作”的授权位（J3），TTL 默认 10 分钟，按租户/会话隔离。
- **探测失败**：`GetLastInputInfo` 不可用 → 视为“未知”，不阻断后台；前台仍要求授权
  （fail-closed 只落在“抢输入”这一侧）。

### 2.3 统一回执状态

在现有 `EFFECTS` 上补一态，形成与 journal 对齐的封闭集：

| 收据 effect | 含义 | 证据 | 可重试 |
|---|---|---|---|
| `confirmed` | 动作已投递且有证据 | ≥1 | 按 retry |
| `partial` | 部分效果 | 可有 | reobserve |
| `unverifiable` | 已投递，但无验证手段 | 无 | reobserve |
| `suspected_noop` | 已投递，疑似无效 | 无 | reobserve |
| `outcome_unknown`（新增） | 可能已投递、结果不可判定 | 无 | reobserve（先查 status，不换 ID 重放） |
| `refused` | 未投递 | 无 | 按拒绝码 |

- 映射：journal `unknown` → `outcome_unknown`；journal `failed` → `refused/execution_failed`
  语义（保留错误）；journal `cancelled` → `refused/not_dispatched` 语义。
- **回执不是业务成功**：`confirmed` 只证明“投递+证据”，业务完成仍由 `computer_verify`
  的 `allPassed` 证明（J7）。

### 2.4 统一动作车道

```text
模型
 ├─ 车道 A：computer_* 语义工具（生产默认）──► ToolExecutor 单管道 ──► journal/收据
 ├─ 车道 B：像素/键鼠单步（现有评测脚本）──► 同一收据
 └─ 车道 C：code_exec（评测/审批沙箱，新增）──► 沙箱子进程 ──► 同一收据
```

- 三车道共享：动作身份（action_id/call ID）、投递策略、回执状态、审计。
- **车道 C 不在生产默认工具面**；只在 `cua_eval` 与显式审批的评测/测试入口出现。
- 路由约定：能用语义（UIA/AX/DOM）就不用像素；能用后台就不用前台；代码动作只在
  “批量/循环/需要中间结果”时使用，且必须调用同一收据面（J8）。

### 2.5 数据流（一次变更动作）

```text
工具调用
  → delivery_policy.check(tool, route, delivery)   # J3
  → operation_cache.preflight(operation_id)        # 既有
  → tool_call_journal.begin(scope, call_id)        # 既有
  → 后端投递（UIA/app_post/global_input/win32）     # J2/J4
  → action_result.build(effect, evidence, ...)     # J1
  → journal.settle(succeeded/failed/unknown)       # 既有
  → verification_ledger.record(effect)             # J7
  → audit + computer_action_status 可查             # J1
```

---

## 3. 分卡

> 每卡格式：证据/根因 → 落点 → 改动 → 红绿验收 → live-verify → 影响面/回滚 →
> 净 LOC 预估 → 依赖。LOC 为量级预估，实施时以实测为准；生产池仅 `neurova/`。

### J1 动作收据闭合：`outcome_unknown` + `computer_action_status`

- **证据**：`tool_call_journal.run` 对 unknown 返回 `{"code": "tool_result_unknown"}`，
  结果里没有 `action_result`；`action_result.EFFECTS` 封闭集无 `outcome_unknown`；
  journal 只有 `get_by_key`，模型无法按动作 ID 查询。
- **根因**：持久账本与动作收据是两套词表，未知态没有进入模型可见契约。
- **落点**：
  - `neurova/computer_use/action_result.py:43`（`EFFECTS` + `build` 不变式 + 新构造器
    `outcomeUnknown(route, delivery)`）；
  - `neurova/core/tool_call_journal.py:264`（拦截分支回带 `journal_id`/`action_id`，
    并为 `computer_*` 工具附 `action_result`；存储层新增 `get_by_id(id, scope)` 与
    `get_by_owner(scope, owner)` 供查询面使用）；
  - `neurova/tool_layers/computer_insight_tools.py`（新增 `_execute_computer_action_status`）；
  - `neurova/builtin_tool_schemas.py`（新工具 schema）；
  - `docs/CUA能力台账.md`（效果档位与工具登记）；
  - 测试：`tests/unit/computer_use/test_action_result.py`、
    `test_action_result_retry_contract.py`、新增 `test_tool_call_journal_status.py`、
    `tests/e2e/cua_sim/test_capability_ledger.py`。
- **改动**：
  1. `EFFECTS` 增 `outcome_unknown`；不变式：无 evidence、无 refusal_code，
     delivery 可为实际投递面；`build` 保持词表封闭。
  2. journal 拦截返回结构增 `action_id`（=请求级 call ID）与 `journal_id`；对
     `computer_*` 工具附 `action_result`（route 用工具已知路线；未知路线用
     `shell`/`uia` 中实际声明者，调用点已有）。
  3. 新只读工具 `computer_action_status`：参数 `action_id` 或 `journal_id`；返回
     `status/effect/result/error_class/replay_count/created_at/settled_at`；
     按 `(tenant, user, session)` 校验归属，跨租户 fail-closed；`result` 回模型前
     走既有 `emit_masking`（journal 里可能含命令输出/剪贴板文本）。
  4. `computer_history` 保持既有审计面；**不合并**（审计是历史，journal 是收据事实）。
- **红绿验收**：
  - 红灯 1：`build(route="uia", effect="outcome_unknown")` 当前抛
    `ActionResultError`（词表越界）；绿灯后返回合法 dict 且不变式成立。
  - 红灯 2：构造 journal unknown 拦截，断言结果无 `action_result`；绿灯后
    `effect == "outcome_unknown"` 且有 `action_id`/`journal_id`。
  - 红灯 3：`computer_action_status` 未注册；绿灯后注册、按 ID 返回状态、
    跨租户查询返回 `permission_required`。
- **live-verify**：真后端 9527，用 `computer_shell` 执行一个可控超时命令
  （`timeout /t 5` + 工具超时 1s）→ journal 判 unknown；`computer_action_status`
  按 action_id 查到 `outcome_unknown`；再次同参调用被 journal 拦截（不产生第二次副作用）。
- **影响面/回滚**：只增词表与新只读工具；无存量路径行为变化。回滚点：删新 effect 与
  工具、还原 journal 返回结构。
- **净 LOC 预估**：生产池 +180/−20。
- **依赖**：无（地基卡）。

### J2 光标定位诚实化：`cursor_unavailable`

- **证据**：`desktop_uia.py:1202` `global_click` 直接 `pyautogui.click`；`:1235`
  `global_type` 直接 `pyautogui.write`；异常只返回 False，不区分“没点中/没动光标/权限拒绝”。
- **根因**：输入投递前没有校验“光标是否真的到位”，失败被降级为布尔。
- **落点**：`desktop_uia.py:1202/1235`、`action_result.py:53`（新拒绝码）、
  `REFUSAL_RETRY_ADVICE`、`docs/CUA能力台账.md`、`test_action_result_retry_contract.py`。
- **改动**：
  1. 新增 `_positionCursor(x, y) -> Tuple[bool, str]`：`SetLastError(0)` →
     `SetCursorPos`；失败返回 `(False, WinError/无错误码说明)`，成功 `(True, "")`。
  2. `global_click`：先定位；失败返回结构化拒绝 `cursor_unavailable`，**不调用**
     pyautogui；成功后再点击（同一坐标，允许极小竞态）。
  3. `global_type`：先确认前台窗口/焦点可用（`GetForegroundWindow` 非 0 且目标
     hwnd 一致或前台可用），失败同样拒绝；成功再写。
  4. 拒绝码 retry 建议：`never`（提权/安全桌面需用户介入，重试只会空转）；
     文案点名“检查输入桌面/前台应用是否提权”。
- **红绿验收**：
  - 红灯：monkeypatch `user32.SetCursorPos` 返回 0 → `global_click` 返回
    `cursor_unavailable` 且 `pyautogui.click` 未被调用（用 mock 断言）；当前实现
    会调用并返回 True/False，测试先红。
  - 绿灯：正常路径返回 `confirmed` 且坐标等于目标中心。
- **live-verify**：真桌面点击记事本菜单项，断言光标坐标与目标矩形中心一致；
  另跑一次 `SetCursorPos` 失败注入（测试钩子）确认不点击。
- **影响面/回滚**：仅影响全局输入兜底路线；UIA/PostMessage 路线不变。回滚点：
  还原 `global_click/global_type` 与拒绝码。
- **净 LOC 预估**：生产池 +60/−10。
- **依赖**：J1（拒绝码进同一收据）。

### J3 投递策略与用户在场：`user_control` + `computer_status`

- **证据**：全仓无 `GetLastInputInfo`/低级 hook；`desktop_pause` 只有 REST 显式暂停；
  `foreground_lease` 只做互斥；工具面不暴露 `delivery` 参数（G4/G5）。
- **根因**：只有“人主动暂停”一条通道，没有“系统自动识别用户在操作”。
- **落点**：
  - 新增 `neurova/computer_use/user_activity.py`（`lastInputAgeSeconds()`，
    注入时钟/API 可测；非 Windows 返回 None＝未知）；
  - 新增 `neurova/computer_use/delivery_policy.py`（状态机 + 授权位 TTL）；
  - `desktop_uia._deliver_click`/`_ensureLiveControl` 与 `actions._holdDesktopLane`
    在**前台兜底前**查策略；
  - `action_result.py` 新拒绝码 `user_control`；
  - `computer_status` 只读工具（schema + `computer_insight_tools.py`）；
  - `docs/CUA能力台账.md` 登记。
- **改动**：
  1. 策略判定：观察类永远放行；后台路线放行；前台路线要求
     `idle >= NEUROVA_CU_USER_IDLE_SECONDS`（默认 10）**或** 该会话有未过期的
     `foreground_grant`。用户在场且无授权 → `user_control`，不自动降级到前台。
  2. 授权位：`grantForeground(tenant, session, ttlSeconds)` / `revoke` /
     `check`；由**新** REST `POST /computer/desktop/foreground-grant` 与
     `POST /computer/desktop/foreground-revoke` 写入（`_requireSessionController`
     校验，挂 `neurova/api/endpoints/computer.py`）；admin 配置可预授权；
     不进模型可直接调用的工具面，不复用 `/desktop/takeover`（后者是“人工接管/
     Agent 让位”的反向语义）。
  3. `computer_status`：返回 `paused/lease/owner/user_active/idle_seconds/
     foreground_grant_remaining/unverified_actions`（最后一项 J7 提供）。
  4. 探测失败：`lastInputAgeSeconds()` 返回 None → 不阻断后台；前台仍要求授权。
- **红绿验收**：
  - 红灯：注入 `lastInputAge=1s`，前台 `computer_click` 当前会执行；绿灯后返回
    `user_control` 且不投递。
  - 红灯：后台 `computer_click_element`（UIA invoke 路径）在用户在场时仍应成功；
    绿灯后保持成功（防“一刀切阻断”回归）。
  - 红灯：`computer_status` 未注册；绿灯后返回 `user_active=true` 与剩余 idle。
  - 红灯：`idle=11s` 且有 grant → 前台动作成功；无 grant → `permission_required`。
- **live-verify**：真桌面连续移动鼠标时调 `computer_click` → `user_control`；
  同时用记事本 UIA 后台点击按钮 → 成功；停手 10s + 授权 → 前台点击成功。
- **影响面/回滚**：影响所有前台兜底动作；后台与观察不变。回滚开关
  `NEUROVA_CU_USER_PRESENCE=off` 直通旧行为（便于灰度）。
- **净 LOC 预估**：生产池 +220/−30。
- **依赖**：J1（`user_control` 进收据）。

### J4 App/窗口生命周期：`computer_launch_app` + `computer_window_control`

- **证据**：35 个 `computer_*` 无 launch/activate/resize；`grep SetForegroundWindow`
  零命中；OSWorld `multi_apps` 1/5、`vs_code` 2/5。
- **根因**：工具面只有“观察窗口/操作控件”，没有“让目标出现/到前台/改尺寸”的一等动作。
- **落点**：
  - `neurova/tool_layers/computer_tools.py`（两个 `_execute_`）；
  - `neurova/builtin_tool_schemas.py`（两个 schema + 能力声明）；
  - `neurova/computer_use/desktop_uia.py`（后端 `launch_app/activate_window/resize_window`）；
  - `action_result.py`（新 route `win32`）+ `docs/CUA能力台账.md`；
  - 测试：`tests/unit/computer_use/test_computer_app_window.py`（新）、
    `test_desktop_uia.py`、`test_capability_ledger.py`。
- **改动**：
  1. `computer_launch_app`：`mode=name|executable`。`name` 递归扫描用户与公共
     Start Menu 的 `.lnk`（`%APPDATA%\Microsoft\Windows\Start Menu\Programs` +
     `%ProgramData%\...`），用 `difflib.get_close_matches` 做本地化模糊匹配；
     `executable` 严格路径 + `argv` + `cwd`（`Path.resolve` 校验存在）。启动走
     `os.startfile(lnk)` 或 `subprocess.Popen([exe,*args], cwd=...)`；返回 pid（若可得）。
  2. `computer_window_control`：`action=activate|resize`。`activate`：
     `ShowWindow(SW_RESTORE)` + `SetForegroundWindow`，1 秒内轮询
     `GetForegroundWindow()==hwnd`；成功 `confirmed`，失败 `suspected_noop`
     （前台锁/提权，文案点名）。`resize`：`MoveWindow` 后读 `GetWindowRect`
     比对容差 ±2px；一致 `confirmed`，否则 `partial`。
  3. 目标解析：复用 `list_windows` 的 title/hwnd；多匹配 → `ambiguous_ref`。
  4. 新 route `win32`（`delivery=not_applicable`，窗口管理不涉及输入平面）。
- **红绿验收**：
  - 红灯：`computer_launch_app`/`computer_window_control` 未注册；绿灯后注册且
    能力声明正确（launch 非只读、window_control 非只读）。
  - 红灯：假 win32 层下，本地化 `.lnk` 名（如“记事本”）能解析到唯一目标；
    当前无解析器先红。
  - 红灯：`SetForegroundWindow` 假失败 → `suspected_noop` 且不改报成功。
  - 红灯：`MoveWindow` 后 rect 不一致 → `partial`（不是 confirmed）。
- **live-verify**：真机启动记事本（中文名），activate 到前台，resize 到 800×600，
  读 `GetWindowRect` 一致；再用 executable 模式启动 `notepad.exe`。
- **影响面/回滚**：新增工具与新 route；不改既有 list/点击链。回滚点：删两个工具与
  `win32` route。
- **净 LOC 预估**：生产池 +350/−20。
- **依赖**：J1（收据）。

### J5 截图/OCR 区域与显示器

- **证据**：`builtin_tool_schemas.py:6` `computer_screenshot` 无参数；`computer_tools.py:412`
  每次整虚拟屏；`manager.screenshot` 虽已有 `region` 形参
  （`computer_use/__init__.py:416`），但走 `ImageGrab.grab(region)` 的**主屏相对**
  语义且工具层未暴露；OCR 族全屏识别（G7）。
- **根因**：截图接口只支持“全屏/主屏区域”，没有**虚拟屏绝对区域**与坐标原点契约。
- **落点**：`builtin_tool_schemas.py:6`、`computer_tools.py:412`、
  `neurova/computer_use/__init__.py`（`screenshot(region=...)`）、
  `computer_ocr_tools.py`（read_text/find_element/assert/wait_text）、
  `screen_ocr.py`（裁剪入口）、`docs/CUA能力台账.md`。
- **改动**：
  1. `computer_screenshot` 增 `region={x,y,width,height}`，**坐标空间 = 截图像素**
     （相对虚拟屏左上角，与 `computer_click` 输入同一空间）；`manager.screenshot`
     增 `all_screens: bool = False`（缺省保留旧主屏语义），工具层传
     `all_screens=True`，并把区域换算成 Pillow 需要的**屏幕绝对 bbox**：
     `bbox=(virtual_origin_x + x, virtual_origin_y + y, ...)`；Pillow 在
     `all_screens=True` 分支会自行减 offset（现场读 Pillow 源码确认
     `im.crop(left - x0, top - y0, ...)`）。越界/零面积 → `missing_params`
     （不静默拍别处）。
  2. 结果增 `region` 回显（截图像素空间）与 `screen.virtual_origin`（既有字段）；
     **所有 OCR bbox 仍为截图像素绝对坐标**（区域裁剪结果先加 `region.x/y`），
     避免模型在区域坐标与全屏坐标之间混用。
  3. `computer_read_text`/`find_element`/`assert_text_present`/`wait_text` 增
     `region`；OCR 先裁剪，返回 bbox 加 origin；`computer_click_text` 复用同一
     坐标链，无需新参数。
  4. `display`（按显示器索引）暂不做（P2）；先用 region 覆盖多屏场景。
- **红绿验收**：
  - 红灯：假 100×100 截图 + `region={10,20,50,40}`，OCR 块 bbox 应为原图坐标
    +10/+20；当前无 region 参数先红。
  - 红灯：越界 region 必须拒绝；当前无校验先红。
  - 红灯：`computer_click_text` 对 region 结果点击落点 = 绝对坐标；先红。
- **live-verify**：记事本窗口区域截图 + OCR 只返回区域文本；`click_text` 点中
  区域内按钮；全屏结果与区域结果 bbox 对同一目标一致（+origin）。
- **影响面/回滚**：region 省略时逐字节等同旧行为；OCR 族新增可选参数。回滚点：
  删参数与裁剪分支。
- **净 LOC 预估**：生产池 +150/−30。
- **依赖**：无；与 J3 并行安全。模型可见描述改动 → 先 eval case。

### J6 树元数据与 CJK 词元合并

- **证据**：`desktop_uia.py:1309` `_element_info` 只有 `value` 与 pattern 布尔；
  `:968` `walk` 无词元合并/零面积过滤（G8）。
- **根因**：UIA pattern 只探测“有没有”，没读“状态是什么”；Chromium/Electron 把
  CJK 每个字报成 Word 节点，快照被词元淹没。
- **落点**：`desktop_uia.py:968/1309`、`_skeleton_keep`、新增
  `tests/unit/computer_use/test_tree_metadata.py`。
- **改动**：
  1. `_element_info` 增（每个独立 try，取不到就不加键）：
     - `range: {min,max,value}`（RangeValuePattern，滑块/微调）；
     - `toggle: "on|off|indeterminate"`（TogglePattern）；
     - `expand: "collapsed|expanded|partially"`（ExpandCollapsePattern）；
     - `selected: bool`（SelectionItemPattern）；
     - `shortcut: str`（AcceleratorKeyProperty）；
     - `action: "click|fill|scroll|toggle|select|slide"`（按 role+pattern 推导）。
  2. `walk` 后处理：零面积且非交互/无名的容器默认剔除（`NEUROVA_CU_TREE_AREA_FILTER`
     默认 on，可关）；词元合并 `NEUROVA_CU_MERGE_WORD_NODES` **默认 off** 先对照。
     合并规则：同线（纵向重叠 ≥ 半高）且相邻 ≤ 一个字高的连续 `text` 节点，
     rect 取并集；合并后 index 重排，文档写明“旧 index 失效，需重快照”。
  3. 不改变 snapshot 结果外形；新增键为可选。
- **红绿验收**：
  - 红灯：假控件暴露 RangeValue/Toggle/Expand/Selection/AcceleratorKey，断言元素
    含 `range/toggle/expand/selected/shortcut`；当前只返回布尔先红。
  - 红灯：两段 CJK 词节点同线相邻，开合并后节点数 2→1 且 rect 并集；先红。
  - 红灯：零面积装饰容器默认不出现；先红。
- **live-verify**：Windows 设置“文本大小”滑块，快照显示 `range` 与当前值；
  中文应用/Electron 页面开合并前后节点数与 token 数对比（报告记录）。
- **影响面/回滚**：新增键兼容旧消费方；词元合并默认关，零面积过滤默认开但可通过
  env 关闭。回滚点：关 env/删键。
- **净 LOC 预估**：生产池 +250/−40。
- **依赖**：无；J5 可并行。默认值变更需 A/B 证据。

### J7 完成证据与未核实动作索引

- **证据**：`cua_eval` 已有 `done_without_verify` 行级信号（C3-1），但生产 prompt 只有
  “完成前先截图核对”；`planning` 步骤状态无 `changed_unverified/claimed_verified`；
  无跨动作的未核实索引（G9）。
- **根因**：完成声明没有绑定“目标态验证”的结构化证据；失败/未知动作在长任务里被
  上下文压缩冲掉。
- **落点**：
  - 新增 `neurova/computer_use/verification_ledger.py`（会话级、有界 64）；
  - `computer_insight_tools.py`（`computer_status` 返回未核实计数）；
  - `builtin_tool_schemas.py`（`computer_verify` 增 `resolves` 数组）；
  - `neurova/context/rules_sections.py:83`（完成纪律，模型可见文本先 case）；
  - `neurova/benchmark/cua_eval.py`（行级信号接入 ledger 口径，可选）。
- **改动**：
  1. `verification_ledger`：记录 `effect in (unverifiable, suspected_noop,
     outcome_unknown)` 的动作（action_id/tool/route/target/ts）；按
     `(tenant, session)` 隔离；TTL/会话结束清理。
  2. `computer_verify` 增 `resolves: [action_id...]`：`allPassed=true` 时清除对应
     条目；`allPassed=false` 保留并回带 `unverified_remaining`。
  3. 完成纪律：prompt 增“若 `computer_status.unverified_actions > 0`，DONE 前必须
     用 `computer_verify` 验证目标态并列出被解决的动作；未解决不得宣称完成”。
     先写 eval case（对旧文本失败、新文本通过）。
  4. `planning` 工具不扩状态词表（避免影响全仓计划面）；未核实索引只在
     computer_use 域。
- **红绿验收**：
  - 红灯：`computer_verify` schema 无 `resolves`；绿灯后有且 `allPassed=true` 清除
    对应 ledger 条目。
  - 红灯：`computer_status` 无 `unverified_actions`；绿灯后有计数与最近条目。
  - 红灯：eval case 对旧 prompt 文本失败；改后通过（先 case 后修）。
- **live-verify**：真会话执行一次 `unverifiable` 动作（如后台 PostMessage 点击无
  读回），`computer_status` 计数 1；`computer_verify` 验证目标态并 `resolves`
  该 action_id → 计数 0。
- **影响面/回滚**：新增只读计数与可选参数；prompt 变更走 case 门。回滚点：
  删 ledger/参数/提示词条目。
- **净 LOC 预估**：生产池 +150/−20。
- **依赖**：J1（action_id/effect）。

### J8 评测代码动作车道：`code_exec`（沙箱）

- **证据**：`cua_eval.py:54` 白名单外一律 `invalid`；参照系 AJ 在同基准报告
  代码动作 +19.6 分、步数 −53%、代码比 GUI+CLI 再 +6.1（其配置/模型/任务集公开）；
  本仓 M1/M4 失败与“harness 不能执行模型写的代码”同型（G10）。
- **根因**：评测把“代码形态”整体判非法，无法区分“代码写了非法操作”与“车道不存在”。
- **落点**：
  - `neurova/benchmark/cua_eval.py`（新 `CodeExecEpisodeAdapter` + `CuaFeatureFlags`）；
  - 新增 `neurova/benchmark/cua_code_lane.py`（沙箱执行器 + helper 白名单 + 输出边界）；
  - 外部 OSWorld 适配器（`F:/osworld`，不入仓）增 `code_exec` 解析与提示词；
  - 测试：`tests/unit/benchmark/test_cua_code_lane.py`（新）、
    `test_cua_eval_*` 既有。
- **改动**：
  1. 动作类型：`{"tool":"code_exec","params":{"code":str,"timeout_s":≤300,
     "helpers":{...}}}`；`CodeExecEpisodeAdapter` 与既有 `ToolExecutorEpisodeAdapter`
     并列，共享 `task.check` 判据与 `failure_class` 口径。
  2. 沙箱：`subprocess` + `python -I`；临时 cwd；env 清代理（`HTTP(S)_PROXY/
     ALL_PROXY/NO_PROXY` 及小写）；AST 导入白名单（`time/os/sys/re/json/subprocess/
     pathlib/PIL/pyautogui`，按评测目标裁剪）；**禁 `eval/exec/compile/__import__`**；
     输出截断 12KB；超时 kill 进程组；每步新进程（变量不跨步，文件/应用状态跨步）。
  3. helper：评测目标若为 OSWorld，helper 直接映射 pyautogui（`click/type/key/
     scroll/drag/screenshot/terminate`）；本仓本地评测映射到注入的 `codeRunner`
     （先不落 bridge，见 D7）。
  4. `CuaFeatureFlags`：`enable_code/enable_bash/enable_batch/enable_screenshot_action/
     enable_todo/enable_intent`，默认全 off；评测报告必须带 flags 与步数预算。
  5. 车道 C 的每步结果也产出统一收据（成功/失败/超时/非法），由 adapter 聚合成
     `action_results`，与车道 A/B 同口径。
- **红绿验收**：
  - 红灯：含 `import socket` 的代码 → `invalid`（当前无车道路径先红）。
  - 红灯：死循环代码在 `timeout_s=1` 被 kill，结果 `timed_out=true` 且进程组无残留。
  - 红灯：`print` 超过限制被截断并标记 `truncated=true`。
  - 红灯：两步之间变量不可见（第二步引用第一步变量 → NameError），但文件可见。
  - 红灯：`code_exec` 结果进入 `action_results`，非法/超时不计入有效执行。
- **live-verify**：L1 假执行器全链；L2 真 OSWorld VM 跑 3 个任务（同模型、同预算）
  对比车道 A/B，记录通过率、步数、invalid 率（成本标注，样本小只看方向）。
- **影响面/回滚**：只在评测入口，生产工具面零变化；默认 off。回滚点：删 adapter 与
  沙箱模块、还原 cua_eval。
- **净 LOC 预估**：生产池 +500/−50（最大卡，建议独立评审）。
- **依赖**：J1（收据）；建议在 J1/J2 之后开工。

### J9 UIA 可靠性与进程排除（先评估后实现）

- **证据**：`uiautomation` 仅 `SetGlobalSearchTimeout`（现场验证）；无事务超时；
  无进程排除；无陈旧客户端重建（G11）。
- **根因**：UIA 调用直连 COM，一个卡死应用/桌面切换后陈旧客户端可能拖住整个快照。
- **落点**：`desktop_uia.py` 后端初始化与 `get_window/list_windows/walk`；manager
  `_ensureBackend`；env 配置。
- **改动（最小版）**：
  1. 后端初始化设 `auto.SetGlobalSearchTimeout(seconds)`（`NEUROVA_CU_UIA_SEARCH_TIMEOUT`，
     默认 2s）。
  2. 进程排除：`NEUROVA_CU_EXCLUDE_PROCESSES`（逗号分隔 basename，大小写不敏感）；
     `get_window`/`list_windows`/`walk` 在进入 provider **之前**用
     `QueryFullProcessImageNameW`（ctypes，不新增依赖）取进程名并跳过。
  3. 陈旧重建：后端累计连续 COMError 次数（每次成功清零）；≥5 时标记 stale；
     manager 下次取 backend 时 `reset_desktop_uia_manager()` 重建；当前调用返回
     `backend_error`（retry=retry）。
  4. **不做**事务超时的线程隔离/raw comtypes 替换（见 D8）。
- **红绿验收**：
  - 红灯：后端初始化未调用 `SetGlobalSearchTimeout`；绿灯后有。
  - 红灯：排除名单内进程的窗口在 `list_windows` 不出现且未进入 provider（假
    provider 计数 0）；先红。
  - 红灯：假后端连续 5 次 COMError → manager 重建（新实例 id 变化）；先红。
- **live-verify**：记事本正常快照；把一个已知慢应用加入排除名单，快照仍返回且
  该窗口不出现；正常应用无回归。
- **影响面/回滚**：env 默认不排除任何进程；search timeout 默认 2s 可能影响极慢
  应用（可配置）。回滚点：清 env/还原初始化。
- **净 LOC 预估**：生产池 +150/−20。
- **依赖**：无；建议先做 1 小时实测再决定是否扩到事务超时。

### J10 剪贴板读写：`computer_clipboard`

- **证据**：只有 `computer_paste`（写+Ctrl+V）；无 get/set（G12）。
- **根因**：剪贴板被当成 paste 的附带效果，没有独立读写面。
- **落点**：`neurova/computer_use/__init__.py:597`（既有 `_setClipboardText`，
  **复用，不重写**）+ 同文件新增 `_getClipboardText`；`computer_tools.py` 新
  `_execute_computer_clipboard`；`builtin_tool_schemas.py`；`docs/CUA能力台账.md`；
  测试。
- **改动**：
  1. `mode=get|set`；`set` 直接调既有 `_setClipboardText`（其 64 位
     argtypes/restype 与 3 次退避已活体验证）；新增 `_getClipboardText`：
     `OpenClipboard`（同一退避口径）→ `GetClipboardData(CF_UNICODETEXT)` →
     `GlobalLock` 读宽字符 → `GlobalUnlock`/`CloseClipboard`。**不新建第二份
     Win32 剪贴板声明**。
  2. 返回 `text/length/truncated`（get 上限 64KB，超出截断并标记）；`set` 返回
     `confirmed`（写入成功）或 `suspected_noop`（被其他进程占用，无法验证内容）。
  3. 能力声明：get `readOnly=true`，set `readOnly=false`；set 声明
     `interactive_desktop` 否？剪贴板是全局资源但不动焦点，`concurrentSafe=false`，
     `writeScopes=("shared",)`。
  4. 审计参数/结果打码走既有 `emit_masking`（剪贴板可能含密码）。
- **红绿验收**：
  - 红灯：`computer_clipboard` 未注册；绿灯后注册。
  - 红灯：假 clipboard API 下 set 后 get 返回同文本；OpenClipboard 三次失败 →
    `backend_error`/retry。
  - 红灯：get 超长文本截断并标记；先红。
- **live-verify**：set "hello" → get "hello"；再 `computer_paste` 到记事本，
  内容一致。
- **影响面/回滚**：新增只读/写工具；不影响 paste。回滚点：删工具。
- **净 LOC 预估**：生产池 +180/−20。
- **依赖**：无；可与 J4 并行。

---

## 4. 执行顺序与批次

### 4.1 依赖图

```text
J1 ──┬── J2
     ├── J3
     ├── J4
     ├── J7
     └── J8
J5 ── 独立
J6 ── 独立（默认值变更需 A/B）
J9 ── 独立（先评估）
J10 ─ 独立
```

### 4.2 推荐批次（两条线可并行）

| 批 | 卡 | 目的 | 出口 |
|---|---|---|---|
| 批一（地基） | J1 + J2 | 收据闭合、光标诚实 | 单测 + 真机 unknown 链 |
| 批二（能力） | J4 + J5 | App/窗口 + 区域截图/OCR | 真机启动/激活/resize + 区域 OCR |
| 批三（人机共面） | J3 | 后台优先、用户在场让位 | 真机鼠标移动/后台点击/授权前台 |
| 批四（观察与完成） | J6 + J7 | 树元数据、完成证据 | 真机滑块/CJK 对照 + verify 清账 |
| 批五（评测科学） | J8 | 代码动作车道 A/B | L1 全链 + L2 VM 3 任务 |
| 批六（可靠性/小件） | J9 + J10 | UIA 旋钮、剪贴板 | 真机快照/剪贴板 |

**价值优先顺序（若只能做三批）**：批一 → 批二 → 批五（J8 先做 L1，L2 视成本）。

### 4.3 每卡提交纪律

- 单任务单 commit；正文含 `红灯：`/`绿灯：` 实测输出、`live-verify：` 命令与输出、
  `净 LOC：生产池 +N/−M` 与去向。
- 只 `git commit --only -- <逐文件路径>`；不碰在途文件。
- 新工具/新拒绝码/新 route 必须同步 `docs/CUA能力台账.md`，否则
  `tests/e2e/cua_sim/test_capability_ledger.py` 红。
- 模型可见文本（工具描述/prompt）先 case 后修，case 标注来源（本次计划卡号）。
- 新增红灯测试在转绿前**不得**进 `scripts/ci/protected_tests.txt`；转绿并单跑确定
  全绿后再收录。
- 前端消费不在本批：`computer_status`/新工具先供模型与 REST 诊断；前端面板若要
  展示用户在场/授权态，另开纯消费卡（避免本批扩大到 NeurUI 共享文件）。

---

## 5. 契约与台账同步清单

每张卡开工前先对照以下“同步面”，缺一项即未闭环（R5/R6）：

| 同步面 | 落点 | 触发卡 |
|---|---|---|
| 收据词表/不变式 | `action_result.py` + `test_action_result.py` | J1/J2/J3 |
| 重试建议 | `REFUSAL_RETRY_ADVICE` + `test_action_result_retry_contract.py` | J1/J2/J3 |
| 能力台账 | `docs/CUA能力台账.md` + `test_capability_ledger.py` | 全部新增工具/route/码 |
| 工具 schema/能力声明 | `builtin_tool_schemas.py` + `test_desktop_policy_projection.py` | J3/J4/J7/J10 |
| 前台工具名册 | `computer_use/__init__.py:141` `FOREGROUND_DESKTOP_TOOLS` | J3/J4 |
| 运行档投影 | `runtime_policy.py`（从 schema 投影，自动） | J3/J4/J10 |
| 审计/敏感打码 | `security/desktop_audit.py`、`security/emit_masking.py` | J1/J10 |
| 模型可见文本 case | `neurova/benchmark/computer_use_cases.py` 等 | J3/J5/J7 |
| 索引 | `docs/0-index/README.md` | 本计划与后续新文档 |

---

## 6. 待拍板决策点（含影响面）

> 按 §8：每个问题先给选项后果、代价、不可逆点、影响文件与链路，再给推荐。

### D1 J1 查询面：新工具 vs 扩展 `computer_history`

- A（推荐）新增 `computer_action_status`：只读、窄面、按 action_id 查 journal；
  代价=多一个工具名，需台账登记；不可逆点低。
- B 扩展 `computer_history`：少一个工具，但把“审计历史”和“收据事实”混在一面，
  查询参数与权限口径会打架（R6 风险）。
- C 两者都做：重复读取面，明确违反单一事实源。

### D2 J2 光标失败的重试建议

- A（推荐）`never`：提权/安全桌面需用户介入，重试只会空转；文案点名原因。
- B `retry`：桌面切换/锁屏解锁后可恢复，但模型可能无限重试。
- 不可逆点：拒绝码一旦被消费方按 retry 缓存，改回 never 需扫消费方。

### D3 J3 前台授权模型

- A（推荐）新增 per-session TTL 授权位 + 复用 ApprovalManager 做高风险审批：
  显式、可撤销、可审计；代价=新增模块与 REST 扩展。
- B 只用 ApprovalManager：少一个状态，但每次前台动作都弹审批，体验差且打断用户。
- C 只靠配置/env：无运行时授权，适合单机演示，不适合多租户。

### D4 J4 名称解析优先级

- A（推荐）Start Menu `.lnk` 扫描 + `difflib`：零新依赖、覆盖 Win32/UWP 快捷方式；
  代价=扫描目录有 IO 成本（可缓存 60s）。
- B `shell:AppsFolder`/AUMID：更准的 UWP 身份，但需要 Shell COM 或 PowerShell，
  平台依赖更重。
- C PowerShell `Get-StartApps`：简单但引入子进程与本地化输出解析，脆弱。

### D5 J5 区域坐标契约

- A（推荐）bbox 一律**截图像素绝对坐标**（相对虚拟屏左上角，与 `computer_click`
  输入同一空间）+ 回显 `region`/`virtual_origin`：消费方不用二次换算，与全屏
  结果同构；代价=OCR 后处理加 `region.x/y`。
- B bbox 区域相对坐标 + `space="region_pixels"`：保留裁剪图语义，但模型/消费方
  必须记住加 region 偏移，易混。

### D6 J6 词元合并默认值

- A（推荐）默认 off，先做 A/B 与 token 实测，再翻默认 on：零回归；代价=收益延迟。
- B 默认 on：立刻省 token，但会改变 index 语义（合并后旧 index 失效），
  可能打破既有脚本/测试。

### D7 J8 代码车道范围

- A（推荐）先只接 OSWorld 外部适配器 + cua_eval 的 `codeRunner` 注入：
  验证机制、零生产风险；代价=本仓本地链路暂不能用代码车道。
- B 同时做本地 sandbox bridge（代码回调 `computer_*` 工具）：收益更大，但需要
  同步 RPC/超时/权限/审计一整套，工期显著增加。
- C 生产开放：多租户下不可接受，直接否。

### D8 J9 UIA 超时路线

- A（推荐）`SetGlobalSearchTimeout` + 进程排除 + 陈旧重建：低风险、可测；
  代价=不能覆盖单次属性读事务超时。
- B 线程隔离 + 超时放弃：能覆盖事务，但被放弃的 COM 线程/公寓状态不可控，
  泄漏与后续调用风险高。
- C 换 raw comtypes 自封装 UIA：控制力最强，但等于重写后端，远超本批。

---

## 7. 验收总表（Definition of Done）

一张卡算完成，必须同时满足：

1. **红灯证据**：新增测试在旧实现上失败，输出原文进提交说明。
2. **绿灯证据**：最小实现后同套测试通过；不降级断言、不吞异常。
3. **A/B 零新增失败**：动共享文件前回退跑基线，恢复后同套对比，失败集合零新增。
4. **live-verify**：真桌面/真后端证据（命令 + 输出原文）；不是单测代替。
5. **契约同步**：`action_result`/retry/CUA 台账/能力声明/索引逐项对账。
6. **租户用例**：新增状态/查询含跨租户负向用例，跨租户 fail-closed。
7. **净 LOC 与去向**：生产池数字 + 逐条位置；测试代码不计入。
8. **回滚开关**：行为变更卡（J3/J6/J8）必须有 env/配置回滚点并验证。

---

## 8. 不做什么

- **不搬 21 工具的完整工具面**：PowerShell/FileSystem/Scrape/Registry/Process/
  Notification 与本仓既有 `computer_shell`/`run_code`/browser/web_fetch 重复，
  违反 R6；只吸收 App/窗口、区域截图、树元数据、光标诚实、UIA 旋钮。
- **不在生产多租户开放任意 Python**：代码车道只在评测/审批沙箱（D7-A）。
- **不新建第二套动作账本**：复用 `core/tool_call_journal`；不新建 `action_journal.py`。
- **不新建第二套计划/待办系统**：复用 `planning`；未核实索引只在 computer_use 域。
- **不吞物理输入**：只在“前台输入”这一侧让位，后台动作照常；人不被静默屏蔽。
- **不替换 uiautomation 为 raw comtypes**：本批不做后端重写（D8-C）。
- **不直接比较跨基准分数**：本仓 OSWorld v1 子集与外部报告的任务集/模型/配置不同；
  只做同任务、同模型、同预算的 A/B。
- **不无 case 改模型可见文本**：工具描述/prompt 改动一律先红后绿。
- **不引入新的第三方依赖**：J4/J9/J10 用标准库 + ctypes；词元/名称匹配用
  `difflib`，不引入 fuzzy 库。

---

## 9. 风险登记

| 风险 | 触发卡 | 处置 |
|---|---|---|
| 前台让位过严导致 Agent 不可用 | J3 | 后台优先 + 授权位 + `NEUROVA_CU_USER_PRESENCE=off` 回滚 |
| `GetLastInputInfo` 在远程/服务会话不可靠 | J3 | 返回 None＝未知，不阻断后台；前台仍要求授权；远程平面单独评估 |
| Start Menu 扫描慢/多语言名歧义 | J4 | 60s 缓存 + 唯一匹配；多匹配 `ambiguous_ref`，不猜 |
| 区域截图坐标偏移错位 | J5 | bbox 一律绝对坐标 + `origin` 回显；偏移用假图红测 |
| 词元合并改变 index 语义 | J6 | 默认 off；合并后要求重快照；A/B 后再翻默认 |
| 代码沙箱逃逸/资源耗尽 | J8 | `-I`、AST 白名单、进程组 kill、输出/超时上限、仅评测入口 |
| journal 查询泄露跨用户结果 | J1 | 三段键 + 归属校验 + 跨租户负向测试 |
| 新拒绝码未同步消费方 | J1/J2/J3 | 词表守卫 + CUA 台账 e2e + R5 扫荡清单 |
| UIA search timeout 过短影响慢应用 | J9 | 默认 2s 可配；先实测再定 |

---

## 10. 执行记录（待实施）

| 卡 | commit | 红灯 | 绿灯 | live-verify | 备注 |
|---|---|---|---|---|---|
| J1 | 本笔 | 11F/1P（`test_action_receipt_unknown.py`：outcome_unknown 越界、attach 缺失、journal 无 action_id、状态工具未注册/未实现） | 13/13（新增 13 项）；相邻 179 passed（含 retry_discipline/action_result/journal/schema 对账） | 真 ToolExecutor+真 SQLite journal：TimeoutError→unknown；同参重试被 U11 闸拦下并回带 action_id + outcome_unknown；`computer_action_status` 查到 status=unknown/effect=outcome_unknown | 复用既有 journal（R6 不新建账本）；U11 闸同批补收据（R5） |
| J2 | 本笔 | 3F（`test_cursor_honesty.py`：光标失败仍走点击、`set_value` 全局键入失败仍报 success、`_positionCursor` 不存在） | 3/3；相邻 63 passed（desktop_uia/action_result/retry_contract/capability_ledger） | 真机 `_positionCursor(961,311)` → SetCursorPos 成功且 GetCursorPos 匹配；恢复原坐标一致；失败路径由单测注入（安全桌面不可编程制造） | 拒绝码 `cursor_unavailable` 进词表/retry/台账；`set_value` 兜底不再假成功 |
| J3 | 本笔 | 2F（user_control 未进词表；未知活动被真实探测覆盖） | 10/10；相邻 75 passed + desktop control API 8 passed | 真机 GetLastInputInfo 连续采样 age 0–0.015s（会话持续有输入）→ user_control；grant 后 allowed(grant)；idle 路径用注入 11s 单测覆盖（本机无法静置 10s）；REST grant/revoke 已挂 | 灰度默认 off（显式 `NEUROVA_CU_USER_PRESENCE=1` 启用），避免存量 foreground A/B 变化；风险登记已记 |
| J4 | 本笔 | 8F（`test_window_ops.py` 模块不存在；随后工具级 4F：MRO/type 构造、ambiguous/ref_not_found/suspected_noop 未接线） | 12/12；相邻 134 passed（policy projection / tool faces / param 白名单 / action_result 含新 route / schema-dispatch / capability ledger） | 真机 Notepad：launchExecutable 成功；窗口出现；activate confirmed；resize confirmed 且读回 (120,120,800,600)；进程已清理 | 新 route `win32`；launch 声明 arbitrary_command（高危档）/window_control 中档；多匹配不猜 |
| J5 | 本笔 | 5F（`test_region_capture.py`：manager 无 all_screens、截图工具无 region、非法 region 未拒、OCR 不传 region、裁剪偏移缺失） | 5/5；相邻 49 passed（screen_ocr/screenshot_meta/downscale/param 白名单/工具面/schema 对账） | 真机：region(0,0,320,200) 截图尺寸精确 320×200；OCR 5 块，bbox 绝对坐标且落在区域内，space=screenshot_pixels_absolute | 现场读 Pillow 源码确认 bbox 需加虚拟屏 origin；OCR bbox 是 [l,t,w,h]，偏移只加 l/t（live-verify 抓出并修正） |
| J6 | 本笔 | 4F（`test_tree_metadata.py`：状态元数据/action 提示/词元合并/零面积过滤均缺失） | 4/4；相邻 40 passed（desktop_uia/depth honesty/coordinate chain） | 真机 Notepad 快照 72 元素全部带 action 提示、无截断；range/toggle/expand/selected/shortcut 与 CJK/Latin 合并由假控件单测覆盖（Notepad 无 word 节点，合并无缩减） | 零面积过滤默认 on（env 可关）；词元合并默认 off（opt-in，R7 先对照） |
| J7 | 本笔 | 1 collection error（`verification_ledger` 模块缺失，红灯实证） | 4/4；相邻 42 passed（ratchet/eval cases/delivery policy/param 白名单/tool faces） | 真 Notepad 链：launch unverifiable → status 计 1（带 key）→ verify(window_title) allPassed → resolves 清账计 0 | 规则段改写净 -6（596→590，棘轮不升）；tools +91 走 WAIVERS 留痕（6 新工具）；无 action_id 的条目按 tool:effect:target 折叠键清账 |
| J8 | 本笔 | 14F（`test_cua_code_lane.py`：模块缺失；导入白名单/恒禁调用/批量语句/helper 开关/terminate 字面量/沙箱四契约/适配器口径全缺） | 14/14；cua_eval 回归 48 passed（单车道/规划器零破坏） | 真沙箱：calc 42 + proxy=None + 死循环 1s kill（duration<3s）；适配器真链：合法步真 pyautogui 执行 + 真截图步后/终态帧（376KB），2 个 invalid 步未触达沙箱 | L2 OSWorld VM A/B 未跑（外部 VM/成本），留排期；生产工具面零变化，flags 默认全关 |
| J9 | 本笔 | 5F（`test_uia_reliability.py`：env 解析/pid 排除/timeout 设置/重建阈值均缺失） | 5/5；相邻 60 passed（desktop_uia 全家/depth/CLI resume/providers/cursor） | 真机：`_processNameByPid(self)=python.exe`（QueryFullProcessImageNameW 真链）、env 排除自身生效、真 backend `list_windows` 15 行零异常 | 事务超时/线程隔离未做（D8-A 口径：先最小版）；重建=单例重置，当前调用如实 backend_error |
| J10 | 本笔 | 7F（`test_clipboard_tools.py`：_getClipboardText/两工具/注册/策略钉住均缺失） | 7/7；相邻 133 passed（policy projection/tool faces/param 白名单/action_result/schema-dispatch/capability ledger） | 真机 Win32 剪贴板：set→get 回读一致（confirmed+value_readback）；5000 字符截断标记；空串清空 | 写入器复用既有实现（R6 不重写 64 位 argtypes）；读工具只读档、写工具中档 |

> 实施时把每卡的实测输出原文补进本表；未补＝未完成（R4）。

**收尾全量回归（2026-12-04）**：`tests/unit/computer_use` + `tests/unit/benchmark`
+ `tests/unit/evals` + journal/retry/schema-ratchet/rules + `tests/e2e/cua_sim`
合计 **1540 passed、1 failed、2 skipped**。唯一失败
`test_target_generation.py::TestManagerTargetPassthrough::test_manager_target_ops_passthrough`
在批前基线 `146574d2e` 的临时 worktree 上**同跑同红**（guardrail 复核需 LLM key，
本机无 key → 导航被拒），属预存环境失败，非本批新增（A/B 零新增成立）。
