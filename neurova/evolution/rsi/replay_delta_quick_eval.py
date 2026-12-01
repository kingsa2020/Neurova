# -*- coding: utf-8 -*-
"""E2 参数臂重放差分快评——中筛从启发式公式升级为真实路径重放差分。

（docs/04-plans/2026-11-30-continual-self-improvement-memory-gate-plan.md §3 E2）

设计要点：

- ``quickEval(candidate) = replay(候选参数) − replay(现参数)``：同一结局流上
  用候选新参数与现行参数各重放一次 ``replay_alignment_score``，差分即中筛
  读数（零 LLM、O(entries×tools) 内存计算）。
- **诚实回退**：非参数族候选（无 tool_memory 重放参数可代入）或结局流缺席/
  不足（insufficient_data）→ 回退启发式分并 debug 留痕——不拿算不出的读数
  冒充算出的。
- **确定性**：同一候选同一流逐值相等（``replay_alignment_score`` 纯函数）。
- 中筛候选数即 keep_count（个位数），成本钉死在内存计算内。
"""

from typing import Any, Callable, Dict, List, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

#: 可代入重放的工具记忆参数族（replay_alignment_score 的入参面）。
REPLAY_PARAM_FAMILY: Tuple[str, ...] = (
    "tool_memory.success_bonus",
    "tool_memory.failure_penalty",
    "tool_memory.decay_rate",
    "tool_memory.window_size",
)

#: 重放参数名（从 REPLAY_PARAM_FAMILY 机械派生，单源）。
_REPLAY_PARAM_NAMES = tuple(name.split(".", 1)[1] for name in REPLAY_PARAM_FAMILY)


def _paramNamesOf(parameter: str) -> Optional[str]:
    """候选参数是否属于重放参数族；是则返回重放参数名。"""
    if not isinstance(parameter, str) or not parameter:
        return None
    if parameter in REPLAY_PARAM_FAMILY:
        return parameter.split(".", 1)[1]
    return None


def _replayParams(base: Dict[str, Any], parameter: str,
                  value: Any) -> Dict[str, Any]:
    """重放参数组：base（setpoint 回退值）上代入单个候选参数。"""
    from neurova.evolution.rsi.system_performance import get_setpoint

    params: Dict[str, Any] = {}
    for name in _REPLAY_PARAM_NAMES:
        params[name] = base.get(name)
    if parameter in _REPLAY_PARAM_NAMES:
        params[parameter] = value
    # base 缺键按 setpoint 回退（与密封档实跑同纪律：没暴露如实回退目标值）
    for name in _REPLAY_PARAM_NAMES:
        if params.get(name) is None:
            params[name] = get_setpoint("tool_memory", name)
    return params


def _replayScore(streams: Dict[str, List[Tuple[float, bool]]],
                 params: Dict[str, Any]) -> Optional[float]:
    """单参数组重放读数；insufficient_data → None（诚实缺席）。"""
    from neurova.evolution.rsi.task_yardstick import replay_alignment_score

    readout = replay_alignment_score(
        streams,
        success_bonus=float(params.get("success_bonus") or 0.1),
        failure_penalty=float(params.get("failure_penalty") or 0.05),
        decay_rate=float(params.get("decay_rate") or 0.01),
        window_size=int(params.get("window_size") or 100),
    )
    score = readout.get("score")
    if not isinstance(score, (int, float)):
        return None
    return float(score)


def makeReplayDeltaQuickEval(
    streamsFn: Callable[[], Optional[Dict[str, List[Tuple[float, bool]]]]],
) -> Callable[[Any], float]:
    """装配中筛回调：参数族候选走重放差分，其余诚实回退启发式。"""
    def quickEval(candidate: Any) -> float:
        optimization = (getattr(candidate, "metadata", None) or {}).get(
            "optimization") or {}
        parameter = optimization.get("parameter")
        paramName = _paramNamesOf(parameter)
        if paramName is None:
            logger.debug(
                "E2 中筛回退启发式：候选 %s 非重放参数族", getattr(candidate, "id", "?")
            )
            return float(getattr(candidate, "heuristic_score", 0.0) or 0.0)
        try:
            streams = streamsFn()
        except Exception as exc:  # noqa: BLE001 - 流供给故障回退（不冒充读数）
            logger.debug("E2 中筛流供给失败（回退启发式）: %s", exc)
            streams = None
        if not streams:
            logger.debug("E2 中筛回退启发式：结局流缺席")
            return float(getattr(candidate, "heuristic_score", 0.0) or 0.0)
        current = optimization.get("current_value")
        new = optimization.get("new_value")
        try:
            newScore = _replayScore(streams, _replayParams({}, paramName, new))
            if newScore is None:
                logger.debug("E2 中筛回退启发式：候选新参数重放 insufficient_data")
                return float(getattr(candidate, "heuristic_score", 0.0) or 0.0)
            baseScore = _replayScore(streams, _replayParams({}, paramName, current))
            if baseScore is None:
                logger.debug("E2 中筛回退启发式：现行参数重放 insufficient_data")
                return float(getattr(candidate, "heuristic_score", 0.0) or 0.0)
        except (TypeError, ValueError) as exc:
            logger.debug("E2 中筛回退启发式：参数数值化失败: %s", exc)
            return float(getattr(candidate, "heuristic_score", 0.0) or 0.0)
        return newScore - baseScore

    return quickEval