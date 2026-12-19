from __future__ import annotations

"""
统计接口 - Stats Endpoint（真实统计）

功能:
1. 获取系统统计 (GET /api/v1/stats) — overview + 7 天趋势（全部真实）
2. 获取 Agent 统计 (GET /api/v1/stats/agents) — 每 agent 会话/消息真实，
   tokens/api_calls/errors 无 agent 粒度源 → 诚实 0
3. 导出统计 (GET /api/v1/stats/export) — 真实汇总 JSON blob
4. 获取使用统计 (GET /api/v1/stats/usage) — 真实（会话按天 + prometheus 错误/延迟）
5. 系统资源 (GET /api/v1/stats/system / performance) — psutil
6. Token 用量 (GET /api/v1/stats/token-usage) — usage_accounting 快照

数据源约定（延续 home.py 的"诚实统计"契约）：
- agent 数/状态: app_state["agents"]
- 会话/消息/按天: SessionRepository（home._aggregate_daily）
- token/调用: home._real_token_stats（usage_accounting 单例）
- 记忆: home._real_memory_count（多 agent persist DB 聚合）
- 错误/延迟: analytics._read_llm_metrics（prometheus 埋点）
- 全部数据源异常回退 0/空，不伪造
"""

import asyncio
import time
import uuid
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query, Request

from neurova.api.auth import get_current_user
from neurova.api.endpoints import get_app_state
from neurova.core.logger import get_logger

logger = get_logger(__name__)

router = APIRouter()


from neurova.api.deps import get_request_id as _get_request_id


def _agent_status(agent: Any) -> str:
    status = getattr(agent, "status", None)
    if isinstance(status, str) and status:
        return status
    state = getattr(agent, "state", None)
    if isinstance(state, str) and state:
        return state
    # 与 /agents 列表端点口径一致（agent 实例无独立状态属性 → 运行中）
    return "running"


def _system_uptime() -> float:
    """进程运行时长：优先 app.py AppState.get_uptime()，回退 endpoints app_state。"""
    try:
        from neurova.api.app import get_app_state as _get_app

        st = _get_app()
        if st is not None and hasattr(st, "get_uptime"):
            return float(st.get_uptime() or 0.0)
    except Exception:
        pass
    try:
        state = get_app_state() or {}
        start_time = state.get("start_time", time.time())
        return max(0.0, time.time() - start_time)
    except Exception:
        return 0.0


def _build_overview() -> Dict[str, Any]:
    """系统级 overview（全部真实源，异常回退 0）。"""
    from neurova.api.endpoints import analytics, home

    try:
        state = get_app_state() or {}
        agents = state.get("agents") or {}
        agents_count = len(agents) if isinstance(agents, dict) else 0
    except Exception:
        agents_count = 0

    token_stats = home._real_token_stats()
    errors = 0
    try:
        errors = int(analytics._read_llm_metrics().get("failed_calls", 0) or 0)
    except Exception:
        errors = 0

    return {
        "agents": agents_count,
        "conversations": home._real_conversation_count(),
        "memories": home._real_memory_count(),
        "tokens": token_stats["tokens"],
        "api_calls": token_stats["calls"],
        "errors": errors,
        "uptime": _system_uptime(),
    }


def _build_trends(days: int = 7) -> List[Dict[str, Any]]:
    """会话/消息按天趋势（真实聚合，确定性）。"""
    from neurova.api.endpoints import home

    try:
        agg = home._aggregate_daily(days)
        return [{"label": l, "value": v} for l, v in zip(agg["labels"], agg["conv_data"])]
    except Exception:
        return []


@router.get("")
async def get_system_stats(request: Request, current_user: Dict[str, Any] = Depends(get_current_user)):
    """获取系统统计（overview + 趋势，全部真实）"""
    _get_request_id(request)
    try:
        overview = _build_overview()
        trends = _build_trends()
        return {"overview": overview, "trends": trends}
    except Exception as e:
        logger.error(f"获取系统统计失败: {e}", exc_info=True)
        return {
            "overview": {
                "agents": 0, "conversations": 0, "memories": 0,
                "tokens": 0, "api_calls": 0, "errors": 0, "uptime": 0,
            },
            "trends": [],
        }


@router.get("/system")
async def get_system_info(request: Request, current_user: Dict[str, Any] = Depends(get_current_user)):
    """获取系统信息（psutil 真实资源）"""
    try:
        import psutil

        cpu_percent = psutil.cpu_percent(interval=0.1)
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage("/")

        return {
            "cpu": {
                "percent": cpu_percent,
                "count": psutil.cpu_count(),
            },
            "memory": {
                "total": memory.total,
                "used": memory.used,
                "percent": memory.percent,
            },
            "disk": {
                "total": disk.total,
                "used": disk.used,
                "percent": disk.percent,
            },
            "status": "running",
            "version": "1.0.0",
        }
    except ImportError:
        return {
            "cpu": {"percent": 0, "count": 0},
            "memory": {"total": 0, "used": 0, "percent": 0},
            "disk": {"total": 0, "used": 0, "percent": 0},
            "status": "running",
            "version": "1.0.0",
        }
    except Exception as e:
        logger.error(f"获取系统信息失败: {e}", exc_info=True)
        return {"error": str(e)}


def _agentStatsRows(callerId: str) -> list:
    """每 agent 会话/消息聚合 —— `/agents` 与 `/export` 共用的唯一实现。

    为什么必须是函数而不是"`/export` 去 await `get_agents_stats`"：那样等于把端点当
    普通函数复用，FastAPI 不会解析 `Depends` 默认值，`user` 拿到的是 Depends 对象，
    分桶入参永远取不到调用者（本批给端点补上身份依赖后，`/export` 立即降级成空聚合）。
    绕过生产装配点复用端点是根因，所以两侧共用这个纯函数（教义第 6 条：一份实现）。

    `callerId` 口径与首页一致：按调用者过滤，空属主的记录仍对所有人可见
    （`SessionManager._collect_summaries` 的既有规则，本批不改）。
    """
    from neurova.session_repository import get_session_repository

    try:
        state = get_app_state() or {}
        agents = state.get("agents") or {}
    except Exception:
        agents = {}

    # 会话一次性扫描并按 agent 分组（真实摘要含 agent_id/total_messages）
    per_agent: Dict[str, Dict[str, int]] = {}
    try:
        sessions = get_session_repository().list_sessions(user_id=callerId)
        for s in sessions:
            aid = str(s.get("agent_id") or "default")
            bucket = per_agent.setdefault(aid, {"conversations": 0, "messages": 0})
            bucket["conversations"] += 1
            bucket["messages"] += int(s.get("total_messages", 0) or 0)
    except Exception:
        per_agent = {}

    names = {}
    for aid, agent in (agents or {}).items():
        names[aid] = getattr(agent, "name", str(aid))

    results = []
    for aid in sorted(set(list((agents or {}).keys()) + list(per_agent.keys()))):
        bucket = per_agent.get(aid, {"conversations": 0, "messages": 0})
        results.append(
            {
                "id": aid,
                "name": names.get(aid, str(aid)),
                "status": _agent_status(agents.get(aid)) if isinstance(agents, dict) and aid in (agents or {}) else "unknown",
                "conversations": bucket["conversations"],
                "messages": bucket["messages"],
                "tokens": 0,  # 记账器无 agent 粒度，诚实 0
                "api_calls": 0,
                "errors": 0,
            }
        )
    return results


@router.get("/agents")
async def get_agents_stats(
    request: Request,
    user: Dict[str, Any] = Depends(get_current_user),
):
    """获取 Agent 统计（每 agent 会话/消息真实，无粒度源字段诚实 0）

    分桶口径与首页一致：会话摘要按调用者 `user_id` 过滤，空属主仍对所有人可见。
    M-07：读面统一收严格登录门，匿名不再回落到 default 共享桶。
    """
    _get_request_id(request)
    return _agentStatsRows(str((user or {}).get("user_id") or ""))


@router.get("/token-usage")
async def get_token_usage(request: Request, current_user: Dict[str, Any] = Depends(get_current_user)):
    """获取进程级 Token 用量（真实记账器快照，服务启动起累计）

    数据源: neurova.core.usage_accounting.TokenUsageAccounting 单例
    （multi_model_client.chat 每轮按 response.usage 真实记录）。
    进程重启归零是诚实语义（无持久化历史）。
    """
    _get_request_id(request)

    from neurova.core.usage_accounting import get_usage_accounting

    accounting = get_usage_accounting()
    snapshot = accounting.snapshot()

    by_model = [
        {
            "model": name,
            "calls": int(e.get("calls", 0)),
            "prompt_tokens": int(e.get("prompt_tokens", 0)),
            "completion_tokens": int(e.get("completion_tokens", 0)),
            "total_tokens": int(e.get("total_tokens", 0)),
        }
        for name, e in snapshot.get("by_model", {}).items()
    ]
    by_model.sort(key=lambda m: m["total_tokens"], reverse=True)

    return {
        "total": snapshot.get(
            "total",
            {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        ),
        "total_cost": snapshot.get("total_cost", 0.0),
        "by_model": by_model,
        "last_call": accounting.last_call(),
    }


def _sessionMessages(agent_id: str, session_id: str) -> List[Dict[str, Any]]:
    """取单个会话的全部历史消息（供时长/活跃日口径用）。

    仓库实现可能不带 `get_history`（抽象基类之外的替身），且读单会话失败
    不应该拖垮整张看板——返回空列表，调用方按「无消息」处理。
    """
    if not session_id:
        return []
    try:
        from neurova.session_repository import get_session_repository

        repo = get_session_repository()
        reader = getattr(repo, "get_history", None)
        if reader is None:
            return []
        return list(reader(agent_id, session_id) or [])
    except Exception:  # noqa: BLE001 — 单会话读取失败不影响主看板
        return []


_SESSION_ACTIVITY_CACHE_TTL_SECONDS = 60.0
_SESSION_ACTIVITY_CACHE_MAX = 4096


def _cachedSessionActivity(
    agent_id: str,
    session_id: str,
    summary: Dict[str, Any],
    repo: Any = None,
) -> tuple:
    """单会话活动（活跃日 + 消息跨度）按摘要指纹短 TTL 缓存（B7 兜底路径）。

    仅用于未提供 list_session_activity 的仓库替身/老实现；生产 SessionManager
    走 sidecar 索引的 list_session_activity 单点，不再逐会话读消息文件。
    """
    key = (
        str(agent_id or ""),
        str(session_id or ""),
        str(summary.get("updated_at") or ""),
        int(summary.get("total_messages") or 0),
    )
    cache = None
    if repo is not None:
        existing = getattr(repo, "_usageActivityCache", None)
        if isinstance(existing, dict):
            cache = existing
        else:
            try:
                candidate: Dict[Any, Any] = {}
                setattr(repo, "_usageActivityCache", candidate)
                cache = candidate
            except Exception:  # noqa: BLE001 — 不可挂载的替身仓库直接退化
                cache = None
    now = time.monotonic()
    if cache is not None:
        hit = cache.get(key)
        if hit is not None and now - float(hit[0]) < _SESSION_ACTIVITY_CACHE_TTL_SECONDS:
            return hit[1], hit[2]
    from neurova.session_repository import messageActivitySummary

    activity = messageActivitySummary(_sessionMessages(agent_id, session_id))
    dates = frozenset(activity["activity_dates"])
    span = int(activity["message_span_seconds"])
    if cache is not None:
        if len(cache) >= _SESSION_ACTIVITY_CACHE_MAX:
            expired = [
                k for k, v in cache.items()
                if now - float(v[0]) >= _SESSION_ACTIVITY_CACHE_TTL_SECONDS
            ]
            for k in expired:
                cache.pop(k, None)
            if len(cache) >= _SESSION_ACTIVITY_CACHE_MAX:
                oldest = min(cache, key=lambda k: float(cache[k][0]))
                cache.pop(oldest, None)
        cache[key] = (now, dates, span)
    return dates, span


def _empty_usage_overview(days: int, scope: str) -> Dict[str, Any]:
    """空库零态（契约完整，绝不 500）：summary 全 0、heatmap 连续窗口全 0。"""
    today = date.today()
    start = today - timedelta(days=days - 1)
    return {
        "scope": scope,
        "summary": {
            "total_tokens": 0,
            "total_calls": 0,
            "peak_daily_tokens": 0,
            "peak_daily_date": None,
            "longest_session_seconds": 0,
            "current_streak_days": 0,
            "longest_streak_days": 0,
            "active_days": 0,
            # B1-5（#7342）：Prompt Cache 命中/写入与命中率
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "cache_hit_rate": 0.0,
        },
        "heatmap": [
            {"date": (start + timedelta(days=i)).isoformat(), "tokens": 0, "calls": 0}
            for i in range(days)
        ],
        "trends": [],
        "by_model": [],
        # D-R2 收尾观测项：服务商真实流量分布（空态恒空数组）
        "by_provider": [],
        # P1-8：按模型延迟 p50/p95/max（缺延迟数据为空数组）
        "latency_stats": [],
    }


def _providerTrafficRows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """provider 流量分布行：按 tokens 降序 + 份额百分比（一位小数）。

    D-R2 收尾观测项：加权分流配置后，真实流量分布从 usage_history 按
    provider 聚合回读——配置的 weight 是否按预期分流，以此对账。
    总 tokens 为 0（空窗/全零行）时份额诚实记 0，不造均匀分布。
    """
    total = sum(int(r.get("tokens") or 0) for r in rows)
    return [
        {
            "provider": str(r.get("provider") or ""),
            "calls": int(r.get("calls") or 0),
            "tokens": int(r.get("tokens") or 0),
            "share": (round(int(r.get("tokens") or 0) / total * 100, 1) if total > 0 else 0.0),
        }
        for r in sorted(rows, key=lambda x: int(x.get("tokens") or 0), reverse=True)
    ]


@router.get("/usage-overview")
async def get_usage_overview(
    request: Request,
    days: int = Query(default=365, ge=7, le=730, description="热力图窗口天数"),
    trend_days: int = Query(default=30, ge=7, le=365, description="趋势图窗口天数"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """使用统计总览（Kimi 式看板数据源，SQLite 持久化历史）。

    数据源: neurova.core.usage_history.UsageHistoryStore（multi_model_client
    每次 LLM 调用入账一行，落 data/usage_history.db，重启不归零）。
    登录用户 → scope=user（隔离该用户）；admin → scope=global（全站合计）；
    匿名由严格登录门拦 401，缺身份直调 fail-closed 返回空 user 作用域。

    返回 summary（累计/单日峰值/最长会话时长/当前与最长连续天数/活跃天数）
    + heatmap（连续 days 天，无记录=0）+ trends（按天×模型）+ by_model。
    """
    _get_request_id(request)
    identity = current_user if isinstance(current_user, dict) else {}
    userId = str(identity.get("user_id") or "").strip()
    isAdmin = str(identity.get("role") or "").strip().lower() == "admin"
    if not userId:
        return _empty_usage_overview(days, "user")
    scope = "global" if isAdmin else "user"
    queryUserId: Optional[str] = None if isAdmin else userId
    try:
        from neurova.core.usage_history import compute_streaks, get_usage_history

        history = get_usage_history()

        # 会话活动（用户口径过滤；admin 为全站口径，仅用于活跃日期/最长会话时长）
        # B7：优先走 SessionRepository.list_session_activity（生产 SessionManager 从
        # sidecar 索引返回，冷启动零 get_history）；未提供该方法的替身/老实现才
        # 回退 list_sessions + 逐会话 get_history。
        sessions: List[Dict[str, Any]] = []
        session_repo: Any = None
        activity_rows: Optional[List[Dict[str, Any]]] = None
        try:
            from neurova.session_repository import get_session_repository

            session_repo = get_session_repository()
        except Exception:
            session_repo = None
        if session_repo is not None:
            loader = getattr(session_repo, "list_session_activity", None)
            if callable(loader):
                try:
                    loaded = loader(user_id=queryUserId or "")
                    if isinstance(loaded, list):
                        activity_rows = loaded
                except Exception:
                    activity_rows = None

        daily = history.daily_totals(user_id=queryUserId)
        daily_map = {r["usage_date"]: r for r in daily}

        today = date.today()
        start = today - timedelta(days=days - 1)
        heatmap = [
            {
                "date": (start + timedelta(days=i)).isoformat(),
                "tokens": int((daily_map.get((start + timedelta(days=i)).isoformat(), {}) or {}).get("tokens", 0) or 0),
                "calls": int((daily_map.get((start + timedelta(days=i)).isoformat(), {}) or {}).get("calls", 0) or 0),
            }
            for i in range(days)
        ]

        trend_start = (today - timedelta(days=trend_days - 1)).isoformat()
        trends = [
            {"date": r["usage_date"], "model": r["model"], "tokens": int(r["tokens"] or 0)}
            for r in history.daily_by_model(user_id=queryUserId)
            if r["usage_date"] >= trend_start
        ]

        by_model = sorted(
            (
                {"model": m["model"], "tokens": int(m["tokens"] or 0), "calls": int(m["calls"] or 0)}
                for m in history.model_totals(user_id=queryUserId)
            ),
            key=lambda m: m["tokens"],
            reverse=True,
        )

        total = history.total(user_id=queryUserId)
        peak = history.peak_daily(user_id=queryUserId)

        # 活跃日期集 = token 日期 ∪ **会话有消息的那些天**。
        # 会话消息时间戳是「这天有没有真的聊过」的唯一事实源；`created_at`
        # 只是建会时刻，拿它当活跃日会把「N 天前建过一个会话」算成「连续 N 天」。
        active_dates = {r["usage_date"] for r in daily}
        longest_session_seconds = 0
        if activity_rows is not None:
            for row in activity_rows:
                if not isinstance(row, dict):
                    continue
                raw_dates = row.get("activity_dates")
                if isinstance(raw_dates, (list, tuple, set, frozenset)):
                    active_dates |= {str(d) for d in raw_dates if d}
                try:
                    span = int(row.get("message_span_seconds") or 0)
                except (TypeError, ValueError):
                    span = 0
                longest_session_seconds = max(longest_session_seconds, max(0, span))
        else:
            if session_repo is not None:
                try:
                    sessions = session_repo.list_sessions(user_id=queryUserId or "")
                except Exception:
                    sessions = []
            for s in sessions:
                agent_id = str(s.get("agent_id") or "")
                session_id = str(s.get("session_id") or "")
                dates, span = _cachedSessionActivity(
                    agent_id, session_id, s, repo=session_repo
                )
                active_dates |= dates
                longest_session_seconds = max(longest_session_seconds, span)
        current_streak, longest_streak = compute_streaks(active_dates, today)

        cache_summary: Dict[str, Any] = {}
        try:
            cache_summary = history.cache_totals(user_id=queryUserId)
        except Exception:  # noqa: BLE001 — cache 汇总失败不影响主看板
            cache_summary = {}

        # D-R2 收尾观测项：服务商真实流量分布（与 by_model 同源同窗）
        by_provider = _providerTrafficRows(history.provider_totals(user_id=queryUserId))

        return {
            "scope": scope,
            "summary": {
                "total_tokens": int(total["tokens"]),
                "total_calls": int(total["calls"]),
                "peak_daily_tokens": int(peak["tokens"] or 0) if peak else 0,
                "peak_daily_date": peak["usage_date"] if peak else None,
                "longest_session_seconds": longest_session_seconds,
                "current_streak_days": current_streak,
                "longest_streak_days": longest_streak,
                "active_days": len(active_dates),
                # B1-5（#7342）：Prompt Cache 命中/写入与命中率
                **(
                    {
                        "cache_read_tokens": int(cache_summary.get("cache_read_tokens", 0)),
                        "cache_write_tokens": int(cache_summary.get("cache_write_tokens", 0)),
                        "cache_hit_rate": float(cache_summary.get("cache_hit_rate", 0.0)),
                    }
                ),
            },
            "heatmap": heatmap,
            "trends": trends,
            "by_model": by_model,
            # D-R2 收尾观测项：服务商真实流量分布（按 tokens 降序 + 份额%）
            "by_provider": by_provider,
            # P1-8：按模型延迟 p50/p95/max 报表
            "latency_stats": history.latency_stats(user_id=queryUserId),
        }
    except Exception as e:  # noqa: BLE001 - 诚实回退零态，绝不 500
        logger.error(f"获取使用统计总览失败: {e}", exc_info=True)
        return _empty_usage_overview(days, "global" if isAdmin else "user")


@router.get("/provider-usage")
async def get_provider_usage(
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """provider 真账单快照。

    数据源: neurova.core.provider_usage 采集器（默认关，provider
    usage_collection=True 才拉后台账单）。返回裸对象 {snapshots, errors}
    （对齐 stats 域契约），未装配采集器时为空数组（诚实零态）。

    复审修复: get_optional_user → get_current_user。账单快照含余额/配额
    等敏感商业数据，匿名可读等于泄露，对齐 provider 管理端点要求登录态。
    """
    _get_request_id(request)

    from neurova.llm.provider_usage_adapters import sync_provider_usage_for_user

    # 三轮断链修复①: 读端点顺带按当前用户 scope 触发同步采集
    # （TTL 节流 5 分钟；usage_collection 开启才拉后台，无开启静默）
    # P1-5: 采集内部是同步 httpx.get(timeout=10)×N provider，直调会阻塞
    # 事件循环至 10s×N——丢线程池执行，返回值使用不变（不消费）。
    await asyncio.to_thread(sync_provider_usage_for_user, current_user)

    from neurova.core.provider_usage import ProviderUsageCollector

    collector = ProviderUsageCollector.get_installed()
    if collector is None:
        return {"snapshots": [], "errors": []}

    # scope 隔离: 登录用户只看自己 scope 的 provider 账单快照按 provider_id
    # 去重（采集器是全局副路径，快照不携带用户身份——provider 配置本身
    # 按 scope 隔离，这里以最新快照为准）
    snapshots = collector.get_collected_usage()
    seen = set()
    deduped = []
    for snap in snapshots:
        if snap["provider_id"] not in seen:
            seen.add(snap["provider_id"])
            deduped.append(snap)
    return {"snapshots": deduped, "errors": collector.get_errors()}


@router.get("/export")
async def export_stats(
    request: Request,
    user: Dict[str, Any] = Depends(get_current_user),
):
    """导出统计汇总（JSON blob，供前端导出按钮下载）

    agents 段与 `/agents` 同源同口径：同一个 `_agentStatsRows`、同一个调用者分桶。
    原先这里 `await get_agents_stats(request)` 复用端点函数——依赖不会被解析，
    等于把"端点能跑"误当成"函数能复用"。
    """
    _get_request_id(request)

    from neurova.core.usage_accounting import get_usage_accounting

    try:
        overview = _build_overview()
        trends = _build_trends()
        agents = _agentStatsRows(str((user or {}).get("user_id") or ""))
        accounting = get_usage_accounting().snapshot()
        return {
            "exported_at": time.time(),
            "overview": overview,
            "trends": trends,
            "agents": agents,
            "token_usage": accounting,
        }
    except Exception as e:
        logger.error(f"导出统计失败: {e}", exc_info=True)
        return {"exported_at": time.time(), "overview": {}, "trends": [], "agents": [], "token_usage": {}}


@router.get("/usage")
async def get_usage_stats(request: Request, current_user: Dict[str, Any] = Depends(get_current_user)):
    """获取使用统计（真实：会话按天 + prometheus 调用/失败/延迟）"""
    _get_request_id(request)

    from neurova.api.endpoints import analytics, home

    metrics = analytics._read_llm_metrics()
    total = int(metrics.get("total_calls", 0) or 0)
    failed = int(metrics.get("failed_calls", 0) or 0)
    error_rate = round((failed / total) * 100, 2) if total else 0.0

    daily_requests: Dict[str, int] = {}
    try:
        agg = home._aggregate_daily(7)
        daily_requests = {l: v for l, v in zip(agg["labels"], agg["conv_data"])}
    except Exception:
        daily_requests = {}

    return {
        "daily_requests": daily_requests,
        "total_requests": total,
        "avg_response_time": metrics.get("avg_latency_ms", 0.0),
        "error_rate": error_rate,
    }


@router.get("/performance")
async def get_performance_stats(request: Request, current_user: Dict[str, Any] = Depends(get_current_user)):
    """获取性能统计（psutil 系统资源真实）"""
    _get_request_id(request)

    stats = {
        "cpu_usage": 0,
        "memory_usage": 0,
        "disk_usage": 0,
        "network_io": {"bytes_sent": 0, "bytes_recv": 0},
        "active_connections": 0,
    }

    try:
        import psutil

        stats["cpu_usage"] = psutil.cpu_percent()
        stats["memory_usage"] = psutil.virtual_memory().percent
        stats["disk_usage"] = psutil.disk_usage("/").percent

        net_io = psutil.net_io_counters()
        stats["network_io"] = {
            "bytes_sent": net_io.bytes_sent,
            "bytes_recv": net_io.bytes_recv,
        }
    except ImportError:
        pass

    return {"code": 0, "data": stats}
