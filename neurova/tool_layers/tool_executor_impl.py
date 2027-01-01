"""
ToolExecutor — 统一工具执行器

从 agent_core.py 提取 (P1 拆分)，负责：
- 文本工具调用解析与执行（TextCallToolsMixin）
- 肌肉记忆工具执行 (_execute_tool_from_memory)
- Skill/CLI/MCP 工具分派 (_execute_skill_tool, _execute_cli_tool)
- 集中化工具执行后钩子 (on_tool_executed)
- 内置工具参数信息 (_get_builtin_tool_params)

设计原则：
- 依赖注入：通过 agent_ref 访问 Agent 实例的属性
- 可独立测试：不依赖 Agent 类的完整初始化
"""

import asyncio
import os
from neurova.core.logger import get_logger
from neurova.core.tool_trace import recordToolTrace
import threading
from collections import OrderedDict
import time

import sys
from typing import Any, Callable, Dict, List, Optional
from neurova.core.data_root import dataPath
from neurova.core.ast_scan import parseSource
from neurova.tool_layers.device_bridge_tools import DeviceBridgeToolsMixin
from neurova.tool_layers.emotion_tools import EmotionToolsMixin
from neurova.tool_layers.voice_tools import VoiceToolsMixin
from neurova.tool_layers.calculator_tools import CalculatorToolsMixin
from neurova.tool_layers.canvas_tools import CanvasToolsMixin
from neurova.tool_layers.memory_tools import (
    FOLD_TIMING_BLOCK_MAX_CHARS,
    FOLD_TIMING_LESSON_SCAN_LIMIT,
    FOLD_TIMING_TEXT_BOUND,
    MemoryToolsMixin,
)
from neurova.tool_layers.web_research_tools import WebResearchToolsMixin
from neurova.tool_layers.file_data_tools import FileDataToolsMixin; from neurova.tool_layers.computer_ocr_tools import ComputerOcrToolsMixin; from neurova.tool_layers.computer_insight_tools import ComputerInsightToolsMixin; from neurova.tool_layers.computer_remote_tools import ComputerRemoteToolsMixin; from neurova.tool_layers.computer_record_tools import ComputerRecordToolsMixin; from neurova.tool_layers.computer_fast_tools import ComputerFastToolsMixin
from neurova.tool_layers.computer_tools import (
    ACTION_REFRESH_DELAY_SECONDS,
    COMPUTER_USE_TOOLS,
    ComputerToolsMixin,
    _BUTTON_ALIASES,
    _COMPUTER_TOOL_PARAM_KEYS,
    _FLOAT_KEYS,
    _INT_KEYS,
    _PERCEPTION_SNAPSHOT_TOOLS,
    computerActionRefreshTools,
    describe_computer_action,
    normalize_computer_params,
)
from neurova.tool_layers.browser_tools import BrowserToolsMixin
from neurova.tool_layers.delegation_tools import DelegationToolsMixin, delegatedModeScope
from neurova.tool_layers.workflow_tools import WorkflowToolsMixin
from neurova.tool_layers.skill_tools import SkillToolsMixin
from neurova.tool_layers.code_execution_tools import CodeExecutionToolsMixin
from neurova.tool_layers.text_call_tools import TextCallToolsMixin
from neurova.tool_layers.tool_feedback_tools import ToolFeedbackMixin
from neurova.tool_layers.cli_tools import CliToolsMixin
from neurova.tool_layers.tool_runtime import ToolRuntimeMixin
from neurova.tool_layers.tool_contract_tools import ToolContractMixin
from neurova.tool_layers.tool_session_security import (
    TOOL_UNTRUSTED_SESSION_CODE,
    _CREDENTIAL_GATED_TOOLS,
    toolUntrustedSessionResult,
    untrustedSessionContext,
)
from neurova.tool_layers.tool_result_projection import (
    TOOL_RESULT_PROJECTION_CHARS,
    _TOOL_PROJECTION_EDGE_SHARE,
    TOOL_SPAN_ERROR_CHARS,
    toolResultLooksFailed,
    projectToolResult,
)
from neurova.tool_layers import tool_park
from neurova.tool_layers.tool_park import (
    ToolParkMixin,
    TOOL_PARK_MAX_S,
    TOOL_PARK_SOFT_TIMEOUT_S,
    TOOL_PARK_TOOLS,
    _parkWatchers,
    parkMaxSeconds,
    parkResultSnapshot,
    parkSoftTimeoutSeconds,
    recordParkResult,
    toolParkEnabled,
)
from neurova.tool_layers.project_governance import (
    _auditProjectAction,
    _ledgerProjectEvent,
    _pendingProjectGovernance,
    _pendingProjectGovernanceLock,
    _registerPendingProjectGovernance,
    _roomPostRateLock,
    _roomPostTimestamps,
    applyProjectGovernanceDecision,
)
from neurova.tool_layers.tool_catalog_tools import ToolCatalogToolsMixin
from neurova.tool_layers.planning_tools import PlanningToolsMixin
from neurova.tool_layers.tool_unsupported import (
    TOOL_UNSUPPORTED_CODE,
    ToolUnsupportedError,
    toolUnsupportedResult,
)
from neurova.tool_layers.tool_governance import ToolGovernanceMixin
from neurova.tool_layers.tool_retry import (
    TOOL_RETRY_SUPPRESSED_CODE,
    TOOL_RETRY_SUPPRESSION_WINDOW_S,
    _RETRY_LEDGER_MAX,
    classifyToolFailure,
    retryDecisionFor,
    ToolRetryMixin,
)
from neurova.tool_layers.tool_result_contract import toolResultIsSuccess

logger = get_logger(__name__)


# U11 失败分级重试守卫（工具调用级）单源于 neurova.tool_layers.tool_retry；
# 这里 re-export 旧导入路径 `neurova.tool_executor.classifyToolFailure` 等。
# 与 tool_layers/mcp_resilience.py 的分工：那里管 MCP **连接级**状态机
# （熔断/半开/重连退避），这里管**工具调用级**的重试纪律。


# ════════════════════════════════════════════════════════════════
# U17 不可信会话凭据隔离：分享/来宾（untrusted）会话 fail-closed 拒绝凭据面
# ════════════════════════════════════════════════════════════════

#: 稳定错误码：不可信会话（分享/来宾）请求凭据类工具。

#: 凭据类工具面（U17 拒绝面）：工具功能本身依赖用户凭据分桶，且失败路径会
#: 弹凭据卡/主机确认卡。ssh 是当前唯一的凭据类工具（凭据注入面
#: resolve_ssh_credentials + U1 主机确认卡 + U6 首见审批卡都在这条链上）。







# ════════════════════════════════════════════════════════════════
# S6 工具结果有界投影（D3）：与既有折叠/句柄机制合流的体量闸门
# ════════════════════════════════════════════════════════════════

#: 工具结果进入压缩视图的投影上限（字符）。具名常量——正文长度尺度
#: 不得散落字面量（钉子纪律）。与 maybe_output_ref（大输出落盘引用）、
#: apply_offload_policy（回环溢出分层）分工：本投影服务压缩/折叠视图，
#: 句柄（tool_call_id）指向可经 recall_history 直取的原文。

#: 投影头尾各占上限的份额（中段以显式省略标注衔接，不静默消失）。

#: 轨迹 end 事件错误正文的呈现尺度（轨迹判据只需可定位，不需全文）。






def _get_approval_manager():
    """获取审批管理器（模块级函数，便于测试注入）。"""
    from neurova.security.approval_manager import get_approval_manager

    return get_approval_manager()


class ToolExecutor(
    ToolGovernanceMixin,
    ToolRetryMixin,
    DeviceBridgeToolsMixin,
    EmotionToolsMixin,
    VoiceToolsMixin,
    CalculatorToolsMixin,
    ToolCatalogToolsMixin,
    PlanningToolsMixin,
    CanvasToolsMixin,
    MemoryToolsMixin,
    WebResearchToolsMixin,
    FileDataToolsMixin,
    ComputerToolsMixin, ComputerOcrToolsMixin, ComputerInsightToolsMixin, ComputerRemoteToolsMixin, ComputerRecordToolsMixin, ComputerFastToolsMixin,
    BrowserToolsMixin,
    DelegationToolsMixin,
    WorkflowToolsMixin,
    SkillToolsMixin,
    CodeExecutionToolsMixin,
    TextCallToolsMixin,
    ToolParkMixin,
    ToolFeedbackMixin,
    CliToolsMixin,
    ToolRuntimeMixin,
    ToolContractMixin,
):
    """统一工具执行器

    通过 agent_ref 访问 Agent 实例的：
    - _skill_registry, tool_router, tool_memory, tool_lifecycle, skill_packer
    - _tool_messages_list, config
    """

    # 内置工具分派表：工具名 → 执行方法名（调用时 getattr 解析）。
    # 根因修复：原 if/elif 分派链与 builtin_tools._BUILTIN_SCHEMAS 是两条
    # 平行结构、无机械关联，历史上已漂移三次——asr_transcribe/tts_synthesize
    # 有 schema 无执行体（LLM 调用必返回"未知内置工具"），run_code 有执行体
    # 无 schema（LLM 永远看不到）。改为分派表后，由不变量测试
    # tests/unit/tools/test_builtin_tools_expansion.py::TestSchemaDispatchConsistency
    # 保证 _BUILTIN_SCHEMAS ⊆ 本表，新增工具漏配执行体会直接被测试拦截。
    # 注意：search/execute_code 是历史兼容别名，不可删除。
    _builtin_dispatch: Dict[str, str] = {
        "memory_search": "_execute_memory_search",
        "memory_probe": "_execute_memory_probe",
        "memory_reflect": "_execute_memory_reflect",
        "graph_search": "_execute_graph_search",
        "recall_history": "_execute_recall_history",
        "recall_query": "_execute_recall_query",
        "recall_context_span": "_execute_recall_context_span",
        "context_compress": "_execute_context_compress",
        "context_status": "_execute_context_status",
        "pool_search": "_execute_pool_search",
        "search": "_execute_web_search",
        "web_search": "_execute_web_search",
        "weather": "_execute_weather",
        "discover_skills": "_execute_discover_skills",
        "file_read": "_execute_file_read",
        "file_parse": "_execute_file_parse",
        "attachment_read": "_execute_attachment_read",
        "query_database": "_execute_query_database",
        "file_write": "_execute_file_write",
        "file_create": "_execute_file_create",
        "file_delete": "_execute_file_delete",
        "file_edit": "_execute_file_edit",
        "file_list": "_execute_file_list",
        "file_search": "_execute_file_search",
        "write_pdf": "_execute_write_pdf",
        "web_fetch": "_execute_web_fetch",
        "deep_research": "_execute_deep_research",
        "calculator": "_execute_calculator",
        "get_datetime": "_execute_get_datetime",
        "tool_catalog_search": "_execute_tool_catalog_search",
        "tool_doc": "_execute_tool_doc",
        "computer_screenshot": "_execute_computer_screenshot",
        "computer_wait": "_execute_computer_wait", "computer_wait_surface": "_execute_computer_wait_surface", "computer_wait_element": "_execute_computer_wait_element", "computer_read_text": "_execute_computer_read_text", "computer_find_element": "_execute_computer_find_element", "computer_click_text": "_execute_computer_click_text", "computer_wait_text": "_execute_computer_wait_text", "computer_assert_text_present": "_execute_computer_assert_text_present", "computer_verify": "_execute_computer_verify", "computer_retry_alternative": "_execute_computer_retry_alternative", "computer_history": "_execute_computer_history", "computer_failure_memory": "_execute_computer_failure_memory", "computer_action_status": "_execute_computer_action_status", "computer_status": "_execute_computer_status", "computer_probe": "_execute_computer_probe", "computer_launch_app": "_execute_computer_launch_app", "computer_window_control": "_execute_computer_window_control", "computer_clipboard_get": "_execute_computer_clipboard_get", "computer_clipboard_set": "_execute_computer_clipboard_set", "computer_remote_open": "_execute_computer_remote_open", "computer_remote_list": "_execute_computer_remote_list", "computer_remote_select": "_execute_computer_remote_select", "computer_remote_clear": "_execute_computer_remote_clear", "computer_remote_close": "_execute_computer_remote_close", "computer_record_workflow": "_execute_computer_record_workflow",
        "computer_click": "_execute_computer_click",
        "computer_type": "_execute_computer_type",
        "computer_scroll": "_execute_computer_scroll",
        "computer_shell": "_execute_computer_shell",
        "computer_dom_snapshot": "_execute_computer_dom_snapshot",
        "computer_click_element": "_execute_computer_click_element",
        "computer_set_value": "_execute_computer_set_value",
        "computer_som_snapshot": "_execute_computer_som_snapshot",
        "computer_click_mark": "_execute_computer_click_mark",
        "computer_point_at": "_execute_computer_point_at",
        "computer_doc_edit": "_execute_computer_doc_edit",
        "computer_ssh_exec": "_execute_computer_ssh_exec",
        "computer_list_windows": "_execute_computer_list_windows",
        "computer_key": "_execute_computer_key",
        "computer_paste": "_execute_computer_paste",
        "computer_drag": "_execute_computer_drag",
        "browser_navigate": "_execute_browser_navigate",
        "browser_click": "_execute_browser_click",
        "browser_type": "_execute_browser_type",
        "browser_screenshot": "_execute_browser_screenshot",
        "browser_extract_text": "_execute_browser_extract_text",
        "browser_dom_snapshot": "_execute_browser_dom_snapshot",
        "browser_dom_read": "_execute_browser_dom_read",
        "browser_click_role": "_execute_browser_click_role",
        "browser_fill_role": "_execute_browser_fill_role",
        "browser_click_ref": "_execute_browser_click_ref",
        "browser_fill_ref": "_execute_browser_fill_ref",
        "browser_tab_open": "_execute_browser_tab_open",
        "browser_tab_list": "_execute_browser_tab_list",
        "browser_tab_switch": "_execute_browser_tab_switch",
        "browser_tab_close": "_execute_browser_tab_close",
        "browser_eval": "_execute_browser_eval",
        "browser_back": "_execute_browser_back",
        "browser_forward": "_execute_browser_forward",
        "browser_reload": "_execute_browser_reload",
        "browser_wait": "_execute_browser_wait",
        "browser_scroll": "_execute_browser_scroll",
        "browser_press": "_execute_browser_press",
        "browser_hover": "_execute_browser_hover",
        "browser_select": "_execute_browser_select",
        "browser_check": "_execute_browser_check",
        "browser_cookies": "_execute_browser_cookies",
        "browser_storage": "_execute_browser_storage",
        "browser_console": "_execute_browser_console",
        "browser_download": "_execute_browser_download",
        "browser_pdf": "_execute_browser_pdf",
        "browser_drag": "_execute_browser_drag",
        "browser_upload": "_execute_browser_upload",
        "browser_install": "_execute_browser_install",
        "planning": "_execute_planning",
        "youtube_transcript": "_execute_youtube_transcript",
        "browser_read": "_execute_browser_read",
        "bilibili_search": "_execute_bilibili_search",
        "rss_read": "_execute_rss_read",
        "v2ex_hot": "_execute_v2ex_hot",
        "social_search": "_execute_social_search",
        "agent_reach": "_execute_agent_reach",
        "emotion_analyze": "_execute_emotion_analyze",
        "asr_transcribe": "_execute_asr_transcribe",
        "tts_synthesize": "_execute_tts_synthesize",
        "voice_memory_search": "_execute_voice_memory_search",
        "run_code": "_execute_run_code",
        "execute_code": "_execute_run_code",
        "exec_command": "_execute_exec_command",
        "write_stdin": "_execute_write_stdin",
        "update_plan": "_execute_update_plan",
        "git": "_execute_git",
        "spawn_subagent": "_execute_spawn_subagent",
        "subagent_status": "_execute_subagent_status",
        # S10：固定团队开放给主 agent（列名册/派团/沉淀提议，均主 agent 专属）
        "list_teams": "_execute_list_teams",
        "dispatch_team": "_execute_dispatch_team",
        "propose_team": "_execute_propose_team",
        # S13：项目/群聊 agent 工具面（主 agent 专属，成员上下文在执行咽喉拒绝）
        "project_create": "_execute_project_create",
        "project_list": "_execute_project_list",
        "project_detail": "_execute_project_detail",
        "room_post": "_execute_room_post",
        "list_agents": "_execute_list_agents",
        # P2-10 增强：子代理升级/结构化结果提交
        "escalate": "_execute_escalate",
        "submit_result": "_execute_submit_result",
        # P2（工具清单 3.1-3 续）：续跑已终态的子代理（失败交接的复活通道）
        "continue_subagent": "_execute_continue_subagent",
        # H 批补差：父侧叫停运行中的子代理
        "cancel_subagent": "_execute_cancel_subagent",
        # C2 接线（G3 收敛面）：把子代理 member 会话回滚到最近检查点
        "rollback_subagent": "_execute_rollback_subagent",
        # P3-1（评测报告 G-11）：跨 agent 审批链——子代理请求 / 父代理裁决
        "request_approval": "_execute_request_approval",
        "decide_subagent_approval": "_execute_decide_approval",
        "create_skill": "_execute_create_skill",
        # 构建问询：写 BuildSession 交互并返回 paused，回答后由面板恢复
        "ask_user": "_execute_ask_user",
        # 节点库同步：技能/自定义/MCP 节点注册后立即对 canvas_add_node 可见
        "sync_nodes": "_execute_sync_nodes",
        # P3-14：受限脚本化工作流
        "run_scripted_workflow": "_execute_scripted_workflow",
        # 自定义节点：默认 draft，按 BuildSession 批次激活
        "custom_node_create": "_execute_custom_node_create",
        "custom_node_update": "_execute_custom_node_update",
        "custom_node_activate": "_execute_custom_node_activate",
        "custom_node_delete": "_execute_custom_node_delete",
        # 工作流定义：读取/修改/复制草稿/回滚/发布/执行（N4）
        "workflow_definition_get": "_execute_workflow_definition_get",
        "workflow_definition_update": "_execute_workflow_definition_update",
        "workflow_definition_duplicate": "_execute_workflow_definition_duplicate",
        "workflow_rollback": "_execute_workflow_rollback",
        "workflow_publish": "_execute_workflow_publish",
        "workflow_execute": "_execute_workflow_execute",
        # N5：环境预检 + 工作流自愈（DRAFT 试跑、EKB、5 轮预算）
        "node_env_preflight": "_execute_node_env_preflight",
        "workflow_repair": "_execute_workflow_repair",
        # §12.13：构建批次跨 surface 补偿（画布/节点/定义）
        "build_batch_compensate": "_execute_build_batch_compensate",
        # 定时任务：Agent 自建 cron/间隔任务，落平台调度器（重启由启动装配恢复）
        "schedule_task": "_execute_schedule_task",
        # 画布交互工具（Phase 1）：语义操作层薄封装，见 _execute_canvas_* 注释
        "canvas_create": "_execute_canvas_create",
        "canvas_read": "_execute_canvas_read",
        "canvas_add_node": "_execute_canvas_add_node",
        "canvas_connect": "_execute_canvas_connect",
        "canvas_set_config": "_execute_canvas_set_config",
        "canvas_move_node": "_execute_canvas_move_node",
        "canvas_remove_node": "_execute_canvas_remove_node",
        "canvas_layout": "_execute_canvas_layout",
        "canvas_run": "_execute_canvas_run",
        # B5：多条画布 op 一个事务提交，失败整批不落盘
        "canvas_apply_batch": "_execute_canvas_apply_batch",
        "canvas_list_nodes": "_execute_canvas_list_nodes",
        # 单节点精确契约（N1）：添加节点前查参数/端口/环境
        "node_schema": "_execute_node_schema",
        # 多步编排入口（DAG 工具编排器的生产消费方）：整条链的每一步都经咽喉，
        # 票据 / on_tool_executed / 治理预检 / hooks / per-tool 超时全链生效。
        "orchestrate_tools": "_execute_orchestrate_tools",
        # P2-2 车道D（蜂群只读分析档）：企业源 text2SQL 只读问数（成员可用）。
        "enterprise_data_query": "_execute_enterprise_data_query",
        # 设备桥（2026-11-23 计划 B3）：指挥已配对手机执行动作；执行体薄委托
        # 到 neurova/device_bridge/executor.executeDeviceTool（参数归一/身份/
        # 能力协商/幂等派发都在那一边，这里保持单行委托）。
        "device_open_url": "_execute_device_open_url",
        "device_open_app": "_execute_device_open_app",
        "device_clipboard_read": "_execute_device_clipboard_read",
        "device_clipboard_write": "_execute_device_clipboard_write",
        "device_app_list": "_execute_device_app_list",
        "device_env": "_execute_device_env",
        "device_notification_read": "_execute_device_notification_read",
        "device_screen_observe": "_execute_device_screen_observe",
        "device_screen_gesture": "_execute_device_screen_gesture",
        "device_screen_capture": "_execute_device_screen_capture",
    }

    # A2 manifest 投影：快模入口分派（单一声明源，不手抄第二份名字）
    from neurova.computer_use.fast_tool_manifest import fastToolDispatch as _fastToolDispatch
    _builtin_dispatch = {**_builtin_dispatch, **_fastToolDispatch()}


    # S13 room_post 治理限频（防刷屏消耗他人 token）——滑动窗口参数，具名常量
    ROOM_POST_RATE_LIMIT_MAX = 10
    ROOM_POST_RATE_WINDOW_SECONDS = 60.0
    _ROOM_POST_KINDS = ("report", "question", "note")

    def __init__(self, agent_ref):
        """
        初始化工具执行器

        Args:
            agent_ref: Agent 实例引用
        """

        # SOM 编号→坐标映射：按会话隔离 + 有界 + RLock（见 _rememberSomMarks）
        self._somMarksBySession: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._somMarksLock = threading.RLock()
        self._agent = agent_ref
        self._messages_list: List[Dict] = []
        # U11：同参重试抑制登记表（fingerprint → {"state","decision","expires"}）
        self._retryLedger: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._retryLedgerLock = threading.RLock()
        # P1-2：工具执行协调器（per-tool 超时 + 超时转后台 + pending hints）
        # 懒加载（AGENTS.md 纪律）：neurova.agent 包 __init__ 链回本模块，模块级导入会循环
        from neurova.agent.tool_coordinator import ToolCoordinator

        self.tool_coordinator = ToolCoordinator()

    @property
    def _skill_registry(self):
        """获取 skill 注册表"""
        return getattr(self._agent, "_skill_registry", None)

    @property
    def tool_router(self):
        """获取工具路由器"""
        return getattr(self._agent, "tool_router", None)

    @property
    def tool_memory(self):
        """获取工具记忆"""
        return getattr(self._agent, "tool_memory", None)

    @property
    def tool_lifecycle(self):
        """获取工具生命周期"""
        return getattr(self._agent, "tool_lifecycle", None)

    @property
    def skill_packer(self):
        """获取 skill 打包器"""
        return getattr(self._agent, "skill_packer", None)

    @property
    def config(self):
        """获取配置"""
        return getattr(self._agent, "config", None)


    # execute_from_memory / execute_from_memory_async 均已退役（M3 收尾）：
    # 同步版把工具名当用户输入做语义匹配、用不存在的 result 字段冒充执行结果；
    # 异步版全仓无生产调用方——自动执行链由 ChatPipeline._auto_execute_tool
    # 经 ToolExecutionManager 统一承担（成败回流单源在 on_tool_executed 咽喉）。



    async def execute(self, tool_name: str, params: Dict) -> Dict:
        """执行工具（公开入口，供 API 端点 / Agent Loop 调用）

        这是 ToolExecutor 的主公开接口。内部委托给 _execute_single_tool，
        后者在 _execute_tool_core 实现回退链：工作流（run_workflow_agent /
        workflow:{id}）→ 内置工具分派表 → Skill → ToolRouter（M14：原
        "ToolEngine" 档已拆并，文档同步）。将复杂回退链隐藏在单一公开方法
        背后，使 API 端点无需感知内部细节。

        Args:
            tool_name: 工具名称
            params: 工具参数

        Returns:
            执行结果 dict（成功含 success/result 字段，失败含 error 字段）
        """
        # A6 Tool Search（P2）：控制工具拦截与工具调用账本（先记账再执行、
        # unknown 不重放）的完整编排收口在 core/tool_call_journal
        # （尺寸棘轮：本文件只减不增，编排逻辑不回填）。
        from neurova.core import tool_call_journal

        # A2 操作幂等缓存：同 operation_id 重入直接返回缓存/冲突结果。
        # 放 retryGate 之前——幂等重入不是重试，不该被抑制窗误拦；
        # 编排仅此两行，helper 在 ComputerToolsMixin（本文件尺寸只减不增）。
        preflight = self._operationPreflight(tool_name, params)
        if preflight is not None:
            return preflight
        # U11：失败分级重试守卫——上一轮同参调用以不可重试形态失败后，
        # 拒绝再次真实执行（应用层零重试；变异工具默认不重试）。
        suppressed = self._retryGateCheck(tool_name, params)
        if suppressed is not None:
            # RA-2：预检已占位但本次未执行 → 释放占位为 not_delivered
            self._operationAbort(tool_name, params, phase="not_delivered", dirty=False)
            return suppressed
        self._retryGateMarkRunning(tool_name, params)
        try:
            result = await tool_call_journal.executeWithJournal(self, tool_name, params)
        except asyncio.CancelledError:
            # 取消/超时中断：结果未知。变异类工具不盲重试（U3 同口径），
            # 只读工具放行后续重试。
            self._operationAbort(tool_name, params)
            self._retryGateRecordAbort(tool_name, params)
            raise
        except Exception as exc:
            self._operationAbort(tool_name, params)
            self._retryGateRecordOutcome(tool_name, params, None, error=exc)
            raise
        # 账本结构化拒绝发生在工具真正执行之前，不是工具失败——若记入失败
        # 分级账本，原 call ID 的合法回放会被 U11 抑制窗误拦
        # （P0-10 判据：终态仅原请求级 call ID 可回放）。同时清掉本次入口
        # MarkRunning 的在途指纹：工具未执行，running 残留会挡住后续合法调用。
        if tool_call_journal.isJournalRejection(result):
            from neurova.security.tool_metadata import executionFingerprint

            with self._retryLedgerLock:
                self._retryLedger.pop(executionFingerprint(tool_name, params), None)
            # RA-2：账本拒绝也要收敛预检占位（unknown → indeterminate；其余未执行）
            self._operationCommit(tool_name, params, result)
        else:
            self._retryGateRecordOutcome(tool_name, params, result, error=None)
            # A2：真执行结果入幂等缓存（成功与失败都入；账本拒绝/抑制窗不 commit）
            self._operationCommit(tool_name, params, result)
        return result

    async def execute_tool(self, tool_name: str, params: Dict, user_input: str = "") -> Dict:
        """ToolExecutionManager 三条超时策略（strict/elastic/infinite）的执行契约名。

        P0-1 修复：该名此前不存在，肌肉记忆命中→自动执行链每次 AttributeError
        被 ToolExecutionManager 吞成 FAILED 并倒扣晋升计数。委托
        _execute_single_tool 与 execute 同管道（治理/审批/肌肉记忆反馈全链生效）。
        """
        return await self.execute(tool_name, params)

    # 判据单源见 tool_layers/tool_result_contract.py；尺寸棘轮只降不升，不得回填。
    _result_is_success = staticmethod(toolResultIsSuccess)


    # ── U8：长命令 park + 迟交回灌（ssh/exec 类，REST 轮询取回）──



    async def _execute_single_tool(self, tool_name: str, params: Dict,
                                   skip_governance: bool = False) -> Dict:
        """单工具执行入口（P2-1：PreToolUse/PostToolUse hooks 链挂接层）。

        hooks 故障 fail-open 不阻断执行；PreToolUse 可拦截，PostToolUse
        的 additionalContext 以 hook_context 字段并入结果。
        """
        # P1（蜂群对照）：子代理工具面收窄——member（子代理）任务绑定白名单时，
        # 面外工具一律结构化拒绝。这是**面边界**，先于治理/审批（不可 bypass）。
        from neurova.core.turn_context import get_subagent_tool_allowlist

        _toolAllowlist = get_subagent_tool_allowlist()
        if _toolAllowlist is not None and tool_name not in _toolAllowlist:
            return {
                "success": False,
                "code": "subagent_tool_not_allowed",
                "error": (
                    f"子代理工具面不含该工具: {tool_name}"
                    "（蜂群派生时已按子代理类型收窄工具面）"
                ),
            }
        # 成员工具面剔除的执行期纵深防御——声明集 builtin_tools.MAIN_AGENT_ONLY_TOOLS
        # （单一事实源，白名单派生期已同源剔除；S13 移交项①收口）。成员上下文
        # （含白名单快照早于收口的存量运行）一律结构化拒绝（先于治理/审批，不可 bypass）。
        from neurova.builtin_tools import MAIN_AGENT_ONLY_TOOLS

        if _toolAllowlist is not None and tool_name in MAIN_AGENT_ONLY_TOOLS:
            return {
                "success": False,
                "code": "subagent_tool_not_allowed",
                "error": (
                    f"子代理工具面不含该工具: {tool_name}"
                    "（主 agent 专属工具，成员上下文不可用）"
                ),
            }
        try:
            from neurova.core.hooks_engine import get_hook_engine

            _preOutcomes = await asyncio.to_thread(
                get_hook_engine().run,
                "PreToolUse",
                {
                    "tool_name": tool_name,
                    "params": params,
                    "session_id": getattr(self._agent, "current_session_id", None),
                },
            )
            for outcome in _preOutcomes:
                if outcome.get("blocked"):
                    logger.warning(
                        "PreToolUse hook 拦截 %s: %s", tool_name, outcome.get("reason")
                    )
                    recordToolTrace(
                        tool_name, params, success=False,
                        error=f"PreToolUse blocked: {outcome.get('reason') or '未说明原因'}",
                        layer="executor",
                    )
                    return {
                        "success": False,
                        "error": f"操作被安全钩子拦截: {outcome.get('reason') or '未说明原因'}",
                        "hook_blocked": True,
                    }
        except Exception:  # noqa: BLE001
            logger.debug("PreToolUse hook 链失败(忽略)", exc_info=True)

        # S1 轨迹生产点：执行前落 tool_call_start（工具名），执行后按成败落
        # tool_call_end / tool_call_error（耗时/成败/错误摘要）。
        self._recordToolSpanEvent(tool_name, "tool_call_start", {"tool_name": tool_name})

        started = time.monotonic()
        try:
            result = await self._execute_single_tool_inner(tool_name, params, skip_governance)
        except ToolUnsupportedError as exc:
            # U12：能力未装配/端不支持 → 稳定结构化拒绝（诚实暴露，不伪装成功，
            # 也不以裸异常形态逸出执行边界）。
            result = toolUnsupportedResult(exc.reason, exc.supported)
            recordToolTrace(
                tool_name, params, success=False,
                error=exc.reason,
                duration_ms=(time.monotonic() - started) * 1000,
                layer="executor",
            )
            self._recordToolSpanEvent(tool_name, "tool_call_error", {
                "tool_name": tool_name,
                "success": False,
                "error_message": exc.reason[:TOOL_SPAN_ERROR_CHARS],
                "error_code": TOOL_UNSUPPORTED_CODE,
                "execution_time_ms": round((time.monotonic() - started) * 1000, 2),
            })
            return result
        except Exception as exc:
            recordToolTrace(
                tool_name, params, success=False,
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=(time.monotonic() - started) * 1000,
                layer="executor",
            )
            self._recordToolSpanEvent(tool_name, "tool_call_error", {
                "tool_name": tool_name,
                "success": False,
                "error_message": f"{type(exc).__name__}: {exc}"[:TOOL_SPAN_ERROR_CHARS],
                "execution_time_ms": round((time.monotonic() - started) * 1000, 2),
            })
            raise
        _spanSuccess = self._result_is_success(result)
        self._recordToolSpanEvent(
            tool_name,
            "tool_call_end" if _spanSuccess else "tool_call_error",
            {
                "tool_name": tool_name,
                "success": _spanSuccess,
                "error_message": (
                    str(result.get("error"))[:TOOL_SPAN_ERROR_CHARS]
                    if isinstance(result, dict) else ""
                ),
                "execution_time_ms": round((time.monotonic() - started) * 1000, 2),
            },
        )
        # F-24：工具执行写入 ExecutionMonitor（监控生产者接线，fail-soft）。
        try:
            from neurova.execution_engine.monitor_producer import recordToolExecution

            recordToolExecution(
                tool_name,
                _spanSuccess,
                time.monotonic() - started,
                str(result.get("error"))[:500] if isinstance(result, dict) else "",
            )
        except Exception:  # noqa: BLE001 - 监控旁路不得影响工具结果
            logger.debug("ExecutionMonitor 生产者写入失败（忽略）", exc_info=True)
        recordToolTrace(
            tool_name, params, success=self._result_is_success(result),
            error=(result.get("error") if isinstance(result, dict) else "") or "",
            duration_ms=(time.monotonic() - started) * 1000,
            layer="executor", result=result,
        )

        try:
            from neurova.core.hooks_engine import get_hook_engine

            _notes = []
            _postOutcomes = await asyncio.to_thread(
                get_hook_engine().run,
                "PostToolUse",
                {
                    "tool_name": tool_name,
                    "params": params,
                    "result": result,
                    "session_id": getattr(self._agent, "current_session_id", None),
                },
            )
            for outcome in _postOutcomes:
                if outcome.get("additional_context"):
                    _notes.append(outcome["additional_context"])
            if _notes and isinstance(result, dict):
                result["hook_context"] = "\n".join(_notes)
        except Exception:  # noqa: BLE001
            logger.debug("PostToolUse hook 链失败(忽略)", exc_info=True)
        return result

    async def _execute_single_tool_inner(self, tool_name: str, params: Dict,
                                   skip_governance: bool = False) -> Dict:
        """
        执行单个工具（内部实现，含四级回退链）

        H5 修复: 所有执行路径（builtin/skill/ToolRouter/ToolEngine）统一在
        finally 中调用 on_tool_executed，确保记忆/生命周期钩子不被遗漏。
        Skill 路径可能由 agent_core._on_skill_post_execute 二次触发，此处
        允许重复（记录统计幂等，重复计数优于完全遗漏）。

        Args:
            tool_name: 工具名称
            params: 参数
            skip_governance: 跳过治理预检（仅供审批通过后的重放使用）

        Returns:
            执行结果
        """
        # 时长用单调钟：`time.time()` 在 Windows 上粒度约 15.6ms，进程内快工具整次调用
        # 落在同一个 tick 里，差值恰好 0.0——而轮级累加器仍会记成"本轮测到过"，
        # 于是落库的 execution_time 交出**假的测量值**（判据 >0 于是变成时钟跨不跨界的抽奖）。
        # 本文件其余 `time.time()` 是时间戳用途（过期、TTL），不属这条链，保持不动。
        start = time.perf_counter()
        success = False
        result = None
        tool_source = "unknown"
        try:
            # P1-5：工具参数守卫——
            # 别名归一 + 截断 JSON 配平；修不了的残缺参数拒绝执行并返回
            # 修复建议（is_policy_denial 识别 param_guard 键，不计工具故障）。
            # 默认未装配 = get_param_guard() None = 原样透传（零行为变化）。
            from neurova.security.tool_param_guard import get_param_guard

            _guard = get_param_guard()
            if _guard is not None:
                _schema = self._builtin_param_names(tool_name)
                params, _guard_rejection = _guard.guard(tool_name, params, schema=_schema)
                if _guard_rejection is not None:
                    result = _guard_rejection
                    return result

            # 工具链升级 T2：schema 约束的后置等价——执行前参数校验，失败拒执行、
            # 逐字段错误回传 LLM 自纠（与 loops/base.py 解析失败同错误通道）。
            from neurova.security.tool_arg_validator import validation_enabled, validate_tool_args

            if validation_enabled():
                params, _arg_errors = validate_tool_args(tool_name, params)
                if _arg_errors:
                    result = {
                        "success": False,
                        "error": "参数校验未通过: " + "; ".join(_arg_errors),
                        "param_errors": _arg_errors,
                    }
                    return result

            # 工具链升级 T5：日期臆造防线（默认关，NEUROVA_ARG_GROUNDING=1 开启；
            # 生效开关=schema format 标记，见 arg_grounding 模块 docstring）
            from neurova.security.arg_grounding import (
                find_ungrounded_date_fields,
                get_conversation_source,
                grounding_enabled,
            )
            from neurova.security.tool_arg_validator import get_tool_arg_schema

            if grounding_enabled():
                _g_schema = get_tool_arg_schema(tool_name)
                if _g_schema is not None:
                    _ungrounded = find_ungrounded_date_fields(
                        _g_schema, params, get_conversation_source())
                    if _ungrounded:
                        result = {
                            "success": False,
                            "error": "参数落地校验未通过: " + "; ".join(_ungrounded),
                            "validation": {"ungrounded": _ungrounded},
                        }
                        return result

            # U17：不可信会话（分享/来宾）凭据隔离——置于治理/审批/动态干预
            # 之前，先于一切弹卡与凭据触碰；审批重放（skip_governance）与
            # 持久授权同样不得绕过。
            if tool_name in _CREDENTIAL_GATED_TOOLS and untrustedSessionContext(
                    self._agent_identity()[0]):
                result = toolUntrustedSessionResult(tool_name)
                return result

            # 方案 P0-1.5: 统一治理预检 —— DENY 拦截、SANDBOX 隔离执行、
            # ASK 待确认；ALLOW / 无裁决内容返回 None 放行。
            # E3（P2）：MCP 工具持久授权命中 → 免审批直达（等价审批重放的
            # skip_governance 语义；授权由审批流 remember 批准时铸造）。
            if not skip_governance:
                try:
                    from neurova.security.mcp_grants import get_tool_grant_store, parse_mcp_tool_name

                    mcp_parts = parse_mcp_tool_name(tool_name)
                    if mcp_parts and get_tool_grant_store().has_grant(*mcp_parts):
                        skip_governance = True
                        logger.debug("MCP 工具 %s 命中持久授权，跳过治理预检", tool_name)
                except Exception as _grant_err:
                    logger.debug("授权检查跳过: %s", _grant_err)

            # 审计 A5：单调守卫恒开——skip_governance（审批重放/持久授权）
            # 只豁免内容裁决链，不得连守卫一起跳过。重放时 metadata 里的
            # params 可被同机写权限篡改，守卫是借人工批准执行任意参数的
            # 最后一道闸。（正常路径 evaluate_tool_call 内亦会跑守卫，
            # 谓词语义幂等，双跑无害。）
            from neurova.security.monotonic_guard import get_monotonic_guards

            _guard_outcome = get_monotonic_guards().check_all(
                tool_name, params, self._agent_identity()[0]
            )
            if _guard_outcome is not None:
                return (result := {
                    "success": False,
                    "error": f"单调守卫拦截: {_guard_outcome.message}",
                    "governance": {
                        "decision": "deny",
                        "reasons": [_guard_outcome.message],
                        "source": "monotonic_guard",
                        "severity": "none",
                        "finding_count": 1,
                    },
                })

            precheck = (None if skip_governance
                        else await self._governance_precheck(tool_name, params))
            if precheck is not None:
                result = precheck
                return result

            # U6：动态干预审计注册表（治理预检后、执行前）——命中转审批链
            # （待审批 / 阻塞等待 / 带外重放全走既有审批通路）。
            if not skip_governance:
                intervention = await self._dynamicInterventionCheck(tool_name, params)
                if intervention is not None:
                    result = intervention
                    return result

            # U4：派发前最后一刻授权复验（审批重放/持久授权路径）——
            # 当前执行入参与已批准对象不一致 → 转回审批队列并审计，不执行。
            if skip_governance:
                recheck = await self._final_dispatch_recheck(tool_name, params)
                if recheck is not None:
                    result = recheck
                    return result

            # V3 调控门（治理预检后、执行前）：开关开时（治理设置 metacog_gate_enabled
            # 或 env，见 _metacog_gate_check），命中活跃 avoid_tool 教训的工具返回结构化
            # 拦截建议（fail-open，默认关）。
            advisory = self._metacog_gate_check(tool_name)
            if advisory is not None:
                return (result := {
                    "success": False,
                    "error": f"工具 {tool_name} 被元认知调控门拦截: {advisory.get('finding', '')}",
                    "metacog_advisory": advisory,
                })

            # P1-2：per-tool 超时 + 超时转后台（单一咽喉点覆盖全部执行路径——
            # loop 原生/文本兜底/肌肉记忆自动执行最终都汇到这里）。
            # U7：超时值单源解析——优先 schema runtime 声明（执行体钳制），
            # 未声明回落既有 per-tool 超时表。

            # 审批重放/持久授权（skip_governance=True）旁路桌面运行门，避免审核模式
            # 批准后重放再次触发审批成死循环。
            from neurova.computer_use.runtime_policy import reset_gate_bypass, set_gate_bypass

            _bypass_tok = set_gate_bypass(skip_governance)
            try:
                with self._sandbox_scope(tool_name, skip_governance, params):
                    if tool_name in TOOL_PARK_TOOLS and tool_park.toolParkEnabled():
                        # U8：ssh/exec 类长命令走 park 面——超软阈值转后台继续，
                        # 返回 park 信封；结果经 park_id REST 轮询幂等取回。
                        core_out = await self._parkedToolExecution(tool_name, params)
                    else:
                        core_out = await self.tool_coordinator.run_with_timeout(
                            tool_name,
                            self._execute_tool_core(tool_name, params),
                            timeout=self._resolveToolTimeoutSeconds(tool_name),
                        )
            finally:
                reset_gate_bypass(_bypass_tok)
            if isinstance(core_out, dict) and core_out.get("parked"):
                result = core_out
                success = False  # 未完成（park 后台继续）；结果经 park_id 轮询取回
                tool_source = "park"
                return result
            if isinstance(core_out, dict) and core_out.get("status") == "background":
                result = core_out
                success = False  # 未完成（后台继续）；结果经 pending hints 注入下一轮
                tool_source = "background"
                return result
            result, success, tool_source = core_out
            # P1-6：大输出落盘为引用——装配在 api/app.py lifespan（W1-4），
            # env NEUROVA_TOOL_OUTPUT_REF=0 逃生；未装配时 maybe_output_ref 恒透传。
            # 装配恒透传；写盘失败诚实降级原样返回（宁可膨胀不丢输出）。
            # 成败判据由本处传入（`_result_is_success` 是全仓唯一判据）：
            # **失败结果不折叠**——它的正文（error/stderr/exit_code）就是模型
            # 自我纠正所需的诊断，折叠成引用即诊断蒸发；体量折叠由回环处的
            # `apply_offload_policy` 单源承担。
            from neurova.agent.tool_output_ref import maybe_output_ref
            from neurova.builtin_tools import get_builtin_tool_result_budget

            result = maybe_output_ref(
                tool_name, result, getattr(self._agent, "workspace_path", None),
                success=success,
                # P1-1 逐工具预算：schema 声明 result_budget_chars 的工具按声明值，
                # 未声明传 None → maybe_output_ref 用装配时的全局阈值
                max_chars=get_builtin_tool_result_budget(tool_name),
            )
            # P2-10：PostToolUseFailure 钩子（默认关，NEUROVA_TOOL_FAILURE_HOOKS=1
            # 开）——工具失败后触发；外部脚本自担副作用（告警/归集），
            # 只读面，不改变结果。
            if not success:
                try:
                    from neurova.core.hooks_engine import runPostToolUseFailureHooks
                    from neurova.core.turn_context import get_turn_session_id

                    await asyncio.to_thread(
                        runPostToolUseFailureHooks,
                        {
                            "tool_name": tool_name,
                            "error": (
                                str(result.get("error"))[:500]
                                if isinstance(result, dict) else ""
                            ),
                            "session_id": get_turn_session_id(),
                        },
                    )
                except Exception as failure_hook_err:
                    logger.debug("PostToolUseFailure 钩子跳过: %s", failure_hook_err)
            return result
        finally:
            # H5: 所有路径统一触发 on_tool_executed（成功/失败均触发）
            elapsed = time.perf_counter() - start
            # 工单 009：elapsed 此前只喂钩子，"经验落库的 execution_time"没有来源
            # （生产库 103 行 nonNULL 0/103）。咽喉是唯一知道真实耗时的地方，
            # 故在此累加到轮级聚合，由 post-chat 读走。
            try:
                from neurova.core.turn_context import add_turn_tool_elapsed

                add_turn_tool_elapsed(elapsed)
            except Exception:  # noqa: BLE001 - 聚合失败不影响工具结果
                logger.debug("轮级工具耗时聚合跳过", exc_info=True)
            try:
                from neurova.skills.creation_governance import record_tool_execution

                record_tool_execution(tool_name, params, success, result)
            except Exception:
                # P2-10（全库断点审计 2026-11-12）：证据落账与反馈链拆开兜——
                # 原同一 try 包两件事，落账抛异常（如 deepcopy 失败）时
                # on_tool_executed（进化权重/元认知事件/指标/能力缺口单一咽喉）
                # 整体跳过，与 H5"所有路径统一触发"自相矛盾。各记各的堆栈。
                logger.exception("record_tool_execution 证据落账失败: %s", tool_name)
            try:
                self.on_tool_executed(
                    tool_name=tool_name,
                    params=params,
                    user_input=getattr(self._agent, "_current_user_input", ""),
                    success=success,
                    tool_source=tool_source,
                    execution_time=elapsed,
                    result=result if isinstance(result, dict) else None,
                )
            except Exception:
                # 不让钩子异常吞掉工具执行结果，但必须记录堆栈
                logger.exception("on_tool_executed 钩子失败: %s", tool_name)

    async def _execute_tool_core(self, tool_name: str, params: Dict) -> tuple:
        """执行核心链（P1-2 抽取）：workflow_agent → workflow:{id} → builtin →
        skill → router → unknown。返回 (result, success, tool_source)。

        这里没有"内层 ToolEngine"那一档：它的注册面在全仓无任何写入者（唯一写入者是
        `ExecutionEngine.register_tool()`，零消费者），故恒抛"未注册"再落回后序分支——
        已随 §6-298 拆掉。真在跑 MCP 的是第 4 档 `tool_layers.tool_router`。
        """
        success = False
        result = None
        tool_source = "unknown"

        # 遗留③a：工作流 Agent 派发（P2-4.2 闭环——chat 工具调用直达已发布工作流）
        if tool_name == "run_workflow_agent":
            tool_source = "workflow_agent"
            result = await self._execute_workflow_agent_tool(params)
            success = self._result_is_success(result)
            return result, success, tool_source

        # P1-3：workflow_as_tool——workflow:{id} 命名空间直达已发布工作流
        # （输入校验来自工作流 start 节点 DAG 声明；属主身份透传）
        if tool_name.startswith("workflow:"):
            tool_source = "workflow_tool"
            try:
                from neurova.collaboration.neurflow.workflow_as_tool import (
                    execute_workflow_as_tool,
                    split_workflow_tool_name,
                )

                wf_id = split_workflow_tool_name(tool_name)
                outcome = await execute_workflow_as_tool(
                    wf_id, dict(params or {}), user_id=self._agent_identity()[0] or None
                )
            except Exception as e:
                outcome = {"success": False, "error": f"workflow 工具执行异常: {e}"}
            success = self._result_is_success(outcome)
            return outcome, success, tool_source

        # 内置工具：以 builtin_tools.py 的注册表为单一事实源动态判断，
        # 避免硬编码白名单与 ToolRouter/实际注册不一致（P2-#13）。
        if self._get_builtin_tool_params(tool_name) is not None:
            tool_source = "builtin"
            result = await self._execute_builtin_tool(tool_name, params)
            success = self._result_is_success(result)
            return result, success, tool_source

        # Skill 工具
        if self._skill_registry and self._skill_registry.has_skill(tool_name):
            tool_source = "skill_system"
            # 隔离注入：身份并入 params（服务端赋值优先，防 LLM 参数伪造）
            _caller_id = str(self._agent_identity()[0] or "")
            identity_params = {"_caller_user_id": _caller_id}
            # 部门上下文（specs/2026-11-07 批 C）：说话人部门根/缺省分类随身份注入，
            # kb_builder 等落库技能据此把条目落对租户与业务分类
            dept = self._callerDepartment(_caller_id)
            if dept:
                identity_params["_caller_tenant_id"] = str(dept.get("tenant_id") or "default")
                if dept.get("default_category"):
                    identity_params["_caller_default_category"] = str(dept["default_category"])
            result = await self.execute_skill_tool(
                tool_name,
                {**(params or {}), **identity_params},
                {"user_id": _caller_id},
            )
            success = self._result_is_success(result)
            return result, success, tool_source

        # 通过工具路由器
        if self.tool_router:
            try:
                tool_source = "tool_router"
                # P0-3：请求级身份穿透到 MCP 防火墙（多用户共享连接，
                # 裁决必须按发起请求的用户）
                result = await self.tool_router.route(
                    tool_name,
                    params,
                    user_id=self._agent_identity()[0] or None,
                )
                success = self._result_is_success(result)
                return result, success, tool_source
            except Exception as e:
                logger.debug("工具路由器执行失败: %s", e)

        # U12：未知工具 = 端不支持该工具名 → 结构化拒绝（supported=内置工具面）
        return toolUnsupportedResult(
            f"未知工具: {tool_name}", supported=sorted(self._builtin_dispatch)
        ), success, tool_source

    def _builtin_param_names(self, tool_name: str) -> Optional[set]:
        """内置工具规范参数名集合（参数守卫 schema 感知档的数据源）。

        以 builtin_tools.py 注册表为单一事实源；非内置工具返回 None
        （守卫降级只用无歧义别名档）。
        """
        try:
            from neurova.builtin_tools import get_builtin_tool_params

            schema_obj = get_builtin_tool_params(tool_name)
            if isinstance(schema_obj, dict):
                props = (schema_obj.get("parameters") or {}).get("properties")
                if isinstance(props, dict):
                    return set(props)
        except Exception:  # noqa: BLE001 - schema 查询失败降级，不阻断执行
            pass
        return None

    # ── U6 动态干预审计注册表 + U4 派发前最后一刻授权复验 ──────────────



    async def _execute_builtin_tool(self, tool_name: str, params: Dict) -> Dict:
        """执行内置工具(分派表驱动,见 _builtin_dispatch 注释)"""
        method_name = self._builtin_dispatch.get(tool_name)
        if method_name is None:
            # U12：分派表缺项 = 端不支持（schema/分派不变量测试堵漏前的诚实拒绝）
            return toolUnsupportedResult(
                f"未知内置工具: {tool_name}", supported=sorted(self._builtin_dispatch)
            )
        _build_gate = self._buildGateGuard(tool_name, params)
        if _build_gate is not None:
            return _build_gate
        # 三层隔离:browser_* 路径注入请求级 userId 到 ContextVar,
        # 让 BrowserManager(单例)能按 user 池化 camofox 后端,避免 _tabs/_active_target_id 跨用户污染。
        if tool_name.startswith("browser_"):
            self._inject_browser_identity()
            # R3-4 附身授权门：browser_* 若将走携带登录态的 camofox profile，
            # 需用户显式授权（fail-closed，无 grant 不触达后端）。
            _refusal = self._profile_grant_gate(tool_name)
            if _refusal is not None:
                return _refusal
        # R1-3：computer/browser 工具执行前归一化（button 词表/数值强转/未知键拒绝）
        if tool_name in COMPUTER_USE_TOOLS:
            try:
                params = normalize_computer_params(tool_name, params)
            except ValueError as e:
                # U12：端不支持该输入域 → 结构化拒绝（supported=该工具放行参数表）
                return toolUnsupportedResult(
                    f"参数非法: {e}",
                    supported=sorted(_COMPUTER_TOOL_PARAM_KEYS.get(tool_name) or ()),
                )
        # RA-4：暂停位统一咽喉（观察类照常；变更类含 shell/SSH/设备桥拒新调用）
        if tool_name.startswith(("computer_", "device_")):
            _pauseRefusal = self._desktopPauseGate(tool_name)
            if _pauseRefusal is not None:
                if tool_name.startswith("computer_"):
                    await self._emit_computer_event(tool_name, params, _pauseRefusal)
                return _pauseRefusal
            # RA-3：控制模式三态闸（默认 operate 等价现状；到期自动降档）
            _modeRefusal = self._controlModeGate(tool_name)
            if _modeRefusal is not None:
                if tool_name.startswith("computer_"):
                    await self._emit_computer_event(tool_name, params, _modeRefusal)
                return _modeRefusal
        # A2/A3：computer_fast 走共享授权器 gateFastPlan（模式门+整批校验+最严策略+风险路由，
        # 同一门位不先走通用单工具门）；通过与其它 computer_* 统一在分发前绑定请求级授权槽。
        _fastAuth = None
        if tool_name == "computer_fast":
            from neurova.computer_use import desktop_authorizer

            _fastAuth, _rt = desktop_authorizer.gateFastPlan(self, tool_name, params)
            if _rt is not None:
                await self._emit_computer_event(tool_name, params, _rt)
                return _rt
        # 桌面运行权限档（full/sandbox/review/auto）：computer_* 变更动作按档决定
        # 本机执行 / 进沙箱 / 先审批；只读与 full 档直接放行（现状零回归）。
        elif tool_name.startswith("computer_"):
            _rt = self._desktop_runtime_gate(tool_name, params)
            if _rt is not None:
                # 增强②：门控拒绝也广播 computer_action——面板看得见"为什么没动"
                # （与帧权威 stale_frame 拒绝同一面；模型侧仍以返回值为准）。
                await self._emit_computer_event(tool_name, params, _rt)
                return _rt
        # R3-4 桌面动作审计：分发咽喉点单写（本地/远程会话平面/MCP 导出三
        # 入口都收口到这里， §3）。
        if tool_name in COMPUTER_USE_TOOLS or tool_name.startswith("browser_"):
            import time as _t

            # P2-5 前台输入租约：跨会话互斥（它 session 正在注入前台输入 → 拒）
            # §3.3-2：远程隔离平面不占本机前台租约（来宾会话互不抢本机输入设备）
            lease_token = None
            if tool_name.startswith("computer_"):
                from neurova.computer_use import foregroundDesktopTools, get_active_remote_desktop

                if tool_name in foregroundDesktopTools() and get_active_remote_desktop() is None:
                    lease_token = self._acquireForegroundLease()
                    if lease_token is None:
                        # 增强②：互斥拒绝同样广播面板（CONTROLLER_BUSY 可见）
                        busy_refusal = self._gate_refusal(
                            tool_name,
                            "controller_busy",
                            "另一会话正在操控前台输入（鼠标/键盘全局单例）——请等待其完成，或改走隔离会话（沙箱/远程平面）",
                        )
                        await self._emit_computer_event(tool_name, params, busy_refusal)
                        return busy_refusal
            _t0 = _t.time()
            _fastAuthTok = None
            if _fastAuth is not None:
                from neurova.computer_use import desktop_authorizer as _da

                _fastAuthTok = _da.bindPlanAuthorization(_fastAuth)
            _takeoverCtx = None
            try:
                from contextlib import nullcontext
                from neurova.computer_use import (
                    foregroundDesktopTools,
                    get_active_remote_desktop,
                    physical_takeover,
                )

                if (
                    (tool_name in foregroundDesktopTools() or tool_name == "computer_fast")
                    and get_active_remote_desktop() is None
                ):
                    try:
                        from neurova.auth.user_group_model import currentUserTenantId

                        _takeoverTenant = str(currentUserTenantId() or "")
                    except Exception:  # noqa: BLE001
                        _takeoverTenant = ""
                    _takeoverSession = str(
                        self._somSessionKey() if hasattr(self, "_somSessionKey") else ""
                    )
                    _takeoverCtx = physical_takeover.monitorAction(
                        _takeoverTenant, _takeoverSession
                    )
                else:
                    _takeoverCtx = nullcontext(False)
            except Exception:  # noqa: BLE001 - 接管监视器装配失败不阻断主执行
                _takeoverCtx = None
            try:
                if _takeoverCtx is not None:
                    with _takeoverCtx:
                        result = await getattr(self, method_name)(params)
                else:
                    result = await getattr(self, method_name)(params)
            except Exception:
                self._record_desktop_audit(tool_name, params, {"success": False}, (_t.time() - _t0) * 1000)
                raise
            finally:
                self._releaseForegroundLease(lease_token)
                if _fastAuthTok is not None:
                    _da.resetPlanAuthorization(_fastAuthTok)
            self._record_desktop_audit(tool_name, params, result, (_t.time() - _t0) * 1000)
            return result
        # 设备桥治理咽喉（2026-11-23 计划卡 B4/B5）：熔断 → 风险分级 → 审批扣住；
        # 执行后落设备审计（desktop_audit + 蜂群 run 上下文时 H-4 device_action）。
        if tool_name.startswith("device_"):
            import time as _dt

            from neurova.device_bridge.governance import auditDeviceAction
            from neurova.device_bridge.governance import enforce_approval_gate

            identityUser, identityAgent = self._agent_identity()
            deviceSessionId = getattr(self._agent, "current_session_id", None)
            gate = await enforce_approval_gate(
                tool_name, params,
                agent_id=identityAgent or "", user_id=identityUser or "",
                session_id=deviceSessionId or "")
            if gate is not None:
                return gate
            _deviceT0 = _dt.time()
            deviceResult = await getattr(self, method_name)(params)
            auditDeviceAction(
                tool_name, params, deviceResult, (_dt.time() - _deviceT0) * 1000.0,
                user_id=identityUser or "", agent_id=identityAgent or "",
                session_id=deviceSessionId or "")
            return deviceResult
        return await getattr(self, method_name)(params)




    # ── 蜂群工具（SwarmManager 深度模块的薄封装） ────────────────

    # ── S10：固定团队开放给主 agent（list_teams / dispatch_team / propose_team）──

    # ── S13：项目/团队/群聊 agent 工具面 ──────────────────────────────
    # 项目数据单源 = collaboration_isolation（projects_api 同源，不另建存储）；
    # 房间 = project_id 等式（RoomStore/RoomBus 复用），创建即建房间零接线。
    # 治理：名称/描述/发言过 context_firewall（发现而不裁决）；人类成员与可见性
    # 放宽走审批链 L1（影响人必须过人，未批准不生效）；对外公开（L2）不开放给
    # agent；room_post 治理限频防刷屏。全部工具经执行咽喉（治理三明治+台账）。
















    # ── 常规 Agent 工具：网页抓取 / 计算 / 时间（标配）──


    # ── P1-1 深度研究采集器（复用搜索/抓取，工具内零 LLM 调用）──













    # ── 常规 Agent 工具：文件枚举 / 内容搜索（对标 Glob/Grep）──
    # 安全设计：path 参数会进入治理预检（_governance_precheck 扫描 path），
    # 但 pattern 不会；因此此处额外做路径规范化 + 拒绝 .. 段 + 结果约束在
    # 基准目录内，防止 glob/walk 经 ../ 或符号链接逃逸出预期目录。




































    # ── ref 一等寻址执行体（T-08）：参数面只有 ref/generation，没有 selector（D-2）──

    # ── Web Reach 平台直达（youtube/bilibili/rss/v2ex/social，共用分发）──


    # ── 语音工具执行体（修复漂移：schema 早已注册但分派链缺失）──
