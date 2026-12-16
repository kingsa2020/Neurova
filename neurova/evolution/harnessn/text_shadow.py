# -*- coding: utf-8 -*-
"""文本影子执行面（T1）——主进程侧的隔离/超时/预算封装。

文本臂此前只有提案产出的冻结证据：候选正文改了不重启就不可观测，联合
世代只能绑定 ``run_id`` 与例级读数。本模块把「文本候选在 golden 用例上
配对重测」落成一个**独立子进程 + 临时数据根**的执行面：

- 子进程入口 ``text_shadow_worker`` 走既有 ``SkillEvolutionRunner`` 的
  执行/判分路径（不新造第二套评测口径）；
- 生产数据根只读（读 golden 用例与 provider 配置），子进程的用量/落盘
  全部进临时根，跑完即删；
- 预算门（P5-1 同一件）在起子进程前 check，超限即拒绝并记 ``text_shadow``
  拒绝计数；跑完把实测 tokens/墙钟记进同一本账；
- 超时/崩溃/非法结论一律 fail-closed（``status=failed``），绝不包装成
  passed 或静默回落。

诚实边界：

- **golden-only**：只从 ``evolution/datasets/<skill>`` 读 golden；没有
  golden 用例时返回 ``unevaluable/no_golden_dataset``，不调用子进程。
  此时调用方（``_textEvidenceResult``）仍保留原冻结证据路径，不因
  "这个技能没有 golden" 把已有证据判死。
- **执行器类别**：子进程没有在线 agent 位，执行器与既有离线装配同路回
  落模拟面；``executorKind`` 如实随结论出街，调用方据此写证据，不冒充
  真臂读数。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger
from neurova.evolution.harnessn.text_shadow_worker import (
    REASON_NO_GOLDEN_DATASET,
    STATUS_MEASURED,
    WORKER_SENTINEL,
)

logger = get_logger(__name__)

__all__ = [
    "DEFAULT_MAX_CASES",
    "DEFAULT_TIMEOUT_SECONDS",
    "TEXT_SHADOW_ENV",
    "goldenCasesForSkill",
    "run_text_shadow",
    "textShadowEnabled",
]

#: 文本影子隔离数据根前缀（用毕回收只认这个前缀，与 neurovaShadow- 同纪律）。
TEXT_SHADOW_ROOT_PREFIX = "neurovaTextShadow-"
#: 默认用例条数与子进程墙钟上限（env 可覆盖；成本随用例数线性增长）。
DEFAULT_MAX_CASES = 4
MAX_CASES = 32
DEFAULT_TIMEOUT_SECONDS = 300
#: 关闭开关（缺省开启；只有显式 0/false/off/no 才关）。
TEXT_SHADOW_ENV = "NEUROVA_TEXT_SHADOW"

STATUS_FAILED = "failed"


def textShadowEnabled() -> bool:
    """文本影子总开关（缺省开；显式 0/false/off/no 关）。"""
    raw = os.environ.get(TEXT_SHADOW_ENV)
    if raw is None or not str(raw).strip():
        return True
    return str(raw).strip().lower() not in ("0", "false", "off", "no")


def _envInt(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def _maxCases() -> int:
    return _envInt(
        "NEUROVA_TEXT_SHADOW_MAX_CASES",
        DEFAULT_MAX_CASES,
        minimum=1,
        maximum=MAX_CASES,
    )


def _timeoutSeconds() -> int:
    return _envInt(
        "NEUROVA_TEXT_SHADOW_TIMEOUT",
        DEFAULT_TIMEOUT_SECONDS,
        minimum=5,
        maximum=3600,
    )


def _repoRoot() -> Path:
    """子进程导入 neurova 的根（本文件位于 neurova/evolution/harnessn/）。"""
    return Path(__file__).resolve().parents[3]


def goldenCasesForSkill(
    skillId: str, *, limit: Optional[int] = None
) -> List[Dict[str, str]]:
    """该技能的 golden 判据集（复用 ``evaluation_split`` 单一取集口径）。

    golden-only：只读 ``evolution/datasets/<skill>`` 落盘集；没有即空表
    （调用方据此判 unevaluable 并保留原证据路径）。
    """
    if not skillId:
        return []
    from neurova.evolution.eval.dataset import (
        EvalDataset,
        dataset_dir_for,
        evaluation_split,
    )

    try:
        dataset = EvalDataset.load(dataset_dir_for(skillId))
    except OSError as exc:  # noqa: BLE001 - 读不出来按无 golden（调用方会记 unevaluable）
        logger.warning("文本影子 golden 读取失败（skill=%s）: %s", skillId, exc)
        return []
    examples = evaluation_split(dataset) if dataset.all_examples else []
    cap = max(1, int(limit if limit is not None else _maxCases()))
    return [
        {
            "task_input": example.task_input,
            "expected_behavior": example.expected_behavior,
            "source": example.source,
        }
        for example in examples[:cap]
    ]


def _prepareIsolatedRoot() -> Path:
    """临时数据根 + 只拷 provider 配置（子进程要能读 LLM 凭据）。"""
    dataRoot = Path(tempfile.mkdtemp(prefix=TEXT_SHADOW_ROOT_PREFIX))
    try:
        from neurova.core.data_root import get_data_root

        source = get_data_root() / "llm"
    except Exception as exc:  # noqa: BLE001 - 生产根不可读时子进程无凭据，按空根继续
        logger.warning("文本影子隔离根准备失败（不拷 provider 配置）: %s", exc)
        return dataRoot
    if not source.is_dir():
        return dataRoot
    target = dataRoot / "llm"
    target.mkdir(parents=True, exist_ok=True)
    # 只拷 providers*.json（admin 全局 + scope 各一份）；凭据在文件里是密文，
    # 子进程与生产进程用同一套默认派生密钥解密。目录/临时件一律不碰。
    for configFile in sorted(source.glob("providers*.json")):
        if configFile.is_file():
            try:
                shutil.copy2(configFile, target / configFile.name)
            except OSError as exc:  # noqa: BLE001 - 单份配置拷不动不阻断，点名
                logger.warning(
                    "文本影子 provider 配置拷贝失败（%s）: %s", configFile.name, exc
                )
    return dataRoot


def _childEnv(dataRoot: Path) -> Dict[str, str]:
    childEnv = dict(os.environ)
    childEnv["NEUROVA_DATA_DIR"] = str(dataRoot)
    childEnv["PYTHONIOENCODING"] = "utf-8"
    workspace = str(_repoRoot())
    previousPythonPath = childEnv.get("PYTHONPATH")
    childEnv["PYTHONPATH"] = (
        workspace + (os.pathsep + previousPythonPath if previousPythonPath else "")
    )
    # 子进程是生产形态的影子执行，不是 pytest 会话：剥离跑测标记（同 shadow_verify）。
    for pytestMarker in ("PYTEST_CURRENT_TEST", "PYTEST_VERSION"):
        childEnv.pop(pytestMarker, None)
    return childEnv


def _parseWorkerStdout(stdout: str) -> Optional[Dict[str, Any]]:
    for line in (stdout or "").splitlines():
        if line.startswith(WORKER_SENTINEL):
            try:
                payload = json.loads(line[len(WORKER_SENTINEL):])
            except json.JSONDecodeError as exc:
                logger.debug("text_shadow 子进程输出 JSON 解析失败，按无结论处理: %s", exc)
                return None
            return payload if isinstance(payload, dict) else None
    return None


def run_text_shadow(
    *,
    skillId: str,
    candidateText: str,
    baselineText: str,
    cases: List[Dict[str, Any]],
    agentId: str = "",
    mode: str = "live",
    judgeModel: str = "",
    timeoutSeconds: Optional[int] = None,
    stub: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """在隔离子进程里对候选/基线做配对 golden 评测（fail-closed）。

    返回形态：``status`` ∈ ``measured`` / ``unevaluable`` / ``failed``；
    ``reason`` 非空即点名成因。``measured`` 时携带基线与候选得分、逐例
    读数、执行器类别与本次真实消耗（tokens/墙钟）。
    """
    started = time.monotonic()
    if not str(skillId or "").strip():
        return {"status": STATUS_FAILED, "reason": "缺 skillId"}
    if not str(candidateText or "").strip():
        return {"status": STATUS_FAILED, "reason": "候选正文为空"}
    normalizedMode = str(mode or "live").strip().lower()
    if normalizedMode not in ("live", "stub"):
        return {"status": STATUS_FAILED, "reason": f"mode 非法: {mode!r}"}
    normalizedCases = [dict(item) for item in (cases or []) if isinstance(item, dict)]
    if not normalizedCases:
        return {
            "status": "unevaluable",
            "reason": REASON_NO_GOLDEN_DATASET,
            "cases": 0,
        }

    # P5-1 同一件预算门：超限即拒绝并记 kind=text_shadow 的拒绝计数。
    try:
        from neurova.evolution.harnessn.budget import get_shared_budget_gate

        gate = get_shared_budget_gate()
        allowed, budgetReason = gate.check(openCanaries=0)
        if not allowed:
            gate.recordBlock(budgetReason, kind="text_shadow")
            return {
                "status": STATUS_FAILED,
                "reason": f"预算门拒绝文本影子: {budgetReason}",
            }
        budgetGate = gate
    except Exception as exc:  # noqa: BLE001 - 预算门不可用不阻断，但点名
        logger.warning("文本影子预算门读取失败（按不限继续）: %s", exc)
        budgetGate = None

    timeout = max(1, int(timeoutSeconds or _timeoutSeconds()))
    payload = {
        "skillId": str(skillId),
        "agentId": str(agentId or ""),
        "candidateText": str(candidateText),
        "baselineText": str(baselineText or ""),
        "judgeModel": str(judgeModel or ""),
        "mode": normalizedMode,
        "cases": normalizedCases,
        "stub": dict(stub or {}),
    }
    dataRoot = _prepareIsolatedRoot()
    workerScript = Path(__file__).resolve().parent / "text_shadow_worker.py"
    try:
        try:
            proc = subprocess.run(
                [sys.executable, str(workerScript)],
                input=json.dumps(payload, ensure_ascii=False),
                cwd=str(_repoRoot()),
                env=_childEnv(dataRoot),
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            result = {
                "status": STATUS_FAILED,
                "reason": f"文本影子子进程 {timeout}s 内未完成（已终止）",
            }
        else:
            result = _parseWorkerStdout(proc.stdout or "")
            if result is None:
                result = {
                    "status": STATUS_FAILED,
                    "reason": (
                        f"文本影子子进程未返回结论（exit={proc.returncode}）"
                        f" stderr 尾部: {(proc.stderr or '')[-600:]}"
                    ),
                }
            elif proc.returncode != 0 and result.get("status") == STATUS_MEASURED:
                # 结论说 measured 但进程非零退出：两者矛盾时不采信分数。
                result = {
                    "status": STATUS_FAILED,
                    "reason": (
                        f"文本影子子进程退出码 {proc.returncode} 与结论矛盾"
                        f" stderr 尾部: {(proc.stderr or '')[-600:]}"
                    ),
                }
    finally:
        # 隔离根只含本次评测产物与 provider 配置副本；无论成败都删。
        # 回收失败要点名（目录里有密文凭据副本），不静默留在临时区。
        try:
            shutil.rmtree(str(dataRoot))
        except OSError as exc:
            logger.warning(
                "文本影子隔离根回收失败（含 provider 配置副本，需手工清理）: %s",
                exc,
            )

    result["durationMs"] = int((time.monotonic() - started) * 1000)
    if budgetGate is not None:
        try:
            # 预算门的 tokens/墙钟是跨代口径：tokens 只记子进程实测消耗
            # （模拟执行器不冒领），墙钟取本次总耗时（含子进程启动/回收）。
            budgetGate.recordGeneration(
                tokens=int(result.get("tokensUsed") or 0),
                wallMs=int(result.get("durationMs") or 0),
            )
        except Exception as exc:  # noqa: BLE001 - 记账失败不影响结论
            logger.warning("文本影子预算记账失败: %s", exc)
    return result
