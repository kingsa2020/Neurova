"""本体术语注册表（工单 020，G08）：类型系统是数据，不是 Python 里的 Enum。

G08 的形状：`NodeType` / `RelationType` 两个 Enum 长在代码里，加一种类型就要改源码、
发一次版；而入库时对类型什么都不校验，脏事实直接进底座。本模块把"有哪些概念/关系、
谁的父类是谁、定义域值域是什么、基数几、谁与谁不相交、必填属性有哪些"变成表里的行，
校验（`validation.py`）与推理（021）都读同一张表。

一条刻意的保守：**未登记的术语不算违规，只算"这一维没依据"**。拿"没登记"当"不合法"，
等于让注册表的覆盖率决定写入是否可用——那是把治理做成随机拒绝。未登记面由
`unregisteredFindings()` 如实报出，供巡检与 018 的枚举收编用。

自 v25 起本体按租户分区（已拍板：本体归属按租户隔离）：主键是 (tenant_id, term_id)，
同 term_id 跨租户不冲突、读面互不见。全部方法带 `tenantId` 且缺省 `default`——
存量调用方语义不变；非 default 租户的种子术语由咽喉写入首跳补种
（`seedBuiltinTerms(registry, tenantId)` 幂等），构造期只种 default。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional
from neurova.core.time_utils import nowIso as _now
from neurova.core.tenant_scope import requireTenant

_TERM_KINDS = ("concept", "relation", "property")

# 外部 IRI 映射类型闭集（G3 拍板 2026-11-10：external_iris_json 整体重构为
# 结构化列表 [{"kind": <本闭集>, "iri": <IRI>}]，废弃旧 dict——旧键语义混用
# （'bfo' 是前缀别名、'skos_exactMatch' 才是映射类型），结构化后由 kind 承载
# 映射语义：SKOS 映射家族三档 ＋ 类级等价。配 v39 迁移（存量 dict 行统一转
# skos_exactMatch），导出面相应从「外部名替换」改「附加断言」（owl.py/turtle.py）。
EXTERNAL_IRI_KINDS = ("skos_exactMatch", "skos_closeMatch", "skos_relatedMatch",
                      "equivalentClass")

# 数据属性基本数据类型闭集（GB/T 48000.3 评估档 G2，5.5 表 3）——仅 kind='property'
# 可声明；xsd 映射在 export/owl.py（boolean→xsd:boolean、date→xsd:date、
# number→xsd:decimal、text→xsd:string、url→xsd:anyURI）。
DATA_TYPES = ("boolean", "date", "number", "text", "url")

# IRI 命名空间注册表（GB/T 48000.3 评估档 G4，第 9 章 a)）——术语 namespace 列
# （v31 预留）的非空取值闭集：前缀 → IRI 基座。空 namespace = 缺省 kbg:（本体
# 自身词汇）；领域扩展词汇按扩展原则用新命名空间（'so' = 标准本体领域包，
# G5 的词汇落点）。导出面按术语 namespace 取前缀多行 @prefix，解析面反查。
NAMESPACE_REGISTRY = {
    "so": "https://neurova.local/ontology/standard/",
}

# 类型断言的固定谓词：`is_a` 是"这条主体是什么"的写法，与 `documented_as` 一样
# 由结构层固定，不让每个写入方自造一个"属于类型"谓词。
IS_A_PREDICATE = "is_a"

_SCHEMA_V8 = """
CREATE TABLE IF NOT EXISTS ontology_terms (
    term_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    parent_term_id TEXT,
    domain_terms TEXT NOT NULL DEFAULT '[]',
    range_terms TEXT NOT NULL DEFAULT '[]',
    cardinality INTEGER,
    disjoint_with TEXT NOT NULL DEFAULT '[]',
    required_props TEXT NOT NULL DEFAULT '[]',
    version TEXT NOT NULL DEFAULT 'v1',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ontology_parent ON ontology_terms(parent_term_id);
CREATE INDEX IF NOT EXISTS idx_ontology_kind ON ontology_terms(kind);
"""

# v12：值域可以按**类别**声明（`range_kinds`），于是"客体必须是已登记的 concept"这类
# 约束随类型表增长自动跟随。v8 已发布、其 SQL 文本永不改写（零停机迁移纪律），
# 所以新列另起一版，由 ALTER 补上。
_SCHEMA_V12 = """
ALTER TABLE ontology_terms ADD COLUMN range_kinds TEXT NOT NULL DEFAULT '[]';
"""

# v29：关系映射层（specs/2026-11-05 B8）——关系特征/别名/外部 IRI/退役语义加列。
# 函数属性不新增列：`cardinality=1` 即同一语义，导出时映射 owl:FunctionalProperty；
# 逆函数属性由逆关系的 cardinality=1 表达。加列不删列，可回滚。
_SCHEMA_V29_TERMS = """
ALTER TABLE ontology_terms ADD COLUMN inverse_of TEXT NOT NULL DEFAULT '';
ALTER TABLE ontology_terms ADD COLUMN symmetric INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ontology_terms ADD COLUMN transitive INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ontology_terms ADD COLUMN aliases_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE ontology_terms ADD COLUMN external_iris_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE ontology_terms ADD COLUMN deprecated INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ontology_terms ADD COLUMN replaced_by TEXT NOT NULL DEFAULT '';
"""

# v30：身份判据（specs/2026-11-05 B9 L1）——类型级身份键（canonical_label/aliases/
# attributes 键名如 external_id）。SubjectResolver 按类型读判据，缺省回退
# canonical label＋aliases；不支持的键忽略。
_SCHEMA_V30_TERMS = """
ALTER TABLE ontology_terms ADD COLUMN identity_keys_json TEXT NOT NULL DEFAULT '[]';
"""

# v31：SKOS 多语言/模块化（specs/2026-11-05 B10 L2）——prefLabel/altLabel 按 lang 存，
# core/domain 模块分离（core 不被 domain 覆盖），namespace/iri_base 预留导出基座。
_SCHEMA_V31_TERMS = """
ALTER TABLE ontology_terms ADD COLUMN labels_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE ontology_terms ADD COLUMN alt_labels_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE ontology_terms ADD COLUMN module TEXT NOT NULL DEFAULT '';
ALTER TABLE ontology_terms ADD COLUMN namespace TEXT NOT NULL DEFAULT '';
ALTER TABLE ontology_terms ADD COLUMN iri_base TEXT NOT NULL DEFAULT '';
"""

# v39：外部 IRI 映射结构化（GB/T 48000.3 评估档 G3 拍板 2026-11-10）——列不动
# （仍 TEXT），内容从 dict {"键": IRI} 整体重构为列表 [{"kind": 闭集, "iri": IRI}]。
# 存量 dict 行按 json_each 逐键转换：键值即外部 IRI；键名只承担「哪条映射」，
# 语义由 kind 承载——非闭集键（历史遗留的前缀别名如 'bfo'）统一归
# skos_exactMatch（导出已从替换改附加断言，多一条对齐断言是纯增益）。
# WHERE LIKE '{%}' 保证幂等：列表行与空串不再命中；空 '{}' 转 '[]' 后同理。
_SCHEMA_V39_EXTERNAL_IRI = """
UPDATE ontology_terms
SET external_iris_json = (
  SELECT COALESCE(json_group_array(
           json_object('kind', 'skos_exactMatch', 'iri', e.value)), '[]')
  FROM json_each(ontology_terms.external_iris_json) e
)
WHERE external_iris_json LIKE '{%}';
"""

# v40：术语 Definition（定义）描述项（GB/T 48000.3 评估档 G1，表 1/表 2 第 4 项）——
# 表 1/表 2 的必要描述项此前缺失；空 = 「这一维没依据」（quality.py「缺定义」
# 判据的消费源），导出面非空才出断言，golden 零漂移。
_SCHEMA_V40_TERMS = """
ALTER TABLE ontology_terms ADD COLUMN definition TEXT NOT NULL DEFAULT '';
"""

# v41：数据属性基本数据类型（GB/T 48000.3 评估档 G2，5.5 表 3）——仅 kind='property'
# 有意义；空 = 未约束态（不算违规），校验在 register 写入处硬拒。
_SCHEMA_V41_TERMS = """
ALTER TABLE ontology_terms ADD COLUMN datatype TEXT NOT NULL DEFAULT '';
"""

# v32：限定关系 schema（specs/2026-11-05 B11 L3）——qualifier 的键/类型/必填三判。
# N 元关系继续用限定三元组，不新造 reification 表。
_SCHEMA_V32_TERMS = """
ALTER TABLE ontology_terms ADD COLUMN qualifier_schema_json TEXT NOT NULL DEFAULT '{}';
"""

# 两个由结构层固定的谓词：
# - `documented_as`：条目叙述（019b-1），基数天然不限——同一主体可以有很多份文档；
# - `is_a`：类型断言（工单 020），客体是**已登记的 concept 术语**。
# `is_a` 的值域不写死在注册表里，而是由 `_declaredKinds` 声明为 `concept` 这一类：
# 类型是数据，值域也是数据；写死一串概念 id，加一种类型就得多改一次表。
#
# 不登记它们就等于让走咽喉的谓词处在"未登记"态，读数说不清是漏检还是免检。
_SEED_TERMS: List[Dict[str, Any]] = [
    {"termId": "documented_as", "kind": "relation", "label": "被记载为", "cardinality": None,
     "module": "core"},
    # is_a 的结构性传递性收口到术语属性（B8）：引擎的 ensureAutoRules 由此生成
    # 同 `is_a_transitive` 规则行，手工种子规则退役（同 id 单行，教义第 6 条）。
    {"termId": IS_A_PREDICATE, "kind": "relation", "label": "是一个", "cardinality": None,
     "rangeKinds": ["concept"], "transitive": 1, "module": "core"},
]

# 值域可以按**类别**声明：`range_kinds` 里的每一类都展开成"当前表里该类的全部术语"。
# 于是 `is_a` 的客体合法性随类型表增长自动跟随，不需要人再同步一次。
_RANGE_KINDS = ("concept", "relation", "property")


# 声明字段的唯一映射表：写面参数名 → 读面列名。两个写面（REST PUT、流水线 termUpserts）
# 都靠它补齐现值，新增一栏只改这里——端点里再抄一份清单就是第二个事实源。
_DECLARE_COLUMNS: tuple = (
    ("label", "label"),
    ("parentTermId", "parent_term_id"),
    ("domain", "domain_terms"),
    ("rangeTerms", "range_terms"),
    ("rangeKinds", "range_kinds"),
    ("cardinality", "cardinality"),
    ("disjointWith", "disjoint_with"),
    ("requiredProps", "required_props"),
    ("inverseOf", "inverse_of"),
    ("symmetric", "symmetric"),
    ("transitive", "transitive"),
    ("aliases", "aliases"),
    ("externalIris", "external_iris"),
    ("definition", "definition"),
    ("datatype", "datatype"),
    ("deprecated", "deprecated"),
    ("replacedBy", "replaced_by"),
    ("identityKeys", "identity_keys"),
    ("labels", "labels"),
    ("altLabels", "alt_labels"),
    ("module", "module"),
    ("namespace", "namespace"),
    ("iriBase", "iri_base"),
    ("qualifierSchema", "qualifier_schema"),
    ("conflictPolicy", "conflict_policy"),
    ("version", "version"),
)

_LIST_COLUMNS = ("domain_terms", "range_terms", "range_kinds", "disjoint_with",
                 "required_props", "aliases", "identity_keys", "external_iris")
_MAP_COLUMNS = ("labels", "alt_labels", "qualifier_schema")
_FLAG_COLUMNS = ("symmetric", "transitive", "deprecated")
_PASSTHROUGH_COLUMNS = ("cardinality", "parent_term_id")


class OntologyTermRegistry:
    """`ontology_terms` 的唯一读写面。所有查询都吃得住"没登记"这一态。"""

    def __init__(self, store: Any) -> None:
        self._store = store
        self._ensureTable()
        seedBuiltinTerms(self)
        # B9 L1：upper-lite 构造期播种（default 租户；幂等只补缺）。
        from .upper_lite import seedUpperLite

        seedUpperLite(self)

    # ── 结构 ──────────────────────────────────────────────────

    def _ensureTable(self) -> None:
        from ..foundation.foundation_schema import applyTo

        # 只加锁不套 `with conn`：迁移链自身按版本提交；已是最新版本时纯读，
        # 不得把调用方尚未提交的事务顺带 commit（checkGate/dry-run 只读路径）。
        with self._store._lock:
            applyTo(self._store._conn)

    def _conn(self):
        return self._store._conn

    # ── 写 ────────────────────────────────────────────────────

    def register(self, termId: str, kind: str, *, label: str = "",
                 parentTermId: Optional[str] = None, domain: Optional[List[str]] = None,
                 rangeTerms: Optional[List[str]] = None, rangeKinds: Optional[List[str]] = None,
                 cardinality: Optional[int] = None,
                 disjointWith: Optional[List[str]] = None,
                 requiredProps: Optional[List[str]] = None,
                 inverseOf: Optional[str] = None, symmetric: bool = False,
                 transitive: bool = False, aliases: Optional[List[str]] = None,
                 externalIris: Optional[List[Dict[str, str]]] = None,
                 definition: str = "",
                 datatype: str = "",
                 deprecated: bool = False, replacedBy: str = "",
                 identityKeys: Optional[List[str]] = None,
                 labels: Optional[Dict[str, str]] = None,
                 altLabels: Optional[Dict[str, List[str]]] = None,
                 module: str = "",
                 namespace: str = "",
                 iriBase: str = "",
                 qualifierSchema: Optional[Dict[str, Any]] = None,
                 conflictPolicy: str = "",
                 version: str = "v1",
                 tenantId: str = "default",
                 actorId: str = "",
                 reason: str = "",
                 changeAction: str = "",
                 baselineId: str = "",
                 recordChange: bool = True) -> Dict[str, Any]:
        """登记/更新一个术语。非法结构在**写入处**就拒，不留到查询时才炸。

        `rangeKinds` 按类别声明值域（如 `["concept"]` = 客体必须是已登记的概念术语）；
        `rangeTerms` 逐个点名。两者并存时取并集——它们说的是同一件事的两种粒度。
        父类必须在**同一租户**内登记：类型系统不跨租户引用。

        B8 关系映射：concept/relation 都可有父类（relation 父属性即
        `rdfs:subPropertyOf`，父子 kind 必须一致、登记处判环）；关系特征
        （inverse_of/symmetric/transitive）只允许 relation 声明；`inverse_of`
        登记时双向补齐；别名按租户唯一，冲突拒绝不覆盖；`cardinality=1` 即
        函数属性（不新增列）。
        """
        termId = str(termId or "").strip()
        tenant = str(tenantId or "default")
        if not termId:
            raise ValueError("term_id 不能为空")
        beforeTerm = self.term(termId, tenantId=tenant)
        if kind not in _TERM_KINDS:
            raise ValueError("未知术语类别 %r（有效值: %s）" % (kind, "/".join(_TERM_KINDS)))
        for declared in rangeKinds or []:
            if declared not in _RANGE_KINDS:
                raise ValueError(
                    "未知值域类别 %r（有效值: %s）" % (declared, "/".join(_RANGE_KINDS)))
        if parentTermId == termId:
            raise ValueError("术语不能是自己的父类: %s" % termId)
        if cardinality is not None and int(cardinality) < 1:
            raise ValueError("cardinality 至少为 1（不限请传 None），收到 %r" % cardinality)
        conflictPolicyValue = str(conflictPolicy or "").strip()
        if conflictPolicyValue:
            from ..foundation.conflict_judge import RESOLUTION_POLICIES

            if conflictPolicyValue not in RESOLUTION_POLICIES:
                raise ValueError(
                    "未知冲突策略 %r（有效值: %s）"
                    % (conflictPolicyValue, "/".join(RESOLUTION_POLICIES)))
        if parentTermId and kind not in ("concept", "relation"):
            raise ValueError("只有 concept/relation 能有父类，%s 是 %s" % (termId, kind))
        parentTerm = self.term(parentTermId, tenantId=tenant) if parentTermId else None
        if parentTermId and parentTerm is None:
            raise ValueError("父类未登记: %s（先登记父类，别留悬空边）" % parentTermId)
        if parentTerm is not None and parentTerm.get("kind") != kind:
            raise ValueError(
                "父子 kind 必须一致：%s 是 %s，%s 是 %s"
                % (parentTermId, parentTerm.get("kind"), termId, kind))
        if parentTermId:
            self._ensureNoParentCycle(termId, parentTermId, tenantId=tenant)

        inverseOf = str(inverseOf or "").strip()
        aliasList = [str(a or "").strip() for a in (aliases or []) if str(a or "").strip()]
        # 外部映射（G3 结构化列表）：kind 必须在闭集内、iri 必须非空——
        # 写入处就拒，不留到导出/反查时才炸。
        externalIriList: List[Dict[str, str]] = []
        for entry in (externalIris or []):
            entryKind = str((entry or {}).get("kind") or "").strip()
            entryIri = str((entry or {}).get("iri") or "").strip()
            if entryKind not in EXTERNAL_IRI_KINDS:
                raise ValueError(
                    "未知外部 IRI 映射类型 %r（有效值: %s）"
                    % (entryKind, "/".join(EXTERNAL_IRI_KINDS)))
            if not entryIri:
                raise ValueError("外部 IRI 映射的 iri 不能为空（kind=%s）" % entryKind)
            externalIriList.append({"kind": entryKind, "iri": entryIri})
        # G2：数据属性基本类型——闭集校验＋kind 限定＋7.2.2 d) 三性质禁用。
        datatypeValue = str(datatype or "").strip()
        if datatypeValue:
            if kind != "property":
                raise ValueError(
                    "datatype 只有 property 术语可声明：%s 是 %s" % (termId, kind))
            if datatypeValue not in DATA_TYPES:
                raise ValueError(
                    "未知数据类型 %r（有效值: %s）" % (datatypeValue, "/".join(DATA_TYPES)))
        if kind == "property" and (symmetric or transitive or inverseOf):
            raise ValueError(
                "数据属性不应具传递/对称/互逆性（7.2.2 d)）：%s 是 property" % termId)
        # G4：命名空间闭集——非空必须命中注册表；iri_base 空时按注册表自动补
        #（显式非空尊重写入方——它知道自己的基座；防错配留给导出侧按需加严）。
        namespaceValue = str(namespace or "").strip()
        if namespaceValue:
            if namespaceValue not in NAMESPACE_REGISTRY:
                raise ValueError(
                    "未注册命名空间 %r（有效值: %s）"
                    % (namespaceValue, "/".join(sorted(NAMESPACE_REGISTRY))))
            if not str(iriBase or "").strip():
                iriBase = NAMESPACE_REGISTRY[namespaceValue]
        if inverseOf or symmetric or transitive:
            if kind != "relation":
                raise ValueError(
                    "关系特征（inverse_of/symmetric/transitive）只允许 relation 声明，"
                    "%s 是 %s" % (termId, kind))
        if inverseOf:
            target = self.term(inverseOf, tenantId=tenant)
            if target is None or target.get("kind") != "relation":
                raise ValueError(
                    "逆关系目标必须为已登记的 relation，收到 %r" % inverseOf)
            if inverseOf == termId and not symmetric:
                raise ValueError(
                    "%s 的 inverse_of 指向自身却未声明 symmetric——单边自逆不成立" % termId)

        # B10 L2：语言标记闭集（BCP47 形状）、模块闭集、版本形状。
        langPattern = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]+)*$")
        labelMap = {str(k): str(v) for k, v in (labels or {}).items()}
        for lang in labelMap:
            if not langPattern.match(lang):
                raise ValueError("语言标记 %r 不是 BCP47 形状，词表不收" % lang)
        altMap = {str(k): [str(x) for x in v]
                  for k, v in (altLabels or {}).items()}
        for lang in altMap:
            if not langPattern.match(lang):
                raise ValueError("语言标记 %r 不是 BCP47 形状，词表不收" % lang)
        moduleValue = str(module or "").strip()
        if moduleValue and moduleValue not in ("core", "domain"):
            raise ValueError("未知模块 %r（有效值: core / domain / 空）" % moduleValue)
        versionText = str(version or "")
        if versionText and not (re.match(r"^v\d+$", versionText)
                                or re.match(r"^\d+\.\d+\.\d+$", versionText)):
            raise ValueError(
                "版本 %r 既不是 semver 也不是存量 vN 形状（新登记走 semver，存量 vN 只读）"
                % versionText)
        existingModule = str((self.term(termId, tenantId=tenant) or {}).get("module") or "")
        moduleValue = moduleValue or existingModule
        if existingModule == "core" and moduleValue == "domain":
            raise ValueError("术语 %s 属 core 模块，domain 不得覆盖同 id" % termId)
        if existingModule == "domain" and moduleValue == "core":
            raise ValueError("术语 %s 属 domain 模块，不得翻转成 core" % termId)

        # 别名按租户唯一：同一 surface 已归属其他术语时拒绝，不覆盖（B8 ⑥）。
        for alias in aliasList:
            owner = self._aliasOwner(alias, tenantId=tenant, excludeTermId=termId)
            if owner is not None:
                raise ValueError(
                    "别名 %r 已归属术语 %s（租户 %s），冲突不覆盖" % (alias, owner, tenant))

        stamp = _now()
        from neurova.core.tenant_db import TenantConnection, TenantQueryBuilder
        from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

        scope = TenantScope(tenant.strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        with self._store._lock, self._store._conn:
            try:
                existing = connection.fetchOne(
                    "SELECT created_at FROM ontology_terms WHERE " + tenantSqlPredicate()
                    + " AND term_id = :termId", {"termId": termId})
                connection.execute(
                    "INSERT OR REPLACE INTO ontology_terms (tenant_id, term_id, kind, label,"
                    " parent_term_id, domain_terms, range_terms, range_kinds, cardinality,"
                    " disjoint_with, required_props, version, created_at, updated_at,"
                    " inverse_of, symmetric, transitive, aliases_json, external_iris_json,"
                    " deprecated, replaced_by, identity_keys_json,"
                    " labels_json, alt_labels_json, module, namespace, iri_base,"
                    " qualifier_schema_json, definition, datatype, conflict_policy)"
                    " VALUES (:__tenantScope, :termId, :kind, :label, :parentTermId,"
                    " :domainTerms, :rangeTerms, :rangeKinds, :cardinality,"
                    " :disjointWith, :requiredProps, :version, :createdAt, :updatedAt,"
                    " :inverseOf, :symmetric, :transitive, :aliasesJson, :externalIrisJson,"
                    " :deprecated, :replacedBy, :identityKeysJson, :labelsJson,"
                    " :altLabelsJson, :module, :namespace, :iriBase, :qualifierSchemaJson,"
                    " :definition, :datatype, :conflictPolicy)",
                    {"termId": termId, "kind": kind, "label": label or termId,
                     "parentTermId": parentTermId,
                     "domainTerms": json.dumps(list(domain or []), ensure_ascii=False),
                     "rangeTerms": json.dumps(list(rangeTerms or []), ensure_ascii=False),
                     "rangeKinds": json.dumps(
                         sorted({str(k) for k in (rangeKinds or [])}), ensure_ascii=False),
                     "cardinality": cardinality,
                     "disjointWith": json.dumps(
                         sorted({str(d) for d in (disjointWith or [])}), ensure_ascii=False),
                     "requiredProps": json.dumps(list(requiredProps or []), ensure_ascii=False),
                     "version": version,
                     "createdAt": existing["created_at"] if existing else stamp,
                     "updatedAt": stamp,
                     "inverseOf": inverseOf, "symmetric": 1 if symmetric else 0,
                     "transitive": 1 if transitive else 0,
                     "aliasesJson": json.dumps(aliasList, ensure_ascii=False),
                     "externalIrisJson": json.dumps(externalIriList, ensure_ascii=False),
                     "deprecated": 1 if deprecated else 0,
                     "replacedBy": str(replacedBy or ""),
                     "identityKeysJson": json.dumps(
                         [str(k) for k in (identityKeys or [])], ensure_ascii=False),
                     "labelsJson": json.dumps(labelMap, ensure_ascii=False),
                     "altLabelsJson": json.dumps(
                         {str(k): [str(x) for x in v] for k, v in altMap.items()},
                         ensure_ascii=False),
                     "module": moduleValue, "namespace": namespaceValue,
                     "iriBase": str(iriBase or ""),
                     "qualifierSchemaJson": json.dumps(
                         qualifierSchema or {}, ensure_ascii=False),
                     "definition": str(definition or ""), "datatype": datatypeValue,
                     "conflictPolicy": conflictPolicyValue})
            finally:
                connection.close()
        # inverse_of 双向补齐：A inverse_of B ⇒ B inverse_of A（登记处收口，
        # 单边态在存储层不存在；目标行其他字段不动，只补这一列）。
        beforeInverse = (self.term(inverseOf, tenantId=tenant)
                         if inverseOf and inverseOf != termId else None)
        if inverseOf and inverseOf != termId:
            invConnection = TenantConnection(self._store.connection, scope=scope)
            invBuilder = TenantQueryBuilder(invConnection, table="ontology_terms")
            with self._store._lock, self._store._conn:
                try:
                    invBuilder.update(
                        {"inverse_of": termId, "updated_at": _now()},
                        where="term_id = :termId", whereParams={"termId": inverseOf})
                finally:
                    invConnection.close()
        afterTerm = self.term(termId, tenantId=tenant) or {}
        if recordChange:
            from .change_log import recordOntologyChange

            action = str(changeAction or ("update" if beforeTerm else "create"))
            recordOntologyChange(
                self._store, tenantId=tenant, actor=str(actorId or ""),
                action=action, targetType="term", targetId=termId,
                before=beforeTerm or {}, after=afterTerm,
                reason=str(reason or ""), baselineId=str(baselineId or ""))
            if inverseOf and str(inverseOf) != termId:
                afterInverse = self.term(inverseOf, tenantId=tenant)
                if afterInverse != beforeInverse:
                    recordOntologyChange(
                        self._store, tenantId=tenant, actor=str(actorId or ""),
                        action=action, targetType="term",
                        targetId=str(inverseOf),
                        before=beforeInverse or {}, after=afterInverse or {},
                        reason=str(reason or ("inverse_of 双向补齐：%s" % termId)),
                        baselineId=str(baselineId or ""))
        return afterTerm

    def declarePartial(self, termId: str, kind: str, declared: Dict[str, Any],
                       tenantId: str = "default", *, actorId: str = "",
                       reason: str = "", changeAction: str = "",
                       baselineId: str = "", recordChange: bool = True) -> Dict[str, Any]:
        """**部分声明**的登记：没给出（None）的栏从现值补齐，再交回 `register`。

        `register()` 是 INSERT OR REPLACE——批次或 PUT 只带一两栏时，其余声明会被写回
        默认值（实测：跑一次只改 label 的批次，aliases/labels/module/identity_keys/
        qualifier_schema 全空了）。显式空容器（`[]`/`{}`）才是清空声明；`label` 与
        `version` 传空串按"没写"处理，免得改别的栏时顺手把名字抹掉。
        """
        existing = self.term(termId, tenantId=tenantId) or {}
        merged: Dict[str, Any] = {}
        for param, column in _DECLARE_COLUMNS:
            value = declared.get(param)
            if value is not None:
                merged[param] = value
                continue
            present = existing.get(column)
            if column in _MAP_COLUMNS:
                merged[param] = present or {}
            elif column in _LIST_COLUMNS:
                merged[param] = present or []
            elif column in _FLAG_COLUMNS:
                merged[param] = bool(present)
            elif column in _PASSTHROUGH_COLUMNS:
                merged[param] = present
            elif column == "version":
                merged[param] = str(present or "v1")
            else:
                merged[param] = str(present or "")
        for param, fallback in (("label", str(existing.get("label") or "")),
                                ("version", str(existing.get("version") or "v1"))):
            if declared.get(param) is not None and not str(merged[param]).strip():
                merged[param] = fallback
        return self.register(termId, kind, tenantId=tenantId,
                             actorId=actorId, reason=reason,
                             changeAction=changeAction, baselineId=baselineId,
                             recordChange=recordChange, **merged)

    def _ensureNoParentCycle(self, termId: str, parentTermId: str,
                             tenantId: str = "default") -> None:
        """父子链成环在登记处拒：环会让 subproperty/域继承的沿链读取无限绕。

        判的是"加上这条新边后是否成环"——沿 parentTermId 的既有祖先链走，
        链上任何一点回到 termId 即环（新边 termId→parentTermId 由本路径闭合）。
        """
        seen: set = set()
        cursorId = str(parentTermId)
        while cursorId and cursorId not in seen:
            if cursorId == termId:
                raise ValueError(
                    "父子链成环：%s → %s 经既有链回到 %s"
                    % (termId, parentTermId, " → ".join(sorted(seen) or {parentTermId})))
            seen.add(cursorId)
            cursor = self.term(cursorId, tenantId=tenantId)
            cursorId = str(cursor.get("parent_term_id") or "") if cursor else ""

    def _aliasOwner(self, alias: str, tenantId: str = "default",
                    excludeTermId: str = "") -> Optional[str]:
        """别名现属的术语 id；未归属返回 None。"""
        for term in self.terms("relation", tenantId=tenantId):
            if str(term["term_id"]) == str(excludeTermId):
                continue
            if alias in (term.get("aliases") or []):
                return str(term["term_id"])
        return None

    @staticmethod
    def _normalizeSurface(text: str) -> str:
        """词形归一口径：小写、去空白/标点/下划线。CJK 是词字符，不删。"""
        import re as _re

        return _re.sub(r"[\s\W_]+", "", str(text or "").lower())

    def resolveRelationAlias(self, surface: str, tenantId: str = "default",
                             lang: Optional[str] = None) -> Optional[str]:
        """关系词形归一（B8 ③）：精确 term_id → [lang] 语言 label/alt → 别名精确
        → 规范化 surface → 规范 label → 多语言补集（AK-4）。

        `lang=None` 时既有顺序与命中逐位不变；多语言补集只在旧步骤全部未命中后
        才生效（原本返回 None 的输入才可能变化）。未命中返回 None，交由抽取侧落
        未知关系候选——这里不猜、不造新术语。
        """
        text = str(surface or "").strip()
        if not text:
            return None
        if self.term(text, tenantId=tenantId) is not None:
            return text
        normalized = self._normalizeSurface(text)
        relations = self.terms("relation", tenantId=tenantId)
        langKey = str(lang or "").strip()
        if langKey:
            for term in relations:
                if self._languageLabelMatches(term, normalized, langKey):
                    return str(term["term_id"])
        for term in relations:
            aliases = [str(a) for a in (term.get("aliases") or [])]
            if text in aliases or normalized in {self._normalizeSurface(a) for a in aliases}:
                return str(term["term_id"])
        for term in relations:
            if self._normalizeSurface(term.get("label") or "") == normalized:
                return str(term["term_id"])
        fallback = self.findTermsBySurface(
            text, tenantId=tenantId, lang=langKey or None, kind="relation", limit=1)
        if fallback:
            return str(fallback[0]["term_id"])
        return None

    def _languageLabelMatches(self, term: Dict[str, Any], normalized: str,
                              langKey: str) -> bool:
        labels = term.get("labels") if isinstance(term.get("labels"), dict) else {}
        value = labels.get(langKey)
        if value is not None and self._normalizeSurface(value) == normalized:
            return True
        altLabels = term.get("alt_labels") if isinstance(term.get("alt_labels"), dict) else {}
        for item in (altLabels.get(langKey) or []):
            if self._normalizeSurface(item) == normalized:
                return True
        return False

    def findTermsBySurface(self, surface: str, *, tenantId: str = "default",
                           lang: Optional[str] = None, kind: Optional[str] = None,
                           limit: int = 10) -> List[Dict[str, Any]]:
        """多语言词形解析（AK-4）：term_id/label/多语言 labels·alt_labels/aliases。

        匹配层级（确定性，同层按 term_id）：term_id → 规范 label → 指定语言 labels
        → 指定语言 alt_labels → 其他语言 labels → 其他语言 alt_labels → aliases
        → 子串；未命中返回 []，不猜不造。`matched_field`/`matched_lang` 回传给调用
        方做诊断建议与展示；`lang` 是偏好而非硬过滤（旧命中零回归）。
        """
        raw = str(surface or "").strip()
        if not raw:
            return []
        normalized = self._normalizeSurface(raw)
        if not normalized:
            return []
        langKey = str(lang or "").strip()
        ranked: List[Dict[str, Any]] = []
        for term in self.terms(kind=kind, tenantId=tenantId):
            picked = self._surfaceTier(term, raw, normalized, langKey)
            if picked is None:
                continue
            tier, field, matchedLang, matchedSurface = picked
            ranked.append({
                "term_id": str(term.get("term_id") or ""),
                "kind": str(term.get("kind") or ""),
                "label": str(term.get("label") or ""),
                "matched_field": field,
                "matched_lang": matchedLang,
                "surface": matchedSurface,
                "score": round(max(0.1, 1.0 - 0.1 * tier), 2),
                "_tier": tier,
            })
        ranked.sort(key=lambda item: (item["_tier"], item["term_id"]))
        for item in ranked:
            item.pop("_tier", None)
        return ranked[:max(1, int(limit))]

    def _surfaceTier(self, term: Dict[str, Any], raw: str, normalized: str,
                     langKey: str):
        norm = self._normalizeSurface
        termId = str(term.get("term_id") or "")
        if raw == termId or norm(raw) == norm(termId):
            return (0, "term_id", "", raw)
        label = str(term.get("label") or "")
        if label and norm(label) == normalized:
            return (1, "label", "", label)
        labels = term.get("labels") if isinstance(term.get("labels"), dict) else {}
        altLabels = term.get("alt_labels") if isinstance(term.get("alt_labels"), dict) else {}
        if langKey:
            value = labels.get(langKey)
            if value is not None and norm(value) == normalized:
                return (2, "labels", langKey, str(value))
            for item in (altLabels.get(langKey) or []):
                if norm(item) == normalized:
                    return (3, "alt_labels", langKey, str(item))
            for key in sorted(labels):
                if key == langKey:
                    continue
                value = labels.get(key)
                if value is not None and norm(value) == normalized:
                    return (4, "labels", str(key), str(value))
            for key in sorted(altLabels):
                if key == langKey:
                    continue
                for item in (altLabels.get(key) or []):
                    if norm(item) == normalized:
                        return (5, "alt_labels", str(key), str(item))
        else:
            for key in sorted(labels):
                value = labels.get(key)
                if value is not None and norm(value) == normalized:
                    return (2, "labels", str(key), str(value))
            for key in sorted(altLabels):
                for item in (altLabels.get(key) or []):
                    if norm(item) == normalized:
                        return (3, "alt_labels", str(key), str(item))
        for alias in (term.get("aliases") or []):
            if str(alias or "").strip() and norm(alias) == normalized:
                return (6, "aliases", "", str(alias))
        for candidate, field, matchedLang in (
                (termId, "term_id", ""), (label, "label", "")):
            if candidate and normalized in norm(candidate):
                return (7, field, matchedLang, candidate)
        for key in sorted(labels):
            value = labels.get(key)
            if value is not None and normalized in norm(value):
                return (7, "labels", str(key), str(value))
        for key in sorted(altLabels):
            for item in (altLabels.get(key) or []):
                if normalized in norm(item):
                    return (7, "alt_labels", str(key), str(item))
        for alias in (term.get("aliases") or []):
            if normalized in norm(alias):
                return (7, "aliases", "", str(alias))
        return None

    def registerMany(self, terms: List[Dict[str, Any]], tenantId: str = "default",
                     *, actorId: str = "", reason: str = "",
                     recordChange: bool = True) -> int:
        """批量登记（018 收编枚举值、以及"加类型不改 .py"的入口都是这里）。"""
        for spec in terms:
            self.register(
                spec.get("termId") or spec.get("term_id"), spec["kind"],
                label=spec.get("label", ""), parentTermId=spec.get("parentTermId"),
                domain=spec.get("domain"), rangeTerms=spec.get("rangeTerms"),
                rangeKinds=spec.get("rangeKinds"),
                cardinality=spec.get("cardinality"), disjointWith=spec.get("disjointWith"),
                requiredProps=spec.get("requiredProps"), version=spec.get("version", "v1"),
                inverseOf=spec.get("inverseOf"), symmetric=spec.get("symmetric", False),
                transitive=spec.get("transitive", False), aliases=spec.get("aliases"),
                externalIris=spec.get("externalIris"),
                deprecated=spec.get("deprecated", False),
                replacedBy=spec.get("replacedBy", ""),
                identityKeys=spec.get("identityKeys"),
                labels=spec.get("labels"), altLabels=spec.get("altLabels"),
                module=spec.get("module", ""),
                definition=spec.get("definition") or "",
                datatype=spec.get("datatype") or "",
                namespace=spec.get("namespace") or "",
                qualifierSchema=spec.get("qualifierSchema"),
                conflictPolicy=spec.get("conflictPolicy", ""),
                tenantId=tenantId, actorId=actorId, reason=reason,
                recordChange=recordChange,
            )
        return len(terms)

    def seedMissing(self, terms: List[Dict[str, Any]], tenantId: str = "default",
                    *, actorId: str = "", reason: str = "",
                    recordChange: bool = True) -> int:
        """**只补缺**的批量写入：已存在的术语一行都不动，返回真正补上的条数。

        与 `register`/`registerMany` 的分工必须分清：那两个是"更新"动词（写入方
        表达意图），本方法是"补齐"（播种默认值）。构造期每次都走更新语义，
        就会把写入方登记过的 domain/range/cardinality 覆盖回默认裸值——
        实测：给谓词登记了定义域，重新构造一次注册表，域就没了，
        于是本体硬拒永远无依据可判（Issue #72 附带根因）。
        """
        added = 0
        for spec in terms:
            termId = str(spec.get("termId") or spec.get("term_id") or "").strip()
            if not termId or self.term(termId, tenantId=tenantId) is not None:
                continue
            self.register(
                termId, spec["kind"],
                label=spec.get("label", ""), parentTermId=spec.get("parentTermId"),
                domain=spec.get("domain"), rangeTerms=spec.get("rangeTerms"),
                rangeKinds=spec.get("rangeKinds"),
                cardinality=spec.get("cardinality"), disjointWith=spec.get("disjointWith"),
                requiredProps=spec.get("requiredProps"), version=spec.get("version", "v1"),
                inverseOf=spec.get("inverseOf"), symmetric=spec.get("symmetric", False),
                transitive=spec.get("transitive", False), aliases=spec.get("aliases"),
                externalIris=spec.get("externalIris"),
                deprecated=spec.get("deprecated", False),
                replacedBy=spec.get("replacedBy", ""),
                identityKeys=spec.get("identityKeys"),
                labels=spec.get("labels"), altLabels=spec.get("altLabels"),
                module=spec.get("module", ""),
                definition=spec.get("definition") or "",
                datatype=spec.get("datatype") or "",
                namespace=spec.get("namespace") or "",
                qualifierSchema=spec.get("qualifierSchema"),
                conflictPolicy=spec.get("conflictPolicy", ""),
                tenantId=tenantId, actorId=actorId, reason=reason,
                recordChange=recordChange,
            )
            added += 1
        return added

    def assignSubjectType(self, subjectKey: str, termId: str,
                          tenantId: str = "default") -> None:
        """给主体挂类型。类型没登记就拒——挂一个不存在的类型比不挂更糟。"""
        if not self.term(termId, tenantId=tenantId):
            raise ValueError("类型未登记: %s" % termId)
        from neurova.core.tenant_db import TenantConnection, TenantQueryBuilder
        from neurova.core.tenant_scope import TenantScope

        scope = TenantScope(str(tenantId or "default").strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        builder = TenantQueryBuilder(connection, table="knowledge_subjects")
        with self._store._lock, self._store._conn:
            try:
                rowcount = builder.update(
                    {"type_term_id": termId, "updated_at": _now()},
                    where="subject_key = :subjectKey",
                    whereParams={"subjectKey": subjectKey})
            finally:
                connection.close()
            if rowcount == 0:
                raise LookupError("主体不存在: %s" % subjectKey)

    # ── 读 ────────────────────────────────────────────────────

    def term(self, termId: Optional[str], tenantId: str = "default") -> Optional[Dict[str, Any]]:
        if not termId:
            return None
        from neurova.core.tenant_db import TenantConnection
        from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

        scope = TenantScope(str(tenantId or "default").strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        sql = (
            "SELECT * FROM ontology_terms WHERE " + tenantSqlPredicate()
            + " AND term_id = :termId"
        )
        with self._store._lock:
            try:
                row = connection.fetchOne(sql, {"termId": str(termId)})
            finally:
                connection.close()
        if row is None:
            return None
        d = dict(row)
        for key in ("domain_terms", "range_terms", "range_kinds", "disjoint_with",
                    "required_props", "aliases_json"):
            d[key] = json.loads(d[key] or "[]")
        d["aliases"] = d.pop("aliases_json")
        # G3 结构化列表：读侧只认列表形态（存量 dict 行由 v39 迁移统一转换）
        rawExternal = json.loads(d.pop("external_iris_json") or "[]")
        d["external_iris"] = rawExternal if isinstance(rawExternal, list) else []
        d["identity_keys"] = json.loads(d.pop("identity_keys_json") or "[]")
        if "labels_json" in d:
            d["labels"] = json.loads(d.pop("labels_json") or "{}")
            d["alt_labels"] = json.loads(d.pop("alt_labels_json") or "{}")
            d["module"] = str(d.pop("module") or "")
            d["namespace"] = str(d.pop("namespace") or "")
            d["iri_base"] = str(d.pop("iri_base") or "")
        if "qualifier_schema_json" in d:
            d["qualifier_schema"] = json.loads(d.pop("qualifier_schema_json") or "{}")
        if "definition" in d:
            d["definition"] = str(d.get("definition") or "")
        if "datatype" in d:
            d["datatype"] = str(d.get("datatype") or "")
        for flag in ("symmetric", "transitive", "deprecated"):
            d[flag] = bool(d.get(flag))
        return d

    def terms(self, kind: Optional[str] = None, tenantId: str = "default") -> List[Dict[str, Any]]:
        from neurova.core.tenant_db import TenantConnection
        from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

        scope = TenantScope(str(tenantId or "default").strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        clauses = [tenantSqlPredicate()]
        params: Dict[str, Any] = {}
        if kind:
            clauses.append("kind = :kind")
            params["kind"] = kind
        sql = (
            "SELECT term_id FROM ontology_terms WHERE " + " AND ".join(clauses)
            + " ORDER BY term_id"
        )
        with self._store._lock:
            try:
                rows = connection.fetchAll(sql, params)
            finally:
                connection.close()
        out: List[Dict[str, Any]] = []
        for row in rows:
            term = self.term(row["term_id"], tenantId=tenantId)
            if term:
                out.append(term)
        return out

    def dropTerm(self, termId: str, tenantId: str = "default", *,
                 actorId: str = "", reason: str = "",
                 changeAction: str = "", baselineId: str = "",
                 recordChange: bool = True) -> None:
        """删除术语。子术语判据在这里守最后一道：悬空 parent 边比缺一个类型更糟；
        事实/主体类型/规则引用由写入口按 impactOf 面先行裁定。"""
        from neurova.core.tenant_db import TenantConnection, TenantQueryBuilder
        from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

        termId = str(termId or "").strip()
        tenant = str(tenantId or "default")
        beforeTerm = self.term(termId, tenantId=tenant)
        scope = TenantScope(tenant.strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        builder = TenantQueryBuilder(connection, table="ontology_terms")
        with self._store._lock, self._store._conn:
            try:
                child = connection.fetchOne(
                    "SELECT term_id FROM ontology_terms WHERE " + tenantSqlPredicate()
                    + " AND parent_term_id = :termId", {"termId": termId})
                if child:
                    raise ValueError(
                        "术语 %s 仍有子术语 %s——先处理子术语" % (termId, child["term_id"]))
                rowcount = builder.delete(
                    where="term_id = :termId", whereParams={"termId": termId})
            finally:
                connection.close()
            if rowcount == 0:
                raise LookupError("术语未登记: %s" % termId)
        if recordChange:
            from .change_log import recordOntologyChange

            recordOntologyChange(
                self._store, tenantId=tenant, actor=str(actorId or ""),
                action=str(changeAction or "delete"), targetType="term",
                targetId=termId, before=beforeTerm or {}, after={},
                reason=str(reason or ""), baselineId=str(baselineId or ""))

    def impactOf(self, termId: str, tenantId: str = "default") -> Dict[str, Any]:
        """术语在本域的引用面：谓词事实、主体类型断言、子术语。

        规则引用归 `ForwardChainingEngine.ruleReferences`——各自的表各自报数，
        不在这里替规则表抄一遍清单。
        """
        from neurova.core.tenant_db import TenantConnection
        from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

        scope = TenantScope(str(tenantId or "default").strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        currentClause, currentParams = self._store.currentFactWhereNamed()
        with self._store._lock:
            try:
                factCount = connection.fetchOne(
                    "SELECT COUNT(*) AS n FROM knowledge_facts WHERE " + tenantSqlPredicate()
                    + " AND predicate_term_id = :termId AND " + currentClause
                    + " AND record_kind != 'event'",
                    {"termId": termId, **currentParams})["n"]
                typedSubjects = connection.fetchOne(
                    "SELECT COUNT(*) AS n FROM knowledge_subjects WHERE "
                    + tenantSqlPredicate() + " AND type_term_id = :termId",
                    {"termId": termId})["n"]
                childRows = connection.fetchAll(
                    "SELECT term_id FROM ontology_terms WHERE " + tenantSqlPredicate()
                    + " AND parent_term_id = :termId ORDER BY term_id",
                    {"termId": termId})
            finally:
                connection.close()
        return {
            "term_id": termId,
            "fact_count": int(factCount),
            "typed_subject_count": int(typedSubjects),
            "child_terms": [r["term_id"] for r in childRows],
        }

    def ancestorTermIds(self, termId: str, tenantId: str = "default",
                        *, maxDepth: Optional[int] = None) -> List[str]:
        """沿 parent_term_id 向上的祖先闭包（最近在前；环用 seen 兜底）。"""
        start = str(termId or "").strip()
        if not start:
            return []
        out: List[str] = []
        seen: set = {start}
        current = self.term(start, tenantId=tenantId)
        depth = 0
        while current and current.get("parent_term_id"):
            if maxDepth is not None and depth >= maxDepth:
                break
            parent = str(current.get("parent_term_id") or "")
            if not parent or parent in seen:
                break
            seen.add(parent)
            out.append(parent)
            depth += 1
            current = self.term(parent, tenantId=tenantId)
        return out

    def _descendantScan(self, termId: str, tenantId: str = "default",
                        *, maxDepth: Optional[int] = None,
                        maxCount: Optional[int] = None) -> tuple:
        """子孙闭包扫描（BFS 确定排序）：返回 (ids, truncated)。"""
        from neurova.core.tenant_db import TenantConnection
        from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

        start = str(termId or "").strip()
        if not start or self.term(start, tenantId=tenantId) is None:
            return [], False
        scope = TenantScope(str(tenantId or "default").strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        with self._store._lock:
            try:
                rows = connection.fetchAll(
                    "SELECT term_id, parent_term_id FROM ontology_terms WHERE "
                    + tenantSqlPredicate())
            finally:
                connection.close()
        adjacency: Dict[str, List[str]] = {}
        for row in rows:
            parent = str(row["parent_term_id"] or "")
            if parent:
                adjacency.setdefault(parent, []).append(str(row["term_id"]))
        out: List[str] = []
        seen: set = {start}
        frontier: List[str] = [start]
        depth = 0
        while frontier:
            if maxDepth is not None and depth >= maxDepth:
                break
            nextFrontier: List[str] = []
            for parent in sorted(frontier):
                for child in sorted(adjacency.get(parent, [])):
                    if child in seen:
                        continue
                    seen.add(child)
                    if maxCount is not None and len(out) >= maxCount:
                        return out, True
                    out.append(child)
                    nextFrontier.append(child)
            frontier = nextFrontier
            depth += 1
        return out, False

    def descendantTermIds(self, termId: str, tenantId: str = "default",
                          *, maxDepth: Optional[int] = None,
                          maxCount: Optional[int] = None) -> List[str]:
        """子孙闭包（传递子类/子属性）：确定性 BFS，环安全，可按 maxCount 封顶。"""
        descendants, _truncated = self._descendantScan(
            termId, tenantId=tenantId, maxDepth=maxDepth, maxCount=maxCount)
        return descendants

    def derivedAttributes(self, termId: str, tenantId: str = "default",
                          *, maxCount: int = 64) -> Optional[Dict[str, Any]]:
        """术语派生属性只读视图（AK-2）；未登记返回 None。

        OntoQL `#subclasses/#superclasses` 对应 descendants/ancestors；本仓无
        类-属性归属表，以 domain_terms/range_terms（含父属性继承）如实替代，
        不造第二份归属事实。
        """
        term = self.term(termId, tenantId=tenantId)
        if term is None:
            return None
        descendants, truncated = self._descendantScan(
            termId, tenantId=tenantId, maxCount=maxCount)
        children, _ = self._descendantScan(
            termId, tenantId=tenantId, maxDepth=1, maxCount=maxCount)
        return {
            "term_id": str(term.get("term_id") or ""),
            "kind": str(term.get("kind") or ""),
            "label": str(term.get("label") or ""),
            "ancestors": self.ancestorTermIds(termId, tenantId=tenantId),
            "descendants": descendants,
            "children": children,
            "truncated": bool(truncated),
            "domain_terms": self.domainOf(termId, tenantId=tenantId),
            "range_terms": self.rangeOf(termId, tenantId=tenantId),
            "disjoint_with": self.disjointWith(termId, tenantId=tenantId),
            "inverse_of": str(term.get("inverse_of") or ""),
            "symmetric": bool(term.get("symmetric")),
            "transitive": bool(term.get("transitive")),
        }

    def isSubtypeOf(self, termId: str, ancestorId: str, tenantId: str = "default",
                    _seen: Optional[set] = None) -> bool:
        """是否祖先的后代（AK-2 起与 ancestorTermIds 同源遍历）。"""
        if not termId or not ancestorId:
            return False
        return str(ancestorId) in self.ancestorTermIds(termId, tenantId=tenantId)

    def matchesDomain(self, termId: str, domainTerms: List[str],
                      tenantId: str = "default") -> bool:
        return any(termId == d or self.isSubtypeOf(termId, d, tenantId=tenantId)
                   for d in domainTerms)

    def maxCardinality(self, termId: str, tenantId: str = "default") -> Optional[int]:
        term = self.term(termId, tenantId=tenantId)
        return term.get("cardinality") if term else None

    def domainOf(self, termId: str, tenantId: str = "default",
                 _seen: Optional[set] = None) -> List[str]:
        """谓词定义域：本行声明 + 沿关系父属性（subproperty）继承的有效定义域。

        子属性继承了父属性的合法主语——父属性能接的主语，子属性写在哪儿都该能接。
        环由登记处拒，这里只留 _seen 兜底（防存量脏数据无限绕）。
        """
        seen = _seen or set()
        if termId in seen:
            return []
        seen.add(termId)
        term = self.term(termId, tenantId=tenantId) or {}
        own = list(term.get("domain_terms") or [])
        parent = str(term.get("parent_term_id") or "")
        if parent:
            for value in self.domainOf(parent, tenantId=tenantId, _seen=seen):
                if value not in own:
                    own.append(value)
        return own

    def rangeOf(self, termId: str, tenantId: str = "default",
                _seen: Optional[set] = None) -> List[str]:
        """谓词的值域：点名的那几个 + 按类别展开出来的那一批 + 沿父属性继承。

        `is_a` 只声明 `rangeKinds: ["concept"]`，于是加一种概念类型不需要动 `is_a` 一行；
        展开在读取时做，表里那一行保持声明形状。
        """
        seen = _seen or set()
        if termId in seen:
            return []
        seen.add(termId)
        term = self.term(termId, tenantId=tenantId) or {}
        declared = list(term.get("range_terms") or [])
        for kind in term.get("range_kinds") or []:
            declared.extend(t["term_id"] for t in self.terms(kind, tenantId=tenantId))
        parent = str(term.get("parent_term_id") or "")
        if parent:
            for value in self.rangeOf(parent, tenantId=tenantId, _seen=seen):
                if value not in declared:
                    declared.append(value)
        return sorted(set(declared))

    def disjointWith(self, termId: str, tenantId: str = "default") -> List[str]:
        term = self.term(termId, tenantId=tenantId) or {}
        return list(term.get("disjoint_with") or [])

    def requiredProps(self, termId: str, tenantId: str = "default") -> List[str]:
        term = self.term(termId, tenantId=tenantId) or {}
        return list(term.get("required_props") or [])

    def assertedTypesOf(self, agentId: str, subjectKey: str,
                        tenantId: str = "") -> List[str]:
        """主体被断言过的全部类型：列上那一个 + 所有 `is_a` 事实的客体。

        一个 `type_term_id` 列装不下"既是 A 又是 B"，而不相交判定要的正是这个同时性。
        """
        from neurova.core.tenant_db import TenantConnection
        from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

        types: List[str] = []
        single = self.subjectType(subjectKey, tenantId=tenantId)
        if single:
            types.append(single)
        currentClause, currentParams = self._store.currentFactWhereNamed()
        scope = TenantScope(str(tenantId or "default").strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        sql = (
            "SELECT object_term FROM knowledge_facts WHERE " + tenantSqlPredicate()
            + " AND agent_id = :agentId AND subject_key = :subjectKey"
            + " AND predicate_term_id = :predicate AND " + currentClause
        )
        with self._store._lock:
            try:
                rows = connection.fetchAll(sql, {
                    "agentId": agentId,
                    "subjectKey": subjectKey,
                    "predicate": IS_A_PREDICATE,
                    **currentParams,
                })
            finally:
                connection.close()
        types.extend(r["object_term"] for r in rows)
        return sorted(set(types))

    def subjectType(self, subjectKey: str, tenantId: str = "") -> Optional[str]:
        from neurova.core.tenant_db import TenantConnection
        from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

        scope = TenantScope(str(tenantId or "default").strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        sql = (
            "SELECT type_term_id FROM knowledge_subjects WHERE " + tenantSqlPredicate()
            + " AND subject_key = :subjectKey"
        )
        with self._store._lock:
            try:
                row = connection.fetchOne(sql, {"subjectKey": subjectKey})
            finally:
                connection.close()
        return row["type_term_id"] if row and row["type_term_id"] else None

    def activeFactsForPredicate(self, agentId: str, subjectKey: str,
                                predicateTermId: str, *,
                                tenantId: str) -> List[Dict[str, Any]]:
        from neurova.core.tenant_db import TenantConnection
        from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

        tenant = requireTenant(tenantId)
        scope = TenantScope(tenant)
        connection = TenantConnection(self._store.connection, scope=scope)
        currentClause, currentParams = self._store.currentFactWhereNamed()
        sql = (
            "SELECT * FROM knowledge_facts WHERE " + tenantSqlPredicate()
            + " AND agent_id = :agentId AND subject_key = :subjectKey"
            + " AND predicate_term_id = :predicateTermId AND " + currentClause
            + " ORDER BY recorded_at DESC, rowid DESC"
        )
        with self._store._lock:
            try:
                rows = connection.fetchAll(sql, {
                    "agentId": agentId,
                    "subjectKey": subjectKey,
                    "predicateTermId": predicateTermId,
                    **currentParams,
                })
            finally:
                connection.close()
        return [self._store._hydrate(r) for r in rows]

    def ensureSeedPredicates(self, tenantId: str = "default") -> int:
        """咽喉固定谓词的按租户轻量补种（写入首跳）：只看两条种子，不动枚举收编值。"""
        added = 0
        for spec in _SEED_TERMS:
            termId = str(spec["termId"])
            if self.term(termId, tenantId=tenantId) is not None:
                continue
            self.register(
                termId, spec["kind"], label=spec.get("label", ""),
                rangeKinds=spec.get("rangeKinds"),
                cardinality=spec.get("cardinality"),
                transitive=spec.get("transitive", False),
                module=spec.get("module", ""),
                tenantId=tenantId)
            added += 1
        return added

    def subjectKeysOfType(self, agentId: str, termIds: List[str],
                          tenantId: str = "default") -> List[str]:
        if not termIds:
            return []
        from neurova.core.tenant_db import TenantConnection
        from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

        scope = TenantScope(str(tenantId or "default").strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        params: Dict[str, Any] = {"agentId": agentId}
        placeholders: List[str] = []
        for index, termId in enumerate(termIds):
            key = "term%d" % index
            placeholders.append(":" + key)
            params[key] = termId
        sql = (
            "SELECT subject_key FROM knowledge_subjects WHERE " + tenantSqlPredicate()
            + " AND agent_id = :agentId AND type_term_id IN (" + ",".join(placeholders) + ")"
        )
        with self._store._lock:
            try:
                rows = connection.fetchAll(sql, params)
            finally:
                connection.close()
        return [r["subject_key"] for r in rows]


def legacyGraphTerms() -> List[Dict[str, Any]]:
    """图谱那两个 Enum 的值一次性收编成表里的行（工单 018）。

    收编之后枚举退成**读兼容层**：加一种类型是往表里 INSERT 一行，不是改 Python 发一版。
    两个枚举都有 `custom`，而术语 id 是全表唯一的——它是"认不出的兜底标记"，不是一种类型，
    所以两边都不进表：进表就等于让一个 concept 和一个 relation 抢同一个 id。
    惰性导入是刻意的——知识层不在 import 期拽住认知层，且这里只读值不读行为。
    """
    from neurova.cognitive_layers.knowledge_graph.manager import NodeType, RelationType

    def _values(enumCls):
        return [t.value for t in enumCls if t.value != "custom"]

    return ([{"termId": v, "kind": "concept", "label": v, "module": "core"} for v in _values(NodeType)]
            + [{"termId": v, "kind": "relation", "label": v, "module": "core"} for v in _values(RelationType)])


def seedBuiltinTerms(registry: "OntologyTermRegistry", tenantId: str = "default") -> int:
    """补齐咽喉固定的谓词与图谱遗留类型；**已登记的行一律不动**。

    走 `seedMissing` 而不是 `registerMany`：播种的语义是"缺什么补什么"，
    而 `register` 那套是 INSERT OR REPLACE。用后者意味着每次构造注册表都把
    写入方登记过的 domain/range/cardinality 抹掉，本体硬拒随之无依据可判。

    显式种子优先于枚举收编值：同一个 `term_id` 不同时出现在两份清单里。
    否则"谁定这一行"就取决于拼接顺序——`is_a` 两边都有，枚举那份是裸值、种子那份
    带值域声明，拼接顺序一变，值域声明就被裸值顶掉（只补缺的语义是"先登记的为准"，
    而清单内部谁先谁后不该是语义）。去掉重复后两份清单互补，谁先写结论都一样。

    自 v25 起按租户播种：非 default 租户的种子由咽喉写入首跳按本租户幂等补齐。
    """
    declared = {str(spec["termId"]) for spec in _SEED_TERMS}
    return registry.seedMissing(
        [t for t in legacyGraphTerms() if str(t["termId"]) not in declared] + _SEED_TERMS,
        tenantId=tenantId, recordChange=False)


def versionedIri(termId: str, version: str, namespace: str = "") -> str:
    """冻结版本导出 IRI（B10 L2）：`<namespace>/<version>/<term>`；默认命名空间
    与 turtle.NAMESPACE 同基座。默认导出仍走 `kbg:<term>`（不带版本段），
    本 helper 只在需要冻结版本时使用。"""
    from .turtle import NAMESPACE as _NS

    base = (namespace or _NS).rstrip("/")
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(termId or "_"))
    return "%s/%s/%s" % (base, str(version or ""), safe)


def qualifierSchemaOf(registry: Any, predicate: str, tenantId: str = "default") -> Dict[str, Any]:
    """谓词的限定关系 schema（B11）：未声明返回 {}（qualifier 自由 JSON，存量零漂移）。"""
    term = registry.term(predicate, tenantId=tenantId)
    return dict(term.get("qualifier_schema") or {}) if term else {}


def tenantScopedIri(tenantId: str, termId: str) -> str:
    """跨租户导出的 IRI：带租户段 `kbg:<tenant>_<id>`，同 id 跨租户不互撞
    （升级计划 §12.7 设计 2）。单租户导出不带段。"""
    safeTenant = re.sub(r"[^A-Za-z0-9_.-]", "_", str(tenantId or "default"))
    safeTerm = re.sub(r"[^A-Za-z0-9_.-]", "_", str(termId or "_"))
    return "kbg:%s_%s" % (safeTenant, safeTerm)
