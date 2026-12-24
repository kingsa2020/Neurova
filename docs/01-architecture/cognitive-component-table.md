# 认知层 · 现役组件表（机器生成）

> **状态**: **[权威] 认知层现役组件表**（`docs/INDEX.md` 认知层）。**由代码生成，不手维护**：
> 生成器 `scripts/ci/cognitive_component_table.py`，判据
> `tests/unit/ci/test_cognitiveComponentTable.py` 逐字比对本文件的机读区，并抽样与
> `tests/ast_scan.importersOfModule`（单目标取数口）交叉验证。**最后生成**: 2026-10-20。
>
> 为什么有它：`NEUROVA_CogArch_2.0.md` §8.2 是 2026-05-12 的手工映射表，2026-10-20 复算
> 70 条路径里 **44 条已不存在**（台账 §6-362）。CogArch 已降为沿革档，认知层"今天有什么、
> 谁在读它"以本表为准。本表**只回答现状**，不代替设计文档。

## 口径

- **组件**＝`neurova/cognitive_layers/` 下跟踪态的 `.py`（不含 `__init__.py`）。
- **层外读者**＝`neurova/` 内、但在 `neurova/cognitive_layers/` 之外的导入者文件数；
  **层内读者**＝同层内、该模块自身之外的导入者文件数；**测试读者**＝`tests/` 内的导入者文件数。
  读者按**文件**去重，认四种导入形（含相对形与父包取名形），由 `tests/ast_scan` 的解析入口给出。
- **状态**：`在役`（层外读者 ≥1）／`仅层内`（只被同层读）／`仅测试`／`零读者`。
  把"层外"单列，是因为**被同层读只证明内部接线，不证明在服**（台账 §6-359／§6-360 的教训）。
- 本文件是聚合索引（单趟建边）；**单目标判定请用 `ast_scan.importersOfModule`**，不要拿本表当判据取数口。

## 摘要

<!-- COGNITIVE:SUMMARY:BEGIN -->
共 **118** 个模块 / **52837** 行。按状态：**在役 68** · **仅层内 49** · **仅测试 1** · **零读者 0**。

| 子层 | 模块数 | 行数 |
|---|---|---|
| `emotion_context_layer` | 4 | 1415 |
| `growth_layer` | 1 | 496 |
| `knowledge_graph` | 1 | 1340 |
| `memory_layer` | 103 | 45843 |
| `meta_cognition_layer` | 5 | 2666 |
| `（根）` | 4 | 1077 |
<!-- COGNITIVE:SUMMARY:END -->

## 组件表

<!-- COGNITIVE:TABLE:BEGIN -->

### `emotion_context_layer`

| 模块 | 行数 | 层外读者 | 层内读者 | 测试读者 | 状态 |
|---|---|---|---|---|---|
| `neurova/cognitive_layers/emotion_context_layer/emotion.py` | 347 | 2 | 0 | 3 | 在役 |
| `neurova/cognitive_layers/emotion_context_layer/emotion_conduction.py` | 342 | 1 | 0 | 2 | 在役 |
| `neurova/cognitive_layers/emotion_context_layer/emotion_hub_engine.py` | 544 | 0 | 2 | 3 | 仅层内 |
| `neurova/cognitive_layers/emotion_context_layer/time_awareness.py` | 182 | 1 | 0 | 2 | 在役 |

### `growth_layer`

| 模块 | 行数 | 层外读者 | 层内读者 | 测试读者 | 状态 |
|---|---|---|---|---|---|
| `neurova/cognitive_layers/growth_layer/analyzer.py` | 496 | 3 | 0 | 6 | 在役 |

### `knowledge_graph`

| 模块 | 行数 | 层外读者 | 层内读者 | 测试读者 | 状态 |
|---|---|---|---|---|---|
| `neurova/cognitive_layers/knowledge_graph/manager.py` | 1340 | 6 | 1 | 24 | 在役 |

### `memory_layer`

| 模块 | 行数 | 层外读者 | 层内读者 | 测试读者 | 状态 |
|---|---|---|---|---|---|
| `neurova/cognitive_layers/memory_layer/absence_reasoner.py` | 150 | 1 | 1 | 6 | 在役 |
| `neurova/cognitive_layers/memory_layer/association_cue_generation.py` | 245 | 0 | 1 | 2 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/association_cue_index.py` | 232 | 0 | 3 | 2 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/association_cues.py` | 571 | 0 | 3 | 4 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/auto_classifier.py` | 596 | 0 | 2 | 1 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/bayesian_eki/inversion.py` | 59 | 0 | 2 | 0 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/bus_event.py` | 44 | 0 | 5 | 2 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/cascade_engine.py` | 237 | 1 | 1 | 5 | 在役 |
| `neurova/cognitive_layers/memory_layer/causal_reasoning.py` | 350 | 0 | 2 | 1 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/channels/base.py` | 119 | 0 | 9 | 9 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/channels/builtin/category.py` | 37 | 0 | 1 | 0 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/channels/builtin/emotion.py` | 35 | 0 | 1 | 2 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/channels/builtin/graph.py` | 36 | 0 | 1 | 3 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/channels/builtin/temperature.py` | 35 | 0 | 1 | 2 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/channels/builtin/text.py` | 37 | 0 | 1 | 1 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/channels/builtin/voice.py` | 37 | 0 | 1 | 2 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/channels/registry.py` | 91 | 0 | 2 | 2 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/cognitive_storage_engine.py` | 542 | 2 | 4 | 27 | 在役 |
| `neurova/cognitive_layers/memory_layer/compression.py` | 993 | 1 | 1 | 3 | 在役 |
| `neurova/cognitive_layers/memory_layer/conflict.py` | 352 | 2 | 4 | 9 | 在役 |
| `neurova/cognitive_layers/memory_layer/consolidation_policy.py` | 262 | 1 | 2 | 2 | 在役 |
| `neurova/cognitive_layers/memory_layer/consolidation_triage.py` | 128 | 0 | 2 | 1 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/conversation_buffer.py` | 437 | 2 | 2 | 15 | 在役 |
| `neurova/cognitive_layers/memory_layer/conversation_rule_extractor.py` | 198 | 1 | 0 | 1 | 在役 |
| `neurova/cognitive_layers/memory_layer/decision_engine.py` | 575 | 0 | 3 | 1 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/dependency_graph.py` | 868 | 4 | 6 | 20 | 在役 |
| `neurova/cognitive_layers/memory_layer/directives_mission.py` | 428 | 2 | 1 | 1 | 在役 |
| `neurova/cognitive_layers/memory_layer/emotion.py` | 384 | 3 | 0 | 4 | 在役 |
| `neurova/cognitive_layers/memory_layer/entity_normalization.py` | 469 | 11 | 20 | 4 | 在役 |
| `neurova/cognitive_layers/memory_layer/evidence_reflect.py` | 615 | 2 | 0 | 1 | 在役 |
| `neurova/cognitive_layers/memory_layer/freshness.py` | 897 | 6 | 7 | 2 | 在役 |
| `neurova/cognitive_layers/memory_layer/graph_traversal.py` | 587 | 1 | 2 | 5 | 在役 |
| `neurova/cognitive_layers/memory_layer/injection_guard.py` | 255 | 1 | 2 | 1 | 在役 |
| `neurova/cognitive_layers/memory_layer/isolation.py` | 178 | 0 | 3 | 11 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/lineage.py` | 380 | 1 | 0 | 2 | 在役 |
| `neurova/cognitive_layers/memory_layer/llm_request_ledger.py` | 519 | 3 | 5 | 3 | 在役 |
| `neurova/cognitive_layers/memory_layer/manager.py` | 298 | 11 | 1 | 181 | 在役 |
| `neurova/cognitive_layers/memory_layer/manager_cognition.py` | 708 | 0 | 1 | 0 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/manager_compat.py` | 28 | 0 | 8 | 0 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/manager_emotion.py` | 425 | 0 | 1 | 0 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/manager_graph.py` | 439 | 0 | 1 | 0 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/manager_ingest.py` | 1777 | 0 | 1 | 0 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/manager_lifecycle.py` | 742 | 0 | 1 | 0 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/manager_recall.py` | 630 | 0 | 1 | 0 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/manager_registry.py` | 93 | 0 | 1 | 1 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/manager_runtime.py` | 40 | 0 | 1 | 0 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/manager_scope.py` | 203 | 0 | 2 | 1 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/manager_stats.py` | 63 | 0 | 1 | 0 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/manager_storage.py` | 1676 | 0 | 2 | 1 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/memory_exporter.py` | 271 | 1 | 0 | 1 | 在役 |
| `neurova/cognitive_layers/memory_layer/memory_operation_log.py` | 352 | 2 | 6 | 2 | 在役 |
| `neurova/cognitive_layers/memory_layer/merge_review_queue.py` | 576 | 0 | 2 | 1 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/meta_cognition.py` | 633 | 1 | 0 | 2 | 在役 |
| `neurova/cognitive_layers/memory_layer/models.py` | 483 | 6 | 16 | 56 | 在役 |
| `neurova/cognitive_layers/memory_layer/modules/auto_context_module.py` | 255 | 0 | 1 | 0 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/modules/buffer_module.py` | 329 | 1 | 1 | 3 | 在役 |
| `neurova/cognitive_layers/memory_layer/modules/classifier_module.py` | 231 | 0 | 1 | 1 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/modules/conflict_module.py` | 327 | 0 | 1 | 1 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/modules/eki_module.py` | 265 | 0 | 1 | 1 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/modules/emotion_conduction_module.py` | 259 | 0 | 1 | 1 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/modules/emotion_module.py` | 454 | 4 | 3 | 24 | 在役 |
| `neurova/cognitive_layers/memory_layer/modules/explainability_module.py` | 640 | 0 | 1 | 2 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/modules/forgetting_recovery_module.py` | 237 | 0 | 1 | 0 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/modules/meta_cognition_module.py` | 301 | 0 | 1 | 2 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/modules/relation_module.py` | 350 | 0 | 1 | 1 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/modules/self_manager_module.py` | 251 | 0 | 1 | 0 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/modules/self_model_module.py` | 257 | 0 | 1 | 2 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/modules/tkg_module.py` | 334 | 0 | 1 | 7 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/modules/working_memory_module.py` | 249 | 0 | 1 | 0 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/moe_dependency_extractor.py` | 307 | 1 | 2 | 5 | 在役 |
| `neurova/cognitive_layers/memory_layer/moe_router.py` | 504 | 1 | 1 | 10 | 在役 |
| `neurova/cognitive_layers/memory_layer/muscle_memory.py` | 861 | 1 | 0 | 15 | 在役 |
| `neurova/cognitive_layers/memory_layer/near_duplicate_reconcile.py` | 501 | 0 | 2 | 1 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/neurova_recall.py` | 3590 | 4 | 3 | 52 | 在役 |
| `neurova/cognitive_layers/memory_layer/observation_contract.py` | 314 | 1 | 5 | 5 | 在役 |
| `neurova/cognitive_layers/memory_layer/operation_dry_run.py` | 121 | 1 | 0 | 1 | 在役 |
| `neurova/cognitive_layers/memory_layer/pattern_crystallizer.py` | 684 | 3 | 1 | 16 | 在役 |
| `neurova/cognitive_layers/memory_layer/persist_landing.py` | 28 | 1 | 1 | 6 | 在役 |
| `neurova/cognitive_layers/memory_layer/pollution_purge.py` | 355 | 0 | 0 | 2 | 仅测试 |
| `neurova/cognitive_layers/memory_layer/proactive_recall.py` | 286 | 4 | 0 | 2 | 在役 |
| `neurova/cognitive_layers/memory_layer/reasoning_trace_manager.py` | 208 | 1 | 1 | 5 | 在役 |
| `neurova/cognitive_layers/memory_layer/recall_trace_store.py` | 225 | 1 | 2 | 2 | 在役 |
| `neurova/cognitive_layers/memory_layer/reconstruction_probe.py` | 122 | 1 | 1 | 1 | 在役 |
| `neurova/cognitive_layers/memory_layer/security.py` | 855 | 2 | 5 | 18 | 在役 |
| `neurova/cognitive_layers/memory_layer/semantic_emotion.py` | 121 | 1 | 0 | 1 | 在役 |
| `neurova/cognitive_layers/memory_layer/semantic_search.py` | 335 | 3 | 4 | 21 | 在役 |
| `neurova/cognitive_layers/memory_layer/sensitive_policy.py` | 292 | 2 | 1 | 1 | 在役 |
| `neurova/cognitive_layers/memory_layer/settings_config.py` | 394 | 6 | 9 | 15 | 在役 |
| `neurova/cognitive_layers/memory_layer/share_group.py` | 314 | 1 | 1 | 3 | 在役 |
| `neurova/cognitive_layers/memory_layer/sleep.py` | 1657 | 7 | 0 | 58 | 在役 |
| `neurova/cognitive_layers/memory_layer/sleep_induction.py` | 1179 | 0 | 5 | 10 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/sleep_writeback.py` | 133 | 2 | 1 | 11 | 在役 |
| `neurova/cognitive_layers/memory_layer/standing_answers.py` | 1059 | 3 | 5 | 13 | 在役 |
| `neurova/cognitive_layers/memory_layer/storage.py` | 731 | 1 | 0 | 15 | 在役 |
| `neurova/cognitive_layers/memory_layer/temperature.py` | 559 | 3 | 7 | 17 | 在役 |
| `neurova/cognitive_layers/memory_layer/temporal_query_parser.py` | 815 | 2 | 2 | 3 | 在役 |
| `neurova/cognitive_layers/memory_layer/tool_memory_integration.py` | 536 | 2 | 0 | 25 | 在役 |
| `neurova/cognitive_layers/memory_layer/unified_retriever.py` | 168 | 1 | 1 | 5 | 在役 |
| `neurova/cognitive_layers/memory_layer/unified_vector_store.py` | 919 | 3 | 3 | 19 | 在役 |
| `neurova/cognitive_layers/memory_layer/version_control.py` | 757 | 2 | 1 | 6 | 在役 |
| `neurova/cognitive_layers/memory_layer/voice_memory_contract.py` | 115 | 2 | 1 | 0 | 在役 |
| `neurova/cognitive_layers/memory_layer/volume_renderer.py` | 256 | 0 | 2 | 2 | 仅层内 |
| `neurova/cognitive_layers/memory_layer/write_after_consolidation.py` | 388 | 2 | 0 | 1 | 在役 |

### `meta_cognition_layer`

| 模块 | 行数 | 层外读者 | 层内读者 | 测试读者 | 状态 |
|---|---|---|---|---|---|
| `neurova/cognitive_layers/meta_cognition_layer/growth_log.py` | 595 | 9 | 1 | 11 | 在役 |
| `neurova/cognitive_layers/meta_cognition_layer/ledger.py` | 505 | 5 | 4 | 24 | 在役 |
| `neurova/cognitive_layers/meta_cognition_layer/proactive_behavior.py` | 105 | 1 | 0 | 2 | 在役 |
| `neurova/cognitive_layers/meta_cognition_layer/question_queue.py` | 809 | 4 | 1 | 7 | 在役 |
| `neurova/cognitive_layers/meta_cognition_layer/self_model.py` | 652 | 7 | 1 | 22 | 在役 |

### `（根）`

| 模块 | 行数 | 层外读者 | 层内读者 | 测试读者 | 状态 |
|---|---|---|---|---|---|
| `neurova/cognitive_layers/dreaming.py` | 474 | 1 | 1 | 3 | 在役 |
| `neurova/cognitive_layers/dreaming_feedback.py` | 242 | 4 | 0 | 1 | 在役 |
| `neurova/cognitive_layers/emotion_taxonomy.py` | 287 | 0 | 4 | 1 | 仅层内 |
| `neurova/cognitive_layers/turn_pacing.py` | 74 | 5 | 0 | 0 | 在役 |

<!-- COGNITIVE:TABLE:END -->

## 复算

```bash
python scripts/ci/cognitive_component_table.py            # 打印两个机读区
python scripts/ci/cognitive_component_table.py --write    # 写回本文件
.venv/Scripts/python.exe -m pytest -p no:cacheprovider \
    tests/unit/ci/test_cognitiveComponentTable.py          # 判据（含抽样交叉验证）
```
