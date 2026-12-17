"""SHACL shapes 导出（B12 L7）：形状注册表 → sh: 词汇，互操作声明。

不引第三方 SHACL 引擎（§6）；导出的是注册表里用户 shape 的镜像，
内置 6 项校验不重复导出（它们是写面判据，不是数据形状）。

OC-4 语义对齐：
- 值约束（in/pattern/datatype）在 relation 目标上直接挂 targetObjectsOf 的 NodeShape；
- 计数约束（minCount/maxCount）必须走 PropertyShape（sh:path + sh:property），
  否则 pyshacl 报 ConstraintLoadError；concept 目标（targetClass + path）同样走
  PropertyShape 校验该路径的值/计数；
- class 语义按主体被断言类型（native）→ targetSubjectsOf / targetClass 上的
  NodeShape sh:class，与 native 对齐；
- pattern 按 native 的前缀匹配（re.match）导出为 ^(?:pattern)，避免 SHACL 搜索语义错位；
- in 的字符串值必须加引号，否则导出的 Turtle 非法。
"""

from __future__ import annotations

from typing import Any, Dict, List

from ..shapes import DATATYPE_PATTERNS, ShapeRegistry
from ..turtle import LANG


def _inList(values: List[Any]) -> str:
    # 投影 facts 段的所有客体字面量都带 LANG（"High"@zh）；sh:in 必须同形才命中
    return "( %s )" % " ".join(
        "%s@%s" % (jsonQuote(v), LANG) for v in values)


def _valueConstraintLines(kind: str, constraint: Dict[str, Any]) -> List[str]:
    if kind == "in":
        return ["sh:in %s" % _inList(list(constraint.get("values") or []))]
    if kind == "pattern":
        pattern = str(constraint.get("pattern") or "")
        return ["sh:pattern %s" % jsonQuote("^(?:%s)" % pattern)]
    if kind == "datatype":
        datatype = str(constraint.get("datatype") or "").strip()
        pattern = DATATYPE_PATTERNS.get(datatype, DATATYPE_PATTERNS["text"])
        return ["sh:pattern %s" % jsonQuote(pattern)]
    return []


def _propertyShapeLines(shape: Dict[str, Any], propIri: str,
                        pathPredicate: str) -> List[str]:
    kind = shape["constraint_kind"]
    constraint = shape["constraint"] or {}
    if kind in ("minCount", "maxCount"):
        constraintLines = ["sh:%s %s" % (kind, int(constraint.get(kind) or 0))]
    else:
        constraintLines = _valueConstraintLines(kind, constraint)
    lines = [
        "%s rdf:type sh:PropertyShape ;" % propIri,
        "  sh:path kbg:%s ;" % pathPredicate,
    ]
    lines += ["  %s ;" % line for line in constraintLines]
    lines += [
        "  sh:severity sh:%s ;" % shape["severity"].capitalize(),
        "  sh:message %s ." % jsonQuote(shape["message"]),
    ]
    return lines


def exportShaclShapes(store: Any, tenantId: str = "default") -> str:
    shapes = ShapeRegistry(store).list(tenantId=tenantId, enabledOnly=False)
    lines = [
        "@prefix sh: <http://www.w3.org/ns/shacl#> .",
        "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .",
        "@prefix kbg: <https://neurova.local/knowledge/> .",
        "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .",
    ]
    for shape in shapes:
        nodeIri = "kbg:shape_%s" % shape["shape_id"]
        propIri = nodeIri + "_prop"
        targetKind = str(shape.get("target_kind") or "")
        target = str(shape.get("target_term_id") or "")
        kind = shape["constraint_kind"]
        constraint = shape["constraint"] or {}
        pathPredicate = str((shape.get("path") or {}).get("predicate") or "").strip()
        nodeLines: List[str] = []
        propLines: List[str] = []

        if targetKind == "concept":
            if not pathPredicate:
                continue
            nodeLines = [
                "%s rdf:type sh:NodeShape ;" % nodeIri,
                "  sh:targetClass kbg:%s ;" % target,
            ]
            if kind == "class":
                nodeLines += [
                    "  sh:class kbg:%s ;" % constraint.get("class"),
                    "  sh:severity sh:%s ;" % shape["severity"].capitalize(),
                    "  sh:message %s ." % jsonQuote(shape["message"]),
                ]
            else:
                nodeLines.append("  sh:property %s ." % propIri)
                propLines = _propertyShapeLines(shape, propIri, pathPredicate)
        elif targetKind == "relation":
            if kind == "class":
                nodeLines = [
                    "%s rdf:type sh:NodeShape ;" % nodeIri,
                    "  sh:targetSubjectsOf kbg:%s ;" % target,
                    "  sh:class kbg:%s ;" % constraint.get("class"),
                    "  sh:severity sh:%s ;" % shape["severity"].capitalize(),
                    "  sh:message %s ." % jsonQuote(shape["message"]),
                ]
            elif kind in ("minCount", "maxCount"):
                nodeLines = [
                    "%s rdf:type sh:NodeShape ;" % nodeIri,
                    "  sh:targetSubjectsOf kbg:%s ;" % target,
                    "  sh:property %s ." % propIri,
                ]
                propLines = _propertyShapeLines(shape, propIri, target)
            else:
                nodeLines = [
                    "%s rdf:type sh:NodeShape ;" % nodeIri,
                    "  sh:targetObjectsOf kbg:%s ;" % target,
                ]
                for cLine in _valueConstraintLines(kind, constraint):
                    nodeLines.append("  %s ;" % cLine)
                nodeLines += [
                    "  sh:severity sh:%s ;" % shape["severity"].capitalize(),
                    "  sh:message %s ." % jsonQuote(shape["message"]),
                ]
        else:
            continue

        lines.extend(nodeLines)
        lines.extend(propLines)
    return "\n".join(lines) + "\n"


def jsonQuote(text: Any) -> str:
    return '"%s"' % str(text or "").replace("\\", "\\\\").replace('"', '\\"')
