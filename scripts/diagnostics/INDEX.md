# 诊断 / 探针脚本索引（scripts/diagnostics/）

本目录统一收纳编程过程中产生的临时定位、检查、数据迁移与一次性修复脚本。
新增或删除脚本时**必须同步更新本索引**；条目必须真实存在且只登记一次。

> 运行约定：标注「项目根运行」的脚本使用 cwd 相对路径（如 `neurova/`、`data/`），
> 必须在仓库根目录执行；探针类脚本已自动注入项目根到 `sys.path`。

## 一、临时定位 / 探针 / 只读工具

| 脚本 | 用途 | 运行方式与副作用 |
|------|------|------------------|
| `_probe.py` | 拉起后端(8099)并探测 agents 路由 | 项目根运行；只读或临时库 |
| `_agent_probe.py` | 拉起后端(9527)并探测 agents 路由 | 项目根运行；只读或临时库 |
| `_trace_stack.py` | 最小 Agent 初始化 + 一次 chat，用于堆栈定位 | 项目根运行；只读或临时库 |
| `_run_backend.py` | 仅启动本地后端(9527)，供手工调试 | 项目根运行；只读或临时库 |
| `_tool_experience_loop_probe.py` | 工具↔经验↔再调用环路只读取证 | 项目根运行；只读或临时库 |
| `_tmp_check_tracked.py` | 检查 tests/unit/core 下测试文件的 git 跟踪状态 | 项目根运行；只读或临时库 |
| `check_databases.py` | 列出主要 SQLite 库及表名 | 项目根运行；只读或临时库 |
| `check_users_db.py` | 检查 data/users.db 表结构与用户记录 | 项目根运行；只读或临时库 |
| `analyze_issues.py` | 解析 audit-reports/pylint-report-v4.json 抽样摘要 | 项目根运行；只读或临时库 |
| `artifactDigestStockInventory.py` | 存量构件摘要清单（只读四态盘点） | 项目根运行；只读或临时库 |
| `tool_parallelism_readout.py` | 工具并行收益取数（只读；支持离线复算） | 项目根运行；只读或临时库 |

## 二、数据迁移 / 复算 / 本地 live-verify

| 脚本 | 用途 | 运行方式与副作用 |
|------|------|------------------|
| `muscle_memory_rearchive.py` | 肌肉记忆脏条目作废重攒（原文件归档，可回退） | 手工运行；注意脚本声明副作用 |
| `muscle_memory_threshold_attainability.py` | 肌肉记忆阈值可达性重算 | 手工运行；注意脚本声明副作用 |
| `skill_name_collisions.py` | 同名技能覆盖复算；默认只读，--apply 改名 | 手工运行；注意脚本声明副作用 |
| `_kb_backfill_rerun.py` | 知识库回填重跑（写目标库） | 手工运行；注意脚本声明副作用 |
| `_live_verify_fold_recall_sc6.py` | 折叠后召回 live-verify（临时数据根） | 手工运行；注意脚本声明副作用 |
| `_live_verify_growth_split.py` | 知识增长分槽 live-verify 复现（只读/临时库） | 手工运行；注意脚本声明副作用 |
| `_live_verify_knowledge_split.py` | 知识分槽 live-verify 复现（只读/临时库） | 手工运行；注意脚本声明副作用 |
| `_eval_hs31_tkg_temporal_spread_cost.py` | HS-31 时序知识图谱跨度成本评估 | 手工运行；注意脚本声明副作用 |

## 三、HS 系列 live-verify 脚本

| 脚本 | 用途 | 运行方式与副作用 |
|------|------|------------------|
| `_live_verify_hs01_rerank_chain.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs02_budget_packing.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs03_recall_trace.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs04_recall_filters.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs05_observation.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs06_standing_structured.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs07_freshness.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs08_consolidation_policy.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs09_near_duplicate.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs10_event_time.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs11_entity_scoring.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs12_temporal.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs13_merge_queue.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs14_reflect.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs14_reflect_llm_wiring.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs15_directives_mission.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs16_llm_ledger.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs17_operation_dryrun.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs18_q1_queue.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs19_memory_docs_settings.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs20_sensitive_rules.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs21_injection_failclosed.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs22_d7_matrix.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs23_external_judge_bilingual.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs24_decision_engine.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs25_scan_chunking.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs26_write_after_consolidation.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs28_context_degraded.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs29_retraction.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_hs30_live_chat_c3c4.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_memory_breakpoints.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |
| `_live_verify_memory_cards.py` | 记忆系统 HS 专项 live-verify（临时数据根） | 项目根运行；只读或临时库 |

## 四、一次性修复 / 补丁脚本（已完成使命，勿再运行）

> 以下脚本会改写 `neurova/` 源码，仅作留档，请勿再次运行。

| 脚本 | 用途 | 状态 |
|------|------|------|
| `fix_logging.py` | 将 logger 的 f-string 调用批量转为 % 惰性格式化 | 已应用 |
| `fix_logger_format.py` | 修复 Black 格式化导致的 logger 调用语法错误 | 已应用 |
| `fix_all_syntax.py` | 批量修复 logger 调用中的格式化语法错误 | 已应用 |
| `fix_syntax_errors.py` | 修复指定文件清单中的 logger 格式化语法错误 | 已应用 |
| `fix_fstring_percent.py` | 修复 Black 导致的 f-string 百分比语法错误 | 已应用 |
| `_tmp_patch_evo.py` | 补丁：delete_agent 清理 AgentConfigManager 配置 | 已应用 |

---
*本索引随脚本增删维护；条目必须真实存在且只出现一次。*
