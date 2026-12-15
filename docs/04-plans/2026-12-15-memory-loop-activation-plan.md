# 记忆学习闭环通电与反思相关性注入（2026-12-15）

> 状态：批一（A/B）与批二（C）已实施（本地未提交）。
> 来源：ReHarness（arXiv:2610.12668）对照后的本仓自查。**只改本仓现有功能，不引入第三方实现**：不引入修订 Agent、修订版示范、源轨迹归档、CL-Bench。

## 0. 结论

本仓缺的不是"再一层学习机制"，而是把已建成但没通电/没消费的闭环接通：

- **反思注入不看当前输入**：`select_reflection_logs` 只按状态/置信取 ≤3 条（`neurova/context/orchestrator_reflection.py:64-88`），调用点手里有 `user_input` 却没传（`neurova/context/orchestrator_assembly.py:102`）。旧反思会被无条件取回，这正是 ReHarness 指出的"旧经验反复误导"在本仓的暴露面。
- **记忆重纪律默认关，且开关/计数零消费方**：`NEUROVA_MEMORY_DISCIPLINE` 默认 off（`neurova/memory_discipline.py:26,66`）；`setMemoryDisciplineEnabled` / `disciplineCounters` 全仓无运行期调用方（仅定义），翻默认没有读面。
- **溯源表是死表**：`memory_provenance` 只有 DDL（`neurova/memory/scripts/init_db.py:174`），全仓零写入零读取。

批一（本次实施）：A 反思注入加相关性；B 纪律读数 + 运行期开关。
批二（待拍板）：C `memory_provenance` 接或删。

## 1. 批一 A：反思注入加相关性

### 现状与改法

- 现状：`select_reflection_logs(growth_log_manager, total_limit=3, validated_limit=2)`；`read_logs(limit=50)` 按时间倒序，validated 按置信 top2，其余 pending/applied 补足。
- 改法：新增可选参数 `user_input: str = ""`（向后兼容，旧调用零改动）。非空时对候选做**软相关过滤**：
  - 用知识库批次单源分词（`_tokenize_for_match`，`neurova/skills/experience_knowledge_base.py:115`）把当前输入与条目教训正文（`insights[0]` 优先，回落 `content`/`title`）切成 2-gram 集合；
  - 若至少一条有重叠，只保留有重叠的条目；**全部无重叠则退回原全集**（避免"查不到就把注入饿死"）；
  - 过滤后仍按原规则排序与截断（validated 置信 top2 → pending/applied 时间序 → 总 ≤3）。
- 接线：`orchestrator_assembly._buildSystemSections(user_input)` 传参（`:102`）。
- 单源：新增模块级 `reflectionLessonText()` 作为"注入正文取法"的唯一实现，`_reflectionLesson` 改为委托，避免选择侧与渲染侧各写一份取法（教义第 6 条）。

### 红灯

`tests/unit/cognitive/test_reflection_injection_relevance.py`：

1. 有查询时只保留相关的：3 条候选（排序/数据库价格/确认关注点），查询"数据库里价格字段怎么查"→ 只出数据库那条；
2. 无查询时行为不变：`user_input` 缺省 → 仍取 ≤3 条（旧行为）；
3. 全不相关退回全集：查询"今天天气"对 3 条技术教训零重叠 → 仍取 ≤3 条；
4. 名额与 validated 优先级不破：相关集合里 validated 按置信取 2、pending 补 1、无关条目剔除。

### 绿判据与影响面

- 上述 4 条绿 + 既有 `tests/unit/cognitive/test_reflection_effectiveness_loop.py` 与 `tests/unit/context/test_orchestrator_layout.py` 零新增失败。
- 影响面：每轮系统段 `reflection_logs` 选择；`reflection_injection` 读数（entered_view/missed）不变口径；无新增存储/模型调用。
- 净 LOC（实测）：`orchestrator_reflection.py +58/−6`、`orchestrator_assembly.py +3/−3`，合计生产池 **+61/−9**。
- 回滚：调用点不传 `user_input` 即回到旧行为（参数缺省）。

## 2. 批一 B：纪律读数 + 运行期开关

### 现状与改法

- 现状：门控只认进程启动时读一次的 env；`disciplineCounters()`（候选/观测/转正/失效/敏感审阅计数）与 `setMemoryDisciplineEnabled()` 无任何调用方。
- 改法（复用现有函数，不新增状态）：
  - `GET /api/v1/memory-settings/settings/discipline`（admin）：返回 `{enabled, env, counters, promotionMinTasks, supersessionScanLimit}`；
  - `PUT /api/v1/memory-settings/settings/discipline`（admin）：`{enabled: bool}` → 调 `setMemoryDisciplineEnabled`，进程内生效，重启回 env 初值；
  - 路由必须注册在 `/settings/{section}` **之前**（FastAPI 按注册顺序匹配；同 `tests/integration/test_memory_settings_export_route_order.py` 的既有纪律）。
- 用途：灰度试验不再需要改 env 重启——开→跑真实流量→看 `counters` 的 candidate/promoted/superseded→决定是否翻默认。

### 红灯

`tests/unit/api/test_memory_settings_api_auth.py` 增补（5 条）：

1. 普通用户 GET `/settings/discipline` → 403；
2. admin GET → 200，`data.enabled` 为 bool、`data.counters` 含 `candidateMarked/promoted/superseded`；
3. admin PUT `{enabled: true}` → GET 读回 true；测试结束恢复 false（进程级状态，防泄漏）；
4. 未认证 GET → 401；
5. 普通用户 PUT → 403。

### 绿判据与影响面

- 上述 5 条绿 + 既有 memory-settings 鉴权/路由顺序测试零新增失败。
- 影响面：仅 memory-settings 端点面 +1 GET/+1 PUT（OpenAPI 生成物会更新，属预期）；门控默认仍 off，行为不变。
- 净 LOC（实测）：`memory_settings_api.py +55/−0`。
- 回滚：删除两端点即恢复；门控本身不受影响。

## 3. 批二 C：`memory_provenance` 接线（已实施，2026-12-15）

原状：表结构 `id/memory_id/origin/original_content/transformations/creation_context/created_by/created_at`（`init_db.py:174`），全仓零读写。

选项对比（决策采用 C1）：

| 选项 | 做法 | 影响面 | 代价/不可逆点 |
|---|---|---|---|
| C1 接（采用） | 在 `remember`/`_applyContentChange` 两个写入咽喉落 `(memory_id, origin, creation_context, original_content)`；读面挂到既有 `lineage.py`（唯一谱系读口），不新增端点 | 记忆主写入咽喉 + 正文改写 + 谱系读面 | 每写一行多一次 insert；`original_content` 与 memories.content 冗余，已定口径：普通 remember 存 NULL，仅正文改写存改写前原文 |
| C2 删 | 迁移里 drop 表 + 更新架构文档/表清单 | 无运行时影响 | 溯源能力永久放弃；`13-memory-intelligence-enhancements.md` 等文档需同步 |

实施口径与落点：

- 运行期建表：`manager_storage._init_persistence_db` 补 `memory_provenance` DDL + `idx_provenance_memory`（与 `init_db.py` 同构；旧库启动即幂等补齐）。
- 写：`_recordProvenance`（唯一写点，fail-soft）——`remember` 新行落来源；`_applyContentChange` 正文改写落 `content_update` 并带改写前原文。**边界**：批量导入（`persist_memory_batch` 的 import 路径）与存储引擎 flush 不落来源——它们是导入/落盘旁路，不是"新事实"主咽喉（导入行自带 origin/metadata）；要覆盖需另批按来源批次补写。
- 读：`provenanceRecordsFor(row)`（唯一读点，作用域三键 fail-closed）；`memoryLineage` 每个节点附 `provenance`（最近 20 条）。
- 租户/作用域：`creation_context` 固定落 `agent_id/neuser_id/user_id`；M-25 允许自定义 id 跨作用域重号，读侧只按 memory_id 会串域，故三键不匹配或缺失即丢弃。
- 测试：`tests/unit/memory/test_memory_provenance_wiring.py`（4 条：新写入落行 / 改写留原文 / 链节点可读 / 跨作用域不回流）。
- 净 LOC（实测）：`manager_storage.py +123/−0`、`manager_ingest.py +8/−0`、`lineage.py +10/−0`，合计生产池 **+141/−0**。
- 回滚：停写 `_recordProvenance` 即回到"表在但无人写"；读面 `nodes[].provenance` 为空数组，不影响既有链读。

## 4. 不做

- 不引入 ReHarness 的 Revision Agent / `revised_reflection` 契约 / 修订版示范 / 源轨迹归档 / CL-Bench；
- 不把对话反思改成 LLM 生成（确定性模板是当前稳定性的来源）；
- 不做四套经验存储（growth_log / meta ledger lessons / EKB / MemCore）的合并重构（R6/R7 大项，另批）；
- 不改反思注入的 ≤3 名额与 validated 优先级。

## 5. 验证与纪律

- R3：先红后绿，红/绿输出进提交说明；本批只跑相关文件单测（不裸跑全量）。
- R4：真后端 9527 两轮对话，核对 `reflection_injection` 读数与注入内容；GET/PUT 纪律端点用 admin 令牌各打一次。
- R6：分词复用知识库单源；注入正文取法收口到 `reflectionLessonText`；纪律读写复用 `memory_discipline` 现有函数，不新增状态。
- R7：本批不新增处置状态/状态机。
- 文档登记：`docs/0-index/README.md` 的 04-plans 节增补本文件一行；该文件当前含其他会话在途改动，提交时按 hunk 过滤暂存，不卷入他人改动。

## 6. 批一执行回执（2026-12-15；A 已随 2950a84ba 落地，B 随本批提交）

### 红灯（改前）

`pytest tests/unit/cognitive/test_reflection_injection_relevance.py tests/unit/api/test_memory_settings_api_auth.py -q --noconftest`：

```
7 failed, 13 passed
- 相关性 3 条失败（select_reflection_logs 无 user_input 过滤）
- 纪律端点 4 条失败（GET 404 "Unknown section: discipline" / PUT 405）
```

> 备注：当时工作区存在他会话在途的 `neurova/core/tool_call_journal.py` dataclass 编译错误，根 conftest 导入即崩，故先用 `--noconftest` 取证；该文件修复后已按正常 conftest 复跑（见下）。

### 绿灯（改后）

```
pytest tests/unit/cognitive/test_reflection_injection_relevance.py -q --noconftest
4 passed

pytest tests/unit/api/test_memory_settings_api_auth.py -q --noconftest
16 passed
```

### 合并回归 + A/B（正常 conftest）

```
pytest tests/unit/cognitive/test_reflection_injection_relevance.py \
  tests/unit/api/test_memory_settings_api_auth.py \
  tests/unit/cognitive/test_reflection_effectiveness_loop.py \
  tests/unit/context/test_orchestrator_layout.py \
  tests/unit/context/test_reflection_view_accounting_b6_11.py \
  tests/integration/test_memory_settings_export_route_order.py -q
61 passed

# A/B 基线（HEAD=307fd9c35 临时 worktree，同一 .venv 解释器，跑 5 个既有文件）
52 passed
```

基线 52 与现状 61 的差 9 条为本次新增用例（A 4 + B 5），**既有用例零新增失败**。

### live-verify

1. **真编排链（A）**：`PYTHONPATH=. python tests/manual/reflection_view_accounting_b6_11.py` → `LIVE-VERIFY PASSED`（六条读数：未进视图不记账/进视图记账/压缩淘汰/降档兜底/连击清零/metrics 抓取）。
2. **真后端（B）**：隔离数据根 + 9533 + bootstrap admin 登录后，真 HTTP 往返：
   - `GET /api/v1/memory-settings/settings/discipline` → `enabled:false, env:NEUROVA_MEMORY_DISCIPLINE, counters{...}, promotionMinTasks:3, supersessionScanLimit:200`
   - `PUT {"enabled":true}` → `enabled:true`；再 GET 读回 `true`；`PUT {"enabled":false}` 恢复 `false`
   - 验证后已停 9533 并清理隔离数据根。

### 改动文件

- `neurova/context/orchestrator_reflection.py`（+58/−6）
- `neurova/context/orchestrator_assembly.py`（+3/−3）
- `neurova/api/endpoints/memory_settings_api.py`（+55/−0）
- `tests/unit/cognitive/test_reflection_injection_relevance.py`（新增）
- `tests/unit/api/test_memory_settings_api_auth.py`（+5 用例）
- `docs/04-plans/2026-12-15-memory-loop-activation-plan.md`（本文件）
- `docs/0-index/README.md`（04-plans 登记一行）

## 7. 批二 C 执行回执（2026-12-15，随本批提交）

### 红灯（改前）

```
pytest tests/unit/memory/test_memory_provenance_wiring.py -q
4 failed（provenanceRecordsFor 不存在 / 链节点无 provenance）
```

### 绿灯（改后）

```
pytest tests/unit/memory/test_memory_provenance_wiring.py -q
4 passed
```

### 回归 + A/B

```
# C 相关既有套件（lineage×2 + discipline + sleep×3）
现状 79 passed；基线（HEAD 临时 worktree）79 passed
# 并入 B 的鉴权套件后：现状 95 passed / 基线 90 passed（差 5 条为 B 新增用例）
零新增失败；ruff 全过。
```

### live-verify（真后端 9533 + 真 HTTP）

- 隔离数据根 + bootstrap admin 登录；
- `POST /api/v1/memory` 建 "old fact: repo in Shenzhen" → `mem_000001`；
- `PUT /api/v1/memory/mem_000001` 改为 "new fact: repo moved to Dongguan"；
- `GET /api/v1/memory/mem_000001/lineage` → `nodes[0].provenance` 两条：
  `agent content_update original_content='old fact: repo in Shenzhen'` 与
  `agent None None`（创建来源）。验证后已停 9533 并清理隔离数据根。

### 改动文件（C）

- `neurova/cognitive_layers/memory_layer/manager_storage.py`（+123/−0）
- `neurova/cognitive_layers/memory_layer/manager_ingest.py`（+8/−0）
- `neurova/cognitive_layers/memory_layer/lineage.py`（+10/−0）
- `tests/unit/memory/test_memory_provenance_wiring.py`（新增）

## 8. 闭环状态（2026-12-15）

已闭环：批一 A/B、批二 C 的代码、红→绿、A/B、live-verify、文档回执。

共享树实况（收尾时复核）：

- **批一 A 已随 main 落地**：`2950a84ba fix(context): 补回 reflectionLessonText 单源取法，修复 main 导入断链`——另一会话在 06f78badd 装配改动里引用了本会话尚未落盘的
  `reflectionLessonText`，导致 main 不可导入；该笔把本批 A 的 `orchestrator_reflection.py` 改动与
  `test_reflection_injection_relevance.py` 原样补齐（含红/绿证据），A 由此进入 HEAD。
- 仍在工作区：B（`memory_settings_api.py` + 鉴权用例）与 C（storage/ingest/lineage + provenance 用例），未提交。

生成物（本批新增 2 个端点引起，且 HEAD 自身已漂移）：已重生成

```
scripts/generate_api_inventory.py --write   # API-FACTS 5 文件 + api_inventory.md
scripts/export_openapi.py                   # contracts/openapi.snapshot.json
pytest tests/unit/ci/test_opt11_generated_config_freshness.py -q
44 passed（含本批新用例）
```

读数 1177 路径 / 1374 操作。HEAD 文档仍写 1150/1346：4b2e0c048（O5 原型面端点）提交时没重生成，guard 在 HEAD 已红；本批重生成把真实形状（HEAD 1175 + 本批 2）补齐，**与 B/C 同笔提交即自洽**，不再有"别的会话在途端点"口径问题。

未闭环项（按纪律登记，不静默遗留）：

- **B/C 提交**：随本计划单笔提交（B/C 代码 + 测试 + 生成物 + 本文档；A 已在 2950a84ba，不重复）。INDEX/0-index 的他会话 05-reports hunk 用过滤 patch 暂存，不卷入。
- **批量导入/flush 不落来源**：见 §3 边界；导入行自带 origin/metadata，若需来源批次另立卡。
- **硬删不删 provenance**：SQLite 未开 `PRAGMA foreign_keys`，FK 只作声明；孤儿行不进任何读面（lineage 按可见链节点查），暂无害。
- **环境**：C: 盘余 ~287MB，临时 worktree 无法在 C 上创建；本批临时件（隔离数据根/token/日志/worktree）已清，未动他人 temp。
