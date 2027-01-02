# Neurova 前端 API 清单（生成物）

<!-- API-INVENTORY:BEGIN -->
> **生成命令**：`python scripts/generate_api_inventory.py --write`
> **快照日期**：2027-01-02
> **事实源**：前端模块 `NeurUI/src/api/modules/`；后端端点 `neurova/api/endpoints/`与真实 `create_app().openapi()`。
> **真实 API 读数**：端点模块 101 个；OpenAPI 路径 1223 条；HTTP 操作 1430 个（DELETE 88 / GET 652 / PATCH 2 / POST 583 / PUT 105）。
> 本表**由脚本产出，不要手改**；接口报文与字段以 [API_REFERENCE.md](../02-api/API_REFERENCE.md) 为准。

过期判据不是日历而是**双向差集**：代码树增删一个模块，本表与代码树的差集即非空，守卫 `tests/unit/test_api_inventory_freshness_guard.py` 立刻报红并给出差集两侧的名单。

## 一、前端 API 模块（63 个）

| 模块文件 | 消费的后端前缀 | barrel 导出 | 仓内引用处 |
|------|------|------|------|
| `NeurUI/src/api/modules/agent-migration.ts` | `/agents` | **否** | 2 |
| `NeurUI/src/api/modules/agent-package.ts` | `/agents` | **否** | 1 |
| `NeurUI/src/api/modules/agents.ts` | `/agents` | **否** | 2 |
| `NeurUI/src/api/modules/analytics.ts` | `/analytics` | **否** | 3 |
| `NeurUI/src/api/modules/asr.ts` | `/audio` | **否** | 3 |
| `NeurUI/src/api/modules/audit.ts` | `/audit` | **否** | 3 |
| `NeurUI/src/api/modules/benchmark.ts` | `/benchmark` | **否** | 4 |
| `NeurUI/src/api/modules/build.ts` | `/build` | **否** | 3 |
| `NeurUI/src/api/modules/channel-configs.ts` | `/channel-adapters`, `/channel-configs` | **否** | 19 |
| `NeurUI/src/api/modules/channel-sharing.ts` | `/channel-sharing` | **否** | 1 |
| `NeurUI/src/api/modules/collaboration.ts` | `/collaboration`, `/neurflow`, `/projects` | **否** | 20 |
| `NeurUI/src/api/modules/collaborationRoom.ts` | `/collaboration` | **否** | 2 |
| `NeurUI/src/api/modules/computer.ts` | `/computer` | **否** | 4 |
| `NeurUI/src/api/modules/console.ts` | `/audio`, `/console` | **否** | 13 |
| `NeurUI/src/api/modules/context.ts` | `/context` | **否** | 5 |
| `NeurUI/src/api/modules/cost.ts` | `/budgets`, `/cost-rollup` | **否** | 2 |
| `NeurUI/src/api/modules/enhanced-users.ts` | `/enhanced-users` | 是 | 1 |
| `NeurUI/src/api/modules/experience.ts` | `/experience` | **否** | 4 |
| `NeurUI/src/api/modules/files.ts` | `/files` | **否** | 9 |
| `NeurUI/src/api/modules/firewall.ts` | `/firewall` | **否** | 4 |
| `NeurUI/src/api/modules/generation.ts` | `/generation` | **否** | 7 |
| `NeurUI/src/api/modules/governance.ts` | `/channel-adapters`, `/governance` | **否** | 4 |
| `NeurUI/src/api/modules/groups.ts` | `/groups` | **否** | 5 |
| `NeurUI/src/api/modules/growth.ts` | `/growth` | **否** | 9 |
| `NeurUI/src/api/modules/health.ts` | `/health` | **否** | 5 |
| `NeurUI/src/api/modules/home.ts` | `/home` | **否** | 3 |
| `NeurUI/src/api/modules/knowledge-graph.ts` | `/knowledge-graph` | **否** | 2 |
| `NeurUI/src/api/modules/knowledge.ts` | `/knowledge`, `/knowledge-graph`, `/semantic-search` | **否** | 22 |
| `NeurUI/src/api/modules/knowledgeEval.ts` | `/knowledge` | **否** | 4 |
| `NeurUI/src/api/modules/language.ts` | `/language` | **否** | 4 |
| `NeurUI/src/api/modules/marketplace.ts` | `/marketplace` | **否** | 1 |
| `NeurUI/src/api/modules/media.ts` | `/media` | **否** | 1 |
| `NeurUI/src/api/modules/memory-settings.ts` | `/memory-settings` | **否** | 4 |
| `NeurUI/src/api/modules/memory.ts` | `/enhanced-memory-search`, `/memory`, `/memory-enhancement`, `/memory-share-groups`, `/semantic-search` | **否** | 18 |
| `NeurUI/src/api/modules/metacognition.ts` | `/metacognition` | **否** | 4 |
| `NeurUI/src/api/modules/mobile.ts` | `/mobile` | **否** | 2 |
| `NeurUI/src/api/modules/models.ts` | `/models` | **否** | 14 |
| `NeurUI/src/api/modules/monitor.ts` | `/monitor` | **否** | 2 |
| `NeurUI/src/api/modules/negative-screen.ts` | `/negative-screen`, `/notifications` | **否** | 6 |
| `NeurUI/src/api/modules/neuacp.ts` | `/external-agents`, `/teams` | **否** | 7 |
| `NeurUI/src/api/modules/neurflow.ts` | `/neurflow` | **否** | 7 |
| `NeurUI/src/api/modules/notifications.ts` | `/notifications` | **否** | 5 |
| `NeurUI/src/api/modules/ontology.ts` | `/knowledge` | **否** | 48 |
| `NeurUI/src/api/modules/plans.ts` | `/plans` | **否** | 3 |
| `NeurUI/src/api/modules/projects.ts` | `/projects` | **否** | 5 |
| `NeurUI/src/api/modules/providers.ts` | `/providers` | **否** | 13 |
| `NeurUI/src/api/modules/quality.ts` | `/quality` | **否** | 5 |
| `NeurUI/src/api/modules/rsiGovernance.ts` | `/governance` | **否** | 2 |
| `NeurUI/src/api/modules/sandbox.ts` | `/sandbox` | 是 | 0 |
| `NeurUI/src/api/modules/scheduler.ts` | `/scheduler` | **否** | 3 |
| `NeurUI/src/api/modules/sessionSync.ts` | `/sync` | **否** | 2 |
| `NeurUI/src/api/modules/settings.ts` | `/governance`, `/settings` | **否** | 14 |
| `NeurUI/src/api/modules/skill-pool.ts` | `/marketplace`, `/skill-pool` | **否** | 9 |
| `NeurUI/src/api/modules/sleep.ts` | `/sleep` | **否** | 8 |
| `NeurUI/src/api/modules/stats.ts` | `/stats` | 是 | 6 |
| `NeurUI/src/api/modules/studio.ts` | `/studio` | **否** | 6 |
| `NeurUI/src/api/modules/system-logs.ts` | — | **否** | 1 |
| `NeurUI/src/api/modules/tasks.ts` | `/tasks` | 是 | 0 |
| `NeurUI/src/api/modules/teams.ts` | `/teams` | **否** | 6 |
| `NeurUI/src/api/modules/text-evolution.ts` | `/evolution` | **否** | 3 |
| `NeurUI/src/api/modules/tool-layers.ts` | `/tool-layers` | **否** | 2 |
| `NeurUI/src/api/modules/tools.ts` | `/tools` | **否** | 1 |
| `NeurUI/src/api/modules/trace.ts` | `/trace` | **否** | 4 |

> `NeurUI/src/api/index.ts` 是 axios 实例与鉴权拦截器，`NeurUI/src/api/auth.ts` / `NeurUI/src/api/neuron.ts` 是模块目录之外的单文件客户端，三者不属本表模块口径。

## 二、后端挂载前缀（104 条）

| 端点模块 | 挂载前缀 |
|------|------|
| `neurova/api/endpoints/acp_api.py` | `/api/acp` |
| `neurova/api/endpoints/coordination_api.py` | `/api/coordination` |
| `neurova/api/endpoints/neuron.py` | `/api/neuron` |
| `neurova/api/endpoints/home.py` | `/api/v1` |
| `neurova/api/endpoints/agent_communication_api.py` | `/api/v1/agent-communication` |
| `neurova/api/endpoints/agent_enhancement.py` | `/api/v1/agent-enhancement` |
| `neurova/api/endpoints/agent.py` | `/api/v1/agents` |
| `neurova/api/endpoints/agent_checkpoints_api.py` | `/api/v1/agents` |
| `neurova/api/endpoints/agent_migration.py` | `/api/v1/agents` |
| `neurova/api/endpoints/agent_package.py` | `/api/v1/agents` |
| `neurova/api/endpoints/analytics.py` | `/api/v1/analytics` |
| `neurova/api/endpoints/artifacts_api.py` | `/api/v1/artifacts` |
| `neurova/api/endpoints/audio.py` | `/api/v1/audio` |
| `neurova/api/endpoints/audit.py` | `/api/v1/audit` |
| `neurova/api/endpoints/auth.py` | `/api/v1/auth` |
| `neurova/api/endpoints/auth_2fa.py` | `/api/v1/auth/2fa` |
| `neurova/api/endpoints/auth_oidc.py` | `/api/v1/auth/oidc` |
| `neurova/api/endpoints/backup_api.py` | `/api/v1/backups` |
| `neurova/api/endpoints/benchmark.py` | `/api/v1/benchmark` |
| `neurova/api/endpoints/budget_api.py` | `/api/v1/budgets` |
| `neurova/api/endpoints/build_mode.py` | `/api/v1/build` |
| `neurova/api/endpoints/builder.py` | `/api/v1/builder` |
| `neurova/api/endpoints/channels.py` | `/api/v1/channel-adapters` |
| `neurova/api/endpoints/channel_config.py` | `/api/v1/channel-configs` |
| `neurova/api/endpoints/channel_sharing.py` | `/api/v1/channel-sharing` |
| `neurova/api/endpoints/chat.py` | `/api/v1/chat` |
| `neurova/api/endpoints/collaboration_api.py` | `/api/v1/collaboration` |
| `neurova/api/endpoints/collaboration_room_api.py` | `/api/v1/collaboration` |
| `neurova/api/endpoints/computer.py` | `/api/v1/computer` |
| `neurova/api/endpoints/computer_api.py` | `/api/v1/computers` |
| `neurova/api/endpoints/console.py` | `/api/v1/console` |
| `neurova/api/endpoints/context.py` | `/api/v1/context` |
| `neurova/api/endpoints/cost_rollup_api.py` | `/api/v1/cost-rollup` |
| `neurova/api/endpoints/crystallized_health_api.py` | `/api/v1/diagnostics` |
| `neurova/api/endpoints/enhanced_memory_search_api.py` | `/api/v1/enhanced-memory-search` |
| `neurova/api/endpoints/enhanced_users_api.py` | `/api/v1/enhanced-users` |
| `neurova/api/endpoints/text_evolution_api.py` | `/api/v1/evolution` |
| `neurova/api/endpoints/experience_knowledge_api.py` | `/api/v1/experience` |
| `neurova/api/endpoints/external_agents_api.py` | `/api/v1/external-agents` |
| `neurova/api/endpoints/files_api.py` | `/api/v1/files` |
| `neurova/api/endpoints/firewall.py` | `/api/v1/firewall` |
| `neurova/api/endpoints/generation.py` | `/api/v1/generation` |
| `neurova/api/endpoints/governance.py` | `/api/v1/governance` |
| `neurova/api/endpoints/groups_api.py` | `/api/v1/groups` |
| `neurova/api/endpoints/growth.py` | `/api/v1/growth` |
| `neurova/api/endpoints/health.py` | `/api/v1/health` |
| `neurova/api/endpoints/image.py` | `/api/v1/image` |
| `neurova/api/endpoints/knowledge_access_facade.py` | `/api/v1/knowledge` |
| `neurova/api/endpoints/knowledge_core.py` | `/api/v1/knowledge` |
| `neurova/api/endpoints/knowledge_graph_api.py` | `/api/v1/knowledge-graph` |
| `neurova/api/endpoints/knowledge_integration.py` | `/api/v1/knowledge-integration` |
| `neurova/api/endpoints/knowledge_categories_api.py` | `/api/v1/knowledge/categories` |
| `neurova/api/endpoints/language_api.py` | `/api/v1/language` |
| `neurova/api/endpoints/logs.py` | `/api/v1/logs` |
| `neurova/api/endpoints/logs_api.py` | `/api/v1/logs-api` |
| `neurova/api/endpoints/marketplace.py` | `/api/v1/marketplace` |
| `neurova/api/endpoints/mcp_server_api.py` | `/api/v1/mcp` |
| `neurova/api/endpoints/media.py` | `/api/v1/media` |
| `neurova/api/endpoints/memory/consolidation_policy.py` | `/api/v1/memory` |
| `neurova/api/endpoints/memory_assets_api.py` | `/api/v1/memory-assets` |
| `neurova/api/endpoints/memory_enhancement.py` | `/api/v1/memory-enhancement` |
| `neurova/api/endpoints/memory_proxy_api.py` | `/api/v1/memory-proxy` |
| `neurova/api/endpoints/memory_settings_api.py` | `/api/v1/memory-settings` |
| `neurova/api/endpoints/memory_share_groups.py` | `/api/v1/memory-share-groups` |
| `neurova/api/endpoints/metacognition_api.py` | `/api/v1/metacognition` |
| `neurova/api/endpoints/mobile_pairing.py` | `/api/v1/mobile` |
| `neurova/api/endpoints/mobile_push.py` | `/api/v1/mobile/push` |
| `neurova/api/endpoints/model.py` | `/api/v1/models` |
| `neurova/api/endpoints/monitor.py` | `/api/v1/monitor` |
| `neurova/api/endpoints/negative_screen_settings.py` | `/api/v1/negative-screen` |
| `neurova/api/endpoints/neurflow_api.py` | `/api/v1/neurflow` |
| `neurova/api/endpoints/notifications.py` | `/api/v1/notifications` |
| `neurova/api/endpoints/openplatform_keys.py` | `/api/v1/openplatform` |
| `neurova/api/endpoints/phase3_api.py` | `/api/v1/phase3` |
| `neurova/api/endpoints/plans.py` | `/api/v1/plans` |
| `neurova/api/endpoints/plugin.py` | `/api/v1/plugins` |
| `neurova/api/endpoints/projects_api.py` | `/api/v1/projects` |
| `neurova/api/endpoints/provider.py` | `/api/v1/providers` |
| `neurova/api/endpoints/quality.py` | `/api/v1/quality` |
| `neurova/api/endpoints/runtime.py` | `/api/v1/runtime` |
| `neurova/api/endpoints/sandbox.py` | `/api/v1/sandbox` |
| `neurova/api/endpoints/scheduler.py` | `/api/v1/scheduler` |
| `neurova/api/endpoints/semantic_search_api.py` | `/api/v1/semantic-search` |
| `neurova/api/endpoints/settings.py` | `/api/v1/settings` |
| `neurova/api/endpoints/shared_config.py` | `/api/v1/shared-config` |
| `neurova/api/endpoints/skill_pool_api.py` | `/api/v1/skill-pool` |
| `neurova/api/endpoints/skill_version_api.py` | `/api/v1/skill-versions` |
| `neurova/api/endpoints/skill.py` | `/api/v1/skills` |
| `neurova/api/endpoints/sleep.py` | `/api/v1/sleep` |
| `neurova/api/endpoints/stats.py` | `/api/v1/stats` |
| `neurova/api/endpoints/studio_api.py` | `/api/v1/studio` |
| `neurova/api/endpoints/swarm_queue_api.py` | `/api/v1/swarm-queue` |
| `neurova/api/endpoints/session_sync.py` | `/api/v1/sync` |
| `neurova/api/endpoints/synonym_api.py` | `/api/v1/synonyms` |
| `neurova/api/endpoints/tasks_api.py` | `/api/v1/tasks` |
| `neurova/api/endpoints/teams_api.py` | `/api/v1/teams` |
| `neurova/api/endpoints/tool_layers.py` | `/api/v1/tool-layers` |
| `neurova/api/endpoints/tool_park.py` | `/api/v1/tools` |
| `neurova/api/endpoints/tool_schema.py` | `/api/v1/tools` |
| `neurova/api/endpoints/trace.py` | `/api/v1/trace` |
| `neurova/api/endpoints/workspace_files.py` | `/api/v1/workspace` |
| `builtins.py` | `/v1/mcp` |
| `builtins.py` | `/v1/mcp/agent-tools` |
| `builtins.py` | `/v1/mcp/desktop-realtime` |

## 三、差集（断点以显式名单暴露，不用「大致一致」带过）

**barrel 未导出的模块**：`NeurUI/src/api/modules/agent-migration.ts`, `NeurUI/src/api/modules/agent-package.ts`, `NeurUI/src/api/modules/agents.ts`, `NeurUI/src/api/modules/analytics.ts`, `NeurUI/src/api/modules/asr.ts`, `NeurUI/src/api/modules/audit.ts`, `NeurUI/src/api/modules/benchmark.ts`, `NeurUI/src/api/modules/build.ts`, `NeurUI/src/api/modules/channel-configs.ts`, `NeurUI/src/api/modules/channel-sharing.ts`, `NeurUI/src/api/modules/collaboration.ts`, `NeurUI/src/api/modules/collaborationRoom.ts`, `NeurUI/src/api/modules/computer.ts`, `NeurUI/src/api/modules/console.ts`, `NeurUI/src/api/modules/context.ts`, `NeurUI/src/api/modules/cost.ts`, `NeurUI/src/api/modules/experience.ts`, `NeurUI/src/api/modules/files.ts`, `NeurUI/src/api/modules/firewall.ts`, `NeurUI/src/api/modules/generation.ts`, `NeurUI/src/api/modules/governance.ts`, `NeurUI/src/api/modules/groups.ts`, `NeurUI/src/api/modules/growth.ts`, `NeurUI/src/api/modules/health.ts`, `NeurUI/src/api/modules/home.ts`, `NeurUI/src/api/modules/knowledge-graph.ts`, `NeurUI/src/api/modules/knowledge.ts`, `NeurUI/src/api/modules/knowledgeEval.ts`, `NeurUI/src/api/modules/language.ts`, `NeurUI/src/api/modules/marketplace.ts`, `NeurUI/src/api/modules/media.ts`, `NeurUI/src/api/modules/memory-settings.ts`, `NeurUI/src/api/modules/memory.ts`, `NeurUI/src/api/modules/metacognition.ts`, `NeurUI/src/api/modules/mobile.ts`, `NeurUI/src/api/modules/models.ts`, `NeurUI/src/api/modules/monitor.ts`, `NeurUI/src/api/modules/negative-screen.ts`, `NeurUI/src/api/modules/neuacp.ts`, `NeurUI/src/api/modules/neurflow.ts`, `NeurUI/src/api/modules/notifications.ts`, `NeurUI/src/api/modules/ontology.ts`, `NeurUI/src/api/modules/plans.ts`, `NeurUI/src/api/modules/projects.ts`, `NeurUI/src/api/modules/providers.ts`, `NeurUI/src/api/modules/quality.ts`, `NeurUI/src/api/modules/rsiGovernance.ts`, `NeurUI/src/api/modules/scheduler.ts`, `NeurUI/src/api/modules/sessionSync.ts`, `NeurUI/src/api/modules/settings.ts`, `NeurUI/src/api/modules/skill-pool.ts`, `NeurUI/src/api/modules/sleep.ts`, `NeurUI/src/api/modules/studio.ts`, `NeurUI/src/api/modules/system-logs.ts`, `NeurUI/src/api/modules/teams.ts`, `NeurUI/src/api/modules/text-evolution.ts`, `NeurUI/src/api/modules/tool-layers.ts`, `NeurUI/src/api/modules/tools.ts`, `NeurUI/src/api/modules/trace.ts`

**前后端前缀契约断点**（前端按 `baseURL=/api/v1` 请求，后端无对应挂载点 → 404）：无

**零路由挂载点**（注册动作在、路由一条没有 —— 断点，待接线或删除）：无

**未接线 router**（挂载动作在、路由一条没有）：无

**未挂载路由模块**（全仓定义了路由、装配后却不在路由表里 —— 运行时不提供服务）：无

**后端已注册、前端无模块直连的挂载点**（内部/平台面，通常由控制台或 SDK 消费）：`/api/acp`, `/api/coordination`, `/api/neuron`, `/api/v1/agent-communication`, `/api/v1/agent-enhancement`, `/api/v1/artifacts`, `/api/v1/auth`, `/api/v1/auth/2fa`, `/api/v1/auth/oidc`, `/api/v1/backups`, `/api/v1/builder`, `/api/v1/chat`, `/api/v1/computers`, `/api/v1/diagnostics`, `/api/v1/image`, `/api/v1/knowledge-integration`, `/api/v1/knowledge/categories`, `/api/v1/logs`, `/api/v1/logs-api`, `/api/v1/mcp`, `/api/v1/memory-assets`, `/api/v1/memory-proxy`, `/api/v1/mobile/push`, `/api/v1/openplatform`, `/api/v1/phase3`, `/api/v1/plugins`, `/api/v1/runtime`, `/api/v1/shared-config`, `/api/v1/skill-versions`, `/api/v1/skills`, `/api/v1/swarm-queue`, `/api/v1/synonyms`, `/api/v1/workspace`, `/v1/mcp`, `/v1/mcp/agent-tools`, `/v1/mcp/desktop-realtime`


## 四、前端调用 ↔ 后端注册 差集

本轮前端调用**全部命中**后端注册表（差集为空）。

## 五、后端已注册 ↔ 前端消费方 差集

下列 **29** 个后端挂载前缀无任何前端模块直连，属「后端已就位、前端待补消费方」的显式清单：

| 后端挂载前缀 |
|------|
| `/acp` |
| `/agent-communication` |
| `/agent-enhancement` |
| `/artifacts` |
| `/backups` |
| `/builder` |
| `/chat` |
| `/computers` |
| `/coordination` |
| `/diagnostics` |
| `/frontend` |
| `/image` |
| `/knowledge-integration` |
| `/logs-api` |
| `/mcp` |
| `/memory-assets` |
| `/memory-proxy` |
| `/metrics` |
| `/openplatform` |
| `/phase3` |
| `/plugins` |
| `/runtime` |
| `/shared-config` |
| `/skill-versions` |
| `/skills` |
| `/status` |
| `/swarm-queue` |
| `/synonyms` |
| `/workspace` |

## 六、OpenAPI 端点清单（1223 条路径）

| 路径 | HTTP 方法 |
|------|------------|
| `/api/acp/agents` | GET |
| `/api/acp/agents/register` | POST |
| `/api/acp/request` | POST |
| `/api/acp/send` | POST |
| `/api/acp/supervisor/dispatch` | POST |
| `/api/acp/teams/orchestrate` | POST |
| `/api/coordination/ab-tests/assign` | POST |
| `/api/coordination/ab-tests/end/{experiment_name}` | POST |
| `/api/coordination/ab-tests/list` | GET |
| `/api/coordination/ab-tests/record-metric` | POST |
| `/api/coordination/ab-tests/reset` | POST |
| `/api/coordination/ab-tests/results/{experiment_name}` | GET |
| `/api/coordination/ab-tests/start` | POST |
| `/api/coordination/seen-boundary/check-freshness` | POST |
| `/api/coordination/seen-boundary/record` | POST |
| `/api/coordination/seen-boundary/reset` | POST |
| `/api/coordination/seen-boundary/stats` | GET |
| `/api/coordination/summary` | GET |
| `/api/coordination/triage/check` | POST |
| `/api/coordination/triage/clear-cache` | POST |
| `/api/coordination/triage/reset` | POST |
| `/api/coordination/triage/skip-samples` | GET |
| `/api/coordination/triage/skip-samples/{sample_id}/relabel` | POST |
| `/api/coordination/triage/stats` | GET |
| `/api/coordination/yield-checker/check` | POST |
| `/api/coordination/yield-checker/register-agent` | POST |
| `/api/coordination/yield-checker/reset` | POST |
| `/api/coordination/yield-checker/stats` | GET |
| `/api/coordination/yield-checker/unregister-agent` | POST |
| `/api/neuron/absence/detect` | POST |
| `/api/neuron/cascade` | POST |
| `/api/neuron/dependencies` | POST |
| `/api/neuron/dependencies/{entity_id}` | GET |
| `/api/neuron/entities` | GET, POST |
| `/api/neuron/extract` | POST |
| `/api/neuron/health` | GET |
| `/api/neuron/stats` | GET |
| `/api/neuron/would-affect` | POST |
| `/api/v1/agent-communication/api-keys` | GET, POST |
| `/api/v1/agent-communication/api-keys/{key_id}` | DELETE, PUT |
| `/api/v1/agent-communication/api-keys/{key_id}/revoke` | POST |
| `/api/v1/agent-communication/external-agents` | GET, POST |
| `/api/v1/agent-communication/external-agents/{agent_id}/status` | GET |
| `/api/v1/agent-communication/handshake` | POST |
| `/api/v1/agent-communication/messages` | GET |
| `/api/v1/agent-communication/messages/send` | POST |
| `/api/v1/agent-communication/routing/stats` | GET |
| `/api/v1/agent-enhancement/{agent_id}/capabilities` | GET |
| `/api/v1/agent-enhancement/{agent_id}/health` | GET |
| `/api/v1/agent-enhancement/{agent_id}/restart` | POST |
| `/api/v1/agent-enhancement/{agent_id}/status` | GET |
| `/api/v1/agents` | GET, POST |
| `/api/v1/agents/import-migration` | POST |
| `/api/v1/agents/import-package` | POST |
| `/api/v1/agents/layout/migration/scan` | POST |
| `/api/v1/agents/layout/migration/status` | GET |
| `/api/v1/agents/{agent_id}` | DELETE, GET, PUT |
| `/api/v1/agents/{agent_id}/checkpoints` | GET |
| `/api/v1/agents/{agent_id}/checkpoints/{ref}/restore` | POST |
| `/api/v1/agents/{agent_id}/decision` | POST |
| `/api/v1/agents/{agent_id}/export-migration` | GET |
| `/api/v1/agents/{agent_id}/export-package` | GET |
| `/api/v1/agents/{agent_id}/rebuild-loop` | POST |
| `/api/v1/agents/{agent_id}/shared` | POST |
| `/api/v1/agents/{agent_id}/stats` | GET |
| `/api/v1/agents/{agent_id}/switch` | POST |
| `/api/v1/analytics/behavior` | GET |
| `/api/v1/analytics/cost-readout` | GET |
| `/api/v1/analytics/errors` | GET |
| `/api/v1/analytics/performance` | GET |
| `/api/v1/analytics/usage` | GET |
| `/api/v1/artifacts/{artifact_id}` | GET |
| `/api/v1/artifacts/{artifact_id}/content` | GET |
| `/api/v1/audio/asr/local-whisper/consent` | POST |
| `/api/v1/audio/asr/local-whisper/status` | GET |
| `/api/v1/audio/engines` | GET |
| `/api/v1/audio/minutes` | POST |
| `/api/v1/audio/minutes/{job_id}` | GET |
| `/api/v1/audio/status` | GET |
| `/api/v1/audio/synthesize` | POST |
| `/api/v1/audio/synthesize-stream` | POST |
| `/api/v1/audio/transcribe` | POST |
| `/api/v1/audit` | GET |
| `/api/v1/audit/approvals` | GET |
| `/api/v1/audit/delete` | POST |
| `/api/v1/audit/export` | GET |
| `/api/v1/audit/integrity` | GET |
| `/api/v1/audit/search` | POST |
| `/api/v1/audit/stats` | GET |
| `/api/v1/auth/2fa/disable` | POST |
| `/api/v1/auth/2fa/enable` | POST |
| `/api/v1/auth/2fa/setup` | POST |
| `/api/v1/auth/2fa/verify` | POST |
| `/api/v1/auth/login` | POST |
| `/api/v1/auth/logout` | POST |
| `/api/v1/auth/me` | GET |
| `/api/v1/auth/oidc/authorize` | GET |
| `/api/v1/auth/oidc/callback` | GET |
| `/api/v1/auth/oidc/status` | GET |
| `/api/v1/auth/recover-password` | POST |
| `/api/v1/auth/refresh` | POST |
| `/api/v1/auth/register` | POST |
| `/api/v1/auth/register/invite` | POST |
| `/api/v1/auth/register/send-code` | POST |
| `/api/v1/auth/register/verify-code` | POST |
| `/api/v1/auth/setup-status` | GET |
| `/api/v1/auth/ws-ticket` | POST |
| `/api/v1/backups` | GET |
| `/api/v1/backups/create` | POST |
| `/api/v1/backups/restore` | POST |
| `/api/v1/benchmark/agents/{agent_id}` | GET |
| `/api/v1/benchmark/baseline-reports` | GET |
| `/api/v1/benchmark/baseline-reports/{report_id}` | GET |
| `/api/v1/benchmark/compare` | POST |
| `/api/v1/benchmark/health-rag` | GET |
| `/api/v1/benchmark/multi-agent/run` | POST |
| `/api/v1/benchmark/multi-agent/runs/{run_id}` | GET |
| `/api/v1/benchmark/rag-datasets` | GET, POST |
| `/api/v1/benchmark/rag-datasets/generate` | POST |
| `/api/v1/benchmark/rag-datasets/{dataset_id}` | DELETE, PUT |
| `/api/v1/benchmark/rag-evaluate` | POST |
| `/api/v1/benchmark/results` | GET |
| `/api/v1/benchmark/run` | POST |
| `/api/v1/benchmark/runs` | GET |
| `/api/v1/benchmark/runs/{run_id}` | GET |
| `/api/v1/benchmark/suites` | GET |
| `/api/v1/budgets` | POST |
| `/api/v1/budgets/alerts` | GET |
| `/api/v1/budgets/alerts/config/update` | POST |
| `/api/v1/budgets/health` | GET |
| `/api/v1/budgets/record` | POST |
| `/api/v1/budgets/status/all` | GET |
| `/api/v1/budgets/status/{agent_id}` | GET |
| `/api/v1/budgets/{scope}/{identifier}/status` | GET |
| `/api/v1/build/sessions` | POST |
| `/api/v1/build/sessions/{session_id}` | GET |
| `/api/v1/build/sessions/{session_id}/answers` | POST |
| `/api/v1/build/sessions/{session_id}/approve` | POST |
| `/api/v1/build/sessions/{session_id}/cancel` | POST |
| `/api/v1/build/sessions/{session_id}/interactions/{interaction_id}/answer` | POST |
| `/api/v1/builder/agents` | GET |
| `/api/v1/builder/build` | POST |
| `/api/v1/builder/templates` | GET |
| `/api/v1/builder/templates/{template_id}` | GET |
| `/api/v1/builder/validate` | POST |
| `/api/v1/channel-adapters` | GET |
| `/api/v1/channel-adapters/conflicts/check` | GET |
| `/api/v1/channel-adapters/health/all` | GET |
| `/api/v1/channel-adapters/ingress/bypass-stats` | GET |
| `/api/v1/channel-adapters/{channel_type}` | GET |
| `/api/v1/channel-adapters/{channel_type}/clear-queue` | POST |
| `/api/v1/channel-adapters/{channel_type}/connect` | POST |
| `/api/v1/channel-adapters/{channel_type}/disconnect` | POST |
| `/api/v1/channel-adapters/{channel_type}/restart` | POST |
| `/api/v1/channel-adapters/{channel_type}/send` | POST |
| `/api/v1/channel-adapters/{channel_type}/webhook` | DELETE, POST |
| `/api/v1/channel-adapters/{channel_type}/webhook/info` | GET |
| `/api/v1/channel-adapters/{channel_type}/webhook/set` | POST |
| `/api/v1/channel-configs` | GET, POST |
| `/api/v1/channel-configs/identity/bindings` | DELETE, GET |
| `/api/v1/channel-configs/identity/bindings/code` | POST |
| `/api/v1/channel-configs/identity/bindings/mine` | GET |
| `/api/v1/channel-configs/identity/observed` | GET |
| `/api/v1/channel-configs/ingress/dead-letters` | GET |
| `/api/v1/channel-configs/ingress/dead-letters/requeue` | POST |
| `/api/v1/channel-configs/ingress/stats` | GET |
| `/api/v1/channel-configs/migrate-agent` | POST |
| `/api/v1/channel-configs/migration-sources` | GET |
| `/api/v1/channel-configs/outbound/failures` | GET |
| `/api/v1/channel-configs/schemas` | GET |
| `/api/v1/channel-configs/{channel_type}` | DELETE, GET |
| `/api/v1/channel-configs/{channel_type}/qrcode` | GET |
| `/api/v1/channel-configs/{channel_type}/qrcode/status` | GET |
| `/api/v1/channel-configs/{channel_type}/test` | POST |
| `/api/v1/channel-sharing` | GET |
| `/api/v1/channel-sharing/available-channels` | GET |
| `/api/v1/channel-sharing/channels` | POST |
| `/api/v1/channel-sharing/disable` | POST |
| `/api/v1/channel-sharing/enable` | POST |
| `/api/v1/channel-sharing/status` | GET |
| `/api/v1/channel-sharing/test` | POST |
| `/api/v1/chat` | POST |
| `/api/v1/chat/attachment` | POST |
| `/api/v1/chat/history` | DELETE, GET |
| `/api/v1/chat/stream` | POST |
| `/api/v1/chat/tts-audio/{agent_id}/{filename}` | GET |
| `/api/v1/collaboration/canvas` | GET, POST |
| `/api/v1/collaboration/canvas/from-nl` | POST |
| `/api/v1/collaboration/canvas/{canvas_id}` | DELETE, GET, PUT |
| `/api/v1/collaboration/canvas/{canvas_id}/ops` | POST |
| `/api/v1/collaboration/canvas/{canvas_id}/run` | POST |
| `/api/v1/collaboration/canvas/{canvas_id}/runs/{run_id}` | GET |
| `/api/v1/collaboration/comfyui/import-canvas` | POST |
| `/api/v1/collaboration/history` | GET |
| `/api/v1/collaboration/rooms/{room_id}` | GET, PUT |
| `/api/v1/collaboration/rooms/{room_id}/approvals/{request_id}/decide` | POST |
| `/api/v1/collaboration/rooms/{room_id}/candidates/{candidate_id}/{action}` | POST |
| `/api/v1/collaboration/rooms/{room_id}/collaboration` | POST |
| `/api/v1/collaboration/rooms/{room_id}/escalations/{subagent_id}/resolve` | POST |
| `/api/v1/collaboration/rooms/{room_id}/messages` | GET, POST |
| `/api/v1/collaboration/rooms/{room_id}/swarm/pending` | GET |
| `/api/v1/collaboration/sessions` | GET |
| `/api/v1/collaboration/start` | POST |
| `/api/v1/collaboration/stats` | GET |
| `/api/v1/collaboration/templates` | GET, POST |
| `/api/v1/collaboration/templates/{template_id}` | DELETE, GET, PUT |
| `/api/v1/computer/browser/capabilities` | POST |
| `/api/v1/computer/browser/click` | POST |
| `/api/v1/computer/browser/click-role` | POST |
| `/api/v1/computer/browser/execute` | POST |
| `/api/v1/computer/browser/execute-js` | POST |
| `/api/v1/computer/browser/extract` | POST |
| `/api/v1/computer/browser/extract-links` | POST |
| `/api/v1/computer/browser/extract-text` | POST |
| `/api/v1/computer/browser/fill-role` | POST |
| `/api/v1/computer/browser/navigate` | POST |
| `/api/v1/computer/browser/scrape` | POST |
| `/api/v1/computer/browser/screenshot` | POST |
| `/api/v1/computer/browser/snapshot` | POST |
| `/api/v1/computer/browser/type` | POST |
| `/api/v1/computer/click` | POST |
| `/api/v1/computer/command` | POST |
| `/api/v1/computer/desktop/control-mode` | GET, POST |
| `/api/v1/computer/desktop/emergency-resume` | POST |
| `/api/v1/computer/desktop/emergency-stop` | POST |
| `/api/v1/computer/desktop/foreground-grant` | POST |
| `/api/v1/computer/desktop/foreground-revoke` | POST |
| `/api/v1/computer/desktop/pause` | POST |
| `/api/v1/computer/desktop/realtime/review` | POST |
| `/api/v1/computer/desktop/realtime/start` | POST |
| `/api/v1/computer/desktop/realtime/status` | GET |
| `/api/v1/computer/desktop/realtime/stop` | POST |
| `/api/v1/computer/desktop/realtime/text` | POST |
| `/api/v1/computer/desktop/release` | POST |
| `/api/v1/computer/desktop/resume` | POST |
| `/api/v1/computer/desktop/takeover` | POST |
| `/api/v1/computer/doctor` | GET |
| `/api/v1/computer/file/read` | POST |
| `/api/v1/computer/file/write` | POST |
| `/api/v1/computer/screenshot` | POST |
| `/api/v1/computer/scroll` | POST |
| `/api/v1/computer/shell` | POST |
| `/api/v1/computer/smart-click` | POST |
| `/api/v1/computer/smart-type` | POST |
| `/api/v1/computer/status` | GET |
| `/api/v1/computer/type` | POST |
| `/api/v1/computers` | GET, POST |
| `/api/v1/computers/admin/all` | GET |
| `/api/v1/computers/cleanup-offline` | POST |
| `/api/v1/computers/cloud` | GET |
| `/api/v1/computers/{computer_id}` | DELETE, GET |
| `/api/v1/computers/{computer_id}/agents` | GET |
| `/api/v1/computers/{computer_id}/heartbeat` | POST |
| `/api/v1/computers/{computer_id}/pair` | POST |
| `/api/v1/computers/{computer_id}/pair-token` | POST |
| `/api/v1/computers/{computer_id}/revoke` | POST |
| `/api/v1/console/chat` | POST |
| `/api/v1/console/chat/checkpoint` | POST |
| `/api/v1/console/chat/feedback` | POST |
| `/api/v1/console/chat/feedback/stats` | GET |
| `/api/v1/console/chat/history` | GET |
| `/api/v1/console/chat/new` | POST |
| `/api/v1/console/chat/resume` | POST |
| `/api/v1/console/chat/review` | POST |
| `/api/v1/console/chat/rounds` | DELETE |
| `/api/v1/console/chat/runs` | GET |
| `/api/v1/console/chat/runs/{parent_session_id}/candidates` | GET |
| `/api/v1/console/chat/runs/{parent_session_id}/graph` | GET |
| `/api/v1/console/chat/sessions` | GET |
| `/api/v1/console/chat/sessions/archived` | GET |
| `/api/v1/console/chat/sessions/reorder` | POST |
| `/api/v1/console/chat/sessions/{session_id}` | DELETE, PUT |
| `/api/v1/console/chat/sessions/{session_id}/archive` | POST |
| `/api/v1/console/chat/sessions/{session_id}/auto-title` | POST |
| `/api/v1/console/chat/sessions/{session_id}/fork` | POST |
| `/api/v1/console/chat/sessions/{session_id}/pin` | POST |
| `/api/v1/console/chat/sessions/{session_id}/timeline` | GET |
| `/api/v1/console/chat/sessions/{session_id}/unarchive` | POST |
| `/api/v1/console/chat/steer` | POST |
| `/api/v1/console/chat/stop` | POST |
| `/api/v1/console/chat/subagents/{subagent_id}/events` | GET |
| `/api/v1/console/chat/swarm/lineage-audit` | GET |
| `/api/v1/console/chat/swarm/lineage-audit/delete` | POST |
| `/api/v1/console/chat/tools/{task_id}/result` | GET |
| `/api/v1/console/debug/command` | POST |
| `/api/v1/console/debug/logs` | GET |
| `/api/v1/console/debug/status` | GET |
| `/api/v1/console/push/message` | POST |
| `/api/v1/console/push/messages` | GET |
| `/api/v1/console/tasks` | GET |
| `/api/v1/console/upload` | POST |
| `/api/v1/console/uploads` | GET |
| `/api/v1/console/uploads/{filename}` | DELETE, GET |
| `/api/v1/context/budget` | GET |
| `/api/v1/context/build` | POST |
| `/api/v1/context/build/v2` | POST |
| `/api/v1/context/composition` | GET |
| `/api/v1/context/diagnose/structure` | GET |
| `/api/v1/context/inject/hot` | GET |
| `/api/v1/context/inject/memories` | GET |
| `/api/v1/context/inject/reflection` | GET |
| `/api/v1/context/stats` | GET |
| `/api/v1/context/workspace` | GET |
| `/api/v1/context/workspace/conflicts` | GET |
| `/api/v1/context/{context_id}/compress` | POST |
| `/api/v1/context/{context_id}/preview` | GET |
| `/api/v1/cost-rollup/agent/{agent_id}/cost` | GET |
| `/api/v1/cost-rollup/dashboard/metrics` | GET |
| `/api/v1/cost-rollup/history/daily` | GET |
| `/api/v1/cost-rollup/history/hourly` | GET |
| `/api/v1/cost-rollup/queries/{query_name}` | GET |
| `/api/v1/cost-rollup/rollup/now` | POST |
| `/api/v1/cost-rollup/rollup/range` | POST |
| `/api/v1/cost-rollup/rollup/status` | GET |
| `/api/v1/diagnostics/crystallized` | GET |
| `/api/v1/enhanced-memory-search/activation/{memory_id}` | GET |
| `/api/v1/enhanced-memory-search/analyze` | POST |
| `/api/v1/enhanced-memory-search/channel-weights` | GET |
| `/api/v1/enhanced-memory-search/decay` | POST |
| `/api/v1/enhanced-memory-search/nerf-settings` | GET, PUT |
| `/api/v1/enhanced-memory-search/nerf-settings/reset` | POST |
| `/api/v1/enhanced-memory-search/search` | POST |
| `/api/v1/enhanced-memory-search/settings` | GET, PUT |
| `/api/v1/enhanced-memory-search/stats` | GET |
| `/api/v1/enhanced-users` | GET, POST |
| `/api/v1/enhanced-users/backup` | GET |
| `/api/v1/enhanced-users/{user_id}` | DELETE, PUT |
| `/api/v1/enhanced-users/{user_id}/password` | PUT |
| `/api/v1/evolution/settings` | GET, PUT |
| `/api/v1/evolution/skills/{agent_id}/ab` | POST |
| `/api/v1/evolution/skills/{agent_id}/artifacts` | GET |
| `/api/v1/evolution/skills/{agent_id}/artifacts/{artifact_id}` | GET |
| `/api/v1/evolution/skills/{agent_id}/artifacts/{artifact_id}/rollback` | POST |
| `/api/v1/evolution/skills/{agent_id}/domain-harnesses/{peer_id}/adopt` | POST |
| `/api/v1/evolution/skills/{agent_id}/evidence/{skill_id}` | GET |
| `/api/v1/evolution/skills/{agent_id}/evolve` | POST |
| `/api/v1/evolution/skills/{agent_id}/evolve-recursive` | POST |
| `/api/v1/evolution/skills/{agent_id}/proposals` | GET |
| `/api/v1/evolution/skills/{agent_id}/proposals/{proposal_id}` | GET |
| `/api/v1/evolution/skills/{agent_id}/proposals/{proposal_id}/adopt-variant` | POST |
| `/api/v1/evolution/skills/{agent_id}/proposals/{proposal_id}/approve` | POST |
| `/api/v1/evolution/skills/{agent_id}/proposals/{proposal_id}/pareto` | GET |
| `/api/v1/evolution/skills/{agent_id}/proposals/{proposal_id}/reject` | POST |
| `/api/v1/evolution/skills/{agent_id}/sweep` | POST |
| `/api/v1/evolution/skills/{agent_id}/usage` | GET |
| `/api/v1/evolution/skills/{agent_id}/{skill_id}/pin` | POST |
| `/api/v1/experience/ranking` | GET |
| `/api/v1/experience/records` | POST |
| `/api/v1/experience/similar` | POST |
| `/api/v1/experience/stats` | GET |
| `/api/v1/experience/{record_id}` | DELETE, GET |
| `/api/v1/experience/{record_id}/disposition` | PUT |
| `/api/v1/external-agents/catalog` | GET |
| `/api/v1/external-agents/registry/refresh` | POST |
| `/api/v1/external-agents/runs/{subagent_id}/frames` | GET |
| `/api/v1/external-agents/status` | GET |
| `/api/v1/external-agents/test` | POST |
| `/api/v1/files` | GET |
| `/api/v1/files/storage/info` | GET |
| `/api/v1/files/upload` | POST |
| `/api/v1/files/{file_id}` | DELETE, GET, PUT |
| `/api/v1/files/{file_id}/approve` | POST |
| `/api/v1/files/{file_id}/content` | GET |
| `/api/v1/files/{file_id}/download` | GET |
| `/api/v1/files/{file_id}/preview` | GET |
| `/api/v1/files/{file_id}/reject` | POST |
| `/api/v1/files/{file_id}/versions` | GET |
| `/api/v1/firewall/blocked` | GET |
| `/api/v1/firewall/rules` | GET, POST |
| `/api/v1/firewall/rules/{rule_id}` | DELETE, PUT |
| `/api/v1/firewall/stats` | GET |
| `/api/v1/frontend/errors` | POST |
| `/api/v1/generation/audio` | POST |
| `/api/v1/generation/files/{name}` | GET |
| `/api/v1/generation/files/{name}/ticket` | GET |
| `/api/v1/generation/image` | POST |
| `/api/v1/generation/music` | POST |
| `/api/v1/generation/music/status/{task_id}` | GET |
| `/api/v1/generation/resolve` | GET |
| `/api/v1/generation/tasks` | GET |
| `/api/v1/generation/text` | POST |
| `/api/v1/generation/usage` | GET |
| `/api/v1/generation/video` | POST |
| `/api/v1/generation/video/status/{task_id}` | GET |
| `/api/v1/generation/voices` | GET |
| `/api/v1/governance/agent-exec-profiles` | GET |
| `/api/v1/governance/agent-exec-profiles/{agent_id}` | PUT |
| `/api/v1/governance/agent-limits` | GET, PUT |
| `/api/v1/governance/approvals/pending` | GET |
| `/api/v1/governance/approvals/{request_id}` | GET |
| `/api/v1/governance/approvals/{request_id}/approve` | POST |
| `/api/v1/governance/approvals/{request_id}/reject` | POST |
| `/api/v1/governance/authority-log` | GET |
| `/api/v1/governance/desktop-audit` | GET |
| `/api/v1/governance/eval-coreset` | GET, PUT |
| `/api/v1/governance/eval-experiments` | GET, PUT |
| `/api/v1/governance/llm-retry` | GET, PUT |
| `/api/v1/governance/profile-grants` | DELETE, GET, POST |
| `/api/v1/governance/retrieval-recipe` | GET, PUT |
| `/api/v1/governance/rsi/candidates/weighted` | GET |
| `/api/v1/governance/rsi/generations` | GET |
| `/api/v1/governance/rsi/generations/current` | GET |
| `/api/v1/governance/rsi/generations/{generation_no}` | GET |
| `/api/v1/governance/rsi/generations/{generation_no}/lineage` | GET |
| `/api/v1/governance/rsi/improver-upgrade/approve` | POST |
| `/api/v1/governance/rsi/l3-tuning/apply` | POST |
| `/api/v1/governance/rsi/optimizations/apply` | POST |
| `/api/v1/governance/rsi/policy/adjustment` | GET |
| `/api/v1/governance/rsi/policy/adjustment/approve` | POST |
| `/api/v1/governance/rsi/proposals` | GET |
| `/api/v1/governance/rsi/proposals/pending` | GET |
| `/api/v1/governance/rsi/proposals/{proposal_id}/approve` | POST |
| `/api/v1/governance/rsi/proposals/{proposal_id}/reject` | POST |
| `/api/v1/governance/rsi/status` | GET |
| `/api/v1/governance/settings` | GET, PUT |
| `/api/v1/governance/skills/{skill_id}/archives` | GET |
| `/api/v1/governance/skills/{skill_id}/rollback` | POST |
| `/api/v1/governance/task-profile` | GET, PUT |
| `/api/v1/governance/tool-offload` | GET, PUT |
| `/api/v1/governance/whitelist` | GET, POST |
| `/api/v1/governance/whitelist/{entry_id}` | DELETE |
| `/api/v1/groups` | GET, POST |
| `/api/v1/groups/{group_id}` | DELETE, GET, PUT |
| `/api/v1/groups/{group_id}/members` | GET, POST |
| `/api/v1/groups/{group_id}/members/{username}` | DELETE |
| `/api/v1/growth` | GET |
| `/api/v1/growth/capabilities` | GET |
| `/api/v1/growth/constitution` | GET, PUT |
| `/api/v1/growth/constitution/rules` | GET, POST |
| `/api/v1/growth/constitution/rules/{rule_id}` | DELETE, PUT |
| `/api/v1/growth/motivation` | GET, PUT |
| `/api/v1/growth/personality` | GET, PUT |
| `/api/v1/growth/personality/evolve` | POST |
| `/api/v1/growth/personality/traits` | GET |
| `/api/v1/growth/proactive` | GET, POST |
| `/api/v1/growth/questions` | GET, POST |
| `/api/v1/growth/questions/next` | GET |
| `/api/v1/growth/questions/{question_id}/answer` | PUT |
| `/api/v1/growth/reflection` | GET, POST |
| `/api/v1/growth/reflection/stats` | GET |
| `/api/v1/health` | GET |
| `/api/v1/health/checks` | GET |
| `/api/v1/health/checks/{name}` | GET |
| `/api/v1/health/checks/{name}/run` | POST |
| `/api/v1/health/recover` | POST |
| `/api/v1/health/report` | GET |
| `/api/v1/home/data` | GET |
| `/api/v1/home/trends` | GET |
| `/api/v1/image/build` | POST |
| `/api/v1/image/builds` | GET |
| `/api/v1/image/builds/{build_id}` | GET |
| `/api/v1/image/templates` | GET |
| `/api/v1/image/templates/{name}` | GET |
| `/api/v1/knowledge` | GET, POST |
| `/api/v1/knowledge-graph/{agent_id}/knowledge-graph` | GET |
| `/api/v1/knowledge-graph/{agent_id}/knowledge-graph/authority-drift` | GET |
| `/api/v1/knowledge-graph/{agent_id}/knowledge-graph/backfill` | POST |
| `/api/v1/knowledge-graph/{agent_id}/knowledge-graph/nodes/{node_id}` | GET |
| `/api/v1/knowledge-graph/{agent_id}/knowledge-graph/projection/rebuild` | POST |
| `/api/v1/knowledge-graph/{agent_id}/knowledge-graph/resolution/reviews` | GET |
| `/api/v1/knowledge-graph/{agent_id}/knowledge-graph/resolution/reviews/{review_id}/resolve` | POST |
| `/api/v1/knowledge-graph/{agent_id}/knowledge-graph/resolution/run` | POST |
| `/api/v1/knowledge-graph/{agent_id}/knowledge-graph/search` | GET |
| `/api/v1/knowledge-graph/{agent_id}/spatial-nodes` | GET |
| `/api/v1/knowledge-graph/{agent_id}/studio` | GET |
| `/api/v1/knowledge-graph/{agent_id}/subgraph` | GET |
| `/api/v1/knowledge-integration/evolution/progress` | GET |
| `/api/v1/knowledge-integration/gaps` | GET |
| `/api/v1/knowledge-integration/gaps/analyze` | POST |
| `/api/v1/knowledge-integration/learn` | POST |
| `/api/v1/knowledge-integration/learning-records` | GET |
| `/api/v1/knowledge-integration/rag/batch` | POST |
| `/api/v1/knowledge-integration/rag/retrieve` | POST |
| `/api/v1/knowledge-integration/sync/knowledge-to-memory` | POST |
| `/api/v1/knowledge-integration/sync/links` | GET |
| `/api/v1/knowledge-integration/sync/memory-to-kb` | POST |
| `/api/v1/knowledge/access/analyze` | POST |
| `/api/v1/knowledge/access/query` | POST |
| `/api/v1/knowledge/access/use/{fact_id}` | POST |
| `/api/v1/knowledge/access/validate` | POST |
| `/api/v1/knowledge/alias-candidates` | GET |
| `/api/v1/knowledge/alias-candidates/{candidate_id}/approve` | POST |
| `/api/v1/knowledge/alias-candidates/{candidate_id}/reject` | POST |
| `/api/v1/knowledge/annotations` | GET, POST |
| `/api/v1/knowledge/annotations/export` | GET |
| `/api/v1/knowledge/annotations/{annotation_id}` | DELETE, PUT |
| `/api/v1/knowledge/audit/conflict-eval` | POST |
| `/api/v1/knowledge/audit/conflict-metrics` | GET, POST |
| `/api/v1/knowledge/audit/entry-feedback` | GET |
| `/api/v1/knowledge/audit/evaluation/compare` | POST |
| `/api/v1/knowledge/audit/expiry` | POST |
| `/api/v1/knowledge/audit/index-health` | GET |
| `/api/v1/knowledge/audit/ingest` | GET |
| `/api/v1/knowledge/audit/ingest/resume` | POST |
| `/api/v1/knowledge/audit/lifecycle` | GET |
| `/api/v1/knowledge/audit/redundancy` | GET |
| `/api/v1/knowledge/audit/reindex` | POST |
| `/api/v1/knowledge/audit/retrieval-metrics` | GET |
| `/api/v1/knowledge/categories` | GET, POST |
| `/api/v1/knowledge/categories/{category_id}` | DELETE, PUT |
| `/api/v1/knowledge/collections` | GET, POST |
| `/api/v1/knowledge/collections/{mapping_id}` | DELETE |
| `/api/v1/knowledge/configs` | GET, POST |
| `/api/v1/knowledge/configs/{config_id}` | DELETE, GET, PUT |
| `/api/v1/knowledge/configs/{config_id}/sync` | POST |
| `/api/v1/knowledge/conflicts` | GET |
| `/api/v1/knowledge/conflicts/{conflict_id}` | GET |
| `/api/v1/knowledge/conflicts/{conflict_id}/llm-advice` | POST |
| `/api/v1/knowledge/conflicts/{conflict_id}/resolve` | POST |
| `/api/v1/knowledge/copy-requests` | GET |
| `/api/v1/knowledge/copy-requests/{request_id}/decide` | POST |
| `/api/v1/knowledge/deleted` | GET |
| `/api/v1/knowledge/documents/{document_id}` | GET |
| `/api/v1/knowledge/enterprise/catalog/tables` | GET |
| `/api/v1/knowledge/enterprise/catalog/tables/{table_id}` | GET |
| `/api/v1/knowledge/enterprise/sources` | GET, POST |
| `/api/v1/knowledge/enterprise/sources/{source_id}` | DELETE, GET |
| `/api/v1/knowledge/enterprise/sources/{source_id}/catalog/refresh` | POST |
| `/api/v1/knowledge/enterprise/sources/{source_id}/health` | GET |
| `/api/v1/knowledge/enterprise/sources/{source_id}/ingest` | POST |
| `/api/v1/knowledge/enterprise/sources/{source_id}/initial-load` | POST |
| `/api/v1/knowledge/enterprise/sources/{source_id}/media` | POST |
| `/api/v1/knowledge/enterprise/sources/{source_id}/nl2sql` | POST |
| `/api/v1/knowledge/enterprise/sources/{source_id}/nl2sql/history` | GET |
| `/api/v1/knowledge/enterprise/sources/{source_id}/nl2sql/suggest-patterns` | POST |
| `/api/v1/knowledge/enterprise/sources/{source_id}/share-tenants` | GET, PUT |
| `/api/v1/knowledge/enterprise/sources/{source_id}/sync-history` | GET |
| `/api/v1/knowledge/enterprise/sources/{source_id}/sync-interval` | GET, PUT |
| `/api/v1/knowledge/evaluation/baseline` | GET |
| `/api/v1/knowledge/facts/baselines` | GET, POST |
| `/api/v1/knowledge/facts/{fact_id}/adoption` | POST |
| `/api/v1/knowledge/facts/{fact_id}/history` | GET |
| `/api/v1/knowledge/facts/{fact_id}/lineage` | GET |
| `/api/v1/knowledge/facts/{fact_id}/rollback` | POST |
| `/api/v1/knowledge/facts/{fact_id}/turtle` | GET |
| `/api/v1/knowledge/feedback` | POST |
| `/api/v1/knowledge/foundation/expiry` | POST |
| `/api/v1/knowledge/foundation/integrity` | GET |
| `/api/v1/knowledge/foundation/usage` | GET |
| `/api/v1/knowledge/geo` | GET |
| `/api/v1/knowledge/graph/instances` | POST |
| `/api/v1/knowledge/identity-reviews` | GET |
| `/api/v1/knowledge/identity-reviews/scan` | POST |
| `/api/v1/knowledge/identity-reviews/{review_id}/resolve` | POST |
| `/api/v1/knowledge/import` | POST |
| `/api/v1/knowledge/import-url` | POST |
| `/api/v1/knowledge/ingress-tasks` | GET |
| `/api/v1/knowledge/ingress-tasks/{task_id}` | GET |
| `/api/v1/knowledge/ingress-tasks/{task_id}/cancel` | POST |
| `/api/v1/knowledge/mcp/sources` | GET, POST |
| `/api/v1/knowledge/mcp/sources/tools` | POST |
| `/api/v1/knowledge/mcp/sources/{source_id}` | DELETE, PUT |
| `/api/v1/knowledge/mcp/sources/{source_id}/pull` | POST |
| `/api/v1/knowledge/observability/default-off` | GET |
| `/api/v1/knowledge/ontology/abduce` | POST |
| `/api/v1/knowledge/ontology/accountability` | GET |
| `/api/v1/knowledge/ontology/actions` | GET, POST |
| `/api/v1/knowledge/ontology/actions/{action_id}` | DELETE |
| `/api/v1/knowledge/ontology/answerability` | POST |
| `/api/v1/knowledge/ontology/artifacts` | GET |
| `/api/v1/knowledge/ontology/artifacts/{sha256}/content` | GET |
| `/api/v1/knowledge/ontology/artifacts/{sha256}/verify` | GET |
| `/api/v1/knowledge/ontology/audit` | GET |
| `/api/v1/knowledge/ontology/blocking-stats` | GET |
| `/api/v1/knowledge/ontology/check-gate` | POST |
| `/api/v1/knowledge/ontology/chunk-strategies` | GET, POST |
| `/api/v1/knowledge/ontology/chunk-strategies/{strategy_id}` | DELETE |
| `/api/v1/knowledge/ontology/communities` | GET |
| `/api/v1/knowledge/ontology/communities/detect` | POST |
| `/api/v1/knowledge/ontology/communities/refresh` | POST |
| `/api/v1/knowledge/ontology/community-search` | POST |
| `/api/v1/knowledge/ontology/conflict-advice` | GET |
| `/api/v1/knowledge/ontology/conflict-policy/{term_id}` | GET |
| `/api/v1/knowledge/ontology/contract` | GET |
| `/api/v1/knowledge/ontology/cq-extension/propose` | POST |
| `/api/v1/knowledge/ontology/cq-extension/retrieve` | POST |
| `/api/v1/knowledge/ontology/cq-matrix` | GET |
| `/api/v1/knowledge/ontology/cq-matrix/simulated` | GET |
| `/api/v1/knowledge/ontology/decisions` | GET, POST |
| `/api/v1/knowledge/ontology/decisions/precedents` | GET |
| `/api/v1/knowledge/ontology/decisions/{decision_id}/links` | POST |
| `/api/v1/knowledge/ontology/decisions/{decision_id}/trace` | GET |
| `/api/v1/knowledge/ontology/derivations/{fact_id}` | GET |
| `/api/v1/knowledge/ontology/domain-packs` | GET |
| `/api/v1/knowledge/ontology/domain-packs/{pack_id}/attribution` | GET |
| `/api/v1/knowledge/ontology/domain-packs/{pack_id}/import` | POST |
| `/api/v1/knowledge/ontology/domain-packs/{pack_id}/integrity` | GET |
| `/api/v1/knowledge/ontology/events` | GET |
| `/api/v1/knowledge/ontology/explain/{fact_id}` | GET |
| `/api/v1/knowledge/ontology/export.csv` | GET |
| `/api/v1/knowledge/ontology/export.cypher` | GET |
| `/api/v1/knowledge/ontology/export.gexf` | GET |
| `/api/v1/knowledge/ontology/export.graphml` | GET |
| `/api/v1/knowledge/ontology/export.jsonld` | GET |
| `/api/v1/knowledge/ontology/export.okf` | GET |
| `/api/v1/knowledge/ontology/export.ossie.yaml` | GET |
| `/api/v1/knowledge/ontology/export.owl` | GET |
| `/api/v1/knowledge/ontology/export.prov` | GET |
| `/api/v1/knowledge/ontology/export.shacl` | GET |
| `/api/v1/knowledge/ontology/export.ttl` | GET |
| `/api/v1/knowledge/ontology/facts/bulk` | POST |
| `/api/v1/knowledge/ontology/functions` | GET, POST |
| `/api/v1/knowledge/ontology/functions/{function_id}` | DELETE |
| `/api/v1/knowledge/ontology/functions/{function_id}/compute` | POST |
| `/api/v1/knowledge/ontology/gap-mining` | GET |
| `/api/v1/knowledge/ontology/graph/communities` | GET |
| `/api/v1/knowledge/ontology/graph/neighbors` | GET |
| `/api/v1/knowledge/ontology/graph/overview` | GET |
| `/api/v1/knowledge/ontology/graph/path` | GET |
| `/api/v1/knowledge/ontology/impact` | GET |
| `/api/v1/knowledge/ontology/import-artifact/latest` | GET |
| `/api/v1/knowledge/ontology/import-okf` | POST |
| `/api/v1/knowledge/ontology/import-ossie` | POST |
| `/api/v1/knowledge/ontology/import-rdf` | POST |
| `/api/v1/knowledge/ontology/imports/{sha256}/preview` | GET |
| `/api/v1/knowledge/ontology/inference-ledger` | GET |
| `/api/v1/knowledge/ontology/inference-ledger/replay` | POST |
| `/api/v1/knowledge/ontology/iri/{iri}` | GET |
| `/api/v1/knowledge/ontology/knowledge-pack/export` | GET |
| `/api/v1/knowledge/ontology/knowledge-pack/import` | POST |
| `/api/v1/knowledge/ontology/knowledge-pack/validate` | POST |
| `/api/v1/knowledge/ontology/knowledge-pack/verify` | GET |
| `/api/v1/knowledge/ontology/label-codebook/run` | POST |
| `/api/v1/knowledge/ontology/masked-reasoning` | POST |
| `/api/v1/knowledge/ontology/namespaces` | GET |
| `/api/v1/knowledge/ontology/operations` | GET |
| `/api/v1/knowledge/ontology/pipeline/diff` | GET |
| `/api/v1/knowledge/ontology/pipeline/rollback` | POST |
| `/api/v1/knowledge/ontology/pipeline/run` | POST |
| `/api/v1/knowledge/ontology/prototype-candidates` | GET |
| `/api/v1/knowledge/ontology/prototype-candidates/{candidate_id}/approve` | POST |
| `/api/v1/knowledge/ontology/prototype-candidates/{candidate_id}/reject` | POST |
| `/api/v1/knowledge/ontology/prototype-usage` | GET |
| `/api/v1/knowledge/ontology/prove` | POST |
| `/api/v1/knowledge/ontology/quality` | GET |
| `/api/v1/knowledge/ontology/quality/gate` | POST |
| `/api/v1/knowledge/ontology/query/relaxed` | POST |
| `/api/v1/knowledge/ontology/query/stats` | GET |
| `/api/v1/knowledge/ontology/readiness` | GET |
| `/api/v1/knowledge/ontology/recommend` | POST |
| `/api/v1/knowledge/ontology/relation-candidates` | GET |
| `/api/v1/knowledge/ontology/relation-candidates/{candidate_id}/approve` | POST |
| `/api/v1/knowledge/ontology/relation-candidates/{candidate_id}/reject` | POST |
| `/api/v1/knowledge/ontology/rules` | POST |
| `/api/v1/knowledge/ontology/rules/{rule_id}` | DELETE, PUT |
| `/api/v1/knowledge/ontology/schema` | GET |
| `/api/v1/knowledge/ontology/schema-families/detect` | POST |
| `/api/v1/knowledge/ontology/schema-suggestions` | GET |
| `/api/v1/knowledge/ontology/schema-suggestions/run` | POST |
| `/api/v1/knowledge/ontology/schema-suggestions/{suggestion_id}/approve` | POST |
| `/api/v1/knowledge/ontology/schema-suggestions/{suggestion_id}/reject` | POST |
| `/api/v1/knowledge/ontology/settings` | GET, PUT |
| `/api/v1/knowledge/ontology/shapes` | GET, POST |
| `/api/v1/knowledge/ontology/shapes/{shape_id}` | DELETE, PUT |
| `/api/v1/knowledge/ontology/simulations` | GET, POST |
| `/api/v1/knowledge/ontology/sparql` | POST |
| `/api/v1/knowledge/ontology/state-machines` | GET, POST |
| `/api/v1/knowledge/ontology/state-machines/{term_id}` | DELETE |
| `/api/v1/knowledge/ontology/state-plans` | GET |
| `/api/v1/knowledge/ontology/state-plans/activate` | POST |
| `/api/v1/knowledge/ontology/state-plans/{fact_id}/adopt` | POST |
| `/api/v1/knowledge/ontology/state-plans/{fact_id}/promote` | POST |
| `/api/v1/knowledge/ontology/state-plans/{fact_id}/reject` | POST |
| `/api/v1/knowledge/ontology/temporal-relations` | GET |
| `/api/v1/knowledge/ontology/terms` | GET, POST |
| `/api/v1/knowledge/ontology/terms/{term_id}` | DELETE, PUT |
| `/api/v1/knowledge/ontology/terms/{term_id}/derived` | GET |
| `/api/v1/knowledge/ontology/validate` | POST |
| `/api/v1/knowledge/ontology/validate/shacl` | POST |
| `/api/v1/knowledge/ontology/vocabulary` | GET |
| `/api/v1/knowledge/ontology/webhook/config` | GET |
| `/api/v1/knowledge/ontology/webhook/dedup-stats` | GET |
| `/api/v1/knowledge/ontology/webhook/receive` | POST |
| `/api/v1/knowledge/ontology/webhook/rotate` | POST |
| `/api/v1/knowledge/ontology/webhook/simulate` | POST |
| `/api/v1/knowledge/outcome/prediction-report` | GET |
| `/api/v1/knowledge/outcome/review-candidates` | GET |
| `/api/v1/knowledge/outcome/source-calibration` | GET |
| `/api/v1/knowledge/outcome/source-trust` | GET |
| `/api/v1/knowledge/preview-chunking` | POST |
| `/api/v1/knowledge/public-submissions` | GET |
| `/api/v1/knowledge/search` | POST |
| `/api/v1/knowledge/subjects/{subject_key}/source-ids` | GET, POST |
| `/api/v1/knowledge/subjects/{subject_key}/source-ids/{source_scope}/{source_id}` | DELETE |
| `/api/v1/knowledge/{knowledge_id}` | DELETE, GET, PUT |
| `/api/v1/knowledge/{knowledge_id}/chunks` | GET |
| `/api/v1/knowledge/{knowledge_id}/chunks/{index}` | PUT |
| `/api/v1/knowledge/{knowledge_id}/chunks/{index}/revisions` | GET |
| `/api/v1/knowledge/{knowledge_id}/copies` | GET |
| `/api/v1/knowledge/{knowledge_id}/page` | GET |
| `/api/v1/knowledge/{knowledge_id}/publish-copy` | POST |
| `/api/v1/knowledge/{knowledge_id}/recall-copy` | POST |
| `/api/v1/knowledge/{knowledge_id}/restore` | POST |
| `/api/v1/knowledge/{knowledge_id}/review-public` | POST |
| `/api/v1/knowledge/{knowledge_id}/revisions` | GET |
| `/api/v1/knowledge/{knowledge_id}/revisions/{revision_index}/rollback` | POST |
| `/api/v1/knowledge/{knowledge_id}/share` | POST |
| `/api/v1/knowledge/{knowledge_id}/submit-public` | POST |
| `/api/v1/knowledge/{knowledge_id}/unshare` | POST |
| `/api/v1/knowledge/{knowledge_id}/versions` | GET |
| `/api/v1/language/overlay` | GET |
| `/api/v1/language/overlay/{namespace}` | PUT |
| `/api/v1/language/preferences/default` | GET, PUT |
| `/api/v1/language/preferences/mine` | GET, PUT |
| `/api/v1/logs` | DELETE, GET |
| `/api/v1/logs-api` | GET, POST |
| `/api/v1/logs-api/daily-summary` | GET |
| `/api/v1/logs-api/export` | GET |
| `/api/v1/logs-api/stats` | GET |
| `/api/v1/logs-api/weekly-report` | GET |
| `/api/v1/logs/levels` | GET |
| `/api/v1/logs/search` | POST |
| `/api/v1/marketplace/installed` | GET |
| `/api/v1/marketplace/skill-submissions` | GET |
| `/api/v1/marketplace/skill-submissions/{submission_id}/review` | POST |
| `/api/v1/marketplace/skills` | GET, POST |
| `/api/v1/marketplace/skills/submit` | POST |
| `/api/v1/marketplace/skills/{skill_id}` | DELETE, GET, PUT |
| `/api/v1/marketplace/skills/{skill_id}/install` | DELETE, POST |
| `/api/v1/marketplace/sync` | POST |
| `/api/v1/media/batch-delete` | POST |
| `/api/v1/media/cache/clear` | POST |
| `/api/v1/media/config` | GET, PUT |
| `/api/v1/media/download/{media_id}` | GET |
| `/api/v1/media/list` | GET |
| `/api/v1/media/memory/{memory_id}` | GET |
| `/api/v1/media/save` | POST |
| `/api/v1/media/stats/{agent_id}` | GET |
| `/api/v1/media/storage-path/{media_type}` | GET |
| `/api/v1/media/trash` | GET |
| `/api/v1/media/{media_id}` | DELETE, GET |
| `/api/v1/media/{media_id}/metadata` | GET |
| `/api/v1/media/{media_id}/restore` | POST |
| `/api/v1/memory` | GET, POST |
| `/api/v1/memory-assets` | GET, POST |
| `/api/v1/memory-assets/loadout/{agent_id}` | GET |
| `/api/v1/memory-assets/{asset_id}` | DELETE, GET, PATCH |
| `/api/v1/memory-assets/{asset_id}/acl` | DELETE, POST |
| `/api/v1/memory-assets/{asset_id}/bind` | POST |
| `/api/v1/memory-assets/{asset_id}/bind/{agent_id}` | DELETE |
| `/api/v1/memory-enhancement/batch` | POST |
| `/api/v1/memory-enhancement/categories` | GET |
| `/api/v1/memory-enhancement/export` | GET |
| `/api/v1/memory-enhancement/import` | POST |
| `/api/v1/memory-enhancement/{memory_id}/forget` | POST |
| `/api/v1/memory-enhancement/{memory_id}/strengthen` | POST |
| `/api/v1/memory-proxy/{agent_id}/v1/chat/completions` | POST |
| `/api/v1/memory-proxy/{agent_id}/v1/messages` | POST |
| `/api/v1/memory-settings/settings` | GET, PUT |
| `/api/v1/memory-settings/settings/discipline` | GET, PUT |
| `/api/v1/memory-settings/settings/export` | GET |
| `/api/v1/memory-settings/settings/import` | PUT |
| `/api/v1/memory-settings/settings/reset` | PUT |
| `/api/v1/memory-settings/settings/schema` | GET |
| `/api/v1/memory-settings/settings/tuning/auto` | POST |
| `/api/v1/memory-settings/settings/tuning/last` | GET |
| `/api/v1/memory-settings/settings/{section}` | GET |
| `/api/v1/memory-share-groups` | GET, POST |
| `/api/v1/memory-share-groups/agent/{agent_id}` | GET |
| `/api/v1/memory-share-groups/agent/{agent_id}/shared-agents` | GET |
| `/api/v1/memory-share-groups/check/{agent_id_1}/{agent_id_2}` | GET |
| `/api/v1/memory-share-groups/{group_id}` | DELETE, GET, PUT |
| `/api/v1/memory-share-groups/{group_id}/agents` | GET, POST |
| `/api/v1/memory-share-groups/{group_id}/agents/{agent_id}` | DELETE |
| `/api/v1/memory/admission/dry-run` | POST |
| `/api/v1/memory/classify` | POST |
| `/api/v1/memory/classify-and-remember` | POST |
| `/api/v1/memory/compress` | POST |
| `/api/v1/memory/consolidation-policy` | DELETE, GET, PUT |
| `/api/v1/memory/crystallized` | GET |
| `/api/v1/memory/decay` | POST |
| `/api/v1/memory/directives` | GET, PUT |
| `/api/v1/memory/eki/batch-update` | POST |
| `/api/v1/memory/eki/config` | PUT |
| `/api/v1/memory/eki/decay/{memory_id}` | GET |
| `/api/v1/memory/eki/enable` | PUT |
| `/api/v1/memory/eki/process` | POST |
| `/api/v1/memory/eki/statistics` | GET |
| `/api/v1/memory/eki/status` | GET |
| `/api/v1/memory/eki/strength/{memory_id}` | GET |
| `/api/v1/memory/emotion/analyze` | POST |
| `/api/v1/memory/emotion/distribution` | GET |
| `/api/v1/memory/emotion/summary` | GET |
| `/api/v1/memory/emotion/timeline` | GET |
| `/api/v1/memory/emotion/types` | GET |
| `/api/v1/memory/emotion/{emotion_type}` | GET |
| `/api/v1/memory/hot` | GET |
| `/api/v1/memory/llm-ledger` | GET |
| `/api/v1/memory/llm-ledger/entries` | GET |
| `/api/v1/memory/management/{memory_id}` | DELETE, GET, PUT |
| `/api/v1/memory/management/{memory_id}/lineage` | GET |
| `/api/v1/memory/markdown` | GET, POST |
| `/api/v1/memory/meta/evolve-skills` | POST |
| `/api/v1/memory/meta/health` | GET |
| `/api/v1/memory/meta/monitor` | POST |
| `/api/v1/memory/meta/optimize` | POST |
| `/api/v1/memory/meta/reflect` | POST |
| `/api/v1/memory/meta/reflection` | GET |
| `/api/v1/memory/meta/should-evolve` | GET |
| `/api/v1/memory/meta/should-monitor` | GET |
| `/api/v1/memory/meta/should-optimize` | GET |
| `/api/v1/memory/meta/should-reflect` | GET |
| `/api/v1/memory/meta/skills` | GET |
| `/api/v1/memory/meta/skills/match` | POST |
| `/api/v1/memory/meta/skills/stats` | GET |
| `/api/v1/memory/operations` | GET |
| `/api/v1/memory/pending` | GET |
| `/api/v1/memory/pending/decisions` | GET |
| `/api/v1/memory/pending/{pending_id}/confirm` | POST |
| `/api/v1/memory/pending/{pending_id}/reject` | POST |
| `/api/v1/memory/recall-traces` | GET |
| `/api/v1/memory/recall-traces/{trace_id}` | GET |
| `/api/v1/memory/reflect` | POST |
| `/api/v1/memory/refresh/dry-run` | POST |
| `/api/v1/memory/relations/{memory_id}/traverse` | GET |
| `/api/v1/memory/reload` | POST |
| `/api/v1/memory/self-model` | GET, PUT |
| `/api/v1/memory/sensitive-policy` | DELETE, GET, PUT |
| `/api/v1/memory/stats` | GET |
| `/api/v1/memory/tkg/facts` | POST |
| `/api/v1/memory/tkg/history/{entity}/{relation}` | GET |
| `/api/v1/memory/tkg/query` | POST |
| `/api/v1/memory/tkg/stats` | GET |
| `/api/v1/memory/users/{user_id}/profile` | GET, PUT |
| `/api/v1/memory/wm` | DELETE |
| `/api/v1/memory/wm/compress` | POST |
| `/api/v1/memory/wm/context` | GET |
| `/api/v1/memory/wm/plans` | POST |
| `/api/v1/memory/wm/plans/result` | POST |
| `/api/v1/memory/wm/plans/retrieve` | POST |
| `/api/v1/memory/wm/stats` | GET |
| `/api/v1/memory/wm/turns` | POST |
| `/api/v1/memory/{memory_id}` | DELETE, GET, PUT |
| `/api/v1/memory/{memory_id}/lineage` | GET |
| `/api/v1/memory/{memory_id}/rollback` | POST |
| `/api/v1/memory/{memory_id}/versions` | GET |
| `/api/v1/memory/{observation_id}/observation` | GET |
| `/api/v1/metacognition/{agent_id}/metacognition` | GET, POST |
| `/api/v1/metacognition/{agent_id}/metacognition/history` | GET |
| `/api/v1/metacognition/{agent_id}/metacognition/lessons` | GET |
| `/api/v1/metacognition/{agent_id}/metacognition/predictions` | GET |
| `/api/v1/metacognition/{agent_id}/metacognition/predictions/journal` | GET |
| `/api/v1/metacognition/{agent_id}/metacognition/predictions/selftrace` | GET |
| `/api/v1/metacognition/{agent_id}/metacognition/reflect` | POST |
| `/api/v1/metacognition/{agent_id}/metacognition/state` | GET |
| `/api/v1/metacognition/{agent_id}/metacognition/stats` | GET |
| `/api/v1/mobile/pairing/cancel` | POST |
| `/api/v1/mobile/pairing/confirm` | POST |
| `/api/v1/mobile/pairing/connection-config` | GET, PUT |
| `/api/v1/mobile/pairing/connection-config/preflight` | POST |
| `/api/v1/mobile/pairing/connection-config/remote-deploy` | POST |
| `/api/v1/mobile/pairing/connection-config/remote-deploy/{taskId}` | GET |
| `/api/v1/mobile/pairing/connection-config/remote-undeploy` | POST |
| `/api/v1/mobile/pairing/devices/{pairing_id}/capabilities` | GET |
| `/api/v1/mobile/pairing/devices/{pairing_id}/notification-events` | GET |
| `/api/v1/mobile/pairing/generate` | POST |
| `/api/v1/mobile/pairing/list` | GET |
| `/api/v1/mobile/pairing/qrcode/{code}` | GET |
| `/api/v1/mobile/pairing/refresh` | POST |
| `/api/v1/mobile/pairing/resolve` | POST |
| `/api/v1/mobile/pairing/status/{code}` | GET |
| `/api/v1/mobile/pairing/tunnel/status` | GET |
| `/api/v1/mobile/pairing/{pairing_id}` | DELETE |
| `/api/v1/mobile/push/push-credentials/status` | GET |
| `/api/v1/mobile/push/push-tokens` | PUT |
| `/api/v1/mobile/push/push-tokens/{device_id}` | DELETE |
| `/api/v1/models` | GET |
| `/api/v1/models/active` | GET |
| `/api/v1/models/by-capability` | GET |
| `/api/v1/models/check-connection` | POST |
| `/api/v1/models/detect-capabilities` | POST |
| `/api/v1/models/download` | POST |
| `/api/v1/models/download-progress` | GET |
| `/api/v1/models/download-source` | GET, POST |
| `/api/v1/models/pending-downloads` | GET |
| `/api/v1/models/probe-multimodal` | POST |
| `/api/v1/models/probe-output-limit` | POST |
| `/api/v1/models/switch` | POST |
| `/api/v1/models/{model_id}` | DELETE, PUT |
| `/api/v1/monitor/alerts` | GET |
| `/api/v1/monitor/alerts/{alert_id}/resolve` | POST |
| `/api/v1/monitor/connections` | GET |
| `/api/v1/monitor/resources` | GET |
| `/api/v1/monitor/status` | GET |
| `/api/v1/negative-screen` | DELETE, GET, PUT |
| `/api/v1/negative-screen/test` | POST |
| `/api/v1/neurflow/agents` | GET, POST |
| `/api/v1/neurflow/agents/{agent_id}/archive` | POST |
| `/api/v1/neurflow/agents/{agent_id}/restore` | POST |
| `/api/v1/neurflow/comfyui/execute` | POST |
| `/api/v1/neurflow/comfyui/status` | GET |
| `/api/v1/neurflow/executions` | GET |
| `/api/v1/neurflow/executions/{execution_id}` | GET |
| `/api/v1/neurflow/executions/{execution_id}/breakpoint` | POST |
| `/api/v1/neurflow/executions/{execution_id}/cancel` | POST |
| `/api/v1/neurflow/executions/{execution_id}/checkpoint` | GET |
| `/api/v1/neurflow/executions/{execution_id}/debug/resume` | POST |
| `/api/v1/neurflow/executions/{execution_id}/events` | GET |
| `/api/v1/neurflow/executions/{execution_id}/resume` | POST |
| `/api/v1/neurflow/executions/{execution_id}/retry` | POST |
| `/api/v1/neurflow/executions/{execution_id}/variables` | GET |
| `/api/v1/neurflow/nodes` | GET |
| `/api/v1/neurflow/nodes/custom` | GET, POST |
| `/api/v1/neurflow/nodes/custom/{node_type}` | DELETE, PUT |
| `/api/v1/neurflow/nodes/search/{query}` | GET |
| `/api/v1/neurflow/nodes/stats` | GET |
| `/api/v1/neurflow/nodes/sync` | POST |
| `/api/v1/neurflow/nodes/{node_id}/mock` | PUT |
| `/api/v1/neurflow/nodes/{node_type}` | GET |
| `/api/v1/neurflow/otel/status` | GET |
| `/api/v1/neurflow/stats` | GET |
| `/api/v1/neurflow/stores` | GET, POST |
| `/api/v1/neurflow/stores/oauth/authorize` | POST |
| `/api/v1/neurflow/stores/oauth/callback` | GET |
| `/api/v1/neurflow/stores/{store_id}` | DELETE, GET, PUT |
| `/api/v1/neurflow/stores/{store_id}/refresh` | POST |
| `/api/v1/neurflow/stores/{store_id}/test` | POST |
| `/api/v1/neurflow/templates` | GET, POST |
| `/api/v1/neurflow/templates/{template_id}/instantiate` | POST |
| `/api/v1/neurflow/trigger/deliveries/failed` | GET |
| `/api/v1/neurflow/trigger/deliveries/retry-due` | POST |
| `/api/v1/neurflow/trigger/deliveries/{delivery_id}/retry` | POST |
| `/api/v1/neurflow/triggers/webhook/{trigger_id}/receive` | POST |
| `/api/v1/neurflow/triggers/{trigger_id}` | DELETE |
| `/api/v1/neurflow/triggers/{trigger_id}/deliveries` | GET |
| `/api/v1/neurflow/triggers/{trigger_id}/fire` | POST |
| `/api/v1/neurflow/workflows` | GET, POST |
| `/api/v1/neurflow/workflows/search/{query}` | GET |
| `/api/v1/neurflow/workflows/{workflow_id}` | DELETE, GET, PUT |
| `/api/v1/neurflow/workflows/{workflow_id}/definition` | GET, PUT |
| `/api/v1/neurflow/workflows/{workflow_id}/duplicate` | POST |
| `/api/v1/neurflow/workflows/{workflow_id}/execute` | POST |
| `/api/v1/neurflow/workflows/{workflow_id}/publish` | POST |
| `/api/v1/neurflow/workflows/{workflow_id}/step-run` | POST |
| `/api/v1/neurflow/workflows/{workflow_id}/triggers` | GET, POST |
| `/api/v1/neurflow/workflows/{workflow_id}/validate` | POST |
| `/api/v1/neurflow/workflows/{workflow_id}/versions` | GET |
| `/api/v1/neurflow/workflows/{workflow_id}/versions/{version}/rollback` | POST |
| `/api/v1/neurflow/workflows/{workflow_id}/viewport` | PUT |
| `/api/v1/notifications` | GET |
| `/api/v1/notifications/mark-all-read` | POST |
| `/api/v1/notifications/push-statistics` | GET |
| `/api/v1/notifications/read-all` | PUT |
| `/api/v1/notifications/stream` | GET |
| `/api/v1/notifications/unread-count` | GET |
| `/api/v1/notifications/{notification_id}` | DELETE |
| `/api/v1/notifications/{notification_id}/read` | POST, PUT |
| `/api/v1/openplatform/` | GET, POST |
| `/api/v1/openplatform/scopes` | GET |
| `/api/v1/openplatform/{key_id}` | DELETE, GET, PUT |
| `/api/v1/openplatform/{key_id}/revoke` | POST |
| `/api/v1/openplatform/{key_id}/usage` | GET |
| `/api/v1/phase3/alerts/check/{agent_id}` | POST |
| `/api/v1/phase3/alerts/reset/{agent_id}` | POST |
| `/api/v1/phase3/alerts/threshold/set` | POST |
| `/api/v1/phase3/cleanup-old-events` | POST |
| `/api/v1/phase3/hooks/agent-created` | POST |
| `/api/v1/phase3/hooks/session-started` | POST |
| `/api/v1/phase3/hooks/task-completed` | POST |
| `/api/v1/phase3/outbox/events/{agent_id}` | GET |
| `/api/v1/phase3/outbox/process-pending` | POST |
| `/api/v1/phase3/outbox/publish` | POST |
| `/api/v1/phase3/outbox/stats` | GET |
| `/api/v1/phase3/reset` | POST |
| `/api/v1/plans/documents` | GET |
| `/api/v1/plans/documents/{name}` | GET |
| `/api/v1/plans/sessions` | POST |
| `/api/v1/plans/sessions/{session_id}` | GET |
| `/api/v1/plans/sessions/{session_id}/answers` | POST |
| `/api/v1/plans/sessions/{session_id}/decision` | POST |
| `/api/v1/plugins/` | GET |
| `/api/v1/plugins/discover` | POST |
| `/api/v1/plugins/market` | GET |
| `/api/v1/plugins/market/install` | POST |
| `/api/v1/plugins/market/submit` | POST |
| `/api/v1/plugins/market/{market_plugin_id}` | GET |
| `/api/v1/plugins/permissions/model` | GET |
| `/api/v1/plugins/remote-sources` | GET |
| `/api/v1/plugins/remote-sources/{host}` | DELETE, PUT |
| `/api/v1/plugins/status` | GET |
| `/api/v1/plugins/{plugin_id}` | GET |
| `/api/v1/plugins/{plugin_id}/disable` | POST |
| `/api/v1/plugins/{plugin_id}/enable` | POST |
| `/api/v1/plugins/{plugin_id}/install` | POST |
| `/api/v1/plugins/{plugin_id}/load` | POST |
| `/api/v1/plugins/{plugin_id}/modules` | GET |
| `/api/v1/plugins/{plugin_id}/permissions` | GET |
| `/api/v1/plugins/{plugin_id}/permissions/{permission}/grant` | POST |
| `/api/v1/plugins/{plugin_id}/permissions/{permission}/revoke` | POST |
| `/api/v1/plugins/{plugin_id}/routes/mount` | POST |
| `/api/v1/plugins/{plugin_id}/routes/unmount` | POST |
| `/api/v1/plugins/{plugin_id}/uninstall` | DELETE |
| `/api/v1/plugins/{plugin_id}/unload` | POST |
| `/api/v1/projects` | GET, POST |
| `/api/v1/projects/{project_id}` | DELETE, GET, PUT |
| `/api/v1/projects/{project_id}/collaboration` | GET |
| `/api/v1/projects/{project_id}/stats` | GET |
| `/api/v1/projects/{project_id}/tasks` | GET, POST |
| `/api/v1/projects/{project_id}/tasks/{task_id}/pause` | POST |
| `/api/v1/projects/{project_id}/tasks/{task_id}/resume` | POST |
| `/api/v1/projects/{project_id}/teams` | GET, POST |
| `/api/v1/projects/{project_id}/teams/{team_id}/agents` | GET |
| `/api/v1/projects/{project_id}/teams/{team_id}/members` | POST |
| `/api/v1/projects/{project_id}/workflows` | GET |
| `/api/v1/providers` | GET, POST |
| `/api/v1/providers/activate-model` | POST |
| `/api/v1/providers/active-model` | GET |
| `/api/v1/providers/scopes` | GET |
| `/api/v1/providers/{provider_id}` | DELETE, GET, PUT |
| `/api/v1/providers/{provider_id}/check-connection` | POST |
| `/api/v1/providers/{provider_id}/credentials` | GET, POST |
| `/api/v1/providers/{provider_id}/credentials/{credential_id}` | DELETE, PUT |
| `/api/v1/providers/{provider_id}/models/discover` | GET |
| `/api/v1/providers/{provider_id}/models/discover/merge` | POST |
| `/api/v1/providers/{provider_id}/models/filter` | POST |
| `/api/v1/providers/{provider_id}/models/series` | GET |
| `/api/v1/providers/{provider_id}/models/{model}/schema` | GET |
| `/api/v1/quality/metrics` | GET |
| `/api/v1/quality/outcomes` | POST |
| `/api/v1/quality/sessions/{session_id}/takeover` | GET |
| `/api/v1/quality/turn-outcomes` | POST |
| `/api/v1/runtime/evolution-queue/dlq` | GET |
| `/api/v1/runtime/evolution-queue/stats` | GET |
| `/api/v1/runtime/gc` | POST |
| `/api/v1/runtime/performance` | GET |
| `/api/v1/runtime/resources` | GET |
| `/api/v1/runtime/status` | GET |
| `/api/v1/sandbox` | GET |
| `/api/v1/sandbox/agent/{agent_id}` | GET |
| `/api/v1/sandbox/start` | POST |
| `/api/v1/sandbox/{sandbox_id}` | DELETE, GET |
| `/api/v1/sandbox/{sandbox_id}/commit` | POST |
| `/api/v1/sandbox/{sandbox_id}/execute` | POST |
| `/api/v1/sandbox/{sandbox_id}/step` | POST |
| `/api/v1/scheduler/status` | GET |
| `/api/v1/scheduler/tasks` | GET, POST |
| `/api/v1/scheduler/tasks/{task_id}` | DELETE, GET, PUT |
| `/api/v1/scheduler/tasks/{task_id}/pause` | POST |
| `/api/v1/scheduler/tasks/{task_id}/resume` | POST |
| `/api/v1/scheduler/tasks/{task_id}/run` | POST |
| `/api/v1/semantic-search/analyze` | POST |
| `/api/v1/semantic-search/bm25` | POST |
| `/api/v1/semantic-search/compare` | POST |
| `/api/v1/semantic-search/hybrid` | POST |
| `/api/v1/semantic-search/vector` | POST |
| `/api/v1/settings` | GET, PUT |
| `/api/v1/settings/clear-cache` | POST |
| `/api/v1/settings/cors` | GET, PUT |
| `/api/v1/settings/rdp-credentials` | DELETE, GET, POST |
| `/api/v1/settings/ssh-credentials` | GET, POST |
| `/api/v1/settings/ssh-credentials/host-key/confirm` | POST |
| `/api/v1/settings/ssh-credentials/{host}` | DELETE |
| `/api/v1/settings/{key}` | GET, PUT |
| `/api/v1/shared-config/` | GET, PUT |
| `/api/v1/shared-config/export` | GET |
| `/api/v1/shared-config/import` | POST |
| `/api/v1/shared-config/llm-providers` | GET, POST |
| `/api/v1/shared-config/llm-providers/{name}` | DELETE, GET, PUT |
| `/api/v1/shared-config/mcp-servers` | GET, POST |
| `/api/v1/shared-config/mcp-servers/{name}` | DELETE, GET, PUT |
| `/api/v1/skill-pool/agent/{agent_id}/consolidation/plans` | GET |
| `/api/v1/skill-pool/agent/{agent_id}/consolidation/{umbrella}/approve` | POST |
| `/api/v1/skill-pool/agent/{agent_id}/consolidation/{umbrella}/reject` | POST |
| `/api/v1/skill-pool/agent/{agent_id}/domain-harnesses` | GET |
| `/api/v1/skill-pool/agent/{agent_id}/pending-experiences` | GET |
| `/api/v1/skill-pool/agent/{agent_id}/pending-experiences/{record_id}/approve` | POST |
| `/api/v1/skill-pool/agent/{agent_id}/pending-experiences/{record_id}/reject` | POST |
| `/api/v1/skill-pool/agent/{agent_id}/pending-skills` | GET |
| `/api/v1/skill-pool/agent/{agent_id}/pending-skills/{template_id}/approve` | POST |
| `/api/v1/skill-pool/agent/{agent_id}/pending-skills/{template_id}/reject` | POST |
| `/api/v1/skill-pool/agent/{agent_id}/skills` | GET |
| `/api/v1/skill-pool/agent/{agent_id}/skills/{skill_id}/share-to-tenant` | POST |
| `/api/v1/skill-pool/install-from-url` | POST |
| `/api/v1/skill-pool/install-from-zip` | POST |
| `/api/v1/skill-pool/me/skills` | GET, POST |
| `/api/v1/skill-pool/me/skills/{skill_id}` | DELETE, PUT |
| `/api/v1/skill-pool/me/skills/{skill_id}/from-public` | POST |
| `/api/v1/skill-pool/private` | GET, POST |
| `/api/v1/skill-pool/private/{skill_id}` | DELETE, PUT |
| `/api/v1/skill-pool/private/{skill_id}/execute` | POST |
| `/api/v1/skill-pool/private/{skill_id}/push` | DELETE, POST |
| `/api/v1/skill-pool/private/{skill_id}/share` | POST |
| `/api/v1/skill-pool/public` | GET, POST |
| `/api/v1/skill-pool/public/{skill_id}` | DELETE, GET, PUT |
| `/api/v1/skill-pool/public/{skill_id}/install` | POST |
| `/api/v1/skill-pool/skill-submissions` | GET |
| `/api/v1/skill-pool/skill-submissions/{submission_id}/review` | POST |
| `/api/v1/skill-pool/skills/submit` | POST |
| `/api/v1/skill-pool/tenant/skills` | GET, POST |
| `/api/v1/skill-pool/tenant/skills/{skill_id}` | DELETE, PUT |
| `/api/v1/skill-pool/tenant/skills/{skill_id}/from-public` | POST |
| `/api/v1/skill-pool/tenant/skills/{skill_id}/submit-public` | POST |
| `/api/v1/skill-pool/transfers` | GET, POST |
| `/api/v1/skill-pool/transfers/{transfer_id}/accept` | POST |
| `/api/v1/skill-pool/transfers/{transfer_id}/reject` | POST |
| `/api/v1/skill-pool/{skill_id}/install` | POST |
| `/api/v1/skill-versions/auto-update` | POST |
| `/api/v1/skill-versions/check` | POST |
| `/api/v1/skill-versions/check-all` | POST |
| `/api/v1/skill-versions/notifications` | GET |
| `/api/v1/skill-versions/notifications/{notification_id}/read` | PUT |
| `/api/v1/skill-versions/startup-check` | GET |
| `/api/v1/skill-versions/sync-from-public` | POST |
| `/api/v1/skill-versions/update` | POST |
| `/api/v1/skills` | GET |
| `/api/v1/skills/learn` | POST |
| `/api/v1/skills/stats` | GET |
| `/api/v1/skills/tips` | GET |
| `/api/v1/skills/{skill_id}` | GET |
| `/api/v1/skills/{skill_id}/disable` | PUT |
| `/api/v1/skills/{skill_id}/enable` | PUT |
| `/api/v1/skills/{skill_id}/execute` | POST |
| `/api/v1/sleep/{agent_id}/conflicts` | GET |
| `/api/v1/sleep/{agent_id}/conflicts/{resolution_id}` | GET |
| `/api/v1/sleep/{agent_id}/conflicts/{resolution_id}/resolve` | POST |
| `/api/v1/sleep/{agent_id}/dreams` | GET |
| `/api/v1/sleep/{agent_id}/dreams/{dream_id}` | GET |
| `/api/v1/sleep/{agent_id}/inductions` | GET |
| `/api/v1/sleep/{agent_id}/insights` | GET |
| `/api/v1/sleep/{agent_id}/insights/{insight_id}` | GET |
| `/api/v1/sleep/{agent_id}/merge-reviews` | GET |
| `/api/v1/sleep/{agent_id}/merge-reviews/{review_id}/resolve` | POST |
| `/api/v1/sleep/{agent_id}/merges` | GET |
| `/api/v1/sleep/{agent_id}/merges/{merge_id}` | GET |
| `/api/v1/sleep/{agent_id}/settings` | GET, PUT |
| `/api/v1/sleep/{agent_id}/sleep` | POST |
| `/api/v1/sleep/{agent_id}/status` | GET |
| `/api/v1/sleep/{agent_id}/wake` | POST |
| `/api/v1/stats` | GET |
| `/api/v1/stats/agents` | GET |
| `/api/v1/stats/export` | GET |
| `/api/v1/stats/performance` | GET |
| `/api/v1/stats/provider-usage` | GET |
| `/api/v1/stats/system` | GET |
| `/api/v1/stats/token-usage` | GET |
| `/api/v1/stats/usage` | GET |
| `/api/v1/stats/usage-overview` | GET |
| `/api/v1/status` | GET |
| `/api/v1/studio/assets/{table}/{asset_id}` | PUT |
| `/api/v1/studio/episodes/{eid}` | GET, PUT |
| `/api/v1/studio/episodes/{eid}/extract` | POST |
| `/api/v1/studio/episodes/{eid}/generate-images` | POST |
| `/api/v1/studio/episodes/{eid}/generate-videos` | POST |
| `/api/v1/studio/episodes/{eid}/merge` | POST |
| `/api/v1/studio/episodes/{eid}/narration` | POST |
| `/api/v1/studio/episodes/{eid}/storyboards` | POST |
| `/api/v1/studio/episodes/{eid}/storyboards/manual` | POST |
| `/api/v1/studio/merges/{mid}` | GET |
| `/api/v1/studio/projects` | GET, POST |
| `/api/v1/studio/projects/{pid}` | DELETE, GET, PUT |
| `/api/v1/studio/projects/{pid}/assets/images` | POST |
| `/api/v1/studio/projects/{pid}/script` | POST |
| `/api/v1/studio/runs/{rid}/cancel` | POST |
| `/api/v1/studio/storyboards/{sid}` | PUT |
| `/api/v1/studio/storyboards/{sid}/retry` | POST |
| `/api/v1/swarm-queue` | GET |
| `/api/v1/swarm-queue/grants` | GET, POST |
| `/api/v1/swarm-queue/grants/{grant_id}` | DELETE |
| `/api/v1/swarm-queue/settle` | POST |
| `/api/v1/swarm-queue/{subagent_id}` | DELETE |
| `/api/v1/swarm-queue/{subagent_id}/priority` | PATCH |
| `/api/v1/swarm-queue/{subagent_id}/task` | POST |
| `/api/v1/sync/connections` | GET |
| `/api/v1/sync/sessions` | GET, POST |
| `/api/v1/sync/sessions/{session_id}` | DELETE, GET |
| `/api/v1/sync/sessions/{session_id}/history` | GET |
| `/api/v1/sync/sessions/{session_id}/messages` | POST |
| `/api/v1/sync/sessions/{session_id}/pause` | POST |
| `/api/v1/sync/sessions/{session_id}/resume` | POST |
| `/api/v1/sync/statistics` | GET |
| `/api/v1/synonyms` | GET, POST, PUT |
| `/api/v1/synonyms/config/llm` | GET, PUT |
| `/api/v1/synonyms/load` | POST |
| `/api/v1/synonyms/save` | POST |
| `/api/v1/synonyms/stats` | GET |
| `/api/v1/synonyms/test-search` | POST |
| `/api/v1/synonyms/{word}` | DELETE, GET |
| `/api/v1/synonyms/{word}/synonyms/{synonym}` | DELETE |
| `/api/v1/tasks/boards` | GET, POST |
| `/api/v1/tasks/boards/{board_id}` | GET |
| `/api/v1/tasks/boards/{board_id}/stats` | GET |
| `/api/v1/tasks/boards/{board_id}/tasks` | GET, POST |
| `/api/v1/tasks/tasks/{task_id}` | DELETE, PUT |
| `/api/v1/tasks/tasks/{task_id}/move` | PUT |
| `/api/v1/tasks/{task_id}` | DELETE, PUT |
| `/api/v1/tasks/{task_id}/move` | PUT |
| `/api/v1/teams` | GET, POST |
| `/api/v1/teams/{team_id}` | DELETE, GET, PUT |
| `/api/v1/teams/{team_id}/members` | POST |
| `/api/v1/teams/{team_id}/members/{member_id}` | DELETE |
| `/api/v1/teams/{team_id}/members/{member_id}/prompt` | GET, PUT |
| `/api/v1/teams/{team_id}/prompt-context` | GET |
| `/api/v1/tool-layers/mcp-catalog` | GET |
| `/api/v1/tool-layers/mcp-catalog/{entry_id}/install` | POST |
| `/api/v1/tool-layers/mcp-servers` | GET, POST |
| `/api/v1/tool-layers/mcp-servers/{server_id}` | DELETE |
| `/api/v1/tool-layers/mcp-servers/{server_id}/oauth/authorize` | POST |
| `/api/v1/tool-layers/mcp-servers/{server_id}/test` | POST |
| `/api/v1/tool-layers/mcp-servers/{server_id}/tools` | GET |
| `/api/v1/tool-layers/tools` | GET |
| `/api/v1/tool-layers/tools/execute` | POST |
| `/api/v1/tool-layers/tools/public` | GET |
| `/api/v1/tools/batch-convert` | POST |
| `/api/v1/tools/convert` | POST |
| `/api/v1/tools/examples` | GET |
| `/api/v1/tools/formats` | GET |
| `/api/v1/tools/park/{park_id}` | GET |
| `/api/v1/tools/parse` | POST |
| `/api/v1/tools/schema` | POST |
| `/api/v1/tools/validate` | POST |
| `/api/v1/trace` | GET |
| `/api/v1/trace/stats` | GET |
| `/api/v1/trace/{trace_id}` | GET |
| `/api/v1/trace/{trace_id}/events` | GET |
| `/api/v1/trace/{trace_id}/export` | GET |
| `/api/v1/workspace/{agent_id}/files` | GET |
| `/api/v1/workspace/{agent_id}/files/copy` | POST |
| `/api/v1/workspace/{agent_id}/files/mkdir` | POST |
| `/api/v1/workspace/{agent_id}/files/move` | POST |
| `/api/v1/workspace/{agent_id}/files/zip` | GET |
| `/health` | GET |
| `/health/detailed` | GET |
| `/metrics` | GET |
<!-- API-INVENTORY:END -->

## 口径说明

1. **后台逐端点清单已退役**：旧表逐条列「方法 / 路径 / 功能 / 是否实现」，那是人工维护的第二份事实源，必然漂移。逐条端点以 `docs/02-api/API_REFERENCE.md`（接口事实源）与运行时 `/docs` 为准。
2. **导航归属**：本表定位仍是**现行清单**，保留在 `docs/0-index/README.md` 的 `02-api` 领域入口表内；重生成后其路径引用全部可解析，不再构成「指路条目」形态的失效引用。
3. **快照纪律**：头部生成日期与生成命令必须同时在场；超过约定周期未重生成时，以代码树差集（而非日期）判定是否过期。
