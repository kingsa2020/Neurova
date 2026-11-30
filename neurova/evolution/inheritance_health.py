# -*- coding: utf-8 -*-
"""D2 换代继承健康读数——provider/model 换代后「进化产物需在新基座下重验」的留痕。

（docs/04-plans/2026-11-30-continual-self-improvement-memory-gate-plan.md §3 D2）

设计要点：

- **零新判据零新自动行为**：标记只记录与读出。重评就是既有门禁机器照常
  跑一遍（bench_gate/holdout/门禁链）——标记的价值是让「这次过闸是在
  新模型下重验的」在台账与读面上可见、可追溯。
- **双段作用域键**：``tenantId:agentId``（tenantId 取 agent 属主租户解析的
  既有单源 ``core/tenant_scope.resolve_tenant``；无 tenant_id 落 "default"
  与身份缺省同源）。``consumeIfDue`` 校验调用侧租户段匹配，不匹配
  fail-closed 拒绝并留痕——跨租户消费即拒绝。
- **持久化**：走 ``dataLanding`` + 原子写惯例（tmp+os.replace），键=租户段
  键，10s 节流。落盘故障 fail-soft（warning 不抛——落盘故障不阻断进化主链）。
"""

import json
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

#: 标记文件落点（evolution 域数据根）。
_MARKER_FILE = "evolution/inheritance_pending.json"

#: 节流间隔秒（与 PersistedStateMixin 惯例同值）。
_THROTTLE_SECONDS = 10.0


def _landingPath() -> Path:
    from neurova.core.data_root import dataLanding

    return dataLanding(_MARKER_FILE)


def _nowIso() -> str:
    return datetime.now(UTC).isoformat()


class InheritanceHealthStore:
    """换代继承标记存储（键 = ``tenantId:agentId`` 双段作用域）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._lastSave = 0.0
        self._loadedPath: Optional[str] = None

    def _load(self) -> Dict[str, Dict[str, Any]]:
        """读盘（幂等缓存）。数据根变化（NEUROVA_DATA_DIR 切换）即重读——
        同进程多数据根形态下不拿旧账冒充新账。"""
        path = _landingPath()
        pathKey = str(path)
        if self._loadedPath == pathKey and self._cache is not None:
            return self._cache
        if not path.exists():
            self._cache = {}
            self._loadedPath = pathKey
            return self._cache
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._cache = {
                    str(k): v for k, v in data.items()
                    if isinstance(v, dict)
                }
            else:
                self._cache = {}
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("继承标记文件读取失败（按空账）: %s", exc)
            self._cache = {}
        self._loadedPath = pathKey
        return self._cache

    def markInheritancePending(self, tenantId: str, agentId: str,
                               fromModel: str, toModel: str) -> None:
        """换代挂点写入：provider/model 实际变更且该 agent 有进化产物后打标记。"""
        key = _scopeKey(tenantId, agentId)
        with self._lock:
            marks = self._load()
            marks[key] = {
                "agentId": str(agentId or ""),
                "tenantId": str(tenantId or ""),
                "fromModel": str(fromModel or ""),
                "toModel": str(toModel or ""),
                "markedAt": _nowIso(),
            }
            self._persistLocked()

    def consumeIfDue(self, tenantId: str, agentId: str
                     ) -> Optional[Dict[str, Any]]:
        """消费一次标记（换代重验开场调用）。

        校验调用侧租户段匹配；不匹配 fail-closed 拒绝并留痕（日志点名）。
        命中即清除标记（重评即消费——不重复消费）。
        """
        key = _scopeKey(tenantId, agentId)
        with self._lock:
            marks = self._load()
            mark = marks.get(key)
            if mark is None:
                return None
            if str(mark.get("tenantId") or "") != str(tenantId or ""):
                logger.warning(
                    "继承标记租户段不匹配，拒绝消费：标记租户=%r 调用租户=%r",
                    mark.get("tenantId"), tenantId,
                )
                return None
            del marks[key]
            self._persistLocked()
            return dict(mark)

    def pendingReadout(self, tenantId: str, agentId: str
                       ) -> Optional[Dict[str, Any]]:
        """读面：未消费的标记（无则 None）——AgentInfo 组装与治理面板用。"""
        with self._lock:
            mark = self._load().get(_scopeKey(tenantId, agentId))
            return dict(mark) if mark else None

    def _persistLocked(self) -> None:
        now = time.monotonic()
        if now - self._lastSave < _THROTTLE_SECONDS:
            return
        self._lastSave = now
        try:
            path = _landingPath()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(self._cache, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, path)
        except OSError as exc:
            logger.warning("继承标记落盘失败（不阻断进化主链）: %s", exc)


def hasEvolutionEvidence(agentId: str) -> bool:
    """D2 挂点前提：该 agent 有进化产物（D1 溯源非空）才打标记。

    检查 agent 技能库任一技能的 revisions 末条带 ``evolvedUnder``——
    「在哪个模型下进化过」是打标记的原料（D1 写入）。库读取失败按
    无证据（fail-soft，不因读面故障打假标记）。
    """
    try:
        from neurova.skills.library_service import agentLibrary

        svc = agentLibrary(str(agentId or ""))
        # list_skills 返回摘要 dict 列表（id/name/version…），取 id 再查详情
        for summary in (svc.list_skills() or []):
            skillId = summary.get("id") if isinstance(summary, dict) else summary
            if not skillId:
                continue
            info = svc.get_skill_info(skillId) or {}
            config = (info.get("manifest") or {}).get("config") or {}
            revisions = config.get("revisions") if isinstance(config, dict) else None
            if isinstance(revisions, list) and revisions:
                if isinstance(revisions[-1], dict) and revisions[-1].get("evolvedUnder"):
                    return True
        return False
    except Exception as exc:  # noqa: BLE001 - 读面故障按无证据（不阻断更新端点）
        logger.debug("进化证据检查失败（按无证据）: %s", exc)
        return False


def _scopeKey(tenantId: str, agentId: str) -> str:
    """双段作用域键（内嵌 tenantId 段——新增键一律带租户段，红线同款）。"""
    return f"{str(tenantId or '').strip() or 'default'}:{str(agentId or '').strip()}"


# 模块级单例（懒初始化，装配期取用）
_STORE: Optional[InheritanceHealthStore] = None
_STORE_LOCK = threading.Lock()


def getInheritanceHealthStore() -> InheritanceHealthStore:
    """单例（DCL 惯例；落盘故障不阻断，store 每次调用自愈重读）。"""
    global _STORE
    if _STORE is None:
        with _STORE_LOCK:
            if _STORE is None:
                _STORE = InheritanceHealthStore()
    return _STORE


def markInheritanceIfEvolved(tenantId: str, agentId: str, fromModel: str,
                             toModel: str) -> None:
    """D2 挂点一门面：实际变更 + 有进化产物才打标记（同名重发不打）。"""
    if not str(fromModel or "").strip() or not str(toModel or "").strip():
        return
    if str(fromModel) == str(toModel):
        return
    if not hasEvolutionEvidence(agentId):
        return
    markInheritancePending(tenantId, agentId, fromModel, toModel)


def markInheritancePending(tenantId: str, agentId: str, fromModel: str,
                           toModel: str) -> None:
    """模块级门面：打换代继承标记（参数序与 store 方法一致：租户段在前）。"""
    getInheritanceHealthStore().markInheritancePending(
        tenantId, agentId, fromModel, toModel)


def consumeIfDue(tenantId: str, agentId: str) -> Optional[Dict[str, Any]]:
    """模块级门面：消费换代继承标记（跨租户 fail-closed）。"""
    return getInheritanceHealthStore().consumeIfDue(tenantId, agentId)


def pendingReadout(tenantId: str, agentId: str) -> Optional[Dict[str, Any]]:
    """模块级门面：读未消费标记（读面双读面之一）。"""
    return getInheritanceHealthStore().pendingReadout(tenantId, agentId)