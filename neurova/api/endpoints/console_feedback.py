# -*- coding: utf-8 -*-
"""console 反馈回写辅助（批次 5 拆分：反馈域从 console.py 迁出）。

八条 best-effort 回写通道：知识事实 / 文档条目 / 记忆温度 / 通道权重 /
结晶器证据 / EKB 成败位 / 反思效力 / 标注固化。路由仍在 console.py，
本模块只承载实现；console.py 再导出同名符号，历史 monkeypatch/patch 路径不破。
"""

from __future__ import annotations

import typing

from neurova.core.logger import get_logger

logger = get_logger(__name__)


def _agentInstance(agentId: str):
    """取 agent 实例：经 console 门面读，保持 `console.get_agent_instance`
    的既有 monkeypatch 缝（测试与启动装配都在那一处替换）。"""
    from neurova.api.endpoints import console as consoleModule

    return consoleModule.get_agent_instance(agent_id=agentId)


def _apply_feedback_to_facts(
    lineage_ids, feedback: str, corrected_answer: typing.Optional[str]
) -> typing.Dict[str, typing.Any]:
    """把用户回执写回本轮知识事实（服务端血缘 id，不接受客户端自报）。

    三态口径：like→success；dislike→failure；有 corrected_answer→failure（答错了）。
    单条事实不存在只记错误，不阻断其余回写，也不阻断反馈主链路。
    """
    ids = [str(x) for x in (lineage_ids or []) if x]
    if not ids or not feedback:
        return {"recorded": 0, "errors": [], "outcome": None}
    outcome = "success" if feedback == "like" else "failure"
    if (corrected_answer or "").strip():
        outcome = "failure"
    from neurova.knowledge.foundation import get_knowledge_fact_store

    store = get_knowledge_fact_store()
    recorded = 0
    errors = []
    for fact_id in ids:
        try:
            store.recordAdoption(fact_id, outcome)
            recorded += 1
        except (LookupError, ValueError, TypeError) as exc:
            errors.append({"fact_id": fact_id, "error": str(exc)})
    if errors:
        logger.warning("知识采纳回写部分失败: %s", errors[:5])
    return {"recorded": recorded, "errors": errors, "outcome": outcome}


def _apply_feedback_to_entries(
    repo, agent_id: str, entry_ids, feedback: str,
    corrected_answer: typing.Optional[str],
) -> typing.Dict[str, typing.Any]:
    """把回执写回**无 fact lineage 的文档条目**；entry id 同样只来自服务端注入。"""
    ids = [str(x) for x in (entry_ids or []) if x]
    if not ids or not feedback:
        return {"recorded": 0, "errors": [], "outcome": None}
    outcome = "success" if feedback == "like" else "failure"
    if (corrected_answer or "").strip():
        outcome = "failure"
    recorded = 0
    errors = []
    writer = getattr(repo, "recordEntryAdoption", None)
    for entry_id in ids:
        try:
            if not callable(writer) or not writer(agent_id or "default", entry_id, outcome):
                raise LookupError("entry not found")
            recorded += 1
        except (LookupError, ValueError, TypeError) as exc:
            errors.append({"entry_id": entry_id, "error": str(exc)})
    if errors:
        logger.warning("知识条目采纳回写部分失败: %s", errors[:5])
    return {"recorded": recorded, "errors": errors, "outcome": outcome}


def _apply_feedback_to_memory(
    repo, agent_id: str, session_id: str, timestamp: str, feedback: str
) -> None:
    """反馈质量闭环：点赞强化 / 点踩抑制该轮记忆温度（best-effort）。

    点赞的记忆温度 +10（更易被召回），点踩 -15（加速遗忘），
    由 MemCore.apply_feedback_to_memories 实现。
    """
    try:
        agent = _agentInstance(agent_id or "")
    except Exception as e:
        logger.warning("获取 agent 实例失败 (session=%s): %s", session_id, e)
        return
    if agent is None:
        return
    memory_agent = getattr(agent, "memory_agent", None)
    if memory_agent is None or not hasattr(memory_agent, "apply_feedback_to_memories"):
        return
    try:
        round_data = repo.get_round(agent_id=agent_id, session_id=session_id, timestamp=timestamp)
        if not round_data:
            return

        def _content(msg) -> str:
            return msg.get("content", "") if isinstance(msg, dict) else ""

        memory_agent.apply_feedback_to_memories(
            session_id=session_id,
            user_input=_content(round_data.get("user")),
            agent_response=_content(round_data.get("assistant")),
            feedback=feedback,
            approx_ts=timestamp,
        )
    except Exception as e:
        logger.warning("反馈记忆温度更新失败 (session=%s): %s", session_id, e)


def _apply_feedback_to_channels(
    agent_id: str, session_id: str, feedback: str
) -> None:
    """反馈自适应通道写侧：按该会话最近一轮的意图/贡献通道调权重（best-effort）。"""
    try:
        agent = _agentInstance(agent_id or "")
    except Exception as e:
        logger.warning("获取 agent 实例失败 (session=%s): %s", session_id, e)
        return
    if agent is None:
        return
    memory_agent = getattr(agent, "memory_agent", None)
    if memory_agent is None or not hasattr(memory_agent, "apply_feedback_to_channel_weights"):
        return
    try:
        adjusted = memory_agent.apply_feedback_to_channel_weights(
            session_id=session_id, feedback=feedback)
        if adjusted:
            logger.info(
                "反馈已作用于通道权重: session=%s, feedback=%s, 通道数=%s",
                session_id, feedback, adjusted,
            )
    except Exception as e:
        logger.warning("反馈通道权重更新失败 (session=%s): %s", session_id, e)


def _apply_feedback_to_crystallizer(
    repo, agent_id: str, session_id: str, timestamp: str, feedback: str
) -> int:
    """把用户回执补进结晶器的证据面（§6-209，用户裁定甲）。

    此前反馈只喂温度/反思/动机三面，结晶器的证据闸永远看到 `evidenced=0`——
    模式因此永不结晶。这里按**该轮的用户原文**取模式键（与 `observe` 同一个
    `_extract_pattern_key`，不在反馈侧重造一份推导），只给该轮的**工具**条目补票；
    纯对话轮的 `chat` 伪条目不补（把"寒暄被赞"结晶成模式正是 2026-09-05 那条教训）。
    best-effort：补不上票不该让反馈本身失败。
    """
    try:
        agent = _agentInstance(agent_id or "")
    except Exception as e:  # noqa: BLE001
        logger.warning("获取 agent 实例失败 (session=%s): %s", session_id, e)
        return 0
    crystallizer = getattr(agent, "crystallizer", None) if agent else None
    if crystallizer is None:
        return 0
    try:
        round_data = repo.get_round(agent_id=agent_id, session_id=session_id, timestamp=timestamp)
        userText = (round_data or {}).get("user") or {}
        text = userText.get("content", "") if isinstance(userText, dict) else ""
        if not text:
            return 0
        attached = crystallizer.attachTurnOutcome(text, feedback == "like")
        if attached:
            logger.info(
                "用户回执补进结晶证据 %d 条 (session=%s, feedback=%s)",
                attached, session_id[:8], feedback)
        return attached
    except Exception as e:  # noqa: BLE001
        logger.warning("结晶证据补票失败 (session=%s): %s", session_id, e)
        return 0


def _apply_feedback_to_ekb(repo, agent_id: str, session_id: str, timestamp: str, feedback: str) -> int:
    """把用户回执补进 EKB 成败位（T1 证据供给增强，结晶器第四面扇出的同族第五面）。

    缺口是实算出来的：EKB 382 条沉淀里 374 条纯对话轮的 success 恒 NULL——纯对话轮
    没有工具回执，服务端票据只认「同参数值结构的历史票」，这些行永远无法被质量评估。
    赞踩是该轮唯一真实已知的结局信号。只填 NULL（回执/票据结论优先）、不碰
    evidence_state（工单 010：证据只认服务端票据）。best-effort：补不上票不让反馈失败。
    """
    try:
        from neurova.skills.experience_knowledge_base import get_experience_knowledge_base

        round_data = repo.get_round(agent_id=agent_id, session_id=session_id, timestamp=timestamp)
        user = (round_data or {}).get("user") or {}
        text = user.get("content", "") if isinstance(user, dict) else ""
        if not text:
            return 0
        attached = get_experience_knowledge_base().attachUserOutcome(
            agent_id or None, text, feedback == "like")
        if attached:
            logger.info(
                "用户回执补进 EKB 成败位 %d 行 (session=%s, feedback=%s)",
                attached, session_id[:8], feedback)
        return attached
    except Exception as e:  # noqa: BLE001
        logger.warning("EKB 成败位补票失败 (session=%s): %s", session_id, e)
        return 0


async def _apply_feedback_to_reflections(agent, repo, session_id: str, timestamp: str, feedback: str) -> int:
    """反思效力反馈（P0b）：赞踩裁决该轮实际注入过的反思日志。

    该轮 assistant metadata.injected_reflections（P0a 留痕）→ 逐条：
    like→validate_application（进入最高信任层，validated 优先注入）；
    dislike→register_negative_feedback（降置信，跌破阈值转 rejected）。
    返回裁决条数。无痕迹（该轮未注入反思）返回 0。
    """
    glog = getattr(agent, "growth_log_manager", None) if agent else None
    if glog is None:
        return 0
    round_data = repo.get_round(
        agent_id=getattr(agent, "config", None).agent_id if getattr(agent, "config", None) else "",
        session_id=session_id,
        timestamp=timestamp,
    )
    if not round_data:
        return 0
    assistant = round_data.get("assistant") or {}
    trace = (assistant.get("metadata") or {}).get("injected_reflections") or []
    count = 0
    for rid in trace:
        if feedback == "like":
            if await glog.validate_application(rid, {"source": "user_vote", "vote": "like"}):
                count += 1
        elif feedback == "dislike":
            if glog.register_negative_feedback(rid):
                count += 1
    return count


def _maybe_crystallize_annotation(
    store,
    feedback: str,
    user_input: str,
    agent_response: str,
    corrected_answer: typing.Optional[str],
) -> bool:
    """P2 标注闭环：点赞 + 修正文本 → 固化为精准回复命中表。

    纯点赞（无修正）不落表（同义反复无价值）；点踩永不落表（负样本
    走记忆温度抑制链路）；同问重复修正更新原条目（不堆积）。
    """
    if feedback != "like" or not (corrected_answer or "").strip():
        return False
    try:
        norm_q = user_input.strip()
        if not norm_q:
            return False
        existing = store._conn.execute(
            "SELECT id FROM annotations WHERE question_norm = ?",
            (__import__("neurova.core.annotation_store", fromlist=["normalize_query"]).normalize_query(norm_q),),
        ).fetchone()
        if existing:
            store.update_answer(existing["id"], corrected_answer.strip())
        else:
            store.add(question=norm_q, answer=corrected_answer.strip(), source="feedback")
        return True
    except Exception as e:  # noqa: BLE001 — 标注固化失败不阻断反馈主链路
        logger.warning("标注固化失败: %s", e)
        return False


async def submitChatFeedback(body, request, current_user) -> typing.Dict[str, typing.Any]:
    """点赞/点踩写面（Phase 4 拆分：路由体从 console.py 迁出）。

    持久化到该轮 assistant 消息 metadata，并扇出到记忆温度/通道权重/结晶器/
    EKB/反思效力/动机/标注七个证据面。门面路由只保留签名与文档；所有跨模块
    依赖经 `console` 门面惰性读取，历史 monkeypatch 缝（
    `console._get_user_id` / `console._find_session_target` /
    `console.get_agent_instance` / `console._apply_feedback_to_*` 等）不变。
    """
    from fastapi import HTTPException

    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    target = consoleModule._find_session_target(repo, body.session_id, user_id)
    agent_id = target.get("agent_id", "")
    # P1-1：反馈扇出（记忆温度/通道权重/结晶/反思/动机）全部按该 agent 实例落笔，
    # 会话属主不等于 agent 属主——在此过一次属主门，覆盖端点体与各 _apply_feedback_*
    # 助手里全部 get_agent_instance 命中点（教义第 5 条同路径一次收口）。
    consoleModule._gate_agent_instance(agent_id, current_user, action="提交反馈")

    ok = repo.update_message_metadata(
        agent_id=agent_id,
        session_id=body.session_id,
        timestamp=body.timestamp,
        metadata_patch={"feedback": body.feedback},
        role="assistant",
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Message not found")

    fact_result = {"recorded": 0, "errors": [], "outcome": None}
    entry_result = {"recorded": 0, "errors": [], "outcome": None}
    # 记忆温度反馈（best-effort，不阻断反馈持久化结果；取消反馈不做温度操作）
    if body.feedback:
        try:
            _round = repo.get_round(
                agent_id=agent_id, session_id=body.session_id, timestamp=body.timestamp
            )
            _assistant_meta = ((_round or {}).get("assistant") or {}).get("metadata") or {}
            fact_result = consoleModule._apply_feedback_to_facts(
                _assistant_meta.get("knowledge_lineage_ids"),
                body.feedback,
                body.corrected_answer,
            )
            entry_result = consoleModule._apply_feedback_to_entries(
                repo, agent_id,
                _assistant_meta.get("knowledge_entry_ids"),
                body.feedback,
                body.corrected_answer,
            )
        except Exception as e:  # noqa: BLE001 — 采纳回写失败不阻断既有反馈链
            logger.warning("知识采纳回写失败: %s", e)
        consoleModule._apply_feedback_to_memory(
            repo, agent_id, body.session_id, body.timestamp, body.feedback)
        # 反馈自适应通道：按该会话最近一轮的意图/贡献通道调权重（写侧）。
        consoleModule._apply_feedback_to_channels(
            agent_id, body.session_id, body.feedback)
        # §6-209 第四面扇出：把该轮回执补进结晶器证据面（只补工具条目，寒暄轮不补）。
        consoleModule._apply_feedback_to_crystallizer(
            repo, agent_id, body.session_id, body.timestamp, body.feedback)
        # 第五面扇出（T1 证据供给增强）：补进 EKB 成败位——只填 NULL，证据态不动。
        consoleModule._apply_feedback_to_ekb(
            repo, agent_id, body.session_id, body.timestamp, body.feedback)
        # 2026-09-15 P0b 反思效力反馈：赞/踩裁决该轮实际注入过的反思日志
        # （assistant metadata.injected_reflections 留痕，见 turn_context）。
        # like→validated（升最高信任层）；dislike→降置信/转 rejected。best-effort。
        try:
            _rflx_agent = consoleModule.get_agent_instance(agent_id=agent_id or "")
            _verdicts = await consoleModule._apply_feedback_to_reflections(
                _rflx_agent, repo, body.session_id, body.timestamp, body.feedback
            )
            if _verdicts:
                logger.info(
                    "反思效力反馈裁决 %s 条 (session=%s, feedback=%s)",
                    _verdicts, body.session_id, body.feedback,
                )
        except Exception as e:  # noqa: BLE001
            logger.warning("反思效力反馈处理失败: %s", e)
        # 2026-09-15 动机真实化：点赞→使命感观察（用户肯定贡献价值）。
        # 点踩不记贡献——PurposeDrive 强度按窗口内贡献计数，低 impact 同样
        # 虚增；负反馈的真实效果已由上方记忆温度 -15 链路承担。best-effort。
        if body.feedback == "like":
            try:
                _agent = consoleModule.get_agent_instance(agent_id=agent_id or "")
                _ledger = getattr(_agent, "intrinsic_motivation", None) if _agent else None
                if _ledger:
                    _ledger.observe_purpose(
                        contribution=f"用户对回复点赞（session {body.session_id[:8]}）",
                        impact=0.9,
                    )
            except Exception as e:  # noqa: BLE001
                logger.debug("反馈动机观察失败: %s", e)
        # P2 标注闭环：点赞 + 修正 → 精准回复命中表（best-effort）
        if body.corrected_answer is not None:
            try:
                round_data = repo.get_round(
                    agent_id=agent_id, session_id=body.session_id, timestamp=body.timestamp)
                _round_user = (round_data or {}).get("user")
                _round_assistant = (round_data or {}).get("assistant")
                _user_text = (
                    _round_user.get("content", "") if isinstance(_round_user, dict) else "")
                _agent_text = (
                    _round_assistant.get("content", "") if isinstance(_round_assistant, dict) else "")
                from neurova.core.annotation_store import get_annotation_store

                consoleModule._maybe_crystallize_annotation(
                    get_annotation_store(), body.feedback, _user_text, _agent_text,
                    body.corrected_answer,
                )
            except Exception as e:  # noqa: BLE001
                logger.warning("标注闭环处理失败: %s", e)

    response: typing.Dict[str, typing.Any] = {"code": 0, "message": "Feedback saved"}
    if (
        fact_result.get("recorded") or fact_result.get("errors")
        or entry_result.get("recorded") or entry_result.get("errors")
    ):
        response["data"] = {
            "facts_recorded": fact_result.get("recorded", 0),
            "fact_errors": fact_result.get("errors", []),
            "fact_outcome": fact_result.get("outcome"),
            "entries_recorded": entry_result.get("recorded", 0),
            "entry_errors": entry_result.get("errors", []),
            "entry_outcome": entry_result.get("outcome"),
        }
    return response
