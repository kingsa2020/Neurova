# -*- coding: utf-8 -*-
"""M2 CLI：scripts/benchmark_multihop.py 手工跑四臂（零付费模型）。"""
import json

from scripts.benchmark_multihop import main


def _crossEntries():
    return [
        {"knowledge_id": "k1", "title": "台账", "chunks": [
            {"content": "项目甲 的 负责人 是 张三"},
            {"content": "项目甲 的 预算 是 50 万"},
        ]},
        {"knowledge_id": "k2", "title": "台账", "chunks": [
            {"content": "项目乙 的 负责人 是 李四"},
            {"content": "项目乙 的 预算 是 80 万"},
        ]},
        {"knowledge_id": "k3", "title": "人事", "chunks": [
            {"content": "张三 的 城市 是 上海"},
            {"content": "张三 的 职位 是 架构师"},
        ]},
    ]


def test_cliRunsFourArmsWithAutoGraph(tmp_path, capsys):
    itemsPath = tmp_path / "items.json"
    itemsPath.write_text(json.dumps(_crossEntries(), ensure_ascii=False), encoding="utf-8")

    code = main([
        "--items", str(itemsPath),
        "--sample-n", "10",
        "--k", "5",
        "--summary",
        "--db", str(tmp_path / "cli.db"),
    ])
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["graph_auto_built"] is True
    assert set(out["arms"]) == {"memory", "memory_adaptive", "graph", "oracle"}
    assert out["arms"]["memory"]["status"] == "ok"
    assert out["arms"]["memory_adaptive"]["status"] == "ok"
    assert out["arms"]["graph"]["status"] == "ok"
    assert out["arms"]["oracle"]["status"] == "ok"
    assert out["adaptive_delta"] is not None


def test_cliWithoutInputIsHonestError(capsys):
    code = main([])
    assert code == 2
    out = json.loads(capsys.readouterr().out)
    assert "必须提供" in out["error"]
