# -*- coding: utf-8 -*-
"""PostChat 执行内核、后台任务与可观测性指标的唯一 owner。"""

import asyncio
import time
from typing import Any, Dict, Optional

from neurova.cognitive_layers.dreaming_feedback import turnFeedbackStep
from neurova.core.logger import get_logger
from neurova.post_chat_contracts import StepResult, StepStatus

logger = get_logger(__name__)


def _elapsed_ms(started: float) -> float:
    """从 perf_counter 起点算毫秒（与步骤内 time.time() 口径一致）。"""
    return (time.perf_counter() - started) * 1000.0


def _pipeline_metrics():
    """管线埋点入口（惰性导入：prometheus_client 缺席时不拖垮整轮对话）。"""
    try:
        from neurova.core.metrics import get_metrics

        return get_metrics()
    except Exception:  # noqa: BLE001 - 观测面故障绝不影响业务
        return None


def _record_step_metric(step_name: str, status: str, duration_ms: float) -> None:
    """单步埋点（失败静默：观测是旁路，不能成为新的故障点）。"""
    metrics = _pipeline_metrics()
    if metrics is None:
        return
    try:
        metrics.record_pipeline_step(step_name, status, duration_ms)
    except Exception:  # noqa: BLE001
        logger.debug("pipeline step metric 记录失败: %s", step_name, exc_info=True)


def _record_run_metric(mode: str, duration_s: float) -> None:
    """整轮埋点（mode=blocking/background）。"""
    metrics = _pipeline_metrics()
    if metrics is None:
        return
    try:
        metrics.record_pipeline_run(mode, duration_s)
    except Exception:  # noqa: BLE001
        logger.debug("pipeline run metric 记录失败", exc_info=True)


class PostChatCoreMixin:
    async def _safe_step(self, step_name: str, coro, default=None):
        """P-1: 安全执行单个步骤,异常只记录不传播

        P0-C2 修复：编程错误（TypeError/AttributeError/NameError/SyntaxError）
        会 re-raise，让真实 bug 暴露给调用方；ImportError 按 A-14 降级为
        步骤失败+warning；运营错误（OSError/ValueError/
        RuntimeError 等）仍按原逻辑降级为 default 值。

        可观测性（P0）：本方法是异步步骤的唯一收口处，耗时在此测量并写入
        步骤结果（duration_ms）+ prometheus（计数×status、耗时直方图）。
        步骤内部自带 duration_ms 的记录（同步步骤）保持不变，不重复覆盖。
        """
        _started = time.perf_counter()
        try:
            result = await coro
            # 步骤内已记录结果（多数步骤自己 append）时只补埋点，不重复 append
            self._record_step_metric_if_unlogged(step_name, StepStatus.EXECUTED, _started)
            return result
        except ImportError as e:
            # A-14: 导入错误（含可选依赖缺失 ModuleNotFoundError）按步骤失败
            # 降级跳过，不 re-raise——炸穿整轮 chat() 的代价比漏一步高
            logger.warning(
                "Step '%s' failed with ImportError (skipping step): %s",
                step_name,
                e,
                exc_info=True,
            )
            self._append_failed_step(step_name, e, _started)
            _record_step_metric(step_name, StepStatus.FAILED.value, _elapsed_ms(_started))
            return default
        except self._PROGRAMMING_ERRORS:
            # P0-C2: 编程错误必须 re-raise，不能被吞没
            logger.error(
                "Step '%s' raised a programming error (re-raising, not degrading)",
                step_name,
                exc_info=True,
            )
            # 观测面要看得见"炸穿"，否则编程错误在指标里凭空消失
            _record_step_metric(step_name, "error_raised", _elapsed_ms(_started))
            raise
        except Exception as e:
            logger.error("Step '%s' failed: %s", step_name, e, exc_info=True)
            self._append_failed_step(step_name, e, _started)
            _record_step_metric(step_name, StepStatus.FAILED.value, _elapsed_ms(_started))
            return default

    def _append_failed_step(self, step_name: str, exc: BaseException, started: float) -> None:
        """记失败步骤（带真实耗时）。

        步骤名重复时也照记：失败次数本身是信号（同一轮同一名字多次失败
        不应被折叠成一条）。
        """
        self._step_results.append(
            StepResult(
                step_name=step_name,
                status=StepStatus.FAILED,
                message=str(exc),
                duration_ms=_elapsed_ms(started),
            )
        )

    def _record_step_metric_if_unlogged(self, step_name: str, status: StepStatus, started: float) -> None:
        """步骤成功：把耗时补进步骤结果（该步未自行记录时 append 一条），并埋点。

        同步步骤 / 自带 start_time 的步骤已 append 过自己的 StepResult
        （含 duration_ms），此处只补 metrics，避免结果列表出现重复项。
        """
        elapsed = _elapsed_ms(started)
        if not any(r.step_name == step_name for r in self._step_results):
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=status,
                    message="completed",
                    duration_ms=elapsed,
                )
            )
        _record_step_metric(step_name, status.value, elapsed)

    def _safe_step_sync(self, step_name: str, func, default=None):
        """P-1: 安全执行同步步骤,异常只记录不传播

        P0-C2 修复：编程错误（TypeError/AttributeError/NameError/SyntaxError）
        会 re-raise，让真实 bug 暴露给调用方；ImportError 按 A-14 降级为
        步骤失败+warning；运营错误仍按原逻辑降级为 default 值。

        可观测性（P0）：同 _safe_step——同步步骤（含 asyncio.to_thread 派发
        的 update_memory_temperature）在此收口埋点。
        """
        _started = time.perf_counter()
        try:
            result = func()
            self._record_step_metric_if_unlogged(step_name, StepStatus.EXECUTED, _started)
            return result
        except ImportError as e:
            # A-14: 同 _safe_step——导入错误降级为步骤失败，不 re-raise
            logger.warning(
                "Step '%s' failed with ImportError (skipping step): %s",
                step_name,
                e,
                exc_info=True,
            )
            self._append_failed_step(step_name, e, _started)
            _record_step_metric(step_name, StepStatus.FAILED.value, _elapsed_ms(_started))
            return default
        except self._PROGRAMMING_ERRORS:
            # P0-C2: 编程错误必须 re-raise，不能被吞没
            logger.error(
                "Step '%s' raised a programming error (re-raising, not degrading)",
                step_name,
                exc_info=True,
            )
            _record_step_metric(step_name, "error_raised", _elapsed_ms(_started))
            raise
        except Exception as e:
            logger.error("Step '%s' failed: %s", step_name, e, exc_info=True)
            self._append_failed_step(step_name, e, _started)
            _record_step_metric(step_name, StepStatus.FAILED.value, _elapsed_ms(_started))
            return default

    def _spawn_background(self, step_name: str, coro, after=None):
        """把响应无关步骤派发为后台任务（返回 asyncio.Task）。

        - 强引用保存在 self._background_tasks，完成后经
          _background_task_done 摘除——避免"任务被 GC 回收"与无界增长两个极端。
        - 单个后台步骤的异常语义与前台一致：走 _safe_step（编程错误仍
          re-raise，落到任务回调里由 _background_task_done 记日志 + 埋点，
          不静默丢失）。
        - after：可选"前驱任务"。后台步骤之间的真实依赖（9.95 快照 → 9.96
          规则提取）用它表达：各自仍是独立任务、各自经 _safe_step 收口，但
          执行顺序被钉住。用 asyncio.wait 等前驱结束——前驱失败/取消不阻断
          后继（旧实现里两步都各自失败降级，互不牵连）。
        - 整段耗时写 neurova_pipeline_run_seconds{mode="background"}，
          用于验证后台化收益。
        """
        _started = time.perf_counter()

        async def _runner():
            try:
                if after is not None:
                    await asyncio.wait([after])
                await self._safe_step(step_name, coro)
            finally:
                _record_run_metric("background", time.perf_counter() - _started)

        task = asyncio.create_task(_runner(), name=f"postchat:{step_name}")
        self._bg_tasks.add(task)
        task.add_done_callback(self._background_task_done)
        return task

    def _background_task_done(self, task: "asyncio.Task") -> None:
        """后台任务收尾：摘引用 + 记录非取消异常（不许静默丢失）。"""
        self._bg_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is None:
            return
        self._bg_errors.append(exc)
        logger.error(
            "PostChatPipeline 后台步骤异常（不影响本轮响应）: %s",
            exc,
            exc_info=exc,
        )

    def _background_failures(self) -> list:
        """后台任务的非取消异常（测试/运维可读；不阻塞调用方）。"""
        return [e for e in self._bg_errors]

    async def drain_background(self, timeout: Optional[float] = None) -> int:
        """等待后台步骤收尾，返回已完成任务数。

        服务优雅关闭、测试断言、以及"需要本轮全部旁路写入落定"的调用方使用。
        timeout=None 表示等到全部完成。超时后剩余任务继续运行（不取消）。

        循环取快照：后台任务仍可能派发后继任务（当前实现是派发时一次性
        建好，循环只为防未来改动漏等）。
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        completed = 0
        while True:
            tasks = [t for t in list(self._bg_tasks) if not t.done()]
            if not tasks:
                return completed
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            if remaining == 0.0:
                return completed
            done, _pending = await asyncio.wait(tasks, timeout=remaining)
            completed += len(done)
            if not done and deadline is not None:
                # 超时且本轮无进展：不再空转（剩余任务继续跑，不取消）
                return completed

    async def process(
        self,
        user_input: str,
        reply: str,
        session_id: str,
        save_memory: bool,
        enable_tts: bool,
        metadata: Dict[str, Any],
        writer_claim=None,
        user_already_persisted: bool = False,
    ) -> Dict[str, Any]:
        """
        执行对话后所有处理步骤，返回:
        {
            "actual_session_id": str,
            "audio_path": Optional[str],
            "audio_data": Optional[bytes],
            "cognitive_score": Optional[float],
            "proactive_question": Optional[str],
            "rsi_result": Optional[Dict],   # 后台化后恒为 None（原始迭代快照不进响应）
            "rsi": Optional[Dict],          # RSI 摘要（最近一次已完成迭代；见下）
            "duration_ms": float,           # 响应路径耗时（可观测）
        }

        关于 "rsi"：RSI 步骤已后台化，本轮结果赶不上响应组装，故这里给的是
        **该会话最近一次已完成**的迭代摘要——字段
        ``{status, applied_count, gain, phase_advanced, turn, stale}``
        （前四个对齐 RSIOrchestrator.run_iteration 的真实输出，由
        neurova.evolution.rsi.result_summary 统一裁剪，不再各自猜字段名）。
        从未跑过 RSI 时为 None。stale=True 表示摘要不是本轮的（后台仍在跑
        或本轮被 should_continue() 跳过）——宁可标注来源，也不虚报成本轮产物。

        执行分两层（P0 尾延迟优化）：
        - 响应路径（await）：save_session / 记忆温度衰减 / 认知分析 / 主动提问
          → save_memory / TTS。互不依赖的并发跑（gather），有依赖的串链
          （save_memory、TTS 依赖 save_session 产出的 session_id）。
        - 后台路径（asyncio.create_task）：反思、经验记录、工作流经验、技能
          漏斗回写、P0 后处理、冲突检测、版本快照、规则提取、动机
          观察、RSI 迭代。它们只写旁路数据，结果不进响应。需等待时调
          drain_background()。
        """
        # Bug #6 fix: 每次调用创建新的步骤结果列表，通过 contextvar 隔离并发调用
        # 原 self._step_results.clear() 会修改共享列表，并发请求互相覆盖
        self._step_results = []
        _run_started = time.perf_counter()

        # ── 响应路径 · 第一波（互不依赖，并发）──────────────────────────
        # 1) save_session：产出 actual_session_id，后续两步依赖它
        # 2) 记忆温度衰减：同步阻塞重活（全量遍历 + SQLite），to_thread 移出事件循环
        # 3) 认知分析：纯计算 + 成长记录，独立于 session
        # 4) 主动提问决策：结果随响应返回，独立于 session
        actual_session_id, _temp_result, cognitive_score, proactive_question = await asyncio.gather(
            self._safe_step(
                "save_session",
                self._step_save_session(
                    user_input, reply, session_id, save_memory, metadata, writer_claim,
                    user_already_persisted=user_already_persisted,
                ),
                default=session_id,
            ),
            asyncio.to_thread(
                self._safe_step_sync,
                "update_memory_temperature",
                self._step_update_memory_temperature,
            ),
            self._safe_step(
                "cognitive_analysis", self._step_cognitive_analysis(user_input), default=0.0
            ),
            self._safe_step(
                "proactive_question",
                self._step_proactive_question(user_input, reply),
                default=None,
            ),
        )

        # ── 响应路径 · 第二波（依赖 session_id，彼此独立，并发）────────
        _memory_result, tts_result = await asyncio.gather(
            self._safe_step(
                "save_memory",
                self._step_save_memory(user_input, reply, actual_session_id, save_memory, metadata),
            ),
            self._safe_step(
                "generate_tts",
                self._step_generate_tts(reply, actual_session_id, enable_tts),
                default=(None, None),
            ),
        )
        audio_path, audio_data = tts_result if tts_result else (None, None)

        # ── 后台路径（响应无关的旁路写入）──────────────────────────────
        # save_memory 之后派发：冲突检测/版本快照按"新记忆已入库"召回相关记忆。

        # 每项 = (步骤名, 协程工厂, 前驱步骤名 or None)
        _background_steps = [
            ("reflection", lambda: self._step_reflection(user_input, reply), None),
            (
                "record_experience",
                lambda: self._step_record_experience(user_input, reply, save_memory),
                None,
            ),
            (
                "record_workflow_experience",
                lambda: self._step_record_workflow_experience(user_input, reply, actual_session_id),
                None,
            ),
            # 技能质量漏斗回写 + 信任观测（每回合一个独立 task 观测）
            (
                "skill_funnel_flush",
                lambda: self._step_skill_funnel_flush(reply, actual_session_id, save_memory),
                None,
            ),
            # P0 后处理组（lifecycle → pattern_mining → genetic → marketplace，
            # 组内有序，故整组一个任务）
            ("p0_post_processing", lambda: self._step_p0_post_processing(save_memory), None),
            (
                "conflict_detection",
                lambda: self._step_conflict_detection(user_input, reply),
                None,
            ),
            # 9.95 → 9.96 有依赖（快照先落，规则提取再消费相关记忆）：
            # 两个独立任务，靠 after 钉住顺序。
            ("version_snapshot", lambda: self._step_version_snapshot(user_input), None),
            (
                "extract_conversation_rules",
                lambda: self._step_extract_conversation_rules(
                    user_input, reply, actual_session_id
                ),
                "version_snapshot",
            ),
            (
                "motivation_observations",
                lambda: self._step_motivation_observations(
                    user_input, reply, cognitive_score, proactive_question
                ),
                None,
            ),
            # Dreaming 反馈采集（项 7 写侧，实现见 dreaming_feedback.turnFeedbackStep）
            (
                "dreaming_feedback",
                lambda: turnFeedbackStep(user_input, actual_session_id, proactive_question),
                None,
            ),
            # RSI 迭代：内含技能进化/市场发布/LLM 裁决，最重的一步
            ("rsi_iteration", lambda: self._step_rsi_iteration(save_memory), None),
        ]

        # 记忆蒸馏回写（2026-11-18 立项）：开关开且本轮允许落记忆时才注册——
        # 开关关=不注册零步（严格零行为变化）；依赖 save_memory 已落库的
        # 事实语境，而 save_memory 在响应路径先行完成，此处派发即在其后。
        try:
            from neurova.memory.distiller import distillEnabled

            if save_memory and distillEnabled():
                _background_steps.append((
                    "memory_distill",
                    lambda: self._step_memory_distill(
                        user_input, reply, actual_session_id, metadata,
                    ),
                    None,
                ))
        except Exception:  # noqa: BLE001 - 蒸馏装配失败不影响既有管线
            logger.debug("memory_distill 步骤装配跳过", exc_info=True)

        # HS-26 写后自动巩固批窗（默认 off）：开关开且本轮允许落记忆才注册——
        # 关时零步（行为与旧路逐位一致）；失败不影响既有后处理链。
        try:
            from neurova.cognitive_layers.memory_layer.write_after_consolidation import (
                writeAfterConsolidationEnabled,
            )

            if save_memory and writeAfterConsolidationEnabled():
                _background_steps.append((
                    "write_after_consolidation",
                    lambda: self._step_write_after_consolidation(metadata, actual_session_id),
                    None,
                ))
        except Exception:  # noqa: BLE001 - 装配失败不影响既有管线
            logger.debug("write_after_consolidation 步骤装配跳过", exc_info=True)

        if self.background_enabled():
            _spawned: Dict[str, Any] = {}
            for _name, _factory, _after_name in _background_steps:
                _spawned[_name] = self._spawn_background(
                    _name,
                    _factory(),
                    after=_spawned.get(_after_name) if _after_name else None,
                )
        else:
            # 兼容通道：环境变量显式关闭后台化时维持旧语义（全串行 await）
            for _name, _factory, _after_name in _background_steps:
                await self._safe_step(_name, _factory())

        # ── 观测收口 ──────────────────────────────────────────────────
        duration_s = time.perf_counter() - _run_started
        _record_run_metric("blocking", duration_s)

        executed = sum(1 for r in self._step_results if r.status == StepStatus.EXECUTED)
        skipped = sum(1 for r in self._step_results if r.status == StepStatus.SKIPPED)
        failed = sum(1 for r in self._step_results if r.status == StepStatus.FAILED)
        degraded = sum(1 for r in self._step_results if r.status == StepStatus.DEGRADED)

        logger.info(
            "PostChatPipeline completed: executed=%d, skipped=%d, failed=%d, degraded=%d, "
            "durations=%s",
            executed,
            skipped,
            failed,
            degraded,
            self._format_slowest_steps(),
        )
        logger.debug(
            "PostChatPipeline 响应路径耗时 %.1fms，后台任务 %d 个（background=%s）",
            duration_s * 1000.0,
            len(self._bg_tasks),
            self.background_enabled(),
        )

        # rsi_result 恒为 None：RSI 已后台化，原始迭代快照不进响应（旧字段保留兼容）；
        # 观测面走 "rsi" 摘要（字段名对齐 run_iteration，取最近一次已完成迭代）。
        return {
            "actual_session_id": actual_session_id,
            "audio_path": audio_path,
            "audio_data": audio_data,
            "cognitive_score": cognitive_score,
            "proactive_question": proactive_question,
            "rsi_result": None,
            "rsi": self._latest_rsi_summary(),
            "duration_ms": duration_s * 1000.0,
        }

    def _latest_rsi_summary(self) -> Optional[Dict[str, Any]]:
        """最近一次已完成 RSI 迭代的摘要（无法取到时返回 None，绝不阻断响应）。"""
        try:
            from neurova.core.turn_context import get_turn_count, get_turn_session_id
            from neurova.evolution.rsi.result_summary import get_latest_rsi_summary

            agent_id = getattr(getattr(self._agent, "config", None), "agent_id", None)
            session_id = get_turn_session_id() or getattr(self._agent, "session_id", None)
            return get_latest_rsi_summary(agent_id, session_id, current_turn=get_turn_count())
        except Exception as e:  # noqa: BLE001 - 观测字段不得拖垮响应
            logger.debug("RSI 摘要读取跳过: %s", e)
            return None

    def _format_slowest_steps(self, top: int = 5) -> str:
        """最慢的 top-N 步骤（"step=ms"），供日志快速定位尾延迟来源。"""
        timed = [
            (r.step_name, float(r.duration_ms or 0.0))
            for r in self._step_results
            if r.duration_ms
        ]
        timed.sort(key=lambda item: item[1], reverse=True)
        return ", ".join(f"{name}={ms:.1f}ms" for name, ms in timed[:top]) or "n/a"
