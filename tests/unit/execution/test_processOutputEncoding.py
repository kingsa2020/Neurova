# -*- coding: utf-8 -*-
"""子进程输出编码：UTF-8 优先，Windows 本地程序回退 OEM/ANSI 代码页。

事故出处（2026-12-14 面板）：`LocalExecutor`/`shell_sessions` 把子进程输出一律按
UTF-8 解码；中文 Windows 的 cmd 内置命令/本地程序按 OEM（cp936）输出，中文 stdout
变成乱码。agent 在抓取脚本里被迫只打印 ASCII（“避免 Windows 控制台编码报错”）
就是这条断链的症状。
"""

import os

import pytest


def test_decodeGbkChinese():
    from neurova.core.process_output import decodeProcessOutput

    assert decodeProcessOutput("中文输出".encode("gbk")) == "中文输出"


def test_decodeUtf8ChinesePreferred():
    from neurova.core.process_output import decodeProcessOutput

    assert decodeProcessOutput("中文输出".encode("utf-8")) == "中文输出"


def test_incrementalDecoderSplitsUtf8AndGbkSafely():
    from neurova.core.process_output import ProcessOutputDecoder

    utf8Decoder = ProcessOutputDecoder()
    raw = "中文".encode("utf-8")
    first, replaced = utf8Decoder.decode(raw[:2])
    second, replaced2 = utf8Decoder.decode(raw[2:], final=True)
    assert (first + second) == "中文"
    assert not replaced and not replaced2

    gbkDecoder = ProcessOutputDecoder()
    gbk = "中文".encode("gbk")
    first, replaced = gbkDecoder.decode(gbk[:1])
    second, replaced2 = gbkDecoder.decode(gbk[1:], final=True)
    assert (first + second) == "中文"
    assert replaced2 is True  # 编码切换时调用方须用全文重解替换缓冲


@pytest.mark.asyncio
async def test_localExecutorCmdChineseStdout():
    if os.name != "nt":
        pytest.skip("cmd 输出编码只在 Windows 复现")
    from neurova.execution_layers import LocalExecutor

    runtime = LocalExecutor(runtime_id="encoding-probe")
    await runtime.start()
    try:
        result = await runtime.execShell("echo 中文输出", timeout=15)
    finally:
        await runtime.stop()
    assert "中文输出" in (result.stdout or ""), repr(result.stdout)


@pytest.mark.asyncio
async def test_shellSessionCmdChineseOutput():
    if os.name != "nt":
        pytest.skip("cmd 输出编码只在 Windows 复现")
    from neurova.execution_engine.shell_sessions import get_shell_session_manager

    result = await get_shell_session_manager().start_session(
        "echo 中文输出",
        yield_time_ms=5000,
        owner_user_id="u-encoding",
        owner_agent_id="a-encoding",
    )
    assert "中文输出" in (result.get("output") or ""), result
