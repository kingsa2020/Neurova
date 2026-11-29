# 聊天与上下文三大管线拆分实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在不改变聊天、流式、渠道、身份、会话 owner、usage 与后台后处理语义的前提下，把三个超大文件拆成可独立阅读和验收的领域 mixin，并建立只降不升的尺寸棘轮。

**Architecture:** 三个公共类保留原名、构造、实例状态、ContextVar 和主编排；行为方法机械迁入领域 mixin，已有独立实现只复用不复制。公共类经 MRO 暴露全部原方法，façade 只保留兼容再导出与必要薄委托。

**Tech Stack:** Python 3.12、pytest、AST、FastAPI/TestClient、真实 app lifespan、SQLite、ContextVar、asyncio。

**Spec:** `docs/specs/2026-11-29-chat-context-pipeline-decomposition-design.md`

## Global Constraints

- 只改本阶段点名文件；工作树含其他会话改动，严禁 `git add -A`。
- 当前文档交付不提交；实施阶段每批是否提交由用户明确授权，提交时必须 `git commit --only -- <逐文件路径>`。
- 生产代码命名沿用 camelCase/PascalCase；新测试名可用 pytest 已配置的驼峰形式。
- 每个新 mixin 不得 import `agent_core` 或三个 façade；共享类型从 `chat_context.py`/`post_chat_contracts.py` 导入。需要 Agent 时继续用 `agent_ref`，可选重依赖保持惰性 import。
- 发送者身份、会话 owner、usage 三元归属不得新增第二事实源。
- 每批先写结构/行为红灯并实证，再机械迁移；业务方法默认 AST 等价，确需拆巨方法时另做调用序列与行为特征验证。
- 共享文件 A/B 必须可恢复：只替换点名文件，`finally` 恢复当前内容，只比较 `FAILED tests/` 集合。
- 真实活验必须隔离数据根与成本库，记录启动/请求 ERROR、外部根逐文件指纹、写进程证据和显式资源关闭；只有同一外来 PID（创建时间相同）在前后持续存在且数据根覆盖变更路径时，才登记为并发服务干扰，未归属变更仍判红。
- 兼容再导出必须与 owner 同一对象；不得留下第二份实现。
- 每 Phase 开始记录点名文件的 diff；验收失败时只撤销本 Phase 新增 mixin、façade/消费方改动和测试，不触碰其他会话文件。

---

## 0. 三文件现状与迁移协议

### 0.1 基线

| 文件 | 行数 | 字节 | 当前类 |
|---|---:|---:|---|
| `neurova/context/orchestrator.py` | 4746 | 256646 | `ContextOrchestrator` |
| `neurova/agent/chat_pipeline.py` | 3893 | 202832 | `ChatContext`、`ChatPipeline` |
| `neurova/post_chat_pipeline.py` | 3926 | 192138 | `PostChatPipeline` |

`perf_gate` 当前既存失败：`chat_pipeline.py` 202832B > 165000B。计划最终必须转绿，不得靠抬上限绕过。

### 0.2 机械迁移协议

每个 Phase 按以下顺序执行：

1. 用 AST 记录原方法/函数的签名、装饰器、起止行和 `ast.dump(include_attributes=False)`。
2. 新建 mixin，只写模块头、必要 import 和原方法体；方法缩进 dedent 后重新 indent 到类体。
3. façade 删除原实现，继承新 mixin；模块级符号用 `from neurova.context.orchestrator_tools import render_tools_description as render_tools_description` 这类显式再导出保持同一对象。
4. 对迁移符号做 AST 等价比较；兼容调用点允许的归一化必须在验证脚本中逐条列出。
5. 运行本 Phase 专项、扩大回归、静态门禁和真实活验。
6. 独立审查通过后，才进入下一 Phase。

不得先改消费方再删旧实现；不得用空 `pass` 或恒真断言冒充迁移。

### 0.3 可恢复 A/B runner 契约

Task 0 新建的 `tests/runners/pipeline_split_ab.py` 只实现三个模式，不调用 git、不读取未点名文件。`baseline` 可带 `--against <旧JSON>`，此时额外计算并输出 `new_failures`：

```bash
# 迁移前：保存本 Phase 点名文件的字节与 SHA-256
.venv/Scripts/python.exe tests/runners/pipeline_split_ab.py snapshot --phase P1 --files neurova/context/orchestrator.py

# 迁移后：在 finally 中恢复当前内容，分别跑迁移前/后同一 suite
.venv/Scripts/python.exe tests/runners/pipeline_split_ab.py compare --phase P1 --files neurova/context/orchestrator.py neurova/context/orchestrator_tools.py neurova/tool_layers/skill_tools.py --output artifacts/pipeline-split/P1-ab.json -- tests/unit/context/test_tool_surface_contracts.py tests/unit/context/test_tool_catalog_stability.py tests/unit/context/test_browserCapabilityIsWired.py -q
```

- `snapshot` 默认写 `artifacts/pipeline-split/<phase>-before/`（保留点名文件原始字节）与 `manifest.json`（路径、exists、SHA-256、解释器）；拒绝覆盖已有 phase，确需重跑先由执行者显式指定新的 phase 后缀，不删除旧证据。
- `compare` 先获取跨平台独占锁文件 `artifacts/pipeline-split/.ab.lock`（Windows `msvcrt`、POSIX `fcntl`，非阻塞）；锁被占用立即非零退出。持锁期间才允许读取/恢复点名文件，非协作进程不受锁保护，因此每次写入与恢复前都必须复核 SHA-256。
- `compare` 先把 current 持久化到 `artifacts/pipeline-split/<phase>-current/` 并写 `in_progress` 标记，复核磁盘与 current 备份一致后，才按 before 写回或删除本 Phase 新增文件 → 跑 suite → `finally` 复核磁盘仍等于 before 状态，再按 current 恢复/删除并校验 SHA-256 → 写 `restored` → 跑 suite → 解析两组 `FAILED tests/` → 输出 JSON。若发现旧 `in_progress` 标记，拒绝覆盖并报告精确恢复目录，由执行者先恢复再重跑。
- 任一哈希不一致即判定并发冲突：把磁盘新内容保存到 `<phase>-conflict/`，禁止覆盖，非零退出并在 JSON 的 `conflicts` 点名；不得用旧备份覆盖其他会话改动。
- 任何写入、恢复或子进程异常都必须非零退出；JSON 至少含 `before`/`after` 的 `returncode`、`output`、`failed`、`sha256`，以及 `new_failures`、`resolved_failures`、`restored`、`conflicts`。
- `new_failures` 非空、`restored != true`、解释器不是 `.venv/Scripts/python.exe` 均判定失败。既存失败可保留，但必须逐名相同。
- 证据落 `artifacts/pipeline-split/`；runner 自行创建输出父目录。审计报告引用 JSON 与关键输出，不只写“A/B 通过”。

每个 Task 的“A/B”步骤都使用上述 `snapshot/compare`，`--files` 只填该 Task 点名文件，`--` 后填该 Task 的专项 suite；Task 13 再与 P0 全量失败基线比较。

### 0.4 真实活验入口与隔离契约

Task 0 新建 `tests/manual/pipelineSplitLive.py`，统一真实活验；不得复用 9527 常驻实例。runner 在 import 任何 `neurova.*` 前记录继承路径，显式清除 `NEUROVA_DATA_DIR`、`NEUROVA_AGENT_WORKSPACES_DIR`、`NEUROVA_LLM_COST_DB`、`NEUROVA_RSI_RECEIPTS`、`NEUROVA_EVOLUTION_ROLLBACK`，再创建本轮临时绝对根并调用 `tests.manual._liveVerifyIsolation.isolatedDataRoot()` 复验单点落点；成本库路径显式指向该临时根。使用独立端口（默认 19527）、`NEUROVA_LLM_MOCK=1`、临时引导账号，并清除大小写代理变量。全新临时根仍可能带默认启用的 filesystem MCP，因此必须经生产 `SharedConfigManager.remove_mcp_server()` 清空并复验；LLM provider 必须经生产 `LLMProviderManager.update_provider()` 写入临时根 `llm/providers.json`，本地 dummy key 与 `http://127.0.0.1:9/v1` 只用于 mock 活验，不访问外部模型。还必须用生产解析器核对 data/workspace/cost/RSI/evolution 实际落点均在本轮临时根内，否则未开始就判红。

```bash
# 真 app 子进程 + 登录 + /api/v1/chat + /api/v1/chat/stream + 日志 ERROR 检查
.venv/Scripts/python.exe tests/manual/pipelineSplitLive.py --scenario all --output artifacts/pipeline-split/P0-live.json

# 单领域活验，Phase 中点名运行
.venv/Scripts/python.exe tests/manual/pipelineSplitLive.py --scenario context --output artifacts/pipeline-split/P1-live.json
.venv/Scripts/python.exe tests/manual/pipelineSplitLive.py --scenario stream --output artifacts/pipeline-split/P12-live.json
```

runner 分两段：HTTP 段启动真 app 子进程（`start_server.py --backend`，`NEUROVA_PORT=19527`）→ `/health` → 登录 → Bearer HTTP/WS → SSE 解析 → 显式关停；进程内段使用真实 `ChatPipeline`/`PostChatPipeline`/MemCore 与真实渠道/反馈装配，只把 LLM、ASR/TTS 和渠道出站平台替换为本地确定性桩。JSON 至少含 `ok`、`failures`、`statuses`、`startup_error_count`、`unexpected_error_count`、`expected_error_matches`、`data_root`、`resolved_roots`、`external_roots_before/after`、`external_writers_before/after`、`external_root_changes`、`external_changed_paths`、`attributed_external_changes`、`unattributed_external_changes`、`process_reaped`；关停、未归属外部变更、非预期 ERROR 或场景跳过均非零退出。失败场景若走 HTTP，`Chat error:` 必须登记为预期错误并精确匹配一次，其他 ERROR 仍判红。

外部根按逐文件 SHA-256 比较，不只比较整根摘要。写进程快照只接收仓库 `start_server.py` 或指向 `neurova.*` 的 uvicorn 进程，记录 PID、创建时间、cwd、命令行、数据根与工作区根，并排除 runner 自身及其后代。归属要求同一 PID 的创建时间前后相同、数据根/工作区根未变且覆盖精确变更路径；PID 复用、进程中途退出、根不匹配、无权读取进程环境或路径在根外都保持未归属。同机常驻后端因此可以留下可审计的 `attributed_external_changes`，不得删除、覆盖或恢复其真实数据，也不得把外来写入洗成“指纹未变”。

| scenario | 真实路径 | 必查结果 |
|---|---|---|
| `context` | 真 `ContextOrchestrator.build_context` 探针 + 普通聊天 | system/developer/window/envelope 段序、身份不新增参数 |
| `chat` | `POST /api/v1/chat`，`{"message":"...","agent_id":"default"}` | 2xx、回复非空、会话只落一条 assistant |
| `stream` | `POST /api/v1/chat/stream`，同 payload | start 帧有 session_id、content 非空、恰好一个 done |
| `console` | 登录后 `POST /api/v1/console/chat` | SSE 首个 data 事件含 mock 回显 |
| `console_ws` | `websockets.sync.client` 连 `ws://127.0.0.1:19527/api/v1/console/ws/pipeline-split?token=<JWT>`，发送 ping | 真 WebSocket 返回 `{"type":"pong"}`，不启真实前端 |
| `channel` | 真实渠道 ingress/router + 真实 `Agent.chat`；仅出站平台用 127.0.0.1 桩，ASR/TTS 用 Mock | 消息进入真实管线并回写；`channelVoiceRoundTrip_live.py` 的桩 `agent.chat` 只能作辅助，不能充当本场景 |
| `failure` | 进程内真 `ChatPipeline` + 真 MemCore，循环桩在 LLM 边界抛错 | 失败轮只补一条 assistant、`post_chat_ran` 不重复落盘；若改走 HTTP，预期 `Chat error:` 精确匹配一次 |
| `feedback` | 真聊天后调用真实 feedback 服务/端点，并读回反思、lineage、温度与结晶记录 | 四项均有真实写入与读取，禁止只检查调用次数 |
| `drain` | 真 `ChatPipeline` → 真 `PostChatPipeline.process()` → 真 `drain_background()` | 后台任务集合清空、无悬挂任务、摘要字段不变；`anthropicLoopStreamLive.py` 未覆盖 process/drain，不能单独充当证据 |
| `all` | 上述全集 | `ok=true`、`failures=[]`、启动 ERROR=0、非预期 ERROR=0、预期错误精确匹配、无未归属外部变更 |

现有可复用探针：`tests/manual/voiceContextInjectionLive.py`（真 orchestrator）、`tests/manual/channelVoiceRoundTrip_live.py`（仅渠道语音接缝，agent.chat 为桩）、`tests/manual/anthropicLoopStreamLive.py`（仅 loop/save_session，未覆盖 process/drain）、`tests/manual/liveIsolationSinglePointCoversBothRoots_b82.py`（真 app+TestClient+JWT 与仓内两根指纹）。新 runner 必须补齐真实 channel/feedback/failure/drain 场景；探针覆盖不足时如实判红，不把单元测试或桩调用冒充活验。

---

## Task 0: 建立契约、patch 清单与尺寸棘轮

**Files:**
- Create: `tests/unit/context/test_orchestrator_layout.py`
- Create: `tests/unit/agent/test_chat_pipeline_layout.py`
- Create: `tests/unit/agent/test_post_chat_pipeline_layout.py`
- Create: `tests/unit/agent/test_pipeline_split_ab.py`
- Create: `tests/unit/agent/test_pipeline_split_live.py`
- Create: `tests/unit/agent/pipeline_size_baseline.json`
- Create: `tests/runners/pipeline_split_ab.py`
- Create: `tests/manual/pipelineSplitLive.py`
- Modify: `scripts/ci/protected_tests.txt`（仅在五个新测试文件逐文件单跑全绿后）

**Interfaces:**
- Consumes: 三个现有公共类与当前实测尺寸。
- Produces: 后续 Phase 共用的方法 owner、签名、旧导入和 patch 目标判据。

**Task 0 实测（2026-11-29）**：五个测试文件合计 32 passed；扩大回归 `4472 passed、19 failed、17 skipped`，19 条既存失败逐名保存在 `artifacts/pipeline-split/P0-baseline.json`；完整活验 `artifacts/pipeline-split/P0-live.json` 为 `ok=true`、`failures=[]`、启动/非预期 ERROR=0、`unattributed_external_changes=[]`、自启进程已回收。五个测试逐文件通过 `protected_tests_admission_check.py`，索引与分片 2/3 已同步；跟踪守卫 15 passed。三个生产文件在 Task 0 未修改。

- [x] **Step 1: 写常驻契约与一次性目标探针**

每个布局文件至少包含以下判据：

```python
def testPublicClassRetainsOriginalNameAndOwner():
    module = import_module("neurova.context.orchestrator")
    assert module.ContextOrchestrator.__name__ == "ContextOrchestrator"
    assert module.ContextOrchestrator.__module__ == "neurova.context.orchestrator"
```

Chat/Post 文件分别断言 `ChatContext`、`ChatPipeline`、`PostChatPipeline`、`StepStatus`、`StepResult`、`resolveSessionOwner` 的旧导入存在；记录当前方法签名与 `__module__` 快照。常驻尺寸判据读取 `history[-1]`。另用一次性 Python 探针断言 4746/3893/3926 已分别达到 450/500/700，作为本任务的期望行为红灯。

两个 runner 也先写测试：`test_pipeline_split_ab.py` 覆盖 snapshot 拒绝覆盖、before/current 恢复、新文件删除与恢复、`FAILED tests/` 差集、非项目解释器拒绝、独占锁冲突、写入/恢复前哈希变化不覆盖并留存 conflict；`test_pipeline_split_live.py` 覆盖 SSE start/content/done 解析、重复 done 判红、console WS ping/pong 帧、隔离根在导入前设置、继承路径环境变量清除、ERROR 分类与进程回收字段。测试只调用 runner 纯函数/临时目录，不启动真服务。

- [x] **Step 2: 实证红灯**

```bash
.venv/Scripts/python.exe -c "from pathlib import Path; files=['neurova/context/orchestrator.py','neurova/agent/chat_pipeline.py','neurova/post_chat_pipeline.py']; limits=[450,500,700]; assert all(len(Path(p).read_text(encoding='utf-8').splitlines()) <= n for p,n in zip(files,limits)), [(p,len(Path(p).read_text(encoding='utf-8').splitlines()),n) for p,n in zip(files,limits)]"
.venv/Scripts/python.exe -m pytest tests/unit/context/test_orchestrator_layout.py tests/unit/agent/test_chat_pipeline_layout.py tests/unit/agent/test_post_chat_pipeline_layout.py tests/unit/agent/test_pipeline_split_ab.py tests/unit/agent/test_pipeline_split_live.py -q
```

Expected: 第一行目标探针因当前超目标失败；布局测试在基线文件写入前只允许因基线缺失失败；runner 测试只允许因 runner 尚不存在失败，不得有语法或 import 错误。

- [x] **Step 3: 实现两个 runner 并转绿**

按 0.3/0.4 契约实现 `pipeline_split_ab.py` 与 `pipelineSplitLive.py` 的完整 CLI；单元测试只覆盖纯函数与临时目录，不启动真服务，真实服务行为由 Step 6 活验。运行 Step 2 的 pytest 命令，Expected: 5 个新测试文件全绿。

- [x] **Step 4: 只落基线，不改生产代码**

将当前实测值写入 `pipeline_size_baseline.json` 的 `history[0]`，`goal` 写 450/500/700。常驻尺寸判据改为读取 `history[-1]`，因此本步转绿；最终目标由 Task 13 验收，不要求当前达标。

- [x] **Step 5: 保存扩大回归失败基线**

```bash
.venv/Scripts/python.exe tests/runners/pipeline_split_ab.py baseline --phase P0 --output artifacts/pipeline-split/P0-baseline.json -- tests/unit/context tests/unit/agent tests/unit/core/test_post_chat_pipeline_bugfix.py tests/unit/core/test_identityChannelMergedToOneSource.py tests/integration/test_chat_pipeline_basic.py -q
```

runner 必须保存 pytest 退出码、输出原文、排序后的 `FAILED tests/` 列表和环境解释器路径；非零退出如实保留，不把既存失败洗成通过。后续每 Phase 的 A/B 与 Task 13 扩大回归都与该失败集合逐名比较。

- [x] **Step 6: 保存真实活验基线**

```bash
.venv/Scripts/python.exe tests/manual/pipelineSplitLive.py --scenario all --output artifacts/pipeline-split/P0-live.json
```

Expected: `ok=true`、`failures=[]`、启动 ERROR=0、非预期 ERROR=0、`unattributed_external_changes=[]`；既存失败如实保留并登记，不修改生产代码来掩盖。streaming 场景既存 `Failed to save trace` 序列化 ERROR 按场景各一条登记进 `known_baseline_errors`，不得放宽其他 ERROR。

- [x] **Step 7: 验证基线**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/context/test_orchestrator_layout.py tests/unit/agent/test_chat_pipeline_layout.py tests/unit/agent/test_post_chat_pipeline_layout.py tests/unit/agent/test_pipeline_split_ab.py tests/unit/agent/test_pipeline_split_live.py -q
```

Expected: 全绿。

- [x] **Step 8: 记录 patch 与源码守卫清单**

至少锁定：`_build_tools_for_llm`、`render_tools_description`、`datetime`、`_VECTOR_CACHES`、`composeUnparseableAttachmentNotice`、`_COOLDOWN_REPLAY_LIMIT`、`run_skill_evolution_pass`、`_adminOwnerId`、三个类的 `_step_*` 方法。清单须来自真实 `patch()`/`monkeypatch` 搜索结果。另记录 `inspect.getsource`、AST 节点预算和源码字符串守卫，逐条指定迁移后的真实 owner，不得保留指向 façade 的假引用；按 Appendix E 字段写入 `artifacts/pipeline-split/P0-guards.json`。

- [x] **Step 9: 提交门**

五个新测试文件逐文件单跑全绿后已加入 `protected_tests.txt`；当前不提交。

---

## Task 1: 拆出 Context 工具聚合、门控与渲染

**Files:**
- Create: `neurova/context/orchestrator_tools.py`
- Modify: `neurova/context/orchestrator.py`
- Modify: `neurova/tool_layers/skill_tools.py`
- Test: `tests/unit/context/test_tool_surface_contracts.py`、`test_tool_catalog_stability.py`、`test_browserCapabilityIsWired.py`、`tests/unit/context/test_tool_search_budget.py`

**Interfaces:**
- Consumes: `ContextOrchestrator._agent`、tool router、skill registry、MCP/workflow、tool search。
- Produces: `ContextToolsMixin`、`render_tools_description`、`_build_tools_for_llm`、`_VECTOR_CACHES`。

- [x] **Step 1: 写 owner 红灯**

```python
def testToolSymbolsHaveSingleOwner():
    facade = import_module("neurova.context.orchestrator")
    owner = import_module("neurova.context.orchestrator_tools")
    assert facade.render_tools_description is owner.render_tools_description
    assert facade._build_tools_for_llm is owner._build_tools_for_llm
    assert facade._VECTOR_CACHES is owner._VECTOR_CACHES
    assert ContextOrchestrator._apply_tool_lifecycle.__module__.endswith("orchestrator_tools")
```

- [x] **Step 2: 实证红灯**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/context/test_orchestrator_layout.py::testToolSymbolsHaveSingleOwner -q
```

Expected: `orchestrator_tools` 尚不存在或 owner 不匹配。

- [x] **Step 3: 机械迁移**

迁入 `ContextToolsMixin`：`_apply_tool_lifecycle`、`_browserCapabilitySection`、`_apply_visibility_gate`、`_apply_member_allowlist`、`_apply_tool_search_compaction`。迁入模块级：`get_tool_call_format_hint`、`render_tools_description`、`_build_tools_for_llm`、`_VECTOR_CACHES`。`build_tools_for_llm()` 与 `get_tools_description()` 留在 façade，继续读取 façade 模块级符号，确保旧模块 patch 仍生效。`skill_tools.py` 从 `orchestrator_tools` 导入 `_VECTOR_CACHES`，façade 只再导出同一对象。

- [x] **Step 4: 专项验证**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/context/test_tool_surface_contracts.py tests/unit/context/test_tool_catalog_stability.py tests/unit/context/test_browserCapabilityIsWired.py tests/unit/context/test_tool_search_budget.py tests/unit/context/test_orchestrator_layout.py -q
```

Expected: 全绿；工具顺序、白名单、可见性、search compaction 不变。

- [x] **Step 5: A/B 与活验**

对 `orchestrator.py`、`orchestrator_tools.py`、`skill_tools.py` 做可恢复 A/B；真实 app 中调用 `context_status` 与一次带工具的聊天，确认工具 schema 顺序和数量不变。

- [x] **Step 6: 更新棘轮**

记录本 Phase 三文件实测尺寸；只降不升。独立审查无 Critical/Important 后进入下一 Phase。

---

## Task 2: 拆出 Chat 附件与视觉轮

**Files:**
- Create: `neurova/agent/chat_context.py`、`neurova/agent/chat_attachments.py`
- Modify: `neurova/agent/chat_pipeline.py`
- Test: `tests/unit/test_chat_attachment_inject.py`、`tests/unit/agent/test_attachment_handle_injection.py`、`test_audioAttachmentTranscriptReachesTheTurn.py`、`test_videoAttachmentReachesTheTurn.py`、`tests/unit/llm/test_requestTypeCapabilityMappingSingleSource.py`

**Interfaces:**
- Consumes: `ChatContext`、attachment_turn_injection、files_api、ASR、vision routing overlay。
- Produces: `ChatContext` 独立 owner、`ChatAttachmentMixin`、附件 notice 与类型常量再导出。

- [x] **Step 1: 写 owner 红灯**

```python
def testAttachmentMethodsMoveWithoutLosingPatchSeam(monkeypatch):
    facade = import_module("neurova.agent.chat_pipeline")
    contextOwner = import_module("neurova.agent.chat_context")
    assert facade.ChatContext is contextOwner.ChatContext
    assert ChatPipeline._step_inject_attachments.__module__.endswith("chat_attachments")
    pipeline = object.__new__(ChatPipeline)
    monkeypatch.setattr(pipeline, "_read_attachment_bytes", lambda _fid: b"probe")
    assert pipeline._read_attachment_bytes("fid") == b"probe"
    monkeypatch.setattr(facade, "composeUnparseableAttachmentNotice", lambda **_kwargs: "patched")
    attachment = {"file_id": "file_abc123", "filename": "memory.db", "file_type": "file"}
    text, _ = pipeline._inject_attachments_into_input("看看", [attachment])
    assert "patched" in text
```

- [x] **Step 2: 实证红灯**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_chat_pipeline_layout.py::testAttachmentMethodsMoveWithoutLosingPatchSeam -q
```

Expected: 方法仍在 `chat_pipeline`。

- [x] **Step 3: 机械迁移**

先将 `ChatContext` 原样迁入 `chat_context.py`，façade `from neurova.agent.chat_context import ChatContext as ChatContext` 再导出同一类；所有 chat mixin 从 owner 导入，禁止字符串注解或 façade 循环 import。`ChatContext.__module__` 是唯一允许变化的类型元数据，字段、默认值、dataclass 行为与旧 import 路径必须不变。

迁入 `ChatAttachmentMixin`：`_step_inject_attachments`、`_extractAttachmentFrames`、`_resolveAttachmentFrames`、`_transcribeAttachmentAudio`、`_resolveAttachmentTranscripts`、`_flush_vision_attachments`、`_apply_image_retention`、`_resolveImageKeepWindow`、`_current_model_name`、`_maybe_activate_vision_routing`、`_clear_vision_routing`、`_read_attachment_bytes`、`_inject_attachments_into_input`、`_apply_vision_attachments`。模块级 `composeUnparseableAttachmentNotice` 迁到 `chat_attachments.py`，façade 再导出同一函数；`AUDIO_ATTACHMENT_FILE_TYPES`、`MEDIA_ATTACHMENT_FILE_TYPES`、`_visionImagePart` 继续以既有 `attachment_turn_injection.py` 为唯一 owner，`chat_attachments.py` 与 façade 只再导出，不复制集合或函数。

`chat_pipeline.py` 保留薄方法 `_composeAttachmentNotice(self, **kwargs)`，函数体只读 façade 当前 `composeUnparseableAttachmentNotice(**kwargs)`；`_inject_attachments_into_input` 的唯一兼容归一化是把直接模块调用改为 `self._composeAttachmentNotice(...)`。这样真实迁移方法仍响应 façade monkeypatch，且 mixin 不 import façade。

- [x] **Step 4: 专项验证**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/test_chat_attachment_inject.py tests/unit/agent/test_attachment_handle_injection.py tests/unit/agent/test_audioAttachmentTranscriptReachesTheTurn.py tests/unit/agent/test_videoAttachmentReachesTheTurn.py tests/unit/agent/test_chat_pipeline_layout.py -q
```

Expected: 文本、图片、音频、视频注入和视觉 token 清理全绿。

- [x] **Step 5: A/B 与活验**

A/B 点名 `chat_pipeline.py`、`chat_context.py`、`chat_attachments.py`。真实 HTTP 上传一个文本附件和一张图片，确认正文进入模型上下文、图片保留策略不变、轮末无视觉路由泄漏。

- [x] **Step 6: 更新棘轮与审查**

记录字节数；当前可能仍高于 165000，不得提前宣称性能门通过。

---

## Task 3: 拆出 Chat 压缩、冷却与溢出恢复

**Files:**
- Create: `neurova/agent/chat_compaction.py`
- Modify: `neurova/agent/chat_pipeline.py`
- Test: `tests/unit/agent/test_context_compact_discipline.py`、`test_compaction_cooldown_soft_target.py`

**Interfaces:**
- Consumes: `_compactionCooldowns`、context_pool、window_compactor、timeline、event emitter。
- Produces: `ChatCompactionMixin`、`_COOLDOWN_REPLAY_LIMIT` 再导出。

- [x] **Step 1: 写 owner 红灯**

```python
def testCompactionStateRemainsOnFacadeButMethodsMove():
    assert "_compactionCooldowns" in ChatPipeline.__init__.__code__.co_names
    assert ChatPipeline._compactTurnContext.__module__.endswith("chat_compaction")
    assert facade._COOLDOWN_REPLAY_LIMIT is owner._COOLDOWN_REPLAY_LIMIT
```

- [x] **Step 2: 实证红灯**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_chat_pipeline_layout.py::testCompactionStateRemainsOnFacadeButMethodsMove -q
```

- [x] **Step 3: 机械迁移**

迁入：`_resolveContextBudget`、`_contextCompactionTarget`、`_projectStaleToolResults`、`_compactTurnContext`、`_autoCompactContextIfNeeded`、`_callAgentLoopWithOverflowGuard`、`_resolveEventEmitter`、`_emitCompressionNotice`、`_emitCooldownNotice`、`_compactionCooldownState`、`_recordCompactionFailure`、`_resetCompactionCooldown`。`_compactionCooldowns` 留在 `ChatPipeline.__init__`，`_COOLDOWN_REPLAY_LIMIT` 在 façade 再导出。

- [x] **Step 4: 专项验证**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_context_compact_discipline.py tests/unit/agent/test_compaction_cooldown_soft_target.py tests/unit/agent/test_chat_pipeline_layout.py -q
```

Expected: 严格变小、溢出只重试一次、冷却持久化、子代理软目标全绿。

- [x] **Step 5: A/B 与活验**

真实长上下文聊天触发一次自动压缩；确认压缩事件、严格变小、失败冷却和 reset 语义不变。

- [x] **Step 6: 更新棘轮与审查**

记录尺寸；若仍超 165000，保留既存门禁失败事实。

---

## Task 4: 拆出 PostChat 执行内核与响应增强

**Files:**
- Create: `neurova/post_chat_core.py`、`neurova/post_chat_response.py`、`neurova/post_chat_contracts.py`
- Modify: `neurova/post_chat_pipeline.py`
- Test: `tests/unit/core/test_post_chat_pipeline_bugfix.py`、`tests/unit/agent/test_post_chat_p0_latency_observability.py`、`tests/unit/memory/test_memory_distiller.py`、`tests/unit/core/test_step_996_wiring.py`、`tests/unit/memory/test_memory_temperature_update.py`
- Modify: 上述测试中仅将指标 patch 与 process 源码读取改指 `post_chat_core.py`；不降低断言，不保留 façade 第二份指标实现。

**Interfaces:**
- Consumes: `_step_results_ctx`、`_bg_tasks`、`_bg_errors`、core.metrics、voice pipeline、growth。
- Produces: `PostChatCoreMixin`、`PostChatResponseMixin`、`StepStatus`/`StepResult` 的共享 owner。

- [x] **Step 1: 写 owner 红灯**

```python
def testCoreStateStaysFacadeAndProcessMoves():
    assert "_step_results_ctx" in PostChatPipeline.__dict__
    assert PostChatPipeline.process.__module__.endswith("post_chat_core")
    assert PostChatPipeline._step_generate_tts.__module__.endswith("post_chat_response")
```

- [x] **Step 2: 实证红灯**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_post_chat_pipeline_layout.py::testCoreStateStaysFacadeAndProcessMoves -q
```

- [x] **Step 3: 机械迁移**

`PostChatCoreMixin`：`_safe_step`、`_append_failed_step`、`_record_step_metric_if_unlogged`、`_safe_step_sync`、`_spawn_background`、`_background_task_done`、`_background_failures`、`drain_background`、`process`、`_latest_rsi_summary`、`_format_slowest_steps`。`PostChatResponseMixin`：`_step_generate_tts`、`_step_cognitive_analysis`。`StepStatus`、`StepResult` 原样迁入 `post_chat_contracts.py`，façade 与所有 mixin 再导出/导入同一对象。`background_enabled` 留 façade，继续读 `PostChatPipeline._BACKGROUND_ENV`，避免 core mixin 反向 import façade。ContextVar、任务集合、错误队列留 façade。

- [x] **Step 4: 专项验证**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/core/test_post_chat_pipeline_bugfix.py tests/unit/agent/test_post_chat_p0_latency_observability.py tests/unit/memory/test_memory_distiller.py tests/unit/core/test_step_996_wiring.py tests/unit/memory/test_memory_temperature_update.py tests/unit/agent/test_post_chat_pipeline_layout.py -q
```

Expected: 并发步骤结果隔离、后台 kill switch、任务回收、两波响应路径全绿。

- [x] **Step 5: A/B 与活验**

真实聊天确认 `duration_ms`、TTS 返回形状、认知默认值、后台任务计数不变；显式 `drain_background()` 后无悬挂任务。

- [x] **Step 6: 更新棘轮与审查**

确认 `process()` 的步骤顺序字面量仍满足现有源码守卫。

---

## Task 5: 拆出 PostChat 会话、归因与记忆保障

**Files:**
- Create: `neurova/post_chat_session.py`、`neurova/post_chat_memory.py`
- Modify: `neurova/post_chat_pipeline.py`
- Test: `tests/unit/core/test_identityChannelMergedToOneSource.py`、`tests/unit/agent/test_failureLandingSingleSourceAcrossEntries.py`、`test_conflict_ledger_member_identity.py`

**Interfaces:**
- Consumes: `resolveSessionOwner`、`_adminOwnerId`、agent_ref、MemoryManager、quality/usage/artifact。
- Produces: `PostChatSessionMixin`、`PostChatMemoryMixin`；owner 函数留 façade。

- [x] **Step 1: 写 owner 红灯**

```python
def testSessionOwnerPatchStillReachesMixin(monkeypatch):
    facade = import_module("neurova.post_chat_pipeline")
    contracts = import_module("neurova.post_chat_contracts")
    monkeypatch.setattr(facade, "resolveSessionOwner", lambda _metadata: "patched-owner")
    pipeline = object.__new__(PostChatPipeline)
    assert pipeline._resolveSessionOwner({}) == "patched-owner"


def testOwnerResolverStaysSingleSourceWhileStepsMove():
    facade = import_module("neurova.post_chat_pipeline")
    contracts = import_module("neurova.post_chat_contracts")
    assert facade.resolveSessionOwner.__module__ == "neurova.post_chat_pipeline"
    assert PostChatPipeline._step_update_memory_temperature.__module__.endswith("post_chat_memory")
    assert PostChatPipeline._step_save_session.__module__.endswith("post_chat_session")
    assert PostChatPipeline._step_save_memory.__module__.endswith("post_chat_memory")
    assert facade.StepStatus is contracts.StepStatus
    assert facade.StepResult is contracts.StepResult
```

- [x] **Step 2: 实证红灯**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_post_chat_pipeline_layout.py::testOwnerResolverStaysSingleSourceWhileStepsMove -q
```

- [x] **Step 3: 机械迁移**

`PostChatSessionMixin`：`_step_save_session`、`_recordTurnOutcome`、`_recordKnowledgeTokenUsage`、`_round_identity`、`_capture_round_document`、`_collect_round_artifacts`。`PostChatMemoryMixin`：`_step_update_memory_temperature`、`_step_save_memory`、`_save_emotion_to_memory`、`_step_conflict_detection`、`_step_version_snapshot`、`_step_memory_distill` 及证据行 helper。`resolveSessionOwner/_adminOwnerId` 不迁；façade 增加薄方法 `_resolveSessionOwner(self, metadata)`，函数体只调用 façade 当前 `resolveSessionOwner(metadata)`。`_step_save_session` 唯一兼容归一化是把直接全局调用改为 `self._resolveSessionOwner(metadata)`，使 façade 上的 monkeypatch 继续生效且不产生模块级循环 import。

- [x] **Step 4: 专项验证**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/core/test_identityChannelMergedToOneSource.py tests/unit/agent/test_failureLandingSingleSourceAcrossEntries.py tests/unit/agent/test_conflict_ledger_member_identity.py tests/unit/agent/test_post_chat_pipeline_layout.py -q
```

Expected: owner 显式优先、失败轮只补一条 assistant、冲突成员必须来自真实库行。

- [x] **Step 5: A/B 与活验**

分别验证 HTTP 与渠道两入口：发送者与 agent owner 不同时，会话可见范围、usage user、run ledger owner 均不变；预置外部数据根指纹不变。

- [x] **Step 6: 更新棘轮与审查**

确认 `_dependencies` 未读取、`configure()` 无生产消费者的事实只登记，不在本批顺手删除。

---

## Task 6: 拆出 Chat preflight 与工具/技能反馈

**Files:**
- Create: `neurova/agent/chat_preflight.py`、`neurova/agent/chat_tooling.py`
- Modify: `neurova/agent/chat_pipeline.py`
- Test: `tests/unit/agent/test_replay_command.py`、`test_compact_command.py`、`test_review_command.py`、`test_user_prompt_hooks.py`、`test_actionability_pipeline.py`、`test_capability_gap_trigger.py`

**Interfaces:**
- Consumes: hooks、review/compact、ToolExecutionManager、skill registry、capability gap。
- Produces: `ChatPreflightMixin`、`ChatToolingMixin`。

- [x] **Step 1: 写 owner 红灯**

```python
def testPreflightOrderAndToolingOwner():
    assert ChatPipeline._step_pre_llm_checks.__module__.endswith("chat_preflight")
    assert ChatPipeline._check_nl_synthesis.__module__.endswith("chat_tooling")
    source = inspect.getsource(ChatPipeline._step_pre_llm_checks)
    assert source.index("_check_user_prompt_hooks") < source.index("_check_command_dispatch")
```

- [x] **Step 2: 实证红灯**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_chat_pipeline_layout.py::testPreflightOrderAndToolingOwner -q
```

- [x] **Step 3: 机械迁移**

`ChatPreflightMixin`：`_step_pre_llm_checks`、`_check_replay_command`、`_mergeHookGuidance`、`_check_user_prompt_hooks`、`_check_actionability`、`_recent_human_involved`、`_check_cognitive_security`、`_check_review_command`、`_check_compact_command`、`_check_command_dispatch`。`ChatToolingMixin`：`_check_tool_memory`、`_auto_execute_tool`、`_succeeded`、`_report_tool_outcome`、`_record_tool_outcome`、`_on_tool_execution_status_change`、`_record_tool_failure`、`_check_skill_acquisition`、`_check_nl_synthesis`、`_skill_keywords_match_input`、`_register_synthesized_tool`。

- [x] **Step 4: 专项验证**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_replay_command.py tests/unit/agent/test_compact_command.py tests/unit/agent/test_review_command.py tests/unit/agent/test_user_prompt_hooks.py tests/unit/agent/test_actionability_pipeline.py tests/unit/agent/test_capability_gap_trigger.py tests/unit/agent/test_chat_pipeline_layout.py -q
```

Expected: 命令短路、门控拒答、工具单次执行与失败反馈全绿。

- [x] **Step 5: A/B 与活验**

真实 `/v1/chat` 分别走普通输入、`/compact`、hook block、actionability=false；确认不短路时仍只调用一次 LLM/工具。

- [x] **Step 6: 更新棘轮与审查**

确认能力缺口生产/消费仍在同一方法族，无第二反馈源。

---

## Task 7: 拆出 Chat 检索、经验与上下文组装

**Files:**
- Create: `neurova/agent/chat_retrieval.py`、`neurova/agent/chat_knowledge.py`
- Modify: `neurova/agent/chat_pipeline.py`
- Test: `tests/unit/agent/test_pipeline_adaptive_rag.py`、`test_ekb_retrieval_wiring.py`、`test_derivationReachesTurnMetadata.py`、`tests/unit/context/test_build_context_with_pool.py`、`tests/unit/channels/test_channelVoiceContextReachesTheTurn.py`

**Interfaces:**
- Consumes: retrieval chain、ContextOrchestrator、citation、EKB、turnScopeContext。
- Produces: `ChatRetrievalMixin`、`ChatKnowledgeMixin`。迁移前 AST 实测：retrieval 11 方法/492 行，knowledge 6 方法/293 行；加模块头后均低于 800 行。

- [x] **Step 1: 写 owner 红灯**

```python
def testRetrievalResolvesScopeOnce():
    assert ChatPipeline._step_retrieve_and_build_context.__module__.endswith("chat_retrieval")
    assert ChatPipeline._recordKnowledgeCitations.__module__.endswith("chat_knowledge")
    source = inspect.getsource(ChatPipeline._step_retrieve_and_build_context)
    assert source.count("turnScopeContext(") == 1
    assert "build_context(" in source
```

- [x] **Step 2: 实证红灯**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_chat_pipeline_layout.py::testRetrievalResolvesScopeOnce -q
```

- [x] **Step 3: 机械迁移**

`ChatRetrievalMixin`：`_init_memory_retrieval_chain`、`_factDomain`、`_retrievalMetadata`、`_step_retrieve_and_build_context`、`_ambiguityGuidance`、`_retrieve_memories`、`_active_memory_escalation`、`_adaptive_second_retrieval`、`_memory_key`、`_decompose_query`、`_rewrite_query`。`ChatKnowledgeMixin`：`_recordKnowledgeLineage`、`_recordExplicitToolOutcome`、`_recordKnowledgeCitations`、`_recordKnowledgeCostInputs`、`_retrieve_crystallized_patterns`、`_retrieve_ekb_experience`。模块级 `_adaptive_retrieval_enabled`、`_parse_sub_queries`、`_active_memory_enabled`、`_compilePastSeekingPattern`、`_is_past_seeking` 归 retrieval；`_PAST_SEEKING_PATTERN` 也归 retrieval 且只在 owner 内重绑，façade 不保留会失同步的别名（Task 0 已核实零外部消费者）。

- [x] **Step 4: 专项验证**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_pipeline_adaptive_rag.py tests/unit/agent/test_ekb_retrieval_wiring.py tests/unit/agent/test_derivationReachesTurnMetadata.py tests/unit/context/test_build_context_with_pool.py tests/unit/channels/test_channelVoiceContextReachesTheTurn.py tests/unit/agent/test_chat_pipeline_layout.py -q
```

Expected: scope 单点、首查失败保留、adaptive 合并、citation/lineage 全绿。

- [x] **Step 5: A/B 与活验**

真实聊天写入不同用户记忆，再分别发送者检索；确认 scope 不串、引用句柄只认本轮、上下文注入顺序不变。

- [x] **Step 6: 更新棘轮与审查**

确认检索缓存键仍含 agent/user/session，不因迁移缩小作用域。

---

## Task 8: 拆出 PostChat 反思、提问、动机与经验

**Files:**
- Create: `neurova/post_chat_reflection.py`、`neurova/post_chat_experience.py`
- Modify: `neurova/post_chat_pipeline.py`
- Test: `tests/unit/agent/test_a03_a13_a14_post_chat_regression.py`、`tests/unit/agent/test_evalTurnsSkipFunnelAndRsi.py`、`tests/unit/knowledge/test_feedback_lineage.py`

**Interfaces:**
- Consumes: growth log、question queue、motivation、dreaming、turn_pacing、EvolutionFacade、EKB、rule extractor。
- Produces: `PostChatReflectionMixin`、`PostChatExperienceMixin`。

- [x] **Step 1: 写 owner 红灯**

```python
def testReflectionAndExperienceMoveTogether():
    assert PostChatPipeline._step_reflection.__module__.endswith("post_chat_reflection")
    assert PostChatPipeline._step_record_experience.__module__.endswith("post_chat_experience")
    assert PostChatPipeline._step_extract_conversation_rules.__module__.endswith("post_chat_experience")
```

- [x] **Step 2: 实证红灯**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_post_chat_pipeline_layout.py::testReflectionAndExperienceMoveTogether -q
```

- [x] **Step 3: 机械迁移**

`PostChatReflectionMixin`：`_step_reflection`、`_compose_reflection_lesson`、`_should_reflect`、`_infer_reflection_type`、`_get_reflection_trigger_reason`、`_step_proactive_question`、`_step_motivation_observations`。`PostChatExperienceMixin`：`_turn_structure_key`、`_step_record_experience`、`_step_skill_funnel_flush`、`_step_record_workflow_experience`、`_step_extract_conversation_rules`。

- [x] **Step 4: 专项验证**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_a03_a13_a14_post_chat_regression.py tests/unit/agent/test_evalTurnsSkipFunnelAndRsi.py tests/unit/knowledge/test_feedback_lineage.py tests/unit/agent/test_post_chat_pipeline_layout.py -q
```

Expected: 反思问题入队、主动提问节奏、评测轮不写漏斗/RSI、feedback lineage 全绿。

- [x] **Step 5: A/B 与活验**

真实聊天后执行 `/chat/feedback`，确认 injected reflections、knowledge lineage、记忆温度、渠道与结晶器反馈闭环不变。

- [x] **Step 6: 更新棘轮与审查**

确认两个 pattern 写入点先比较再决定是否合并；本批不静默删除。

---

## Task 9: 机械迁出 PostChat 进化与 RSI 方法

**Files:**
- Create: `neurova/post_chat_evolution.py`、`neurova/post_chat_rsi.py`
- Modify: `neurova/post_chat_pipeline.py`
- Test: `tests/unit/evolution/test_skillEvolutionSinglePath.py`、`test_evolution_job_queue_p1_4.py`、`tests/unit/agent/test_a03_a13_a14_post_chat_regression.py`

**Interfaces:**
- Consumes: evolution facade、job queue、skill service、RSI orchestrator、meta cognition、self model。
- Produces: `PostChatEvolutionMixin`、`PostChatRsiMixin`、`run_skill_evolution_pass` owner。

- [x] **Step 1: 写 owner 红灯**

```python
def testEvolutionAndRsiMethodsMoveWithoutBehaviorChange():
    assert PostChatPipeline._step_rsi_iteration.__module__.endswith("post_chat_rsi")
    assert PostChatPipeline._step_p0_post_processing.__module__.endswith("post_chat_evolution")
    assert len(inspect.getsource(PostChatPipeline._step_rsi_iteration).splitlines()) > 500
```

- [x] **Step 2: 实证红灯**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_post_chat_pipeline_layout.py::testEvolutionAndRsiMethodsMoveWithoutBehaviorChange -q
```

- [x] **Step 3: 只做机械迁移**

`PostChatEvolutionMixin`：`run_skill_evolution_pass` 对应的实例薄调用、`_step_p0_post_processing`、`_step_lifecycle_evaluate`、`_step_pattern_mining`、`_step_genetic_evolution`、`_step_marketplace_publish`。`_step_rsi_iteration` 504 行原样迁入 `PostChatRsiMixin`，本 Task 不提取 helper。façade 保留 `run_skill_evolution_pass` 再导出和 `_run_skill_evolution_pass()` 薄方法；RSI mixin 只调用该薄方法，使旧模块 patch 继续生效。

- [x] **Step 4: AST 等价与专项验证**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/evolution/test_skillEvolutionSinglePath.py tests/unit/evolution/test_evolution_job_queue_p1_4.py tests/unit/agent/test_a03_a13_a14_post_chat_regression.py tests/unit/agent/test_post_chat_pipeline_layout.py -q
```

Expected: 队列/直跑单路径、agent_id 一致、审批与落盘不变；`_step_rsi_iteration` 的 AST dump 与迁移前一致。

- [x] **Step 5: A/B、活验与审查**

A/B 点名 `post_chat_pipeline.py`、`post_chat_evolution.py`、`post_chat_rsi.py`；真实后台 RSI 运行一次，确认摘要字段、后台态和错误记录不变。记录尺寸，独立审查无 Critical/Important 后才进入 Task 9b。

---

## Task 9b: 单独拆分 `_step_rsi_iteration` 巨方法

**Files:**
- Modify: `neurova/post_chat_rsi.py`
- Test: `tests/unit/agent/test_post_chat_pipeline_layout.py`、`tests/unit/agent/test_a03_a13_a14_post_chat_regression.py`

**Interfaces:**
- Consumes: Task 9 已等价迁入的 504 行方法与迁移前调用序列快照。
- Produces: `_runSkillEvolution`、`_runSkillMaintenance`、`_runCrystallization`、`_runMetaCognition`、`_runRsiIteration`；公开 `_step_rsi_iteration` 签名与返回不变。

- [x] **Step 1: 写调用顺序红灯**

在布局测试中断言 `_step_rsi_iteration` 源码行数 <=120，且依次包含 `_runSkillEvolution`、`_runSkillMaintenance`、`_runCrystallization`、`_runMetaCognition`、`_runRsiIteration`；同时断言迁移前快照中的顶层调用序列与拆后序列一致。

- [x] **Step 2: 实证红灯**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_post_chat_pipeline_layout.py::testRsiGiantMethodIsSplitInOrder -q
```

Expected: 仍为 504 行原方法，helper 不存在。

- [x] **Step 3: 按原顺序提取 helper**

保持 `try/except`、后台判定、early return 与返回值边界；helper 只接收已计算的局部状态，不新增第二条配置/状态源。每提取一个 helper 就跑一次专项，禁止同批改 RSI 策略。

- [x] **Step 4: 绿灯与活验**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_post_chat_pipeline_layout.py tests/unit/agent/test_a03_a13_a14_post_chat_regression.py -q
```

Expected: 调用序列、摘要、异常边界全绿；真实后台 RSI 再跑一次，A/B 失败集合零新增。

- [x] **Step 5: 审查**

`_step_rsi_iteration` <=120 行且不存在新的 500 行堆积；独立审查无 Critical/Important。

---

## Task 10: 拆出 Context 预算与折叠存储/决策

**Files:**
- Create: `neurova/context/orchestrator_budget.py`、`neurova/context/orchestrator_fold.py`、`neurova/context/orchestrator_window.py`
- Modify: `neurova/context/orchestrator.py`
- Test: `tests/unit/context/test_view_budget_single_form.py`、`test_recall_budget_floor.py`、`test_fold_generation_t11a.py`、`test_fold_rollup_t11e.py`、`test_compression_economics.py`

**Interfaces:**
- Consumes: token estimator、window compactor、fold index/rollup、pool、timeline、MetaLedger。
- Produces: `ContextBudgetMixin`、`ContextFoldMixin`、`ContextWindowMixin`。迁移前 AST 实测：fold 16 方法/611 行，window 11 方法/638 行；加模块头后均低于 800 行。

- [x] **Step 1: 写 owner 红灯**

```python
def testBudgetAndFoldHaveSeparateOwners():
    assert ContextOrchestrator._retrievalBudget.__module__.endswith("orchestrator_budget")
    assert ContextOrchestrator.manual_compact.__module__.endswith("orchestrator_fold")
    assert ContextOrchestrator._apply_window_budget.__module__.endswith("orchestrator_window")
```

- [x] **Step 2: 实证红灯**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/context/test_orchestrator_layout.py::testBudgetAndFoldHaveSeparateOwners -q
```

- [x] **Step 3: 机械迁移**

`ContextBudgetMixin`：`_tool_placeholder`、`_toolPayloadTrigger`、`_recordToolTurnReadout`、`_refreshToolRows`、`_modelContextStats`、`_clear_old_tool_results`、`_resolveRecallFloor`、`_ENVELOPE_MIN_TOKENS`、`_retrievalBudget`、`_envelopeBudget`、`_effectiveWindowBudget`、`_cacheAdaptiveFoldTarget`、`_poolEconomicsAllows`、`_poolEconomicsEnabled`、`_resolve_window_token_budget`、`_envelopeFixedTokens`、`_compute_window_budget`、`_build_window_summarizer`、`_resolve_auto_compact_hard_limit`。`ContextFoldMixin`：`_advanceFoldGeneration`、`_inlineCoversRef`、`_withCoversRef`、`_assembleResolutionLadder`、`foldRollupWorker`、`_commitRollupSummary`、`_window_cache_slot`、`_noteFoldRecallEvent`、`_persistFoldBaseline`、`_restoreFoldBaseline`、`_renderFrozenHead`、`_frozenView`、`_recordFoldTriggerReadout`、`foldTriggerBaseline`、`manual_compact`、`_foldedRefReceipt`；模块级 `_foldRecallWindowTurnsForShape`。`ContextWindowMixin`：`_apply_window_budget`、`_phaseSuppressionSignal`、`_stuckSuppressionSignal`、`_resolveProviderFamily`、`_cacheBreakEvenSignal`、`_activeLessonMetas`、`_softProtectFoldSource`、`_recordFoldSuppression`、`_latestReflectionCursor`、`_refreshReflectionWatermark`、`_capFoldBudgetByReflection`。

- [x] **Step 4: 专项验证**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/context/test_view_budget_single_form.py tests/unit/context/test_recall_budget_floor.py tests/unit/context/test_fold_generation_t11a.py tests/unit/context/test_fold_rollup_t11e.py tests/unit/context/test_compression_economics.py tests/unit/context/test_orchestrator_layout.py -q
```

Expected: 预算公式单源、fold generation/rollup、恢复与经济性判据全绿。

- [x] **Step 5: A/B 与活验**

A/B 点名 `orchestrator.py`、`orchestrator_budget.py`、`orchestrator_fold.py`、`orchestrator_window.py`。真实多轮聊天触发自动折叠和 `/compact`，确认 covers、fold_seq、generation、冻结头、rollup 与恢复基线一致。

- [x] **Step 6: 更新棘轮与审查**

`fold_integrity` 对私有 hash 的读取继续指向 façade 实例同一字段；不得复制状态。

---

## Task 11: 拆出 Context 主编排、提示与运行装配

**Files:**
- Create: `neurova/context/orchestrator_assembly.py`、`neurova/context/orchestrator_reflection.py`、`neurova/context/orchestrator_prompt.py`、`neurova/context/orchestrator_runtime.py`
- Modify: `neurova/context/orchestrator.py`
- Test: `tests/unit/context/test_build_context_with_pool.py`、`test_context_orchestrator_with_pool.py`、`test_turn_session_identity.py`、`tests/unit/test_current_time_injection.py`、`test_promptContractSingleSource.py`、`tests/unit/evolution/test_singlePresentationAccountGuard.py`、`tests/unit/voice/test_voiceContextInjectionSingleSource.py`

**Interfaces:**
- Consumes: 前三个 Context mixin、processor_pipeline、builder/injector、pool registry、turn_context。
- Produces: `ContextAssemblyMixin`、`ContextReflectionMixin`、`ContextPromptMixin`、`ContextRuntimeMixin`。迁移前 AST 实测：assembly 仅 `build_context`/738 行，reflection 10 方法/201 行；加模块头后均低于 800 行。

- [x] **Step 1: 写 owner 红灯**

```python
def testBuildContextMovesButSignatureStays():
    assert ContextOrchestrator.build_context.__module__.endswith("orchestrator_assembly")
    assert "session_id" not in inspect.signature(ContextOrchestrator.build_context).parameters
    assert ContextOrchestrator.__init__.__module__ == "neurova.context.orchestrator"
```

- [x] **Step 2: 实证红灯**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/context/test_orchestrator_layout.py::testBuildContextMovesButSignatureStays -q
```

- [x] **Step 3: 机械迁移**

`ContextAssemblyMixin` 只迁 `build_context`。`ContextReflectionMixin`：`_finishContext`、`_accountReflectionInjection`、`_reflectionMissStreaks`、`_reflectionLesson`、`_windowChunkIdentity`、`_windowChunkHash`、`_archive_conversation_to_pool`、`_buildRecentTurnsAnchor`、`_dualChannelEnabled`、`_historyRowBody`；模块级 `dedupe_experience_sources`、`select_reflection_logs`、`mark_injected_logs` 随 reflection owner。`ContextPromptMixin`：情感、提问、规则/人格、工作区、技能目录、system prompt、`_get_local_timezone_name`。`_collect_pending_questions` 改为直接从 `cognitive_layers.turn_pacing` 导入 `resolveMotivationQuestionInterval`，消除 context → post-chat 的反向依赖；post-chat 旧再导出仍保留给外部调用方。`_build_current_time_section` 留 façade 薄委托并读取 façade 当前 `datetime`，保留旧 patch 语义。`ContextRuntimeMixin`：健康、身份、ledger、summarizer、pool 重试、init/shutdown、view seen、ledger getter。`__init__`、属性代理和类级默认值留 façade。

- [x] **Step 4: 专项验证**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/context/test_build_context_with_pool.py tests/unit/context/test_context_orchestrator_with_pool.py tests/unit/context/test_turn_session_identity.py tests/unit/test_current_time_injection.py tests/unit/context/test_promptContractSingleSource.py tests/unit/evolution/test_singlePresentationAccountGuard.py tests/unit/voice/test_voiceContextInjectionSingleSource.py tests/unit/context/test_orchestrator_layout.py -q
```

Expected: system 段序、身份不新增参数、时间注入、pool 构建全绿。

- [x] **Step 5: A/B 与活验**

真实普通聊天、房间聊天、渠道聊天、replay 各跑一轮；比对最终消息角色/段序/引用句柄/窗口预算，不要求字节完全等同动态时间。

- [x] **Step 6: 更新棘轮与审查**

façade 目标 <=450 行；`build_context` 738 行在本 Task 只机械迁移并要求 AST 等价，Task 11b 才拆私有 helper。

---

## Task 11b: 单独拆分 `build_context` 巨方法

**Files:**
- Modify: `neurova/context/orchestrator_assembly.py`
- Test: `tests/unit/context/test_orchestrator_layout.py`、`tests/unit/context/test_build_context_with_pool.py`、`tests/unit/context/test_promptContractSingleSource.py`

**Interfaces:**
- Consumes: Task 11 已 AST 等价迁入的 `build_context` 与迁移前角色/段序/调用序列快照。
- Produces: `_buildSystemSections`、`_archivePoolInputs`、`_assemblePoolWindow`、`_collectPoolBlocks`、`_drawPoolHistory`、`_appendPoolEnvelope`、`_buildCandidatePool`；公开 `build_context` 签名与返回不变。

- [x] **Step 1: 写段序与尺寸红灯**

断言 `build_context` <=160 行；辅助方法按 `noteContextTurn → get_tools_description → defaultSystemPipeline → archiveBatch → _apply_window_budget → _finishContext` 顺序出现；pool 分支消息角色仍为 system → window → user，replay 的 pinned_view 仍直接走 `_finishContext`；非池 builder/降级两条出口不丢。

- [x] **Step 2: 实证红灯**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/context/test_orchestrator_layout.py::testBuildContextIsSplitWithoutChangingSectionOrder -q
```

Expected: 仍为 738 行单方法，helper 不存在。

- [x] **Step 3: 按数据流提取，不改策略**

先提系统段与反思候选（`:1424-1526`），再提 pool 归档（`:1528-1601`），再提窗口装配（`:1611-1692`），再提本轮 blocks 与双通道 draw（`:1694-1862`），再提瞬态块、pinned_view 与信封出口（`:1864-1967`），最后提非池 candidate/builder/降级（`:1969-2118`）。helper 返回明确值：系统段返回 instructions/behavior/emotion/reflection；归档不返回视图；窗口返回 `context/window_msgs/window_budget/_system_assembly`；blocks 返回 blocks/hashes；draw 更新 blocks 与 `_last_view_hashes`；envelope 返回末条 user content；candidate 返回 `candidate_pool`。所有异常边界和 early return 留在原语义位置。

- [x] **Step 4: 绿灯与真实链路**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/context/test_orchestrator_layout.py tests/unit/context/test_build_context_with_pool.py tests/unit/context/test_promptContractSingleSource.py -q
```

Expected: pool、非池、降级、pinned replay 全绿；真实 app 普通/房间/渠道/replay 各一轮，角色与段序一致，动态时间不要求字节相同。

- [x] **Step 5: A/B 与审查**

A/B 点名 `orchestrator_assembly.py`；失败集合零新增；无 Critical/Important 后才进入 Task 12。

---

## Task 12: 拆出 Chat LLM、流式、最终落盘与生命周期

**Files:**
- Create: `neurova/agent/chat_llm.py`、`neurova/agent/chat_streaming.py`、`neurova/agent/chat_finalization.py`、`neurova/agent/chat_lifecycle.py`
- Modify: `neurova/agent/chat_pipeline.py`
- Test: `tests/unit/agent/test_chat_pipeline.py`、`test_chat_stream_events.py`、`test_stream_usage.py`、`test_llm_retry_status_events.py`、`test_gateTerminationReasonReachesReply.py`、`test_failureLandingSingleSourceAcrossEntries.py`、`tests/unit/context/test_provider_cache_truth_wiring_90.py`

**Interfaces:**
- Consumes: Loop、LLMClient、continuation/legacy、usage、MemCore、PostChat、trace、hooks。
- Produces: `ChatLlmMixin`、`ChatStreamingMixin`、`ChatFinalizationMixin`、`ChatLifecycleMixin`。

- [x] **Step 1: 写 owner 红灯**

```python
def testChatSpineStaysFacadeAndDomainsMove():
    assert ChatPipeline.execute.__module__ == "neurova.agent.chat_pipeline"
    assert ChatPipeline._execute_steps.__module__ == "neurova.agent.chat_pipeline"
    assert ChatPipeline._call_loop_stream.__module__.endswith("chat_streaming")
    assert ChatPipeline._step_post_processing.__module__.endswith("chat_finalization")
```

- [x] **Step 2: 实证红灯**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_chat_pipeline_layout.py::testChatSpineStaysFacadeAndDomainsMove -q
```

- [x] **Step 3: 机械迁移**

`ChatLlmMixin`：`_resolve_auto_effort`、`_resolve_task_profile`、`_apply_thinking_effort`、`_step_llm_call`、`_backfillProviderCacheUsage`、`_call_agent_loop`、`_call_loop_normal`、`_effort_of`、`_thinking_flag_of`、`_thinking_budget_of`、`_auto_continue`、`_call_legacy`、`_call_legacy_normal`、`_call_legacy_stream`。`ChatStreamingMixin`：`_call_loop_stream`。`ChatFinalizationMixin`：`_auto_checkpoint`、`_applyAnswerFactGuard`、`_step_post_processing`、`_run_post_chat_pipeline`、`_collect_tool_messages`。`test_provider_cache_truth_wiring_90.py::TestProductionWiresTheTruth` 两项改读 `chat_llm._backfillProviderCacheUsage` 源码，继续断言 `applyProviderCacheUsage`、`get_usage_accounting`、`last_call` 同链；`_step_post_processing` 迁往 `chat_finalization.py` 后，轨迹 response_id 与 reasoning usage 仍必须读同一 `usage_accounting.last_call()`，不得恢复第二归一口径。`ChatLifecycleMixin`：`_release_turn_scope`、`_landFailedTurn`、`_step_persist_user_early`、`_sync_final_reply`、`_sync_event`、`_init_agent_state`、`_step_activity_tracking`、`_restore_session_history`。`execute`、`_execute_steps`、构造和属性代理留 façade；`ChatContext` 继续由 `chat_context.py` 唯一持有，façade 只再导出。

- [x] **Step 4: 专项验证**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/agent/test_chat_pipeline.py tests/unit/agent/test_chat_stream_events.py tests/unit/agent/test_stream_usage.py tests/unit/agent/test_llm_retry_status_events.py tests/unit/agent/test_gateTerminationReasonReachesReply.py tests/unit/agent/test_failureLandingSingleSourceAcrossEntries.py tests/unit/context/test_provider_cache_truth_wiring_90.py tests/unit/agent/test_chat_pipeline_layout.py -q
```

Expected: 流式事件、usage 不双记、重试状态、失败轮单 assistant、公开结果字段全绿。

- [x] **Step 5: A/B 与活验**

真实 `/api/v1/chat`、`/api/v1/chat/stream`、console REST/WS、渠道各跑一轮；取消一轮确认 partial reply 与取消令牌清理；失败一轮确认只落一条 assistant。

- [x] **Step 6: 性能门与尺寸**

```bash
.venv/Scripts/python.exe scripts/ci/perf_gate.py
```

Expected: `chat_pipeline.py` < 165000B，hot-path-file-size 通过；façade <=500 行。

---

## Task 13: 全局收口与审计回写

**Files:**
- Modify: `docs/CONTEXT.md`、`docs/INDEX.md`
- Modify: `docs/05-reports/全仓逐文件审计报告_2026-11-25.md`
- Modify: `docs/05-reports/全库文件扫描台账_2026-11-25.csv`
- Test: 五个布局/runner 测试、尺寸棘轮、全仓静态门禁

**Interfaces:**
- Consumes: 前序所有 Phase 的实测尺寸、AST 快照、A/B、活验和审查结论。
- Produces: 常驻棘轮、准确文档和 OPT-02 剩余项状态。

- [x] **Step 1: 检查唯一 owner**

```bash
.venv/Scripts/python.exe -m pytest tests/unit/context/test_orchestrator_layout.py tests/unit/agent/test_chat_pipeline_layout.py tests/unit/agent/test_post_chat_pipeline_layout.py -q
```

Expected: 公共类、方法签名、MRO、旧导入、patch 目标和状态 owner 全绿。

- [x] **Step 2: 扩大回归**

```bash
.venv/Scripts/python.exe tests/runners/pipeline_split_ab.py baseline --phase P13 --against artifacts/pipeline-split/P0-baseline.json --output artifacts/pipeline-split/P13-regression.json -- tests/unit/context tests/unit/agent tests/unit/core/test_post_chat_pipeline_bugfix.py tests/unit/core/test_identityChannelMergedToOneSource.py tests/integration/test_chat_pipeline_basic.py -q
```

Expected: 失败集合相对 Phase 0 基线零新增；既存失败逐名登记，不冒充全绿。

- [x] **Step 3: 完整静态门禁**

```bash
env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u NO_PROXY -u http_proxy -u https_proxy -u all_proxy -u no_proxy .venv/Scripts/python.exe scripts/ci_static_gate.py
```

Expected: compileall、pyflakes undefined-name、全模块 import 三项通过。

- [x] **Step 4: 真实活验总门**

```bash
.venv/Scripts/python.exe tests/manual/pipelineSplitLive.py --scenario all --output artifacts/pipeline-split/P13-live.json
.venv/Scripts/python.exe scripts/ci/perf_gate.py
```

Expected: live JSON 为 `ok=true`、`failures=[]`、启动 ERROR=0、非预期 ERROR=0、预期错误精确匹配、自启进程已回收、`unattributed_external_changes=[]`；`hot-path-file-size` 的 chat/post 字节门通过。perf 门读取的是 `path.stat().st_size` 字节数，不是墙钟或 `cpu_ms`。

- [x] **Step 5: 独立审查**

按 Critical/Important/Minor 分级复核：状态单源、身份/owner/usage、顺序协议、兼容 patch、循环导入、尺寸棘轮、活验判别力。Critical/Important 未清零不得收口。

- [x] **Step 6: 回写文档**

审计报告记录每 Phase 红灯/绿灯、AST、A/B、静态门禁、live-verify、净 LOC 去向和残余影响；CSV 只更新三个原扫描行，保留 BOM 与路径唯一性；`docs/INDEX.md` 更新已登记的设计/计划条目与状态；`docs/CONTEXT.md` 更新真实 façade 尺寸。

- [x] **Step 7: 提交门**

用户已于 2026-11-29 明确授权提交全部改动；按逐文件清单收录，提交正文含红灯、绿灯、live-verify、净 LOC 与去向。本次不推送。

---

## 11. 完成判据

- `orchestrator.py` <=450 行、`chat_pipeline.py` <=500 行、`post_chat_pipeline.py` <=700 行。
- 每个 mixin <=800 行；`build_context` 与 `_step_rsi_iteration` 已机械迁出，巨方法内部拆分另有行为证据。
- 三个公共类名、旧导入、方法签名、返回字段、ContextVar、实例状态和 patch 目标不丢。
- 同功能实现只有一处被生产消费；兼容再导出与 owner 同一对象。
- 记忆/身份/owner/usage/渠道/后台任务既有失败集合零新增。
- `perf_gate.py` hot-path-file-size 通过。
- 真实 HTTP/stream/console/channel/failure/feedback/drain 活验通过。
- 审计报告、CSV、CONTEXT、INDEX 同步，OPT-02 三个原扫描行与总体状态已收口；Phase 0 既存失败与 HEAD 既有架构违规如实保留。

---

## Appendix A: ContextOrchestrator 完整符号分配

### A.1 保留 façade

- 构造与类级默认：`__init__`、`object.__new__` 兼容默认值。
- 属性：`config`、`memory_manager`、`context_builder`、`tool_router`、`skill_registry`、`soul`、`personality`、`conversation_history`、`growth_log_manager`、`session_id`。
- 兼容薄方法：`build_tools_for_llm`、`get_tools_description`、`_build_current_time_section`。

### A.2 `orchestrator_runtime.py`

`_emptyContextHealth`、`_contextHealthSlot`、`_recordTurnIdentity`、`_foldIntegrityEmptyReport`、`_buildLedgerDb`、`_buildSummarizer`、`_retryContextAssemblies`、`get_context_health`、`noteRestoreVerification`、`_foldedHashes`、`_resolveTurnSessionId`、`_resolve_window_cache_key`、`_noteIdentitylessTurn`、`init_context_system`、`shutdownContextSystem`、`mark_last_view_seen`、`get_ledger_db`。

### A.3 `orchestrator_assembly.py`

`build_context`。

### A.3b `orchestrator_reflection.py`

`_finishContext`、`_accountReflectionInjection`、`_reflectionMissStreaks`、`_reflectionLesson`、`_windowChunkIdentity`、`_windowChunkHash`、`_archive_conversation_to_pool`、`_buildRecentTurnsAnchor`、`_dualChannelEnabled`、`_historyRowBody`；模块级 `dedupe_experience_sources`、`select_reflection_logs`、`mark_injected_logs`。

### A.4 `orchestrator_budget.py`

`_tool_placeholder`、`_toolPayloadTrigger`、`_recordToolTurnReadout`、`_refreshToolRows`、`_modelContextStats`、`_clear_old_tool_results`、`_resolveRecallFloor`、`_ENVELOPE_MIN_TOKENS`、`_retrievalBudget`、`_envelopeBudget`、`_effectiveWindowBudget`、`_cacheAdaptiveFoldTarget`、`_poolEconomicsAllows`、`_poolEconomicsEnabled`、`_resolve_window_token_budget`、`_envelopeFixedTokens`、`_compute_window_budget`、`_build_window_summarizer`、`_resolve_auto_compact_hard_limit`。

### A.5 `orchestrator_fold.py`

`_advanceFoldGeneration`、`_inlineCoversRef`、`_withCoversRef`、`_assembleResolutionLadder`、`foldRollupWorker`、`_commitRollupSummary`、`_window_cache_slot`、`_noteFoldRecallEvent`、`_persistFoldBaseline`、`_restoreFoldBaseline`、`_renderFrozenHead`、`_frozenView`、`_recordFoldTriggerReadout`、`foldTriggerBaseline`、`manual_compact`、`_foldedRefReceipt`；模块级 `_foldRecallWindowTurnsForShape`。

### A.5b `orchestrator_window.py`

`_apply_window_budget`、`_phaseSuppressionSignal`、`_stuckSuppressionSignal`、`_resolveProviderFamily`、`_cacheBreakEvenSignal`、`_activeLessonMetas`、`_softProtectFoldSource`、`_recordFoldSuppression`、`_latestReflectionCursor`、`_refreshReflectionWatermark`、`_capFoldBudgetByReflection`。

### A.6 `orchestrator_prompt.py`

`_analyze_user_emotion`、`_collect_pending_questions`、`_liveConstitutionRulesText`、`_livePersonalityTraitsText`、`_workspace_docs_section`、`_resolve_recall_flag`、`_skill_catalog_section`、`build_system_prompt`、`_get_local_timezone_name`。

### A.7 `orchestrator_tools.py`

`_apply_tool_lifecycle`、`_browserCapabilitySection`、`_apply_visibility_gate`、`_apply_member_allowlist`、`_apply_tool_search_compaction`；模块级 `get_tool_call_format_hint`、`render_tools_description`、`_build_tools_for_llm`、`_VECTOR_CACHES`。

---

## Appendix B: ChatPipeline 完整符号分配

### B.1 保留 façade

- `ChatContext` 从 `chat_context.py` 再导出同一类；全部字段不迁 façade。
- `__init__`、`execute`、`_execute_steps`。
- 属性：`config`、`memory_agent`、`context_orchestrator`、`tool_memory`、`skill_manager`、`tool_synthesizer`、`unified_retriever`、`crystallizer`、`crystallized_experience_manager`、`trace_manager`、`loop`、`llm_client`、`tool_executor`、`tool_execution_manager`、`memory_retrieval_chain`、`post_chat_pipeline`、`idle_tracker`、`session_manager`、`_trajectory_recorder`、`session_sync_manager`。

### B.1b `chat_context.py`

`ChatContext` 全部字段、默认值、dataclass 装饰与类型注解。

### B.2 `chat_lifecycle.py`

`_release_turn_scope`、`_landFailedTurn`、`_step_persist_user_early`、`_sync_final_reply`、`_sync_event`、`_init_agent_state`、`_step_activity_tracking`、`_restore_session_history`。

### B.3 `chat_preflight.py`

`_step_pre_llm_checks`、`_check_replay_command`、`_mergeHookGuidance`、`_check_user_prompt_hooks`、`_check_actionability`、`_recent_human_involved`、`_check_cognitive_security`、`_check_review_command`、`_check_compact_command`、`_check_command_dispatch`。

### B.4 `chat_tooling.py`

`_check_tool_memory`、`_auto_execute_tool`、`_succeeded`、`_report_tool_outcome`、`_record_tool_outcome`、`_on_tool_execution_status_change`、`_record_tool_failure`、`_check_skill_acquisition`、`_check_nl_synthesis`、`_skill_keywords_match_input`、`_register_synthesized_tool`。

### B.5 `chat_attachments.py`

`_step_inject_attachments`、`_extractAttachmentFrames`、`_resolveAttachmentFrames`、`_transcribeAttachmentAudio`、`_resolveAttachmentTranscripts`、`_flush_vision_attachments`、`_apply_image_retention`、`_resolveImageKeepWindow`、`_current_model_name`、`_maybe_activate_vision_routing`、`_clear_vision_routing`、`_read_attachment_bytes`、`_inject_attachments_into_input`、`_apply_vision_attachments`；模块级 `composeUnparseableAttachmentNotice` 与附件类型常量。

### B.6 `chat_retrieval.py`

`_init_memory_retrieval_chain`、`_factDomain`、`_retrievalMetadata`、`_step_retrieve_and_build_context`、`_ambiguityGuidance`、`_retrieve_memories`、`_active_memory_escalation`、`_adaptive_second_retrieval`、`_memory_key`、`_decompose_query`、`_rewrite_query`；模块级 `_adaptive_retrieval_enabled`、`_parse_sub_queries`、`_active_memory_enabled`、`_compilePastSeekingPattern`、`_is_past_seeking`、`_PAST_SEEKING_PATTERN`。`_PAST_SEEKING_PATTERN` 只在 owner 内重绑，façade 不保留会失同步的别名；Task 0 已核实全仓零外部消费者。

### B.6b `chat_knowledge.py`

`_recordKnowledgeLineage`、`_recordExplicitToolOutcome`、`_recordKnowledgeCitations`、`_recordKnowledgeCostInputs`、`_retrieve_crystallized_patterns`、`_retrieve_ekb_experience`。

### B.7 `chat_compaction.py`

`_resolveContextBudget`、`_contextCompactionTarget`、`_projectStaleToolResults`、`_compactTurnContext`、`_autoCompactContextIfNeeded`、`_callAgentLoopWithOverflowGuard`、`_resolveEventEmitter`、`_emitCompressionNotice`、`_emitCooldownNotice`、`_compactionCooldownState`、`_recordCompactionFailure`、`_resetCompactionCooldown`；常量 `_COOLDOWN_REPLAY_LIMIT`。

### B.8 `chat_llm.py`

`_resolve_auto_effort`、`_resolve_task_profile`、`_apply_thinking_effort`、`_step_llm_call`、`_backfillProviderCacheUsage`、`_call_agent_loop`、`_call_loop_normal`、`_effort_of`、`_thinking_flag_of`、`_thinking_budget_of`、`_auto_continue`、`_call_legacy`、`_call_legacy_normal`、`_call_legacy_stream`；模块级 `_thinking_directive`、`_is_length_truncated`、`_recordFinishReason`、`_recordFinishOutcome`。

### B.9 `chat_streaming.py`

`_call_loop_stream`。

### B.10 `chat_finalization.py`

`_auto_checkpoint`、`_applyAnswerFactGuard`、`_step_post_processing`、`_run_post_chat_pipeline`、`_collect_tool_messages`。

---

## Appendix C: PostChatPipeline 完整符号分配

### C.1 保留 façade

- `StepStatus`、`StepResult` 从 `post_chat_contracts` 再导出同一对象，不在 façade 定义第二份。
- `_PROGRAMMING_ERRORS`、`_BACKGROUND_ENV`、`REFLECTION_CONFUSION_KEYWORDS`、`REFLECTION_UNCERTAINTY_KEYWORDS`、`REFLECTION_TURN_INTERVAL` 留类级，mixin 经 `self` 读取。
- `__init__`、`_agt`、`_bg_tasks`、`_bg_errors`、`_step_results` getter/setter、`configure`、`_get_dependency`。
- `resolveSessionOwner`、`_adminOwnerId`、`_adminOwnerCache`。
- `run_skill_evolution_pass` 再导出与 `_run_skill_evolution_pass` 薄方法。

### C.2 `post_chat_core.py`

`_safe_step`、`_append_failed_step`、`_record_step_metric_if_unlogged`、`_safe_step_sync`、`_spawn_background`、`_background_task_done`、`_background_failures`、`drain_background`、`process`、`_latest_rsi_summary`、`_format_slowest_steps`；模块级 `_elapsed_ms`、`_pipeline_metrics`、`_record_step_metric`、`_record_run_metric`。`background_enabled` 留 façade。

### C.2b `post_chat_contracts.py`

`StepStatus`、`StepResult`。

### C.3 `post_chat_session.py`

`_step_save_session`、`_recordTurnOutcome`、`_recordKnowledgeTokenUsage`、`_round_identity`、`_capture_round_document`、`_collect_round_artifacts`。

### C.4 `post_chat_memory.py`

`_step_update_memory_temperature`、`_step_save_memory`、`_save_emotion_to_memory`、`_step_conflict_detection`、`_step_version_snapshot`、`_step_memory_distill`；模块级 `_landedEvidenceRows`、`_detectAgainstEvidenceRows`、`_conflictsWithLocatableMembers`。

### C.5 `post_chat_response.py`

`_step_generate_tts`、`_step_cognitive_analysis`。

### C.6 `post_chat_reflection.py`

`_step_reflection`、`_compose_reflection_lesson`、`_should_reflect`、`_infer_reflection_type`、`_get_reflection_trigger_reason`、`_step_proactive_question`、`_step_motivation_observations`。

### C.7 `post_chat_experience.py`

`_turn_structure_key`、`_step_record_experience`、`_step_skill_funnel_flush`、`_step_record_workflow_experience`、`_step_extract_conversation_rules`。

### C.8 `post_chat_evolution.py`

`_step_p0_post_processing`、`_step_lifecycle_evaluate`、`_step_pattern_mining`、`_step_genetic_evolution`、`_step_marketplace_publish`；模块级 `_consolidation_plan_store`、`run_skill_evolution_pass`。

### C.9 `post_chat_rsi.py`

`_step_rsi_iteration` 及拆出的 `_runSkillEvolution`、`_runSkillMaintenance`、`_runCrystallization`、`_runMetaCognition`、`_runRsiIteration`。

---

## Appendix D: 常量、缓存与类级状态分配

| 符号 | 唯一 owner | 兼容方式 |
|---|---|---|
| `SKILL_CATALOG_HEADER`、`SKILL_CATALOG_HINT` | `orchestrator_prompt.py` | façade 再导出同值；prompt 方法读 owner |
| `FOLDED_REF_HASH_SAMPLES` | `orchestrator_fold.py` | façade 再导出；`manual_compact` 读 owner |
| `_VECTOR_CACHES` | `orchestrator_tools.py` | façade 再导出同一可变对象；`skill_tools.py` 读 owner |
| `ContextOrchestrator._WINDOW_CACHE_SLOTS`、`_MAX_FOLD_GENERATIONS`、`_FOLD_TOP_LEVEL` | façade 类 | fold/window 经 `self` 读取，保留类级 patch |
| `_TOOL_PAYLOAD_*`、`_TOOL_RESULT_*`、`_WINDOW_SHARE_OF_POOL_BUDGET`、`_RECALL_*`、`_FOLD_TARGET_*`、`_CACHE_PROFILE_*` | façade 类 | budget/fold/window 经 `self` 读取，不复制阈值 |
| `_THINKING_DIRECTIVES`、`_TRUNCATED_FINISH_REASONS` | `chat_llm.py` | façade 再导出；Task 0 逐个核实 patch，若存在旧 patch 则保留 façade 薄入口读 façade 当前符号 |
| `_COMPACT_TOOL_KEEP_RECENT`、`_COOLDOWN_REPLAY_LIMIT` | `chat_compaction.py` | façade 再导出；compaction 方法读 owner，旧 patch 按 Task 0 矩阵处理 |
| `_PAST_SEEKING_PATTERN` | `chat_retrieval.py` | 全仓零外部消费者；façade 不保留会失同步的别名，compile/reset 只经 owner helper |
| `AUDIO_ATTACHMENT_FILE_TYPES`、`MEDIA_ATTACHMENT_FILE_TYPES`、`_visionImagePart` | 既有 `attachment_turn_injection.py` | façade 与 `chat_attachments.py` 只再导出，不复制集合/函数 |
| `VOICE_CONTEXT_KEY` | 既有 `voice_context_module.py` | 按真实消费方保留导入，不迁入 mixin |
| `_ADMIN_OWNER_TTL_SECONDS`、`_adminOwnerCache` | `post_chat_pipeline.py` | owner 解析函数留在 façade，缓存不复制 |
| `PostChatPipeline._PROGRAMMING_ERRORS`、`_BACKGROUND_ENV` | façade 类 | core/memory 经 `self` 读取；`background_enabled` 留 façade |
| `REFLECTION_CONFUSION_KEYWORDS`、`REFLECTION_UNCERTAINTY_KEYWORDS`、`REFLECTION_TURN_INTERVAL` | façade 类 | reflection 经 `self` 读取，保留类级 patch |
| `_step_results_ctx` | façade 类 | 唯一 ContextVar，后台任务继续继承 |
| `_compactionCooldowns`、`_bg_tasks`、`_bg_errors`、`_lastProactiveAskAt`、`_dependencies` | façade 实例 | 构造与生命周期留在 façade，mixin 只访问 `self` |

Task 0 的 patch 矩阵必须覆盖本表每个公开/私有符号的真实 `patch()`/`monkeypatch` 搜索结果；没有命中的也要记录“已搜索、零命中”。凡命中 façade 模块 patch 的常量，迁移时采用“owner 定义 + façade 薄入口读 façade 当前符号”，不得只再导出后让方法绕过 patch。

---

## Appendix E: 源码、AST 与 monkeypatch 守卫迁移矩阵

| 现有守卫/接缝 | 当前锁定 | 迁移后 owner 与处理 | Phase |
|---|---|---|---|
| `tests/unit/evolution/test_wiring_survival.py::test_wiring_signatures_alive` | 直接读三个旧文件，锁 post-chat `apply_improvement/skill_service`、工具渲染/门控/去重/压缩、chat 脱敏/命令/记忆升级 | 改读 `post_chat_evolution.py`、`orchestrator_tools.py`/`orchestrator_assembly.py`、`chat_preflight.py`/`chat_retrieval.py`；兼容壳不得留假锚点 | 1/6/7/9/11 |
| `tests/unit/agent/test_legacyStreamTurnModuleSplit.py` 三项 | `_call_legacy_stream` 只薄委托 `legacy_stream_turn.consumeLegacyStream`，禁止第二循环/分类器 | `chat_llm.py` 保留薄委托与 `BaseAgentLoop._raise_for_error_dict` 接缝；相邻 `test_legacyStreamErrorClassification.py` 同批跑 | 12 |
| `tests/unit/memory/test_memory_distiller.py::TestPostChatWiring.test_process_registers_memory_distill_step` | `inspect.getsource(PostChatPipeline.process)` 与模块源码含 `memory_distill` | `process` 机械迁入 `post_chat_core.py`，注册名/顺序不变；测试改读真实 owner，`_step_memory_distill` 归 `post_chat_memory.py` | 4/5 |
| `tests/unit/channels/test_channelVoiceContextReachesTheTurn.py::TestTheWholeSeamIsOnePiece.testPrecheckOutputIsWhatPipelineReads` | chat 源含 `ctx.metadata.get(VOICE_CONTEXT_KEY)` 与 import | 改读 `chat_retrieval.py`；键 owner 仍是 `voice_context_module.py`，不新增字面量 | 7 |
| `tests/unit/llm/test_requestTypeCapabilityMappingSingleSource.py::test_mediaTurnRoutingCapabilityComesFromPayloadNotFromText` | AST 读 chat `_maybe_activate_vision_routing` 的 `_pending_vision_parts` | 改读 `chat_attachments.py`；能力映射仍由 `llm_router.py` 提供 | 2 |
| `tests/unit/evolution/test_singlePresentationAccountGuard.py::testPresentationWriterHasExactlyOneProductionCaller` | 唯一生产调用物理留在 `context/orchestrator.py` | 调用随 `build_context` 迁到 `orchestrator_assembly.py`，测试改读该 owner；writer 仍是 `core/turn_context.py` | 11 |
| `tests/unit/context/test_tool_search_budget.py::TestRenderDirectoryBudget.test_orchestrator_uses_shared_budget` | orchestrator 源含 `get_directory_budget` | 改读 `orchestrator_tools.py`；预算 owner 仍是 `context/tool_search.py` | 1 |
| `tests/unit/agent/test_autoContinueExtractedToOwnModule.py::test_pipelineKeepsOnlyThinDelegation` | `_auto_continue` 薄委托 `continuation_rounds.py` | `chat_llm.py` 保留薄委托，不抄回续写策略 | 12 |
| `tests/unit/context/test_promptContractSingleSource.py::test_skillCatalogHintIsDeclaredOnceAndUsedByBothBranches` | 技能目录提示单源 | 常量归 `orchestrator_prompt.py`，两个分支均读 owner；façade 只再导出 | 11 |
| `tests/unit/voice/test_voiceContextInjectionSingleSource.py::testOrchestratorCallsTheSourceInsteadOfRebuilding` | orchestrator 调 `voiceContextLines`，不重拼标签 | `build_context` 迁后改读 `orchestrator_assembly.py` 真实调用 | 11/11b |
| `tests/unit/core/test_step_996_wiring.py::test_step_996_called_after_995` | PostChat process 步骤顺序 | 改读 `post_chat_core.py`；版本快照仍先于规则抽取 | 4/8 |
| `tests/unit/memory/test_memory_temperature_update.py::test_process_includes_temperature_step` | process 注册温度步骤 | 改读 `post_chat_core.py`；执行体归 `post_chat_memory.py` | 4/5 |
| `patch("neurova.context.orchestrator.datetime")` | 时间注入测试 patch façade 符号 | `_build_current_time_section` 留 façade 薄委托并读 façade 当前 `datetime` | 11 |
| `patch("neurova.context.orchestrator.render_tools_description"/"_build_tools_for_llm")` | 工具描述/构建 patch | `get_tools_description`/`build_tools_for_llm` 留 façade 薄入口读 façade 当前符号 | 1 |
| `patch("neurova.post_chat_pipeline._adminOwnerId")`（16 个测试文件）与 `pcp._adminOwnerCache` 直清 | owner 回退与缓存 patch | resolver/cache 留 façade 同一对象；session mixin 经 `_resolveSessionOwner` 薄方法，禁迁 cache | 5 |
| `patch("neurova.post_chat_pipeline.run_skill_evolution_pass")` | 技能进化 patch | façade 再导出 + `_run_skill_evolution_pass` 薄方法；RSI 调薄方法 | 9 |
| chat 的 `get_actionability_config`、`CrystallizedExperienceManager`、`agentLibrary` patch | preflight/experience 依赖 patch | Task 0 记录真实命中方法；迁移时由对应 façade 薄入口或方法参数保持 patch 生效，不静默改测试 | 6/7 |
| `tests/unit/context/test_provider_cache_truth_wiring_90.py::TestProductionWiresTheTruth` 两项 | `inspect.getsource(chat_pipeline)` 检查 `applyProviderCacheUsage`、`get_usage_accounting`、`last_call` | 改读 `chat_llm._backfillProviderCacheUsage`；`chat_finalization._step_post_processing` 的轨迹/推理 usage 也继续读同一 `usage_accounting.last_call()` | 12 |
| `tests/unit/agent/test_post_chat_p0_latency_observability.py` 的 `_pipeline_metrics` 重绑 | 测试通过 façade 模块全局替换指标入口 | 指标函数唯一 owner 为 `post_chat_core.py`；测试改从该 owner 导入并 patch，façade 仅同对象再导出，不保留转发或第二实现 | 4 |
| `inspect.getsource(PostChatPipeline.process)` | 步骤顺序字面量 | 机械迁移后改读 `post_chat_core.py`；不保留 façade 假源码 | 4 |
| 三文件方法 AST/签名快照 | 机械迁移等价 | Task 0 保存 `ast.dump(include_attributes=False)`；Task 9b/11b 单独保存调用序列与行为特征 | 0/9b/11b |

Task 0 输出 `artifacts/pipeline-split/P0-guards.json`，字段为 `test_path`、`test_name`、`locked_symbol`、`current_owner`、`target_owner`、`compatibility_seam`、`phase`。后续 Phase 只允许更新 `target_owner` 为已落地事实，不允许删除清单项来规避红灯。
