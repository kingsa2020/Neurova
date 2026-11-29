# -*- coding: utf-8 -*-
"""PostChat 会话保存、完成态归因与轮级产物。"""

import time
import uuid
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger
from neurova.post_chat_contracts import StepResult, StepStatus

logger = get_logger(__name__)


class PostChatSessionMixin:
    async def _step_save_session(
        self,
        user_input: str,
        reply: str,
        session_id: str,
        save_memory: bool,
        metadata: Dict[str, Any],
        writer_claim=None,
        user_already_persisted: bool = False,
    ) -> str:
        """保存到 session 文件（备份机制）

        P1-10: writer_claim 随行透传给 _save_to_session，围栏失效时跳过落盘。
        """
        step_name = "save_session"
        start_time = time.time()
        # Bug #4 fix: 保留原始 session_id（包括 None），不通过 or "" 转为空字符串
        result_session_id = session_id

        if not save_memory:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="save_memory=False, skip session backup",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return result_session_id

        try:
            _tool_msgs = self._agt._collect_tool_messages()
            assistant_meta = {
                "reasoning_content": getattr(self._agt, "current_reasoning", None),
                "tool_calls": _tool_msgs or None,
            }
            client_timestamp = (metadata or {}).get("client_timestamp")
            if client_timestamp:
                assistant_meta["client_timestamp"] = client_timestamp
            # 产物卡片持久化（2026-09-08）：SSE artifact 事件只活在实时流，
            # 随 assistant_metadata.artifacts 落盘（注册幂等）。装配单点
            # _collect_round_artifacts：tool_result 提取＋文档工件＋回复点名
            # 带挂（读形态/OutputRef 引用不算产出）。失败仅跳过不阻断保存。
            _artifacts = self._collect_round_artifacts(
                _tool_msgs, reply=reply,
                doc_event=self._capture_round_document(user_input, reply),
            )
            if _artifacts:
                assistant_meta["artifacts"] = _artifacts
            # P0a 注入留痕（效力闭环）：本轮进了 prompt 的反思日志 id 随消息
            # 落盘，/chat/feedback 赞踩据此裁决反思效力（session 跨重启可回溯）。
            from neurova.core.turn_context import get_turn_injected_reflections

            _injected = get_turn_injected_reflections()
            if _injected:
                assistant_meta["injected_reflections"] = list(_injected)
            # 本轮知识血缘随 assistant metadata 落盘：/chat/feedback 赞踩时
            # 按这些服务端检索出来的 fact id 写 adoption，不接受客户端自报。
            _lineage = (metadata or {}).get("knowledge_lineage_ids")
            if _lineage:
                assistant_meta["knowledge_lineage_ids"] = list(_lineage)
            # 本轮引用的溯源态随血缘一起落盘：历史回放才知道哪条是推出来的
            _derivation = (metadata or {}).get("knowledge_derivation")
            if isinstance(_derivation, dict) and _derivation:
                assistant_meta["knowledge_derivation"] = dict(_derivation)
            _citations = (metadata or {}).get("knowledge_citation_ids")
            if _citations:
                assistant_meta["knowledge_citation_ids"] = list(_citations)
            _entryIds = (metadata or {}).get("knowledge_entry_ids")
            if _entryIds:
                assistant_meta["knowledge_entry_ids"] = list(_entryIds)
            _entryCitations = (metadata or {}).get("knowledge_entry_citation_ids")
            if _entryCitations:
                assistant_meta["knowledge_entry_citation_ids"] = list(_entryCitations)
            turn_id = str(
                (metadata or {}).get("trace_id")
                or (metadata or {}).get("turn_id")
                or uuid.uuid4().hex
            )
            from neurova.quality.outcomes import classifyTurnOutcome

            turn_outcome = classifyTurnOutcome(
                (metadata or {}).get("finish_reason"),
                (metadata or {}).get("retrieval_hits"),
                (metadata or {}).get("retrieval_quality"),
                (metadata or {}).get("turn_outcome_override"),
            )
            assistant_meta["turn_id"] = turn_id
            assistant_meta["turn_outcome"] = turn_outcome
            # 过滤 None 值
            assistant_meta = {k: v for k, v in assistant_meta.items() if v is not None}

            # 会话属主的取法收成这一处函数（§6-163 裁定甲）：渠道路径显式带
            # `session_owner_id`，其余入口说话人即属主——理由与三种取值见 `resolveSessionOwner`。
            result_session_id = self._agt._save_to_session(
                user_input,
                reply,
                session_id,
                metadata,
                assistant_meta if assistant_meta else None,
                writer_claim=writer_claim,
                session_owner=self._resolveSessionOwner(metadata),
                # 本轮 user 已由管线在 LLM 之前落盘 → 只补 assistant，不重复写 user
                userAlreadyPersisted=user_already_persisted,
            )
            if not result_session_id:
                # P1-10 复审修正: 围栏拒绝（陈旧 writer）返回 ""——不能把 "" 当
                # actual_session_id 下传（Bug#4 修复会把它当回退值写脏记忆归属），
                # 回退原始 session_id 并把该步标 SKIPPED 以示未落盘
                logger.info("session 落盘被写入围栏拒绝（陈旧 writer），回退原 session_id")
                result_session_id = session_id
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.SKIPPED,
                        message="session save fenced out (stale writer claim)",
                        duration_ms=(time.time() - start_time) * 1000,
                        data={"session_id": result_session_id},
                    )
                )
                return result_session_id
            agent_id = str(getattr(getattr(self._agt, "config", None), "agent_id", "") or "")
            self._recordTurnOutcome(
                metadata, turn_id, result_session_id, agent_id, turn_outcome
            )
            self._recordKnowledgeTokenUsage(metadata, result_session_id, turn_id)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.EXECUTED,
                    message=f"Session saved: {result_session_id}",
                    duration_ms=(time.time() - start_time) * 1000,
                    data={"session_id": result_session_id},
                )
            )
        except Exception as e:
            # Bug #1 fix: 编程错误（TypeError/AttributeError/NameError 等）必须 re-raise
            # 不能被降级为 FAILED 静默返回，否则 P0-C2 的 re-raise 机制失效
            if isinstance(e, self._PROGRAMMING_ERRORS):
                raise
            logger.warning("Session备份失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )

        return result_session_id

    @staticmethod
    def _recordTurnOutcome(metadata, turn_id: str, session_id: str,
                           agent_id: str, outcome: str) -> None:
        """把本轮完成态写进质量事件账；失败只降级观测，不阻断保存。"""
        try:
            from neurova.quality import get_quality_store

            # 租户段（P1-7）：HTTP 端点已在请求边界把 tenant_id 注入 metadata；
            # 其它入口拿不到就落空串（质量账按无段信号如实记录，不臆造归属）。
            get_quality_store().recordTurnOutcome(
                turn_id, session_id,
                agentId=agent_id,
                channel=str((metadata or {}).get("channel") or ""),
                outcome=outcome,
                tenantId=str((metadata or {}).get("tenant_id") or ""),
                metadata={
                    "finish_reason": (metadata or {}).get("finish_reason", ""),
                    "retrieval_hits": (metadata or {}).get("retrieval_hits"),
                    "retrieval_quality": (metadata or {}).get("retrieval_quality"),
                },
            )
        except Exception as exc:  # noqa: BLE001 - 质量账失败不阻断保存
            logger.debug("质量完成态写入跳过: %s", exc)

    @staticmethod
    def _recordKnowledgeTokenUsage(
        metadata: Dict[str, Any], session_id: str, turn_id: str = ""
    ) -> int:
        """把本轮 token 摊到 fact 与文档 entry，差额记未归因。

        turn_id 是轮级幂等键：同一会话第二轮不会被 source_turn_id 的旧幂等跳过。
        fact 与 entry 共用一次生成分摊（subject 取两者并集），写账时分表；
        检索侧同理，最后只剩真正无法映射的 token 进未归因桶。
        """
        lineage = list(dict.fromkeys(
            str(x) for x in ((metadata or {}).get("knowledge_lineage_ids") or []) if x
        ))
        entryIds = list(dict.fromkeys(
            str(x) for x in ((metadata or {}).get("knowledge_entry_ids") or []) if x
        ))
        retrieval_tokens = (metadata or {}).get("knowledge_retrieval_tokens") or {}
        entry_retrieval_tokens = (
            (metadata or {}).get("knowledge_entry_retrieval_tokens") or {}
        )
        retrieval_total = int(
            (metadata or {}).get("knowledge_retrieval_tokens_total") or 0
        )
        if not retrieval_total:
            retrieval_total = (
                sum(int(value or 0) for value in retrieval_tokens.values())
                + sum(int(value or 0) for value in entry_retrieval_tokens.values())
            )
        if not lineage and not entryIds and retrieval_total <= 0:
            return 0
        try:
            from neurova.core.usage_accounting import get_usage_accounting
            from neurova.knowledge.foundation import get_knowledge_fact_store
            from neurova.knowledge.usage_attribution import allocateGenerationTokens

            store = get_knowledge_fact_store()
            written = 0
            last = get_usage_accounting().last_call() or {}
            prompt = int(last.get("prompt_tokens") or 0)
            completion = int(last.get("completion_tokens") or 0)
            model = str(last.get("model") or "")
            estimated = bool(last.get("estimated"))
            retrieval_estimated = bool(
                (metadata or {}).get("knowledge_retrieval_tokens_estimated", True)
            )
            retrieval_model = str(
                (metadata or {}).get("knowledge_retrieval_tokens_model") or model
            )
            subjects = list(dict.fromkeys(lineage + entryIds))
            if subjects and (prompt > 0 or completion > 0):
                citationIds = list(dict.fromkeys(
                    list((metadata or {}).get("knowledge_citation_ids") or [])
                    + list((metadata or {}).get("knowledge_entry_citation_ids") or [])
                ))
                weights = {
                    **dict((metadata or {}).get("knowledge_lineage_scores") or {}),
                    **dict((metadata or {}).get("knowledge_entry_scores") or {}),
                }
                allocations, _unattributed, attribution = allocateGenerationTokens(
                    subjects, prompt, completion,
                    citationIds=citationIds,
                    weights=weights,
                )
                factAlloc = {fid: allocations[fid] for fid in lineage if fid in allocations}
                entryAlloc = {eid: allocations[eid] for eid in entryIds if eid in allocations}
                entryAttributed = sum(p + c for p, c in entryAlloc.values())
                written += store.recordTokenUsageAllocations(
                    turn_id, factAlloc,
                    promptTokens=prompt, completionTokens=completion,
                    sourceTurnId=session_id, model=model, estimated=estimated,
                    attribution=attribution,
                    additionalAttributed=entryAttributed,
                )
                written += store.recordEntryTokenUsageAllocations(
                    turn_id, entryAlloc,
                    promptTokens=prompt, completionTokens=completion,
                    sourceTurnId=session_id, model=model, estimated=estimated,
                    attribution=attribution,
                )
            attributed_retrieval = 0
            for fact_id, tokens in retrieval_tokens.items():
                try:
                    count = int(tokens or 0)
                    wrote = store.recordTokenUsage(
                        [str(fact_id)], count, 0,
                        sourceTurnId=session_id, turnId=turn_id,
                        phase="retrieval", model=retrieval_model,
                        estimated=retrieval_estimated,
                    )
                    written += wrote
                    if wrote:
                        attributed_retrieval += count
                except Exception:  # noqa: BLE001 - 单条检索归因失败不阻断其它
                    continue
            for entry_id, tokens in entry_retrieval_tokens.items():
                try:
                    count = int(tokens or 0)
                    wrote = store.recordEntryTokenUsage(
                        [str(entry_id)], count, 0,
                        sourceTurnId=session_id, turnId=turn_id,
                        phase="retrieval", model=retrieval_model,
                        estimated=retrieval_estimated,
                    )
                    written += wrote
                    if wrote:
                        attributed_retrieval += count
                except Exception:  # noqa: BLE001 - 单条检索归因失败不阻断其它
                    continue
            unattributed_retrieval = max(0, retrieval_total - attributed_retrieval)
            if unattributed_retrieval > 0:
                written += store.recordRetrievalUnattributed(
                    turn_id, unattributed_retrieval,
                    sessionId=session_id, model=retrieval_model,
                )
            return written
        except Exception as exc:  # noqa: BLE001 - 归因失败不阻断保存
            logger.debug("知识 token 归因跳过: %s", exc)
            return 0

    def _round_identity(self) -> tuple:
        """本轮 (agent_id, user_id)——产物两处提取（工具产物/文档工件）
        共用的同一身份读法（单一事实源，教义第 6 条）。

        B-5 契约注释：身份读取与 tool_executor._agent_identity 一致——
        私有显式位（测试替身/显式写入方）优先于 public 别名，防真值影子
        遮蔽显式身份（B5 契约锁定该顺序；P2-22 的删除被该契约打回，
        见 tool_executor._agent_identity 的同款注释）
        """
        agent_id = str(getattr(self._agt.config, "agent_id", "") or "")
        user_id = str(
            getattr(self._agt, "_current_user_id", None)
            or getattr(self._agt, "current_user_id", None)
            or ""
        )
        return agent_id, user_id

    def _capture_round_document(self, user_input: str, reply: str) -> Optional[Dict[str, Any]]:
        """文档型回复落成 md 工件（命名=任务内容+日期），进产出物面。

        判据与命名见 `neurova/agent/document_artifact.py`（独立深模块，
        不回填本管线）。失败降级为 None：工件是增强能力，不阻断会话保存。
        """
        try:
            from neurova.agent.document_artifact import capture_document_artifact

            agent_id, user_id = self._round_identity()
            return capture_document_artifact(
                user_input=user_input,
                reply=reply,
                agent_id=agent_id,
                user_id=user_id,
            )
        except Exception as e:  # noqa: BLE001 - 工件缺失不影响会话
            logger.debug("文档工件捕获降级: %s", e)
            return None

    def _collect_round_artifacts(self, tool_msgs: List[Dict[str, Any]], reply: str = "",
                                 doc_event: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """从本轮 tool_result 列表提取产物并装配（落盘到 assistant_metadata.artifacts）。

        与 SSE 出口共用 extract_tool_artifacts（读形态判读+注册+事件形态），
        输出即 artifact SSE 事件形态，前端历史回放按 artifactFromEvent 同构
        恢复。装配经 merge_round_artifacts 单点收口：tool_result 提取＋文档
        工件（doc_event）＋回复点名带挂既有产物。失败逐项跳过（artifact
        是增强能力，不阻断会话保存）。
        """
        events: List[Dict[str, Any]] = []
        try:
            from neurova.api.endpoints.artifacts_api import extract_tool_artifacts, merge_round_artifacts

            # A-03: Agent 的 agent_id 在 config.agent_id（与 :1463/:1588/:1973
            # 兄弟调用点一致）——原写法恒为空串
            agent_id, user_id = self._round_identity()
            for tm in tool_msgs or []:
                if not isinstance(tm, dict) or tm.get("type") != "tool_result":
                    continue
                result_text = tm.get("result")
                if not isinstance(result_text, str) or not result_text:
                    continue
                try:
                    events.extend(
                        extract_tool_artifacts(
                            str(tm.get("tool_name", "")),
                            result_text,
                            agent_id=agent_id,
                            user_id=user_id,
                        )
                    )
                except Exception as e:  # noqa: BLE001 - 单条产物失败不影响其余
                    logger.debug("产物提取跳过: %s", e)
            events = merge_round_artifacts(events, reply=reply, user_id=user_id, doc_event=doc_event)
        except Exception as e:  # noqa: BLE001 - 整体降级：产物缺失不影响会话
            logger.debug("产物收集降级: %s", e)
        return events
