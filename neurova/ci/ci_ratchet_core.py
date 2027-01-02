# -*- coding: utf-8 -*-
"""CI 门禁核心逻辑（对照批 C6）：覆盖率棘轮的判定与计量。

可单测的纯逻辑在此；`scripts/ci/coverage_ratchet.py` 只是薄壳。
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Tuple


def judgeAndUpdate(actual: float, recorded: float, floor: float) -> Tuple[bool, float]:
    """棘轮判定（纯函数）：返回 (是否通过, 新记录值)。

    - actual < recorded → 不通过（退步即红）；
    - actual < floor → 不通过（绝对下限独立生效）；
    - 否则通过，记录值上调为 max(actual, recorded)（只升不降）。
    """
    if actual < recorded or actual < floor:
        return False, recorded
    return True, max(actual, recorded)


def measureCoveragePercent(coverage_file: Path) -> Optional[float]:
    """从单个合并后的 coverage 数据文件读总覆盖率（%）；无数据返回 None。"""
    from coverage import Coverage
    from coverage.exceptions import NoDataError

    measured = Coverage(data_file=str(coverage_file))
    measured.load()
    try:
        return measured.report(file=None)
    except NoDataError:
        return None


def combineCoverageFiles(directory: Path, target: Path) -> None:
    """把 `directory` 下的分片 coverage 数据合进 `target` 单文件。

    与 `scripts/ci/coverage_report.py::combineCoverage` 同一语义（显式交出逐片
    文件、strict=True 让"一片都没合到"响亮失败）——脚本薄壳只做参数与退出码。
    """
    from coverage import Coverage

    shards = [p for p in Path(directory).glob(".coverage*") if p.is_file()]
    merged = Coverage(data_file=str(target))
    merged.combine(data_paths=[str(p) for p in shards], strict=True)
    merged.save()


def moduleKeyForSource(source: str) -> Optional[str]:
    """coverage 数据里的源文件路径 → 模块目录键（`neurova/<顶层模块>`）。

    取路径里**最后一个** `neurova` 段之后的顶层目录：CI 工作区路径本身可能含
    `neurova`（如 `/work/neurova/neurova/neurova/context/x.py`），取首次会错配。
    不在 `neurova` 包内的文件返回 None（不参与分模块棘轮）。
    """
    parts = [piece for piece in str(source).replace("\\", "/").split("/") if piece]
    for index in range(len(parts) - 2, -1, -1):
        if parts[index] != "neurova":
            continue
        tail = parts[index + 1:]
        if tail and tail[0] == "tests":
            return None
        return f"neurova/{tail[0]}" if len(tail) >= 2 else "neurova"
    return None


def measureCoverageByModule(coverage_file: Path) -> Optional[Dict[str, float]]:
    """从合并后的 coverage 数据按模块目录聚合覆盖率（%）；无可测数据返回 None。"""
    from coverage import Coverage
    from coverage.exceptions import NoDataError

    measured = Coverage(data_file=str(coverage_file))
    try:
        measured.load()
        files = sorted(measured.get_data().measured_files())
    except NoDataError:
        return None
    totals: Dict[str, List[int]] = {}
    for source in files:
        module = moduleKeyForSource(source)
        if module is None:
            continue
        try:
            _filename, statements, _excluded, missing, _missingText = measured.analysis2(source)
        except NoDataError:
            continue
        if not statements:
            continue
        bucket = totals.setdefault(module, [0, 0])
        bucket[0] += len(statements)
        bucket[1] += len(missing)
    if not totals:
        return None
    return {
        module: round(100.0 * (statements - missing) / statements, 2)
        for module, (statements, missing) in sorted(totals.items())
    }


def judgeModuleRatchet(
    actualByModule: Dict[str, float], recordedModules: Dict[str, float]
) -> Tuple[bool, Dict[str, float], List[str]]:
    """分模块棘轮判定（纯函数）：返回 (是否通过, 新基线表, 退步明细)。

    - 已记录模块：实际 + 容差 < 基线 → 不通过，基线保持记录值；
    - 已记录模块在数据中缺席按 0 计（覆盖率归零同样算退步）；
    - 新出现的模块按实际值登记基线（校准），此后只升不降。
    """
    updated: Dict[str, float] = {}
    regressions: List[str] = []
    for module in sorted(set(recordedModules) | set(actualByModule)):
        actual = float(actualByModule.get(module, 0.0))
        recorded = float(recordedModules.get(module, 0.0))
        if module in recordedModules and actual + 1e-9 < recorded:
            regressions.append(f"{module}: 实际 {actual:.2f}% < 记录 {recorded:.2f}%")
            updated[module] = round(recorded, 2)
            continue
        updated[module] = round(max(actual, recorded), 2)
    return (not regressions), updated, regressions
