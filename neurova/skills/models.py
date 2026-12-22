# -*- coding: utf-8 -*-
"""Skills 体系唯一数据模型（§4.4 单源收口）。

本模块是全仓技能领域模型的**唯一**定义处：
- ``Skill``：manifest 元数据（id/name/version/source/...）与运行时执行面
  （status/execute/get_info）合并为同一个类，原先 ``skills.models.Skill`` /
  ``skill_system.Skill`` / ``memory_layer.models.Skill`` 三份定义并存的结构
  已退役；
- ``SkillStatus`` / ``SkillResult``：运行时状态与执行结果单源；``SkillResult``
  同时提供执行层兼容别名 ``output``（读写映射到 ``data``，不存两份字段）；
- ``SkillSource`` / ``SkillMetadata`` / ``ExperienceRecord`` / ``SkillExecutionLog``
  及经验三态词表：既有活消费面保持不变。

审计 §4.4 列出的零引用死模型块（依赖/参数/统计/meta-skill 生成结果等 43 个顶层类）
已删除；新增字段或模型前先证明确有消费方。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

_UNSET = object()


class SkillSource(str, Enum):
    """技能来源——全仓唯一一份（此前 `hub_client.py` 里还有一份同名枚举）。

    成员并起来是**两段词汇**，各自回答不同的问题，`.value` 就是写进 manifest 的那串字：

    - 装载来源（`installSources()`）：这个技能是从哪一类地方来到本机的；
      注在 `Skill.source` 上。
    - 市场源（`marketSources()`）：远程检索到的技能属于哪个市场；
      注在 `RemoteSkill.source` 上（`hub_client` 用）。

    合并成一份类型＝名字不再区分这两段，所以区分改由数据显式承担
    （两个 classmethod + `RemoteSkill.__post_init__` 的验段）。值一字未动，
    已落盘的数据与 `/api` 响应形状都不受影响。
    """

    # 装载来源
    LOCAL = "local"
    MARKETPLACE = "marketplace"
    BUILTIN = "builtin"
    # 市场源
    GITHUB = "github"
    CLAWHUB = "clawhub"
    LOBEHUB = "lobehub"
    MODELSCOPE = "modelscope"

    @classmethod
    def installSources(cls) -> frozenset:
        """`Skill.source` 那一段词汇（技能从哪一类地方来到本机）。"""
        return frozenset({cls.LOCAL, cls.MARKETPLACE, cls.BUILTIN})

    @classmethod
    def marketSources(cls) -> frozenset:
        """`RemoteSkill.source` 那一段词汇（远程技能属于哪个市场；LOCAL＝本地市场条目）。"""
        return frozenset({cls.GITHUB, cls.CLAWHUB, cls.LOBEHUB, cls.MODELSCOPE, cls.LOCAL})


# ── 经验成败三态：词、记号、摘要提取的**唯一**定义处 ────────────────────────
# 工单 004 要求"三态不许在半路裂开"。此前每个展示面各自写一份真假值判断
# （EKB 行 `INTEGER NULL`、权重表、结晶器、API 的 `_outcome_word`、以及进 prompt
# 的那一段），同一根因有五六份实现，逐个漏改——进 prompt 那一面就是这么漏掉的。
# 此处收口：词与记号只在这里定义，各消费方按需取用，不得再写字面量。
OUTCOME_SUCCESS = "success"
OUTCOME_FAILURE = "failure"
OUTCOME_UNEVIDENCED = "unevidenced"

# 三态契约词的 OpenAPI/Literal 单源（G6 收口）：knowledge_core 等契约面
# 引用本别名，不再手抄三元组。
OutcomeLiteral = Literal[OUTCOME_SUCCESS, OUTCOME_FAILURE, OUTCOME_UNEVIDENCED]
OUTCOME_WORDS: frozenset = frozenset({OUTCOME_SUCCESS, OUTCOME_FAILURE, OUTCOME_UNEVIDENCED})

#: 三态 → 展示记号。未测量刻意**不**复用失败记号：`✗` 对模型说的是
#: "上次这条做砸了"，而事实是"这轮没测到"。
OUTCOME_MARKS: Dict[Optional[bool], str] = {
    True: "✓",
    False: "✗",
    None: "○",
}


#: 契约词 → 三态的反向映射（与 `OUTCOME_MARKS` / `outcomeWord` 同一份词域）。
OUTCOME_STATES: Dict[str, Optional[bool]] = {
    OUTCOME_SUCCESS: True,
    OUTCOME_FAILURE: False,
    OUTCOME_UNEVIDENCED: None,
}


def outcomeWord(success: Optional[bool]) -> str:
    """三态 → 契约词汇（与 `knowledge_facts.EVIDENCE_STATES` 同一词汇表）。"""
    return {True: OUTCOME_SUCCESS, False: OUTCOME_FAILURE}.get(
        outcomeState(success), OUTCOME_UNEVIDENCED
    )


def outcomeStateFromWord(word: Any) -> Optional[bool]:
    """契约词 → 三态；**非契约词抛 `ValueError`，不猜、不兜底**。

    这是写入面的入口：外部（HTTP 请求 / 表单 / 导入脚本）给的是**词**，库里存的是
    **三态**。此前这一步在端点里写成一句补集表达式
    （`None if word == "unevidenced" else (word != "failure")`），于是只认两个半词，
    其余任何词都落 `True`——"没听懂"被静默记成"做成了"，与"未测量被渲染成 `✗`"
    是同一条三态契约上的两个方向。

    单源的理由与正向映射一致：同一件事的定义只允许有一处。反向映射若各自成文，
    前端加一个词、后端不改，两边就此错开（`partial` 就是这么进来的）。
    无法解释的词必须**显式失败**（教义第 2 条：诚实形态暴露，不得折叠）。
    """
    if isinstance(word, str) and word in OUTCOME_STATES:
        return OUTCOME_STATES[word]
    raise ValueError(
        "非法的 outcome 词 %r：契约词只有 %s"
        % (word, " / ".join(OUTCOME_STATES))
    )


def outcomeState(success: Any) -> Optional[bool]:
    """把任意来源的 `success` 归一为三态之一：True / False / None。

    三态契约的**入口**：bool 原样、`None` 原样、EKB 2.0 里的 int 0/1 按真值解释，
    其余无法解释的值落 `None`（"没有可读回执"）——既不猜成成功，也不猜成失败。
    此前每个搬运点各写一份 `bool(...)`，同一列 `INTEGER NULL` 被折多次：
    `chat_pipeline` 折一次（真值搬运）、`ExperienceRecord.from_dict` 折一次
    （往返把三态洗成两态）。归一收在这里，搬运点只负责调用。
    """
    if success is None:
        return None
    if isinstance(success, bool):
        return success
    if isinstance(success, int):
        return bool(success)
    return None


def outcomeMark(success: Optional[bool]) -> str:
    """三态 → 展示记号（True/False/None 各归各位，不折叠）。"""
    return OUTCOME_MARKS.get(success, OUTCOME_MARKS[None])


def experienceSummary(value: Any, keys: tuple = ()) -> str:
    """经验条目里的"摘要"取值口：dict 取第一个非空键、标量原样、其余留空。

    旧实现在两处各写一份 `str(x)[:50]`，dict 形状（EKB 2.0 的 `context`/`result`
    就是 dict）直接切片抛 `TypeError`，被外层 `except` 吞掉后**整段经验从 prompt
    里静默消失**。取值形状收在这里一处，消费方不再各自猜。
    """
    if isinstance(value, dict):
        for key in keys:
            candidate = value.get(key)
            if candidate:
                return str(candidate)
        return ""
    if value is None:
        return ""
    return str(value)


class SkillStatus(str, Enum):
    """Skill 运行时状态（单一事实源）。

    继承 str 使 `status == "active"` 的既有读法与枚举读法同时成立；成员只留
    被消费的 ACTIVE/INACTIVE（LOADING/ERROR/DEPRECATED/BETA/EXPERIMENTAL 零读取点，
    按断点删除）。
    """

    ACTIVE = "active"
    INACTIVE = "inactive"


@dataclass
class SkillMetadata:
    """技能元数据"""

    name: str = ""
    version: str = "1.0.0"
    description: str = ""
    author: str = ""
    tags: List[str] = field(default_factory=list)
    dependencies: List[str] = field(default_factory=list)


@dataclass(init=False)
class SkillResult:
    """技能执行结果（全仓唯一结果类）。

    ``data`` 是运行层/agent 热路径读取的唯一存储字段；``output`` 是执行层旧读法
    的只读兼容别名（setter 同样写回 ``data``，不保留两份字段）。构造时两种写法
    都被接受：``SkillResult(data=x)`` 与 ``SkillResult(output=x)``。
    """

    success: bool = True
    data: Any = None
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    execution_time: float = 0.0

    def __init__(
        self,
        success: bool = True,
        data: Any = None,
        error: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        execution_time: float = 0.0,
        *,
        output: Any = _UNSET,
    ):
        if output is not _UNSET:
            if data is not None:
                raise TypeError("SkillResult 不能同时指定 data 与 output")
            data = output
        self.success = success
        self.data = data
        self.error = error
        self.metadata = dict(metadata) if metadata is not None else {}
        self.execution_time = execution_time

    @property
    def output(self) -> Any:
        return self.data

    @output.setter
    def output(self, value: Any) -> None:
        self.data = value


@dataclass
class Skill:
    """技能模型（manifest 元数据 + 运行时执行面单源）。

    字段顺序按运行时构造契约把 ``name`` / ``description`` 放前两位，使既有的
    ``Skill("demo", "desc")`` 子类构造保持可用；manifest 的 ``id``/``source``/
    ``config`` 等一律按关键字传入。``skill_id`` 是 ``id`` 的单存储属性别名
    （身份解析 ``skill_id → id → name`` 与注册边界 canonicalize 都写这一处）。
    """

    name: str = ""
    description: str = ""
    id: str = ""
    version: str = "1.0.0"
    author: str = ""
    source: SkillSource = SkillSource.LOCAL
    enabled: bool = True
    metadata: Optional[SkillMetadata] = None
    config: Dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""
    # P0-4 声明式权限：None=未声明（存量语义，治理预检兜底）；
    # dict/SkillPermissions=声明生效（运行时 fail-closed 裁决）。
    # 载体与 config.permissions 等价，register_skill 会归一并入 config。
    permissions: Optional[Dict[str, Any]] = None
    # 运行态与展示面字段（原 skill_system.Skill 与记忆层同名列能力并入）。
    status: SkillStatus = SkillStatus.ACTIVE
    tags: List[str] = field(default_factory=list)
    parameters: Any = field(default_factory=dict)
    required_params: List[str] = field(default_factory=list)
    category: str = "general"
    usage_count: int = 0
    success_rate: float = 0.0

    @property
    def skill_id(self) -> str:
        """账本身份的兼容别名：唯一存储仍是 ``id``（R6 不造第二字段）。"""
        return self.id

    @skill_id.setter
    def skill_id(self, value: str) -> None:
        self.id = str(value or "")

    async def execute(
        self, params: Dict[str, Any], context: Optional[Dict[str, Any]] = None
    ) -> SkillResult:
        """执行技能；基类未实现，子类覆写。"""
        raise NotImplementedError("子类必须实现 execute 方法")

    def get_info(self) -> "Skill":
        """返回技能信息快照（可变字段浅/深拷贝隔离，避免调用方改写注册表对象）。"""
        snapshot = copy.copy(self)
        snapshot.tags = list(self.tags or [])
        snapshot.required_params = list(self.required_params or [])
        snapshot.parameters = copy.deepcopy(self.parameters) if self.parameters is not None else {}
        snapshot.config = dict(self.config) if isinstance(self.config, dict) else self.config
        return snapshot

    def _get_parameters(self) -> Dict[str, Any]:
        """参数 schema 单源：优先 manifest config.parameters_schema，缺省空表。"""
        schema = (self.config or {}).get("parameters_schema") if isinstance(self.config, dict) else None
        return schema if isinstance(schema, dict) else {}


@dataclass
class SkillExecutionLog:
    """技能执行日志"""

    skill_id: str = ""
    start_time: str = ""
    end_time: str = ""
    success: bool = False
    output: str = ""
    error: str = ""


@dataclass
class ExperienceRecord:
    """经验记录

    2.0 契约（来源：tests/test_experience_knowledge_base.py + 设计文档
    - skill_name: 关联的技能名
    - context: 调用上下文 (通常含 user_input/topic)
    - result: 技能输出结果 (失败时可为 None)
    - success: 是否成功
    - timestamp: ISO 字符串
    - feedback: 用户/系统反馈
    """

    skill_name: str = ""
    context: Dict[str, Any] = field(default_factory=dict)
    result: Optional[Dict[str, Any]] = None
    # 三态：True 成功 / False 失败 / None 未测量（本轮没有客观回执）。
    # 工单 004 之前是 `bool`，`bool(None)` 的折叠让"没测到"永久等于"失败"。
    success: Optional[bool] = None
    timestamp: str = ""
    feedback: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "skill_name": self.skill_name,
            "context": dict(self.context) if self.context else {},
            "result": dict(self.result) if self.result else None,
            "success": self.success,
            "timestamp": self.timestamp,
            "feedback": self.feedback,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ExperienceRecord":
        # 工单 016：三态原样还原。`bool(data.get("success", False))` 把
        # 「键缺席」与「值为 None」两种"未测量"都折成 False（失败），
        # 与票面 004 在同一条链路上打对台——往返一次就把三态洗成两态。
        # 归一取本模块的 `outcomeState`（三态入口就在文件上方，不再跨模块借）。
        return cls(
            skill_name=data.get("skill_name", ""),
            context=dict(data.get("context", {})) if data.get("context") else {},
            result=dict(data.get("result")) if data.get("result") else None,
            success=outcomeState(data.get("success")),
            timestamp=data.get("timestamp", ""),
            feedback=data.get("feedback", ""),
        )


# Alias for backward compatibility
SkillInfo = Skill
SkillEvolutionRecord = SkillExecutionLog
SkillManifest = Skill
PluginEntryPoints = Dict[str, Any]
SkillRecord = Skill
