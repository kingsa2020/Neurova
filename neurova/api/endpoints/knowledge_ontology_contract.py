# -*- coding: utf-8 -*-
"""UO-8：公开词汇表与契约版本 REST 面（登录可读）。

- `GET /ontology/vocabulary?format=turtle|json`：稳定公共词汇表（版本 + 摘要头）；
- `GET /ontology/contract`：本体域契约描述符（词汇表/API/MCP/互操作格式版本）。

独立叶子（尺寸纪律）：只转交 `vocabulary.py` / `contract.py` 单源，不复制业务逻辑；
不反向 import 主模块（由拆分契约测试反证）。子路由由 `knowledge_ontology` include。
"""

from __future__ import annotations

from typing import Any, Dict, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from neurova.api.auth import get_current_user_or_service

router = APIRouter()


@router.get("/ontology/vocabulary")
async def get_ontology_vocabulary(
    format: Literal["turtle", "json"] = Query(default="turtle"),
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
):
    """公开词汇表（登录可读）：Turtle（默认）或 JSON；响应头带版本与摘要。"""
    from neurova.knowledge.ontology import vocabulary

    headers = {
        "X-Vocabulary-Version": vocabulary.VOCABULARY_VERSION,
        "X-Vocabulary-Digest": vocabulary.vocabularyDigest(),
    }
    if format == "json":
        return Response(
            content=vocabulary.renderVocabularyJson(),
            media_type="application/json; charset=utf-8",
            headers=headers,
        )
    return Response(
        content=vocabulary.renderVocabularyTurtle(),
        media_type="text/turtle; charset=utf-8",
        headers=headers,
    )


@router.get("/ontology/contract")
async def get_ontology_contract(
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
):
    """本体域契约描述符（登录可读）：词汇表 / API / MCP 版本与互操作格式。"""
    from neurova.knowledge.ontology.contract import buildOntologyContract

    return {"code": 0, "message": "success", "data": buildOntologyContract()}
