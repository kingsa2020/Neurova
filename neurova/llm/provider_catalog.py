# -*- coding: utf-8 -*-
"""内置服务商模板装载（数据驱动；单一事实源 = config/llm_provider_templates.json）。

模板文件损坏显式报错——静默少装一批内置 provider 就是「管理页看不到、日志里没有」的暗病。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, ValidationError


class _ProviderTemplate(BaseModel):
    """config/llm_provider_templates.json 的单条模板。"""

    id: str
    name: str
    provider: str
    base_url: str
    api_key_prefix: str = ""
    # 模板声明的默认模型（D-R4 铺量起有 5 家声明）。缺这一个字段时 Pydantic
    # 静默丢弃输入里的同名字段，种子 ProviderConfig 的 default_model 恒 None，
    # 消费方 `default_model or models[0]` 于是回落到列表首项——配置里写的默认
    # 模型从未生效。校验只要求形态，不要求必填（无默认可配模型的服务商照旧）。
    default_model: Optional[str] = None
    models: List[str] = []
    note: str = ""


def loadProviderTemplateDefs(path: Path) -> tuple[dict, ...]:
    """读取并校验模板文件，返回逐条校验后的定义元组（路径由调用方解析）。"""
    try:
        providerTemplatePayload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise FileNotFoundError(f"内置服务商模板文件缺失: {path}") from e
    except json.JSONDecodeError as e:
        raise ValueError(f"内置服务商模板 JSON 损坏: {path}: {e}") from e
    entries = providerTemplatePayload.get("providers") if isinstance(providerTemplatePayload, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"内置服务商模板缺少非空 providers 列表: {path}")
    defs: List[dict] = []
    seen: set[str] = set()
    for idx, entry in enumerate(entries):
        try:
            tpl = _ProviderTemplate.model_validate(entry)
        except ValidationError as e:
            raise ValueError(f"内置服务商模板第 {idx} 条校验失败: {e}") from e
        if tpl.id in seen:
            raise ValueError(f"内置服务商模板 id 重复: {tpl.id}")
        seen.add(tpl.id)
        defs.append(tpl.model_dump())
    return tuple(defs)
