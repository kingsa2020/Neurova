# -*- coding: utf-8 -*-
"""PostChat 记忆保存、温度、冲突、快照与蒸馏保障。"""

import asyncio
import time
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger
from neurova.memory_admission import rememberToleratingPending as _rememberToleratingPending
from neurova.post_chat_contracts import StepResult, StepStatus

logger = get_logger(__name__)


def _landedEvidenceRows(stepResults: List[Any], memoryManager: Any) -> List[Dict[str, Any]]:
    """本轮 `save_memory` 真实落地的证据行（从步骤读数取 id，再回库定位）。

    身份的唯一来源是**落库结果**，不是检测步骤自己编的 id：`save_memory` 步骤读数里的
    `user_memory_id` / `agent_memory_id` 是权威写入链的返回值，照读即可；回库再查一次
    拿内容（`get_memory` 读不到的行按"未落地"处理）。账上成员必须是能定位的行——
    说不清是谁的账无法被处置，只能停在纯观测（Issue #72 正文最后一条断链）。
    """
    ids: List[str] = []
    for result in stepResults or []:
        if getattr(result, "step_name", "") != "save_memory":
            continue
        data = getattr(result, "data", None) or {}
        for key in ("user_memory_id", "agent_memory_id"):
            memoryId = str(data.get(key) or "")
            if memoryId and memoryId not in ids:
                ids.append(memoryId)
    rows: List[Dict[str, Any]] = []
    for memoryId in ids:
        row = memoryManager.get_memory(memoryId, agent_wide=True)
        if isinstance(row, dict) and row.get("content"):
            rows.append(row)
    return rows


def _detectAgainstEvidenceRows(
    detector: Any, evidenceRows: List[Dict[str, Any]], earlierMemories: List[Any]
) -> List[Dict[str, Any]]:
    """逐条拿本轮证据行与已有记忆比对，返回带**可定位成员 id** 的信号。

    对比单位是"一句证据"，不是把整轮对话揉成一个字符串：合成文本经子句切分后与
    子句并看不出差别，但它**没有对应的行**——报出来的冲突指不出成员是谁。
    """
    from neurova.cognitive_layers.memory_layer.models import Memory

    found: List[Dict[str, Any]] = []
    for row in evidenceRows:
        newMemory = Memory(id=str(row["id"]), content=str(row["content"]))
        found.extend(detector.detect_conflict(
            newMemory, [m for m in earlierMemories if m.id != newMemory.id]
        ))
    return found


def _conflictsWithLocatableMembers(
    conflicts: List[Dict[str, Any]], locatable: Any
) -> List[Dict[str, Any]]:
    """只保留两个成员都能在库里定位的信号：说不清是谁的账无法被处置。"""
    kept: List[Dict[str, Any]] = []
    for conflict in conflicts or []:
        left = str(conflict.get("memory1_id") or "")
        right = str(conflict.get("memory2_id") or "")
        if left and right and left in locatable and right in locatable:
            kept.append(conflict)
    return kept


class PostChatMemoryMixin:
    def _step_update_memory_temperature(self):
        """更新记忆温度（批量衰减）"""
        step_name = "update_memory_temperature"
        start_time = time.time()

        try:
            # 调用 Agent 的 _update_memory_temperature 方法
            if hasattr(self._agt, "_update_memory_temperature"):
                self._agt._update_memory_temperature()
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.EXECUTED,
                        message="Memory temperature updated",
                        duration_ms=(time.time() - start_time) * 1000,
                    )
                )
            else:
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.SKIPPED,
                        message="Agent has no _update_memory_temperature method",
                        duration_ms=(time.time() - start_time) * 1000,
                    )
                )
        except Exception as e:
            logger.warning("记忆温度更新失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )

    async def _step_save_memory(
        self,
        user_input: str,
        reply: str,
        session_id: str,
        save_memory: bool = False,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        """保存对话记忆到记忆数据库"""
        step_name = "save_memory"
        start_time = time.time()

        # Bug 修复: save_memory=False 时跳过整个步骤 (与 _step_save_session:451 对齐)
        # 原代码无条件调用 _step_save_memory, 导致 save_memory=False 仍写入记忆
        if not save_memory:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="save_memory=False, 跳过记忆保存",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        # 获取依赖组件
        memory_manager = self._get_dependency("memory_manager")
        conversation_buffer = self._get_dependency("conversation_buffer")

        if not conversation_buffer and not memory_manager:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="No memory_manager or conversation_buffer available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        try:
            # P-7: 初始化变量,避免仅 conversation_buffer 时 NameError
            user_memory_id = None
            agent_memory_id = None
            pending_review_ids: List[str] = []
            linked_attachments = 0

            # 使用对话缓冲区
            if conversation_buffer:
                # Bug 修复: ConversationBuffer.add_user_message(self, message: str) 不接受
                # session_id 参数 (conversation_buffer.py:79)。session_id 已通过
                # memory_manager.remember(metadata={"session_id": ...}) 存储到长期记忆
                # (下方行 542), ConversationBuffer 只是快速上下文缓冲, 无 session 维度。
                # 与 mem_core.py:635-637 的正确用法对齐。
                conversation_buffer.add_user_message(user_input)
                conversation_buffer.add_agent_message(reply)
                logger.debug("对话已添加到缓冲区")

            # 使用记忆管理器
            if memory_manager:
                # 会话作用域打标：协作群轮 → room:<id>；其余 → direct（基线，跨会话共享）。
                from neurova.collaboration.memory_scope import scope_tag_for_turn, turnScopeContext

                # 作用域入参由 `turnScopeContext` 单点给出（写侧/读侧/池打标三处共用一份）：
                # 三处各推一遍会裂脑——记忆打了 chgrp: 而池 chunk 仍打 direct，群内容反而
                # 比改前更不可见，且没有任何判据会红（工单 §6-127 批 3）。
                _scope = scope_tag_for_turn(**turnScopeContext(metadata, session_id))
                # 保存用户消息记忆（高风险 PII 可转待审；不阻断助手侧写入）
                user_memory_id, user_pending = _rememberToleratingPending(
                    memory_manager,
                    content=f"用户: {user_input}",
                    memory_type="episodic",
                    metadata={"sender_type": "user", "session_id": session_id or "default", "chat_scope": _scope},
                    origin="owner",
                )
                if user_pending:
                    pending_review_ids.append(user_pending)
                # 保存助手回复记忆
                agent_memory_id, agent_pending = _rememberToleratingPending(
                    memory_manager,
                    content=f"助手: {reply}",
                    memory_type="episodic",
                    metadata={"sender_type": "agent", "session_id": session_id or "default", "chat_scope": _scope},
                    origin="agent",
                )
                if agent_pending:
                    pending_review_ids.append(agent_pending)
                logger.debug("对话已直接写入记忆数据库")

                # 保存情感信息到记忆
                self._save_emotion_to_memory(memory_manager, user_input, user_memory_id)

                # 本轮附件 ↔ 当轮落库记忆（users.db `memory_media_links` 单源关系）
                linked_attachments = self._linkTurnAttachments(
                    memory_manager, metadata, user_memory_id, agent_memory_id
                )

            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=(
                        StepStatus.DEGRADED if pending_review_ids
                        else StepStatus.EXECUTED
                    ),
                    message=(
                        f"部分记忆转人工待审：{len(pending_review_ids)} 条"
                        if pending_review_ids else "Memory saved successfully"
                    ),
                    duration_ms=(time.time() - start_time) * 1000,
                    data={
                        "user_memory_id": user_memory_id,
                        "agent_memory_id": agent_memory_id,
                        "pending_review_ids": pending_review_ids,
                        "attachment_links": linked_attachments,
                    },
                )
            )
        except Exception as e:
            # Bug #1 fix: 编程错误（TypeError/AttributeError/NameError 等）必须 re-raise
            # 不能被降级为 FAILED 静默返回，否则 P0-C2 的 re-raise 机制失效
            if isinstance(e, self._PROGRAMMING_ERRORS):
                raise
            logger.warning("对话记忆保存失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )

    def _save_emotion_to_memory(self, memory_manager, user_input: str, memory_id: str):
        """将情感信息保存到记忆"""
        # Bug #7 fix: memory_id 为 None 或空字符串时不调用 set_emotion
        # 避免 emotion_module.set_emotion(None, ...) 导致下游 KeyError/AttributeError
        if not memory_id:
            logger.debug("跳过情感保存: memory_id 为空")
            return

        emotion_module = getattr(memory_manager, "emotion_module", None)
        if not emotion_module:
            return

        try:
            # 分析用户输入的情感
            emotion_state = emotion_module.analyze_text_emotion(user_input)
            if emotion_state and emotion_state.primary_emotion.value != "neutral":
                emotion_module.set_emotion(memory_id, emotion_state)
                logger.debug("情感已保存到记忆 %s: %s", memory_id, emotion_state.primary_emotion.value)
        except Exception as e:
            logger.debug("情感保存失败: %s", e)

    @staticmethod
    def _linkTurnAttachments(memory_manager, metadata, *memory_ids) -> int:
        """本轮附件 ↔ 当轮记忆（逻辑单源在 `core.memory_media_links.linkTurnAttachments`）。"""
        from neurova.core.memory_media_links import linkTurnAttachments

        return linkTurnAttachments(memory_manager, metadata, memory_ids)

    async def _step_conflict_detection(self, user_input: str, reply: str):
        """Step 9.9: 记忆冲突**纯观测**——只记录，不阻断、不回滚（工单 012 裁决）。

        本步跑在 `save_memory` 之后，且检测器只给信号、判不出"两条里哪条是
        错的"；据此否决会随机丢真实记忆（回滚本身有 Step 9.95 版本快照兜底，缺
        的是"以哪条为准"的判据）。故显式定性为观测：结论里 `blocking=False`
        与 message 一同自陈"不阻断"，不得再留"检出了冲突"这种读起来像已处置的表述。

        **成员身份由本步负责，检测器只负责信号**（Issue #72 第四轮）：账上每条
        冲突的两个成员都必须是**库里查得到的行**。此前本步用一个自造 id
        `pending_new_memory` 充当"新证据"——那个 id 在库里不存在，账上成员因此
        永远指不出是谁，下游连"哪条跟哪条打架"都无从下手，这条链停在纯观测、
        "判不出哪条为准"的现场根因就在这里。现在"新证据"取本轮 `save_memory`
        真实落地的行（从步骤读数取 id，再回库定位），逐行与已有记忆比对。
        无法定位成员的信号如实计进 `conflicts_unidentified`，不入账。

        **检出与可读分开、但不留断点**：本步把检出的冲突连同依据落进记忆侧的账
        （`memory_manager.record_conflicts`，source 自陈本步名），
        于是"检出过什么"在 `get_conflict_summary()` / `/memory/stats` 上读得到。
        依据缺失的条目按诚实边界拒绝入账，`conflicts_recorded` 如实反映差额。
        """
        step_name = "conflict_detection"
        start_time = time.time()

        conflict_detector = self._get_dependency("conflict_detector")
        if not conflict_detector:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="conflict_detector not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        memory_manager = self._get_dependency("memory_manager")
        if not memory_manager:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="memory_manager not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        try:
            # recall 在语义模式下会对候选集做向量索引（数千条时 ONNX 编码可达
            # 数十秒，同步阻塞）——本步跑在事件循环线程，必须离循环执行。
            recent_memories = await asyncio.to_thread(
                memory_manager.recall, user_input, limit=5
            )

            # P2-9 修复: 真实 API 是
            # detect_conflict(new_memory: Memory, existing_memories: List[Memory]) -> List[Dict]。
            # 原实现调用不存在的 check_conflict()，并假设返回值有
            # has_conflict/conflicts/confidence/summary 结构 —— 依赖一旦注入必然
            # AttributeError 被 except 吞掉，冲突检测步骤恒 FAILED（从未真正运行）。
            from neurova.cognitive_layers.memory_layer.models import Memory

            evidence_rows = _landedEvidenceRows(self._step_results, memory_manager)
            evidence_ids = {row["id"] for row in evidence_rows}
            earlier_memories = [
                Memory(id=str(m.get("id", "")), content=str(m.get("content", "")))
                for m in recent_memories
                if isinstance(m, dict) and m.get("content") and str(m.get("id", "")) not in evidence_ids
            ]
            locatable = evidence_ids | {m.id for m in earlier_memories}

            if evidence_rows:
                raw_conflicts = _detectAgainstEvidenceRows(
                    conflict_detector, evidence_rows, earlier_memories
                )
                conflicts = _conflictsWithLocatableMembers(raw_conflicts, locatable)
            else:
                # 本轮没有落地的证据行：**不造合成对象**——那正是查不到的成员的旧写法。
                # 没有可定位的对象就如实报"无对象可比"，不假装检出、也不入账。
                raw_conflicts = []
                conflicts = []
            unidentified = len(raw_conflicts) - len(conflicts)

            if raw_conflicts:
                for conflict in conflicts:
                    logger.info(
                        "  冲突: %s (相似度=%.2f, 矛盾分=%.2f) - %s",
                        conflict.get("type"),
                        conflict.get("similarity", 0.0),
                        conflict.get("contradiction_score", 0.0),
                        conflict.get("basis") or conflict.get("description"),
                    )
                logger.warning("⚠️ 检测到 %s 处记忆冲突（可定位成员 %s 处）",
                               len(raw_conflicts), len(conflicts))
                # 落账：检出多少条、账上留下多少条要分得开。依据缺失的按诚实边界
                # 拒绝入账（宁可不记，也不记一条读不懂的账），返回值如实反映差额。
                # 此前这一步只写日志、不写账，`get_conflict_summary()` 因此全仓
                # 零调用方——检出了什么在读取侧看不见（Issue #72 登记的残余项）。
                recorded = 0
                recorder = getattr(memory_manager, "record_conflicts", None)
                if callable(recorder):
                    try:
                        recorded = int(recorder(conflicts, source=step_name))
                    except Exception as e:  # noqa: BLE001 - 记账失败不阻断观测
                        logger.warning("冲突入账失败（观测结果仍在步骤读数里）: %s", e)
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.EXECUTED,
                        message=(
                            f"检测到 {len(raw_conflicts)} 处记忆冲突（纯观测，不阻断写入；"
                            f"入账 {recorded} 条）"
                        ),
                        duration_ms=(time.time() - start_time) * 1000,
                        data={
                            "conflicts_count": len(raw_conflicts),
                            "conflicts_recorded": recorded,
                            # 成员在库里定位不到的条数：这些信号如实报出但不入账
                            # （说不清是谁的账无法被处置）。
                            "conflicts_unidentified": unidentified,
                            "evidence_rows": len(evidence_rows),
                            "blocking": False,
                            "conflicts": raw_conflicts,
                        },
                    )
                )
            else:
                logger.debug("记忆冲突纯观测：未检出冲突（本轮证据行 %d 条）", len(evidence_rows))
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.EXECUTED,
                        message=(
                            "未检出记忆冲突（纯观测，不阻断写入）"
                            if evidence_rows
                            else "没有本轮落地的证据行，冲突无对象可比（纯观测，不阻断写入）"
                        ),
                        duration_ms=(time.time() - start_time) * 1000,
                        data={
                            "conflicts_count": 0,
                            "conflicts_recorded": 0,
                            "conflicts_unidentified": unidentified,
                            "evidence_rows": len(evidence_rows),
                            "blocking": False,
                        },
                    )
                )
        except Exception as e:
            logger.warning("Step 9.9 记忆冲突检测失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )

    async def _step_version_snapshot(self, user_input: str):
        """Step 9.95: 为相关记忆创建版本快照（确保可回滚）"""
        step_name = "version_snapshot"
        start_time = time.time()

        version_control = self._get_dependency("version_control")
        if not version_control:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="version_control not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        memory_manager = self._get_dependency("memory_manager")
        if not memory_manager:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="memory_manager not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        try:
            # 同 conflict_detection：语义 recall 的索引编码是同步重活，离事件循环。
            related_memories = await asyncio.to_thread(
                memory_manager.recall, user_input, limit=3
            )
            snapshot_count = 0

            for mem in related_memories:
                memory_id = mem.get("id", "") if isinstance(mem, dict) else getattr(mem, "id", "")
                if memory_id:
                    # 签名对齐（遗留事项 ②）：create_snapshot 真实签名是
                    # (memory_id, content, metadata, author, description)——
                    # 原调用传不存在的 source/triggered_by，依赖一旦注入必
                    # TypeError（依赖注入后的潜伏雷）
                    mem_content = (
                        mem.get("content", "") if isinstance(mem, dict) else str(getattr(mem, "content", ""))
                    )
                    from neurova.collaboration.memory_scope import scope_from_metadata

                    rowMetadata = (
                        dict(mem.get("metadata") or {}) if isinstance(mem, dict)
                        else dict(getattr(mem, "metadata", {}) or {})
                    )
                    rowMetadata["chat_scope"] = (
                        mem.get("chat_scope") if isinstance(mem, dict) else getattr(mem, "chat_scope", "")
                    ) or rowMetadata.get("chat_scope")
                    neuserId, userId = memory_manager.memoryScope()
                    version_control.create_snapshot(
                        memory_id=memory_id,
                        content=mem_content,
                        metadata={
                            "source": "pre_conversation_backup",
                            "triggered_by": "post_chat_pipeline",
                            "agent_id": str(
                                (mem.get("agent_id") if isinstance(mem, dict) else getattr(mem, "agent_id", ""))
                                or getattr(memory_manager, "_agent_id", "") or "default"
                            ),
                            "neuser_id": str(
                                (mem.get("neuser_id") if isinstance(mem, dict) else getattr(mem, "neuser_id", ""))
                                or neuserId or "default"
                            ),
                            "user_id": str(
                                (mem.get("user_id") if isinstance(mem, dict) else getattr(mem, "user_id", ""))
                                or userId or "default"
                            ),
                            "chat_scope": scope_from_metadata(rowMetadata),
                        },
                        author="post_chat_pipeline",
                        description="会话前版本快照（可回滚保障）",
                    )
                    snapshot_count += 1

            if snapshot_count > 0:
                logger.debug("📸 已为 %s 条相关记忆创建版本快照", snapshot_count)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.EXECUTED,
                    message=f"Created {snapshot_count} snapshots",
                    duration_ms=(time.time() - start_time) * 1000,
                    data={"snapshot_count": snapshot_count},
                )
            )
        except Exception as e:
            logger.warning("Step 9.95 记忆版本快照失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )

    async def _step_memory_distill(
        self, user_input: str, reply: str, session_id: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """记忆蒸馏回写（2026-11-18 立项）：轮末异步归纳"值得长期记住的事实"
        进 pending_memories 候选队列，人工审阅后落 memories 温度体系。

        开关 NEUROVA_MEMORY_DISTILL（默认 sparse，仅 episodic 轮）；fail-soft——蒸馏故障不阻断
        主对话，失败计连续熔断。"""
        from neurova.memory.distiller import scheduleTurnMemory
        from neurova.memory_jobs import drainMemoryJobsAsync, handleMemoryJob

        job = scheduleTurnMemory(
            self._agt, user_input=user_input, reply=reply, session_id=session_id,
            metadata=metadata,
            memory_type=str((metadata or {}).get("memory_type") or "episodic"),
        )
        if job:
            await drainMemoryJobsAsync(handleMemoryJob, scope=job["scope"], maxJobs=1)

    async def _step_write_after_consolidation(
        self, metadata: Optional[Dict[str, Any]] = None, session_id: str = "",
    ) -> Optional[Dict[str, Any]]:
        """HS-26 写后自动巩固批窗步骤（默认 off；开关关时零步/零行为变化）。"""
        step_name = "write_after_consolidation"
        start_time = time.time()
        from contextlib import nullcontext

        from neurova.cognitive_layers.memory_layer.write_after_consolidation import (
            noteWriteAfterTurn,
            writeAfterConsolidationEnabled,
        )

        if not writeAfterConsolidationEnabled():
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="write_after_consolidation disabled",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return None
        memory_manager = self._get_dependency("memory_manager")
        if memory_manager is None:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="no memory_manager for write_after_consolidation",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return None
        try:
            neuserId, userId = memory_manager.memoryScope()
            from neurova.collaboration.memory_scope import scope_tag_for_turn, turnScopeContext

            chatScope = scope_tag_for_turn(**turnScopeContext(metadata or {}, session_id))
            scope = (
                str(getattr(memory_manager, "_agent_id", "") or "default"),
                str(neuserId or "default"),
                str(userId or "default"),
                str(chatScope or "direct"),
            )
            requestScope = getattr(memory_manager, "request_scope", None)
            ctx = (
                requestScope(neuser_id=scope[1], user_id=scope[2])
                if callable(requestScope) else nullcontext()
            )
            with ctx:
                result = noteWriteAfterTurn(memory_manager, scope)
            status = (
                StepStatus.DEGRADED
                if result.get("triggered") and result.get("failed")
                else StepStatus.EXECUTED
            )
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=status,
                    message=(
                        f"triggered={bool(result.get('triggered'))} "
                        f"turns={result.get('turns', 0)}"
                    ),
                    duration_ms=(time.time() - start_time) * 1000,
                    data={
                        "turns": result.get("turns"),
                        "triggered": bool(result.get("triggered")),
                        "skipped": result.get("skipped", ""),
                        "stats": result.get("stats"),
                    },
                )
            )
            return result
        except Exception as e:
            logger.warning("写后自动巩固步骤失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return None
