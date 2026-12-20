"""
Memory Settings API — 记忆系统可调参数的统一读写端点

GET    /settings              获取所有参数（含当前值和默认值）
GET    /settings/schema       获取参数 schema（含类型、范围、描述）
GET    /settings/{section}    获取某个分组的参数
PUT    /settings              批量更新参数并持久化
PUT    /settings/reset        重置参数（全部或指定 key）
GET    /settings/export       导出当前配置 JSON
PUT    /settings/import       导入配置 JSON
"""

from neurova.core.logger import get_logger
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from neurova.api.auth import get_current_user
from neurova.api.deps import require_admin

logger = get_logger(__name__)
router = APIRouter()


# ---------------------------------------------------------------------------
# Pydantic 模型
# ---------------------------------------------------------------------------

class SettingsUpdateRequest(BaseModel):
    """批量更新请求"""
    settings: Dict[str, Any] = Field(
        ..., description="要更新的参数键值对，如 {\"temperature.decay_rate\": 0.2}"
    )


class SettingsResetRequest(BaseModel):
    """重置请求"""
    keys: Optional[List[str]] = Field(
        default=None,
        description="要重置的参数 key 列表。null 表示重置全部"
    )


class SettingsImportRequest(BaseModel):
    """导入请求"""
    settings: Dict[str, Any] = Field(
        ..., description="要导入的配置键值对"
    )


# ---------------------------------------------------------------------------
# 端点
# ---------------------------------------------------------------------------

@router.get("/settings")
async def get_memory_settings(
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """获取所有记忆系统参数（当前值 + 默认值）— 登录用户可读"""
    from neurova.cognitive_layers.memory_layer.settings_config import get_memory_settings as _get
    cfg = _get()
    return {
        "code": 0,
        "message": "success",
        "data": cfg.get_all(),
    }


@router.get("/settings/schema")
async def get_settings_schema(
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """获取参数 schema（含类型、范围、描述、当前值）— 登录用户可读"""
    from neurova.cognitive_layers.memory_layer.settings_config import get_memory_settings as _get
    cfg = _get()
    return {
        "code": 0,
        "message": "success",
        "data": cfg.get_schema(),
    }


# 字面路由必须先于参数化路由注册（FastAPI 按注册顺序匹配，同 `crud.py` 的
# `/{memory_id}` 纪律）。此前 `/settings/export` 声明在 `/settings/{section}` 之后，
# 于是导出请求被当成 section="export" 判成 404，端点定义存在却永远打不到。
@router.get("/settings/export")
async def export_memory_settings(
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """导出当前配置为 JSON — 登录用户可读"""
    from neurova.cognitive_layers.memory_layer.settings_config import get_memory_settings as _get
    cfg = _get()
    return {
        "code": 0,
        "message": "success",
        "data": cfg.get_all(),
    }


# 字面路由 `/settings/discipline` 必须先于 `/settings/{section}` 注册（同上）。
class DisciplineToggleRequest(BaseModel):
    """记忆重纪律运行期开关请求"""
    enabled: bool = Field(
        ...,
        description="true=开启候选/世代/审阅纪律；false=关闭（现状默认）",
    )


@router.get("/settings/discipline")
async def get_memory_discipline(
    admin: Dict[str, Any] = Depends(require_admin()),
):
    """记忆重纪律灰度读数（仅管理员）：门控状态 + 进程内计数。

    `NEUROVA_MEMORY_DISCIPLINE` 默认 off；翻默认是产品决策，先在本读面看
    candidate/promoted/superseded 再拍板（复用 `disciplineCounters` 单源）。
    """
    from neurova.memory_discipline import (
        DISCIPLINE_ENV,
        MEMORY_PROMOTION_MIN_TASKS,
        SUPERSESSION_SCAN_LIMIT,
        disciplineCounters,
        memoryDisciplineEnabled,
    )

    return {
        "code": 0,
        "message": "success",
        "data": {
            "enabled": memoryDisciplineEnabled(),
            "env": DISCIPLINE_ENV,
            "counters": disciplineCounters(),
            "promotionMinTasks": MEMORY_PROMOTION_MIN_TASKS,
            "supersessionScanLimit": SUPERSESSION_SCAN_LIMIT,
        },
    }


@router.put("/settings/discipline")
async def set_memory_discipline(
    body: DisciplineToggleRequest,
    admin: Dict[str, Any] = Depends(require_admin()),
):
    """运行期切换记忆重纪律（仅管理员）：进程内生效，重启回落 env 初值。"""
    from neurova.memory_discipline import setMemoryDisciplineEnabled

    enabled = setMemoryDisciplineEnabled(body.enabled)
    return {
        "code": 0,
        "message": "success",
        "data": {"enabled": enabled},
    }


class TuningRunRequest(BaseModel):
    """自动调参请求"""
    floors: Optional[List[float]] = Field(
        default=None,
        description="候选门限列表（缺省 0.4~0.8 五档）"
    )
    apply: bool = Field(default=True, description="是否把最优门限写入记忆设置")


@router.post("/settings/tuning/auto")
async def run_recall_tuning(
    body: TuningRunRequest = TuningRunRequest(),
    admin: Dict[str, Any] = Depends(require_admin()),
):
    """运行召回自动调参（合成语料扫描，择优写入记忆设置）— 仅管理员。

    同步执行（合成语料秒级）；调参期间会短暂改写进程内温度门限。
    """
    import asyncio

    from neurova.benchmark.recall_auto_tune import run_recall_auto_tune

    report = await asyncio.to_thread(run_recall_auto_tune, body.floors, body.apply)
    return {"code": 0, "message": "success", "data": report}


@router.get("/settings/tuning/last")
async def get_last_tuning_report(
    admin: Dict[str, Any] = Depends(require_admin()),
):
    """最近一次自动调参报告 — 仅管理员"""
    from neurova.benchmark.recall_auto_tune import load_last_report

    return {"code": 0, "message": "success", "data": load_last_report() or {}}


def _retiredSectionOr404(section: str, valid_sections: set) -> None:
    from neurova.cognitive_layers.memory_layer.settings_config import (
        DEPRECATED_SETTING_SECTIONS,
    )

    if section in DEPRECATED_SETTING_SECTIONS:
        raise HTTPException(
            status_code=410,
            detail=f"配置分组已退役（无运行时消费方，HS-19 拒绝读写）: {section}",
        )
    if section not in valid_sections:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown section: {section}. Valid: {sorted(valid_sections)}"
        )


@router.get("/settings/{section}")
async def get_settings_section(
    section: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """获取某个分组的参数，如 /settings/temperature；退役分组显式 410。"""
    from neurova.cognitive_layers.memory_layer.settings_config import (
        get_memory_settings as _get,
        PARAM_SCHEMAS,
    )
    # 校验 section 存在（退役分组优先判 410，不与未知分组 404 混同）
    valid_sections = set(s.key.split(".")[0] for s in PARAM_SCHEMAS)
    _retiredSectionOr404(section, valid_sections)
    cfg = _get()
    return {
        "code": 0,
        "message": "success",
        "data": cfg.get_section(section),
    }


@router.put("/settings")
async def update_memory_settings(
    body: SettingsUpdateRequest,
    admin: Dict[str, Any] = Depends(require_admin()),
):
    """批量更新参数并持久化 — 仅管理员（全局配置）"""
    from neurova.cognitive_layers.memory_layer.settings_config import (
        DeprecatedSettingError,
        get_memory_settings as _get,
    )
    cfg = _get()
    try:
        updated = cfg.update_and_save(body.settings)
    except DeprecatedSettingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not updated:
        return {
            "code": 1,
            "message": "No valid settings were updated",
            "data": {"updated": []},
        }
    return {
        "code": 0,
        "message": f"Updated {len(updated)} setting(s)",
        "data": {"updated": updated},
    }


@router.put("/settings/reset")
async def reset_memory_settings(
    body: SettingsResetRequest = SettingsResetRequest(),
    admin: Dict[str, Any] = Depends(require_admin()),
):
    """重置参数（全部或指定 key）— 仅管理员（全局配置）"""
    from neurova.cognitive_layers.memory_layer.settings_config import (
        DeprecatedSettingError,
        get_memory_settings as _get,
    )
    cfg = _get()
    try:
        cfg.reset_and_save(body.keys)
    except DeprecatedSettingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "code": 0,
        "message": "Settings reset to defaults",
        "data": cfg.get_all(),
    }


@router.put("/settings/import")
async def import_memory_settings(
    body: SettingsImportRequest,
    admin: Dict[str, Any] = Depends(require_admin()),
):
    """导入配置 — 仅管理员（全局配置）"""
    from neurova.cognitive_layers.memory_layer.settings_config import (
        DeprecatedSettingError,
        get_memory_settings as _get,
    )
    cfg = _get()
    try:
        updated = cfg.update_and_save(body.settings)
    except DeprecatedSettingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "code": 0,
        "message": f"Imported {len(updated)} setting(s)",
        "data": {"imported": updated},
    }
