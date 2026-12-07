"""MemoryManager 请求作用域与可见性领域。"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, List, Optional, Tuple

from neurova.core.logger import get_logger

from neurova.cognitive_layers.memory_layer.manager_compat import resolveManagerSymbol

logger = get_logger(__name__)
_scope_var: ContextVar = ContextVar("memory_isolation_scope", default=None)
_tenant_var: ContextVar = ContextVar("memory_tenant_scope", default=None)


def memoryRequestTenant() -> str:
    """当前请求租户（ContextVar）；未设置回 default。"""
    return str(_tenant_var.get() or "default")


def clear_memory_request_scope() -> None:
    """模块级复位：请求作用域 ContextVar 归未设置态（default=None）。

    同步上下文（pytest 单线程/长寿命线程）中 ContextVar 值跨测试/跨任务
    存活——显式设置过作用域的调用方用完必须归还。见 MemoryManager.clear_request_scope。
    """
    resolveManagerSymbol(globals(), "_tenant_var").set(None)
    resolveManagerSymbol(globals(), "_scope_var").set(None)


class MemoryScopeMixin:
    def memoryScope(self) -> Tuple[str, str]:
        """当前生效的 `(neuser_id, user_id)` 两层作用域。

        给正文盖章的一方（认知引擎 flush 节点时）取这一处，不要自己去读 ContextVar
        也不要自带默认值——作用域口径只在这里。agent 层由实例自身承担，不在返回值里。
        """
        return self._eff_neuser_id(), self._eff_user_id()

    def set_request_scope(self, neuser_id: Optional[str] = None,
                          user_id: Optional[str] = None,
                          tenantId: Optional[str] = None) -> None:
        """为当前请求上下文设置隔离作用域 (neuser_id, user_id)。

        通过 ContextVar 实现: 值绑定在当前请求的任务/线程上下文中,
        不修改本共享单例的任何状态, 并发请求互不污染。
        每次调用都完整重设两层 —— 缺省层回到实例默认值, 不继承
        上下文中的旧值 (每个请求应显式声明完整作用域)。
        """
        resolveManagerSymbol(globals(), "_scope_var").set((neuser_id or self._neuser_id, user_id or self._user_id))
        if tenantId is not None:
            resolveManagerSymbol(globals(), "_tenant_var").set(str(tenantId or ""))

    def clear_request_scope(self) -> None:
        """归还未设置态（ContextVar 回到 default=None，作用域回落实例默认）。

        set_request_scope 的值在同步测试/长寿命线程上下文中不会自动销毁
        （"随请求上下文销毁"仅对异步任务成立）——显式设置作用域的调用方
        （测试/后台任务）用完后必须归还，否则同上下文的后续写入/读取
        全部落在被污染的作用域上。
        """
        resolveManagerSymbol(globals(), "_tenant_var").set(None)
        resolveManagerSymbol(globals(), "_scope_var").set(None)

    @contextmanager
    def request_scope(self, neuser_id: Optional[str] = None, user_id: Optional[str] = None,
                      tenantId: Optional[str] = None):
        """with 块内以指定作用域操作记忆, 退出后恢复原作用域。"""
        token = resolveManagerSymbol(globals(), "_scope_var").set((neuser_id or self._neuser_id, user_id or self._user_id))
        tenantToken = resolveManagerSymbol(globals(), "_tenant_var").set(str(tenantId or "") or None)
        try:
            yield self
        finally:
            resolveManagerSymbol(globals(), "_tenant_var").reset(tenantToken)
            resolveManagerSymbol(globals(), "_scope_var").reset(token)

    def _eff_neuser_id(self) -> str:
        scope = resolveManagerSymbol(globals(), "_scope_var").get()
        return scope[0] if scope else self._neuser_id

    def _eff_user_id(self) -> str:
        scope = resolveManagerSymbol(globals(), "_scope_var").get()
        return scope[1] if scope else self._user_id

    def effective_tenant_id(self) -> str:
        """当前请求租户作用域；未设置回 default（TKG 读/写共用）。"""
        return str(resolveManagerSymbol(globals(), "_tenant_var").get() or "default")

    def effective_user_id(self) -> str:
        """当前请求隔离作用域的 user_id（服务端可信身份，P1-2 修 F：
        pending 记忆提议的归属以此优先于调用方自报参数）。"""
        return self._eff_user_id()

    def _eff_chat_scope(self) -> str:
        from neurova.core.turn_context import get_turn_chat_scope

        return str(get_turn_chat_scope() or "direct")

    def _isChatScopeVisible(self, mem: Any) -> bool:
        from neurova.collaboration.memory_scope import allowed_scopes_for_tag, scope_from_metadata

        metadata = mem.get("metadata") if isinstance(mem, dict) else getattr(mem, "metadata", None)
        return scope_from_metadata(metadata) in allowed_scopes_for_tag(self._eff_chat_scope())

    def isOwnedByRequestScope(self, mem: Any, agentWide: bool = False) -> bool:
        """这一条记忆归不归当前请求的生效作用域 —— 三层隔离的唯一判定处。

        第 1 层 agent 恒校验；第 2、3 层（neuser/user）默认校验，`agentWide=True`
        是管理页/浏览口径，只留 agent 那一层。

        此前这条规则手抄在六处（两处基集、语义召回入口过滤、get/update/forget 三道
        闸门），列表面于是无法告诉前端「这一行你动得了吗」——列表按 agent 全量放行、
        闸门按三元组拒绝，同一页两套口径，用户点下去必 404（2026-10-26 现网读数）。
        六处现在都问这一个函数，`owned` 与闸门不可能再分家。

        接受 `Memory` 对象或 `to_dict()` 字典：recall 那一路交出来的是字典，判的是
        同一件事，不该逼调用方先转回对象。
        """
        if isinstance(mem, dict):
            agentId = mem.get("agent_id")
            neuserId = mem.get("neuser_id")
            userId = mem.get("user_id")
        else:
            agentId = mem.agent_id
            neuserId = mem.neuser_id
            userId = mem.user_id

        if agentId != self._agent_id:
            return False
        if not self._isChatScopeVisible(mem):
            return False
        if agentWide:
            return True

        # P1-10 残留实装：共享组可见性——行标记 shared（旧模式：本 agent 全员
        # 可见）或行共享组与读者组有交集时，跨第 2/3 层可见。判据在唯一仲裁器，
        # 列表面与闸门不会分家。读者组由注入的 resolver 解析（fail-soft：未接
        # 线＝无组，共享组行不可见，保持既有隔离语义）。
        row_shared, row_groups = self._rowSharedFlags(mem)
        if row_shared or row_groups:
            reader_groups = self._readerGroupIds()
            if row_shared and not row_groups:
                return True
            if row_groups and set(row_groups) & reader_groups:
                return True

        return neuserId == self._eff_neuser_id() and userId == self._eff_user_id()

    @staticmethod
    def _rowSharedFlags(mem: Any) -> tuple:
        """取行的 (shared, share_group_ids)——对象与字典两形。"""
        if isinstance(mem, dict):
            return bool(mem.get("shared")), list(mem.get("share_group_ids") or [])
        return (
            bool(getattr(mem, "shared", False)),
            list(getattr(mem, "share_group_ids", None) or []),
        )

    def _readerGroupIds(self) -> set:
        """当前请求读者的组 id 集（共享组可见性用）。

        组员关系经注入的 resolver 解析（core 不 import auth，同
        AgentFirewall.setRateQuotaResolver 的注入模式）；未接线或解析失败
        一律视为无组——共享组行不可见（fail-closed）。
        """
        uid = self._eff_user_id()
        if not uid or uid == "default":
            return set()
        resolver = self._shared_group_resolver
        if resolver is None:
            return set()
        try:
            return set(resolver(uid) or [])
        except Exception as e:  # noqa: BLE001 - 组员关系不可达按无组处理
            logger.debug("共享组 resolver 解析失败（按无组处理）: %s", e)
            return set()

    def set_shared_group_resolver(self, resolver) -> None:
        """注入"读者 user_id → 组 id 集"解析器（共享组可见性，P1-10 残留实装）。

        由 API/agent 装配层接线（组员关系源在 auth 域，core 不 import auth）。
        """
        self._shared_group_resolver = resolver

    def _scoped_memories(self) -> List[Any]:
        """按生效三元组过滤的内存记忆视图 (agent 恒取实例自身)"""
        # P2 §3.3-1（M-06 口径）：基集材料化持锁——并发 remember/forget 下
        # 锁外迭代 .values() 会撞 RuntimeError（M-06 漏网点）
        with self._lock:
            base = list(self._memories.values())
        return [m for m in base if self.isOwnedByRequestScope(m)]

    def _agent_memories(self) -> List[Any]:
        """agent 级浏览视图基集: 仅按实例绑定的 agent_id 过滤。

        记忆管理页按 agent 隔离(页面路径 /agent/:agentId/*), 该口径下
        展示本 agent 全部记忆(含其他用户域行); 聊天检索仍走
        _scoped_memories 三层过滤, 两者互不影响。
        """
        with self._lock:
            base = list(self._memories.values())
        return [m for m in base if self.isOwnedByRequestScope(m, True)]
