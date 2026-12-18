# -*- coding: utf-8 -*-
"""B14（残余）：check_frontend_api_paths 主入口单次读盘扫描。"""
from __future__ import annotations

import json
from pathlib import Path

import scripts.check_frontend_api_paths as gate


def testMainReadsEachFrontendFileOnce(tmp_path, monkeypatch):
    modules = tmp_path / "NeurUI" / "src" / "api" / "modules"
    modules.mkdir(parents=True)
    (modules / "probe.ts").write_text("export const a = () => api.get('/agents')\n", encoding="utf-8")
    (tmp_path / "NeurUI" / "src" / "api" / "index.ts").write_text("export const b = 1\n", encoding="utf-8")
    snap = tmp_path / "contracts" / "openapi.snapshot.json"
    snap.parent.mkdir(parents=True, exist_ok=True)
    snap.write_text(json.dumps({"paths": {"/api/v1/agents": {}}}), encoding="utf-8")

    reads = []
    original = Path.read_text

    def spy(self, *args, **kwargs):
        if self.suffix == ".ts":
            reads.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy)
    assert gate.main(["--project-root", str(tmp_path)]) == 0
    assert len(reads) == 2 and len(set(reads)) == 2, (
        f"前端文件被重复全量读取（应单次扫描）：{reads}"
    )
