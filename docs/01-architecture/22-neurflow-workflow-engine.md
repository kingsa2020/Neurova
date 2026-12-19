# NeurFlow 工作流引擎

> 状态: ✅ 已实现 · 版本: v1.0.0-beta1 · 代码: `neurova/collaboration/neurflow/`（20+ 文件）

## 概述

NeurFlow 是 Neurova 的可视化工作流引擎，将工作流从"配置文件"升级为"可视化 IDE"——设计、调试、发布、回滚全生命周期覆盖。

## 核心能力

| 能力 | 说明 | 实现状态 |
|------|------|----------|
| 可视化画布 | 拖拽式节点编排，六种节点（开始/结束/任务/条件/并行/子流程） | ✅ |
| 调试走查器 | 外挂式 Mock 引擎，单步/跳过执行，局部变量查看 | ✅ |
| 版本快照与回滚 | 内容指纹 + 保留 status + 回滚入史（工作流定义级） | ✅ |
| 触发器系统 | Cron 定时触发 + Webhook 入站触发（时间戳 HMAC-SHA256 + 原子重放去重 + token bucket 限流） | ✅ |
| 子工作流 Subflow | 嵌套工作流，深度 ≤ 5 + 防环检测 | ✅ |
| Agent 编译 | 工作流 → AgentManifest 编译（纯函数 + deps 注入） | ✅ |
| 安全审计 | Webhook 投递审计记录、历史回溯 | ✅ |

## 关键文件

```
neurova/collaboration/neurflow/
├── dag.py                    # 工作流 DAG 定义与校验
├── execution_engine.py       # 执行引擎（节点编排、状态机）
├── subflow.py                # 子工作流（深度限制 + 防环）
├── storage.py                # 工作流存储（定义级版本快照）
├── triggers.py               # 触发器（Cron + Webhook）
├── webhook_ingress.py        # Webhook 入站触发（时间戳 HMAC-SHA256 与重放领取；校验在 neurova/core/webhook_security.py）
├── agent_manager.py          # Agent 编译与派发
├── adapters.py               # 适配器
├── nl_designer.py            # 自然语言设计（DSL 解析）
├── node_registry.py          # 节点注册表
├── builtin.py                # 内置节点（60+ 类型）
├── comfyui_*/custom_nodes.py # ComfyUI / 自定义节点集成
└── external_api.py           # 外部 API 对接
```

## 工作流节点类型

```
[开始] → [任务A] → [条件判断] ─┬─ 是 → [任务B] → [子流程] → [结束]
                                │
                                └─ 否 → [任务C] → [结束]
```

## 调试 IDE 特性

- 断点设置：在任意节点暂停执行
- Mock 值注入：跳过实际执行，返回预设值测试下游
- 版本抽屉：历史版本对比与回滚
- 触发器配置抽屉：Cron 表达式 / Webhook 签名配置
- 执行轨迹：每次运行的完整节点级记录（投递审计）

## 设计理念

NeurFlow 不是简单的工作流引擎，而是"Agent 的 IDE"。开发者能用可视化方式编排 AI 工作流，像调试代码一样调试 Agent 行为。

## 用户指南

- [工作流调试指南](../03-user-guide/工作流调试指南.md)
- [触发器配置指南](../03-user-guide/触发器配置指南.md)

## 可复用参数化流程模式（子流模板）

流程模式复用沿用现有模型，不新建表/引擎：

- **模式（TBox 语义的运行期对应物）**：一份已发布 workflow，`start` 节点用
  `inputs_schema`（或 `fields`）声明参数契约，`end` 节点用 `output_mapping`
  声明命名输出；内部可含条件、循环、并行/合并等控制流。
- **业务实例（ABox）**：调用方 workflow 里的 `builtin:subflow` 节点，用
  `workflow_id` 引用模式、`input_mapping` 绑定场景参数；可选 `output_mapping`
  以 `$outputs.<路径>` 提取命名输出；可选整数 `version` 固定工作流快照版本
  （不填则跟随最新已发布定义，改模式一处生效）。
- **输入契约**：`validation.startInputFields` 是 `fields` / `inputs_schema`
  的唯一解析源；`validation.validateWorkflowInputs` 在 executor 入口、execute API、
  `workflow_as_tool` 与 `builtin:subflow` 统一校验必填缺失与基础类型错。
- **表达式契约**：`builtin:condition.expression` 与 `builtin:loop.break_condition`
  为受限 DSL（非字符串模板），支持 `$input.x`、`$node.<id>.output.x`、`$var.x`
  点路径并保持值类型；引擎不再对这两个键做通用变量插值。
- **模板与可见性**：`/templates` 只返回请求者可见（owner/public/项目成员）的模板；
  `builtin:subflow` 的默认加载器只认 PUBLISHED 工作流，删除引用守卫识别
  `builtin:subflow` 与历史短名 `subflow`。
