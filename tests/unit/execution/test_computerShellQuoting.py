"""computer_shell 引号语义回归：命令行必须原样交给 cmd.exe。

修复教义第 3 条（先红后绿）。旧实现把 command 塞进 `Popen(argv)` 的列表形态：
Windows 上 Python 会经 list2cmdline 给引号补反斜杠，cmd.exe 不按 CRT 规则回读，
带空格的引号路径被拼成非法路径（实测 `python "E:\\...\\fetch.py"` →
`can't open file 'E:\\Projects\\Neurova\\"E:\\...\\fetch.py"'`）。

本用例从真实消费方 `ComputerUseManager.shell` 进入，不直接打执行层私有口。
"""

import os
import sys

import pytest


def _skipUnlessWindows() -> None:
    if os.name != "nt":
        pytest.skip("cmd.exe 引号语义只在 Windows 复现")


@pytest.mark.asyncio
async def test_computerShellPreservesQuotedScriptPath(tmp_path):
    """带空格的引号路径必须原样到达解释器，而不是被转义成字面反斜杠+引号。"""
    _skipUnlessWindows()
    from neurova.computer_use import (
        get_computer_use_manager,
        reset_computer_use_manager,
    )

    script = tmp_path / "quoted script.py"
    script.write_text("print('QUOTED_OK')", encoding="utf-8")

    reset_computer_use_manager()
    try:
        manager = get_computer_use_manager()
        raw = await manager.shell(f'{sys.executable} "{script}"')
    finally:
        reset_computer_use_manager()

    assert raw.get("returncode") == 0, raw
    assert "QUOTED_OK" in (raw.get("stdout") or ""), raw
