# -*- coding: utf-8 -*-
"""D8 自动调参走 E1 冻结重放（断点 3）。

断点（2026-12-19 复评 §0.3 #3）：`run_recall_auto_tune` 直接调 `evaluate_state`
（真实时钟 seeded manager、同进程），未走 E1 的 freeze/replay 装置——候选 floor 的
MRR 读数仍受时钟/同分群/随机性影响，与 E1 的「分数漂移只能来自检索代码改动」契约不符。
"""
from __future__ import annotations

import pytest

from neurova.cognitive_layers.memory_layer.settings_config import MemorySettingsConfig

pytestmark = pytest.mark.timeout(600)


@pytest.fixture
def settings(tmp_path):
    MemorySettingsConfig.reset_instance()
    yield
    MemorySettingsConfig.reset_instance()


def test_autoTuneUsesFrozenReplayNotLiveEvaluate(tmp_path, monkeypatch, settings):
    """调参不得调用 live evaluate_state；必须落冻结 fixture 并重放产出读数。"""
    import neurova.benchmark.recall_auto_tune as tune

    def _boom(*args, **kwargs):
        raise AssertionError("D8 调参必须走冻结重放，不得直调 live evaluate_state")

    monkeypatch.setattr(tune, "evaluate_state", _boom, raising=False)
    work = tmp_path / "tune"
    report = tune.run_recall_auto_tune(floors=[0.6], apply=False, work_dir=str(work))
    assert (work / "recall_fixture.json").is_file(), "未落 E1 冻结 fixture"
    assert report["candidates"], "候选读数缺失"
    assert report["candidates"][0]["floor"] == 0.6
    assert isinstance(report["candidates"][0]["mrr"], float)
    assert report["baseline_without_temp"] is not None
