"""
SessionRepository 统一接口（Deep Module）

将多套会话存储统一到 ABC 后面：
- ~~_CHAT_SESSIONS（console.py 内存字典 + data/console_sessions.json）~~ — 已删除 (D1/ADR 0008 候选 #1, S1 修复副产品)
- SessionManager（neurova/session_manager.py 文件层）— 已实现 SessionRepository (ADR 0008 落地)
- SessionSyncManager（neurova/sync/session_sync_manager.py 纯内存）— 部分接入 (S2 `register_or_create_session` 落地,SessionSyncManager 不实现 SessionRepository ABC:其核心 API `broadcast_event`/`register_or_create_session` 与 ABC CRUD 契约语义不匹配,完整 ABC 包裹会丢失广播语义 → 候选 #5 永久 deferred,详见 ADR 0008)
- agent.conversation_history（裸 list 属性）— 待封装 (D3/候选 #6)
- ~~SQLite sessions/session_messages（孤儿表）~~ — 已删除 (D4/候选 #4): `scripts/legacy/memory_seed/init_db.py:76-79` 标注三张孤儿表 (sessions / session_messages / session_context_snapshots) 已删除,会话持久化由 SessionManager 文件层负责

每个 adapter 实现此接口，调用方通过 get_session_repository() 获取实例。

设计决策详见 ADR-0008:
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from threading import Lock
from typing import Any, Dict, List, Optional


def _parseMessageTimestamp(rawValue: Any) -> Optional[datetime]:
    """把消息时间戳归一为 UTC datetime；空值/不可解析返回 None。

    统一带时区后比较，避免 naive 与 aware 时间戳混用时 max-min 抛 TypeError。
    """
    raw = str(rawValue or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def messageActivitySummary(messages: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
    """从消息列表派生活动口径（B7 单一事实源）。

    - activity_dates：消息时间戳前缀 YYYY-MM-DD 的去重升序日期；
    - first_message_at / last_message_at：归一 UTC 的最早/最晚消息时刻；
    - message_span_seconds：最早→最晚跨度秒数（无消息/不足两条为 0）。
    """
    dates = set()
    earliest: Optional[datetime] = None
    latest: Optional[datetime] = None
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        raw = str(m.get("timestamp") or "").strip()
        if not raw:
            continue
        if len(raw) >= 10:
            day = raw[:10]
            if day[:4].isdigit() and day[4] == "-":
                dates.add(day)
        parsed = _parseMessageTimestamp(raw)
        if parsed is None:
            continue
        if earliest is None or parsed < earliest:
            earliest = parsed
        if latest is None or parsed > latest:
            latest = parsed
    span = int((latest - earliest).total_seconds()) if earliest is not None and latest is not None else 0
    return {
        "activity_dates": sorted(dates),
        "first_message_at": earliest.isoformat() if earliest is not None else "",
        "last_message_at": latest.isoformat() if latest is not None else "",
        "message_span_seconds": max(0, span),
    }


def mergeMessageActivitySummaries(*summaries: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """合并多份活动摘要（跨日期文件聚合），输出同 messageActivitySummary 契约。"""
    dates = set()
    earliest: Optional[datetime] = None
    latest: Optional[datetime] = None
    for item in summaries:
        if not isinstance(item, dict):
            continue
        for day in item.get("activity_dates") or []:
            if day:
                dates.add(str(day))
        for value in (item.get("first_message_at"), item.get("last_message_at")):
            parsed = _parseMessageTimestamp(value)
            if parsed is None:
                continue
            if earliest is None or parsed < earliest:
                earliest = parsed
            if latest is None or parsed > latest:
                latest = parsed
    span = int((latest - earliest).total_seconds()) if earliest is not None and latest is not None else 0
    return {
        "activity_dates": sorted(dates),
        "first_message_at": earliest.isoformat() if earliest is not None else "",
        "last_message_at": latest.isoformat() if latest is not None else "",
        "message_span_seconds": max(0, span),
    }


def resolveStoredSessionOwner(rawOwner: Any) -> str:
    """把磁盘属主归一为当前可见性事实。

    显式携带 `session_owner_id` 键，避免空值回落到当前请求身份；空属主直达
    `post_chat_pipeline` 的主管理员解析。管理员查询失败时诚实返回空串，由
    各读侧 fail-closed，绝不把空串继续解释成共享。
    """
    from neurova.post_chat_pipeline import resolveSessionOwner

    return resolveSessionOwner({"session_owner_id": str(rawOwner or "")})


class SessionRepository(ABC):
    """会话存储统一接口。

    所有会话存储 adapter 必须实现此接口。
    调用方通过 get_session_repository() 获取实例，不直接依赖具体实现。

    接口契约：
    - create_session 返回字符串 session_id（唯一）
    - save_message 接受单条消息（不要求 user+assistant 配对）
    - get_history 返回 List[Dict]，每条 dict 至少含 role/content/timestamp
    - list_sessions 返回会话摘要列表，按 created_at 倒序
    - delete_session 删除该 session_id 的所有日期文件
    - rename_session 修改 title 字段（写入所有日期文件）
    - get_session 返回单会话记录（文件 adapter 为 SessionRecord，含 messages 字段）
    """

    @abstractmethod
    def create_session(self, agent_id: str, user_id: str = "", title: str = "") -> str:
        """创建新会话，返回 session_id。"""

    @abstractmethod
    def save_message(
        self,
        agent_id: str,
        session_id: str,
        role: str,
        content: str,
        metadata: Optional[Dict] = None,
        *,
        user_id: str = "",
    ) -> bool:
        """保存单条消息到会话。

        `user_id` 是关键字参数。生产代码必须显式声明；显式空串只表示磁盘
        无属主历史，读侧会统一归主管理员，不再按共享会话放行。默认值只为
        兼容既有测试夹具而存在，由
        `tests/unit/session/test_session_writer_declares_owner.py` 的源码守卫
        钉住生产调用点。
        """

    @abstractmethod
    def get_history(self, agent_id: str, session_id: str, max_messages: int = 0) -> List[Dict]:
        """获取会话历史消息。max_messages=0 表示全部。"""

    @abstractmethod
    def list_sessions(self, agent_id: str = "", user_id: str = "") -> List[Dict]:
        """列出会话（按 agent_id/user_id 过滤），返回摘要列表。"""

    def list_session_activity(self, agent_id: str = "", user_id: str = "") -> List[Dict[str, Any]]:
        """列出每会话消息活动摘要（B7）：activity_dates + message_span_seconds。

        默认实现经 list_sessions + get_history 计算（兼容无索引仓库/测试替身）；
        文件层 SessionManager 覆盖为读 sidecar 索引（零会话文件解析）。
        """
        rows: List[Dict[str, Any]] = []
        for summary in self.list_sessions(agent_id=agent_id, user_id=user_id):
            aid = str(agent_id or summary.get("agent_id") or "")
            sid = str(summary.get("session_id") or summary.get("id") or "")
            if not sid:
                continue
            try:
                messages = list(self.get_history(aid, sid) or [])
            except Exception:
                messages = []
            activity = messageActivitySummary(messages)
            rows.append({
                "agent_id": aid,
                "session_id": sid,
                "activity_dates": activity["activity_dates"],
                "message_span_seconds": activity["message_span_seconds"],
            })
        return rows

    def count_sessions(self, agent_id: str = "", user_id: str = "") -> int:
        """会话总数。默认退回 list_sessions 计数；实现方可提供零解析快路径。"""
        return len(self.list_sessions(agent_id=agent_id, user_id=user_id))

    @abstractmethod
    def delete_session(self, agent_id: str, session_id: str) -> bool:
        """删除会话（所有日期文件）。"""

    @abstractmethod
    def rename_session(self, agent_id: str, session_id: str, title: str) -> bool:
        """重命名会话标题。"""

    @abstractmethod
    def get_session(self, agent_id: str, session_id: str) -> Optional[Any]:
        """获取单个会话记录（文件 adapter 返回 SessionRecord，含 messages 字段）。"""

    @abstractmethod
    def archive_session(self, agent_id: str, session_id: str) -> bool:
        """存档会话：从历史会话列表隐藏，可随时恢复（不删数据）。"""

    @abstractmethod
    def unarchive_session(self, agent_id: str, session_id: str) -> bool:
        """恢复存档会话为正常会话。"""

    @abstractmethod
    def list_archived_sessions(self, agent_id: str = "", user_id: str = "") -> List[Dict]:
        """列出存档会话（过滤规则与 list_sessions 一致），返回摘要列表。"""

    @abstractmethod
    def delete_round(self, agent_id: str, session_id: str, timestamp: str) -> List[Dict]:
        """删除一轮对话（user 消息 + 相邻 assistant 回复），返回被删消息列表。

        轮次定位键：msg.timestamp 或 msg.metadata.client_timestamp。
        未找到返回空列表。供 chat 页"编辑最后一条用户消息（删旧轮+重发）"
        与"删除一轮记录"使用。
        """

    @abstractmethod
    def update_message_metadata(
        self,
        agent_id: str,
        session_id: str,
        timestamp: str,
        metadata_patch: Dict,
        role: Optional[str] = None,
    ) -> bool:
        """按时间戳（+可选 role）定位单条消息并合并 metadata 补丁。

        供点赞/点踩反馈持久化（role="assistant"）使用。未找到返回 False。
        """

    @abstractmethod
    def get_round(self, agent_id: str, session_id: str, timestamp: str) -> Optional[Dict]:
        """按轮次定位键读取一轮对话（{"user": msg|None, "assistant": msg|None}）。

        供反馈质量闭环读取该轮内容（定位对应记忆）使用。未找到返回 None。
        """

    def set_session_pinned(self, agent_id: str, session_id: str, pinned: bool) -> bool:
        """置顶/取消置顶会话（非抽象默认实现：返回 False 表示不支持）。

        允许传 pinned=True/False 的调用方在老实现上优雅降级。
        """
        return False

    def set_sessions_sort_order(self, agent_id: str, ordered_ids: List[str]) -> bool:
        """按用户拖拽顺序持久化会话排序（非抽象默认实现：返回 False 表示不支持）。

        ordered_ids 为完整有序 session_id 列表；实现方应把 sort_order 写入
        会话文件，list_sessions 按 sort_order 升序稳定排序。
        """
        return False

    # ── B-9（台账 2026-09-11）：反馈聚合接口 ─────────────────────────

    def get_feedback_counts(self, agent_id: str, session_id: str) -> Dict:
        """单会话点赞/点踩聚合（非抽象默认实现：经 get_history 全量聚合）。

        实现方可用索引/缓存覆盖（SessionManager 走 sidecar 索引）。

        Returns:
            {"like": int, "dislike": int,
             "items": [{"session_id", "timestamp", "content"(≤100), "feedback"}]}
            （items 为最近 ≤20 条，按落盘顺序）
        """
        like = 0
        dislike = 0
        items: List[Dict] = []
        for m in self.get_history(agent_id=agent_id, session_id=session_id, max_messages=0):
            if not isinstance(m, dict) or m.get("role") != "assistant":
                continue
            fb = (m.get("metadata") or {}).get("feedback")
            if fb not in ("like", "dislike"):
                continue
            if fb == "like":
                like += 1
            else:
                dislike += 1
            items.append(
                {
                    "session_id": session_id,
                    "timestamp": m.get("timestamp", ""),
                    "content": (m.get("content") or "")[:100],
                    "feedback": fb,
                }
            )
        return {"like": like, "dislike": dislike, "items": items[-20:]}

    def get_feedback_aggregate(self, agent_id: str = "", user_id: str = "", limit: int = 50) -> Dict:
        """跨会话反馈聚合（console /chat/feedback/stats 数据源）。

        默认实现：list_sessions 前 limit 个（排序与列表契约一致）逐会话
        get_feedback_counts 后合并；实现方各环节均可被索引化覆盖。
        """
        sessions = self.list_sessions(agent_id=agent_id, user_id=user_id)[:limit]
        like = 0
        dislike = 0
        recent: List[Dict] = []
        for s in sessions:
            sid = s.get("session_id") or s.get("id", "")
            if not sid:
                continue
            try:
                counts = self.get_feedback_counts(
                    agent_id=agent_id or s.get("agent_id", ""), session_id=sid
                )
            except Exception:
                continue
            like += counts.get("like", 0)
            dislike += counts.get("dislike", 0)
            recent.extend(counts.get("items", []))
        recent.sort(key=lambda r: r.get("timestamp", ""), reverse=True)
        return {
            "like": like,
            "dislike": dislike,
            "recent": recent[:20],
            "sessions_scanned": len(sessions),
        }


# ── 工厂函数（单例） ──────────────────────────────────────

_repository_instance: Optional[SessionRepository] = None
_repository_lock = Lock()


def get_session_repository() -> SessionRepository:
    """获取 SessionRepository 单例实例。

    当前返回 SessionManager（等价于 FileSessionRepository）。
    未来可切换为 MemorySessionRepository / SqliteSessionRepository。
    """
    global _repository_instance
    if _repository_instance is None:
        with _repository_lock:
            if _repository_instance is None:
                # 经 session_manager 的访问器取单例：测试/运维对该访问器的
                # monkeypatch 缝保持有效（E-24 统一入口，不再直连 SessionManager 构造）。
                from neurova.session_manager import get_session_manager

                _repository_instance = get_session_manager()
    return _repository_instance


def reset_session_repository() -> None:
    """重置单例（主要用于测试）。"""
    global _repository_instance
    with _repository_lock:
        _repository_instance = None
