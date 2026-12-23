# -*- coding: utf-8 -*-
"""PostChat 响应增强：TTS 与认知分析。"""

import time
from pathlib import Path

from neurova.cognitive_layers.growth_layer.analyzer import GrowthDimension
from neurova.core.logger import get_logger
from neurova.post_chat_contracts import StepResult, StepStatus

logger = get_logger(__name__)


class PostChatResponseMixin:
    async def _step_generate_tts(
        self,
        reply: str,
        session_id: str,
        enable_tts: bool,
    ) -> tuple:
        """生成 TTS 语音（通过统一语音管线）"""
        step_name = "generate_tts"
        start_time = time.time()
        config = self._agt.config
        # P2-5 修复: Agent.chat(enable_tts=None) 的契约是 "None 表示使用配置"。
        # 原实现 `enable_tts and config.enable_tts` 对 None 恒 falsy，而 API 层从不传
        # enable_tts → 配置了 enable_tts=True 的 Agent 永远不生成 TTS。
        # 现: None → 按配置; 显式 bool → 覆盖配置（显式 True 时若语音管线不存在仍安全跳过）。
        if enable_tts is None:
            use_tts = bool(getattr(config, "enable_tts", False))
        else:
            use_tts = bool(enable_tts)

        # 优先使用统一语音管线
        voice_pipeline = self._get_dependency("voice_pipeline")
        if not use_tts or not voice_pipeline:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="TTS not enabled or voice_pipeline not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return None, None

        try:
            # 获取用户和Agent ID
            user_id = getattr(config, "user_id", "default")
            agent_id = getattr(config, "agent_id", "default")
            voice = getattr(config, "tts_voice", "default")

            # 通过统一语音管线处理 TTS（桥接实例带 agent 的 memory_manager/evolution）
            _orchestrator = getattr(self._agt, "context_orchestrator", None)
            pipeline_result = await voice_pipeline.process_tts(
                text=reply,
                user_id=user_id,
                agent_id=agent_id,
                voice=voice,
                context_pool=getattr(_orchestrator, "context_pool", None),
                voice_memory_bridge=self._get_dependency("voice_memory_bridge"),
            )

            if pipeline_result.error:
                logger.warning("统一语音管线 TTS 失败: %s", pipeline_result.error)
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.FAILED,
                        message=f"Voice pipeline TTS failed: {pipeline_result.error}",
                        duration_ms=(time.time() - start_time) * 1000,
                    )
                )
                return None, None

            # 保存音频到文件
            if pipeline_result.audio_data:
                timestamp = int(time.time())
                audio_filename = f"tts_{session_id or 'default'}_{timestamp}.wav"
                audio_path = Path(config.attachment_dir) / audio_filename
                audio_path.parent.mkdir(parents=True, exist_ok=True)

                with open(audio_path, "wb") as f:
                    f.write(pipeline_result.audio_data)
                logger.info("TTS语音已生成: %s", audio_path)

                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.EXECUTED,
                        message=f"TTS generated via voice pipeline: {audio_path}",
                        duration_ms=(time.time() - start_time) * 1000,
                        data={
                            "audio_path": str(audio_path),
                            "audio_size": len(pipeline_result.audio_data),
                            "tts_engine": pipeline_result.tts_engine,
                            "tts_voice": pipeline_result.tts_voice,
                            "tts_duration_ms": pipeline_result.tts_duration_ms,
                            "context_injected": pipeline_result.context_injected,
                            "memory_recorded": pipeline_result.memory_recorded,
                        },
                    )
                )
                return str(audio_path), pipeline_result.audio_data
            else:
                logger.warning("统一语音管线 TTS 返回空音频数据")
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.FAILED,
                        message="Voice pipeline TTS returned empty audio data",
                        duration_ms=(time.time() - start_time) * 1000,
                    )
                )
                return None, None
        except Exception as e:
            logger.warning("TTS语音生成失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return None, None

    async def _step_cognitive_analysis(self, user_input: str) -> float:
        """P-6: 认知能力分析 — 实际计算分数而非硬编码"""
        step_name = "cognitive_analysis"
        start_time = time.time()

        growth_analyzer = self._get_dependency("growth_analyzer")
        if not growth_analyzer:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="growth_analyzer not available",
                    duration_ms=(time.time() - start_time) * 1000,
                    data={"score": 0.75},
                )
            )
            return 0.75  # P0-D1: 中性偏高默认值（与测试规约一致）

        try:
            w = user_input.replace("？", "").replace("?", "").replace("！", "").replace("!", "").strip()
            if not w:
                return 0.75

            # P-6: 中文分词改进 — 按标点和空格切分,再按字符类型聚合
            import re
            # 按标点/空格切分
            raw_parts = re.split(r'[,，。.!！?？;；\s]+', w)
            concepts = [p.strip() for p in raw_parts if len(p.strip()) > 1]

            if not concepts:
                # 对纯中文无标点的输入,按固定窗口切分
                concepts = [w[i:i+4] for i in range(0, len(w), 4) if len(w[i:i+4]) > 1]

            # 实际计算分数: 基于输入长度和概念数量
            length_score = min(1.0, len(w) / 200.0)  # 长度因子
            concept_score = min(1.0, len(concepts) / 10.0)  # 概念丰富度
            score = 0.3 + 0.4 * length_score + 0.3 * concept_score  # 0.3-1.0 范围

            if concepts:
                # 根因修复: record_learning 真实签名是 (dimension, score, ...)，
                # 此前传 concepts=..., context=... → TypeError 被吞，成长记录从未写入。
                growth_analyzer.record_learning(
                    dimension=GrowthDimension.LEARNING,
                    score=round(score * 100.0, 2),
                    task_type="conversation",
                    description="对话认知分析",
                    metadata={"concepts": concepts[:10]},
                )

            logger.info("🧠 认知能力分析完成: score=%.2f, concepts=%d", score, len(concepts))
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.EXECUTED,
                    message="Cognitive analysis completed",
                    duration_ms=(time.time() - start_time) * 1000,
                    data={"score": round(score, 3), "concepts": concepts[:5]},
                )
            )
            return score
        except Exception as e:
            logger.warning("认知能力分析失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )

        return 0.75  # P0-D1: 异常降级默认值（与测试规约一致）
