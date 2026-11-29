# -*- coding: utf-8 -*-
"""蜂群 SwarmGovernanceMixin 领域实现。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from neurova.agent.swarm_support import SUBAGENT_ACTIVE_STATUSES, SUBAGENT_FINISHED_STATUSES, SubAgentRun
from neurova.core.tenant_scope import resolve_tenant
from neurova.agent.swarm_runtime import (
    SUBAGENT_BUDGET_ENV,
)

logger = logging.getLogger(__name__)


class SwarmGovernanceMixin:
    """SwarmGovernanceMixin：状态仅来自 SwarmManager 实例。"""

    def _effective_max_depth(self) -> int:
        """生效深度上限：单源在 `agent_limits_settings.max_subagent_depth`。

        配置不可读时回落到 `MAX_SUBAGENT_DEPTH` 常量——**不在此另立尺度**，
        常量只是设置层的兜底镜像（设置层自身也有内置默认）。
        """
        try:
            from neurova.security.agent_limits_settings import get_effective_limits

            return int(get_effective_limits().get("max_subagent_depth", self.MAX_SUBAGENT_DEPTH))
        except Exception:  # noqa: BLE001 - 设置不可读走常量兜底，不阻断派生
            return self.MAX_SUBAGENT_DEPTH

    @classmethod
    def _effectiveRuntimeBudget(cls) -> float:
        """一条子任务的运行窗口（秒）。**默认值不在蜂群自己手里**。

        仓内早已为这条链声明过尺度：`tool_coordinator.TOOL_TIMEOUTS_S["spawn_subagent"]
        = 600.0`（2026-09-10 蜂群超时排查落表，注释写明「前台 spawn 子任务动辄数分钟，
        60s 默认=必然转后台」）。改前的形态是：工具层 600s 就放弃等待，而 run 本身
        可以永远停在 `running`——两份口径的差正是 K 条的死锁来源。现两处读同一份数。

        `SUBAGENT_BUDGET_ENV` 可覆盖（运维调参与判据注入用），**每次调用现取**，
        不像 import 期烤死那样会让运行期调不动。取不到那份工具表读数时回落到
        工具层默认（`TOOL_DEFAULT_TIMEOUT_S`），仍不另造数字。
        """
        raw = (os.environ.get(SUBAGENT_BUDGET_ENV) or "").strip()
        if raw:
            try:
                return max(0.1, float(raw))
            except ValueError:
                logger.warning("Swarm: %s=%r 不是数字，回落工具层窗口读数",
                               SUBAGENT_BUDGET_ENV, raw)
        try:
            from neurova.agent.tool_coordinator import get_tool_timeout

            return float(get_tool_timeout("spawn_subagent"))
        except Exception:  # noqa: BLE001 - 工具层不可用不阻断派生，用其默认尺度
            from neurova.agent.tool_coordinator import TOOL_DEFAULT_TIMEOUT_S

            return float(TOOL_DEFAULT_TIMEOUT_S)

    def _count_active(self) -> int:
        """运行中（`SUBAGENT_ACTIVE_STATUSES`）派生数（含后台任务）。"""
        with self._lock:
            return sum(1 for r in self._runs.values() if r.status in SUBAGENT_ACTIVE_STATUSES)

    def _quota_snapshot(self) -> Dict[str, Any]:
        """配额闭环快照。"""
        return {
            "active_children": self._count_active(),
            "limit": self.MAX_ACTIVE_CHILDREN,
        }

    def _rejection(
        self, code: str, message: str, active_children: Optional[int] = None,
        retry_after_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        """数据层结构化拒绝（SpawnRejectReason 对应物）。

        swarm_rejection 标记键使 is_policy_denial 归类为"决策"而非
        "后端故障"——熔断器/失败统计不计数。retry_after_ms 供冷却/间隔类拒绝提示重试窗口。
        """
        payload: Dict[str, Any] = {
            "rejected": True,
            "swarm_rejection": True,
            "rejection": {"code": code, "message": message},
            "limit": self.MAX_ACTIVE_CHILDREN,
            "hint": "蜂群派生受数据层硬限保护；提示词纪律要求按需派生（未指定数量时每层 1-3 个）",
        }
        if active_children is not None:
            payload["active_children"] = active_children
        if retry_after_ms is not None:
            payload["retry_after_ms"] = int(retry_after_ms)
        return payload

    @staticmethod
    def _governance_enabled() -> bool:
        """治理总开关（kill-switch）：NEUROVA_SWARM_GOVERNANCE=off 关预算/冷却闸。"""
        return (os.environ.get("NEUROVA_SWARM_GOVERNANCE") or "on").strip().lower() != "off"

    def _resourceRejectionLocked(
        self, agentId: str, model: Optional[str]
    ) -> Optional[Dict[str, Any]]:
        activeNow = self._count_active()
        if activeNow >= self.MAX_ACTIVE_CHILDREN:
            return self._rejection(
                "MAX_ACTIVE_CHILDREN",
                f"运行中的子 Agent 已达硬限 {self.MAX_ACTIVE_CHILDREN}——"
                f"每条子任务最长 {self._effectiveRuntimeBudget():g}s 内必落终态"
                "（完成/失败/超时/取消都收尾并释放槽位），"
                "请用 subagent_status 查询后再派生",
                active_children=activeNow,
            )
        if self._governance_enabled():
            if self._over_budget(agentId, model):
                return self._rejection(
                    "BUDGET_EXCEEDED",
                    f"agent {agentId} 预算已超支——暂缓派生子 Agent，等待配额重置或提升预算",
                )
            cooldown = self._model_cooldown_remaining(model)
            if cooldown > 0:
                return self._rejection(
                    "MODEL_COOLDOWN",
                    f"模型 {model} 正处 429 退避冷却（剩余 {cooldown:.1f}s）——暂缓派生以避开上游限流",
                    retry_after_ms=int(cooldown * 1000),
                )
        cap = self.MAX_CONCURRENT_PER_MODEL
        if cap and cap > 0 and model and self._model_active.get(model, 0) >= cap:
            return self._rejection(
                "MODEL_CONCURRENCY",
                f"模型 {model} 并发子 Agent 已达上限 {cap}——错峰派生，等待现有同类子任务完成",
            )
        interval = self.MIN_SPAWN_INTERVAL_MS
        if interval and interval > 0:
            elapsedMs = (time.monotonic() - self._last_dispatch_ts) * 1000.0
            if elapsedMs < interval:
                return self._rejection(
                    "SPAWN_TOO_FAST",
                    f"派生过快（距上次 {elapsedMs:.0f}ms < {interval}ms）——确定性错峰防惊群",
                    retry_after_ms=int(interval - elapsedMs),
                )
        return None

    def _resourceRejection(
        self, agentId: str, model: Optional[str]
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._resourceRejectionLocked(agentId, model)

    def _tryReserveRun(self, run: SubAgentRun) -> Optional[Dict[str, Any]]:
        """锁内复核并预留模型槽、派生间隔；所有启动路径只走这一处。"""
        with self._lock:
            rejection = self._resourceRejectionLocked(run.agent_id, run.model)
            if rejection is not None:
                return rejection
            self._last_dispatch_ts = time.monotonic()
            cap = self.MAX_CONCURRENT_PER_MODEL
            if cap and cap > 0 and run.model:
                self._model_active[run.model] = self._model_active.get(run.model, 0) + 1
                run.slot_model = run.model
            return None

    def _registerReservedRun(self, run: SubAgentRun, externalAdapter: Any) -> None:
        with self._lock:
            self._runs[run.subagent_id] = run
            if externalAdapter is not None:
                self._externalAdapters[run.subagent_id] = (
                    externalAdapter, asyncio.get_running_loop()
                )
            self._evict_finished_runs()
            self._reapStaleRunSlots()
            from neurova.core.run_lease import leaseTtlSeconds

            if self._runLeaseBoard().acquire(
                run.subagent_id, owner=run.subagent_id, ttl=leaseTtlSeconds()
            ):
                run.slot_lease = True

    @staticmethod
    def _resolve_model_name(agent: Any) -> Optional[str]:
        """尽力解析子 Agent 实际调用的模型名；非字符串/auto/缺失 → None（治理据此优雅跳过）。"""
        candidates = []
        for getter in (
            lambda: agent.llm_client.config.model,
            lambda: agent.model,
            lambda: agent.config.llm_config.model,
        ):
            try:
                candidates.append(getter())
            except Exception:  # noqa: BLE001 - 属性形态多样，取到即用
                continue
        for v in candidates:
            if isinstance(v, str) and v.strip() and v.strip().lower() != "auto":
                return v.strip()
        return None

    def _model_cooldown_remaining(self, model: Optional[str]) -> float:
        """只读探测模型 429 退避剩余秒数（复用共享限流器；不 acquire，避免双重计数）。"""
        if not model:
            return 0.0
        try:
            from neurova.llm.model_rate_limiter import get_shared_limiter

            return max(0.0, get_shared_limiter().pause_remaining(model))
        except Exception:  # noqa: BLE001 - 限流器不可用 → fail-open
            return 0.0

    def _over_budget(self, agent_id: str, model: Optional[str]) -> bool:
        """预算是否超支（读 record_llm_cost 写的同一单源；无预算 fail-open False）。"""
        try:
            from neurova.models.cost_budget import BudgetScope, get_budget_service

            mgr = get_budget_service().manager
            if agent_id and mgr.is_over_budget(BudgetScope.HOURLY, agent_id):
                return True
            if model and mgr.is_over_budget(BudgetScope.MODEL, model):
                return True
        except Exception:  # noqa: BLE001 - 预算不可用不阻断派生
            return False
        return False

    def _release_slot(self, run: SubAgentRun) -> None:
        """子 Agent 结束（成功/失败均）释放预留的模型并发槽，杜绝计数泄漏。"""
        model = getattr(run, "slot_model", None)
        if not model:
            return
        with self._lock:
            cur = self._model_active.get(model, 0)
            if cur <= 1:
                self._model_active.pop(model, None)
            else:
                self._model_active[model] = cur - 1
        run.slot_model = None
        # 资源治理 P2-4：属主校验释放租约（错主释放被拒；TTL=0 时板空 no-op）
        self._runLeaseBoard().release(run.subagent_id, owner=run.subagent_id)

    def _runLeaseBoard(self):
        """P2-4：run 槽租约板（进程内懒建；TTL=0 时 acquire/release 均 no-op）。"""
        board = getattr(self, "_runLeaseBoardCache", None)
        if board is None:
            from neurova.core.run_lease import LeaseBoard

            board = LeaseBoard()
            self._runLeaseBoardCache = board
        return board

    def _reapStaleRunSlots(self) -> int:
        """P2-4：回收「租约过期且任务已终态」的 run 槽记账（只修记账，不杀任务）。

        运行中任务的生命周期由 runtimeBudgetSec 兜底；本回收只处理
        「任务已 done 但槽未释放」的记账泄漏。TTL=0（缺省）恒 0。
        调用方须已持有 _lock（RLock 可重入，本方法内再取不致死锁）。
        """
        from neurova.core.run_lease import leaseTtlSeconds

        if leaseTtlSeconds() <= 0:
            return 0
        reclaimed = 0
        for key, owner in self._runLeaseBoard().reclaimExpired():
            run = self._runs.get(key)
            task = self._tasks.get(key)
            if run is None or task is None or not task.done():
                continue
            self._release_slot(run)
            self._runs.pop(key, None)
            reclaimed += 1
            logger.warning("run 槽租约过期回收（记账修复）：subagent_id=%s owner=%s", key, owner)
        return reclaimed

    def _forget_task(self, subagent_id: str) -> None:
        """移除已完成后台任务的引用（done 回调）"""
        with self._lock:
            self._tasks.pop(subagent_id, None)

    def _evict_finished_runs(self) -> None:
        """逐出超出保留上限的最旧已完成 run（调用方须持有 _lock）"""
        finished = [
            r for r in self._runs.values() if r.status in SUBAGENT_FINISHED_STATUSES
        ]
        overflow = len(finished) - self.MAX_FINISHED_RUNS
        if overflow <= 0:
            return
        finished.sort(key=lambda r: r.finished_at or r.started_at)
        for run in finished[:overflow]:
            self._runs.pop(run.subagent_id, None)

    def _resolve_agent(self, agent_id: Optional[str]) -> tuple:
        """解析子 Agent 实例；请求的 id 不存在时回退 default。

        Returns:
            (agent 实例或 None, resolved_id, 是否发生回退)
        """
        try:
            from neurova.api.endpoints import defaultAgentId, get_agent_instance

            if agent_id:
                agent = get_agent_instance(agent_id)
                if agent is not None:
                    return agent, agent_id, False

            # 回退位是**当前**默认 agent（可被 switch 改），不是字面量 "default"：
            # 返回的 resolved_id 必须与真正取到的那一位一致，否则上层按 id 记账时
            # 记到一个并非执行者的名字上。
            defaultId = defaultAgentId()
            default_agent = get_agent_instance(defaultId)
            if default_agent is not None:
                return default_agent, defaultId, bool(agent_id and agent_id != defaultId)

            # 兜底：注册表中取第一个可用实例
            state = None
            try:
                from neurova.api.endpoints import get_app_state

                state = get_app_state()
            except ImportError:
                pass
            if state:
                agents = state.get("agents", {})
                for aid, inst in agents.items():
                    if inst is not None:
                        return inst, aid, True
        except ImportError:
            logger.warning("Swarm: Agent 注册中心不可用（neurova.api.endpoints 未初始化）")
        return None, agent_id or "default", True

    def _externalAgentsEnabled(self) -> bool:
        raw = (os.environ.get("NEUROVA_EXTERNAL_AGENTS_ENABLED") or "").strip().lower()
        return raw in ("on", "1", "true", "yes")

    def _currentTenantId(self) -> str:
        """发起者租户（JWT 部门根，§6.4）；单源在 user_group_model.currentUserTenantId。"""
        from neurova.auth.user_group_model import currentUserTenantId

        return currentUserTenantId()

    def _resolveExternalMember(self, agent_id: Optional[str], team_id: Optional[str]) -> tuple:
        """名册成员带 executor 标记时构造外部成员适配器。

        Returns:
            (NeuacpMemberAdapter 或 None, 拒绝原因或 None)
            - 成员不存在 / 未配 executor → (None, None)：走内置解析路径。
            - 开关关闭 / 跨租户 / 配置缺失 → (None, 拒绝原因)：spawn 侧结构化拒绝。
        """
        if not agent_id or not team_id:
            return None, None
        try:
            from neurova.api.endpoints.teams_api import getTeamRoster

            team = getTeamRoster(team_id)
        except Exception:
            return None, None
        if not isinstance(team, dict):
            return None, None
        member = None
        for item in (team.get("members_detail") or []):
            if str(item.get("user_id")) == str(agent_id):
                member = item
                break
        if member is None:
            return None, None
        spec = member.get("executor")
        if not isinstance(spec, dict) or not spec:
            return None, None
        if not self._externalAgentsEnabled():
            return None, (
                "外部代理接入未启用（NEUROVA_EXTERNAL_AGENTS_ENABLED=off）——"
                f"名册成员 {agent_id} 配置了外部执行体，无法派活"
            )
        initiator_tenant = self._currentTenantId()
        team_tenant = resolve_tenant(team)
        if initiator_tenant != team_tenant:
            # D-B：平台 admin 豁免跨租户限制（users 表 role 单源判定，留审计
            # 日志）——续跑链的租户闸已先行拦截/放行并留痕，这里豁免才能让
            # admin 的跨租户续跑在派生闸不二次死锁；非 admin 维持 §6.4 红线。
            if self._initiatorIsPlatformAdmin():
                logger.warning(
                    "Swarm: 跨租户派活 admin 豁免 team=%s initiator_tenant=%s "
                    "team_tenant=%s", team_id, initiator_tenant, team_tenant)
            else:
                return None, (
                    f"跨租户派活被拒：发起者租户 {initiator_tenant!r} != "
                    f"团队租户 {team_tenant!r}（§6.4 租户隔离红线）"
                )
        # F1 第二闸（拍板 D-D，设计文档 §3.1）：租户闸之后、提取 kind/构造执行体
        # 之前——名册经旧数据/旁路写入的不支持组合在这里 fail-closed，
        # 「refused before anything opens」，绝不为其开进程。
        from neurova.agent.neuacp.catalog import protocolVersionFor, refuseExecutorSpec

        capabilityReasons = refuseExecutorSpec(spec)
        if capabilityReasons:
            return None, (
                f"外部成员 {agent_id} 能力不支持：{'；'.join(capabilityReasons)}"
            )
        kind = str(spec.get("kind", "acp"))
        command = [str(part) for part in (spec.get("command") or [])]
        if not command:
            return None, f"外部成员 {agent_id} 缺少启动命令（executor.command）"
        cwd = str(spec.get("cwd") or "")
        # C1（§4.8）：名册 transport/remote 透传——remote.key_ref 只透引用名，
        # 私钥路径由 ssh_transport 在 spawn 期经 key_resolver 从环境解析。
        transport = str(spec.get("transport") or "stdio")
        remote = spec.get("remote") if isinstance(spec.get("remote"), dict) else None
        name = str(member.get("name") or agent_id)
        try:
            from neurova.agent.neuacp import NeuacpError

            if kind == "acp":
                from neurova.agent.neuacp import NeuacpMemberAdapter, NeuacpStdioExecutor
                from neurova.agent.neuacp.ssh_transport import applyRemoteTransport

                # G1：按目录条目声明的 ACP 协议版本创建执行体（registry 声明
                # v2 的 agent 经 client.start(protocol_version=...) 协商；
                # 预设/未声明缺省 "1"，行为不变）。
                executor = NeuacpStdioExecutor(
                    command, cwd=cwd,
                    protocol_version=protocolVersionFor(str(spec.get("tool") or "")),
                    run_tenant_id=team_tenant,
                )
                applyRemoteTransport(executor, transport, remote)
                # P1 移交清偿：spawn 装配接入进程池（键含租户段，§6.4）；
                # 池故障 fail-open——acquire 失败在 executor.start 内退回直启。
                # W4：装配期把 swarm 成员 id 带入池键属主段（登记行 ownerId 补全）。
                self._attachExternalProcessPool(executor, spec, team_tenant, command, cwd,
                                                ownerId=agent_id)
            elif kind == "plugin":
                from neurova.agent.neuacp import NeuacpMemberAdapter, NeuacpPluginExecutor

                executor = NeuacpPluginExecutor(command, cwd=cwd, transport=transport, remote=remote,
                                                 run_tenant_id=team_tenant)
            else:
                return None, f"外部成员 {agent_id} 的执行体类型未知：{kind!r}"
        except ImportError:
            return None, f"外部成员 {agent_id} 的插件执行体尚未可用（kind=plugin 待 A8 落地）"
        except NeuacpError as exc:
            return None, f"外部成员 {agent_id} 的传输配置无效：{exc}"
        return NeuacpMemberAdapter(executor, name=name, cwd=cwd), None

    def _attachExternalProcessPool(self, executor: Any, spec: dict, tenant: str,
                                   command: List[str], cwd: str,
                                   ownerId: str = "") -> None:
        """给 ACP 执行体挂进程池（NeuacpProcessPool，进程级单例）。

        池键 ``(tenant, tool, command, cwd, transport, remote)``——租户段固定
        首位（§6.4 跨租户不共享进程）；remote 连接参数确定性序列化进键段。
        ``ownerId``（W4）：swarm 成员 id，装配期追加为池键属主尾段（键形变
        七元组），spawn 登记行 ownerId 随之补全；空 = 无属主装配（旧键形态）。
        挂载失败只降级为直启（fail-open），不阻断派活。
        """
        try:
            from neurova.agent.neuacp.process_pool import getNeuacpProcessPool, poolKey

            remote = spec.get("remote")
            if isinstance(remote, dict):
                remoteSeg = json.dumps(remote, sort_keys=True, ensure_ascii=False)
            else:
                remoteSeg = str(remote or "")
            key = poolKey(
                tenant,
                str(spec.get("tool") or ""),
                [str(part) for part in (command or [])],
                str(cwd or ""),
                str(spec.get("transport") or "stdio"),
                remoteSeg,
            )
            executor.attachProcessPool(getNeuacpProcessPool(), key,
                                       ownerId=str(ownerId or ""))
        except Exception as exc:  # noqa: BLE001 - fail-open：池不可用则直启
            logger.warning("外部进程池接入失败，执行体退回直启 (tool=%s): %s",
                           spec.get("tool"), exc)

    def _releaseExternalAdapter(self, adapter: Any) -> None:
        """run 终态后释放外部成员适配器（executor.close）。

        池接入时 close=release（进程回池待复用，秒级记账）；直启时
        close=terminate（可能秒级阻塞）——统一放后台任务执行，不阻塞终态
        广播；强引用集合防任务被 GC 吞掉。适配器无 close（替身对象）时跳过。
        """
        closeAdapter = getattr(adapter, "close", None)
        if not callable(closeAdapter):
            return
        try:
            task = asyncio.create_task(closeAdapter())
        except RuntimeError:
            # 无运行中事件循环（罕见）：池路径由空闲回收兜底，直启路径随进程退出收尾
            logger.debug("外部适配器释放无可用事件循环 (adapter=%s)", getattr(adapter, "config", None))
            return
        self._adapterCloseTasks.add(task)
        task.add_done_callback(self._adapterCloseTasks.discard)
