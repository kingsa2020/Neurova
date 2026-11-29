"""
SwarmManager — 蜂群编排核心（主 Agent 动态派生子 Agent）

主 Agent 在对话/工作流中通过 spawn 工具动态派生子 Agent
执行子任务，可并行（多次调用）、可后台（background=True）。

输出回流三通道：
1. 直传（主通道）：最终报告作为工具结果返回主 Agent，同时经 SessionSyncManager
   广播 SUBAGENT_STARTED / SUBAGENT_CHUNK / SUBAGENT_COMPLETED 到聊天会话
   （前端子 Agent 对话小窗的数据源）
2. 池归档（辅助通道）：报告归档进发起者 Agent 的上下文池（EXPERIENCE 源），
   供后续轮次语义召回（活水）
3. 终态回灌（对话侧通道）：终态（完成/失败/超时/取消）以**信封**投递发起者会话的
   AgentMailbox，由 agent loop 在工具轮间隙以 user 角色排空注入——后台派生的
   唯一回传通道。投递绑在**子任务终态**，不绑在 spawn() 返回处：后台那一刻还没有
   任何终态可投。仅 chat 来源（workflow 的报告交给引擎 output）。

旁路两条出口（邮箱、上下文池归档）投**同一份** `_uplinkEnvelope()` 投影：只带关键
信息与 transcript 指针，不搬正文、也不按字面量截断。主 Agent 要看详情，凭指针经
`recall_history(agent_id, session_id)` 下钻到记录该子任务全过程的会话 json；报告
全文由主链路（工具返回值 `to_dict()` 的 `report` 键）同轮送达。

设计约束（AGENTS.md）：
- 深模块：延迟导入 Agent 注册中心（neurova.api.endpoints），避免循环依赖
- 子 Agent 故障隔离：异常捕获为失败结果，不向上抛
- 单例生命周期: get_swarm_manager() / reset_swarm_manager()
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from neurova.agent.acceptance_gate import runAcceptanceLoop
from neurova.agent.candidate_merge import CandidateMergeBoard
from neurova.agent.context_firewall import buildDataFence
from neurova.agent.review_gate import runReviewLoop
from neurova.agent.task_unit import parseTaskUnit, renderTaskUnitPrompt
from neurova.core.lazy_singleton import lazySingleton
from neurova.core.tenant_scope import resolve_tenant
from neurova.core.trace_context import get_trace_id
from neurova.agent.swarm_support import (
    RUN_STATUS_TRANSITIONS,
    SUBAGENT_ACTIVE_STATUSES,
    SUBAGENT_COMPLETED,
    SUBAGENT_FAILED,
    SUBAGENT_FINISHED_STATUSES,
    SUBAGENT_IN_REVIEW,
    SUBAGENT_PENDING,
    SUBAGENT_RUNNING,
    SUBAGENT_STATUSES,
    IllegalRunStatusTransition,
    SubAgentRun,
    buildRunLineage,
    reconcileSwarmRunsAtStartup,
    replayRunTailStatus,
    requiresReviewConfirmation,
    transitionRun,
)
from neurova.agent.swarm_runtime import (
    AUTO_BACKGROUND_ENV,
    EVENT_ERROR_SUMMARY_CHARS,
    EVENT_TASK_SUMMARY_CHARS,
    MERGE_APPROVAL_LEVEL_ENV,
    STALL_FIRST_REMINDER_DEFAULT_S,
    STALL_FIRST_REMINDER_ENV,
    STALL_REMINDER_CAP_DEFAULT_S,
    STALL_REMINDER_CAP_ENV,
    SUBAGENT_BUDGET_ENV,
    SUBAGENT_CONTEXT_SOFT_TARGET_TOKENS,
    SUBAGENT_CAUSE_CANCELLED,
    SUBAGENT_CAUSE_TIMEOUT,
    StreamEmitter,
    TEAM_DUTY_PROMPT_MAX_CHARS,
    _deliveryLedger,
    _eventStore,
    _handoffTokenCap,
    _mailOutbox,
    _receiptConnection,
    _receiptRejection,
    _runQueue,
    _settingsDefaultSubagentDepth,
    composeTeamDutyTask,
    computeSubagentToolAllowlist,
    currentSubagentId,
    current_subagent_depth,
    getSwarmEventStore,
    mcpBorrowedToolNames,
    memberChatScope,
    pruneSwarmEventStoreOnce,
    redeliverOutboxIntent,
    registerSwarmEventPruneJob,
    resetCurrentSubagentId,
    reset_subagent_depth,
    setCurrentSubagentId,
    set_subagent_depth,
)
from neurova.agent.swarm_lifecycle import SwarmLifecycleMixin
from neurova.agent.swarm_team_dispatch import SwarmTeamDispatchMixin
from neurova.agent.swarm_candidates import SwarmCandidatesMixin
from neurova.agent.swarm_dependencies import SwarmDependenciesMixin
from neurova.agent.swarm_run_control import SwarmRunControlMixin
from neurova.agent.swarm_governance import SwarmGovernanceMixin
from neurova.agent.swarm_execution import SwarmExecutionMixin
from neurova.agent.swarm_delivery import SwarmDeliveryMixin

logger = logging.getLogger(__name__)


class SwarmManager(
    SwarmLifecycleMixin,
    SwarmTeamDispatchMixin,
    SwarmCandidatesMixin,
    SwarmDependenciesMixin,
    SwarmRunControlMixin,
    SwarmGovernanceMixin,
    SwarmExecutionMixin,
    SwarmDeliveryMixin,
):
    """蜂群管理器：派生、执行、事件广播、结果回流

 spawn 三明治治理——LLM 自主繁殖子 agent 时
    "提示词约束必然被忽略"，由数据层硬拒绝兜底：
    - 常量硬限：MAX_ACTIVE_CHILDREN / MAX_TASK_CHARS（本类属性，数据层
      消费方不可绕过）
    - 结构化拒绝：spawn() 返回 {rejected: True, rejection: {code, message}}，
      is_policy_denial 识别 swarm_rejection 标记（决策非故障，不计熔断）
    - 配额闭环：返回值带 active_children / limit；工具描述内嵌配额纪律
      （builtin_tools.py spawn_subagent schema，第三层提示词纪律）
    """

    MAX_FINISHED_RUNS = 500

    MAX_ACTIVE_CHILDREN = 5

    MAX_TASK_CHARS = 8000

    MAX_SUBAGENT_DEPTH = _settingsDefaultSubagentDepth()

    MAX_CONCURRENT_PER_MODEL = int(os.environ.get("NEUROVA_SWARM_MAX_CONCURRENT_PER_MODEL", "0") or 0)

    MIN_SPAWN_INTERVAL_MS = int(os.environ.get("NEUROVA_SWARM_MIN_SPAWN_INTERVAL_MS", "0") or 0)

    LINEAGE_WALK_LIMIT = 16

    def __init__(self):
        self._runs: Dict[str, SubAgentRun] = {}
        self._tasks: Dict[str, asyncio.Task] = {}
        self._model_active: Dict[str, int] = {}  # 每模型并发子 Agent 计数（自持，不与共享限流器双计）
        self._last_dispatch_ts: float = 0.0       # 上次通过治理闸的派生时刻（monotonic，错峰用）
        # P1-4（评测报告 G-4）：依赖未就绪的派生请求（subagent_id → 启动信息）。
        # 不占派生槽、不入 _runs；依赖终态结算时放行或判失败。status() 可查。
        self._blocked: Dict[str, Dict[str, Any]] = {}
        self._blockedRetryHandles: Dict[str, asyncio.Handle] = {}
        # S4 结果候选板：member 结果先落候选（submitted），主侧 CAS 合入；
        # 冲突保留升级。M7（拍板乙）：NEUROVA_SWARM_CANDIDATE_DB 开启时整板落
        # SQLite（候选含正文与集成版本跨进程/重启可见，多副本 CAS 判定权随库）；
        # 缺省内存形态（单进程语义不变，测试零串扰）。
        candidateDb = (os.environ.get("NEUROVA_SWARM_CANDIDATE_DB") or "").strip()
        if candidateDb:
            from pathlib import Path as _Path

            from neurova.core.data_root import dataPath

            dbPath = (candidateDb if candidateDb.lower() not in ("1", "true", "on")
                      else str(_Path(dataPath("swarm_runs")) / "candidate_board.db"))
            self._candidates = CandidateMergeBoard(db_path=dbPath)
        else:
            self._candidates = CandidateMergeBoard()
        # B3：外部编码代理成员的适配器登记（subagent_id → (adapter, spawnLoop)）。
        # cancelRun 据此把叫停传导进外部代理进程（adapter.cancel → executor.cancel
        # → ACP session/cancel）；run 到终态即摘除。spawnLoop 是派生时的事件循环，
        # 供无循环的调用线程经 run_coroutine_threadsafe 投递取消协程。
        self._externalAdapters: Dict[str, tuple] = {}
        # P1 移交清偿：run 终态后释放外部适配器的后台任务强引用集（防 GC 吞任务）。
        self._adapterCloseTasks: set = set()
        self._lock = threading.RLock()
        # A5 终态助推账本：_nextSweepDue=下次助推扫掠到期时刻（epoch 秒，0=无待跑）；
        # _settleBoostJobRegistered 防重复注册 60s 轻量 job（开关开才注册）。
        self._nextSweepDue = 0.0
        self._settleBoostJobRegistered = False
        # A5：自动结算开启时才挂定时 sweep（默认关——不拉起调度器，测试零污染）。
        # 每小时一轮；管理面也可直接调 settleIdleRuns() 手动触发。
        try:
            from neurova.agent.run_settlement import readSettleSettings

            if readSettleSettings()[0]:
                from neurova.agent.scheduler import get_scheduler

                get_scheduler().addSystemJob(
                    self.settleIdleRuns, "swarm_run_settlement_sweep", 3600)
        except Exception as initError:  # noqa: BLE001 - 注册失败不阻断编排
            logger.debug("Swarm: 结算 job 注册失败: %s", initError)

    async def spawn(
        self,
        task: str,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
        background: bool = False,
        origin: str = "chat",
        stream: bool = True,
        initiator_agent: Optional[Any] = None,
        node_id: Optional[str] = None,
        execution_id: Optional[str] = None,
        subagent_type: str = "general",
        task_unit: Optional[dict] = None,
        reuse_member_session_id: Optional[str] = None,
        resumed_from: Optional[str] = None,
        room_id: Optional[str] = None,
        project_id: Optional[str] = None,
        team_id: Optional[str] = None,
        team_role: Optional[str] = None,
        teamMemberOverride: Optional[dict] = None,
        runtimeBudgetSec: Optional[float] = None,
    ) -> Dict[str, Any]:
        """派生子 Agent 执行任务

        Args:
            task: 交给子 Agent 的完整任务描述
            agent_id: 目标子 Agent ID；None 用 default；不存在回退 default
            session_id: 聊天会话 ID（事件广播目标；None 则不广播）
            background: True 后台执行（立即返回 subagent_id）
            origin: 来源（chat | workflow | team_dispatch | room_collab），用于事件追踪
            stream: True 时子 Agent 的 content/reasoning 逐 chunk 广播
            initiator_agent: 发起者 Agent 实例（用于结果归档进其上下文池）
            node_id / execution_id: workflow 来源时的定位信息
            reuse_member_session_id: 复用既有 member 会话键（续跑用——子 Agent
                的历史由既有会话恢复机制带回）；None 新建
            resumed_from: 被续跑的 subagent_id（溯源读数；空 = 全新派生）
            room_id: S9 关联协作房间（=协作 project_id）——审批/升级/候选事件投递
                到该房间（人在环闭环），member 记忆按 room:<room_id> 作用域共享
            project_id: S12 run→project 归属标（落台账 project_id 列，项目档案按
                此聚合）；缺省取 room_id（房间发起的协作按等式自动打标），显式
                传入时优先——主 agent 直发带项目上下文走这一入口
            team_id / team_role: S9 动态组队——按团队名册选人（team_role 复用
                collaboration_template.AgentRole），成员职责 prompt 拼进任务书
            teamMemberOverride: S10 dispatch_team 显式点名成员（跳过按角色/任务
                文本的自动选人——同名角色多名成员时自动选人会歧义）
            runtimeBudgetSec: S10/S11 本 run 的运行窗口覆盖（秒）；None/0 用治理面默认

        Returns:
            前台: {subagent_id, agent_id, agent_name, status, report, duration, ...}
            后台: {subagent_id, agent_id, agent_name, status: "pending", background: True}
        """
        if not task or not str(task).strip():
            return {"error": "task 不能为空"}

        # S9 动态组队：按团队名册选人；选中成员的职责 prompt 拼进任务书角色段
        #（长度校验在拼装之后统一做，职责段一并受 MAX_TASK_CHARS 管辖）。
        # S10：dispatch_team 显式点名成员时跳过自动选人（override 来自名册本身，
        # 职责段已由 dispatchTeam 经 composeTeamDutyTask 拼好，此处不重复注入）。
        if teamMemberOverride is not None:
            teamMember, teamRejection = dict(teamMemberOverride), None
        else:
            teamMember, teamRejection = self._resolveTeamMember(team_id, team_role, str(task))
            if teamRejection is not None:
                return teamRejection
        teamRoleLabel = ""
        if teamMember:
            teamRoleLabel = str(teamMember.get("role") or team_role or "")
            if teamMemberOverride is None:
                task = composeTeamDutyTask(task, teamMember)

        # S12 run→project 归属标：显式 project_id 优先（入口一直发带项目上下文），
        # 否则按 ``room_id = 协作 project_id`` 等式取房间标（入口二房间发起）。
        effectiveProjectId = str(project_id or "").strip() or str(room_id or "").strip()

        # P1-1（评测报告 G-2）：结构化任务单元——解析失败走结构化拒绝（决策非故障）
        try:
            parsedUnit = parseTaskUnit(task_unit)
        except ValueError as exc:
            return self._rejection("TASK_UNIT_INVALID", f"task_unit 非法：{exc}")

        # ── 三明治之数据层结构化拒绝（先于一切派生动作） ──────────
        task = str(task)
        if len(task) > self.MAX_TASK_CHARS:
            return self._rejection(
                "TASK_TOO_LARGE",
                f"task 长度 {len(task)} 超过硬限 {self.MAX_TASK_CHARS}——"
                "请压缩为自包含的子任务描述，不要把对话历史整段塞入",
            )
        child_depth = current_subagent_depth() + 1
        # F5 谱系：member 内递归派生时，当前上下文绑定的就是父 member 的 run id
        #（_run_member 在 chat 前绑定）；顶层派生此处读到空串。spawn 时刻读一次。
        parentSubagentId = currentSubagentId()
        max_depth = self._effective_max_depth()
        if child_depth > max_depth:
            return self._rejection(
                "SUBAGENT_DEPTH_EXCEEDED",
                f"派生深度 {child_depth} 超过上限 {max_depth}——"
                "子 Agent 不得在链上无限嵌套派生；请把子任务拆成并列的兄弟任务，"
                "或由顶层直接派生",
            )

        active_children = self._count_active()
        if active_children >= self.MAX_ACTIVE_CHILDREN:
            # 文案承诺「等待完成」就必须给出上界，否则调用方（LLM）只能无限等——
            # K 条里那 5 条卡死件根本不会完成。上界与执行侧取同一份读数，不重抄数字。
            return self._rejection(
                "MAX_ACTIVE_CHILDREN",
                f"运行中的子 Agent 已达硬限 {self.MAX_ACTIVE_CHILDREN}——"
                f"每条子任务最长 {self._effectiveRuntimeBudget():g}s 内必落终态"
                "（完成/失败/超时/取消都收尾并释放槽位），"
                "请用 subagent_status 查询后再派生",
                active_children=active_children,
            )

        # 外部编码代理（名册 executor 成员）：显式 agent_id 点名优先，
        # 其次团队自动选人命中的成员；两处都未命中 executor 才走内置解析。
        externalAdapter, externalError, externalId = None, None, ""
        for externalCandidate in (agent_id, str((teamMember or {}).get("user_id") or "")):
            if not externalCandidate:
                continue
            externalAdapter, externalError = self._resolveExternalMember(externalCandidate, team_id)
            if externalAdapter is not None or externalError:
                externalId = externalCandidate
                break
        if externalError:
            return self._rejection("EXTERNAL_AGENT_UNAVAILABLE", externalError)
        if externalAdapter is not None:
            # chat 兼容适配器直接作为 member 执行体（设计文档 §4.2）
            agent, resolved_id, fallback = externalAdapter, externalId, False
        else:
            agent, resolved_id, fallback = self._resolve_agent(agent_id)
        if agent is None:
            return {"error": f"未找到可用的子 Agent（请求: {agent_id or 'default'}）"}

        model = self._resolve_model_name(agent)
        # D-B：外部成员在 spawn 时刻冻结执行体档案（能力档/工具标识/模型名）
        # ——续跑时与名册现值比较得出切换决策，名册中途改动不再被无感吞掉。
        executorProfile = (
            self._executorProfileFor(externalId, team_id)
            if externalAdapter is not None else None
        )
        rejection = self._resourceRejection(resolved_id, model)
        if rejection is not None:
            return rejection

        if subagent_type not in ("general", "explore"):
            return self._rejection(
                "SUBAGENT_TYPE_UNKNOWN",
                f"未知子代理类型 {subagent_type!r}（可选 general/explore）",
            )
        # P3（蜂群对照 #8）：general 型借用父上下文的 MCP 调用面（spawn 时刻
        # 快照冻结进 run.tool_allowlist）；explore 型不借（只读白名单保持纯内置）。
        toolAllowlist = computeSubagentToolAllowlist(
            subagent_type,
            borrowMcp=mcpBorrowedToolNames() if subagent_type == "general" else frozenset(),
        )

        # P3-4（评测报告 G-13）：数据面围栏——任务文本与不可信槽位做注入特征扫描，
        # 命中只标记与告警（不改写任务文本、不阻断派生主链路，处置权在主代理/用户）
        dataFence = buildDataFence(task, parsedUnit.untrustedPayload if parsedUnit else "")
        if dataFence["hit_count"]:
            logger.warning(
                "Swarm: 数据面围栏命中注入特征 run_task=%r task_hits=%s payload_hits=%s",
                task[:120],
                [(h["pattern"], h["excerpt"]) for h in dataFence["task_hits"]],
                [(h["pattern"], h["excerpt"]) for h in dataFence["payload_hits"]],
            )

        # P1-4（评测报告 G-4）：依赖门控——dependencies 只能指向已存在的 run
        #（结构性防环：run 按创建序存在，后者不可依赖前者之外的 id）。未满足的
        # 依赖 → 登记为 blocked（不占派生槽），终态结算时自动放行或判失败。
        deps = parsedUnit.dependencies if parsedUnit else []
        if deps:
            unknown = [d for d in deps if d not in self._runs]
            if unknown:
                return self._rejection(
                    "DEPENDENCY_UNKNOWN",
                    f"依赖的 subagent_id 不存在（或已逐出）: {unknown}——"
                    "依赖只能指向已派生的子任务，且须在派生时声明",
                )
            if len(set(deps)) != len(deps):
                return self._rejection("DEPENDENCY_DUPLICATED", f"依赖项重复: {deps}")
            # 前置已终态且未验收通过（失败/取消/验收不达标）→ 即时拒绝：
            # 终态结算只发生在终态迁移那一刻，已终结的前置不会再触发结算，
            # 此时登记 blocked 就是永久等待——直接拒绝才诚实（η 门：失败产出不是合格输入）
            failedDeps = [d for d in deps
                          if self._runs[d].status in SUBAGENT_FINISHED_STATUSES
                          and not self._depSatisfied(self._runs[d])]
            if failedDeps:
                return self._rejection(
                    "DEPENDENCY_FAILED",
                    f"依赖的前置未验收通过: {failedDeps}——请修复/重派前置后重新派生本任务",
                )
            unsatisfied = [d for d in deps if not self._depSatisfied(self._runs[d])]
            if unsatisfied:
                blockedId = f"swarm_{uuid.uuid4().hex[:12]}"
                with self._lock:
                    self._blocked[blockedId] = {
                        "subagent_id": blockedId, "task": task, "agent_id": resolved_id,
                        "agent_name": getattr(agent.config, "name", resolved_id) if hasattr(agent, "config") else resolved_id,
                        "session_id": session_id, "origin": origin, "stream": stream,
                        "initiator_agent": initiator_agent, "node_id": node_id,
                        "execution_id": execution_id, "subagent_type": subagent_type,
                        "task_unit": parsedUnit.toDict() if parsedUnit else None,
                        "tool_allowlist": toolAllowlist, "depth": child_depth,
                        "parent_trace_id": get_trace_id() or "",
                        "data_fence": dataFence,
                        "room_id": str(room_id or "").strip(),
                        "project_id": effectiveProjectId,
                        # D-B：外部成员（即使未走团队选人）也保留名册归属——
                        # 续跑/切换按名册现值决策与租户判定都要用它。
                        "team_id": str(team_id or "").strip()
                        if (teamMember or externalAdapter is not None) else "",
                        "team_role": teamRoleLabel,
                        "team_member": dict(teamMember) if teamMember else None,
                        "runtime_budget_sec": max(0.0, float(runtimeBudgetSec or 0.0)),
                        # F5 谱系：父链在 spawn（登记等待）时刻固定，放行时不重读
                        "parent_subagent_id": parentSubagentId,
                        # B3：外部成员适配器随等待件携带——放行时直接续用，
                        # 不再走 _resolve_agent（外部 id 不在 Agent 注册表里）。
                        "external_adapter": externalAdapter,
                        "deps": list(deps), "status": "blocked", "created_at": time.time(),
                    }
                # 依赖门 return 必须在 if unsatisfied: 之内——全部依赖已满足时
                # blockedId 未定义，落到这里就是 UnboundLocalError（根修：只有
                # 真有未满足依赖才走 blocked 登记，否则落到下方正常派生）。
                return {
                    "subagent_id": blockedId, "agent_id": resolved_id,
                    "status": "blocked", "background": True,
                    "dependencies": list(deps), "unsatisfied": unsatisfied,
                    "data_fence": dataFence,
                    "room_id": str(room_id or "").strip(),
                    "project_id": effectiveProjectId,
                    "team_id": str(team_id or "").strip() if teamMember else "",
                    "team_role": teamRoleLabel,
                    "selected_member": teamMember,
                    "hint": "依赖未就绪，已登记等待；依赖验收通过后自动启动（subagent_status 查询）",
                    **self._quota_snapshot(),
                }

        run = SubAgentRun(
            depth=child_depth,
            agent_id=resolved_id,
            agent_name=getattr(agent.config, "name", resolved_id) if hasattr(agent, "config") else resolved_id,
            task=task,
            model=model or "",
            origin=origin,
            session_id=session_id,
            member_session_id=reuse_member_session_id or f"swarm_{uuid.uuid4().hex[:12]}",
            node_id=node_id,
            execution_id=execution_id,
            subagent_type=subagent_type,
            tool_allowlist=toolAllowlist,
            task_unit=parsedUnit.toDict() if parsedUnit else None,
            parent_trace_id=get_trace_id() or "",
            data_fence=dataFence if dataFence["hit_count"] else None,
            resumed_from=resumed_from or "",
            room_id=str(room_id or "").strip(),
            project_id=effectiveProjectId,
            # D-B：外部成员（即使未走团队选人）也保留名册归属——续跑/切换的
            # 决策与租户判定都要用它。
            team_id=str(team_id or "").strip()
            if (teamMember or externalAdapter is not None) else "",
            team_role=teamRoleLabel,
            team_member=dict(teamMember) if teamMember else None,
            runtime_budget_sec=max(0.0, float(runtimeBudgetSec or 0.0)),
            # D-B：spawn 时刻执行体档案快照（外部成员专有；本仓 agent 为 None/""）
            executor_caps_snapshot=dict(executorProfile["caps"]) if executorProfile else None,
            executor_tool=executorProfile["tool"] if executorProfile else "",
            executor_model=model or "",
            # F5 谱系：spawn 时刻单源（租户/父链只在此读一次）
            tenant_id=self._currentTenantId(),
            parent_subagent_id=parentSubagentId,
        )
        # 普通派生与 blocked 放行共用同一原子治理闸；通过后才落 run 账。
        with self._lock:
            rejection = self._tryReserveRun(run)
            if rejection is not None:
                return rejection
            self._registerReservedRun(run, externalAdapter)

        # H-4：派生事实入 run 事件账本（正文不进账本，task 只留摘要）
        self._logRunEvent(run, "spawned", {
            "task": run.task[:EVENT_TASK_SUMMARY_CHARS], "origin": run.origin, "depth": run.depth,
            "subagent_type": run.subagent_type, "model": run.model,
            "parent_trace_id": run.parent_trace_id,
        })
        # B4：与 spawned 事件同点入排队管理面（位次/优先级/修订/取消的读改单源）
        self._registerRunQueue(run)

        if fallback:
            logger.info("Swarm: 请求的 agent_id=%s 不存在，回退到 %s", agent_id, resolved_id)

        quota = self._quota_snapshot()
        if background:
            asyncio_task = asyncio.create_task(
                self._execute(run, agent, initiator_agent, stream)
            )
            # P2-10 修复: 任务完成后移除引用，否则 _tasks 中的 asyncio.Task
            # （含协程栈与结果）随后台派生次数无界累积。
            asyncio_task.add_done_callback(
                lambda _task, _sid=run.subagent_id: self._forget_task(_sid)
            )
            with self._lock:
                self._tasks[run.subagent_id] = asyncio_task
            return {
                "subagent_id": run.subagent_id,
                "agent_id": run.agent_id,
                "agent_name": run.agent_name,
                "member_session_id": run.member_session_id,
                "status": SUBAGENT_PENDING,
                "background": True,
                "data_fence": dataFence,
                "room_id": run.room_id,
                "project_id": run.project_id,
                "team_id": run.team_id,
                "team_role": run.team_role,
                "selected_member": teamMember,
                "hint": "使用 subagent_status 工具查询执行结果",
                **quota,
            }

        # P2（蜂群对照 #4）：前台自动转后台——窗口内跑完照常前台返回；
        # 没跑完即脱离父 turn 转后台继续（任务引用登记防 GC），终态仍走
        # 既有邮箱/广播回灌，父会话不再被长任务阻塞到预算墙。
        autoBgAfter = self._autoBackgroundSeconds()
        if autoBgAfter > 0:
            execTask = asyncio.create_task(
                self._execute(run, agent, initiator_agent, stream)
            )
            done, _pending = await asyncio.wait(
                {execTask}, timeout=autoBgAfter, return_when=asyncio.FIRST_COMPLETED
            )
            if execTask in done:
                return {**run.to_dict(), **self._quota_snapshot()}
            execTask.add_done_callback(
                lambda _task, _sid=run.subagent_id: self._forget_task(_sid)
            )
            with self._lock:
                self._tasks[run.subagent_id] = execTask
            return {
                "subagent_id": run.subagent_id,
                "agent_id": run.agent_id,
                "agent_name": run.agent_name,
                "member_session_id": run.member_session_id,
                "status": run.status,
                "background": True,
                "auto_background": True,
                "data_fence": dataFence,
                "hint": (
                    f"前台等待 {autoBgAfter:g}s 未完成已自动转后台"
                    "（subagent_status 查询；终态会自动回灌本会话）"
                ),
                **quota,
            }

        await self._execute(run, agent, initiator_agent, stream)
        return {**run.to_dict(), **self._quota_snapshot()}

    def getRunByMemberSession(self, memberSessionId: str) -> Optional[SubAgentRun]:
        """按 member 会话找**活跃**的子代理运行（子代理回合内的工具调用，
        其 turn session 即 member_session_id）；无则 None。"""
        if not memberSessionId:
            return None
        for run in self._runs.values():
            if (
                run.member_session_id == memberSessionId
                and run.status in SUBAGENT_ACTIVE_STATUSES
            ):
                return run
        return None

# ── 单例生命周期 ────────────────────────────────────────────────

_swarm_manager_instance: Optional[SwarmManager] = None


@lazySingleton("_swarm_manager_instance")
def get_swarm_manager() -> SwarmManager:
    return SwarmManager()


def reset_swarm_manager() -> None:
    global _swarm_manager_instance
    _swarm_manager_instance = None


__all__ = [
    "SubAgentRun",
    "SwarmManager",
    "currentSubagentId",
    "current_subagent_depth",
    "get_swarm_manager",
    "reconcileSwarmRunsAtStartup",
    "resetCurrentSubagentId",
    "reset_subagent_depth",
    "reset_swarm_manager",
    "setCurrentSubagentId",
    "set_subagent_depth",
]
