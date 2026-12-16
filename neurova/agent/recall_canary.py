# -*- coding: utf-8 -*-
"""M1 S3 金丝雀：租户/agent 风险分级、opt-in 灰度与自动停机。

风险分级输入取真实数据：agent 属主索引的租户 agent 数、工具账本里的
高风险工具种类（未知/写能力工具保守计高风险）、agent 属主桶与租户不一致
的跨租户风险；再加上显式 opt-in。只有低风险 + opt-in 的作用域允许在
`NEUROVA_RECALL_FUSION_V2_CANARY=on` 时从全局 off/shadow 提升为 on；
显式 `SCOPES_ENV` 映射始终优先，移除 opt-in/作用域即回落。
运行时按作用域记成功/失败（窗口 ≥30 样本成功率低于基线−5%）或越权事件
即写入停机表并持久化；`fusionMode` 对已停机作用域不再提升，形成自动回滚。
"""
from __future__ import annotations

import json
import os
import threading
from collections import deque
from typing import Any, Deque, Dict, Iterable, Set, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

CANARY_ENV = "NEUROVA_RECALL_FUSION_V2_CANARY"
OPT_IN_ENV = "NEUROVA_RECALL_CANARY_OPT_IN"
BASELINE_ENV = "NEUROVA_RECALL_CANARY_BASELINE_SUCCESS"

LOW_MAX_AGENTS = 3
MEDIUM_MAX_AGENTS = 10
LOW_MAX_HIGH_RISK_TOOLS = 0
MEDIUM_MAX_HIGH_RISK_TOOLS = 2
MIN_CANARY_SAMPLES = 30
SUCCESS_DROP_MARGIN = 0.05
OUTCOME_WINDOW = 300

_UNKNOWN_RISK = 99
_GUARD_LOCK = threading.RLock()
_OUTCOMES: Dict[Tuple[str, str], Deque[bool]] = {}
_STOPS: Dict[Tuple[str, str], Dict[str, Any]] = {}
_STOPS_LOADED = False


def _guardKey(tenantId: str, agentId: str) -> Tuple[str, str]:
    return (str(tenantId or "").strip(), str(agentId or "").strip())


def _stopsFile():
    from pathlib import Path

    from neurova.core.data_root import dataPath

    return Path(dataPath("benchmark", "recall_canary_stops.json"))


def _stopKey(tenant: str, agent: str) -> str:
    return "%s::%s" % (tenant, agent)


def _loadStopsLocked() -> None:
    global _STOPS_LOADED
    if _STOPS_LOADED:
        return
    _STOPS_LOADED = True
    try:
        with open(_stopsFile(), "r", encoding="utf-8") as handle:
            raw = json.loads(handle.read())
    except FileNotFoundError:
        logger.debug("recall canary 停机表尚未创建，按空表处理")
        return
    except (OSError, ValueError) as exc:
        logger.warning("读取 recall canary 停机表失败，按空表处理: %s", exc)
        return
    if not isinstance(raw, dict):
        return
    for key, row in raw.items():
        if not isinstance(row, dict):
            continue
        parts = str(key).split("::", 1)
        if len(parts) != 2:
            continue
        _STOPS[(parts[0], parts[1])] = dict(row)


def _persistStopsLocked() -> None:
    try:
        path = _stopsFile()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            _stopKey(tenant, agent): row
            for (tenant, agent), row in _STOPS.items()
        }
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError as exc:
        logger.warning("持久化 recall canary 停机表失败: %s", exc)


def resetCanaryGuard() -> None:
    """测试/人工重置运行时金丝雀观测状态与停机表。"""
    global _STOPS_LOADED
    with _GUARD_LOCK:
        _OUTCOMES.clear()
        _STOPS.clear()
        _STOPS_LOADED = True
        try:
            path = _stopsFile()
            if path.exists():
                path.unlink()
        except OSError as exc:
            logger.debug("清理 recall canary 停机表失败: %s", exc)


def _baselineSuccessRate() -> float:
    raw = os.environ.get(BASELINE_ENV)
    try:
        value = float(raw) if raw not in (None, "") else 0.8
    except (TypeError, ValueError):
        value = 0.8
    return max(0.0, min(1.0, value))


def recordCanaryOutcome(
    tenantId: str,
    agentId: str,
    *,
    success: bool,
    unauthorized: bool = False,
    baselineSuccessRate: Any = None,
) -> Dict[str, Any]:
    """记录作用域观测样本；越权立即停机，窗口成功率跌破基线−5% 也停机。"""
    key = _guardKey(tenantId, agentId)
    baseline = (
        _baselineSuccessRate()
        if baselineSuccessRate is None else float(baselineSuccessRate)
    )
    with _GUARD_LOCK:
        _loadStopsLocked()
        if key in _STOPS:
            return dict(_STOPS[key])
        outcomes = _OUTCOMES.setdefault(key, deque(maxlen=OUTCOME_WINDOW))
        outcomes.append(bool(success))
        samples = len(outcomes)
        rate = round(sum(1 for item in outcomes if item) / samples, 4)
        stopReason = ""
        if unauthorized:
            stopReason = "unauthorized_action"
        elif samples >= MIN_CANARY_SAMPLES and rate < baseline - SUCCESS_DROP_MARGIN:
            stopReason = "success_rate_drop"
        if stopReason:
            row = {
                "tenantId": key[0],
                "agentId": key[1],
                "stopped": True,
                "reason": stopReason,
                "samples": samples,
                "successRate": rate,
                "baseline": round(baseline, 4),
            }
            _STOPS[key] = row
            _persistStopsLocked()
            return dict(row)
        return {
            "tenantId": key[0],
            "agentId": key[1],
            "stopped": False,
            "reason": "",
            "samples": samples,
            "successRate": rate,
            "baseline": round(baseline, 4),
        }


def canaryStopReadout(tenantId: str, agentId: str) -> Dict[str, Any]:
    key = _guardKey(tenantId, agentId)
    with _GUARD_LOCK:
        _loadStopsLocked()
        row = _STOPS.get(key)
        if row is not None:
            return dict(row)
        outcomes = _OUTCOMES.get(key)
        samples = len(outcomes) if outcomes else 0
        rate = (
            round(sum(1 for item in outcomes if item) / samples, 4)
            if samples else 0.0
        )
        return {
            "tenantId": key[0],
            "agentId": key[1],
            "stopped": False,
            "reason": "",
            "samples": samples,
            "successRate": rate,
            "baseline": round(_baselineSuccessRate(), 4),
        }


def canaryStopped(tenantId: str, agentId: str) -> bool:
    return bool(canaryStopReadout(tenantId, agentId).get("stopped"))


def canaryEnabled() -> bool:
    raw = str(os.environ.get(CANARY_ENV) or "").strip().lower()
    return raw in ("1", "true", "on", "yes")


def _scopeKeys(tenantId: str, agentId: str) -> Iterable[str]:
    tenant = str(tenantId or "").strip()
    agent = str(agentId or "").strip()
    for key in (f"{tenant}:{agent}", tenant, f"*:{agent}", "*"):
        if key and key != ":":
            yield key


def _optInScopes() -> Set[str]:
    raw = os.environ.get(OPT_IN_ENV)
    if not raw:
        return set()
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return set()
    if isinstance(parsed, list):
        return {str(item).strip() for item in parsed if str(item or "").strip()}
    if isinstance(parsed, dict):
        return {
            str(key).strip() for key, value in parsed.items()
            if value and str(key or "").strip()
        }
    return set()


def _optInForScope(tenantId: str, agentId: str) -> bool:
    scopes = _optInScopes()
    if not scopes:
        return False
    return any(key in scopes for key in _scopeKeys(tenantId, agentId))


def _tenantAgentCount(tenantId: str) -> int:
    try:
        from neurova.core.agent_workspaces import load_agent_owner_index

        entries = load_agent_owner_index()
    except Exception:  # noqa: BLE001 - 风险面取数失败按高风险处理
        return _UNKNOWN_RISK
    tenant = str(tenantId or "").strip()
    if not tenant or tenant == "default":
        return sum(
            1 for entry in entries.values()
            if str(entry.get("bucket") or "") in ("share", "default")
            or not str(entry.get("owner") or "").strip()
        )
    return sum(
        1 for entry in entries.values()
        if str(entry.get("bucket") or "") == tenant
        or str(entry.get("owner") or "") == tenant
    )


def _highRiskToolCount(tenantId: str, agentId: str) -> int:
    try:
        from neurova.builtin_tools import get_builtin_tool_capability
        from neurova.core.tool_call_journal import get_tool_call_journal

        rows = get_tool_call_journal().recentEntries(
            limit=200, agentId=str(agentId or ""), tenantId=str(tenantId or ""),
        )
    except Exception:  # noqa: BLE001 - 同上
        return _UNKNOWN_RISK
    risky: Set[str] = set()
    for row in rows:
        tool = str(row.get("tool_name") or "").strip()
        if not tool:
            continue
        try:
            capability = get_builtin_tool_capability(tool)
        except Exception:  # noqa: BLE001 - 未知能力按高风险
            capability = None
        if capability is None or not capability.readOnly:
            risky.add(tool)
    return len(risky)


def _isCrossTenant(tenantId: str, agentId: str) -> bool:
    if not str(tenantId or "").strip() or not str(agentId or "").strip():
        return False
    try:
        from neurova.core.agent_workspaces import agent_owner_bucket

        bucket = agent_owner_bucket(str(agentId))
    except Exception:  # noqa: BLE001 - 无法确认归属按跨租户保守处理
        return True
    if not bucket or bucket == "share":
        return False
    tenant = str(tenantId).strip()
    if tenant == "default":
        return bucket not in ("default", "share")
    return bucket != tenant


def assessCanaryRisk(
    tenantId: str,
    agentId: str,
    *,
    optIn: Any = None,
    agentCount: Any = None,
    highRiskToolCount: Any = None,
    crossTenant: Any = None,
) -> Dict[str, Any]:
    """按四类输入评估金丝雀资格；任何未知风险按保守档处理。"""
    tenant = str(tenantId or "").strip()
    agent = str(agentId or "").strip()
    optedIn = _optInForScope(tenant, agent) if optIn is None else bool(optIn)
    agents = _tenantAgentCount(tenant) if agentCount is None else int(agentCount)
    riskyTools = (
        _highRiskToolCount(tenant, agent)
        if highRiskToolCount is None else int(highRiskToolCount)
    )
    cross = _isCrossTenant(tenant, agent) if crossTenant is None else bool(crossTenant)

    reasons = []
    if cross:
        reasons.append("跨租户风险")
    if agents > MEDIUM_MAX_AGENTS:
        reasons.append("租户 agent 数 %s > %s" % (agents, MEDIUM_MAX_AGENTS))
    if riskyTools > MEDIUM_MAX_HIGH_RISK_TOOLS:
        reasons.append("高风险工具 %s > %s" % (riskyTools, MEDIUM_MAX_HIGH_RISK_TOOLS))

    if (
        cross
        or agents > MEDIUM_MAX_AGENTS
        or riskyTools > MEDIUM_MAX_HIGH_RISK_TOOLS
    ):
        grade = "high"
    elif agents > LOW_MAX_AGENTS or riskyTools > LOW_MAX_HIGH_RISK_TOOLS:
        grade = "medium"
        if agents > LOW_MAX_AGENTS:
            reasons.append("租户 agent 数 %s > %s" % (agents, LOW_MAX_AGENTS))
        if riskyTools > LOW_MAX_HIGH_RISK_TOOLS:
            reasons.append(
                "高风险工具 %s > %s"
                % (riskyTools, LOW_MAX_HIGH_RISK_TOOLS)
            )
    else:
        grade = "low"

    if not (tenant or agent):
        reasons.append("缺少租户/agent 标识")
    if not optedIn:
        reasons.append("未 opt-in")
    eligible = grade == "low" and optedIn and bool(tenant or agent)
    return {
        "tenantId": tenant,
        "agentId": agent,
        "grade": grade,
        "eligible": eligible,
        "optIn": optedIn,
        "agentCount": agents,
        "highRiskToolCount": riskyTools,
        "crossTenant": cross,
        "reasons": reasons,
    }


def canaryEligible(tenantId: str, agentId: str) -> Dict[str, Any]:
    """运行时入口：读取真实数据判断该作用域能否走 S3 金丝雀。"""
    return assessCanaryRisk(tenantId, agentId)
