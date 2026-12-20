"""
Enhanced Memory Search API - 增强版记忆检索API

支持 NeRF 体渲染融合模式的配置和查询。
"""

from neurova.core.logger import get_logger
from contextlib import nullcontext
import typing
from typing import Dict, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from neurova.api.auth import get_current_user
from neurova.api.deps import require_admin
from neurova.core.data_root import dataPath

logger = get_logger(__name__)
# P1-1：router 级登录门——本文件全部端点默认要求登录（/settings 写面、
# /nerf-settings 写面另有 require_admin 叠加）。
router = APIRouter(dependencies=[Depends(get_current_user)])


def _get_all_recall_engines(
    request: Request, user: typing.Optional[Dict[str, Any]] = None,
) -> typing.List:
    """从所有活跃 Agent 中获取 NeurovaRecallEngine 实例。

    （根因修复：request.app.state.agents 生产恒空——唯一事实源是
    neurova.api.endpoints.set_app_state 注入的注册表，旧路径仅作
    测试回退保留。）
    """
    engines = []
    agents = {}
    try:
        from neurova.api.endpoints import get_app_state

        agents = (get_app_state() or {}).get("agents") or {}
    except Exception:  # noqa: BLE001
        agents = {}
    if not agents:
        agents = getattr(request.app.state, "agents", {}) or {}
    for agent_id, agent in agents.items():
        if user is not None:
            from neurova.api.agent_access import can_access_agent, resolve_agent_owner

            if not can_access_agent(
                str(user.get("user_id") or ""), str(user.get("role") or "user"),
                resolve_agent_owner(agent_id, state_agent=agent),
            ):
                continue
        memory_agent = getattr(agent, "memory_agent", None)
        if memory_agent:
            recall_engine = getattr(memory_agent, "recall_engine", None)
            if recall_engine:
                engines.append(recall_engine)
    return engines


class RecallFilterRequest(BaseModel):
    """HS-04：召回过滤参数（tag 归一由引擎单源处理；未知键显式 422）。"""

    model_config = ConfigDict(extra="forbid")
    tags_any: typing.List[str] = Field(default_factory=list, description="任选其一标签（OR）")
    tags_all: typing.List[str] = Field(default_factory=list, description="必须全部具备（AND）")
    tags_exclude: typing.List[str] = Field(default_factory=list, description="命中任一即排除（NOT）")
    min_score: typing.Optional[float] = Field(default=None, ge=0.0, strict=True, description="融合分下限")


class EnhancedSearchRequest(BaseModel):
    query: str
    top_k: int = Field(default=10, ge=1, le=50)
    min_score: float = Field(default=0.0, ge=0, le=1)
    include_metadata: bool = True
    chat_scope: str = Field(default="direct", description="direct / room:<id> / run:<id> / chgrp:<channel>:<id>")
    # HS-02：可选 token 预算装包与邻接上下文展开（缺省 None/False = 行为逐字段不变）
    token_budget: typing.Optional[int] = Field(
        default=None, ge=1, le=200000,
        description="可选：按 token 预算装包（top1 必回，装不下跳过继续）",
    )
    include_context: bool = Field(
        default=False,
        description="可选：展开记忆的邻接上下文（context_before/after，封顶 300 字符）",
    )
    # HS-04：可选召回过滤（tagsAny/tagsAll/tagsExclude/minScore）
    filters: typing.Optional[RecallFilterRequest] = Field(
        default=None,
        description="可选：召回过滤（tags_any/tags_all/tags_exclude/min_score）",
    )


# NeRF 融合模式全局配置
_nerf_config: typing.Dict[str, typing.Any] = {
    "fusion_mode": "legacy",  # "legacy" | "nerf"
    "density_scale": 1.0,  # 体渲染密度缩放因子
    "channel_densities": {  # 各通道密度（置信度）
        "temperature": 0.7,
        "text": 0.9,
        "category": 0.5,
        "graph": 0.6,
        "emotion": 0.8,
        "voice": 0.4,
    },
}


# Simulated activation store——审计 3.3-3 退役：全仓无写入方（恒空），
# /activation/{id} 改诚实 501 后这份只读假源失去存在意义，随批删除。


@router.post("/search")
async def enhanced_memory_search(
    body: EnhancedSearchRequest,
    request: Request,
    user: Dict[str, Any] = Depends(get_current_user),
):
    """增强版记忆检索 - 使用 NeurovaRecallEngine 多通道融合检索

    当 fusion_mode 为 "nerf" 时，使用 NeRF 体渲染融合；
    当 fusion_mode 为 "legacy" 时，使用传统加权求和。
    """
    from neurova.collaboration.memory_scope import isExplicitScope
    from neurova.core.turn_context import get_turn_chat_scope, set_turn_chat_scope

    if not isExplicitScope(body.chat_scope):
        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {body.chat_scope}")
    engines = _get_all_recall_engines(request, user)
    if not engines:
        return {
            "code": 0,
            "message": "success",
            "data": {
                "query": body.query,
                "results": [],
                "total": 0,
                "scoring": {"method": "multi-layer", "layers": ["semantic", "temporal", "activation", "relevance"]},
            },
        }

    # 使用第一个引擎进行检索
    engine = engines[0]
    try:
        # 执行检索：认证身份必须装进 MemoryManager 请求作用域，不能沿用 default/default。
        manager = getattr(engine, "memory_manager", None)
        scope = manager.request_scope(
            neuser_id=str(user.get("neuser_id") or user.get("tenant_id") or "default"),
            user_id=str(user.get("user_id") or user.get("id") or "default"),
        ) if manager is not None else nullcontext()
        with scope:
            previousScope = get_turn_chat_scope()
            set_turn_chat_scope(body.chat_scope)
            try:
                recallKwargs: typing.Dict[str, Any] = {}
                if body.token_budget is not None:
                    recallKwargs["tokenBudget"] = body.token_budget
                if body.include_context:
                    recallKwargs["includeContext"] = True
                if body.filters is not None:
                    filtersPayload: typing.Dict[str, Any] = {
                        "tagsAny": list(body.filters.tags_any or []),
                        "tagsAll": list(body.filters.tags_all or []),
                        "tagsExclude": list(body.filters.tags_exclude or []),
                    }
                    if body.filters.min_score is not None:
                        filtersPayload["minScore"] = body.filters.min_score
                    recallKwargs["filters"] = filtersPayload
                recalled_memories = engine.recall_flat(
                    query=body.query,
                    limit=body.top_k,
                    **recallKwargs,
                )
            finally:
                set_turn_chat_scope(previousScope)

        # 转换为 API 响应格式
        results = []
        for rm in recalled_memories:
            if hasattr(rm, "to_dict"):
                result_dict = rm.to_dict()
            else:
                result_dict = rm

            # 过滤低分结果
            if result_dict.get("score", 0) < body.min_score:
                continue

            results.append(result_dict)

        trace = dict(getattr(engine, "last_trace", {}) or {})
        responseData: typing.Dict[str, Any] = {
            "query": body.query,
            "results": results,
            "total": len(results),
            "fusion_mode": engine.fusion_mode,
            "trace": trace,
            "scoring": {
                "method": (
                    "nerf_volume_rendering" if engine.fusion_mode == "nerf"
                    else "rrf_rank_fusion" if engine.fusion_mode == "rrf"
                    else "legacy_weighted_sum"
                ),
                "layers": ["text", "temperature", "category", "graph", "emotion", "voice"],
            },
        }
        if body.token_budget is not None:
            responseData["budget"] = trace.get("budget")
        if body.include_context:
            responseData["include_context"] = True
        # HS-03：引擎落 trace 时回填 trace_id（读面 /api/v1/memory/recall-traces/{id}）
        if trace.get("trace_id"):
            responseData["trace_id"] = trace["trace_id"]
        return {
            "code": 0,
            "message": "success",
            "data": responseData,
        }
    except Exception as e:
        logger.error("增强记忆检索失败: %s", e)
        return {
            "code": -1,
            "message": f"检索失败: {str(e)}",
            "data": {"query": body.query, "results": [], "total": 0},
        }


@router.get("/stats")
async def get_retrieval_stats():
    """获取检索系统状态"""
    return {
        "code": 0,
        "message": "success",
        "data": {
            "total_memories": 0,
            "indexed_count": 0,
            "avg_activation": 0.0,
            "search_method": "enhanced_multi_layer",
            "last_decay_at": None,
        },
    }


# ---------------------------------------------------------------------------
# 记忆检索设置页（MemorySearchSettingsPage）读写契约
#
# 2026-09-12 空数据页面修复：原 GET 返回扁平硬编码 search_method/top_k/
# score_threshold（前端从不消费，search/enhancement 整段保存被 PUT 丢弃），
# PUT 按 0-1 校验前端 0-100 滑杆值 → settings_config.update() 范围校验
# 静默跳过、端点谎报 "Updated 0"。现约定：
# - API 边界单位 = 前端滑杆单位（rate/score_threshold/min_score 百分制）；
# - decay.rate/min_score 落 memory-settings 真实消费键（temperature.decay_rate /
#   threshold.default，0-1 存储单位换算）；HS-19 起 auto_context.* 已退役，
#   decay.half_life_days 仅作 UI 偏好落 data/memory_search_ui_settings.json 回读，
#   不再写入无消费方的 settings_config 键；search/enhancement/decay.enabled 同为
#   UI 偏好（无运行时消费方），重启可回读；
# - 越界/非法枚举 → 422，不再假成功。
# ---------------------------------------------------------------------------

_UI_FILE = None


def _uiFile() -> str:
    return _UI_FILE if _UI_FILE is not None else dataPath("memory_search_ui_settings.json")

_UI_DEFAULTS: typing.Dict[str, typing.Any] = {
    "search": {"method": "hybrid", "top_k": 10, "score_threshold": 0.5},
    "decay": {"enabled": True, "half_life_days": 30},
    "enhancement": {
        "enabled": True, "boost_factor": 2.0,
        "recency_weight": 0.6, "frequency_weight": 0.4,
    },
}

_METHOD_CHOICES = {"hybrid", "bm25", "vector"}


def _load_ui_settings() -> typing.Dict[str, typing.Any]:
    import copy
    import json
    try:
        with open(_uiFile(), "r", encoding="utf-8") as f:
            saved = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        saved = {}
    merged = copy.deepcopy(_UI_DEFAULTS)
    for section, vals in saved.items():
        if isinstance(vals, dict) and isinstance(merged.get(section), dict):
            merged[section].update(vals)
    return merged


def _save_ui_settings(data: typing.Dict[str, typing.Any]) -> None:
    import json
    from pathlib import Path

    uiFile = _uiFile()
    Path(uiFile).parent.mkdir(parents=True, exist_ok=True)
    with open(uiFile, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def _check_range(value, lo, hi, name):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise HTTPException(status_code=422, detail=f"{name} 必须为数字")
    if value < lo or value > hi:
        raise HTTPException(status_code=422, detail=f"{name} 超出范围 [{lo}, {hi}]，收到 {value}")


@router.get("/settings")
async def get_memory_search_settings(current_user: dict = Depends(get_current_user)):
    """获取记忆搜索设置 — 登录用户可读（与 PUT 对称的嵌套契约）"""
    from neurova.cognitive_layers.memory_layer.settings_config import get_memory_settings as _get
    cfg = _get()
    ui = _load_ui_settings()
    return {
        "code": 0,
        "message": "success",
        "data": {
            "search": {
                "method": ui["search"]["method"],
                "top_k": ui["search"]["top_k"],
                "score_threshold": round(ui["search"]["score_threshold"] * 100, 6),
            },
            "decay": {
                "enabled": ui["decay"]["enabled"],
                "rate": round(cfg.get("temperature.decay_rate") * 100, 6),
                "half_life_days": ui["decay"].get("half_life_days", 30),
                "min_score": round(cfg.get("threshold.default") * 100, 6),
            },
            "enhancement": {
                "enabled": ui["enhancement"]["enabled"],
                "boost_factor": ui["enhancement"]["boost_factor"],
                "recency_weight": round(ui["enhancement"]["recency_weight"] * 100, 6),
                "frequency_weight": round(ui["enhancement"]["frequency_weight"] * 100, 6),
            },
        },
    }


@router.put("/settings")
async def update_memory_search_settings(body: dict, admin: dict = Depends(require_admin())):
    """更新记忆搜索设置 — 仅管理员。越界/非法值 422，不再谎报成功。"""
    from neurova.cognitive_layers.memory_layer.settings_config import get_memory_settings as _get
    cfg = _get()
    ui = _load_ui_settings()
    touched = []

    search = body.get("search") or {}
    if "method" in search:
        if search["method"] not in _METHOD_CHOICES:
            raise HTTPException(status_code=422, detail=f"search.method 须为 {sorted(_METHOD_CHOICES)}")
        ui["search"]["method"] = search["method"]
        touched.append("search.method")
    if "top_k" in search:
        _check_range(search["top_k"], 1, 100, "search.top_k")
        ui["search"]["top_k"] = int(search["top_k"])
        touched.append("search.top_k")
    if "score_threshold" in search:
        _check_range(search["score_threshold"], 0, 100, "search.score_threshold")
        ui["search"]["score_threshold"] = round(search["score_threshold"] / 100, 6)
        touched.append("search.score_threshold")

    decay = body.get("decay") or {}
    if "enabled" in decay:
        ui["decay"]["enabled"] = bool(decay["enabled"])
        touched.append("decay.enabled")
    updates: typing.Dict[str, typing.Any] = {}
    if "rate" in decay:
        _check_range(decay["rate"], 0, 100, "decay.rate")
        updates["temperature.decay_rate"] = round(decay["rate"] / 100, 6)
        touched.append("decay.rate")
    if "half_life_days" in decay:
        _check_range(decay["half_life_days"], 1, 365, "decay.half_life_days")
        ui["decay"]["half_life_days"] = int(decay["half_life_days"])
        touched.append("decay.half_life_days")
    if "min_score" in decay:
        _check_range(decay["min_score"], 0, 100, "decay.min_score")
        updates["threshold.default"] = round(decay["min_score"] / 100, 6)
        touched.append("decay.min_score")

    enh = body.get("enhancement") or {}
    if "enabled" in enh:
        ui["enhancement"]["enabled"] = bool(enh["enabled"])
        touched.append("enhancement.enabled")
    if "boost_factor" in enh:
        _check_range(enh["boost_factor"], 1, 10, "enhancement.boost_factor")
        ui["enhancement"]["boost_factor"] = enh["boost_factor"]
        touched.append("enhancement.boost_factor")
    for k in ("recency_weight", "frequency_weight"):
        if k in enh:
            _check_range(enh[k], 0, 100, f"enhancement.{k}")
            ui["enhancement"][k] = round(enh[k] / 100, 6)
            touched.append(f"enhancement.{k}")

    if updates:
        applied = cfg.update_and_save(updates)
        missing = [k for k in updates if k not in applied]
        if missing:
            # 值已过边界校验仍被存储层拒绝 = 服务端契约漂移，如实报错
            raise HTTPException(status_code=500, detail=f"settings 存储层拒绝写入: {missing}")
    _save_ui_settings(ui)
    return {"code": 0, "message": "success", "data": {"updated": touched}}


@router.get("/nerf-settings")
async def get_nerf_settings(
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    """获取 NeRF 体渲染融合设置 — 登录用户可读

    优先从活跃 Agent 的 recall_engine 获取实时设置，
    如果没有活跃 Agent 则返回全局默认设置。
    """
    # 尝试从活跃引擎获取设置
    engines = _get_all_recall_engines(request)
    if engines:
        # 使用第一个引擎的设置作为当前设置
        settings = engines[0].get_fusion_settings()
        return {
            "code": 0,
            "message": "success",
            "data": {
                "fusion_mode": settings["fusion_mode"],
                "density_scale": settings["density_scale"],
                "channel_densities": settings["channel_densities"],
                "available_modes": ["legacy", "nerf"],
                "mode_descriptions": {
                    "legacy": "传统加权求和: score × weight × time_decay",
                    "nerf": "NeRF 体渲染: Σ T_i · σ_i · c_i · w_i（透射率加权积分）",
                },
                "active_engines_count": len(engines),
            },
        }

    # 没有活跃引擎时返回全局默认设置
    return {
        "code": 0,
        "message": "success",
        "data": {
            "fusion_mode": _nerf_config["fusion_mode"],
            "density_scale": _nerf_config["density_scale"],
            "channel_densities": _nerf_config["channel_densities"],
            "available_modes": ["legacy", "nerf"],
            "mode_descriptions": {
                "legacy": "传统加权求和: score × weight × time_decay",
                "nerf": "NeRF 体渲染: Σ T_i · σ_i · c_i · w_i（透射率加权积分）",
            },
            "active_engines_count": 0,
        },
    }


@router.put("/nerf-settings")
async def update_nerf_settings(
    body: dict, request: Request, admin: dict = Depends(require_admin())
):
    """更新 NeRF 体渲染融合设置 — 仅管理员

    body:
        fusion_mode: "legacy" | "nerf"
        density_scale: float (0.1 ~ 5.0)
        channel_densities: dict (可选)

    设置会同步到所有活跃 Agent 的 recall_engine。
    """
    global _nerf_config

    # 准备更新参数
    fusion_mode = body.get("fusion_mode")
    density_scale = body.get("density_scale")
    channel_densities = body.get("channel_densities")

    # 验证参数
    if fusion_mode and fusion_mode not in ("legacy", "nerf"):
        raise HTTPException(status_code=400, detail=f"Invalid fusion_mode: {fusion_mode}")
    if density_scale is not None:
        density_scale = max(0.1, min(5.0, float(density_scale)))

    # 更新全局配置（用于无活跃引擎时的默认值）
    if fusion_mode:
        _nerf_config["fusion_mode"] = fusion_mode
    if density_scale is not None:
        _nerf_config["density_scale"] = density_scale
    if channel_densities and isinstance(channel_densities, dict):
        for ch, val in channel_densities.items():
            if ch in _nerf_config["channel_densities"]:
                _nerf_config["channel_densities"][ch] = max(0.0, min(1.0, float(val)))

    # 同步到所有活跃引擎
    engines = _get_all_recall_engines(request)
    updated_count = 0
    for engine in engines:
        try:
            engine.update_fusion_settings(
                fusion_mode=fusion_mode,
                density_scale=density_scale,
                channel_densities=channel_densities,
            )
            updated_count += 1
        except Exception as e:
            logger.warning("更新 recall_engine 设置失败: %s", e)

    logger.info(
        f"NeRF 设置已更新: fusion_mode={_nerf_config['fusion_mode']}, "
        f"density_scale={_nerf_config['density_scale']}, "
        f"engines_updated={updated_count}/{len(engines)}"
    )

    return {
        "code": 0,
        "message": f"NeRF settings updated ({updated_count} engines synced)",
        "data": {
            **_nerf_config,
            "engines_updated": updated_count,
        },
    }


@router.post("/nerf-settings/reset")
async def reset_nerf_settings(request: Request, admin: dict = Depends(require_admin())):
    """重置 NeRF 设置为默认值 — 仅管理员

    重置会同步到所有活跃 Agent 的 recall_engine。
    """
    global _nerf_config

    # 默认配置
    defaults = {
        "fusion_mode": "legacy",
        "density_scale": 1.0,
        "channel_densities": {
            "temperature": 0.7,
            "text": 0.9,
            "category": 0.5,
            "graph": 0.6,
            "emotion": 0.8,
            "voice": 0.4,
        },
    }

    # 更新全局配置
    _nerf_config = defaults.copy()

    # 同步到所有活跃引擎
    engines = _get_all_recall_engines(request)
    updated_count = 0
    for engine in engines:
        try:
            engine.update_fusion_settings(
                fusion_mode="legacy",
                density_scale=1.0,
                channel_densities=defaults["channel_densities"],
            )
            updated_count += 1
        except Exception as e:
            logger.warning("重置 recall_engine 设置失败: %s", e)

    logger.info("NeRF 设置已重置为默认值, engines_reset=%s/%s", updated_count, len(engines))

    return {
        "code": 0,
        "message": f"NeRF settings reset to defaults ({updated_count} engines synced)",
        "data": {
            **_nerf_config,
            "engines_updated": updated_count,
        },
    }


def _weightsForIntent(intent: str, engines: typing.List) -> dict:
    """该意图的通道权重——live 引擎的 `intent_strategy` 是唯一事实源。

    无引擎时用同一份类默认表；不再在端点里手抄第三份。
    """
    from neurova.cognitive_layers.memory_layer.neurova_recall import (
        IntentAwareRecallStrategy,
        QueryIntent,
    )

    try:
        queryIntent = QueryIntent(intent)
    except ValueError:
        queryIntent = QueryIntent.EXPLORATORY

    for engine in engines or []:
        strategy = getattr(engine, "intent_strategy", None)
        if strategy is not None:
            return {
                channel.value: round(float(weight), 6)
                for channel, weight in strategy.get_channel_weights(queryIntent).items()
            }

    defaults = IntentAwareRecallStrategy.INTENT_CHANNEL_WEIGHTS
    weights = defaults.get(queryIntent, defaults[QueryIntent.UNKNOWN])
    return {channel.value: round(float(weight), 6) for channel, weight in weights.items()}


@router.get("/channel-weights")
async def get_channel_weights(
    request: Request,
    intent: str = Query(default="exploratory"),
    current_user: dict = Depends(get_current_user),
):
    """获取指定意图的通道权重（用于前端可视化）— 登录用户可读。

    读 live 引擎的 `intent_strategy`（反馈自适应写回后的真实权重）；无引擎时读类默认表。
    """
    weights = _weightsForIntent(intent, _get_all_recall_engines(request))
    return {"code": 0, "message": "success", "data": {"intent": intent, "weights": weights}}


@router.post("/decay")
async def decay_activations():
    """手动触发激活衰减

    P2-6：激活衰减尚无运行时实现，此前恒回 affected_count:0 的假成功。
    改为诚实 501，不谎报已触发。
    """
    raise HTTPException(status_code=501, detail="激活衰减未实现")


@router.post("/analyze")
async def analyze_query(body: dict):
    """分析查询意图和建议策略"""
    query = body.get("query", "")
    words = query.split()
    intent = "factual" if len(words) <= 3 else "contextual"

    return {
        "code": 0,
        "message": "success",
        "data": {
            "query": query,
            "intent": intent,
            "suggested_strategy": "semantic_search" if len(words) > 5 else "keyword_search",
            "confidence": 0.75,
        },
    }


@router.get("/activation/{memory_id}")
async def get_memory_activation(memory_id: str):
    """获取特定记忆的激活状态

    审计 3.3-3：激活账本全仓无生产写入方（原全局字典恒空），读它只会得到
    伪造的零激活假数据。与同文件 /decay（P2-6 先例）同口径诚实 501。
    """
    raise HTTPException(status_code=501, detail="记忆激活状态账本未实现（无生产写入方）")
