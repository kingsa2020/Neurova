# -*- coding: utf-8 -*-
"""覆盖率棘轮（QwenPaw 对照批 C6；分模块棘轮扩展）。

语义：**只升不降**。合并后的实际覆盖率
- 低于棘轮记录值 → 门禁失败（退出 1）；
- 达到/超过记录值 → 通过，并把记录值上调为实际值（棘轮只咬合不倒转）。

绝对下限（--floor，默认 60）独立生效：即使棘轮文件被误删/清零，低于
下限依旧失败。记录文件 `scripts/ci/coverage_ratchet.json` 随棘轮上调
提交入库——演进史就是它的提交历史。

分模块棘轮（`modules`）：记录各模块目录（`neurova/<顶层模块>`）的覆盖率基线，
同样只升不降——任一已记录模块实际低于基线即失败；新出现的模块按实际值登记。
总 `fail_under` 保留为地板，模块基线不得替代总阈值。
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Dict

# 脚本自举：仓库根进 sys.path（本脚本不在包内，cwd=仓库根直跑时
# scripts/ci 才是 sys.path[0]，neurova 包需显式可达）
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

logger = logging.getLogger("coverage_ratchet")

DEFAULT_FLOOR = 60.0


def loadRatchet(path: Path) -> float:
    """读棘轮记录；文件缺失/损坏回落 DEFAULT_FLOOR（并如实告警）。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        value = float(data.get("fail_under"))
        if value <= 0:
            raise ValueError(value)
        return value
    except FileNotFoundError:
        logger.warning("棘轮文件不存在，使用默认下限 %.0f：%s", DEFAULT_FLOOR, path)
        return DEFAULT_FLOOR
    except (ValueError, OSError) as e:
        logger.warning("棘轮文件不可读（%s），使用默认下限 %.0f：%s", e, DEFAULT_FLOOR, path)
        return DEFAULT_FLOOR


def loadModuleBaselines(path: Path) -> Dict[str, float]:
    """读分模块基线；文件缺失或未启用分模块时返回空表，结构损坏响亮失败。"""
    try:
        ratchetPayload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (ValueError, OSError) as e:
        raise ValueError(f"分模块棘轮记录不可读：{path}：{e}") from e
    if not isinstance(ratchetPayload, dict):
        raise ValueError(f"棘轮文件不是 JSON 对象：{path}")
    raw = ratchetPayload.get("modules")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"分模块棘轮 modules 字段不是对象：{path}")
    baselines: Dict[str, float] = {}
    for module, value in raw.items():
        try:
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"分模块棘轮基线不是数值：{module}={value!r}") from exc
        if not (0.0 <= numeric <= 100.0):
            raise ValueError(f"分模块棘轮基线越界（0–100）：{module}={numeric}")
        baselines[str(module)] = numeric
    return baselines


def saveRatchet(path: Path, value: float, modules: Dict[str, float] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: Dict[str, object] = {"fail_under": round(value, 2)}
    if modules is not None:
        payload["modules"] = {
            module: round(float(baseline), 2)
            for module, baseline in sorted(modules.items())
        }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description="覆盖率棘轮门禁（只升不降，分模块基线）")
    parser.add_argument("--data-dir", default="data/coverage",
                        help="合并后的 coverage 数据目录（.coverage 文件所在）")
    parser.add_argument("--merged", default="",
                        help="已合并的 coverage 数据文件；提供后直接读取，不再重复合并")
    parser.add_argument("--ratchet", default="scripts/ci/coverage_ratchet.json",
                        help="棘轮记录文件（JSON：{\"fail_under\": N, \"modules\": {...}}）")
    parser.add_argument("--floor", type=float, default=DEFAULT_FLOOR,
                        help="绝对下限（棘轮文件缺失/清零时的兜底）")
    args = parser.parse_args(argv)

    from neurova.ci.ci_ratchet_core import (
        combineCoverageFiles,
        judgeAndUpdate,
        judgeModuleRatchet,
        measureCoverageByModule,
        measureCoveragePercent,
    )

    if args.merged:
        target = Path(args.merged)
    else:
        data_dir = Path(args.data_dir)
        target = data_dir / ".coverage.combined"
        combineCoverageFiles(data_dir, target)
    if not target.is_file():
        logger.error("无法从 %s 计算覆盖率（合并文件不存在）", target)
        return 1
    actual = measureCoveragePercent(target)
    if actual is None:
        logger.error("无法从 %s 计算覆盖率（无可测数据）", target)
        return 1

    ratchet_path = Path(args.ratchet)
    recorded = loadRatchet(ratchet_path)
    recordedModules = loadModuleBaselines(ratchet_path)
    passed, new_record = judgeAndUpdate(actual, recorded, args.floor)
    if not passed:
        logger.error(
            "覆盖率棘轮门禁失败：实际 %.2f%% < 记录 %.2f%%（或低于下限 %.0f%%）。"
            "覆盖率只升不降——修复覆盖率后再合并。",
            actual, recorded, args.floor)
        return 1

    moduleActual = measureCoverageByModule(target)
    modulesPassed, updatedModules, regressions = judgeModuleRatchet(
        moduleActual or {}, recordedModules)
    if not modulesPassed:
        logger.error(
            "分模块覆盖率棘轮门禁失败（只升不降）：\n  %s\n"
            "修复对应模块覆盖率后再合并。",
            "\n  ".join(regressions))
        return 1

    if new_record > recorded:
        logger.info("棘轮上调：%.2f%% → %.2f%%（已写回 %s）", recorded, new_record, ratchet_path)
    if updatedModules != recordedModules:
        logger.info("分模块棘轮基线已写回 %s：%s", ratchet_path, updatedModules)
    if new_record > recorded or updatedModules != recordedModules:
        saveRatchet(ratchet_path, new_record, updatedModules)
    logger.info(
        "覆盖率棘轮通过：实际 %.2f%% ≥ 记录 %.2f%%；分模块基线 %d 项",
        actual, new_record, len(updatedModules))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
