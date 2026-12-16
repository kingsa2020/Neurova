# -*- coding: utf-8 -*-
"""V16：multimodal-v1 图像 OCR / 音频音名 / 语音转写执行器与按可用性懒注册。"""
from __future__ import annotations

from neurova.benchmark import (
    multimodal_eval,
    multimodal_vqa,
    suite_eval as suite_eval_module,
)
from neurova.benchmark.multimodal_vqa import (
    VQA_FIXTURES,
    MultimodalVqaExecutor,
    multimodalVqaExecutorAvailable,
    multimodalVqaTaskSpecs,
    renderVqaImage,
    vqaPrompt,
)
from neurova.benchmark.multimodal_eval import (
    AUDIO_FIXTURES,
    SPEECH_FIXTURES,
    MultimodalAudioExecutor,
    MultimodalImageExecutor,
    MultimodalSpeechExecutor,
    audioFixturePrompt,
    fixturePrompt,
    multimodalAudioExecutorAvailable,
    multimodalAudioTaskSpecs,
    multimodalExecutorAvailable,
    multimodalSpeechExecutorAvailable,
    multimodalSpeechTaskSpecs,
    multimodalTaskSpecs,
    recognizeToneNote,
    renderFixtureAudio,
    renderFixtureImage,
    speechFixturePrompt,
)
from neurova.benchmark.suite_eval import exactAnswer, getSuiteTasks, suiteWired


def testMultimodalFixturesAndPromptsDoNotLeakGold():
    specs = multimodalTaskSpecs()

    assert len(specs) == 31
    assert len({spec["taskId"] for spec in specs}) == 31
    assert len({spec["prompt"] for spec in specs}) == 31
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


def testAudioFixturesProduceWavAndRecognizeAllNotes():
    assert len(AUDIO_FIXTURES) == 10
    specs = multimodalAudioTaskSpecs()
    assert len(specs) == 10
    assert len({spec["taskId"] for spec in specs}) == 10
    for spec in specs:
        assert spec["gold"] not in spec["prompt"]
        assert "[audio:" in spec["prompt"]

    for fixtureId, note in AUDIO_FIXTURES:
        audio = renderFixtureAudio(fixtureId)
        assert audio[:4] == b"RIFF" and audio[8:12] == b"WAVE"
        assert recognizeToneNote(audio) == note
        assert exactAnswer(note)(note)[0] is True
    assert "[audio:" in audioFixturePrompt("au01")


def testAudioExecutorRoutesPromptToRecognizer():
    seen = []

    def fakeRecognize(audio: bytes) -> str:
        seen.append(audio)
        return "A4"

    executor = MultimodalAudioExecutor(recognize=fakeRecognize)
    answer = executor.answer(audioFixturePrompt("au06"))

    assert answer == "A4"
    assert len(seen) == 1 and seen[0][:4] == b"RIFF"


def testSpeechTaskSpecsAndFakeExecutor():
    assert len(SPEECH_FIXTURES) == 10
    specs = multimodalSpeechTaskSpecs()
    assert len(specs) == 10
    for spec in specs:
        assert spec["gold"] not in spec["prompt"]
        assert "[speech:" in spec["prompt"]

    seen = []

    def fakeSynthesize(_fixtureId: str) -> bytes:
        return b"RIFF....WAVEfake"

    def fakeRecognize(audio: bytes) -> str:
        seen.append(audio)
        return "Please open the report file."

    executor = MultimodalSpeechExecutor(
        recognize=fakeRecognize, synthesize=fakeSynthesize,
    )
    answer = executor.answer(speechFixturePrompt("sp01"))

    assert answer == "Please open the report file."
    assert len(seen) == 1 and seen[0].startswith(b"RIFF")


def testVqaTaskSpecsAndFakeExecutor():
    assert len(VQA_FIXTURES) == 12
    specs = multimodalVqaTaskSpecs()
    assert len(specs) == 12
    for spec in specs:
        assert spec["gold"] not in spec["prompt"]
        assert "[vqa:" in spec["prompt"]
    first = renderVqaImage("vqa")
    second = renderVqaImage("vqb")
    assert first.startswith(b"\x89PNG\r\n\x1a\n")

    assert second.startswith(b"\x89PNG\r\n\x1a\n")

    assert first != second

    seen = []

    def fakeAsk(question: str, image: bytes) -> str:
        seen.append((question, image))
        return "3"

    executor = MultimodalVqaExecutor(ask=fakeAsk)
    answer = executor.answer(vqaPrompt("vqa"))
    assert answer == "3"
    assert len(seen) == 1 and "红色圆形" in seen[0][0]
    assert seen[0][1].startswith(b"\x89PNG")


def testVqaOcrFirstThenVisionFallback():
    calls = []
    ocrExecutor = MultimodalVqaExecutor(
        ask=lambda question, image: calls.append(("ask", question)) or "3",
        ocr=lambda image: ("INVOICE-520", 0.99),
    )
    assert ocrExecutor.answer(vqaPrompt("vqk")) == "INVOICE-520"
    assert calls == []

    visionExecutor = MultimodalVqaExecutor(
        ask=lambda question, image: calls.append(("ask", question)) or "3",
        ocr=lambda image: ("", 0.0),
    )
    assert visionExecutor.answer(vqaPrompt("vqa")) == "3"
    assert len(calls) == 1 and "红色圆形" in calls[0][1]


def testImageExecutorOcrPrimaryVisionFallback(monkeypatch):
    from neurova.benchmark.multimodal_eval import MultimodalImageExecutor

    fallbackCalls = []

    def fallback(question, image):
        fallbackCalls.append(question)
        return "ORDER-4821"

    executor = MultimodalImageExecutor(fallback=fallback)
    monkeypatch.setattr(
        multimodal_eval, "ocrImageText", lambda image: ("ORDER-4821", 0.99)
    )
    assert executor.answer(fixturePrompt("mm01")) == "ORDER-4821"
    assert fallbackCalls == []

    monkeypatch.setattr(
        multimodal_eval, "ocrImageText", lambda image: ("", 0.0)
    )
    assert executor.answer(fixturePrompt("mm01")) == "ORDER-4821"
    assert len(fallbackCalls) == 1 and "编号" in fallbackCalls[0]


def testMultimodalBankRegistersOnlyWhenExecutorAvailable(monkeypatch):
    original = suite_eval_module._SUITE_BANKS.get("multimodal-v1")
    suite_eval_module._SUITE_BANKS.pop("multimodal-v1", None)
    try:
        monkeypatch.setattr(
            multimodal_eval, "multimodalExecutorAvailable", lambda: False
        )
        monkeypatch.setattr(
            multimodal_eval, "multimodalAudioExecutorAvailable", lambda: False
        )
        monkeypatch.setattr(
            multimodal_eval, "multimodalSpeechExecutorAvailable", lambda: False
        )
        monkeypatch.setattr(
            multimodal_vqa, "multimodalVqaExecutorAvailable", lambda: False
        )
        assert getSuiteTasks("multimodal-v1") == []
        assert suiteWired("multimodal-v1") is False

        monkeypatch.setattr(
            multimodal_eval, "multimodalExecutorAvailable", lambda: True
        )
        monkeypatch.setattr(
            multimodal_eval, "multimodalAudioExecutorAvailable", lambda: True
        )
        monkeypatch.setattr(
            multimodal_eval, "multimodalSpeechExecutorAvailable", lambda: True
        )
        monkeypatch.setattr(
            multimodal_vqa, "multimodalVqaExecutorAvailable", lambda: True
        )
        tasks = getSuiteTasks("multimodal-v1")
        assert len(tasks) == 63
        assert suiteWired("multimodal-v1") is True
        assert all(task.check("")[0] is False for task in tasks)
    finally:
        suite_eval_module._SUITE_BANKS.pop("multimodal-v1", None)
        if original is not None:
            suite_eval_module._SUITE_BANKS["multimodal-v1"] = original


def testEnvOffDisablesMultimodalExecutor(monkeypatch):
    monkeypatch.setenv("NEUROVA_MULTIMODAL_EXECUTOR", "off")

    assert multimodalExecutorAvailable() is False
    assert multimodalAudioExecutorAvailable() is False
    assert multimodalSpeechExecutorAvailable() is False
    assert multimodalVqaExecutorAvailable() is False
    monkeypatch.setenv("NEUROVA_MULTIMODAL_EXECUTOR", "on")
    # 真实引擎是否安装取决于环境；on 时只检查不被 env 短路
    assert isinstance(multimodalExecutorAvailable(), bool)
    assert isinstance(multimodalAudioExecutorAvailable(), bool)
    assert isinstance(multimodalSpeechExecutorAvailable(), bool)
    assert isinstance(multimodalVqaExecutorAvailable(), bool)


def testAskVisionModelUsesLlmRouterSelection(monkeypatch):
    from types import SimpleNamespace

    from neurova.benchmark.multimodal_vqa import askVisionModel
    from neurova.llm import llm_router, multi_model_client

    calls = {}

    class FakeClient:
        async def chat(self, messages, model=None, provider_id=None, **kwargs):
            calls.update({
                "messages": messages, "model": model,
                "provider_id": provider_id, "kwargs": kwargs,
            })
            return {"success": True, "response": SimpleNamespace(content="3")}

    monkeypatch.setattr(
        llm_router, "select_model_for_request",
        lambda _requestType: SimpleNamespace(provider_id="p1", model="vision-m"),
    )
    monkeypatch.setattr(
        multi_model_client, "get_multi_model_client",
        lambda scope=None: FakeClient(),
    )

    answer = askVisionModel("图中有几个红色圆形？只回答阿拉伯数字。", renderVqaImage("vqa"))

    assert answer == "3"
    assert calls["model"] == "vision-m"
    assert calls["provider_id"] == "p1"
    content = calls["messages"][0]["content"]
    assert content[0]["type"] == "text"
    assert content[1]["type"] == "image_url"


def testAskVisionModelFallsBackToNextCandidateOnFailure(monkeypatch):
    from types import SimpleNamespace

    from neurova.benchmark import multimodal_vqa as vqa
    from neurova.llm import llm_router, multi_model_client

    vqa._VISION_COOLDOWN.clear()
    attempts = []

    class FakeClient:
        async def chat(self, messages, model=None, provider_id=None, **kwargs):
            attempts.append((provider_id, model))
            if provider_id == "p1":
                return {"success": False, "error": "429 rate limited"}
            return {"success": True, "response": SimpleNamespace(content="3")}

    class FakeRouter:
        def select_model(self, requestType, exclude_providers=None, **kwargs):
            excluded = set(exclude_providers or [])
            if "p1" not in excluded:
                return SimpleNamespace(provider_id="p1", model="vision-1")
            return SimpleNamespace(provider_id="p2", model="vision-2")

    monkeypatch.setattr(
        llm_router, "select_model_for_request",
        lambda requestType: SimpleNamespace(provider_id="p1", model="vision-1"),
    )
    monkeypatch.setattr(llm_router, "get_llm_router", lambda: FakeRouter())
    monkeypatch.setattr(
        multi_model_client, "get_multi_model_client", lambda scope=None: FakeClient()
    )

    try:
        answer = vqa.askVisionModel(
            "图中有几个红色圆形？只回答阿拉伯数字。", renderVqaImage("vqa")
        )
        assert answer == "3"
        assert attempts == [("p1", "vision-1"), ("p2", "vision-2")]
    finally:
        vqa._VISION_COOLDOWN.clear()
