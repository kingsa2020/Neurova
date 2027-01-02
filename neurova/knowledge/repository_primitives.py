# -*- coding: utf-8 -*-
"""知识条目仓库的纯函数原语：标题归一、块视图、来源证据与地理距离。"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any, Dict, List


def _norm_title(title: str) -> str:
    """冲突检测的 subject 归一化：大小写/首尾空白不敏感。"""
    return (title or "").strip().lower()


def _chunk_hit(item: Dict[str, Any], chunk_index: int, score: float) -> Dict[str, Any]:
    """按块序号取块命中明细（content 实时从 content 切片，不存正文副本）。"""
    chunks = item.get("chunks") or []
    parent_index = None
    if 0 <= chunk_index < len(chunks):
        ch = chunks[chunk_index]
        content = ch.get("content", "")
        if not content and item.get("content"):
            content = item["content"][ch.get("char_start", 0) : ch.get("char_end", 0)]
        parent_index = ch.get("parent_index")
    else:
        content = ""
    hit = {"chunk_index": chunk_index, "content": content, "score": score}
    if parent_index is not None:
        hit["parent_index"] = parent_index
    return hit


def parent_context_text(item: Dict[str, Any], parent_index: int) -> str:
    """父块上下文（P1#6 + 下批①rebuildParentContent lite）：原文为底 + 已编辑子块叠加。

    - 只叠加 revision>0 的子块——未编辑子块原文天然含于父底，拼接反造成
      子块 overlap 窗口的重复；
    - 互叠的编辑区间并成冲突组：组内最高 revision 为 winner 区间替换生效，
      loser 文本尾部追加（信息不静默丢，latest-wins/loser-appended 语义）；
    - 无任何编辑 → 与旧版逐字节一致（零回归）。
    """
    parent = next(
        (p for p in (item.get("parents") or []) if p.get("index") == parent_index), None
    )
    if parent is None:
        return ""
    full = item.get("content") or ""
    base = str(parent.get("content") or "") or full[
        parent.get("char_start", 0) : parent.get("char_end", 0)
    ]
    base_start = int(parent.get("char_start", 0))
    edits = [
        c
        for c in (item.get("chunks") or [])
        if c.get("parent_index") == parent_index
        and int(c.get("revision", 0) or 0) > 0
        and c.get("content")
    ]
    if not edits:
        return base

    ordered = sorted(
        edits, key=lambda e: (int(e.get("char_start", 0)), -int(e.get("revision", 0) or 0))
    )
    out: List[str] = []
    tails: List[str] = []
    pos = base_start
    i = 0
    while i < len(ordered):
        first = ordered[i]
        group = [first]
        g_end = int(first.get("char_end", 0))
        j = i + 1
        while j < len(ordered) and int(ordered[j].get("char_start", 0)) <= g_end:
            group.append(ordered[j])
            g_end = max(g_end, int(ordered[j].get("char_end", 0)))
            j += 1
        winner = max(group, key=lambda g: int(g.get("revision", 0) or 0))
        ws = max(int(winner.get("char_start", 0)), pos)
        if ws - pos > 0:
            out.append(base[pos - base_start : ws - base_start])
        out.append(str(winner.get("content") or ""))
        for loser in sorted(group, key=lambda g: int(g.get("revision", 0) or 0)):
            if loser is not winner:
                tails.append(str(loser.get("content") or ""))
        pos = g_end
        i = j
    if pos - base_start < len(base):
        out.append(base[max(0, pos - base_start) :])
    result = "".join(out)
    if tails:
        result += "\n" + "\n".join(tails)
    return result


def _substring_chunk_hits(item: Dict[str, Any], q_lower: str) -> List[Dict[str, Any]]:
    """substring 兜底的块定位：返回首个包含查询词的块（整篇模式返回 []）。"""
    if not q_lower:
        return []
    for ch in item.get("chunks") or []:
        content = ch.get("content", "")
        if not content and item.get("content"):
            content = item["content"][ch.get("char_start", 0) : ch.get("char_end", 0)]
        if q_lower in content.lower():
            return [
                {
                    "chunk_index": ch.get("index", 0),
                    "content": content,
                    "score": 0.0,
                }
            ]
    return []


def _sourcePathIsStable(source_path: str) -> bool:
    """同源更新只认真实路径/URL 锚点，裸文件名不算。

    上传端点只拿得到 filename（同名不同文无法区分）；把它当 source_path 会让
    后导入的同名文件凭"钟更晚"覆盖先导入的正文。真实路径/URL/渠道消息号
    （wecom:room:msg）才具备稳定身份。
    """
    p = str(source_path or "")
    return p.startswith(("http://", "https://")) or "/" in p or "\\" in p or ":" in p


def _contentFingerprint(tenantId: str, content: str) -> str:
    """精确去重键：租户 + 规范化正文；空白差异不算不同文档。"""
    normalized = unicodedata.normalize("NFKC", str(content or ""))
    normalized = re.sub(r"\s+", " ", normalized).strip().casefold()
    seed = "%s|%s" % (str(tenantId or "default"), normalized)
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def _sourceEvidence(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "source": str(item.get("source") or ""),
        "source_type": str(item.get("source_type") or ""),
        "source_path": str(item.get("source_path") or ""),
        "ingest_time": str(item.get("ingest_time") or ""),
    }


def _haversineKm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    import math

    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(a))
