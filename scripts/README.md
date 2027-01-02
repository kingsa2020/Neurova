# scripts/ 目录说明

本目录脚本按生命周期管理；`.cnb.yml`、`.github/workflows/ci.yml` 与 `tests/`
中的实际引用是“哪些脚本在自动链路里运行”的唯一事实源。新增脚本必须归入下列
生命周期之一，并在对应索引登记；不再使用的脚本按 R8 退役删除，不保留空壳。

## 生命周期分类

### 1. CI / 门禁消费（自动运行）

由 `.cnb.yml`、`.github/workflows/ci.yml`、测试守卫或 git hooks 调用，例如
`ci_static_gate.py`、`check_*.py`、`deploy_config_consistency_check.py`、
`architecture_check.py`、`except_*_ratchet.py`、`perf_gate.py`、`osv_audit.py`、
`pip_audit_gate.py`、`generate_api_inventory.py`、`generate_api_auth_surface.py`、
`ci/docs_facts_check.py`、`export_openapi.py`、`repository_artifact_guard.py`、`githooks/` 等。
清单以流水线配置与 `scripts/ci/` 目录为准，不在本文件重复抄写第二份。

### 2. 运行时 / 部署辅助（手动）

- `frontend_gateway.py` —— fnOS 部署启动器使用的本地前端网关；生产消费者是
  本地未跟踪的 `deploy/fnos/skeleton/main`（fnOS 部署脚本的入库与否另行裁定）。
- `githooks/install.py` —— 安装提交期钩子（commit-msg / pre-commit 收录门）。

### 3. 手动运维 / 生成工具

- `generate_tts_previews.py` —— 预生成 TTS 试听静态文件（`/tts-preview/`，
  改音色清单后手动重跑）。
- `generate_release_manifest.py` —— 生成发布候选清单（commit/tree/版本/门禁/产物 sha256；
  发版前手动运行，不调用 GitHub 写 API）。
- `knowledge_concurrency_benchmark.py` —— 知识库并发基准压测（调参排查时手工运行）。
- `desktop/gen_installer_art.py` —— 生成桌面安装器美术资产（改视觉素材时手动重跑）。
- `backup_knowledge_db.py`、`benchmark_multihop.py`、`knowledge_*benchmark*.py`、
  `event_abox_shadow_report.py`（D-24 shadow 只读数）、
  `knowledge_ontology_benchmark.py` / `knowledge_ontology_recheck.py`（本体检索评测手动 runner 与离线复核）、
  `training/*`、`desktop/expand_nsi_template.py`、`desktop/wsl_crash_cleanup.py`、
  `reorg_docs.py`、`setup_computer_use.py`、`knowledge_crossdoc_synthesis.py` 等 ——
  运维、评测、研究或一次性数据工具，按脚本自身 docstring 手工执行。

### 4. 一次性迁移 / 数据批处理

- `migrate_agent_layout_v3.py`、`migrate_memory_attachments_to_artifacts.py`、
  `backfill_memory_embeddings.py`、`reset_memory_temperature_60.py`、
  `memory_pollution_purge.py`、`ingest_memory.py` 等 —— 保留为显式手动入口；
  执行前先确认数据根，支持干跑的脚本先干跑。

### 5. 诊断 / 探针

全部位于 `scripts/diagnostics/`，运行约定与逐脚本清单见
`diagnostics/INDEX.md`（该目录内脚本增删必须同步更新索引）。

### 6. 已退役

零引用、已完成一次性使命且无维护消费者的脚本已删除（git 历史可追溯）：

- `deploy_entry.py`（docstring 与 `start_server.py` 实际关系相反、硬编码本机路径）；
- `migrate_data_layout_namespaces.py`（2026-11-23 一次性迁移，已完成）。
