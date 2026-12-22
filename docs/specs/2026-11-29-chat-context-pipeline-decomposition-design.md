# 聊天与上下文三大管线拆分设计

> 日期：2026-11-29
> 状态：已实施并验证，未提交；审计回写见实施计划 Task 13 与审计报告 OPT-02
> 依据：`AGENTS.md`、`docs/CONTEXT.md`、三文件完整 AST/调用面盘点、`scripts/ci/perf_gate.py` 实测
> 配套实施计划：`docs/04-plans/2026-11-29-chat-context-pipeline-decomposition-plan.md`

## 1. 结论

采用**混合 façade + 领域 mixin**：

- `ContextOrchestrator`、`ChatPipeline`、`PostChatPipeline` 三个公共类名、构造入口、实例状态、ContextVar、锁和主编排顺序保留。
- 行为方法按领域机械迁入独立 mixin；已有独立实现继续作为唯一 owner，façade 只留兼容再导出或薄委托。
- 先搬方法、再改消费方、最后删除旧实现；每批独立验收、独立回滚。
- 不引入统一 Pipeline Engine，不把 `agent_ref` 改成构造函数注入，不重写聊天协议。

该方案复用 MemoryManager/ToolExecutor 已验证的迁移手法，同时避免组合委托带来大规模私有状态访问点修改。

## 2. 路径更正与实测基线

用户所述 `agent/post_chat_pipeline.py` 不存在。真实路径是 `neurova/post_chat_pipeline.py`。

| 文件 | 当前行数 | 当前字节 | 类/方法规模 | 最大方法 |
|---|---:|---:|---|---|
| `neurova/context/orchestrator.py` | 4746 | 256646 | `ContextOrchestrator` 102 方法/属性 | `build_context` 738 行 |
| `neurova/agent/chat_pipeline.py` | 3893 | 202832 | `ChatPipeline` 115 方法/属性 | `_step_llm_call` 201 行 |
| `neurova/post_chat_pipeline.py` | 3926 | 192138 | `PostChatPipeline` 52 方法 | `_step_rsi_iteration` 504 行 |

`scripts/ci/perf_gate.py:430-455` 当前基线实测失败 1 项：`chat_pipeline.py` 202832B > 165000B。`post_chat_pipeline.py` 192138B < 260000B。该失败是拆分前既存事实，实施计划不得把它伪装成新增回归。

## 3. 真实调用链

```text
/v1/chat、/v1/chat/stream、console REST/WS、channel_router
  -> Agent.chat()
  -> ChatPipeline.execute()
       -> _execute_steps()
            -> 活动/恢复 -> preflight -> 附件 -> user 提前落盘
            -> 检索/经验 -> ContextOrchestrator.build_context()
            -> LLM/stream/工具 -> 事实守卫
            -> PostChatPipeline.process()
            -> SessionSync 最终回复
  -> PostChatPipeline
       -> 响应路径：session / temperature / cognition / question / memory / TTS
       -> 后台路径：reflection / experience / conflict / snapshot / rules / RSI ...
```

关键事实：

- `Agent.chat()` 是 `ChatPipeline.execute()` 的唯一生产直接入口：`neurova/agent_core.py:1679-1741`。
- `ChatPipeline` 在 `neurova/agent_core.py:941-954` 构造，`ContextOrchestrator` 在 `:558` 构造。
- `PostChatPipeline.process()` 是正常后处理入口：`neurova/post_chat_pipeline.py:842-1052`。
- 失败轮直接复用 `_step_save_session`：`neurova/agent/failed_turn_landing.py:31-98`。
- `context_compress` 与 `/compact` 共用 `ContextOrchestrator.manual_compact()`。

## 4. 不可破坏的契约

### 4.1 身份与记账

1. 发送者身份只由请求边界写 `neurova_request_user_id`；管线不得写 user_id。
2. 会话 owner 只由 `resolveSessionOwner()` 解析：显式 `session_owner_id` 优先，其次发送者，再归管理员。
3. usage 的 user 归发送者、agent 归成本 ContextVar；渠道运行台账归 agent owner。
4. `post_chat_ran` 是失败轮不补第二条 assistant 的防线，不得移动或重复判断。

### 4.2 请求状态与并发

1. `ChatContext` 的唯一 owner 是 `chat_context.py`；`chat_pipeline.py` 只再导出同一类，旧公共 import 路径不变，字段与动态字段不删、不改名。
2. `PostChatPipeline._step_results_ctx` 保留类级 ContextVar；后台任务继承同一上下文的行为不得改变。
3. `_bg_tasks`、`_bg_errors`、`_lastProactiveAskAt`、`_dependencies` 留在 façade 实例。
4. `ChatPipeline._compactionCooldowns` 留在 façade；时间线是持久事实源，内存字典只是投影。
5. `ContextOrchestrator` 的实例字段与 `object.__new__()` 可用的类级默认值保留。

### 4.3 顺序与协议

1. `_execute_steps()` 的步骤顺序、`execute()` 的 try/finally 不变。
2. `build_context()` 的 system/developer/tool/retrieval/window/envelope 顺序不变。
3. `PostChatPipeline.process()` 的两波响应路径和后台依赖顺序不变。
4. `_step_version_snapshot` 必须先于 `_step_extract_conversation_rules`。
5. 流式 content/reasoning/status/tool/reset/done 事件与取消快照语义不变。
6. 公开返回字典字段不变。

## 5. 路线比较

| 路线 | 优点 | 缺点 | 结论 |
|---|---|---|---|
| A. 全域组合委托 | 依赖显式、可独立替换 | 私有状态、monkeypatch、异步生命周期迁移面巨大 | 不选 |
| B. 纯领域 mixin | 机械迁移、MRO 兼容、状态留在 self | 隐式 self 耦合仍在 | 可选但缺少边界约束 |
| C. 混合 façade + mixin | 保留公共类与状态，领域边界清晰，兼容接缝可控 | 需要尺寸棘轮和唯一 owner 守卫 | **推荐** |

混合方案规则：

- 有真实独立实现的，迁移调用方并删除 façade 重复实现。
- 无独立实现但属于单一领域的，迁入领域 mixin。
- 跨多个领域的公共编排留 façade。
- 超过 300 行的方法先机械迁移，第二批再按顺序拆私有 helper；不得在迁移同批改行为。
- 800 行是完整文件上限，不是“方法体上限”：Phase 0 按 `end_lineno - lineno + 1` 加 import/类头预算预检；预检超限先调整分组，不得落地后再逃生。
- `build_context` 与 `_step_rsi_iteration` 的机械迁移、内部 helper 拆分必须分属不同 Phase；前者先验证 AST 等价，后者先验证调用序列与异常边界。

## 6. 目标文件结构

### 6.1 ContextOrchestrator

```text
neurova/context/
├── orchestrator.py                 # 公共类、构造、属性、兼容再导出，目标 <=450 行
├── orchestrator_runtime.py         # 装配、健康、身份、池生命周期
├── orchestrator_assembly.py        # build_context 主编排（738 行方法体）
├── orchestrator_reflection.py      # finish、反思记账、archive、窗口句柄
├── orchestrator_budget.py          # token 预算、工具载荷、经济性
├── orchestrator_fold.py            # 折叠存储、分代、恢复、manual_compact
├── orchestrator_window.py          # 窗口预算、抑制信号、反思水位
├── orchestrator_prompt.py          # system 段、情感、提问、时间/技能/工作区
└── orchestrator_tools.py           # 工具聚合、门控、渲染、_VECTOR_CACHES
```

### 6.2 ChatPipeline

```text
neurova/agent/
├── chat_pipeline.py                # ChatContext 兼容再导出、构造、属性、execute/_execute_steps，目标 <=500 行
├── chat_context.py                 # ChatContext 唯一类型 owner，字段与动态字段不变
├── chat_lifecycle.py               # 轮次收尾、失败落点、会话恢复、同步
├── chat_preflight.py               # 命令、hook、actionability、security
├── chat_tooling.py                 # 工具反射、技能获取/合成、成败反馈
├── chat_attachments.py             # 附件、ASR、视频帧、视觉路由
├── chat_retrieval.py               # 检索链、记忆、adaptive、上下文组装
├── chat_knowledge.py               # citation、lineage、EKB、结晶经验
├── chat_compaction.py              # 压缩、冷却、溢出恢复
├── chat_llm.py                     # effort/profile、LLM 调用、legacy、续写
├── chat_streaming.py               # 流式事件协议、citation buffer、取消快照
└── chat_finalization.py            # checkpoint、事实守卫、post-chat、结果、Stop hook
```

### 6.3 PostChatPipeline

```text
neurova/
├── post_chat_pipeline.py           # 公共类、状态、owner 兼容入口，目标 <=700 行
├── post_chat_contracts.py          # StepStatus、StepResult 唯一类型 owner
├── post_chat_core.py               # safe wrapper、process、后台任务、指标
├── post_chat_session.py            # session、quality、usage、artifact
├── post_chat_memory.py             # 温度、记忆、情感、冲突、快照、蒸馏
├── post_chat_response.py           # TTS、认知分析
├── post_chat_reflection.py         # 反思、提问、动机
├── post_chat_experience.py         # 经验、工作流、规则、技能漏斗
├── post_chat_evolution.py          # P0 工具进化、技能进化 pass
└── post_chat_rsi.py                # RSI、结晶、元认知、self-model、联想线索
```

所有 mixin 文件目标不超过 800 行；超过时按方法内聚继续拆，不设“无上限逃生口”。2026-11-29 按真实 AST `end_lineno - lineno + 1` 复算的迁移预算：

| 新文件 | 方法体下界 | 结论 |
|---|---:|---|
| `orchestrator_assembly.py` | 738 | 只放 `build_context` |
| `orchestrator_reflection.py` | 201 | finish/archive/窗口句柄 |
| `orchestrator_fold.py` | 611 | 分代/恢复/manual_compact |
| `orchestrator_window.py` | 638 | 窗口预算/抑制/反思水位 |
| `chat_retrieval.py` | 492 | 检索/adaptive/scope |
| `chat_knowledge.py` | 293 | citation/lineage/EKB/结晶 |
| `post_chat_core.py` | 421 | safe wrapper/process/后台 |
| `post_chat_experience.py` | 535 | 经验/工作流/规则/漏斗 |
| `post_chat_rsi.py`（机械迁移时） | 504 | Task 9b 再拆 helper |

这些是方法体下界，不含 import/类头；Task 0 仍须把完整文件预估加到 800 行门内，超限时继续分组而不是落地后放宽。

## 7. 状态与符号单一 owner

| 状态/符号 | 唯一 owner | façade 兼容方式 |
|---|---|---|
| `ChatContext` | `chat_context.py` | façade 再导出同一类；旧 import 路径不变，`__module__` 变更属显式契约归一 |
| `_compactionCooldowns` | `ChatPipeline` 实例 | 不迁 |
| `_step_results_ctx` | `PostChatPipeline` 类 | 不迁 |
| `_bg_tasks/_bg_errors` | `PostChatPipeline` 实例 | 不迁 |
| `StepStatus`、`StepResult` | `post_chat_contracts.py` | façade 再导出同一类型；mixin 从 contracts 导入 |
| `resolveSessionOwner/_adminOwnerId` | `post_chat_pipeline.py` | 保留 owner；session mixin 经 façade 薄方法 `_resolveSessionOwner` 调用，旧 patch 不失效 |
| `_PROGRAMMING_ERRORS/_BACKGROUND_ENV` | `PostChatPipeline` 类 | 方法经 `self` 读取；`background_enabled` 留 façade，避免 mixin 反向引用类 |
| `REFLECTION_*` | `PostChatPipeline` 类 | reflection mixin 经 `self` 读取，不复制常量 |
| `_VECTOR_CACHES` | `orchestrator_tools.py` | façade 再导出同一对象；`skill_tools.py` 改读 owner |
| `run_skill_evolution_pass` | `post_chat_evolution.py` | façade 再导出；调用方法保留薄委托以兼容 patch |
| `render_tools_description/_build_tools_for_llm` | `orchestrator_tools.py` | façade 再导出；类方法保留薄委托 |
| `_COOLDOWN_REPLAY_LIMIT` | `chat_compaction.py` | façade 再导出同一常量 |
| 附件 notice/类型常量 | notice 归 `chat_attachments.py`；类型集合/图像函数归既有 `attachment_turn_injection.py` | façade 再导出同一对象 |
| `turn_pacing` | `cognitive_layers/turn_pacing.py` | orchestrator 直接消费 owner；post-chat 旧再导出可保留给外部调用方 |

## 8. 兼容接缝矩阵

| 接缝 | 处理 |
|---|---|
| `patch.object(ChatPipeline, "_step_*")` | 方法经 MRO 继承，继续命中公共类 |
| `patch("neurova.context.orchestrator._build_tools_for_llm")` | façade 保留模块名再导出，`build_tools_for_llm()` 留薄委托 |
| `patch("neurova.context.orchestrator.render_tools_description")` | façade 保留再导出，`get_tools_description()` 留薄委托 |
| `patch("neurova.context.orchestrator.datetime")` | `_build_current_time_section` 留 façade 薄委托并显式读 façade 当前 `datetime` |
| `patch("neurova.post_chat_pipeline.run_skill_evolution_pass")` | façade 再导出，RSI 调用经 façade 薄方法 |
| `patch("neurova.post_chat_pipeline.resolveSessionOwner")` | session mixin 调 `self._resolveSessionOwner(metadata)`；薄方法读 façade 当前函数 |
| `StepStatus/StepResult` 构造 | mixin 从 `post_chat_contracts` 导入同一类型，不 import façade |
| `ChatContext` 注解 | mixin 从 `chat_context` 导入同一类；façade 再导出，禁止 mixin import façade 或改字符串注解 |
| `patch("_adminOwnerId")` | owner 函数留 façade，`_resolveSessionOwner` 仍读当前全局，测试与生产导入不变 |
| 直接 import `_VECTOR_CACHES` | 同一对象再导出；生产消费方改到 owner |
| 源码字符串/AST 守卫 | 改读真实 owner 方法源码；不得留指向 façade 的假引用 |
| `inspect.getsource(PostChatPipeline.process)` | `process` 机械迁移后仍保留步骤顺序字面量；必要时改读 mixin owner |
| logger monkeypatch | 只在现有测试证明需要时加 façade logger 代理；不得预先造抽象 |

## 9. 分批顺序

1. Phase 0：契约、patch 清单、AST 快照、尺寸基线。
2. Phase 1：Context 工具聚合/门控/渲染。
3. Phase 2：Chat 附件/视觉。
4. Phase 3：Chat 压缩/冷却/溢出。
5. Phase 4：PostChat 执行内核/响应增强。
6. Phase 5：PostChat session/memory/owner 保障。
7. Phase 6：Chat preflight/tooling。
8. Phase 7：Chat retrieval 与 knowledge 分两文件迁移。
9. Phase 8：PostChat reflection/experience。
10. Phase 9：PostChat evolution/RSI 机械迁移。
11. Phase 9b：单独拆 `_step_rsi_iteration` 私有 helper。
12. Phase 10：Context budget/fold/window 三分支迁移。
13. Phase 11：Context assembly/reflection/prompt/runtime 迁移。
14. Phase 11b：单独拆 `build_context` 私有 helper，保持段序。
15. Phase 12：Chat LLM/stream/finalization/lifecycle。
16. Phase 13：尺寸棘轮收口、消费方清理、文档与审计回写。

每阶段结束必须满足：结构红灯已实证、业务回归零新增、AST/调用序列等价、静态门禁通过、真实链路活验通过、独立审查无 Critical/Important。

## 10. 回滚与风险

- 每阶段只改一个领域；回滚单位为该阶段新增 mixin、façade diff、测试和消费方 diff。
- A/B runner 在本地忽略目录 `artifacts/pipeline-split/<phase>-before/` 与 `<phase>-current/` 留存精确字节和 SHA-256（产物不入库，历史入库快照已于 2026-12-22 退役）；`in_progress` 未清除时拒绝覆盖，回滚只恢复该 phase 点名文件。
- 共享文件 A/B 只替换本阶段点名文件，`finally` 恢复当前内容，比较 `FAILED tests/` 集合。
- 不删除旧实现直到新 owner 被所有生产消费方接通且回归通过。
- 发现循环导入时优先恢复懒 import；不得靠吞异常掩盖。
- 真实活验使用临时数据根、隔离成本库与 mock LLM（不产生付费调用）、空 MCP 配置；runner 必须先清除继承的数据/成本/RSI/evolution 路径环境变量，再创建本轮临时根并核对生产解析根。外部根保存逐文件 SHA-256，并通过前后进程快照识别仓库 `start_server.py`/uvicorn 写进程；只有同一 PID（创建时间相同）持续存在、数据根未变且覆盖精确变更路径时才登记为并发服务干扰。未归属变更仍判红，外来真实数据不得删除、覆盖或恢复。
- Windows 临时库句柄导致清理失败时如实记录，进程退出后只清理本轮精确临时根。

## 11. 最终验收

- 三个 façade 分别不超过 450/500/700 行，所有 mixin 不超过 800 行；分组预算在迁移前用真实 AST 跨度证明。
- `build_context` 与 `_step_rsi_iteration` 在各自机械迁移 Phase 后，还有独立 helper 拆分 Phase 与行为证据。
- `chat_pipeline.py` 字节数低于 165000，`post_chat_pipeline.py` 低于 260000。
- 三个公共类名、方法签名、返回字段、ContextVar、实例状态与 MRO 唯一 owner 守卫全绿。
- 同功能实现只剩一处被生产消费；兼容再导出必须与 owner 同一对象。
- `/v1/chat`、`/v1/chat/stream`、console REST/WS、渠道、失败轮、后台 drain 真链路通过。
- 审计报告、CSV 台账、`docs/INDEX.md` 与 `docs/CONTEXT.md` 同步；未提交前不声称已提交。
