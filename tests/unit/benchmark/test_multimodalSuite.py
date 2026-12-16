# -*- coding: utf-8 -*-
"""V16：multimodal-v1 图像 OCR 执行器与按可用性懒注册。"""
from __future__ import annotations

from neurova.benchmark import multimodal_eval, suite_eval as suite_eval_module
from neurova.benchmark.multimodal_eval import (
    IMAGE_FIXTURES,
    MultimodalImageExecutor,
    fixturePrompt,
    multimodalExecutorAvailable,
    multimodalTaskSpecs,
    renderFixtureImage,
)
from neurova.benchmark.suite_eval import exactAnswer, getSuiteTasks, suiteWired


def testMultimodalFixturesAndPromptsDoNotLeakGold():
    specs = multimodalTaskSpecs()

    assert len(specs) == 20
    assert len({spec["taskId"] for spec in specs}) == 20
    assert len({spec["prompt"] for spec in specs}) == 20
    for spec in specs:
        assert spec["gold"]
        assert spec["gold"] not in spec["prompt"]
        assert "[fixture:" in spec["prompt"]


def testRenderedFixturesAreDistinctPngs():
    first = renderFixtureImage("mm01")
    second = renderFixtureImage("mm02")

    assert first.startswith(b"\x89PNG\r\n\x1a\n")
    assert second.startswith(b"\x89PNG\r\n\x1a\n")
    assert first != second


def testExecutorRoutesPromptToRecognizerAndPassesExactCheck():
    seen = []

    def fakeRecognize(image: bytes) -> str:
        seen.append(image)
        return "ORDER-4821"

    executor = MultimodalImageExecutor(recognize=fakeRecognize)
    answer = executor.answer(fixturePrompt("mm01"))

    assert answer == "ORDER-4821"
    assert len(seen) == 1 and seen[0].startswith(b"\x89PNG\r\n\x1a\n")
    assert exactAnswer("ORDER-4821")(answer)[0] is True


def testMultimodalBankRegistersOnlyWhenExecutorAvailable(monkeypatch):
    original = suite_eval_module._SUITE_BANKS.get("multimodal-v1")
    suite_eval_module._SUITE_BANKS.pop("multimodal-v1", None)
    try:
        monkeypatch.setattr(
            multimodal_eval, "multimodalExecutorAvailable", lambda: False
        )
        assert getSuiteTasks("multimodal-v1") == []
        assert suiteWired("multimodal-v1") is False

        monkeypatch.setattr(
            multimodal_eval, "multimodalExecutorAvailable", lambda: True
        )
        tasks = getSuiteTasks("multimodal-v1")
        assert len(tasks) == 20
        assert suiteWired("multimodal-v1") is True
        assert all(task.check("")[0] is False for task in tasks)
    finally:
        suite_eval_module._SUITE_BANKS.pop("multimodal-v1", None)
        if original is not None:
            suite_eval_module._SUITE_BANKS["multimodal-v1"] = original


def testEnvOffDisablesMultimodalExecutor(monkeypatch):
    monkeypatch.setenv("NEUROVA_MULTIMODAL_EXECUTOR", "off")

    assert multimodalExecutorAvailable() is False
    monkeypatch.setenv("NEUROVA_MULTIMODAL_EXECUTOR", "on")
    # 真实引擎是否安装取决于环境；on 时只检查不被 env 短路
    assert isinstance(multimodalExecutorAvailable(), bool)
