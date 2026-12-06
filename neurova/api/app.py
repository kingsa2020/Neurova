from __future__ import annotations

"""
Neurova API Server - 应用入口

完整的 RESTful API 服务，提供统一的 API 接口。

功能:
1. JWT 认证
2. 流式输出 (SSE)
3. Agent 管理 API
4. 记忆管理 API
5. Skill 执行 API
6. LLM 管理 API
7. 系统健康检查
8. Prometheus 指标
"""

import logging

from neurova.core import config
from neurova.core.logger import get_logger
import asyncio
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from neurova.core.data_root import dataPath  # noqa: F401  （create_app 装配仍可用；迁出后由 app_state 持有）
from neurova.api.app_state import (  # noqa: F401
    AGENT_SHUTDOWN_TIMEOUT,
    AppState,
    _initialize_components,
    _register_core_modules,
    _schedule_channel_bootstrap,
    _schedule_mcp_bootstrap,
)
from neurova.api.health_checks import (  # noqa: F401  再导出：健康检查注册已迁出（批次 5）
    _make_database_health_check,
    _register_default_health_checks,
)
from neurova.api.app_lifecycle import _on_shutdown, _on_startup  # noqa: F401  再导出：生命周期已迁出（批次 5）

logger = get_logger(__name__)

# 关闭超时保护: agent.shutdown() 含睡眠整理/缓冲刷新等可能长时间阻塞的操作，
# 无超时会令服务器无法退出（测试与生产 Ctrl+C 均会挂起）。常量真值见 app_state
# （上方已导入 AGENT_SHUTDOWN_TIMEOUT，本行只保留历史名）。




# 全局 AppState 单例
_app_state: Optional[AppState] = None
_app_instance: Optional[FastAPI] = None
_state_lock = threading.Lock()






def _get_default_llm():
    """获取默认 LLM 服务商和模型，返回 (provider_id, model_name)"""
    provider = ""
    model = "gpt-4"
    try:
        from neurova.llm.provider_manager import get_provider_manager

        pm = get_provider_manager()
        # 优先用默认服务商（需要有 API Key）
        dp = pm.get_default_provider()
        if dp and dp.api_key:
            provider = dp.id
            model = dp.default_model or (dp.models[0] if dp.models else "gpt-4")
        else:
            # 默认服务商没有 Key，找第一个有 Key 的
            for p in pm.list_providers():
                if p.api_key and p.enabled:
                    provider = p.id
                    model = p.default_model or (p.models[0] if p.models else "gpt-4")
                    break
    except Exception as e:
        # 审计 §3.1-20：默认模型选择失败不再静默吞掉——落 WARNING 点名原因。
        # 兜底返回值保留（影响限于默认模型选择），但故障必须可见、可归因。
        logger.warning(
            "默认 LLM 服务商选择失败（回退 provider='' model='gpt-4'）: %s", e
        )
    return provider, model


def _agent_config_from_saved(cfg: dict, agent_id: str, workspace_path: str):
    """从 agent_config.json 的 dict 重建 AgentConfig（含归属/描述回填）。

    归属持久化修复：owner_user_id 旧格式缺失 → None（保持历史行为，
    chat 的 _user_can_access_agent 将拒绝非 admin 访问，属主需重新保存）。
    description 已字段化（AgentConfig 构造参数），走声明字段而非动态属性。
    """
    from neurova.agent_core import AgentConfig

    return AgentConfig(
        name=cfg.get("name", ""),
        agent_id=agent_id,
        workspace_path=workspace_path,
        llm_model=cfg.get("model", "gpt-4") or "gpt-4",
        llm_provider=cfg.get("provider", ""),
        # 温度回读（2026-09-10 断链修复）：落盘值显式覆盖；未落盘（None）走
        # 记忆设置全局默认 llm.temperature
        llm_temperature=(
            float(cfg["temperature"]) if cfg.get("temperature") is not None else None
        ),
        # 最大令牌回读（P1-5）：落盘值显式覆盖；未落盘（0）走模型自动适配
        max_tokens=int(cfg.get("max_tokens") or 0),
        owner_user_id=cfg.get("owner_user_id") or None,
        description=cfg.get("description", "") or "",
        enable_tts=bool(cfg.get("enable_tts", False)),
        tts_voice=cfg.get("tts_voice", "zh-CN-XiaoxiaoNeural"),
        tts_speed=float(cfg.get("tts_speed", 1.0) or 1.0),
        tts_pitch=float(cfg.get("tts_pitch", 1.0) or 1.0),
    )


def _agent_load_workers() -> int:
    """启动期 agent 并行装载线程数（2026-11-24 启动性能批）。

    env `NEUROVA_AGENT_LOAD_WORKERS`，默认 4，钳制 [1, 16]；非法值回退默认；
    显式 "1" = 串行（A/B 对照与逃生口）。
    """
    raw = (os.environ.get("NEUROVA_AGENT_LOAD_WORKERS") or "").strip()
    try:
        workers = int(raw) if raw else 4
    except ValueError:
        workers = 4
    return max(1, min(workers, 16))


def _construct_saved_agent(agent_id: str) -> tuple[str, Any]:
    """构造单个已存盘 agent（并行装载的工作单元）。

    返回 (agent_id, agent)；agent 为 None 表示无可装载（无数据静默跳过 /
    配置损坏告警跳过），与原串行逐个 try/except 的语义一致。异常就地记录
    不外抛——失败隔离，单个 agent 失败不拖累其余。
    """
    import json as _json

    from neurova.core.agent_workspaces import (
        get_agent_config_path,
        get_agent_memory_dir,
        get_agent_workspace_dir,
    )

    config_path = get_agent_config_path(agent_id)
    if not config_path.exists():
        has_data = (
            get_agent_memory_dir(agent_id).is_dir()
            or get_agent_workspace_dir(agent_id).is_dir()
        )
        if not has_data:
            return agent_id, None
        # 自动重建 agent_config.json，恢复有记忆/工作区数据的 agent
        logger.info(
            "Agent '%s' 存在数据但缺少配置，自动重建 agent_config.json", agent_id
        )
        provider, model = _get_default_llm()
        restored_cfg = {
            "name": agent_id,
            "model": model,
            "provider": provider,
            "description": "（自动恢复）",
            "enable_memory": True,
        }
        try:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            with open(config_path, "w", encoding="utf-8") as f:
                _json.dump(restored_cfg, f, ensure_ascii=False, indent=2)
            logger.info("已自动为 agent '%s' 重建配置文件", agent_id)
        except Exception as e:
            logger.warning("自动重建 agent '%s' 配置失败: %s", agent_id, e)
            return agent_id, None
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            cfg = _json.load(f)
        name = cfg.get("name", "")
        if not name:
            return agent_id, None

        from neurova.agent_core import Agent

        workspace = str(get_agent_workspace_dir(agent_id))
        model = cfg.get("model", "gpt-4")
        provider = cfg.get("provider", "")

        agent_config = _agent_config_from_saved(cfg, agent_id, workspace)
        agent = Agent(config=agent_config)
        logger.info("Loaded saved agent: %s (%s/%s)", name, provider, model)
        return agent_id, agent
    except Exception as e:
        logger.warning(
            "Failed to load agent from %s: %s", config_path, e, exc_info=True
        )
        return agent_id, None


def _load_saved_agents(app_state: AppState) -> None:
    """从 agent 根目录并行装载已持久化的 agent（2026-11-24 启动性能批）。

    每 agent 的数据与 sqlite 句柄按 v3 布局天然隔离，进程级共享资源
    （嵌入编码器/单例/import 锁）均有锁且幂等，故构造可安全并行：
    装载耗时从 Σ(单 agent) 降为 ≈max(单 agent)。结果按发现顺序注册，
    注册顺序确定（并发完成序不扰动 UI/测试）。
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from neurova.core.agent_workspaces import discover_agent_ids

    agent_ids = [a for a in discover_agent_ids() if a not in ("default", "test")]
    workers = _agent_load_workers()
    results: Dict[str, Any] = {}
    started = time.perf_counter()

    def _run_one(aid: str) -> tuple[str, Any]:
        try:
            return _construct_saved_agent(aid)
        except Exception as e:  # 双保险：工作单元异常不拖垮整体装载
            logger.warning("Failed to load agent %s: %s", aid, e, exc_info=True)
            return aid, None

    if workers <= 1 or len(agent_ids) <= 1:
        for aid in agent_ids:
            _, agent = _run_one(aid)
            if agent is not None:
                results[aid] = agent
    else:
        with ThreadPoolExecutor(
            max_workers=min(workers, len(agent_ids)),
            thread_name_prefix="agent-load",
        ) as pool:
            futures = {pool.submit(_run_one, aid): aid for aid in agent_ids}
            for fut in as_completed(futures):
                rid, agent = fut.result()
                if agent is not None:
                    results[rid] = agent

    # 按发现顺序注册（确定序）
    for aid in agent_ids:
        agent = results.get(aid)
        if agent is not None:
            app_state.add_agent(aid, agent)

    if results:
        logger.info(
            "Loaded %d saved agents from agent roots in %.2fs (workers=%d)",
            len(results), time.perf_counter() - started, workers,
        )


def _resolve_tts_lazy_release(env_value: str, config_value) -> bool:
    """TTS 按需加载默认值解析（纯函数，供测试）。

    启动性能（2026-09-09）：moss-nano 启动同步加载 + 预热推理实测 17.5s，
    为启动期最大单项。默认翻转为 lazy_release=on（启动跳过引擎加载，首次
    合成时 _ensure_ready 按需初始化）；env NEUROVA_TTS_LAZY_RELEASE 保持
    部署级显式开关优先（"1" 开 / "0" 关），config 键其次。
    """
    v = (env_value or "").strip()
    if v:
        return v == "1"
    return bool(config_value) if config_value is not None else True






def _register_routes(app: FastAPI, app_state: AppState) -> None:
    """注册所有 API 路由"""
    from neurova.api.endpoints import (
        register_endpoint_routers,
        set_app_state,
    )

    # 全局业务异常处理：APIError → 标准 JSON 信封（未注册时会变成纯文本 500）
    from neurova.api.error_handlers import register_error_handlers

    register_error_handlers(app)

    # 设置全局应用状态
    set_app_state(
        {
            "startup_manager": app_state.startup_manager,
            "health_checker": app_state.health_checker,
            "agents": app_state.agents,
            "provider_manager": app_state.provider_manager,
            "llm_router": app_state.llm_router,
            "channel_manager": app_state.channel_manager,
            "admin_service": app_state.admin_service,
            "token_manager": app_state.token_manager,
            "tts_manager": app_state.tts_manager,
            "audio_engine": app_state.audio_engine,
            "asr_manager": app_state.asr_manager,
            "voice_engines": app_state.voice_engines,
        }
    )

    # 路由挂载只有一个入口：`endpoint_modules` 注册表（含 ACP / 预算 / 成本聚合 /
    # NEURON / 协作域）。此前这里另有一组旁路 include_router，与注册表并存成了
    # 第二份挂载事实：neuron 与 coordination 被叠两次前缀（真实路径
    # /api/neuron/neuron/*、/api/coordination/coordination/*），预算与成本聚合被挂在
    # /api 下（缺 /v1，前端 baseURL=/api/v1 → 必 404），另有三个空 router 挂出
    # /api、/api/evolution、/api/rag 三个零路由前缀。旁路已删除。
    register_endpoint_routers(app)

    # 工具大输出 OutputRef 落盘引用（产物预览计划 W1-4，2026-09-08）：
    # 默认开启；env NEUROVA_TOOL_OUTPUT_REF=0 逃生。fail-open 不阻断启动。
    try:
        from neurova.agent.tool_output_ref import ensure_output_ref_installed_from_env

        ensure_output_ref_installed_from_env()
    except Exception as _oref_err:  # noqa: BLE001
        logger.warning("OutputRef 装配异常（忽略）: %s", _oref_err)

    # files 元数据 SQLite 水合（产物预览计划 W1-4）：重启后上传件预览不再 404
    try:
        from neurova.api.endpoints.files_api import hydrate_files_store

        hydrate_files_store()
    except Exception as _hyd_err:  # noqa: BLE001
        logger.warning("files 元数据水合异常（忽略）: %s", _hyd_err)

    # artifact 元数据 SQLite 水合（Issue #81 断点③）：条目一丢，预览与
    # /v1/artifacts/{id}/content 全 404，而会话消息里还记着 artifact_id——
    # "文件在、条目没"同样是假成功。与 files 水合同一处、同一失败姿态。
    try:
        from neurova.api.endpoints.artifacts_api import hydrate_artifacts_store

        hydrate_artifacts_store()
    except Exception as _art_hyd_err:  # noqa: BLE001
        logger.warning("artifact 元数据水合异常（忽略）: %s", _art_hyd_err)

    # 遗留①：bootstrap 用户引导（NEUROVA_BOOTSTRAP_USER 配置时；fail-open）
    try:
        from neurova.api.bootstrap_user import ensure_bootstrap_user

        ensure_bootstrap_user()
    except Exception as _boot_err:  # noqa: BLE001 - 引导失败不阻断启动
        logger.warning("bootstrap user 引导异常（忽略）: %s", _boot_err)

    # 桌面安装包首装向导凭据（data/bootstrap_admin.ini；消费即删，fail-open）
    try:
        from neurova.api.bootstrap_user import consume_bootstrap_admin_file

        consume_bootstrap_admin_file()
    except Exception as _boot_err:  # noqa: BLE001 - 引导失败不阻断启动
        logger.warning("bootstrap_admin.ini 消费异常（忽略）: %s", _boot_err)

    # 插件 HTTP 面：把运行中的 app 交给挂载单点，并回放「已经过人第二次授权」的插件路由。
    # 授权落盘在数据根 plugins/permissions.json（人的决定不随进程走），所以这里必须真的重挂一次；
    # 不接这条，`routes_mounted` 就永远是 false，缺口也就永远不会被发现。
    # 失败不阻断启动（fail-soft），但成因必须逐条落日志——静默跳过等于静默撤权。
    try:
        from neurova.plugins import plugin_route_mount

        plugin_route_mount.setPluginApp(app)
        _mountOutcome = plugin_route_mount.startupMountPass()
        if _mountOutcome.get("refused"):
            logger.warning("插件路由启动重挂：挂载 %s 个，拒挂/跳过 %s（成因见日志）",
                           _mountOutcome.get("mounted", []), _mountOutcome["refused"])
    except Exception as _pluginMountErr:  # noqa: BLE001 - 插件面不阻断主栈启动
        logger.error("插件路由挂载装配异常（忽略，插件 HTTP 面将不可用）: %s", _pluginMountErr)

    logger.info("Routes registered")


def _register_frontend_error_log(app: FastAPI) -> None:
    """注册前端错误日志收集端点。

    这个面在 `global_auth` 白名单里（匿名写入是设计决定），所以两件事必须成立：
    ① **状态与事实一致**——只有真写进 JSONL 才回 `logged`（原实现只 `logger.warning`
    就回 "logged"，客户端被告知已记录而实际什么都没存）；② **限量**——否则任何人都能
    把这个日志文件撑爆。额度不在此另造一套：全链路唯一的限流执行点是
    `RateLimitMiddleware`（匿名请求按 client IP 记额），这里只做载荷体量/条数上限。
    归属只认服务端解析出的身份（`authenticateRequest`，与限流同一份），载荷里的
    `user_id` 一类字段进不了日志。
    """
    import json

    from fastapi import HTTPException

    from neurova import error_logger as _errorLogger
    from neurova.api.global_auth import authenticateRequest as _authenticateRequest

    maxBodyBytes = 256 * 1024
    maxEntries = 50
    maxFieldChars = 8000
    truncatableFields = ("type", "message", "stack", "url", "userAgent", "componentName")

    @app.post("/api/v1/frontend/errors")
    async def log_frontend_error(request: Request):
        raw = await request.body()
        if len(raw) > maxBodyBytes:
            raise HTTPException(status_code=413, detail=f"payload exceeds {maxBodyBytes} bytes")
        try:
            payload = json.loads(raw) if raw else None
        except Exception:  # noqa: BLE001 - 客户端错误，不回显解析器细节
            raise HTTPException(status_code=400, detail="body must be valid JSON") from None

        errors = payload if isinstance(payload, list) else [payload]
        if not errors or not all(isinstance(item, dict) for item in errors):
            raise HTTPException(status_code=422, detail="body must be an error object or a list of them")
        if len(errors) > maxEntries:
            raise HTTPException(status_code=422, detail=f"too many entries (max {maxEntries})")

        entries = []
        for item in errors:
            entry = dict(item)
            entry.pop("timestamp", None)  # 落盘时间由服务端定，不接受客户端回填
            for field in truncatableFields:
                value = entry.get(field)
                if isinstance(value, str) and len(value) > maxFieldChars:
                    entry[field] = value[:maxFieldChars]
                    entry["truncated"] = True  # 截断留痕，不静默改数据
            entries.append(entry)

        identity = _authenticateRequest(dict(request.headers)) or {}
        try:
            written = _errorLogger.write_frontend_errors(
                entries,
                user_id=identity.get("user_id"),
                metadata={"client_ip": request.client.host if request.client else "unknown"},
            )
        except Exception as exc:  # noqa: BLE001 - 内部异常文本不回给匿名调用方
            logger.error("前端错误上报落盘失败: %s", exc, exc_info=True)
            raise HTTPException(status_code=500, detail="error log write failed") from None

        if written != len(entries):
            logger.error("前端错误上报少写：期望 %d 实得 %d", len(entries), written)
            raise HTTPException(status_code=500, detail="error log write incomplete")

        logger.warning("前端错误上报已落盘: %d 条", written)
        return {"status": "logged", "count": written}


def _registerSpaStatic(app: FastAPI, staticDir: "str | Path | None" = None) -> bool:
    """把 NeurUI 构建产物挂到后端根路径（同一端口同时服务 API 与 SPA）。

    fnOS fpk 的桌面 iframe 指向 ``http://<nas>:9528/``，网关形态同理；而
    ``start_prod`` 把 ``NeurUI/dist`` 拷进 ``neurova/static`` 后没有任何消费方
    （2026-12-03 实测：桌面窗口黑屏、裸 ``GET /`` 回 ``{"detail":"Not Found"}``）。
    Windows 桌面壳由 Tauri 直读 dist 掩盖了这条断链，本函数即为那份拷贝的读端。

    目录缺席（开发态由 Vite 8100 服务前端）时保持原 404 语义，返回 False。
    """
    from fastapi.responses import FileResponse, JSONResponse

    root = Path(staticDir) if staticDir is not None else Path(__file__).resolve().parents[1] / "static"
    indexFile = root / "index.html"
    if not indexFile.is_file():
        logger.info("SPA 静态目录缺席（%s）——前端由 Vite 8100 服务，后端不挂根路由", root)
        return False

    rootResolved = root.resolve()

    #: 首段即 API/诊断面的路径维持诚实 404，不能被 SPA 回退吞成 index.html
    apiFirstSegments = {
        "v1", "api", "health", "metrics", "docs", "redoc", "openapi.json", "test",
    }

    @app.api_route("/{fullPath:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def _spaFallback(fullPath: str):
        normalized = fullPath.strip("/")
        if normalized and normalized.split("/", 1)[0] in apiFirstSegments:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        if normalized:
            candidate = (rootResolved / normalized).resolve()
            try:
                candidate.relative_to(rootResolved)
            except ValueError:  # 爬出静态根（含符号链接）一律不服务
                return JSONResponse({"detail": "Not Found"}, status_code=404)
            if candidate.is_file():
                return FileResponse(candidate)
        return FileResponse(indexFile, headers={"Cache-Control": "no-cache"})

    logger.info("SPA 静态面已挂载: %s（index.html + assets/）", root)
    return True


def _register_metrics_endpoint(app: FastAPI) -> None:
    """注册 Prometheus 指标端点

    P2-4：指标定义收口到 neurova/core/metrics.py（Counter/Histogram 全量
    埋点），此处做运行态 gauge 快照 + generate_latest 输出。

    单一事实源：本端点只负责"抓取时刷新 gauge + 输出 registry"，不得再手工
    拼接 # HELP/# TYPE 文本（历史上残留过一套死代码，制造双事实源错觉）。

    P2-7/P2-1：暴露策略由 `neurova.api.metrics_access` 决定（public/local/
    token，默认 local——只信回环，跨机抓取需显式配置）。本端点仍在
    global_auth 的公共白名单内 ——
    全局鉴权放行"未登录"，本端点再按抓取策略判来源/令牌，是两层不同的门。
    """
    from neurova.core.metrics import get_metrics as _get_prom_metrics
    from neurova.core.metrics import generate_metrics_text as _generate_metrics_text
    from neurova.api.metrics_access import check_metrics_access

    _prom = _get_prom_metrics()

    @app.get("/metrics")
    async def get_metrics(request: Request):
        # 抓取时刷新运行态快照（gauge 非常驻埋点）
        _prom.observe_state(_app_state)
        # P0-2：连接池 / 共享线程池运行态快照
        _prom.observe_pools()
        # P1-6：缓存命中率快照（只读已创建实例，不懒建）
        _prom.observe_caches()
        # Issue #65：上下文池常驻/回收快照（池是永久归档，只增不减——
        # 此前"常驻规模"在观测面上完全空白）
        _prom.observe_context_pools()
        # 工单 010/006：链路完整性读数（漏采计数 / 同名覆盖计数）此前只写不读
        _prom.observe_chain_integrity()
        # Issue #90 · T-10d：上下文域健康读数（ledger/summarizer/fold_integrity/
        # turn_identity/microcompact/tool_turns）。此前 `get_context_health()`
        # 在生产代码里**零读者**（只在测试与 manual 脚本里被读）——"写了但没人读"
        # 正是协作红线点名的断点形态，此处接上既有观测面（不新开端点）。
        _prom.observe_context_health(_app_state)

        headers = {k: v for k, v in request.headers.items()}
        allowed, reason = check_metrics_access(
            request.client.host if request.client else None, headers
        )
        if not allowed:
            logger.warning(
                "拒绝 /metrics 抓取: %s (client=%s)",
                reason,
                request.client.host if request.client else "?",
            )
            return PlainTextResponse("forbidden", status_code=403)

        return PlainTextResponse(_generate_metrics_text(), media_type="text/plain")


def _add_health_routes(app: FastAPI, app_state: AppState) -> None:
    """添加健康检查和系统统计路由"""

    @app.get("/health")
    async def health_check():
        """简单的健康检查端点

        version 为 API 版本上报面（2026-09-16 自 openapi.json 接管——文档面
        移除后 e2e/桌面壳诊断以 /health 拿版本，app.version 单源）。
        """
        return {"status": "ok", "version": app.version, "timestamp": time.time()}

    @app.get("/health/detailed")
    async def detailed_health(request: Request):
        """详细的健康检查（读周期调度维护的缓存）。

        修前每请求现场跑全部检查：慢检查会把请求延迟和事件循环一起拖住，而
        `interval` 参数全仓零消费。现在由 lifespan 起的调度按 interval 刷新；
        本端点只读缓存，并用 `cached` 如实标注这一份是不是缓存值。冷启动尚无
        读数时现场跑一次（`cached=false`），避免开局返回 unknown。

        暴露面与 /metrics 同一套三档策略（`NEUROVA_HEALTH_ACCESS`，默认
        local）：详细报告含路径级读数，不能因为"健康检查"名字就默认匿名开放。
        """
        from fastapi import HTTPException

        from neurova.api.metrics_access import check_health_access

        clientHost = request.client.host if request.client else None
        allowed, reason = check_health_access(clientHost, dict(request.headers))
        if not allowed:
            logger.warning("拒绝 /health/detailed: %s (client=%s)", reason, clientHost or "?")
            raise HTTPException(status_code=403, detail="forbidden")
        checker = app_state.health_checker
        if not checker:
            return {"status": "unknown", "message": "Health checker not available",
                    "cached": False}
        cached = bool(checker.get_all_results())
        if not cached:
            await asyncio.to_thread(checker.run_all_checks)
        report = checker.get_report()
        report["cached"] = cached
        return report

    @app.get("/api/v1/status")
    async def get_status():
        """获取系统状态"""
        return {
            "status": "running",
            "uptime": app_state.get_uptime(),
            "agents": len(app_state.agents),
            "version": "1.0.0",
            "timestamp": time.time(),
        }










def create_app(
    config: Optional[Dict[str, Any]] = None,
    host: str = "127.0.0.1",
    port: int = 8000,
    debug: bool = False,
    **kwargs,
) -> FastAPI:
    """
    创建 FastAPI 应用

    参数:
        config: 应用配置
        host: 监听地址
        port: 监听端口
        debug: 调试模式

    Returns:
        FastAPI 应用实例
    """
    global _app_state, _app_instance

    # Proactor accept 守护（启动层装配）：Windows 上客户端在 accept 完成的瞬间
    # 异常断开（RST）会让 CPython 把监听套接字整只关掉（WinError 64/995，
    # 实测 2026-10-06 17:51 logs/server.log——进程存活但拒绝一切新连接）。
    # 所有 uvicorn 服务入口都汇经 create_app，在此统一装配一次即可；幂等，
    # 非 Windows 无操作。
    from neurova.core.proactor_accept_guard import installProactorAcceptGuard

    installProactorAcceptGuard()

    # 单例模式（审计 P2-H6：检查在锁内完成——原锁外 check-then-act 模式
    # 脆弱；CPython 下良性但不应依赖实现细节）
    with _state_lock:
        if _app_instance is not None:
            return _app_instance

        # 创建应用状态
        _app_state = AppState()
        _app_state.config = config or {}
        _app_state.config.update({"host": host, "port": port, "debug": debug})

        # 创建 FastAPI 应用
        app = FastAPI(
            title="Neurova API",
            description="Neurova - 智能 Agent 系统 API",
            version="1.0.0",
            # API 文档面移除（2026-09-16）：Swagger/ReDoc/openapi 全链路零消费者
            # （前端不链、桌面壳不链、无代码依赖），对终端用户是死面，且随后端
            # 0.0.0.0 监听把完整 API 面暴露到局域网。API 版本上报归 /health。
            docs_url=None,
            redoc_url=None,
            openapi_url=None,
        )

        # 设置中间件
        from neurova.api.middleware import setup_middleware

        setup_middleware(app)

        # 注册路由
        _register_routes(app, _app_state)

        # ACP P2 卡 C2：外部编码代理只读工具 MCP server（streamable-http，双鉴权
        # fail-closed）。运输为每请求独立 session manager（mcp_server_api 同构接法，
        # 无 app 级 lifespan 需要驱动）。挂载点在 /v1/mcp 之下——Starlette Mount
        # 前缀先注册先命中，必须先挂深路径 /v1/mcp/agent-tools，再挂 /v1/mcp 本体，
        # 否则深路径会被本体 Mount 吞掉后在其子应用里 404。另：Mount 的前缀正则带
        # 尾斜杠，**无尾斜杠**的 /v1/mcp/agent-tools 会被 /v1/mcp 本体 Mount 先截走
        # （在其子应用里 404），故补一条同路径 307 归一路由——两种写法都落到本面，
        # 与 /v1/mcp 本体（父级 redirect_slashes 补斜杠）行为一致。
        # 挂载失败不阻断启动但必须出声（静默跳过等于静撤开放面）。
        try:
            from fastapi.responses import RedirectResponse

            from neurova.mcp_agent_tools_server import build_agent_tools_mcp_asgi

            # 注意：处理函数**不写返回注解**——RedirectResponse 是函数内局部导入，
            # 写成注解会让 FastAPI 的 openapi 生成期解析到不可解析的 ForwardRef，
            # 整个 app.openapi() 当场炸（test_openapiNoLongerAdvertisesUnhonouredParameters 实测）。
            @app.api_route("/v1/mcp/agent-tools", methods=["GET", "POST", "DELETE"])
            async def _agentToolsMcpSlashRedirect():
                return RedirectResponse(url="/v1/mcp/agent-tools/", status_code=307)

            app.mount("/v1/mcp/agent-tools", build_agent_tools_mcp_asgi())
            logger.info("Agent tools MCP server mounted at /v1/mcp/agent-tools")
        except Exception as _atMountErr:  # noqa: BLE001
            logger.error("外部代理工具 MCP server 挂载异常（MCP 面将不可用）: %s", _atMountErr)

        # G4/M0：本体 MCP server（streamable-http，双鉴权 fail-closed）——
        # 本体四动词/事实写入以 MCP tools 开放（补全设计 §3.0）；挂载失败不阻断
        # 启动但必须出声（静默跳过等于静撤开放面）。
        try:
            from neurova.mcp_ontology_server import build_ontology_mcp_asgi

            _mcp_asgi, _mcp_lifespan = build_ontology_mcp_asgi()
            app.mount("/v1/mcp", _mcp_asgi)
            _app_state.ontology_mcp_lifespan = _mcp_lifespan
            _app_state.ontology_mcp_asgi = _mcp_asgi
            logger.info("Ontology MCP server mounted at /v1/mcp")
        except Exception as _mcpMountErr:  # noqa: BLE001
            logger.error("本体 MCP server 挂载异常（MCP 面将不可用）: %s", _mcpMountErr)
            _app_state.ontology_mcp_lifespan = None
            _app_state.ontology_mcp_asgi = None

        # 注册健康检查路由
        _add_health_routes(app, _app_state)

        # 注册前端错误日志
        _register_frontend_error_log(app)

        # 注册指标端点
        _register_metrics_endpoint(app)

        # 测试端点（审计 P2-H6：仅 debug 模式注册——诊断端点无鉴权，
        # 生产 app 不应暴露）
        if debug:

            @app.get("/test")
            async def test_simple_endpoint():
                """最简单的测试端点"""
                return {"status": "ok", "message": "Neurova API is running"}

            @app.post("/test")
            async def test_post_direct():
                """直接在 app 上注册的 POST 端点（用于诊断）"""
                return {"status": "ok", "method": "POST"}

        # 注册启动/关闭事件
        @app.on_event("startup")
        async def startup_event():
            try:
                # G4/M0：本体 MCP server 的 session_manager task group（mount 的
                # 子 Starlette lifespan 不自动跑，手动驱动）。
                lifespan_cm = getattr(_app_state, "ontology_mcp_lifespan", None)
                if lifespan_cm is not None:
                    from contextlib import AsyncExitStack

                    _app_state.ontology_mcp_stack = AsyncExitStack()
                    await _app_state.ontology_mcp_stack.enter_async_context(
                        lifespan_cm(_app_state.ontology_mcp_asgi))
            except Exception as e:
                logger.error("本体 MCP server lifespan 启动异常（MCP 面将不可用）: %s", e)
            try:
                await _on_startup(_app_state)
            except Exception as e:
                # lifespan 内的启动崩溃 uvicorn 会静默退出，start_server 的
                # except 捕不到——必须在故障点上报远程错误日志（尽力而为）。
                try:
                    from neurova.core.crash_report import report_startup_failure

                    report_startup_failure(e, stage="lifespan-startup")
                except Exception:
                    pass
                raise
            # 将 LLM Provider 同步到全局 LLMRouter，使多模态路由可用（P0-#4）
            try:
                from neurova.llm.llm_router import sync_llm_router

                sync_llm_router()
            except Exception as e:  # noqa: BLE001
                logger.warning("LLMRouter 同步失败（多模态路由将惰性初始化）: %s", e)
            # W3：状态事件桥（缺省 off）＋企业源 interval 同步注册——启动钩子在此
            # 一处装配，各自 fail-soft 不互相拖垮
            try:
                from neurova.knowledge.state_event_bridge import StateEventBridge

                from neurova.knowledge.foundation import get_knowledge_fact_store

                _bridge = StateEventBridge(get_knowledge_fact_store())
                _app_state.state_event_bridge = _bridge
                _bridge.start()
            except Exception as e:  # noqa: BLE001
                logger.warning("状态事件桥启动失败（事件→状态写入将不可用）: %s", e)
            try:
                from neurova.agent.scheduler import init_scheduler

                from neurova.knowledge.enterprise.registry import registerIntervalSyncs

                from neurova.knowledge.foundation import get_knowledge_fact_store

                registered = registerIntervalSyncs(init_scheduler(),
                                                   store=get_knowledge_fact_store())
                if registered:
                    logger.info("企业源 interval 同步已注册 %d 个 job", registered)
            except Exception as e:  # noqa: BLE001
                logger.warning("企业源 interval 同步注册失败（持续同步将不可用）: %s", e)

        @app.on_event("shutdown")
        async def shutdown_event():
            try:
                stack = getattr(_app_state, "ontology_mcp_stack", None)
                if stack is not None:
                    await stack.aclose()
            except Exception as e:  # noqa: BLE001
                logger.error("本体 MCP server lifespan 关闭异常: %s", e)
            await _on_shutdown(_app_state)

        _app_instance = app
        logger.info("FastAPI application created")

        # 批次3：产物文件访问从匿名 StaticFiles 挂载收口为 generation 路由内的
        # 鉴权端点 GET /api/v1/generation/files/{name}（Bearer 或 ?access_token=，
        # 账本属主校验）。此处仅预创建目录，不再 mount。
        try:
            from neurova.api.endpoints.generation import GENERATION_OUTPUT_DIR as _gen_dir

            _gen_dir.mkdir(parents=True, exist_ok=True)
        except Exception as _e:  # noqa: BLE001 — 目录创建失败不影响主服务
            logger.warning("generation files 目录预创建失败: %s", _e)

        # fnOS/网关形态：同端口 9528 兼服 NeurUI（start_prod 拷入 neurova/static）。
        # 必须在**所有 API/诊断路由注册之后**挂，不然回退路由会抢走 API 首命中。
        try:
            _registerSpaStatic(app)
        except Exception as _spaErr:  # noqa: BLE001 — 静态面失败不得拖垮 API
            logger.error("SPA 静态面挂载失败（前端将由 Vite 服务）: %s", _spaErr)

        return app


def run_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    debug: bool = False,
    reload: bool = False,
    workers: int = 1,
    **kwargs,
) -> None:
    """
    运行 FastAPI 服务器

    参数:
        host: 监听地址
        port: 监听端口
        debug: 调试模式
        reload: 自动重载
        workers: 工作进程数
    """
    # 加载环境变量（.env 装配单源在 config.loadEnvFile，start_server.py 同源调用）
    config.loadEnvFile()

    # 从环境变量读取配置
    host = config.get("NEUROVA_HOST", host)
    port = config.get_int("NEUROVA_PORT", port)
    debug = config.get_bool("NEUROVA_DEBUG", False) or debug

    # 端口预检先于应用装配：uvicorn 的次序是 lifespan 先跑完再 bind，
    # 全量装配（Agent/LLM/DB）之后才失败等于把唯一有用的信息埋进日志尾部。
    # 与 start_server.py / guest_agent 同源判据（neurova.core.port_guard）。
    from neurova.core.port_guard import preflightPortAvailable

    preflightPortAvailable(host, port)

    # 创建应用
    app = create_app(host=host, port=port, debug=debug)

    logger.info("Starting server on %s:%s", host, port)

    # 运行服务器
    uvicorn.run(
        "neurova.api.app:create_app",
        host=host,
        port=port,
        reload=reload,
        workers=workers,
        log_level="debug" if debug else "info",
        factory=True,
        **config.proxyUvicornArgs(),
    )


def get_app() -> Optional[FastAPI]:
    """
    获取或创建 FastAPI 应用实例（单例模式，防止双重初始化）

    Returns:
        FastAPI 应用实例
    """
    global _app_instance
    if _app_instance is None:
        return create_app()
    return _app_instance


def get_app_state() -> Optional[AppState]:
    """获取应用状态"""
    return _app_state


# 入口点
if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Neurova API Server")
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind")
    parser.add_argument("--port", type=int, default=8000, help="Port to bind")
    parser.add_argument("--debug", action="store_true", help="Debug mode")
    parser.add_argument("--reload", action="store_true", help="Auto reload")
    args = parser.parse_args()

    # 配置日志
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    run_server(
        host=args.host,
        port=args.port,
        debug=args.debug,
        reload=args.reload,
    )

