"""
PostChatPipeline — 对话后处理管线

从 agent_core.py 提取 (P1 拆分)，负责对话完成后的所有处理步骤：
- 步骤 6:  保存到 Session 文件
- 步骤 6.5: 保存对话记忆到数据库
- 步骤 7:   TTS 语音生成
- 步骤 8:   认知能力分析
- 步骤 8.5: 反思日志生成（P2 Phase 9）
- 步骤 9:   进化能力 - 经验记录
- 步骤 9.5: P0 工具生命周期评估
- 步骤 9.6: P0 PatternMiner 序列挖掘
- 步骤 9.7: P0 ToolGeneticEngine 基因进化
- 步骤 9.8: P0 ToolMarketplace 工具发布
- 步骤 9.9: P2 记忆冲突检测（Phase 10）
- 步骤 9.95: P2 记忆版本快照（Phase 10）
- 步骤 10:  P2 主动提问决策（Phase 10）

分层执行（P0 尾延迟优化）：
- **响应路径**（必须 await）：save_session / save_memory / TTS / 认知分析 /
  主动提问——它们的结果随本轮响应返回，或后续步骤依赖它们。
- **响应无关**（后台并发）：反思、经验记录、经验漏斗回写、P0 后处理、
  冲突检测、版本快照、规则提取、动机观察、RSI 迭代——纯旁路写入，结果不进
  响应。经 _spawn_background() 起 asyncio task，任务登记在
  _background_tasks，可 drain_background() 等待。
- **并发**：互不依赖的响应路径步骤（save_session × 记忆温度衰减）走
  asyncio.gather，而非顺序 await。

设计原则：
- 依赖注入：通过 agent_ref 访问 Agent 实例
- 异步友好：核心方法为 async
- 可独立测试
- 可观测：每个步骤都出 neurova_pipeline_steps_total（计数，带 status）与
  neurova_pipeline_step_seconds（耗时直方图），整轮出
  neurova_pipeline_run_seconds——_safe_step/_safe_step_sync 是唯一埋点收口处
"""

from neurova.core.logger import get_logger
from neurova.skills.library_service import agentLibrary
from neurova.cognitive_layers.growth_layer.analyzer import GrowthDimension
from neurova.cognitive_layers.dreaming_feedback import (
    proactiveSuppressed,
    turnFeedbackStep,
)
import asyncio
import collections
import contextvars
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

# `ReflectionType` 直连真身。原先那段 `except ImportError` 桩把五个成员抄成第二份枚举
# （`str, Enum` 那份与 `growth_log` 真身各漂各的），而真身所在的 `growth_log` 模块级闭包只碰
# stdlib 与本仓 ⇒ 这条兜底按批 43 已裁口径永不可达。台账 §6-228。
from neurova.cognitive_layers.meta_cognition_layer.growth_log import ReflectionType


logger = get_logger(__name__)


# ── 动机调制出队节奏 + 旁路判定助手：本体已抽至 cognitive_layers/turn_pacing ──
# 此处再出口同名（orchestrator 与测试的导入面不变）；实现/常量表单一事实源在那边。
from neurova.cognitive_layers.turn_pacing import (
    MOTIVATION_QUESTION_INTERVAL_TABLE,
    MOTIVATION_QUESTION_INTENSITY_HIGH,
    MOTIVATION_QUESTION_INTENSITY_LOW,
    MOTIVATION_QUESTION_MIN_INTERVAL_HIGH_S,
    MOTIVATION_QUESTION_MIN_INTERVAL_LOW_S,
    MOTIVATION_QUESTION_MIN_INTERVAL_MID_S,
    resolveMotivationQuestionInterval,
    isMetaRetrievalTool as _isMetaRetrievalTool,
    noteRewardGuardSkip as _noteRewardGuardSkip,
    rsiBackoffEveryTurns as _rsi_backoff_every_turns,
)


def resolveSessionOwner(metadata: Optional[Dict[str, Any]]) -> str:
    """会话属主的**唯一**取法（§6-163 裁定甲）——写盘那一侧只从这里拿。

    · 渠道路径：`channel_router` 在 metadata 里显式带 `session_owner_id`。说话的人是群成员，
      而这条会话要出现在 agent 属主的控制台里（Issue #290 Wave H-W0），两个不同的人不能
      由同一条通道同时表达。
    · 其余入口（控制台 / `/v1/chat` / 流式 / 移动端 / 工具与 MCP）：说话人即属主，
      读那条唯一通道。
    · 都没有 ⇒ 判给管理员（用户拍板 2026-11-18）。旧口径「空串＝共享会话」让无身份
      写入产出对全员可见的无主会话（存量 682 个），此后一律归到主管理员名下。
      用户库不可用时诚实回落空串（= 旧共享语义），不让查库故障改写可见性。

    这条函数之外，谁都不许再从环境里猜属主（`MemCore.save_to_session` 已改成只收参数）。
    测试要复用它，而不是自己拼一遍同样的式子——否则被测的那一行就换成了测试的复制品。
    """
    if metadata is not None and "session_owner_id" in metadata:
        # 显式键最强：非空即属主；空＝如实声明「没有属主」——不回落到说话人
        # （否则后台任务会把触发者写成会话属主），按新口径判给管理员。
        owner = str(metadata.get("session_owner_id") or "")
        return owner if owner else _adminOwnerId()

    from neurova.core.identity_context import get_request_user_id

    uid = str(get_request_user_id() or "")
    if uid:
        return uid
    return _adminOwnerId()


# 无身份会话属主（管理员）查询缓存：会话写入是高频路径，不逐条查库。
_adminOwnerCache: Dict[str, Any] = {"id": "", "at": 0.0}
_ADMIN_OWNER_TTL_SECONDS = 300.0


def _adminOwnerId() -> str:
    """主管理员用户 id（role=admin 中 id 最小者），供无身份会话判属主。

    结果带 TTL 缓存；用户库不可用或暂无管理员时返回空串（调用方按旧
    「共享」语义处理），不让一次查库故障阻断会话落盘。
    """
    import time

    now = time.monotonic()
    cached_id = str(_adminOwnerCache.get("id") or "")
    if cached_id and now - float(_adminOwnerCache.get("at") or 0.0) < _ADMIN_OWNER_TTL_SECONDS:
        return cached_id
    admin_id = ""
    try:
        from neurova.auth.user_model import UserModel

        admins = UserModel().list_users(role="admin", limit=100)
        ids = [int(u.id) for u in admins if getattr(u, "id", None) is not None]
        if ids:
            admin_id = str(min(ids))
    except Exception as e:
        logger.warning("管理员属主查询失败，本会话按空属主处理：%s", e)
    _adminOwnerCache["id"] = admin_id
    _adminOwnerCache["at"] = now
    return admin_id


from neurova.post_chat_contracts import StepResult, StepStatus
from neurova.post_chat_core import (
    PostChatCoreMixin,
    _elapsed_ms,
    _pipeline_metrics,
    _record_run_metric,
    _record_step_metric,
)
from neurova.post_chat_response import PostChatResponseMixin
from neurova.post_chat_session import PostChatSessionMixin
from neurova.post_chat_memory import PostChatMemoryMixin
from neurova.post_chat_reflection import PostChatReflectionMixin
from neurova.post_chat_experience import PostChatExperienceMixin
from neurova.post_chat_evolution import PostChatEvolutionMixin, run_skill_evolution_pass
from neurova.post_chat_rsi import PostChatRsiMixin


class PostChatPipeline(PostChatCoreMixin, PostChatResponseMixin, PostChatSessionMixin, PostChatMemoryMixin, PostChatReflectionMixin, PostChatExperienceMixin, PostChatEvolutionMixin, PostChatRsiMixin):
    """对话后处理管线

    通过 agent_ref 访问 Agent 实例的所有属性。
    支持依赖注入和步骤状态跟踪。
    """

    # Bug #6 fix: 使用 contextvar 隔离并发 process() 调用的 _step_results
    # 每个 async task 拥有独立的 context，避免并发请求互相覆盖步骤结果
    _step_results_ctx: contextvars.ContextVar = contextvars.ContextVar(
        "post_chat_step_results"
    )

    def __init__(self, agent_ref):
        self._agent = agent_ref
        # Bug #6 fix: _step_results_store 作为 fallback，供非 process() 场景下直接访问
        # （如 _safe_step 单元测试）。process() 调用时通过 contextvar 隔离。
        self._step_results_store: List[StepResult] = []
        self._dependencies: Dict[str, Any] = {}
        # E3 动机调制：上次主动提问出队时刻（单调闸门基准；0=从未提问）。
        # pipeline 为 Agent 单例长驻，跨轮记账；并发轮次下的毫秒级竞态
        # 最坏只是同刻双问，语义可接受（队列侧仍有逐问冷却兜底）。
        self._lastProactiveAskAt: float = 0.0

        # 显式声明所有依赖组件
        self._conversation_buffer = None
        self._memory_manager = None
        self._tts_manager = None
        self._growth_analyzer = None
        self._growth_log_manager = None
        self._evolution = None
        self._tool_lifecycle = None
        self._pattern_miner = None
        self._genetic_engine = None
        self._tool_marketplace = None
        self._conflict_detector = None
        self._version_control = None
        self._rsi_orchestrator = None
        self._voice_memory_bridge = None
        self._skill_packer = None
        self._neurflow_executor = None
        self._voice_pipeline = None

        # 后台步骤任务表（响应无关步骤）。见 _bg_tasks / _bg_errors：
        # 惰性创建，兼容 PostChatPipeline.__new__ 构造（测试用）。
        self._background_tasks: Optional[set] = None
        self._background_errors = None

    @property
    def _agt(self):
        return self._agent

    def _resolveSessionOwner(self, metadata):
        return resolveSessionOwner(metadata)

    async def _run_skill_evolution_pass(
        self, *, improver, growth_log_manager, skill_registry, skill_service,
        skill_text_loader, reflection_type, agent_id: str = "",
    ):
        return await run_skill_evolution_pass(
            improver=improver, growth_log_manager=growth_log_manager,
            skill_registry=skill_registry, skill_service=skill_service,
            skill_text_loader=skill_text_loader, reflection_type=reflection_type,
            agent_id=agent_id,
        )

    # ── 后台步骤状态（惰性创建，兼容 __new__ 构造）──
    # 强引用 + done 回调摘除：既避免"asyncio 任务被 GC 回收"，也避免无界
    # 增长（完成即摘，无需上限）。实例级而非每轮重置——同一 pipeline 并发
    # 服务多轮时（Agent 单例语义），重置会把仍在跑的任务从表里摘掉，
    # drain_background 就漏等它们。
    @property
    def _bg_tasks(self) -> set:
        if self._background_tasks is None:
            self._background_tasks = set()
        return self._background_tasks

    # 后台任务的非取消异常（观测用；不向调用方抛——后台本就旁路）；
    # 有界（只留最近若干条），避免长期运行无界增长
    @property
    def _bg_errors(self) -> "collections.deque":
        if self._background_errors is None:
            self._background_errors = collections.deque(maxlen=100)
        return self._background_errors

    @property
    def _step_results(self) -> List[StepResult]:
        """Bug #6 fix: 从 contextvar 读取当前调用的步骤结果列表

        - process() 调用时：通过 contextvar 隔离，每个并发调用拥有独立列表
        - 非 process() 场景（如 _safe_step 单元测试）：回退到 _step_results_store
        """
        try:
            return self._step_results_ctx.get()
        except LookupError:
            return self._step_results_store

    @_step_results.setter
    def _step_results(self, value: List[StepResult]) -> None:
        """Bug #6 fix: 设置 contextvar，隔离并发调用的步骤结果"""
        self._step_results_ctx.set(value)

    def configure(
        self,
        conversation_buffer: Any = None,
        memory_manager: Any = None,
        tts_manager: Any = None,
        growth_analyzer: Any = None,
        growth_log_manager: Any = None,
        evolution: Any = None,
        tool_lifecycle: Any = None,
        pattern_miner: Any = None,
        genetic_engine: Any = None,
        tool_marketplace: Any = None,
            conflict_detector: Any = None,
            version_control: Any = None,
            rsi_orchestrator: Any = None,
        voice_memory_bridge: Any = None,
        skill_packer: Any = None,
        voice_pipeline: Any = None,
        neurflow_executor: Any = None,
    ) -> None:
        """注入依赖组件（延迟绑定）

        Args:
            conversation_buffer: 对话缓冲区实例
            memory_manager: 记忆管理器实例
            tts_manager: TTS管理器实例
            growth_analyzer: 成长分析器实例
            growth_log_manager: 成长日志管理器实例
            evolution: 进化引擎实例
            tool_lifecycle: 工具生命周期实例
            pattern_miner: 模式挖掘器实例
            genetic_engine: 遗传引擎实例
            tool_marketplace: 工具市场实例
            conflict_detector: 冲突检测器实例
            version_control: 版本控制实例
            rsi_orchestrator: RSI编排器实例
            voice_memory_bridge: 语音记忆桥接器实例
            skill_packer: 技能打包器实例
        """
        if conversation_buffer is not None:
            self._conversation_buffer = conversation_buffer
        if memory_manager is not None:
            self._memory_manager = memory_manager
        if tts_manager is not None:
            self._tts_manager = tts_manager
        if growth_analyzer is not None:
            self._growth_analyzer = growth_analyzer
        if growth_log_manager is not None:
            self._growth_log_manager = growth_log_manager
        if evolution is not None:
            self._evolution = evolution
        if tool_lifecycle is not None:
            self._tool_lifecycle = tool_lifecycle
        if pattern_miner is not None:
            self._pattern_miner = pattern_miner
        if genetic_engine is not None:
            self._genetic_engine = genetic_engine
        if tool_marketplace is not None:
            self._tool_marketplace = tool_marketplace
        if conflict_detector is not None:
            self._conflict_detector = conflict_detector
        if version_control is not None:
            self._version_control = version_control
        if rsi_orchestrator is not None:
            self._rsi_orchestrator = rsi_orchestrator
        if voice_memory_bridge is not None:
            self._voice_memory_bridge = voice_memory_bridge
        if skill_packer is not None:
            self._skill_packer = skill_packer
        if voice_pipeline is not None:
            self._voice_pipeline = voice_pipeline
        if neurflow_executor is not None:
            self._neurflow_executor = neurflow_executor

        logger.info(
            "PostChatPipeline dependencies configured: "
            "conversation_buffer=%s, memory_manager=%s, tts_manager=%s, "
            "growth_analyzer=%s, growth_log_manager=%s, evolution=%s, "
            "tool_lifecycle=%s, pattern_miner=%s, "
            "genetic_engine=%s, tool_marketplace=%s, conflict_detector=%s, "
            "version_control=%s, rsi_orchestrator=%s, "
            "voice_pipeline=%s, neurflow_executor=%s",
            self._conversation_buffer is not None,
            self._memory_manager is not None,
            self._tts_manager is not None,
            self._growth_analyzer is not None,
            self._growth_log_manager is not None,
            self._evolution is not None,
            self._tool_lifecycle is not None,
            self._pattern_miner is not None,
            self._genetic_engine is not None,
            self._tool_marketplace is not None,
            self._conflict_detector is not None,
            self._version_control is not None,
            self._rsi_orchestrator is not None,
            self._voice_pipeline is not None,
            self._neurflow_executor is not None,
        )

    def _get_dependency(self, name: str) -> Any:
        """获取依赖组件，优先使用配置的依赖，降级到agent_ref"""
        # 检查配置的依赖
        if hasattr(self, f"_{name}"):
            dep = getattr(self, f"_{name}")
            if dep is not None:
                return dep

        # 降级到agent_ref
        return getattr(self._agent, name, None)

    # P0-C2 修复：编程错误不应被 _safe_step 吞没。
    # 原代码用 `except Exception` 捕获所有异常（含 TypeError/AttributeError/
    # NameError/ImportError/SyntaxError），导致真实 bug 被降级为 default 值，
    # pipeline 继续运行，bug 永不暴露。违反 bug-hunt 规则 #3 "Never bypass"。
    # 现将这些"编程错误"类型显式 re-raise，让调用方看到真实 bug；运营错误
    # （OSError/ValueError/RuntimeError/ConnectionError/TimeoutError 等）维持降级。
    # A-14 修复：ImportError 移出本集合——可选依赖缺失（ModuleNotFoundError ⊂
    # ImportError）会炸穿整轮 chat()，而导入错误极少是可恢复的编程错误信号，
    # 且这些步骤本就要求失败不影响整轮。ImportError 走专用分支：warning +
    # 步骤失败 + 跳过（见 _safe_step/_safe_step_sync）。
    _PROGRAMMING_ERRORS = (
        TypeError,
        AttributeError,
        NameError,
        SyntaxError,
        IndentationError,
    )


    # ── 后台任务（响应无关步骤）──
    # 默认开启：与响应无关的旁路写入（反思/经验/冲突/快照/规则/动机/RSI）
    # 不再占响应路径。NEUROVA_POSTCHAT_BACKGROUND=0 回退旧行为（全串行 await），
    # 用于排查/兼容；每次调用读环境变量，便于灰度与测试。
    _BACKGROUND_ENV = "NEUROVA_POSTCHAT_BACKGROUND"

    @staticmethod
    def background_enabled() -> bool:
        """后台化开关（默认开；显式 0/false/no/off 关）。"""
        raw = os.environ.get(PostChatPipeline._BACKGROUND_ENV, "1")
        return raw.strip().lower() not in ("0", "false", "no", "off")


    # ============================================================
    # 反思相关常量和方法
    # ============================================================

    REFLECTION_CONFUSION_KEYWORDS = [
        "不明白",
        "不对",
        "错了",
        "不是这样",
        "搞错了",
        "再想想",
        "重新",
    ]
    REFLECTION_UNCERTAINTY_KEYWORDS = [
        "不确定",
        "可能",
        "也许",
        "大概",
        "或许",
        "估计",
        "不敢肯定",
    ]
    REFLECTION_TURN_INTERVAL = 10
