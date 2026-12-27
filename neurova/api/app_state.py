# -*- coding: utf-8 -*-
"""应用状态与装配助手单源（自 app.py 迁出，批次 5 第三刀）。

事件队列/生命周期组合（create_app 与 _register_routes）仍留 app.py；
本模块独占状态结构与启动装配助手。`app.py` 再导出全部历史路径
（`from neurova.api.app import AppState` 不破）。
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from typing import Any, Dict, Optional

from neurova.core.logger import get_logger
from neurova.core.data_root import dataPath
from neurova.api.health_checks import _register_default_health_checks

logger = get_logger(__name__)

# 关闭超时保护: agent.shutdown() 含睡眠整理/缓冲刷新等可能长时间阻塞的操作，
# 无超时会令服务器无法退出（测试与生产 Ctrl+C 均会挂起）。
AGENT_SHUTDOWN_TIMEOUT = float(os.getenv("NEUROVA_AGENT_SHUTDOWN_TIMEOUT", "30"))

class AppState:
    """应用全局状态"""

    def __init__(self):
        self.startup_manager = None
        self.health_checker = None
        self.agents: Dict[str, Any] = {}  # agent_id -> Agent instance
        # AppState.llm_client 假位已删除（P1-14，教义第 6 条）：全仓从未给它
        # 装配过非 None 值，唯一消费者（冲突裁决 LLM 意见端点）因此恒 503。
        # LLM 客户端的唯一事实源是各 Agent 的 `agent.llm_client`。
        self.provider_manager = None
        self.llm_router = None
        # G4/M0：本体 MCP server 的 lifespan 上下文与驱动栈（挂载失败为 None）
        self.ontology_mcp_lifespan = None
        self.ontology_mcp_asgi = None
        self.ontology_mcp_stack = None
        self.channel_manager = None
        self.admin_service = None
        self.resource_quota_manager = None
        # skill_pool_manager 属性随孤岛退役删除（2026-09-15：赋值后全仓零读取方）
        self.user_group_manager = None
        self.token_manager = None
        self.tts_manager = None
        self.asr_manager = None
        self.audio_engine = None
        # ASR 惰性引擎后台预热任务（与其它常驻任务同一启停纪律：句柄进 AppState，关停 cancel）
        self.asr_warmup_task = None
        self.voice_engines: Dict[str, Any] = {}  # engine_type -> VoiceEngine instance
        self.sleep_manager = None
        self.shutdown_guard = None
        # MCP bootstrap 后台任务的句柄：关停时要靠它把任务收敛掉，否则在关停之后
        # 才建出的会话已经没有关的窗口（只写不读的属性即断点，见教义 §2）
        self.mcp_bootstrap_task = None
        # 知识索引周期维护任务：与 MCP 同一条纪律——启停成对，不然关停时
        # 只留下一个没人等待的常驻 task。
        self.kb_index_task = None
        # 入站持久队列常驻消费者：与 kb_index_task 同一启停纪律。
        self.kb_ingest_task = None
        # 记忆后台作业消费者：启动恢复 in-flight，并按落盘作用域执行。
        self.memory_jobs_task = None
        self.kb_ingest_mqtt_task = None
        # 企微会话存档常驻拉取（批 C7c，方案 §8：默认关、NEUROVA_WECOM_ARCHIVE_WORKER=on
        # 启用）：同一启停纪律，关停时 cancel 并等待。
        self.wecom_archive_task = None
        # 协作 Outbox 排空循环：与上面两条同一启停纪律（关停时 cancel 并等待）。
        self.outbox_drain_task = None
        # 知识摄取队列排水循环、飞书 KB 定时同步循环与渠道启动装配任务：
        # 同一启停纪律（F-30，句柄必须存进 AppState 并在关停 cancel+await）。
        self.ingress_drain_task = None
        self.kbsync_task = None
        self.channel_bootstrap_task = None
        self.start_time: float = time.time()
        self.config: Dict[str, Any] = {}
        self._lock = threading.RLock()

    def get_agent(self, agent_id: str = None) -> Optional[Any]:
        """获取 Agent 实例——解析口径单源在 `neurova.api.endpoints`。

        这里曾经自持一份 `self.default_agent_id`（`__init__` 赋死 `"default"`，全仓
        无人改写），而"切换默认 Agent"写的是 `_app_state["default_agent_id"]`：两份
        各持一半，同一个问题两个答案。属性随本行收口删除，不再留"两边都留着靠同步脚本"
        的平行体系（教义第 6 条）。
        """
        from neurova.api.endpoints import get_agent_instance

        return get_agent_instance(agent_id or "")

    def add_agent(self, agent_id: str, agent: Any) -> None:
        """添加 Agent 实例"""
        with self._lock:
            self.agents[agent_id] = agent

    def remove_agent(self, agent_id: str) -> bool:
        """移除 Agent 实例"""
        with self._lock:
            if agent_id in self.agents:
                del self.agents[agent_id]
                return True
            return False

    def get_uptime(self) -> float:
        """获取运行时间（秒）"""
        return time.time() - self.start_time


def _initialize_components(app_state: AppState) -> None:
    """
    初始化核心组件
    """
    logger.info("Initializing core components...")

    # 初始化启动管理器
    try:
        from neurova.core.startup_manager import StartupManager

        app_state.startup_manager = StartupManager()
    except Exception as e:
        logger.warning("StartupManager init failed: %s", e)

    # 初始化健康检查器
    try:
        from neurova.core.health_checker import HealthChecker

        app_state.health_checker = HealthChecker()
        _register_default_health_checks(app_state.health_checker)
    except Exception as e:
        logger.warning("HealthChecker init failed: %s", e)

    # 初始化 LLM Provider Manager
    try:
        from neurova.llm.provider_manager import get_provider_manager

        app_state.provider_manager = get_provider_manager()
    except Exception as e:
        logger.warning("LLMProviderManager init failed: %s", e)

    # 初始化 LLM Router
    try:
        from neurova.llm.llm_router import LLMRouter

        app_state.llm_router = LLMRouter()
    except Exception as e:
        logger.warning("LLMRouter init failed: %s", e)

    # 初始化 Channel Manager
    try:
        from neurova.channels.manager import ChannelManager

        app_state.channel_manager = ChannelManager.get_instance()
        # 渠道入站统一路由到 agent（补齐"消息通路"：否则飞书/钉钉/微信等消息
        # 收进来无人接、无回复）。幂等，注册一个常驻 handler。
        from neurova.channels.channel_router import install_channel_router

        install_channel_router(app_state.channel_manager)
    except Exception as e:
        logger.warning("ChannelManager init failed: %s", e)

    # 初始化 Admin Service
    try:
        from neurova.admin.admin_service import AdminService

        admin_storage = dataPath("admin")
        app_state.admin_service = AdminService(storage_dir=admin_storage)
    except Exception as e:
        logger.warning("AdminService init failed: %s", e)

    # 初始化 Token Manager
    try:
        from neurova.security.neu_token_manager import NEUTokenManager

        app_state.token_manager = NEUTokenManager()
    except Exception as e:
        logger.warning("NEUTokenManager init failed: %s", e)

    # agent 布局迁移（2026-11-24 拍板）：启动**不做**任何自动扫描/迁移。
    # v2→v3 分区切换由管理员在 agent 管理页手动触发（POST /v1/agents/
    # layout/migration/scan），或停机后跑 scripts/migrate_agent_layout_v3.py；
    # 未迁移的 agent 由 get_agent_root_dir 的 v2 兼容位继续服务（零停机）。
    # 必须在任何 agent 加载/默认 agent 初始化之前执行的旧逻辑已随迁移器
    # 移除——v3 解析器对未迁移目录的兼容读取替代了它。

    # 默认 Agent 工作区（根由 neurova.core.agent_workspaces 单源给出）
    from neurova.core.agent_workspaces import get_agent_workspace_dir

    # 默认 agent 的身份字面量单源在 endpoints 包（解析侧与登记侧共用同一个串，
    # 否则"未指名解析"找不到刚登记上去的那一位）
    from neurova.api.endpoints import DEFAULT_AGENT_ID

    default_workspace = str(get_agent_workspace_dir(DEFAULT_AGENT_ID))

    # 初始化默认 Agent
    try:
        from neurova.agent_core import Agent
        from neurova.api.agent_config_adapter import (
            agentConfigFromSaved,
            loadAgentSavedConfig,
        )

        os.makedirs(default_workspace, exist_ok=True)

        # F-20/F-41：默认 Agent 启动重建复用与已存盘 Agent 同一配置适配器——
        # workspace agent_config.json 为主、agents.json 登记补缺，回填 owner/
        # group/personality/constitution/温度/最大令牌/TTS 全字段（此前只读
        # name/model/provider/description，重启丢 owner 致非 admin 被拒）。
        _saved_cfg = loadAgentSavedConfig(DEFAULT_AGENT_ID)

        if _saved_cfg.get("model"):
            _default_llm_provider = _saved_cfg.get("provider") or ""
            _default_llm_model = _saved_cfg.get("model")
            logger.info(
                "Default Agent 使用已保存配置: provider=%s model=%s",
                _default_llm_provider,
                _default_llm_model,
            )
        else:
            from neurova.api.app import _get_default_llm
            _default_llm_provider, _default_llm_model = _get_default_llm()

        config = agentConfigFromSaved(
            _saved_cfg,
            DEFAULT_AGENT_ID,
            default_workspace,
            defaultName="Neurova",
            defaultModel=_default_llm_model,
            defaultProvider=_default_llm_provider,
        )
        agent = Agent(config=config)
        app_state.add_agent(DEFAULT_AGENT_ID, agent)
        logger.info("Default Agent initialized")
    except Exception as e:
        logger.warning("Default Agent init failed: %s", e)

    # 加载已持久化的 agent（独立于默认 Agent 初始化，确保即使默认 Agent 失败也能加载已有 agent）
    from neurova.api.app import _load_saved_agents
    _load_saved_agents(app_state)

    # 初始化 TTS Manager
    try:
        import os as _os

        from neurova.tts.manager import TTSConfig, TTSManager

        # 启动性能（2026-09-09）：默认 lazy_release=on（启动跳过引擎加载，
        # 首次合成按需初始化）；env 部署级开关优先，config 键其次。
        from neurova.api.app import _resolve_tts_lazy_release
        lazy_release = _resolve_tts_lazy_release(
            _os.environ.get("NEUROVA_TTS_LAZY_RELEASE", ""),
            app_state.config.get("tts_lazy_release"),
        )
        _ttl_env = _os.environ.get("NEUROVA_TTS_RELEASE_TTL", "").strip()
        tts_config = TTSConfig(
            engine=app_state.config.get("tts_engine", "auto"),
            model_path=app_state.config.get("tts_model_path"),  # None = 自动检测
            tokenizer_path=app_state.config.get("tts_tokenizer_path"),  # None = 自动检测
            auto_download=app_state.config.get("tts_auto_download", False),
            voice=app_state.config.get("tts_voice", "zh-CN-XiaoxiaoNeural"),
            lazy_release=lazy_release,
            release_ttl_sec=int(_ttl_env or app_state.config.get("tts_release_ttl_sec", 600)),
        )
        app_state.tts_manager = TTSManager(config=tts_config)
    except Exception as e:
        logger.warning("TTSManager init failed: %s", e)

    # 初始化 ASR Manager（可选）
    try:
        from neurova.asr.manager import ASRConfig, ASRManager

        asr_config = ASRConfig(
            engine=app_state.config.get("asr_engine", "auto"),
            model_path=app_state.config.get("asr_model_path"),  # None = 自动检测
            auto_download=app_state.config.get("asr_auto_download", True),
        )
        app_state.asr_manager = ASRManager(asr_config)
        logger.info("ASR Manager init success (engine=%s)", asr_config.engine)
    except Exception as e:
        logger.warning("ASR Manager init failed: %s", e)

    logger.info("Core components initialized")


def _register_core_modules(app_state: AppState) -> None:
    """注册核心模块到启动管理器"""
    if not app_state.startup_manager:
        return

    sm = app_state.startup_manager

    # 注册各模块（如果可用）
    try:
        from neurova.core.module_system import Module

        class AgentModule(Module):
            def _on_start(self):
                pass

            def _on_stop(self):
                # Agent 关闭统一由异步 _on_shutdown() 负责（真正 await shutdown 并带超时），
                # 且其先于 startup_manager.stop() 执行。本钩子是同步的、运行在事件循环
                # 线程内，无法 await 协程——在此调用 agent.shutdown() 只会创建出被
                # 丢弃的协程（资源不释放 + never-awaited 警告），故显式不作为。
                pass

        sm.register_module("agent", AgentModule, dependencies=[])
    except Exception as e:
        logger.warning("Failed to register agent module: %s", e)


def _schedule_channel_bootstrap(app_state: AppState):
    """渠道启动装配后台化（对齐 _schedule_mcp_bootstrap 先例）。

    适配器工厂含同步网络工作（iLink 认证等），后台 create_task 执行不阻塞
    /health 就绪；失败仅告警。未注册渠道时零开销。"""

    async def _run():
        try:
            from neurova.api.endpoints.channel_config import bootstrap_channel_adapters

            if app_state.channel_manager is None:
                return
            await bootstrap_channel_adapters(app_state.channel_manager)
        except Exception as e:  # noqa: BLE001
            logger.warning("渠道启动装配失败（不影响其他服务）: %s", e)

    try:
        task = asyncio.create_task(_run(), name="channel-bootstrap")
    except RuntimeError as exc:
        logger.debug("无运行中事件循环，跳过渠道启动任务: %s", exc)
        return None
    task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
    return task


def _schedule_mcp_bootstrap(app_state: AppState):
    """MCP bootstrap 后台化（启动性能 2026-09-09）。

    npx 拉起 filesystem server 实测 13.6s，原同步 await 把 /health 就绪时间
    整体拖后。改为 create_task 后台连接，不阻塞 startup 事件；完成后把已连
    接客户端补挂到启动期已存在 agent 的 ToolRouter——否则后台化后默认 agent
    永远拿不到 MCP 工具（原同步路径同样存在此断链：agent init_tools 先于
    bootstrap 完成，attach 时 _clients 还是空的）。失败仅告警，不阻断启动。
    """

    async def _run():
        try:
            from neurova.tool_layers.mcp_bootstrap import (
                attach_bootstrapped_clients,
                bootstrap_mcp,
            )

            results = await bootstrap_mcp()
            logger.info("MCP bootstrap: %s", results)

            for agent_id, agent in list(app_state.agents.items()):
                router = getattr(agent, "tool_router", None)
                if router is None:
                    continue
                try:
                    attach_bootstrapped_clients(router, agent=agent)
                except Exception as e:  # noqa: BLE001 - 单个 agent 挂载失败不拖垮整体
                    logger.debug("MCP attach to agent '%s' skipped: %s", agent_id, e)
        except Exception as e:  # noqa: BLE001 - bootstrap 失败不阻断启动
            logger.warning("MCP bootstrap skipped: %s", e)

    return asyncio.create_task(_run(), name="mcp-bootstrap")
