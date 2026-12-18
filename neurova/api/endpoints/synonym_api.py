"""
同义词库管理API - Synonym Dictionary Management API

提供同义词库的CRUD操作、配置管理和语义搜索增强功能。
"""

from neurova.core.logger import get_logger
import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from neurova.api.auth import get_current_user, Depends
from neurova.api.deps import require_admin
from neurova.core.atomic_io import loadJsonStore, saveJsonStore
from neurova.core.data_root import dataPath
from pydantic import BaseModel, Field

logger = get_logger(__name__)
router = APIRouter(dependencies=[Depends(get_current_user)],)


def _exportBase() -> Path:
    """同义词导入/导出的唯一落点目录（数据根下 synonym_exports/）。"""
    return Path(dataPath("synonym_exports")).resolve()


def _containedExportPath(file_path: str) -> Path:
    """把导入/导出路径约束到导出目录内（CodeQL py/path-injection 处置）。

    /save 与 /load 的 file_path 原先可指向任意路径（认证用户可覆盖数据根下
    任意 JSON、可探测任意文件存在性）。相对路径按数据根导出目录解析（不随 CWD
    漂移）；resolve 后要求落在导出目录内，越界一律 400。
    """
    base = _exportBase()
    raw = str(file_path or "").strip()
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = base / raw
    p = candidate.resolve()
    if p != base and base not in p.parents:
        raise HTTPException(status_code=400, detail="file_path 必须位于同义词导出目录内")
    return p


# ---------------------------------------------------------------------------
# Pydantic Models
# ---------------------------------------------------------------------------


class SynonymInfo(BaseModel):
    """同义词信息"""

    word: str
    synonyms: List[str] = []
    category: str = "general"
    created_at: float = 0
    updated_at: float = 0


class AddSynonymRequest(BaseModel):
    """添加同义词请求"""

    word: str = Field(..., description="词语")
    synonyms: List[str] = Field(..., description="同义词列表")
    category: str = Field(default="general", description="分类")


class SetSynonymsRequest(BaseModel):
    """设置同义词请求（覆盖）"""

    word: str = Field(..., description="词语")
    synonyms: List[str] = Field(..., description="同义词列表")
    category: str = Field(default="general", description="分类")


class SynonymConfigRequest(BaseModel):
    """同义词配置请求"""

    enabled: bool = Field(default=True, description="是否启用同义词扩展")
    max_expansions: int = Field(default=5, description="最大扩展数量")
    boost_exact: bool = Field(default=True, description="是否提升精确匹配权重")


class TestSearchRequest(BaseModel):
    """测试搜索请求"""

    query: str = Field(..., description="查询文本")
    use_synonyms: bool = Field(default=True, description="是否使用同义词扩展")


# ---------------------------------------------------------------------------
# Persistent Store（数据根 synonyms.json；原子写 + RLock）
# ---------------------------------------------------------------------------

_DEFAULT_CONFIG = {
    "enabled": True,
    "max_expansions": 5,
    "boost_exact": True,
}

_synonyms_store: Dict[str, Dict[str, Any]] = {}
_config: Dict[str, Any] = dict(_DEFAULT_CONFIG)
_storeLock = threading.RLock()
_loadedPath: Optional[Path] = None


def _storePath() -> Path:
    return Path(dataPath("synonyms.json"))


def _ensureLoaded() -> None:
    """按当前数据根加载同义词与配置；数据根切换（测试隔离）时重载。"""
    global _loadedPath
    path = _storePath()
    if _loadedPath == path:
        return
    with _storeLock:
        if _loadedPath == path:
            return
        _synonyms_store.clear()
        _config.clear()
        _config.update(_DEFAULT_CONFIG)
        raw = loadJsonStore(path, {}, strict=False)
        storedSynonyms = raw.get("synonyms")
        if isinstance(storedSynonyms, dict):
            _synonyms_store.update(storedSynonyms)
        storedConfig = raw.get("config")
        if isinstance(storedConfig, dict):
            _config.update(storedConfig)
        _loadedPath = path


def _persist() -> None:
    saveJsonStore(_storePath(), {"synonyms": _synonyms_store, "config": _config})


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("/stats")
async def get_stats():
    """获取同义词库统计信息"""
    _ensureLoaded()
    total_words = len(_synonyms_store)
    total_synonyms = sum(len(entry.get("synonyms", [])) for entry in _synonyms_store.values())
    categories = set(entry.get("category", "general") for entry in _synonyms_store.values())
    return {
        "code": 0,
        "data": {
            "total_words": total_words,
            "total_synonyms": total_synonyms,
            "categories": list(categories),
            "config": _config,
        },
    }


@router.get("", response_model=List[SynonymInfo])
async def get_all_synonyms(
    category: Optional[str] = Query(default=None, description="按分类筛选"),
    limit: int = Query(default=100, le=500),
):
    """获取所有同义词"""
    _ensureLoaded()
    entries = list(_synonyms_store.values())
    if category:
        entries = [e for e in entries if e.get("category") == category]
    return [SynonymInfo(**e) for e in entries[:limit]]


@router.get("/{word}", response_model=SynonymInfo)
async def get_synonyms(word: str):
    """获取指定词语的同义词"""
    _ensureLoaded()
    entry = _synonyms_store.get(word.lower())
    if not entry:
        raise HTTPException(status_code=404, detail=f"Word '{word}' not found")
    return SynonymInfo(**entry)


@router.post("", response_model=SynonymInfo)
async def add_synonyms(body: AddSynonymRequest, admin: dict = Depends(require_admin())):
    """添加同义词（仅管理员）"""
    with _storeLock:
        _ensureLoaded()
        word = body.word.lower()
        now = time.time()

        if word in _synonyms_store:
            # 合并同义词
            existing = _synonyms_store[word]
            existing_synonyms = set(existing.get("synonyms", []))
            existing_synonyms.update(body.synonyms)
            existing["synonyms"] = list(existing_synonyms)
            existing["updated_at"] = now
            _persist()
            return SynonymInfo(**existing)

        entry = {
            "word": word,
            "synonyms": body.synonyms,
            "category": body.category,
            "created_at": now,
            "updated_at": now,
        }
        _synonyms_store[word] = entry
        _persist()
        return SynonymInfo(**entry)


@router.put("", response_model=SynonymInfo)
async def set_synonyms(body: SetSynonymsRequest, admin: dict = Depends(require_admin())):
    """设置同义词列表（覆盖，仅管理员）"""
    with _storeLock:
        _ensureLoaded()
        word = body.word.lower()
        now = time.time()

        entry = _synonyms_store.get(word)
        if not entry:
            entry = {"word": word, "created_at": now}

        entry["synonyms"] = body.synonyms
        entry["category"] = body.category
        entry["updated_at"] = now
        _synonyms_store[word] = entry
        _persist()
        return SynonymInfo(**entry)


@router.delete("/{word}/synonyms/{synonym}")
async def remove_synonym(word: str, synonym: str, admin: dict = Depends(require_admin())):
    """移除单个同义词（仅管理员）"""
    with _storeLock:
        _ensureLoaded()
        entry = _synonyms_store.get(word.lower())
        if not entry:
            raise HTTPException(status_code=404, detail=f"Word '{word}' not found")

        synonyms = entry.get("synonyms", [])
        if synonym not in synonyms:
            raise HTTPException(status_code=404, detail=f"Synonym '{synonym}' not found")

        synonyms.remove(synonym)
        entry["synonyms"] = synonyms
        entry["updated_at"] = time.time()
        _persist()
        return {"code": 0, "message": f"Synonym '{synonym}' removed from '{word}'"}


@router.delete("/{word}")
async def delete_word(word: str, admin: dict = Depends(require_admin())):
    """删除整个词语（仅管理员）"""
    with _storeLock:
        _ensureLoaded()
        if word.lower() not in _synonyms_store:
            raise HTTPException(status_code=404, detail=f"Word '{word}' not found")
        del _synonyms_store[word.lower()]
        _persist()
        return {"code": 0, "message": f"Word '{word}' deleted"}


@router.post("/load")
async def load_from_file(file_path: str = Query(..., description="文件路径"),
                         admin: dict = Depends(require_admin())):
    """从文件加载同义词库（仅管理员）"""
    path = _containedExportPath(file_path)
    try:
        if not path.exists():
            raise HTTPException(status_code=404, detail=f"File '{file_path}' not found")

        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)

        now = time.time()
        count = 0
        with _storeLock:
            _ensureLoaded()
            for word, synonyms in data.items():
                if isinstance(synonyms, list):
                    _synonyms_store[word.lower()] = {
                        "word": word.lower(),
                        "synonyms": synonyms,
                        "category": "imported",
                        "created_at": now,
                        "updated_at": now,
                    }
                    count += 1
            _persist()

        return {"code": 0, "message": f"Loaded {count} words from '{file_path}'"}
    except HTTPException:
        raise
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON file")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/save")
async def save_to_file(file_path: str = Query(..., description="文件路径"),
                       admin: dict = Depends(require_admin())):
    """保存同义词库到文件（仅管理员）"""
    path = _containedExportPath(file_path)
    try:
        _ensureLoaded()
        data = {word: entry.get("synonyms", []) for word, entry in _synonyms_store.items()}
        path.parent.mkdir(parents=True, exist_ok=True)
        saveJsonStore(path, data)
        return {"code": 0, "message": f"Saved {len(data)} words to '{file_path}'"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/config/llm")
async def get_llm_config():
    """获取LLM配置"""
    _ensureLoaded()
    return {
        "code": 0,
        "data": {
            "enabled": _config.get("enabled", True),
            "max_expansions": _config.get("max_expansions", 5),
            "boost_exact": _config.get("boost_exact", True),
        },
    }


@router.put("/config/llm")
async def set_llm_config(body: SynonymConfigRequest, admin: dict = Depends(require_admin())):
    """设置LLM配置（仅管理员）"""
    with _storeLock:
        _ensureLoaded()
        _config["enabled"] = body.enabled
        _config["max_expansions"] = body.max_expansions
        _config["boost_exact"] = body.boost_exact
        _persist()
    return {"code": 0, "message": "LLM config updated", "data": dict(_config)}


@router.post("/test-search")
async def test_semantic_search(body: TestSearchRequest):
    """测试语义搜索"""
    _ensureLoaded()
    expanded_terms = []
    if body.use_synonyms and _config.get("enabled", True):
        query_lower = body.query.lower()
        for word, entry in _synonyms_store.items():
            if word in query_lower or query_lower in word:
                expanded_terms.extend(entry.get("synonyms", [])[: _config.get("max_expansions", 5)])

    return {
        "code": 0,
        "data": {
            "original_query": body.query,
            "expanded_terms": list(set(expanded_terms)),
            "synonyms_enabled": _config.get("enabled", True),
        },
    }
