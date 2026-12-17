# -*- coding: utf-8 -*-
"""RDF/XML 导入面（specs/2026-11-12 §18 C1）：无损往返与 inert 姿态。

- **inert 姿态**：导入的 SHACL/OWL 公理存为原始字节但**不执行**（不注册规则、
  不挂 shapes、不改判定逻辑）——与 admission"抽取只当候选"原则同构，落在导入面。
- **字节级往返**：保留原始字节＋不支持语句（导出时全量图＋原始字节引用）。
- **安全边界**：DOCTYPE/实体展开显式拒（XXE 面收窄）；资源上限超限显式拒。
- rdflib 可选生产依赖（D8 同款——惰性 import＋fail-soft，未装显式 not_supported）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

#: 导入原始字节上限（bytes）
MAX_IMPORT_BYTES = 5 * 1024 * 1024
#: 解析后三元组上限
MAX_IMPORT_TRIPLES = 10000

_FORBIDDEN_PATTERNS = ("<!DOCTYPE", "<!ENTITY", "ENTITY")


class RdfImportNotSupported(RuntimeError):
    """rdflib 未安装——显式 not_supported。"""


class RdfImportSecurityError(ValueError):
    """DOCTYPE/实体展开等安全拒绝。"""


class RdfImportLimitError(ValueError):
    """资源上限超限显式拒。"""


class RdfImportResult:
    """导入结果：三元组＋原始字节＋不支持语句＋inert 声明＋SHA-256 引用。"""

    def __init__(self) -> None:
        self.triples: List[Dict[str, str]] = []
        self.original_bytes: bytes = b""
        self.unsupported: List[str] = []
        self.inert = True
        self.triple_count = 0
        # sha256 不另存字段：只读属性从 original_bytes 现算（单一事实源，
        # 实例属性赋值会与只读 property 冲突——465ef81fe 引入的隐患在此根修）

    @property
    def sha256(self) -> str:
        import hashlib
        return hashlib.sha256(self.original_bytes).hexdigest()


def importRdfXml(data: bytes, agentId: str = "default",
                 tenantId: str = "default") -> RdfImportResult:
    """RDF/XML 导入（inert 姿态）：解析＋保留原始字节＋安全边界。

    - DOCTYPE/ENTITY 声明显式拒（XXE 面收窄——RdfImportSecurityError）
    - 字节数超 MAX_IMPORT_BYTES / 三元组数超 MAX_IMPORT_TRIPLES 显式拒
    - rdflib 未装 → RdfImportNotSupported（诚实形态）
    - 返回 RdfImportResult（triple list＋原始字节＋unsupported＋inert=True）"""
    if len(data) > MAX_IMPORT_BYTES:
        raise RdfImportLimitError(
            "导入字节数 %d 超上限 %d" % (len(data), MAX_IMPORT_BYTES))
    # 安全预检：DOCTYPE/ENTITY 文本级扫描（在 XML 解析器之前拦截）
    text = data[:min(len(data), 4096)].decode("utf-8", errors="replace")
    for pattern in _FORBIDDEN_PATTERNS:
        if pattern in text.upper():
            raise RdfImportSecurityError(
                "RDF/XML 含 %s 声明（XXE 安全面收窄——显式拒，不传给解析器）" % pattern)
    result = RdfImportResult()
    result.original_bytes = data
    if not _rdflibAvailable():
        raise RdfImportNotSupported(
            "rdflib 未安装：RDF/XML 导入显式 not_supported（D8 可选生产依赖同款）")
    import rdflib

    graph = rdflib.Graph()
    try:
        graph.parse(data=data, format="xml")
    except Exception as exc:
        raise ValueError("RDF/XML 解析失败：%s" % exc)
    if len(graph) > MAX_IMPORT_TRIPLES:
        raise RdfImportLimitError(
            "解析三元组 %d 超上限 %d" % (len(graph), MAX_IMPORT_TRIPLES))
    for subj, pred, obj in graph:
        result.triples.append({
            "subject": str(subj),
            "predicate": str(pred),
            "object": str(obj),
        })
    result.triple_count = len(result.triples)
    # inert 姿态声明：不执行 OWL/SHACL——unsupported 清单记录非标三元组
    _owlShacl = ("http://www.w3.org/2002/07/owl#",
                 "http://www.w3.org/ns/shacl#")
    for t in result.triples:
        if any(t["predicate"].startswith(ns) for ns in _owlShacl):
            result.unsupported.append(
                "%s %s %s" % (t["subject"][:60], t["predicate"][:60],
                              t["object"][:60]))
    return result


def summarizeRdfImport(result: RdfImportResult, limit: int = 200) -> Dict[str, Any]:
    """只读导入摘要（OC-5 审阅面）：分类 OWL/SHACL 候选与命名空间/谓词计数。

    不注册术语/规则/形状、不写任何业务表；输出条目有界并带 *_total/truncated。
    """
    cap = max(1, min(int(limit or 200), 2000))
    rdfType = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
    rdfsSubClass = "http://www.w3.org/2000/01/rdf-schema#subClassOf"
    rdfsSubProp = "http://www.w3.org/2000/01/rdf-schema#subPropertyOf"
    owlNs = "http://www.w3.org/2002/07/owl#"
    shNs = "http://www.w3.org/ns/shacl#"
    predicates: Dict[str, int] = {}
    namespaces: Dict[str, int] = {}
    owl = {
        "class_count": 0, "object_property_count": 0, "datatype_property_count": 0,
        "sub_class_of": 0, "sub_property_of": 0, "disjoint_with": 0,
        "inverse_of": 0, "restriction_count": 0,
    }
    shacl = {
        "node_shape_count": 0, "property_shape_count": 0,
        "target_class": 0, "target_objects_of": 0, "target_subjects_of": 0,
    }
    for triple in result.triples:
        subject = str(triple.get("subject") or "")
        predicate = str(triple.get("predicate") or "")
        obj = str(triple.get("object") or "")
        predicates[predicate] = predicates.get(predicate, 0) + 1
        for term in (subject, predicate, obj):
            if not term.startswith("http"):
                continue
            cut = max(term.rfind("#"), term.rfind("/"))
            if cut > term.find("://") + 2:
                ns = term[:cut + 1]
                namespaces[ns] = namespaces.get(ns, 0) + 1
        if predicate == rdfType and obj == owlNs + "Class":
            owl["class_count"] += 1
        elif predicate == rdfType and obj == owlNs + "ObjectProperty":
            owl["object_property_count"] += 1
        elif predicate == rdfType and obj == owlNs + "DatatypeProperty":
            owl["datatype_property_count"] += 1
        elif predicate == rdfType and obj == owlNs + "Restriction":
            owl["restriction_count"] += 1
        elif predicate == rdfType and obj == shNs + "NodeShape":
            shacl["node_shape_count"] += 1
        elif predicate == rdfType and obj == shNs + "PropertyShape":
            shacl["property_shape_count"] += 1
        elif predicate == rdfsSubClass:
            owl["sub_class_of"] += 1
        elif predicate == rdfsSubProp:
            owl["sub_property_of"] += 1
        elif predicate == owlNs + "disjointWith":
            owl["disjoint_with"] += 1
        elif predicate == owlNs + "inverseOf":
            owl["inverse_of"] += 1
        elif predicate == shNs + "targetClass":
            shacl["target_class"] += 1
        elif predicate == shNs + "targetObjectsOf":
            shacl["target_objects_of"] += 1
        elif predicate == shNs + "targetSubjectsOf":
            shacl["target_subjects_of"] += 1
    unsupported = list(result.unsupported or [])
    predRows = [{"iri": iri, "count": count} for iri, count in sorted(
        predicates.items(), key=lambda item: (-item[1], item[0]))]
    nsRows = [{"namespace": ns, "count": count} for ns, count in sorted(
        namespaces.items(), key=lambda item: (-item[1], item[0]))]
    return {
        "triple_count": result.triple_count,
        "inert": bool(result.inert),
        "sha256": result.sha256,
        "unsupported_total": len(unsupported),
        "unsupported": unsupported[:cap],
        "unsupported_truncated": len(unsupported) > cap,
        "owl": owl,
        "shacl": shacl,
        "predicates": predRows[:cap],
        "predicates_total": len(predRows),
        "predicates_truncated": len(predRows) > cap,
        "namespaces": nsRows[:cap],
        "namespaces_total": len(nsRows),
        "namespaces_truncated": len(nsRows) > cap,
    }


def _rdflibAvailable() -> bool:
    try:
        import rdflib  # noqa: F401
        return True
    except ImportError:
        return False
