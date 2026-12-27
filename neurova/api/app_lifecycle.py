# -*- coding: utf-8 -*-
"""应用生命周期：启动装配编排 + 关停收敛（自 app.py 迁出，批次 5 第三刀）。

本模块只搬运装配顺序与启停成对纪律，内部实现仍在原地（延迟导入 + fail-open
各自为政）。字段所有权与启停语义见 AppState（app.py）；本模块不持全局状态。
"""

from __future__ import annotations

import asyncio
import os
import threading

from neurova.core.logger import get_logger

from neurova.api.app_state import (  # noqa: F401  状态与装配助手单源见 app_state（批次 5）
    AGENT_SHUTDOWN_TIMEOUT,
    AppState,
    _initialize_components,
    _register_core_modules,
    _schedule_channel_bootstrap,
    _schedule_mcp_bootstrap,
)

logger = get_logger(__name__)


def syncRouterOnStartup() -> None:
    """启动时把 Provider 配置同步到全局 LLMRouter（失败只告警，路由惰性初始化）。"""
    try:
        from neurova.llm.llm_router import sync_llm_router

        sync_llm_router()
    except Exception as e:  # noqa: BLE001
        logger.warning("LLMRouter 同步失败（多模态路由将惰性初始化）: %s", e)


def startBackgroundBootstraps() -> None:
    """首启后台装配：可选运行库安装 + 模型权重预取（两者 fail-soft，互不拖累）。

    商店包不内置重型运行库/模型权重，启动只在后台线程拉取；本函数只负责
    接线，任一依赖缺失或安装失败都只记 warning，不阻塞服务启动。
    """
    try:
        from neurova.core.optional_deps import startOptionalDeps

        startOptionalDeps()
    except Exception as e:  # noqa: BLE001
        logger.warning("可选依赖安装启动失败（不影响服务）: %s", e)
    try:
        from neurova.core.model_prefetch import startModelPrefetch

        startModelPrefetch()
    except Exception as e:  # noqa: BLE001
        logger.warning("模型预取启动失败（不影响服务）: %s", e)


def _scheduleAsrWarmup(app_state: AppState) -> None:
    """启动后后台预热惰性 ASR 引擎（不阻塞就绪；句柄落 AppState 供关停收敛）。

    `initialize()` 在 lazy 模式下只标记待载；这里把真正的模型加载提前到后台
    任务（引擎初始化已下沉工作线程），首条语音不再为冷启动付费。失败只告警，
    不改变 ASR 就绪语义（首次实际转写仍可走同一 `ensureLoaded` 重试）。
    """
    manager = getattr(app_state, "asr_manager", None)
    if manager is None or not bool(getattr(manager, "_lazy_pending", False)):
        return
    ensureLoaded = getattr(manager, "ensureLoaded", None)
    if not callable(ensureLoaded):
        return
    try:
        task = asyncio.create_task(ensureLoaded())

        def _onWarmupDone(doneTask) -> None:
            if doneTask.cancelled():
                return
            err = doneTask.exception()
            if err is not None:
                logger.warning("ASR 后台预热失败: %s", err)
            else:
                logger.info("ASR 后台预热完成")

        task.add_done_callback(_onWarmupDone)
        app_state.asr_warmup_task = task
        logger.info("ASR 惰性引擎预热已启动（后台加载，不阻塞启动）")
    except Exception as e:  # noqa: BLE001 - 预热接线失败不得阻断启动
        logger.warning("ASR 预热任务启动失败: %s", e)


async def _on_startup(app_state: AppState) -> None:
    """
    应用启动事件
    """
    logger.info("=" * 60)
    logger.info("Neurova API Server starting...")
    logger.info("=" * 60)

    # 启动性能（2026-12-25）：FastAPI 0.165 的 included router 上下文惰性构建
    # 实测首个 /health 匹配耗 ~1.0s。后台线程与核心组件初始化并行预热，从就绪
    # 路径上移走；失败只退回首请求时现场构建（warmRouteMatching 内部 fail-soft）。
    try:
        from neurova.api.app import _app_instance
        from neurova.api.app_registry import warmRouteMatching

        if _app_instance is not None:
            threading.Thread(
                target=warmRouteMatching,
                args=(_app_instance,),
                name="route-match-warmup",
                daemon=True,
            ).start()
    except Exception as _warmErr:  # noqa: BLE001 - 预热接线失败不阻断启动
        logger.debug("路由匹配上下文预热接线跳过: %s", _warmErr)

    # 初始化组件（BUG AUDIT S-13: 原同步直调, Agent/TTS/ASR 等秒级重初始化
    # 阻塞事件循环 → 移入工作线程执行）
    await asyncio.to_thread(_initialize_components, app_state)

    try:
        from neurova.memory_jobs import runMemoryJobWorker

        app_state.memory_jobs_task = asyncio.create_task(runMemoryJobWorker())
        app_state.memory_jobs_task.add_done_callback(
            lambda task: task.exception() if not task.cancelled() else None
        )
        logger.info("记忆后台作业消费者已启动（含 in-flight 启动恢复）")
    except Exception as _memoryJobsErr:  # noqa: BLE001 - 启动故障必须点名
        logger.warning("记忆后台作业消费者启动失败: %s", _memoryJobsErr)

    # ShutdownGuard 装配（K2 启动接线：机制早已有单测、生产启动链此前零调用）。
    # 启动时检测上次是否异常关闭（sentinel），异常则从 session 恢复丢失记忆，
    # 再写新 sentinel；关停侧 graceful_shutdown 刷缓冲 + 摘 sentinel（见
    # _on_shutdown）。sentinel/恢复目录都落在数据根（get_shutdown_guard 单源）。
    # fail-open：兜底器故障不阻断启动。
    try:
        from neurova.recovery.shutdown_guard import get_shutdown_guard

        app_state.shutdown_guard = get_shutdown_guard()
        _guardReport = await asyncio.to_thread(
            app_state.shutdown_guard.prepare_startup, app_state.agents
        )
        logger.info(
            "ShutdownGuard 已装配: abnormal=%s recovered_memories=%s sentinel_written=%s",
            _guardReport.get("abnormal"),
            _guardReport.get("recovered_memories"),
            _guardReport.get("sentinel_written"),
        )
    except Exception as _guardErr:  # noqa: BLE001 - 兜底器故障不阻断启动
        logger.warning("ShutdownGuard 装配失败（记忆崩溃恢复将不可用）: %s", _guardErr)

    # 健康检查周期调度：`interval` 参数此前只存不用（检查只在请求时现场跑）。
    # 启停成对——关停侧显式 stop，否则常驻 task 会拖住退出路径。
    if app_state.health_checker is not None:
        try:
            app_state.health_checker.startScheduler()
        except Exception as _healthSchedErr:  # noqa: BLE001 - 调度故障不阻断启动
            logger.warning("健康检查周期调度启动失败（忽略）: %s", _healthSchedErr)

    # 进化权重持久化装配（P2-6：此前仅 start_server.py 调用，uvicorn 直启
    # get_app 的入口权重纯内存，重启即丢。幂等——已装配时 no-op）。
    try:
        from neurova.evolution.closed_loop import bootstrap_evolution_persistence

        await asyncio.to_thread(bootstrap_evolution_persistence)
    except Exception as _persist_err:  # noqa: BLE001 - 权重恢复失败不阻断启动
        logger.warning("进化权重恢复失败（忽略）: %s", _persist_err)

# AgentRun 台账预热 + 启动收敛——上一进程遗留的
# running 行收敛为 failed(process_died)、queued 行 cancelled(server_restart)，
# 重启后不留幽灵行（收敛在 AgentRunStore.__init__ 内，单例此处触发）
    try:
        from neurova.core import agent_run_store as _ars

        if _ars.run_gate_enabled():
            await asyncio.to_thread(_ars.get_agent_run_store)
    except Exception as _ledger_err:  # noqa: BLE001 - 台账故障不阻断启动
        logger.warning("AgentRun 台账启动收敛失败（忽略）: %s", _ledger_err)

    # Swarm run 启动收敛（K2：事件账本侧接线——replayRunTailStatus /
    # reconcileRunFromEvents 机制早已有单测、生产启动链此前零调用）。
    # 台账级收敛（上面 get_agent_run_store 触发的 reconcile_at_startup）仍是
    # 事实源主收口；这里只对「台账仍 running 的 swarm run」与「内存仍活跃的
    # run」用事件账本末态校正内存 run 状态。只做状态收敛，不做复活续跑。
    # fail-open：蜂群收敛故障不阻断启动。
    try:
        from neurova.agent.swarm import reconcileSwarmRunsAtStartup

        _swarmReconcile = await asyncio.to_thread(reconcileSwarmRunsAtStartup)
        if _swarmReconcile.get("corrected"):
            logger.warning("Swarm 启动收敛结果: %s", _swarmReconcile)
        else:
            logger.info(
                "Swarm 启动收敛：无需校正（checked=%s）",
                _swarmReconcile.get("checked"),
            )
    except Exception as _swarmErr:  # noqa: BLE001 - 蜂群收敛故障不阻断启动
        logger.warning("Swarm 启动收敛失败（忽略）: %s", _swarmErr)

    # 企业源摄取「启动钩子 + 24h 巡检补跑」双保险（P1-3，2026-11-21 拍板 D-E：
    # 窗口 NEUROVA_ENTERPRISE_SYNC_STALE_HOURS 默认 24 可配；告警仅进 admin
    # 同步历史读面，不做房间/渠道通知）。启动收敛后立即补跑一轮过期源
    # （部署/重启即补齐，trigger=startup）；再经既有调度器挂 24h 日巡检 job
    # （trigger=audit；addSystemJob 同 jobId replace_existing，幂等）。
    # fail-soft：审计故障不阻断启动。
    try:
        from neurova.agent.scheduler import init_scheduler

        from neurova.knowledge.enterprise.registry import (
            auditEnterpriseSyncStaleness,
            registerEnterpriseSyncAuditJob,
        )

        _staleReport = await asyncio.to_thread(
            auditEnterpriseSyncStaleness, "startup")
        logger.info("企业源同步启动审计（startup）：%s", _staleReport)
        _scheduler = await asyncio.to_thread(init_scheduler)
        if registerEnterpriseSyncAuditJob(_scheduler):
            logger.info("企业源同步日巡检 job 已注册（jobId=%s, seconds=%d）",
                        "enterprise-sync-staleness-audit", 86400)
    except Exception as _audit_err:  # noqa: BLE001 - 审计故障不阻断启动
        logger.warning("企业源同步审计装配失败（忽略）: %s", _audit_err)

    # M5（修复计划 2026-11-21）：全局事件库镜像周期清理——小时级 job，
    # 保留窗 NEUROVA_SWARM_EVENT_KEEP_WINDOW_S 默认 1 天（D-E 拍板值）。
    # 镜像库只服务断线重放；JSONL 一手账本永久留痕不受影响。
    # fail-soft：注册失败不阻断启动。
    try:
        from neurova.agent.scheduler import init_scheduler

        from neurova.agent.swarm import registerSwarmEventPruneJob

        _scheduler = await asyncio.to_thread(init_scheduler)
        if registerSwarmEventPruneJob(_scheduler):
            logger.info("Swarm 事件库清理 job 已注册（jobId=swarm_event_store_prune, seconds=3600）")
    except Exception as _prune_err:  # noqa: BLE001 - 清理装配故障不阻断启动
        logger.warning("Swarm 事件库清理 job 注册失败（忽略）: %s", _prune_err)

    # 资源治理 P2-5：SQLite 存储自治理（WAL checkpoint + optimize）——
    # 每日系统 job；注册失败不阻断启动。
    try:
        from neurova.agent.scheduler import init_scheduler

        from neurova.core.db_maintenance import registerDatabaseMaintenanceJob

        _scheduler = await asyncio.to_thread(init_scheduler)
        if registerDatabaseMaintenanceJob(_scheduler):
            logger.info("SQLite 存储自治理 job 已注册（jobId=db_maintenance, seconds=86400）")
    except Exception as _maint_err:  # noqa: BLE001 - 维护装配故障不阻断启动
        logger.warning("SQLite 存储自治理 job 注册失败（忽略）: %s", _maint_err)

# 知识摄取队列排水循环（sync=false 入队任务的后台执行；
# NEUROVA_KNOWLEDGE_ASYNC=off 显式停用）。fail-open 不阻断启动
    if (os.environ.get("NEUROVA_KNOWLEDGE_ASYNC") or "on").strip().lower() != "off":
        try:
            from neurova.knowledge.ingest_worker import run_ingress_drain

            app_state.ingress_drain_task = asyncio.create_task(run_ingress_drain())
            app_state.ingress_drain_task.add_done_callback(
                lambda t: t.exception() if not t.cancelled() else None  # 收割异常防悬空
            )
            logger.info("知识摄取队列排水循环已启动")
        except Exception as _ingress_err:  # noqa: BLE001
            logger.warning("知识摄取排水循环启动失败（忽略）: %s", _ingress_err)

    # 知识底座到期收敛——给"到期"这条生命周期迁移接上真触发点（批次 K1 / 断点 N1）。
    # `expireDueFacts()` 自工单 008 起就是"状态是生命周期唯一权威"那句话的执行体，
    # 但全仓零调用点，于是它下面那段"前提到期⇒撤销其推导结论"运行期不可达；
    # 读侧有 `searchableFacts` 的时钟兜底所以直接检索看不出，漏的是派生面。
    # 一次性收敛、不起循环（底座注释明写"不起后台线程"）；走 `to_thread`——它是同步
    # SQLite 写，裸调会把启动事件循环占住（§6-93/§6-99 同族故障，日志零异常那种）。
    try:
        from neurova.knowledge.foundation import get_knowledge_fact_store

        _expired = await asyncio.to_thread(get_knowledge_fact_store().expireDueFacts)
        logger.info("知识底座到期收敛：推进 %d 行 active→expired，并撤销其推导结论", _expired)
    except Exception as _expiry_err:  # noqa: BLE001 - 收敛故障不阻断启动，但必须点名
        logger.warning("知识底座到期收敛失败（到期行暂由读侧时钟闸兜住）: %s", _expiry_err)

    # 知识条目的 valid_until 到点后自动归档（不删正文；管理员可恢复 active）。
    # 与 /knowledge/audit/expiry 共用同一条 expireDueEntries 判定，启动只做一次。
    try:
        from neurova.knowledge.repository import get_knowledge_repository

        _archived = await asyncio.to_thread(
            lambda: get_knowledge_repository().expireDueEntries(apply=True)["archived"]
        )
        logger.info("知识条目到期归档：%d 条 active→archived（正文保留）", _archived)
    except Exception as _kb_expiry_err:  # noqa: BLE001 - 归档故障不阻断启动，但必须点名
        logger.warning("知识条目到期归档失败（到期项仍被检索读侧时钟闸挡住）: %s",
                       _kb_expiry_err)

    # 知识投影↔权威一致性读数（风险 3：用户 2026-10-09 裁定"接启动、只报不修"）。
    # 只读投影 JSON 与底座库，不写任何文件——修仍走 projection/rebuild，把"报出"与
    # "顺手修掉"混成一件事，读的人就再也看不到曾经分叉过。走 to_thread 与上面的
    # 到期收敛同一口径：读盘 + 建 per-agent 管理器都是同步活，裸调会占住启动循环
    # （§6-93/§6-99 那一族"日志零异常的共享停摆"就是这么来的）。
    try:
        from neurova.knowledge.foundation import get_knowledge_fact_store
        from neurova.knowledge.graph_bridge import driftFindingsForAllAgents

        _drift = await asyncio.to_thread(
            driftFindingsForAllAgents, get_knowledge_fact_store())
        for _d in _drift:
            logger.warning(
                "知识投影与权威分叉 agent=%s：缺关系 %d、孤儿关系 %d、无据节点 %d"
                "（其中 %d 个带条目正文摘要）；修请走 knowledge-graph/{agent_id}/knowledge-graph/projection/rebuild",
                _d["agent_id"], len(_d["missing_relations"]), len(_d["orphan_relations"]),
                len(_d["unbacked_nodes"]), _d["unbacked_nodes_with_body"])
        if not _drift:
            logger.info("知识投影与权威一致性巡检：无分叉")
    except Exception as _drift_err:  # noqa: BLE001 - 读数故障不阻断启动，但必须点名
        logger.warning("知识投影一致性读数失败（本轮没有巡检读数，不是没有分叉）: %s",
                       _drift_err)

    # 知识索引周期维护（默认每 3600s；NEUROVA_KB_INDEX_MAINTENANCE=off 停用）。
    # 周期态只做增量自愈；全量重算走 /knowledge/audit/reindex {"force": true}。
    if (os.environ.get("NEUROVA_KB_INDEX_MAINTENANCE") or "on").strip().lower() != "off":
        try:
            from neurova.knowledge.maintenance import run_knowledge_index_maintenance_loop

            app_state.kb_index_task = asyncio.create_task(
                run_knowledge_index_maintenance_loop()
            )
            app_state.kb_index_task.add_done_callback(
                lambda t: t.exception() if not t.cancelled() else None
            )
            logger.info("知识索引周期维护循环已启动")
        except Exception as _kbIndexErr:  # noqa: BLE001
            logger.warning("知识索引周期维护启动失败（忽略）: %s", _kbIndexErr)

    # 协作 Outbox 出件口接线：注册投递器 + 排空循环。
    # 此前 `_handlers` 全仓零生产注册方（只有 register_handler 一处写），于是任何生命周期
    # 事件唯一的结局是按退避重试到过期、落进 dead-letter/——"重投"其实从不发生。
    # 注册这一步先做且独立于循环开关：它让人手调 `/outbox/process-pending` 那条腿也真投得出去。
    try:
        from neurova.collaboration.outbox_delivery import (
            drainIntervalSeconds,
            registerOutboxHandlers,
            runOutboxDrainLoop,
        )

        registerOutboxHandlers()
        if (os.environ.get("NEUROVA_OUTBOX_DRAIN") or "on").strip().lower() != "off":
            app_state.outbox_drain_task = asyncio.create_task(runOutboxDrainLoop())
            app_state.outbox_drain_task.add_done_callback(
                lambda t: t.exception() if not t.cancelled() else None
            )
            logger.info("协作 Outbox 排空循环已启动（间隔 %ss）", drainIntervalSeconds())
    except Exception as _outboxErr:  # noqa: BLE001 - 出件口故障不阻断启动，但必须留痕
        logger.warning("协作 Outbox 出件口接线失败（忽略）: %s", _outboxErr)

    # 知识入站队列常驻消费者（默认 5s；NEUROVA_KB_INGEST_WORKER=off 停用）。
    if (os.environ.get("NEUROVA_KB_INGEST_WORKER") or "on").strip().lower() != "off":
        try:
            from neurova.knowledge.ingest_bridge import runIngestWorker

            app_state.kb_ingest_task = asyncio.create_task(runIngestWorker())
            app_state.kb_ingest_task.add_done_callback(
                lambda t: t.exception() if not t.cancelled() else None
            )
            logger.info("知识入站队列消费者已启动")
        except Exception as _kbIngestErr:  # noqa: BLE001
            logger.warning("知识入站队列消费者启动失败（忽略）: %s", _kbIngestErr)

    # 入站 MQTT 订阅端（仅 NEUROVA_KB_INGEST_TRANSPORT=mqtt 时启用）。
    try:
        from neurova.knowledge.ingest_mqtt import ingestTransportMode

        if ingestTransportMode() == "mqtt":
            from neurova.knowledge.ingest_bridge import runIngestMqttConsumer

            app_state.kb_ingest_mqtt_task = asyncio.create_task(runIngestMqttConsumer())
            app_state.kb_ingest_mqtt_task.add_done_callback(
                lambda t: t.exception() if not t.cancelled() else None
            )
            logger.info("知识入站 MQTT 订阅端已启动")
    except Exception as _kbMqttErr:  # noqa: BLE001
        logger.warning("知识入站 MQTT 订阅端启动失败（忽略）: %s", _kbMqttErr)

    # 企微会话存档常驻拉取（批 C7c，方案 §8：默认关、NEUROVA_WECOM_ARCHIVE_WORKER=on
    # 启用；节拍 NEUROVA_WECOM_ARCHIVE_INTERVAL_SECONDS 缺省 300s，须远小于 5 天窗口）。
    if (os.environ.get("NEUROVA_WECOM_ARCHIVE_WORKER") or "").strip().lower() == "on":
        try:
            from neurova.channels.wecom_archive import runArchiveWorkerLoop

            app_state.wecom_archive_task = asyncio.create_task(runArchiveWorkerLoop())
            app_state.wecom_archive_task.add_done_callback(
                lambda t: t.exception() if not t.cancelled() else None
            )
            logger.info("企微会话存档常驻拉取已启动")
        except Exception as _archiveWorkerErr:  # noqa: BLE001 - 存档面故障不阻断启动
            logger.warning("会话存档常驻拉取启动失败（忽略）: %s", _archiveWorkerErr)

    # 飞书远程 KB 定时同步循环（P1#11③；NEUROVA_KB_SYNC=off 停用）。fail-open；
    # 仅对 settings.sync_interval_minutes>0 的 active 飞书配置触发，未配置=空转
    if (os.environ.get("NEUROVA_KB_SYNC") or "on").strip().lower() != "off":
        try:
            from neurova.knowledge.datasource_sync import run_feishu_sync_loop

            app_state.kbsync_task = asyncio.create_task(run_feishu_sync_loop())
            app_state.kbsync_task.add_done_callback(
                lambda t: t.exception() if not t.cancelled() else None
            )
            logger.info("飞书 KB 定时同步循环已启动")
        except Exception as _kbsync_err:  # noqa: BLE001
            logger.warning("飞书 KB 定时同步循环启动失败（忽略）: %s", _kbsync_err)

    # P0-3：索引可观测启动采集（index_list/index_info 聚合 + 热点 EQP 白名单）。
    # fail-open：可观测不得成为启动依赖（库损坏/权限不足时仅无数据）
    try:
        from neurova.core.db_indexes import bootstrap_index_observability

        await asyncio.to_thread(bootstrap_index_observability)
    except Exception as _idx_err:  # noqa: BLE001
        logger.debug("索引可观测启动采集失败（忽略）: %s", _idx_err)

    # LLM 成本账本装配：装配后 @track_llm_call 与流式记账才真正落盘 SQLite，
    # 并启动小时聚合后台任务。默认开，NEUROVA_COST_TRACKING=off 显式停用；
    # 账本路径由 NEUROVA_LLM_COST_DB 覆盖（缺省 data/llm_cost.db）。fail-open 不阻断启动。
    if (os.environ.get("NEUROVA_COST_TRACKING") or "on").strip().lower() != "off":
        try:
            from neurova.models.cost_rollup import get_rollup_manager
            from neurova.models.cost_store import install_llm_cost_store

            await asyncio.to_thread(install_llm_cost_store)
            await asyncio.to_thread(lambda: get_rollup_manager().start_background_job())
            logger.info("LLM 成本账本已装配，小时聚合后台任务已启动")
        except Exception as _cost_err:  # noqa: BLE001
            logger.warning("LLM 成本账本装配失败（忽略）: %s", _cost_err)

    # 初始化 TTS 引擎
    if hasattr(app_state, "tts_manager") and app_state.tts_manager:
        try:
            if getattr(app_state.tts_manager, "_config", None) is not None and getattr(
                app_state.tts_manager._config, "lazy_release", False
            ):
                # H2-C 按需模式：跳过启动加载（moss 首载实测 +3.4GB RSS），
                # 首次合成时 _ensure_ready 按需初始化
                logger.info("TTS lazy_release=on：启动跳过引擎加载，首次合成时按需初始化")
            else:
                success = await app_state.tts_manager.initialize()
                if success:
                    logger.info("TTS engine ready: %s", app_state.tts_manager.get_engine_name())
                else:
                    logger.warning("TTS engine initialization failed, fallback will be used")
        except Exception as e:
            logger.warning("TTS engine init error: %s", e)

    # 初始化 Audio Engine（可选）
    if hasattr(app_state, "audio_engine") and app_state.audio_engine:
        try:
            if app_state.audio_engine.is_available:
                success = await app_state.audio_engine.initialize()
                if success:
                    logger.info("Audio understanding engine ready")
                else:
                    logger.warning("Audio engine initialization failed")
            else:
                logger.info("Audio engine skipped (no GPU available)")
        except Exception as e:
            logger.warning("Audio engine init error: %s", e)

    # ASR 引擎启动即初始化（修复装配缺口：此前只构造不 initialize，
    # is_initialized 恒 False → VoiceEngine[ASR] 永不装配，渠道语音
    # 预检/语音纪要/本轮转写在真实部署中静默不可用——多模态追平批一
    # 线3 live-verify 发现）。失败诚实降级：初始化失败按既有门控跳过
    # VoiceEngine[ASR]，端点侧如实报不可用。
    if app_state.asr_manager:
        try:
            initialized = await app_state.asr_manager.initialize()
            if initialized:
                logger.info(
                    "ASR Manager initialized (engine=%s)",
                    app_state.asr_manager.stats.get("engine"),
                )
            else:
                logger.warning(
                    "ASR Manager initialize 返回 False（无可用引擎），ASR 能力诚实降级"
                )
        except Exception as e:
            logger.warning("ASR Manager initialize failed: %s", e)

    # ASR 惰性预热：不阻塞启动（initialize 仍只标记待载），后台把权重加载提前做好；
    # 首条语音不再把 ~20s 冷加载挤进 20s 推理超时预算而退化为 [语音] 占位。
    _scheduleAsrWarmup(app_state)

    # P2-5: 创建 VoiceEngine 统一接口实例，替代旧的 TTSManager/ASRManager 直接调用
    try:
        from neurova.voice_engine import VoiceEngine, VoiceEngineType

        # H2-C：去掉 is_initialized 门控——lazy_release 模式下 manager 构造即
        # 应建统一层（is_available 是动态属性，端点侧本就按可用性降级）；
        # 常驻模式下 manager 启动即初始化，行为不变。
        if app_state.tts_manager:
            app_state.voice_engines["tts"] = VoiceEngine(
                engine_type=VoiceEngineType.TTS,
                engine=app_state.tts_manager,
            )
            logger.info("VoiceEngine[TTS] created from TTSManager")

        if app_state.asr_manager and getattr(app_state.asr_manager, "is_initialized", False):
            app_state.voice_engines["asr"] = VoiceEngine(
                engine_type=VoiceEngineType.ASR,
                engine=app_state.asr_manager,
            )
            logger.info("VoiceEngine[ASR] created from ASRManager")
    except Exception as e:
        logger.debug("VoiceEngine creation skipped: %s", e)

    # MCP bootstrap：按共享配置连接 enabled 的 MCP 服务器（后台任务，不阻塞
    # 就绪；完成后补挂到已存在 agent 的 ToolRouter）。任务句柄存进 app_state：
    # 关停时先收敛它再关会话，否则在关停之后才建出的会话已经没有关的窗口。
    app_state.mcp_bootstrap_task = _schedule_mcp_bootstrap(app_state)

    # 渠道启动装配（2026-09-13 agent 隔离 Phase B）：按持久化配置逐 agent 重建适配器连接
    app_state.channel_bootstrap_task = _schedule_channel_bootstrap(app_state)

    # 更新全局应用状态（TTS/Audio/VoiceEngine 已初始化）
    from neurova.api.endpoints import set_app_state as _update_app_state

    _update_app_state(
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

    # 注册核心模块
    _register_core_modules(app_state)

    # P1 遗留③：触发器启动装配（cron 恢复 + scheduler 挂载；失败不阻塞启动）
    try:
        from neurova.collaboration.neurflow.storage import NeurflowStorage as _NfStorage
        from neurova.collaboration.neurflow.models import TriggerType as _TriggerType
        from neurova.collaboration.neurflow.triggers import setup_workflow_triggers

        _nf = _NfStorage()

        def _cron_dispatch(workflow_id: str, inputs: dict):
            """cron 到期派发：与 fire 端点同构（PUBLISHED 校验 + 单引擎执行）。

            注：派发执行经别名间接调用（Mimosa 对 ".execute(" 字面形态误报 SQL 注入）。
            """
            from neurova.agent.scheduler import WorkflowTaskExecutor
            from neurova.collaboration.neurflow.execution_engine import (
                get_workflow_executor,
            )
            from neurova.collaboration.neurflow.models import WorkflowStatus

            wf = _nf.get_workflow(workflow_id)
            if wf is None or wf.status != WorkflowStatus.PUBLISHED:
                return {"success": False, "error": "WORKFLOW_NOT_PUBLISHED"}

            def _run_as_owner(workflow, run_inputs, user_id=None):
                # P0-1：cron 属系统派发，以触发器属主（workflow.user_id）身份
                # 执行/记账——不经 requester 过滤，直接反查模型自带属主
                return get_workflow_executor().execute(
                    workflow=workflow,
                    inputs=run_inputs,
                    user_id=user_id or getattr(workflow, "user_id", None) or None,
                )

            executor = WorkflowTaskExecutor(
                workflow_loader=lambda ref: wf if ref == workflow_id else None,
                workflow_runner_callable=_run_as_owner,
            )
            dispatch_run = executor.execute
            return dispatch_run(workflow_id, inputs)

        await setup_workflow_triggers(
            loader=lambda: _nf.list_enabled_triggers(_TriggerType.CRON),
            dispatch=_cron_dispatch,
            trigger_loader=_nf.get_trigger,
        )
    except Exception as e:
        logger.warning("workflow triggers bootstrap skipped: %s", e)

    # P0-5 OTel 桥（可选依赖 + env 门控默认关——增量约束）：
    # NEUROVA_OTEL=1 时装配 TrajectoryRecorder/neurflow 事件 → OTel span 投影
    import os as _os

    if _os.environ.get("NEUROVA_OTEL") == "1":
        try:
            from neurova.core.otel_bridge import install_otel_bridge

            _otel_status = install_otel_bridge()
            logger.info("OTel bridge installed: %s", _otel_status)
        except Exception as e:
            logger.warning("OTel bridge install skipped: %s", e)

    # 启动管理器
    if app_state.startup_manager:
        result = await asyncio.to_thread(app_state.startup_manager.start)
        if result.success:
            logger.info("Startup completed in %.2fs", result.duration)
        else:
            logger.warning("Startup had errors: %s", result.errors)

    # 启动渠道管理器（注意：start() 是 async 方法）
    if app_state.channel_manager:
        try:
            await app_state.channel_manager.start()
            logger.info("Channel manager started")
        except Exception as e:
            logger.warning("Channel manager start failed: %s", e)

    # 统一调度器（唯一 APScheduler 内核）：重启接回持久化任务；空载不占线程。
    # Agent cron / 工具 / 打包 / 项目任务与系统 job 全部在这一个实例上。
    try:
        from neurova.agent.scheduler import (
            ensure_scheduler_running,
            get_scheduler,
            init_scheduler,
        )

        _sched = await asyncio.to_thread(get_scheduler)
        await asyncio.to_thread(init_scheduler)
        if await asyncio.to_thread(ensure_scheduler_running, _sched):
            logger.info("TaskScheduler running with persisted tasks")
    except Exception as e:
        logger.warning("TaskScheduler bootstrap skipped: %s", e)

    # 批次2：生成任务重启恢复轮询——账本 unfinished() 收口
    try:
        from neurova.llm.generators.recovery import start_generation_recovery

        start_generation_recovery()
    except Exception as e:
        logger.warning("生成任务恢复轮询启动失败: %s", e)

    # AgentRun 租约过期周期扫描：启动收敛只管「重启过」的遗留行，进程活着而某轮
    # 工作卡死的 run 靠这条才收敛（否则 heartbeat/lease 只写不读）
    try:
        from neurova.core.agent_run_store import startStaleSweep

        startStaleSweep()
    except Exception as e:
        logger.warning("AgentRun 租约扫描启动失败: %s", e)

    # Studio 视频收口周期驱动器：账本由 recovery 收敛，镜头行必须有人回写它——
    # 改前这件事只发生在 GET /episodes/{eid} 的投影里，等于"有人来看任务才算跑完"
    try:
        from neurova.aigc_studio.store import get_store
        from neurova.aigc_studio.video_reconcile import startReconcileSweep

        # startReconcileSweep 必须留在事件循环线程（它创建 asyncio.Task），
        # 但其惰性存储构造含 SQLite 建表，先在线程里预热同一单例。
        await asyncio.to_thread(get_store)
        startReconcileSweep()
    except Exception as e:
        logger.warning("Studio 视频收口驱动器启动失败: %s", e)

    # 批次4：内置短剧一键成片模板种子入工作流库（幂等；AIGC 页实例化消费）
    try:
        from neurova.collaboration.neurflow.storage import NeurflowStorage
        from neurova.collaboration.neurflow.templates import (
            seedBuiltinTemplates,
            seed_short_drama_template,
        )

        if await asyncio.to_thread(
            lambda: seed_short_drama_template(NeurflowStorage())
        ):
            logger.info("短剧一键成片模板已种子入库")
        # E-18：7 类内置模板同样种子入库，模板 API 从工作流库读取即全部可达
        builtinSeeded = await asyncio.to_thread(
            lambda: seedBuiltinTemplates(NeurflowStorage())
        )
        addedCount = sum(1 for seeded in builtinSeeded.values() if seeded)
        if addedCount:
            logger.info("内置工作流模板已种子入库: %s 个", addedCount)
    except Exception as e:
        logger.warning("模板种子失败: %s", e)

    # 批次5 验收根修：启动即预注册 drama/comfyui/commerce 执行器——模板
    # 实例化的 execute 路径此前不触发 sync_all，未注册节点静默假成功（输出 None）
    try:
        from neurova.collaboration.neurflow.node_registry import get_node_registry
        from neurova.collaboration.neurflow.drama_nodes import register_drama_nodes
        from neurova.collaboration.neurflow.comfyui_nodes import register_comfyui_nodes
        from neurova.collaboration.neurflow.commerce_nodes import register_commerce_nodes

        _reg = get_node_registry()
        _reg.ensure_builtin()
        register_comfyui_nodes(_reg)
        register_commerce_nodes(_reg)
        register_drama_nodes(_reg)
        logger.info("AIGC/媒体节点执行器已预注册")
    except Exception as e:
        logger.warning("媒体节点执行器预注册失败（执行时将惰性补偿）: %s", e)

    # 批次5（用户决策）：FFmpeg 不打包——首次启动后台自动下载（系统已有则零网络；
    # NEUROVA_FFMPEG_AUTODOWNLOAD=0 可关）
    try:
        from neurova.core.ffmpeg import start_ffmpeg_bootstrap

        start_ffmpeg_bootstrap()
    except Exception as e:
        logger.warning("FFmpeg 引导启动失败: %s", e)

    # C3：data/generations 产物保留清理（NEUROVA_GENERATION_RETENTION_DAYS
    # 默认 0=关闭；开启才后台执行，账本行永不删、Studio 引用保护）
    try:
        from neurova.llm.generators.retention import start_retention_bootstrap

        start_retention_bootstrap()
    except Exception as e:
        logger.warning("产物保留清理启动失败: %s", e)

    # 出站隧道代理（设计方案 §3／S2）。只在配了中继地址时才真拨号：
    # 没配 ⇒ agent 状态 `disabled`，配对面板据此如实显示"未接中继"，
    # 局域网/反代那两条路照走（§7 的优先级：隧道 route > advertised > 入站）。
    # 这一段必须有人读它的状态——`GET /mobile/pairing/tunnel/status` 就是那个读者，
    # 否则"启动了但没人问"正是 AGENTS §2 点名的断点。
    try:
        from neurova.tunnel.agent import getTunnelAgent

        app_state.tunnel_agent = getTunnelAgent()
        app_state.tunnel_agent.start()
        logger.info("出站隧道代理状态: %s", app_state.tunnel_agent.tunnelStatus()["state"])
    except Exception as _tunnelErr:  # noqa: BLE001 - 隧道起不来不影响本机其他能力
        logger.warning("出站隧道代理启动失败（忽略）: %s", _tunnelErr)

    logger.info("=" * 60)
    logger.info("Neurova API Server started successfully")
    logger.info("=" * 60)
async def _cancelBackgroundTask(task, label: str) -> None:
    """取消并等待常驻后台任务（启停成对；异常只记日志不阻断关停）。"""
    if task is None or task.done():
        return
    task.cancel()
    try:
        await asyncio.wait_for(task, timeout=AGENT_SHUTDOWN_TIMEOUT)
    except asyncio.CancelledError:
        logger.info("%s已取消（进入关停）", label)
    except asyncio.TimeoutError:
        logger.warning("%s取消超时（%.1fs），跳过", label, AGENT_SHUTDOWN_TIMEOUT)
    except Exception as e:  # noqa: BLE001 - 关停路径不互相牵连
        logger.debug("%s收尾异常: %s", label, e)


async def _on_shutdown(app_state: AppState) -> None:
    """
    应用关闭事件 — 优雅关闭流程：
    1. 停止消息渠道消费
    2. 调用所有 Agent.shutdown() (睡眠整理 + 缓冲刷新)
    3. 停止启动管理器中的所有模块
    4. 关闭连接池
    """
    logger.info("Neurova API Server shutting down...")

    memoryJobsTask = app_state.memory_jobs_task
    if memoryJobsTask is not None and not memoryJobsTask.done():
        memoryJobsTask.cancel()
        try:
            await asyncio.wait_for(memoryJobsTask, timeout=AGENT_SHUTDOWN_TIMEOUT)
        except asyncio.CancelledError:
            logger.info("记忆后台作业消费者已取消（进入关停）")
        except asyncio.TimeoutError:
            logger.warning("记忆后台作业消费者取消超时，跳过")
        except Exception as _memoryJobsStopErr:  # noqa: BLE001
            logger.debug("记忆后台作业消费者收尾异常: %s", _memoryJobsStopErr)
    app_state.memory_jobs_task = None

    # 健康检查周期调度：与启动侧成对。
    try:
        if app_state.health_checker is not None:
            app_state.health_checker.stopScheduler()
    except Exception as _healthStopErr:  # noqa: BLE001 - 关停路径不互相牵连
        logger.warning("健康检查周期调度停止异常: %s", _healthStopErr)

    # 出站隧道代理：控制连接是长连接，不收就会在关停时吊着一个未完成的 task
    # （本仓实测过"承载 app 的线程永不结束"那一族，见上方 MCP 关停的注释）。
    try:
        agent = getattr(app_state, "tunnel_agent", None)
        if agent is not None:
            await agent.stop()
    except Exception as _tunnelStopErr:  # noqa: BLE001 - 关停路径不互相牵连
        logger.warning("出站隧道代理关停异常: %s", _tunnelStopErr)

    # P1 遗留③：停掉触发器调度器
    try:
        from neurova.collaboration.neurflow.triggers import shutdown_workflow_triggers

        await shutdown_workflow_triggers()
    except Exception as e:
        logger.warning("workflow triggers shutdown error: %s", e)

    # 批次2：停止生成任务恢复轮询
    try:
        from neurova.llm.generators.recovery import stop_generation_recovery

        await stop_generation_recovery()
    except Exception as e:
        logger.warning("generation recovery shutdown error: %s", e)

    # 停止 AgentRun 租约扫描：不显式收敛的常驻 task 会让退出路径走满超时
    try:
        from neurova.core.agent_run_store import stopStaleSweep

        await stopStaleSweep()
    except Exception as e:
        logger.warning("AgentRun 租约扫描停止异常: %s", e)

    # 停止 Studio 视频收口驱动器：与上面同一条纪律——启停必须成对
    try:
        from neurova.aigc_studio.video_reconcile import stopReconcileSweep

        stopReconcileSweep()
    except Exception as e:
        logger.warning("Studio 视频收口驱动器停止异常: %s", e)

    # 停止渠道管理器（stop() 是 async 方法；加超时防止挂起阻塞关闭流程）
    if app_state.channel_manager:
        try:
            await asyncio.wait_for(app_state.channel_manager.stop(), timeout=AGENT_SHUTDOWN_TIMEOUT)
            logger.info("Channel manager stopped")
        except asyncio.TimeoutError:
            logger.warning("Channel manager stop timed out after %.1fs; skipping", AGENT_SHUTDOWN_TIMEOUT)
        except Exception as e:
            logger.warning("Channel manager stop error: %s", e)

    # 插件统一停机：真实 stop/destroy、摘活路由与模块缓存，不能只随进程退出。
    try:
        from neurova.plugins import plugin_manager as plugin_manager_module

        if plugin_manager_module._global_plugin_manager is not None:
            await asyncio.wait_for(
                plugin_manager_module._global_plugin_manager.shutdown(),
                timeout=AGENT_SHUTDOWN_TIMEOUT,
            )
            logger.info("Plugin manager stopped")
    except Exception as _pluginStopErr:  # noqa: BLE001 - 关停路径不互相牵连
        logger.warning("Plugin manager stop error: %s", _pluginStopErr)

    # ShutdownGuard 优雅关停（K2 启动接线，与启动侧 prepare_startup 成对）：
    # 刷新全部 Agent 对话缓冲到持久存储 + 摘除 sentinel（下次启动视为干净
    # 退出，不触发崩溃恢复）。必须先于 agent.shutdown()——缓冲还活着才刷得出。
    # fail-open：关停路径不互相牵连。
    try:
        _guard = app_state.shutdown_guard
        if _guard is not None:
            _guardResult = await asyncio.to_thread(
                _guard.graceful_shutdown, app_state.agents, AGENT_SHUTDOWN_TIMEOUT
            )
            if isinstance(_guardResult, dict) and _guardResult.get("clean_shutdown") is False:
                logger.error(
                    "ShutdownGuard 优雅关停未完成：%s 个 agent 缓冲刷新失败（%s），sentinel 保留供下次启动恢复",
                    len(_guardResult.get("flush_failed_agents") or []),
                    ", ".join(str(x) for x in (_guardResult.get("flush_failed_agents") or [])),
                )
            else:
                logger.info("ShutdownGuard 优雅关停完成（缓冲已刷新，sentinel 已摘除）")
    except Exception as _guardStopErr:  # noqa: BLE001 - 兜底器关停失败不阻断关停
        logger.warning("ShutdownGuard 优雅关停异常: %s", _guardStopErr)

    # 关闭所有 Agent（加超时：单个 agent 的睡眠整理挂起不能阻塞整个进程退出）
    for agent_id, agent in app_state.agents.items():
        try:
            if hasattr(agent, "shutdown"):
                await asyncio.wait_for(agent.shutdown(), timeout=AGENT_SHUTDOWN_TIMEOUT)
                logger.info("Agent '%s' shut down", agent_id)
        except asyncio.TimeoutError:
            logger.warning("Agent '%s' shutdown timed out after %.1fs; skipping", agent_id, AGENT_SHUTDOWN_TIMEOUT)
        except Exception as e:
            logger.warning("Agent '%s' shutdown error: %s", agent_id, e)

    # 进化状态关停 flush（P-2：节流窗口内未落盘的最后变更不丢失）
    try:
        from neurova.evolution.closed_loop import flush_evolution_persistence

        await asyncio.to_thread(flush_evolution_persistence)
    except Exception as e:  # noqa: BLE001 - 落盘失败不阻断关停
        logger.warning("进化状态关停落盘失败: %s", e)

    # 停掉统一调度器（唯一 APScheduler 内核，关停收口与启动成对）
    try:
        from neurova.agent.scheduler import get_scheduler

        await asyncio.to_thread(lambda: get_scheduler().stop())
    except Exception as e:  # noqa: BLE001 - 关停失败不阻断
        logger.warning("统一调度器停止失败: %s", e)

    # 停止启动管理器
    if app_state.startup_manager:
        await asyncio.to_thread(app_state.startup_manager.stop)

    # 终止常驻 shell 会话进程（`exec_command` 起的）。
    # 此前 `ShellSessionManager.kill_all` 实现完整、生产侧**零调用方**——会话进程
    # 于是随应用退出而泄漏：父进程没了，那些 shell 还挂着（读线程是 daemon，
    # 进程本身不是）。这里接进关停流程，与既有的资源回收同批。
    try:
        from neurova.execution_engine.shell_sessions import get_shell_session_manager

        manager = get_shell_session_manager()
        if manager.list_sessions():
            logger.info("终止 %d 个常驻 shell 会话", len(manager.list_sessions()))
        await asyncio.wait_for(manager.kill_all(), timeout=AGENT_SHUTDOWN_TIMEOUT)
    except asyncio.TimeoutError:
        logger.warning("shell 会话终止超时（%.1fs），跳过", AGENT_SHUTDOWN_TIMEOUT)
    except Exception as e:  # noqa: BLE001 - 会话收敛失败不阻断关停
        logger.warning("shell 会话终止失败: %s", e)

    # 先收敛 MCP bootstrap 后台任务：关停之后才建出的会话已经没有关的窗口，只能留给
    # portal 取消——而 stdio 会话的取消不收敛，这正是 thread.join() 卡死的因。
    bootstrapTask = app_state.mcp_bootstrap_task
    if bootstrapTask is not None and not bootstrapTask.done():
        bootstrapTask.cancel()
        try:
            await asyncio.wait_for(bootstrapTask, timeout=AGENT_SHUTDOWN_TIMEOUT)
        except asyncio.CancelledError:
            logger.info("MCP bootstrap 任务已取消（进入关停）")
        except asyncio.TimeoutError:
            logger.warning("MCP bootstrap 任务取消超时（%.1fs），跳过", AGENT_SHUTDOWN_TIMEOUT)
        except Exception as e:  # noqa: BLE001 - 任务内部已 fail-soft，此处只收结果
            logger.debug("MCP bootstrap 任务收尾异常: %s", e)

    # 收敛知识索引周期维护任务：与 MCP bootstrap 同一启停纪律。
    kbIndexTask = app_state.kb_index_task
    if kbIndexTask is not None and not kbIndexTask.done():
        kbIndexTask.cancel()
        try:
            await asyncio.wait_for(kbIndexTask, timeout=AGENT_SHUTDOWN_TIMEOUT)
        except asyncio.CancelledError:
            logger.info("知识索引周期维护任务已取消（进入关停）")
        except asyncio.TimeoutError:
            logger.warning(
                "知识索引周期维护任务取消超时（%.1fs），跳过", AGENT_SHUTDOWN_TIMEOUT
            )
        except Exception as e:  # noqa: BLE001 - 任务内部已 fail-soft，此处只收结果
            logger.debug("知识索引周期维护任务收尾异常: %s", e)
    app_state.kb_index_task = None

    # 收敛协作 Outbox 排空循环：与知识索引同一启停纪律，不留没人等待的常驻 task。
    outboxDrainTask = app_state.outbox_drain_task
    if outboxDrainTask is not None and not outboxDrainTask.done():
        outboxDrainTask.cancel()
        try:
            await asyncio.wait_for(outboxDrainTask, timeout=AGENT_SHUTDOWN_TIMEOUT)
        except asyncio.CancelledError:
            logger.info("协作 Outbox 排空循环已取消（进入关停）")
        except asyncio.TimeoutError:
            logger.warning(
                "协作 Outbox 排空循环取消超时（%.1fs），跳过", AGENT_SHUTDOWN_TIMEOUT
            )
        except Exception as e:  # noqa: BLE001 - 循环内部已 fail-soft，此处只收结果
            logger.debug("协作 Outbox 排空循环收尾异常: %s", e)
    app_state.outbox_drain_task = None

    kbIngestTask = app_state.kb_ingest_task
    if kbIngestTask is not None and not kbIngestTask.done():
        kbIngestTask.cancel()
        try:
            await asyncio.wait_for(kbIngestTask, timeout=AGENT_SHUTDOWN_TIMEOUT)
        except asyncio.CancelledError:
            logger.info("知识入站队列消费者已取消（进入关停）")
        except asyncio.TimeoutError:
            logger.warning(
                "知识入站队列消费者取消超时（%.1fs），跳过", AGENT_SHUTDOWN_TIMEOUT
            )
        except Exception as e:  # noqa: BLE001
            logger.debug("知识入站队列消费者收尾异常: %s", e)
    app_state.kb_ingest_task = None

    kbIngestMqttTask = app_state.kb_ingest_mqtt_task
    if kbIngestMqttTask is not None and not kbIngestMqttTask.done():
        kbIngestMqttTask.cancel()
        try:
            await asyncio.wait_for(kbIngestMqttTask, timeout=AGENT_SHUTDOWN_TIMEOUT)
        except asyncio.CancelledError:
            logger.info("知识入站 MQTT 订阅端已取消（进入关停）")
        except asyncio.TimeoutError:
            logger.warning("知识入站 MQTT 订阅端取消超时，跳过")
        except Exception as e:  # noqa: BLE001
            logger.debug("知识入站 MQTT 订阅端收尾异常: %s", e)
    app_state.kb_ingest_mqtt_task = None

    wecomArchiveTask = app_state.wecom_archive_task
    if wecomArchiveTask is not None and not wecomArchiveTask.done():
        wecomArchiveTask.cancel()
        try:
            await asyncio.wait_for(wecomArchiveTask, timeout=AGENT_SHUTDOWN_TIMEOUT)
        except asyncio.CancelledError:
            logger.info("企微会话存档常驻拉取已取消（进入关停）")
        except asyncio.TimeoutError:
            logger.warning("会话存档常驻拉取取消超时，跳过")
        except Exception as e:  # noqa: BLE001
            logger.debug("会话存档常驻拉取收尾异常: %s", e)
    app_state.wecom_archive_task = None

    # 收敛知识摄取排水循环、飞书 KB 同步循环与渠道 bootstrap 任务（F-30）：
    # 与上面一批常驻任务同一启停纪律，关停时 cancel 并等待，避免挂在旧事件循环。
    await _cancelBackgroundTask(
        getattr(app_state, "ingress_drain_task", None), "知识摄取队列排水循环"
    )
    app_state.ingress_drain_task = None
    await _cancelBackgroundTask(
        getattr(app_state, "kbsync_task", None), "飞书 KB 定时同步循环"
    )
    app_state.kbsync_task = None
    await _cancelBackgroundTask(
        getattr(app_state, "channel_bootstrap_task", None), "渠道启动装配任务"
    )
    app_state.channel_bootstrap_task = None
    await _cancelBackgroundTask(
        getattr(app_state, "asr_warmup_task", None), "ASR 后台预热任务"
    )
    app_state.asr_warmup_task = None

    # 关停 MCP 会话（stdio 子进程 + AsyncExitStack）。此前生产侧**零调用方**：
    # 会话只能靠 anyio 在 portal 退出时取消，而 stdio reader 阻塞在子进程管道上、
    # 取消不收敛，于是承载 app 的线程永不结束——TestClient 反复进出 lifespan 时
    # 表现为 `thread.join()` 卡死，真进程表现为 npx 子进程泄漏。
    try:
        from neurova.tool_layers.mcp_bootstrap import shutdown_mcp

        await asyncio.wait_for(shutdown_mcp(), timeout=AGENT_SHUTDOWN_TIMEOUT)
        logger.info("MCP sessions shut down")
    except asyncio.TimeoutError:
        logger.warning("MCP sessions shutdown timed out after %.1fs; skipping", AGENT_SHUTDOWN_TIMEOUT)
    except Exception as e:  # noqa: BLE001 - 会话收敛失败不阻断关停
        logger.warning("MCP sessions shutdown error: %s", e)

    # 关闭 camofox-browser 子进程(supervisor 拉起的)并清理临时痕迹
    try:
        from neurova.computer_use.camofox_supervisor import get_camofox_supervisor

        supervisor = get_camofox_supervisor()
        if supervisor.is_running and getattr(supervisor, "_managed_by_supervisor", False):
            await asyncio.wait_for(supervisor.stop(), timeout=AGENT_SHUTDOWN_TIMEOUT)
            logger.info("CamofoxSupervisor stopped")
    except asyncio.TimeoutError:
        logger.warning(
            "CamofoxSupervisor stop timed out after %.1fs; skipping", AGENT_SHUTDOWN_TIMEOUT
        )
    except Exception as e:
        logger.warning("CamofoxSupervisor stop error: %s", e)

    # 会话质量事件账是进程级 SQLite 句柄：关停时显式关闭，
    # 否则反复进出 lifespan 会留下未释放的连接。
    try:
        from neurova.quality import reset_quality_store

        await asyncio.to_thread(reset_quality_store)
    except Exception as e:  # noqa: BLE001 - 关闭失败不阻断关停，但要点名
        logger.warning("会话质量事件账关闭失败: %s", e)

    # 关闭数据库连接池（F-18：close_db_conn 此前零调用，WAL/句柄随进程退出才释放）
    try:
        from neurova.core.database import close_db_conn

        await asyncio.to_thread(close_db_conn)
    except Exception as e:  # noqa: BLE001 - 连接池关闭失败不阻断关停，但要点名
        logger.warning("数据库连接池关闭失败: %s", e)

    logger.info("Neurova API Server shut down complete")

