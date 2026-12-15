"""记忆世代链读取（T1 supersedes 链读路径化）。

记忆双过程研究（arXiv:2606.09483）的 supersedes 双向链证明：隐式个性化查询大量依赖
"沿链恢复信念演化弧线"（其 LongMemEval 知识更新子集上，答对查询 78% 触碰
supersedes 指针，答错仅 31%）。本仓的取代语义此前**只写不读**——三处写点
各自落了指针，但 recall 排除 FORGOTTEN 行后，链永远沉在 metadata 审计里：

- S16 世代失效：旧行 ``metadata.memoryDiscipline = {status: "superseded",
  supersededBy, supersededAt, supersededBasis}``（memory_discipline.py）；
- 导入声明取代：旧行 ``metadata.superseded_by_ingest = <新行 id>``
  （manager._retireSuperseded）；
- 睡眠合并：产物行 ``metadata.merged_from = [源 id...]``（sleep_writeback）。

本模块是这三类指针的**唯一读取口**（教义第 6 条：不另立第四种取代语义，
也不在消费方各写一遍解析）。方向约定：边一律从旧代指向新代——

- ``superseded_by``：旧代 --被谁修订--> 新代（带 basis/at 依据）；
- ``merged_into``：源 --被合并进--> 产物。

读取是纯只读遍历：正向沿行自身指针、反向靠一次有界全量扫描建反向索引；
所有行都来自请求作用域（``get_all_memories(scoped=True)`` / ``get_memory``），
跨作用域指针（悬空/越权）不产出幽灵节点——fail-closed。
"""

from __future__ import annotations

from collections import deque
from difflib import unified_diff
from typing import Any, Dict, List, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

#: 链遍历深度上限（跳数；端点查询参 ge=1，模块侧再夹一遍）
LINEAGE_MAX_DEPTH = 5

#: 节点内容预览长度（链读面是审计视图，不整段吐原文）
LINEAGE_CONTENT_PREVIEW_CHARS = 200

#: 边关系闭集
REL_SUPERSEDED_BY = "superseded_by"  # 旧代 --被修订--> 新代
REL_MERGED_INTO = "merged_into"      # 源 --被合并进--> 产物


def _supersedeTargetOf(row: Dict[str, Any]) -> Optional[str]:
    """旧行自身携带的"被谁取代"指针（S16 与导入两个写点，取法单点）。"""
    meta = row.get("metadata") or {}
    disc = meta.get("memoryDiscipline")
    target = ""
    if isinstance(disc, dict):
        target = str(disc.get("supersededBy") or "")
    if not target:
        target = str(meta.get("superseded_by_ingest") or "")
    target = target.strip()
    return target or None


def _supersedeBasisOf(row: Dict[str, Any]) -> Tuple[str, str]:
    """旧行的修订依据与时刻（仅 S16 写点携带；导入取代无依据，如实为空）。"""
    meta = row.get("metadata") or {}
    disc = meta.get("memoryDiscipline")
    if isinstance(disc, dict):
        return (
            str(disc.get("supersededBasis") or ""),
            str(disc.get("supersededAt") or ""),
        )
    return "", ""


def _mergedSourcesOf(row: Dict[str, Any]) -> List[str]:
    """产物行合并吸收的源 id 列表（睡眠写回写点）。"""
    meta = row.get("metadata") or {}
    sources = meta.get("merged_from") or []
    if not isinstance(sources, (list, tuple)):
        return []
    out: List[str] = []
    for sid in sources:
        sid = str(sid or "").strip()
        if sid and sid not in out:
            out.append(sid)
    return out


def _preview(text: Any) -> str:
    content = str(text or "")
    if len(content) <= LINEAGE_CONTENT_PREVIEW_CHARS:
        return content
    return content[:LINEAGE_CONTENT_PREVIEW_CHARS] + "…"


def _nodeFromRow(row: Optional[Dict[str, Any]], rowId: str, isRoot: bool) -> Dict[str, Any]:
    """行 → 链节点（行缺席＝指针悬空，不产出节点，见 memoryLineage 主流程）。"""
    return {
        "id": rowId,
        "content": _preview((row or {}).get("content")),
        "lifecycle_stage": str((row or {}).get("lifecycle_stage") or ""),
        "created_at": str((row or {}).get("created_at") or ""),
        "is_root": isRoot,
    }


def memoryLineage(
    manager: Any,
    memory_id: str,
    *,
    max_depth: int = LINEAGE_MAX_DEPTH,
    chat_scope: str = "direct",
    agent_wide: bool = False,
) -> Optional[Dict[str, Any]]:
    """从任一代出发读出完整世代链（双向 BFS，深度有界）。

    Args:
        manager: MemoryManager（作用域由请求上下文决定；跨作用域行读不到）。
        memory_id: 起点记忆 id（可为链上任意一代，不要求活跃）。
        max_depth: 跳数上限（>=1；1＝只看相邻一代）。
        chat_scope: 本轮聊天作用域，判据复用 collaboration.memory_scope。
        agent_wide: 管理口径（admin 显式管理通道）——起点与链遍历按 agent
            全量（get_memory agent_wide=True / get_all_memories scoped=False），
            聊天作用域过滤照常（房间隔离与用户域隔离正交，不因管理口径放宽）。

    Returns:
        ``{"root_id", "max_depth", "nodes", "edges"}``；起点不存在/越权
        （get_memory 视同不存在）或聊天作用域不可见返回 None。边方向一律
        旧代 → 新代。

    纯只读：不写行、不改温度（行数据来自 get_all_memories 快照，
    不走 get_memory 的 touch 语义）。
    """
    from neurova.collaboration.memory_scope import (
        filter_memories_by_scope,
        isExplicitScope,
    )

    if manager is None or not memory_id or not isExplicitScope(chat_scope):
        return None
    hops = max(1, int(max_depth))
    root = manager.get_memory(str(memory_id), agent_wide=agent_wide)
    if not isinstance(root, dict) or not root.get("id"):
        return None
    if not filter_memories_by_scope([root], explicit_scope=chat_scope):
        return None
    root_id = str(root["id"])

    # 一次有界全量扫描（含 FORGOTTEN——链上旧代多已退役），同时建出正向/
    # 反向邻接：newerOf[旧] = [边]、olderOf[新] = [边]。管理口径扫 agent
    # 全量（scoped=False），常规口径按请求作用域（scoped=True）。
    byId: Dict[str, Dict[str, Any]] = {}
    newerOf: Dict[str, List[Tuple[str, str, str, str]]] = {}
    olderOf: Dict[str, List[Tuple[str, str, str, str]]] = {}
    visible_rows = filter_memories_by_scope(
        manager.get_all_memories(scoped=not agent_wide) or [], explicit_scope=chat_scope
    )
    for row in visible_rows:
        if not isinstance(row, dict):
            continue
        rowId = str(row.get("id") or "")
        if not rowId:
            continue
        byId[rowId] = row
        target = _supersedeTargetOf(row)
        if target and target != rowId:
            basis, at = _supersedeBasisOf(row)
            newerOf.setdefault(rowId, []).append((target, REL_SUPERSEDED_BY, basis, at))
            olderOf.setdefault(target, []).append((rowId, REL_SUPERSEDED_BY, basis, at))
        for sid in _mergedSourcesOf(row):
            newerOf.setdefault(sid, []).append((rowId, REL_MERGED_INTO, "", ""))
            olderOf.setdefault(rowId, []).append((sid, REL_MERGED_INTO, "", ""))

    nodes: Dict[str, Dict[str, Any]] = {
        root_id: _nodeFromRow(byId.get(root_id), root_id, isRoot=True)
    }
    edges: List[Dict[str, Any]] = []
    seenEdges: set = set()
    visited = {root_id}
    queue: deque = deque([(root_id, 0)])
    while queue:
        rowId, depth = queue.popleft()
        if depth >= hops:
            continue
        # 出边（我是旧代，指向新代）+ 入边（我是新代，来自旧代）——同一条边
        # 从两端各看一次时用 seenEdges 去重。
        halfEdges: List[Tuple[str, str, str, str, str]] = []
        for target, relation, basis, at in newerOf.get(rowId, []):
            halfEdges.append((rowId, target, relation, basis, at))
        for older, relation, basis, at in olderOf.get(rowId, []):
            halfEdges.append((older, rowId, relation, basis, at))
        for src, dst, relation, basis, at in halfEdges:
            # 悬空/越权指针：目标不在本作用域快照里 → 不产幽灵节点与半截边
            if src not in byId or dst not in byId:
                continue
            key = (src, dst, relation)
            if key in seenEdges:
                continue
            seenEdges.add(key)
            edges.append(
                {
                    "from": src,
                    "to": dst,
                    "relation": relation,
                    "basis": basis,
                    "at": at,
                }
            )
            for neighbor in (src, dst):
                if neighbor not in visited:
                    visited.add(neighbor)
                    nodes[neighbor] = _nodeFromRow(
                        byId.get(neighbor), neighbor, isRoot=False
                    )
                    queue.append((neighbor, depth + 1))

    # T2 溯源接线（2026-12-15）：每个链节点挂最近若干条来源记录（写入来源 +
    # 改写前原文）。读口只有本处一个；作用域三键过滤在 `provenanceRecordsFor`
    # 内 fail-closed（M-25 允许自定义 id 跨作用域重号，只按 id 读会串域）。
    provenanceFor = getattr(manager, "provenanceRecordsFor", None)
    if callable(provenanceFor):
        for nodeId, node in nodes.items():
            row = byId.get(nodeId) or (root if nodeId == root_id else None)
            if isinstance(row, dict):
                node["provenance"] = provenanceFor(row)

    logger.debug(
        "世代链读取: root=%s nodes=%s edges=%s hops<=%s", root_id, len(nodes), len(edges), hops
    )
    return {
        "root_id": root_id,
        "max_depth": hops,
        "nodes": list(nodes.values()),
        "edges": edges,
    }


def _snapshotBelongsToRow(version: Any, row: Dict[str, Any]) -> bool:
    """版本快照必须能证明属于当前可见世代行。

    进程级版本控制器会被多 agent 复用，而各库业务 id 可能重号。只有显式
    四元作用域完整且一致才可用；旧快照没有作用域时无法证明归属，一律
    回退本域持久行，不能仅凭正文撞同或 memory_id 可见就外吐版本正文/版本号。
    """
    from neurova.collaboration.memory_scope import memory_scope

    metadata = getattr(version, "metadata", None)
    if not isinstance(metadata, dict):
        return False
    scope_keys = ("agent_id", "neuser_id", "user_id", "chat_scope")
    declared = [key for key in scope_keys if key in metadata]
    if not declared:
        return False
    if len(declared) != len(scope_keys):
        return False
    expected = (
        row.get("agent_id"),
        row.get("neuser_id"),
        row.get("user_id"),
        memory_scope(row),
    )
    return all(
        str(metadata.get(key) or "") == str(value or "")
        for key, value in zip(scope_keys, expected)
    )


def _versionSnapshot(
    history: List[Any], *, before: bool, row: Dict[str, Any]
) -> Optional[Any]:
    """取旧代最后/新代最早且属于本域的完整正文快照。"""
    ordered = iter(history) if before else reversed(history)
    for version in ordered:
        if _snapshotBelongsToRow(version, row) and isinstance(
            getattr(version, "content", None), str
        ):
            return version
    return None


def _visibleRows(manager: Any, chat_scope: str, agent_wide: bool = False) -> Dict[str, Dict[str, Any]]:
    """给已可见链补完整正文，仍走 MemoryManager 作用域与聊天作用域单源。

    agent_wide（管理通道）时枚举 agent 全量——diff 的正文补全与链遍历同口径，
    否则管理通道读出的边拿不到正文（可见行集合比链窄，diff 恒 None）。
    """
    from neurova.collaboration.memory_scope import filter_memories_by_scope

    if hasattr(manager, "scopedMemoryObjects") and not agent_wide:
        rows = []
        for memory in manager.scopedMemoryObjects() or []:
            rows.append(memory if isinstance(memory, dict) else memory.to_dict())
    else:
        rows = manager.get_all_memories(scoped=not agent_wide) or []
    return {
        str(row.get("id") or ""): row
        for row in filter_memories_by_scope(rows, explicit_scope=chat_scope)
        if row.get("id")
    }


def addLineageDiffs(
    manager: Any,
    result: Dict[str, Any],
    version_control: Optional[Any] = None,
    *,
    chat_scope: str = "direct",
    agent_wide: bool = False,
) -> Dict[str, Any]:
    """给已通过可见性闸口的每条边补完整正文 diff。

    ``memory_versions`` 是版本正文首选（必须通过四元作用域校验）；没有可用
    快照时使用 ``memories`` 中对应世代行的持久正文。两者都无正文才返回
    ``diff=None``。版本号缺失时明确置 ``None`` 并标 ``memory_row``，不把活
    记忆行伪装成历史版本。
    """
    edges = result.get("edges") or []
    if not edges:
        return result
    rows = _visibleRows(manager, chat_scope, agent_wide=agent_wide)
    visible_ids = set(rows)
    edge_ids = {
        str(edge.get(key) or "")
        for edge in edges
        for key in ("from", "to")
    }
    histories = {}
    if version_control is not None:
        for memory_id in edge_ids & visible_ids:
            histories[memory_id] = version_control.get_version_history(
                memory_id, limit=None
            )

    for edge in edges:
        src, dst = str(edge.get("from") or ""), str(edge.get("to") or "")
        # 双闸：即使调用方绕过端点，也不能给不可见节点展开版本正文。
        if src not in visible_ids or dst not in visible_ids:
            edge["diff"] = None
            continue
        before_version = _versionSnapshot(
            histories.get(src, []), before=True, row=rows[src]
        )
        after_version = _versionSnapshot(
            histories.get(dst, []), before=False, row=rows[dst]
        )
        before = (
            before_version.content
            if before_version is not None
            else rows[src].get("content")
        )
        after = (
            after_version.content
            if after_version is not None
            else rows[dst].get("content")
        )
        if not isinstance(before, str) or not isinstance(after, str):
            edge["diff"] = None
            continue
        edge["diff"] = {
            "before": before,
            "after": after,
            "text_diff": "\n".join(
                unified_diff(
                    before.splitlines(),
                    after.splitlines(),
                    fromfile="before",
                    tofile="after",
                    lineterm="",
                )
            ),
            "before_version_id": (
                before_version.version_id if before_version is not None else None
            ),
            "after_version_id": (
                after_version.version_id if after_version is not None else None
            ),
            "before_source": (
                "memory_versions" if before_version is not None else "memory_row"
            ),
            "after_source": (
                "memory_versions" if after_version is not None else "memory_row"
            ),
        }
    return result
