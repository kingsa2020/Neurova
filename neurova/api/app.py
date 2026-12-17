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
import os
import threading
import time
from typing import Any, Dict, Optional

import uvicorn
from fastapi import FastAPI
# 再导出：状态与装配助手单源见 app_state（批次 5）；保留历史路径不破
from neurova.api.app_state import (
    AGENT_SHUTDOWN_TIMEOUT,  # noqa
    AppState,  # noqa
    _initialize_components,  # noqa （app_lifecycle 的 to_thread 目标，历史路径保留）
    _register_core_modules,  # noqa
    _schedule_channel_bootstrap,  # noqa
    _schedule_mcp_bootstrap,  # noqa
)
# 再导出：健康检查注册已迁出（批次 5）
from neurova.api.health_checks import (
    _make_database_health_check,  # noqa
    _register_default_health_checks,  # noqa
)
from neurova.api.app_registry import (
    _add_health_routes,
    _register_frontend_error_log,
    _register_metrics_endpoint,
    _register_routes,
    _registerSpaStatic,
)
from neurova.api.app_lifecycle import (  # noqa
    _on_shutdown,
    _on_startup,
    startBackgroundBootstraps,
    syncRouterOnStartup,
)

logger = get_logger(__name__)

__all__ = ['AGENT_SHUTDOWN_TIMEOUT', 'AppState', '_initialize_components', '_make_database_health_check', '_on_shutdown', '_on_startup', '_register_core_modules', '_register_default_health_checks', '_schedule_channel_bootstrap', '_schedule_mcp_bootstrap']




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
        _register_metrics_endpoint(app, _app_state)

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
            # 将 Provider 同步到全局 LLMRouter（失败只告警，P0-#4）
            syncRouterOnStartup()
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
            # 首启后台装配（可选运行库/模型预取；fail-soft，不阻塞启动）
            startBackgroundBootstraps()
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
    # AGENTS §0：清理宿主代理变量，避免 NO_PROXY 的 CIDR/IPv6 令 httpx 假故障
    config.clearProxyEnv()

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

    log_level = "debug" if debug else "info"
    if reload or workers > 1:
        # 子进程无法继承内存里的 app 实例：交环境感知 factory 恢复配置口径
        uvicorn.run(
            "neurova.api.app:_createAppFromEnv",
            host=host,
            port=port,
            reload=reload,
            workers=workers,
            log_level=log_level,
            factory=True,
            **config.proxyUvicornArgs(),
        )
        return
    # 单进程：复用已创建的 app 对象，不再按 import string 二次装配
    uvicorn.run(
        app,
        host=host,
        port=port,
        reload=False,
        workers=1,
        log_level=log_level,
        **config.proxyUvicornArgs(),
    )


def _createAppFromEnv() -> FastAPI:
    """uvicorn 多进程/reload 子进程的 app 工厂：经环境变量恢复 host/port/debug。

    原 run_server 让 uvicorn 以无参 `create_app` factory 启动；workers>1 或
    reload 时子进程重新 import 模块，`_app_instance` 为空，create_app() 回退
    默认 127.0.0.1:8000——父进程配置的 host/port/debug 全部丢失。
    """
    return create_app(
        host=config.get("NEUROVA_HOST", "127.0.0.1"),
        port=config.get_int("NEUROVA_PORT", 8000),
        debug=config.get_bool("NEUROVA_DEBUG", False),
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

