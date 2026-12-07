# -*- coding: utf-8 -*-
"""PROMPT_GENERATOR 接线契约：资产定妆出图前先生成 final_prompt（失败回退抽取字段）。"""
from __future__ import annotations

import json

import pytest

from neurova.aigc_studio import services
from neurova.aigc_studio.llm import PROMPT_GENERATOR

pytestmark = pytest.mark.timeout(60)


@pytest.fixture()
def store(tmp_path):
    from neurova.aigc_studio.store import StudioStore

    return StudioStore(db_path=str(tmp_path / "studio.db"))


def _project(store):
    return store.create_project(
        owner_user_id="u1", title="龙王归来", genre="都市逆袭",
        style="国风水墨", aspect_ratio="9:16", total_episodes=1,
    )


@pytest.mark.asyncio
async def testAssetPromptGeneratedBeforeImages(store, tmp_path, monkeypatch):
    from neurova.llm.generators import protocols as proto_mod
    from neurova.llm.generators import runtime as gen_runtime

    p = _project(store)
    c = store.add_character(p["id"], {
        "name": "林凡", "appearance": "黑衣少年", "styling": "长剑",
    })
    seen = {"llm": [], "image": []}

    async def fake_llm(prompt, system_prompt=""):
        seen["llm"].append((prompt, system_prompt))
        return json.dumps([{"id": c["id"],
                            "final_prompt": "cinematic character sheet, ink wash, 林凡"}])

    async def fake_gen(creds, prompt, **kw):
        seen["image"].append(prompt)
        return {"images": ["http://cdn/1.png"]}

    async def fake_persist(url, kind, task_id, index, out_dir=None):
        f = tmp_path / f"{task_id}.png"
        f.write_bytes(b"IMG")
        return str(f)

    monkeypatch.setattr(services, "_auto_route", lambda kind: ("", ""))
    monkeypatch.setattr(services, "_resolve_creds", lambda *a: object())
    monkeypatch.setattr(proto_mod, "generate_image", fake_gen)
    monkeypatch.setattr(gen_runtime, "persist_media", fake_persist)

    stats = await services.generate_asset_images(
        store, p["id"], llm=fake_llm, user_id=p["owner_user_id"], is_admin=True)

    assert stats == {"done": 1, "failed": 0}
    # 出图前确实调用了 PROMPT_GENERATOR，且输入带资产身份
    assert len(seen["llm"]) == 1
    assert seen["llm"][0][1] == PROMPT_GENERATOR
    assert "林凡" in seen["llm"][0][0]
    # 生成结果被持久化并用于真正的出图提示词
    row = next(x for x in store.list_characters(p["id"]) if x["id"] == c["id"])
    assert row["final_prompt"].startswith("cinematic character sheet")
    assert len(seen["image"]) == 1
    assert "cinematic character sheet" in seen["image"][0]
    assert "国风水墨" in seen["image"][0] and "9:16" in seen["image"][0]
