# -*- coding: utf-8 -*-
"""应用装配：路由/端点注册与静态面（自 app.py 迁出，批次 5 第四刀）。

本模块只搬运装配顺序，不持状态：app 对象与 AppState 由 app.py 的
create_app 注入，端点注册表（endpoints.ENDPOINT_MODULES）仍是挂载单源。
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from neurova.core.logger import get_logger

from neurova.api.app_state import AppState

logger = get_logger(__name__)

#: 路由上下文预热用的合成路径：不应命中任何真实端点，只驱动各 included router
#: 的惰性候选构建（FastAPI 0.165 的 `_IncludedRouter.effective_candidates`）。
ROUTE_WARM_SCOPE_PATH = "/__neurova_route_warm__"


def warmRouteMatching(app: FastAPI) -> None:
    """预热 FastAPI 惰性路由上下文（启动期后台线程调用，避免阻塞首请求）。

    实测（2026-12-25，FastAPI 0.165.2）：完整应用首次匹配 `/health` 时逐层
    构建全部 101 个 included router 的 dependant/model field（1422 个路由上下文），
    消耗约 1.0s；之后同一路由仅 3ms。本函数用不命中任何端点的合成 HTTP scope
    走一遍全部顶层路由的 `matches()`，把该成本从首个健康检查/首请求前移到
    启动期（与核心组件初始化并行）。只读路由表，不触发 handler；失败不阻断启动。
    """
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": ROUTE_WARM_SCOPE_PATH,
        "raw_path": ROUTE_WARM_SCOPE_PATH.encode("utf-8"),
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 0),
        "server": ("127.0.0.1", 0),
    }
    for route in list(getattr(app.router, "routes", []) or []):
        try:
            route.matches(scope)
        except Exception as exc:  # noqa: BLE001 - 预热失败只延迟到首请求，不阻断启动
            logger.debug("路由上下文预热跳过 %s: %s", type(route).__name__, exc)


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


def _register_metrics_endpoint(app: FastAPI, app_state: AppState) -> None:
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
        _prom.observe_state(app_state)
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
        _prom.observe_context_health(app_state)
        # HS-18：Q1 进化/记忆作业队列指标（深度/重试/DLQ）
        _prom.observe_evolution_queue()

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


def mountMcpSurfaces(app: FastAPI, app_state: AppState) -> None:
    """挂载 MCP 服务面（agent-tools 只读面 / 实时桌面受治理面 / 本体面）。

    挂载顺序约定：Starlette Mount 前缀先注册先命中，必须先挂深路径
    `/v1/mcp/agent-tools`、`/v1/mcp/desktop-realtime`，再挂 `/v1/mcp` 本体，否则
    深路径会被本体 Mount 吞掉后在其子应用里 404。Mount 前缀正则带尾斜杠，无尾斜杠
    写法会被 `/v1/mcp` 本体先截走，故每个深路径补一条同路径 307 归一路由（处理函数
    不写返回注解，避免 FastAPI openapi 生成期解析到局部导入的 ForwardRef；307 归一
    与 Mount 同路径不进入 OpenAPI schema，否则自动生成重复 Operation ID）。挂载失败
    不阻断启动但必须出声（静默跳过等于静撤开放面）。
    """
    from fastapi.responses import RedirectResponse

    try:
        from neurova.mcp_agent_tools_server import build_agent_tools_mcp_asgi

        @app.api_route("/v1/mcp/agent-tools", methods=["GET", "POST", "DELETE"],
                       include_in_schema=False)
        async def _agentToolsMcpSlashRedirect():
            return RedirectResponse(url="/v1/mcp/agent-tools/", status_code=307)

        app.mount("/v1/mcp/agent-tools", build_agent_tools_mcp_asgi())
        logger.info("Agent tools MCP server mounted at /v1/mcp/agent-tools")
    except Exception as _atMountErr:  # noqa: BLE001
        logger.error("外部代理工具 MCP server 挂载异常（MCP 面将不可用）: %s", _atMountErr)

    try:
        from neurova.mcp_realtime_desktop_server import (
            build_realtime_desktop_mcp_asgi,
        )

        @app.api_route("/v1/mcp/desktop-realtime", methods=["GET", "POST", "DELETE"],
                       include_in_schema=False)
        async def _desktopRealtimeMcpSlashRedirect():
            return RedirectResponse(url="/v1/mcp/desktop-realtime/", status_code=307)

        app.mount("/v1/mcp/desktop-realtime", build_realtime_desktop_mcp_asgi())
        logger.info("Desktop realtime MCP server mounted at /v1/mcp/desktop-realtime")
    except Exception as _drMountErr:  # noqa: BLE001
        logger.error("实时桌面 MCP server 挂载异常（MCP 面将不可用）: %s", _drMountErr)

    try:
        from neurova.mcp_ontology_server import build_ontology_mcp_asgi

        _mcp_asgi, _mcp_lifespan = build_ontology_mcp_asgi()
        app.mount("/v1/mcp", _mcp_asgi)
        app_state.ontology_mcp_lifespan = _mcp_lifespan
        app_state.ontology_mcp_asgi = _mcp_asgi
        logger.info("Ontology MCP server mounted at /v1/mcp")
    except Exception as _mcpMountErr:  # noqa: BLE001
        logger.error("本体 MCP server 挂载异常（MCP 面将不可用）: %s", _mcpMountErr)
        app_state.ontology_mcp_lifespan = None
        app_state.ontology_mcp_asgi = None
