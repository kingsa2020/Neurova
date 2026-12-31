# -*- coding: utf-8 -*-
"""租户过滤统一助手（S5 集中化）+ 租户分区值对象（2026-12-31 单一执行点设计）。

历史三形态（拍板 D-S3：试点三处、行为逐字节一致）：
  - 形态一 SQL 拼接（core/agent_run_store.py list_runs_for_audit）→ tenant_sql_where
  - 形态二 内存谓词（api/endpoints/teams_api.py list_teams）→ tenant_matches
  - 形态三 行级取值比较（api/endpoints/knowledge_core.py _factStoreForTenant）→ tenant_matches

缺省语义与 api/auth.py 的身份缺省同源：无 tenant_id 落 "default"
（auth.py 本体不动，另有卡片处置）。余量 28 文件的迁移另行分批。

新增（specs/2026-12-31-租户与权限单一执行点设计.md §4.1）：
- `TenantScope`：不可变、已校验的租户分区值对象；租户分区仓储/查询构造器构造期必传，
  公开方法不得再收 tenantId 覆盖它；不存在跨租户"上帝 scope"。
- SQL 谓词构造助手（`tenantSqlPredicate` / `tenantSqlReadClause`）统一产出命名占位符
  `:__tenantScope` / `:__tenantShareSegment`，供 TenantConnection 自动绑定参数，避免调用方
  再手传租户参数。旧 `tenant_sql_where` 自本批起标注 legacy，仅存量调用，新增即守卫红。
"""
from __future__ import annotations

import enum
import re
from dataclasses import dataclass
from typing import Any, List, Tuple

DEFAULT_TENANT = "default"
TENANT_SCOPE_PARAM = "__tenantScope"
TENANT_SHARE_PARAM = "__tenantShareSegment"
TENANT_SHARE_COLUMN = "shared_with_json"

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class TenantScopeError(ValueError):
    """租户作用域错误基类。

    继承 ValueError 以兼容既有 `requireTenant(...)` 调用方的 `except ValueError`
    语义；SQL 审计失败同样抛本异常（fail-closed，不降级裸连接）。
    """


class TenantOrigin(str, enum.Enum):
    """租户作用域来源（审计维度；不表示作用域大小——所有来源都只绑定一个 tenant）。"""

    USER = "user"
    CHANNEL = "channel"
    SYSTEM = "system"
    ANONYMOUS = "anonymous"


@dataclass(frozen=True, slots=True)
class TenantScope:
    """唯一租户分区值对象。

    设计要点（I1/I2）：
    - tenantId 非空校验（strip 后）；空白抛 TenantScopeError；
    - 没有 all/跨租户变体；`origin=SYSTEM` 只是审计来源，作用域仍是一个 tenant；
    - 本对象只装租户分区事实，不带 user_id（不得成为第二条身份通道）。
    """

    tenantId: str
    origin: TenantOrigin = TenantOrigin.USER

    def __post_init__(self) -> None:
        tid = str(self.tenantId or "").strip()
        if not tid:
            raise TenantScopeError("tenant_required")
        object.__setattr__(self, "tenantId", tid)

    @classmethod
    def fromIdentity(
        cls,
        identity: Any,
        *,
        origin: TenantOrigin = TenantOrigin.USER,
    ) -> "TenantScope":
        """从既有身份字典/对象派生租户（缺省语义沿用 resolve_tenant：空 → default）。"""
        return cls(resolve_tenant(identity), origin)

    @classmethod
    def require(
        cls,
        tenantId: Any,
        *,
        origin: TenantOrigin = TenantOrigin.SYSTEM,
    ) -> "TenantScope":
        """严格入口：空白/None 直接抛 TenantScopeError（不落 default）。"""
        return cls(tenantId, origin)

    @property
    def isDefault(self) -> bool:
        return self.tenantId == DEFAULT_TENANT

    def matchesRow(self, row: Any) -> bool:
        """与既有 tenant_matches 同义（row=None 恒 False）。"""
        if row is None:
            return False
        return resolve_tenant(row) == self.tenantId


def _identifier(value: str, *, label: str) -> str:
    text = str(value or "")
    if not _IDENTIFIER_RE.match(text):
        raise TenantScopeError("invalid_identifier:%s" % label)
    return text


def tenantSqlPredicate(alias: str = "") -> str:
    """返回带命名占位符的租户等值谓词（不返回参数列表，参数由 TenantConnection 绑定）。"""
    column = "%s.tenant_id" % _identifier(alias, label="alias") if alias else "tenant_id"
    return "%s = :%s" % (column, TENANT_SCOPE_PARAM)


def tenantSqlReadClause(alias: str, shareColumn: str = TENANT_SHARE_COLUMN) -> str:
    """只读分享子句：本租户条目 OR 显式分享给本租户的条目（§8-E1 单源形状）。

    返回值形如 `(d.tenant_id = :__tenantScope OR EXISTS (SELECT 1 FROM json_each(d.shared_with_json)
    WHERE value = :__tenantShareSegment))`；`:__tenantShareSegment` 的值由
    `neurova.knowledge.share_segment.tenantSegment(scope.tenantId)` 唯一计算。
    """
    aliasId = _identifier(alias, label="alias")
    shareId = _identifier(shareColumn, label="shareColumn")
    return (
        "(%s OR EXISTS (SELECT 1 FROM json_each(%s.%s) WHERE value = :%s))"
        % (
            tenantSqlPredicate(aliasId),
            aliasId,
            shareId,
            TENANT_SHARE_PARAM,
        )
    )


def resolve_tenant(user: Any) -> str:
    """从 user dict/对象解析租户键；缺失/空/None 一律落 "default"。

    与迁移前各试点公式逐字节一致：str((user or {}).get("tenant_id") or "default")；
    对象形态按属性取值，缺省规则相同。

    legacy 读口：新代码请使用 `TenantScope.fromIdentity`；本函数行为保持不变
    （含空白字符串原样保留的历史语义，见 tests/unit/core/test_tenant_scope.py）。
    """
    if isinstance(user, dict):
        raw = user.get("tenant_id")
    else:
        raw = getattr(user, "tenant_id", None)
    return str(raw or DEFAULT_TENANT)


def requireTenant(value: Any) -> str:
    """严格租户入口：strip 后为空即 ValueError（不落 default、不过滤全租户）。

    与 `resolve_tenant` 的分工：后者是既有缺省语义（空→default），本函数只给
    显式身份/事件/知识包这类**不允许缺省**的写读入口用。
    """
    return TenantScope.require(value).tenantId


def tenant_matches(user: Any, row: Any) -> bool:
    """内存/行级统一判定：row 与 user 是否同租户。

    row 为 None 时恒不匹配——调用方对"行不存在"的既有短路（如 404 不泄露
    存在性）保持不变，这里只是不再把 None 行读成 default 租户。
    """
    if row is None:
        return False
    return resolve_tenant(row) == resolve_tenant(user)


def tenant_sql_where(tenant_id: Any, alias: str = "") -> Tuple[str, List[Any]]:
    """legacy（废弃）：形态一的 SQL where 片段与参数；tenant_id 空白时返回 ("", []) 表示不过滤。

    返回 ("tenant_id=?", [tenant]) 形态；alias 非空时拼作 "<alias>.tenant_id=?"。
    参数取 str(tenant_id).strip()，与迁移前拼接公式逐字节一致。
    新代码禁止使用（fail-open 空值语义 + 位置参数）；改用 tenantSqlPredicate /
    tenantSqlReadClause 配合 TenantConnection。
    """
    tid = str(tenant_id or "").strip()
    if not tid:
        return "", []
    column = "%s.tenant_id" % alias if alias else "tenant_id"
    return "%s=?" % column, [tid]