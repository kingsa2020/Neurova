# -*- coding: utf-8 -*-
"""M5-lite CLI 薄契约：默认关门禁、空账本可列。"""
import json

from scripts import knowledge_crossdoc_synthesis as cli


def test_scanRefusesWhenGateOff(monkeypatch, capsys):
    monkeypatch.delenv(cli.SYNTHESIS_ENV, raising=False)
    code = cli.main(["scan"])
    assert code == 2
    out = json.loads(capsys.readouterr().out)
    assert "门控未开" in out["error"]
    assert out["env"] == cli.SYNTHESIS_ENV


def test_listEmptyLedger(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    code = cli.main(["list", "--status", "pending"])
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["candidates"] == []


def test_approveAcceptsScopeAfterSubcommand(tmp_path, monkeypatch, capsys):
    """作用域参数必须在子命令后也能解析（此前只挂顶层 → argparse 直接退出）。"""
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    import neurova.knowledge.repository as repo_mod

    monkeypatch.setattr(repo_mod, "get_knowledge_repository", lambda: object())
    code = cli.main(["approve", "missing-id", "--user-id", "1"])
    assert code == 2
    out = json.loads(capsys.readouterr().out)
    assert "候选不存在" in out["error"]
