# -*- coding: utf-8 -*-
"""ChatPipeline 附件注入与视觉轮装配。"""
from typing import Any, Dict, List, Optional, Tuple

from neurova.agent.attachment_turn_injection import (
    AUDIO_ATTACHMENT_FILE_TYPES,
    MEDIA_ATTACHMENT_FILE_TYPES,
    visionImagePart as _visionImagePart,
)
from neurova.agent.chat_context import ChatContext
from neurova.core.logger import get_logger
from neurova.voice_context_module import VOICE_CONTEXT_KEY, attachVoiceContext

logger = get_logger(__name__)


def composeUnparseableAttachmentNotice(
    filename: str,
    file_type: str,
    status: str,
    file_id: str = "",
    primitive: Optional[str] = None,
) -> str:
    """抽取不到文本时的注入文案（**单源构造点**，含句柄、原因、可用原语）。

    为什么必须带句柄：附件落在 `data/storage/users/**` 下，而 `file_search` /
    `file_list` 锚定 agent 工作区（`_resolve_agent_path`），**永远看不到它**。
    没有 `file_id` 时 agent 对"不可抽取的附件"结构上无从下手。

    为什么原语要么点名真名、要么明说没有：附件取用凭证只有 `file_id`（D1），
    通用读者 `attachment_read` 只能按句柄返回元数据/可抽取正文，读不了任意
    二进制容器；专用容器（如 SQLite）走各自的专用原语。此时若编一个
    `file_parse` 之类的名字（只收工作区路径、不收 file_id），模型会拿一条读
    不到该附件的工具去试——那是假路标，比"没有"更坏（教义第 2 条：诚实形态暴露）。
    """
    parts = [
        f"[用户上传了文件 {filename}（{file_type}），未能抽取文本内容]",
        f"原因: {status}",
    ]
    if file_id:
        parts.append(f"附件句柄 file_id={file_id}（服务端路径不对外，取用一律凭该句柄）")
    if primitive:
        parts.append(f"如需读取内容，请用 `{primitive}` 并传上述 file_id。")
    else:
        parts.append(
            "当前无可用正文抽取原语：现有工具面没有原语能按 file_id 抽取这类附件的正文"
            "（`attachment_read` 仅能返回附件元数据）。"
        )
    return " ".join(parts)



class ChatAttachmentMixin:
    """附件、视觉路由与轮末清理行为。"""

    async def _step_inject_attachments(self, ctx: ChatContext):
        """把附件内容注入对话上下文（R-3 附件多模态）。

        契约:
        - metadata.attachments（console attach_files 注入）逐项读取磁盘内容
        - 文本/文档（txt/md/rst/code/docx/xlsx/pptx/pdf/csv）抽取文本并入
          ctx.user_input（"用户上传了文件 X 内容如下"段落）
        - 图像 → 转为 OpenAI content list（多模态 LLM 直接接收）
        - 视频 → 抽关键帧，走**同一条**图像通道；一帧都没取到就把原因如实写进本轮文本
        - 音频 → 转写成 ASR 原产物，写进 `VOICE_CONTEXT_KEY`（与渠道预检同一个键、同一个读侧）；
          转写不到则把原因写进本轮文本
        - 解析失败 → 降级为文件名提示，不中断对话

        无 attachments 时零副作用；文件读取失败不抛异常（附件问题不拖垮聊天）。
        """
        # P1-6：$/@ 技能 mention 全文注入——命中技能的
        # SKILL.md 指令体随本轮 user_input 进入 LLM（随请求消亡，同附件语义）；
        # 无 mention/registry 时原样，任何失败不影响聊天
        try:
            from neurova.skills.skill_injection import inject_skill_mentions

            registry = getattr(self._agent, "_skill_registry", None)
            # Wave H-W2：view 在场则只允许可见集内技能注入（跨用户私库正文
            # 泄露面的根治点）；无视图回退现状全量
            _allowed = None
            try:
                from neurova.core.turn_context import get_turn_skill_view

                _view = get_turn_skill_view()
                _allowed = set(_view.skills) if _view is not None else None
            except Exception:  # noqa: BLE001
                _allowed = None
            _enriched = inject_skill_mentions(ctx.user_input or "", registry, allowed_names=_allowed)
            if _enriched != ctx.user_input:
                ctx.user_input = _enriched
                logger.info("[技能注入] mention 指令体已注入本轮")
        except Exception:  # noqa: BLE001
            logger.debug("技能 mention 注入失败(忽略)", exc_info=True)

        if not isinstance(ctx.metadata, dict):
            return
        attachments = ctx.metadata.get("attachments")
        if not isinstance(attachments, list) or not attachments:
            return

        framesByFileId = await self._resolveAttachmentFrames(attachments)
        transcripts = await self._resolveAttachmentTranscripts(attachments)
        enriched, vision_parts = self._inject_attachments_into_input(
            ctx.user_input or "", attachments, framesByFileId, transcripts
        )
        ctx.user_input = enriched
        # 附件注入在 build_context 之前：文本已进入 user_input，构建上下文时
        # 会被送入 LLM；图像切片由 build_context 之后的 _apply_vision_attachments
        # 挂到 context 最后一条 user 消息（此处 ctx.context 尚未构建，推迟处理）。
        # 2026-09-07 根因修复：原挂共享管线实例（self._pending_vision_parts），
        # 并发请求图片互串/异常残留泄漏到下个请求；改挂 ctx 随请求生命周期走
        ctx._pending_vision_parts = vision_parts

        # 音频附件的转写产物接进**既有读侧**：`chat_pipeline` 之后那一步取
        # `ctx.metadata[VOICE_CONTEXT_KEY]`，由 `orchestrator.voiceContextLines()` 渲进 prompt，
        # 渠道预检写的就是这个键、就是这个 ASR 原产物形态。这里再拼一份注入文本就是第二条通道。
        for transcript, _reason in transcripts.values():
            if transcript:
                attachVoiceContext(ctx.metadata, transcript)
                break

        logger.info(
            "[附件注入] %d 个附件处理完成, vision_parts=%d",
            len(attachments),
            len(vision_parts),
        )


    def _extractAttachmentFrames(self, attachment: Dict) -> Tuple[List[bytes], str]:
        """抽帧 seam：实现搬在 `attachment_turn_injection`（本文件只留转发）。

        留作方法而不是直接调模块函数，是因为它是**判据的装配点**：多档用例按这个名字
        monkeypatch 掉真 ffmpeg，搬动实现不改变那一面。
        """
        from neurova.agent import attachment_turn_injection as injection

        return injection.extractAttachmentFrames(self, attachment)


    async def _resolveAttachmentFrames(self, attachments: List[Dict]) -> Dict[str, Tuple[List[bytes], str]]:
        """帧解析 seam（同 `_extractAttachmentFrames`：实现在新模块，此处只转发）。"""
        from neurova.agent import attachment_turn_injection as injection

        return await injection.resolveAttachmentFrames(self, attachments)


    async def _transcribeAttachmentAudio(self, attachment: Dict) -> Tuple[Dict[str, Any], str]:
        """转写 seam（同上：实现在新模块，此处只转发）。"""
        from neurova.agent import attachment_turn_injection as injection

        return await injection.transcribeAttachmentAudio(self, attachment)


    async def _resolveAttachmentTranscripts(
        self, attachments: List[Dict]
    ) -> Dict[str, Tuple[Dict[str, Any], str]]:
        """转写汇总 seam（同上：实现在新模块，此处只转发）。"""
        from neurova.agent import attachment_turn_injection as injection

        return await injection.resolveAttachmentTranscripts(self, attachments)


    def _flush_vision_attachments(self, ctx: ChatContext):
        """build_context 之后调用：把保存的图像切片挂到 context 最后一条 user 消息。"""
        vision_parts = getattr(ctx, "_pending_vision_parts", None)
        if vision_parts:
            self._apply_vision_attachments(ctx, vision_parts)
            # 先激活图像轮路由再清切片（激活守卫读 _pending_vision_parts 判定图像轮）
            self._maybe_activate_vision_routing(ctx)
            ctx._pending_vision_parts = None
        # R2-4 防线：请求装配最终出口强制"历史图片只保留最近 N 轮"。
        # 当前设计图片仅当轮挂载（本调用为 no-op），但上游任何未来变化
        # （截图进上下文、RS 远程会话平面）都不会悄悄撑爆 LLM 上下文。
        self._apply_image_retention(ctx)


    def _apply_image_retention(self, ctx: ChatContext):
        """对 ctx.context 应用历史图片保留策略（失败静默，不影响主流程）。"""
        context = getattr(ctx, "context", None)
        if not isinstance(context, list) or not context:
            return
        try:
            from neurova.agent.image_retention import apply_image_retention

            # keep_last 分档单源：基础档调用时读 model_limits（不 import 期绑定
            # 快照），与 attachment_parser / files_api 的多模态预算同源同值
            # （卡 L1 收口）；长上下文模型按窗口分档放宽——只裁更旧的图
            # （reference_af P1-6，档位单源在 context/image_trim_policy）。
            cleaned, stats = apply_image_retention(
                context, keep_last=self._resolveImageKeepWindow()
            )
            if stats.get("images_removed"):
                logger.info("历史图片保留策略生效: %s", stats)
            ctx.context = cleaned
        except Exception:  # noqa: BLE001 - 防线失败不影响主流程
            logger.debug("历史图片保留策略执行失败（跳过）", exc_info=True)


    def _resolveImageKeepWindow(self) -> int:
        """图像保留窗口分档（reference_af P1-6「长上下文模型只裁旧图」）。

        按当前模型上下文窗口分档解析 keep 窗（基础档/长上下文档/超长上下文档，
        档位单源在 `context/image_trim_policy`）；解析失败回落基础档单源
        （调用时读 model_limits，不 import 期绑定快照）。
        """
        try:
            from neurova.context.image_trim_policy import resolveImageKeepWindow

            provider_id = str(getattr(self.config, "llm_provider", "") or "")
            return int(resolveImageKeepWindow(self._current_model_name(), provider_id))
        except Exception:  # noqa: BLE001 - 分档失败回落基础档，不影响主流程
            logger.debug("图像保留窗口分档解析失败（回落基础档）", exc_info=True)
            from neurova.llm import model_limits

            return int(model_limits.MULTIMODAL_IMAGE_RETAIN_PER_TURN)


    def _current_model_name(self) -> str:
        """当前 agent 配置的模型名（测试/异常安全）。"""
        try:
            return str(getattr(self.config.llm_config, "model", "") or "")
        except Exception:
            return ""


    def _maybe_activate_vision_routing(self, ctx: ChatContext):
        """图像轮自动路由：当前模型缺 vision 时，本轮覆盖到有 vision 的模型。

        覆盖是请求级 ContextVar（见 llm_routing_overlay）：不 rebuild_loop、
        不改 config、不落盘——用户手动选的模型在无图轮原样生效。
        解析不到候选（全库无 vision 模型）时保持现状，不凭空造能力。
        """
        if not getattr(ctx, "_pending_vision_parts", None):
            return None
        from neurova.llm import llm_routing_overlay as _overlay

        current = self._current_model_name()
        resolved = _overlay.resolve_vision_capable_model(current)
        if not resolved:
            logger.info("[视觉路由] 当前模型 %s 无 vision 或无可用候选，本轮保持现状", current or "(auto)")
            return None
        provider_id, model_id = resolved
        token = _overlay.activate_vision_override(provider_id, model_id)
        ctx._vision_override_token = token
        logger.info(
            "[视觉路由] 图像轮模型覆盖：%s -> %s/%s（请求级，轮次结束自动恢复）",
            current or "(auto)", provider_id, model_id,
        )
        return token


    def _clear_vision_routing(self, ctx: ChatContext):
        """轮次 LLM 调用结束（含工具续调）后恢复覆盖，防同任务后续调用串模型。"""
        token = getattr(ctx, "_vision_override_token", None)
        if token is not None:
            try:
                from neurova.llm.llm_routing_overlay import clear_vision_override

                clear_vision_override(token)
            except Exception:
                logger.debug("视觉路由覆盖恢复失败（随请求任务消亡，无跨轮影响）", exc_info=True)
            ctx._vision_override_token = None


    def _read_attachment_bytes(self, file_id: str) -> Optional[bytes]:
        """按 file_id 读取附件字节（测试可 monkeypatch）"""
        try:
            from neurova.api.endpoints import files_api

            return files_api.get_attachment_bytes(file_id)
        except Exception:
            return None


    def _inject_attachments_into_input(
        self, user_input: str, attachments: List[Dict],
        mediaFrames: Optional[Dict[str, Tuple[List[bytes], str]]] = None,
        audioTranscripts: Optional[Dict[str, Tuple[Dict[str, Any], str]]] = None,
    ) -> Tuple[str, List[Dict]]:
        """把附件并入用户文本；图像与视频帧单独收集为 vision content parts。

        组装逻辑在 `attachment_turn_injection`（本文件已贴上尺寸天花板，四类附件的分派
        规则与失败文案在那边一处定义）；这里把「抽取失败文案」的单源构造点显式传下去——
        判据按本模块名 monkeypatch 它，转发不改变那个面。
        """
        from neurova.agent import attachment_turn_injection as injection

        return injection.injectAttachmentsIntoInput(
            self, user_input, attachments, mediaFrames, audioTranscripts,
            noticeComposer=self._composeAttachmentNotice,
        )


    def _apply_vision_attachments(self, ctx: ChatContext, vision_parts: List[Dict]):
        """把图像切片应用到 ctx.context 最后一条 user 消息（OpenAI 多模态格式）。

        R-3 修复: 全量扫描找最后一条 user 消息（context 末尾可能是 system/记忆
        等非 user 角色，仅查 [-1] 会漏挂，导致模型收不到图像）。
        当轮指令挂这里（请求级）：图像 base64 与"请结合图片回答"指令同生命周期，
        随请求消亡；持久化历史只留中性标记（见 _inject_attachments_into_input）。
        """
        if not ctx.context:
            return
        target = None
        for msg in reversed(ctx.context):
            if isinstance(msg, dict) and msg.get("role") == "user":
                target = msg
                break
        if target is None:
            return
        text_with_instruction = (
            (target.get("content", "") or "") + "\n[请结合本轮附上的图片回答]"
        ).strip()
        target["content"] = [
            {"type": "text", "text": text_with_instruction},
            *vision_parts,
        ]
