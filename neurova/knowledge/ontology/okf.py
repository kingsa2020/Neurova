# -*- coding: utf-8 -*-
"""UO-8：Open Knowledge Format (OKF) v0.2 兼容层。

公开规范（研究参考，仅作背景，不是事实源）：OKF v0.2——一个 bundle 是目录树，
每个概念一个 Markdown 文件（路径去掉 `.md` 即概念 id），文件以 YAML frontmatter
开头；按 §11 合规判据：除保留文件名外每个 `.md` 必须有可解析 frontmatter 且
`type` 非空；保留文件名 `index.md`/`log.md` 按 §8/§9 校验（根 `index.md` 的
frontmatter 仅可含 `okf_version`；`log.md` 日期标题为 `YYYY-MM-DD`）；未知 `type`、
未知额外键、缺可选族不得拒绝。

本仓映射（单一事实源在 `interop_common.py`）：

- 术语 → `terms/<id>.md`，规则 → `rules/<id>.md`，根 `index.md` 声明 `okf_version`；
- 标准 frontmatter 字段 `type` / `title` / `description` / `resource` / `tags`；
- 本仓全字段进 `neurova` 扩展窗（OKF 允许生产者自定义键，消费方须保留）；
- body 使用 Markdown 标题与相对链接（父类/定义域/值域/逆关系/不相交）；
- 导出确定性（无时间戳、无随机量）；导入缺省 dry-run，apply 走既有本体流水线；
- 非本仓来源的 OKF 概念（无 `neurova` 负载）如实跳过并计数，不臆造术语。

诚实边界：实现按公开规范形状做转换与 §11 合规校验 + 往返契约测试，不声称通过
官方参考实现认证。`OKF_VERSION` 随规范 minor 版本更新。
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Tuple

import yaml

from neurova.knowledge.ontology.interop_common import (
    orderSpecsForApply,
    preflightSpecs,
    specFromPayload,
    termPayload,
)
from neurova.knowledge.ontology.term_registry import (
    NAMESPACE_REGISTRY,
    OntologyTermRegistry,
)
from neurova.knowledge.ontology.turtle import NAMESPACE as PUBLIC_NAMESPACE

OKF_VERSION = "0.2"
OKF_BUNDLE_FORMAT = "neurova-okf-bundle/1"
_RESERVED = ("index.md", "log.md")
_LOG_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SLUG_BAD = re.compile(r"[^A-Za-z0-9_-]")
_KIND_TYPE = {
    "concept": "Ontology Concept",
    "relation": "Ontology Relation",
    "property": "Ontology Property",
}


def conceptPath(kind: str, rawId: str, used: Optional[set] = None) -> str:
    """概念 id → bundle 相对路径（可读 slug；碰撞时附原文哈希短码）。"""
    raw = str(rawId or "").strip()
    slug = _SLUG_BAD.sub("_", raw) or "_"
    path = "%s/%s.md" % (kind, slug)
    if used is not None and path in used:
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
        path = "%s/%s_%s.md" % (kind, slug, digest)
    return path


def parseOkfDocument(text: str) -> Tuple[Dict[str, Any], str]:
    """Markdown 文本 → (YAML frontmatter dict, body)。缺失/坏形显式报错。"""
    raw = str(text or "")
    lines = raw.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise ValueError("缺少可解析的 YAML frontmatter（首行须为 ---）")
    closeIndex = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            closeIndex = index
            break
    if closeIndex is None:
        raise ValueError("缺少可解析的 YAML frontmatter（未闭合的 ---）")
    frontmatterText = "".join(lines[1:closeIndex])
    try:
        frontmatter = yaml.safe_load(frontmatterText) or {}
    except yaml.YAMLError as exc:
        raise ValueError("缺少可解析的 YAML frontmatter：%s" % exc) from exc
    if not isinstance(frontmatter, dict):
        raise ValueError("缺少可解析的 YAML frontmatter（不是映射）")
    body = "".join(lines[closeIndex + 1:])
    return frontmatter, body


def _dumpDocument(frontmatter: Dict[str, Any], body: str) -> str:
    head = yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False,
                          default_flow_style=False)
    return "---\n%s---\n\n%s" % (head, body.rstrip() + "\n")


def _oneLine(text: str) -> str:
    return " ".join(str(text or "").split())


def _resourceIri(term: Dict[str, Any]) -> str:
    namespace = str(term.get("namespace") or "")
    base = str(term.get("iri_base") or "") or NAMESPACE_REGISTRY.get(
        namespace, PUBLIC_NAMESPACE)
    return "%s/%s" % (base.rstrip("/"), str(term.get("term_id") or ""))


def _termFrontmatter(term: Dict[str, Any], title: str, description: str,
                     tags: List[str]) -> Dict[str, Any]:
    frontmatter: Dict[str, Any] = {
        "type": _KIND_TYPE.get(str(term.get("kind") or ""), "Ontology Concept"),
        "title": title,
    }
    if description:
        frontmatter["description"] = description
    frontmatter["resource"] = _resourceIri(term)
    if tags:
        frontmatter["tags"] = tags
    frontmatter["neurova"] = termPayload(term)
    return frontmatter


def _termBody(term: Dict[str, Any], title: str, description: str,
              pathsByTerm: Dict[str, str],
              termsById: Dict[str, Dict[str, Any]]) -> str:
    lines = ["# %s" % title, ""]
    if description:
        lines += [description, ""]
    links: List[str] = []

    def _link(prefix: str, targetId: str) -> None:
        targetPath = pathsByTerm.get(targetId)
        if not targetPath:
            return
        target = termsById.get(targetId) or {}
        targetLabel = str(target.get("label") or targetId)
        links.append("- %s：[%s](../%s)" % (prefix, targetLabel, targetPath))

    parent = str(term.get("parent_term_id") or "")
    if parent:
        _link("父类", parent)
    for field, prefix in (("domain_terms", "定义域"), ("range_terms", "值域"),
                          ("disjoint_with", "不相交")):
        for targetId in term.get(field) or []:
            _link(prefix, str(targetId or ""))
    inverse = str(term.get("inverse_of") or "")
    if inverse:
        _link("逆关系", inverse)
    if links:
        lines += ["## 关联", ""] + links + [""]
    return "\n".join(lines).rstrip() + "\n"


def _rulePayload(engine: Any, row: Dict[str, Any]) -> Dict[str, Any]:
    body = list(row.get("body") or [])
    toAuthoring = getattr(engine, "toAuthoringBody", None)
    if callable(toAuthoring):
        try:
            body = list(toAuthoring(body))
        except Exception:  # noqa: BLE001 - 已是 authoring 形时保持原样
            pass
    return {
        "rule_id": str(row.get("rule_id") or ""),
        "head_predicate": str(row.get("head_predicate") or ""),
        "head_subject_var": str(row.get("head_subject_var") or "X"),
        "head_object_const": str(row.get("head_object_const") or ""),
        "body": body,
        "negated_predicates": list(row.get("negated_predicates") or []),
        "materialization": str(row.get("materialization") or "observe"),
        "enabled": bool(row.get("enabled", True)),
        "version": str(row.get("version") or "v1"),
    }


def exportOkfBundle(store: Any, tenantId: str = "default") -> Dict[str, str]:
    """本体 → OKF bundle（`{相对路径: 文件文本}`；确定性）。"""
    from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine

    tenant = str(tenantId or "default")
    terms = OntologyTermRegistry(store).terms(tenantId=tenant)
    engine = ForwardChainingEngine(store)
    rules = engine.rules(tenantId=tenant)
    termsById = {str(t.get("term_id")): t for t in terms}

    usedPaths: set = set()
    pathsByTerm: Dict[str, str] = {}
    for term in terms:
        path = conceptPath("terms", str(term.get("term_id") or ""), usedPaths)
        usedPaths.add(path)
        pathsByTerm[str(term.get("term_id") or "")] = path

    files: Dict[str, str] = {}
    indexLines: List[str] = []
    for term in sorted(terms, key=lambda item: str(item.get("term_id") or "")):
        termId = str(term.get("term_id") or "")
        path = pathsByTerm[termId]
        title = str(term.get("label") or termId)
        definition = str(term.get("definition") or "")
        description = _oneLine(definition or title)
        tags = sorted({
            *[str(a) for a in (term.get("aliases") or []) if str(a).strip()],
            str(term.get("kind") or ""),
            *([str(term.get("module"))] if str(term.get("module") or "") else []),
        })
        frontmatter = _termFrontmatter(term, title, description, tags)
        body = _termBody(term, title, definition, pathsByTerm, termsById)
        files[path] = _dumpDocument(frontmatter, body)
        indexLines.append("* [%s](%s) - %s" % (title, path, description))

    rulePaths: List[str] = []
    for row in sorted(rules, key=lambda item: str(item.get("rule_id") or "")):
        ruleId = str(row.get("rule_id") or "")
        path = conceptPath("rules", ruleId, usedPaths)
        usedPaths.add(path)
        rulePaths.append(path)
        payload = _rulePayload(engine, row)
        description = "规则 %s → %s" % (payload["head_subject_var"],
                                       payload["head_predicate"])
        frontmatter = {
            "type": "Ontology Rule",
            "title": ruleId,
            "description": description,
            "tags": ["rule", "ontology"],
            "neurova": payload,
        }
        body = "\n".join([
            "# %s" % ruleId,
            "",
            description,
            "",
            "## 规则体",
            "",
            "```json",
            json.dumps(payload["body"], ensure_ascii=False, indent=1),
            "```",
            "",
        ])
        files[path] = _dumpDocument(frontmatter, body)

    indexBody: List[str] = ["# Neurova Ontology Bundle", "", "## Concepts", ""]
    indexBody += indexLines
    if rulePaths:
        indexBody += ["", "## Rules", ""]
        for path in rulePaths:
            fm, _ = parseOkfDocument(files[path])
            indexBody.append("* [%s](%s) - %s"
                             % (fm.get("title", path), path, fm.get("description", "")))
    root = _dumpDocument({"okf_version": OKF_VERSION}, "\n".join(indexBody) + "\n")
    return {"index.md": root, **{path: files[path] for path in sorted(files)}}


def validateOkfBundle(bundle: Any) -> Dict[str, Any]:
    """按 OKF v0.2 §11 校验 bundle；返回 `{conformant, findings, ...}`。"""
    findings: List[Dict[str, str]] = []
    conceptCount = 0
    declaredVersion: Optional[str] = None
    if not isinstance(bundle, dict):
        return {
            "conformant": False,
            "findings": [{"path": "", "severity": "error",
                          "message": "bundle 必须是 {路径: 文本} 映射"}],
            "conceptCount": 0,
            "okfVersion": OKF_VERSION,
        }
    for path in sorted(bundle):
        text = bundle.get(path)
        if not isinstance(path, str) or not path.endswith(".md"):
            continue
        if not isinstance(text, str):
            findings.append({"path": str(path), "severity": "error",
                             "message": "%s 内容必须是字符串" % path})
            continue
        base = path.rsplit("/", 1)[-1]
        if base == "index.md":
            if path == "index.md":
                if text.lstrip().startswith("---"):
                    try:
                        frontmatter, _body = parseOkfDocument(text)
                    except ValueError as exc:
                        findings.append({"path": path, "severity": "error",
                                         "message": "%s %s" % (path, exc)})
                        continue
                    extra = set(frontmatter) - {"okf_version"}
                    if extra:
                        findings.append({
                            "path": path, "severity": "error",
                            "message": "index.md 根文件 frontmatter 只允许 okf_version，"
                                       "发现: %s" % sorted(extra),
                        })
                    version = frontmatter.get("okf_version")
                    if version is not None and (not isinstance(version, str) or not version.strip()):
                        findings.append({"path": path, "severity": "error",
                                         "message": "index.md okf_version 必须是非空字符串"})
                    elif isinstance(version, str):
                        declaredVersion = version
            elif text.lstrip().startswith("---"):
                findings.append({
                    "path": path, "severity": "error",
                    "message": "%s index.md 不承载 frontmatter（仅根 index.md 可带 okf_version）"
                               % path,
                })
            continue
        if base == "log.md":
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith("## "):
                    heading = stripped[3:].strip()
                    if not _LOG_DATE.match(heading):
                        findings.append({
                            "path": path, "severity": "error",
                            "message": "%s log.md 日期标题必须是 YYYY-MM-DD，收到: %s"
                                       % (path, heading),
                        })
                        break
            continue
        try:
            frontmatter, _body = parseOkfDocument(text)
        except ValueError as exc:
            findings.append({"path": path, "severity": "error",
                             "message": "%s %s" % (path, exc)})
            continue
        conceptType = frontmatter.get("type")
        if not isinstance(conceptType, str) or not conceptType.strip():
            findings.append({"path": path, "severity": "error",
                             "message": "%s frontmatter 缺少非空 type 字段" % path})
            continue
        conceptCount += 1
    return {
        "conformant": not findings,
        "findings": findings,
        "conceptCount": conceptCount,
        "okfVersion": declaredVersion or OKF_VERSION,
    }


def _ruleSpecFromPayload(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    ruleId = str(payload.get("rule_id") or payload.get("ruleId") or "").strip()
    headPredicate = str(payload.get("head_predicate")
                        or payload.get("headPredicate") or "").strip()
    if not ruleId or not headPredicate:
        return None
    return {
        "ruleId": ruleId,
        "headPredicate": headPredicate,
        "headSubjectVar": str(payload.get("head_subject_var")
                              or payload.get("headSubjectVar") or "X"),
        "headObjectConst": str(payload.get("head_object_const")
                               or payload.get("headObjectConst") or ""),
        "body": list(payload.get("body") or []),
        "materialization": str(payload.get("materialization") or "observe"),
        "enabled": bool(payload.get("enabled", True)),
        "version": str(payload.get("version") or "v1"),
    }


def importOkfBundle(store: Any, bundle: Any, tenantId: str = "default",
                    apply: bool = False, createdBy: str = "",
                    reason: str = "") -> Dict[str, Any]:
    """OKF bundle → 本体流水线批。缺省 dry-run（零落库），apply 整批成版。"""
    from neurova.knowledge.ontology.pipeline import OntologyPipeline
    from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine

    if not isinstance(bundle, dict):
        raise ValueError("OKF bundle 必须是 {路径: 文本} 映射")
    report = validateOkfBundle(bundle)
    if not report["conformant"]:
        detail = "; ".join(str(item.get("message")) for item in report["findings"][:3])
        raise ValueError("OKF bundle 不合规: %s" % detail)
    tenant = str(tenantId or "default")

    termSpecs: List[Dict[str, Any]] = []
    ruleSpecs: List[Dict[str, Any]] = []
    skipped = 0
    seenIds: set = set()
    for path in sorted(bundle):
        if not path.endswith(".md") or path.rsplit("/", 1)[-1] in _RESERVED:
            continue
        frontmatter, _body = parseOkfDocument(bundle[path])
        payload = frontmatter.get("neurova")
        if not isinstance(payload, dict):
            skipped += 1
            continue
        if payload.get("rule_id") or payload.get("ruleId"):
            ruleSpec = _ruleSpecFromPayload(payload)
            if ruleSpec is None:
                skipped += 1
                continue
            ruleSpecs.append(ruleSpec)
            continue
        kind = str(payload.get("kind") or "")
        termId = str(payload.get("term_id") or payload.get("termId") or "").strip()
        if kind not in _KIND_TYPE or not termId:
            skipped += 1
            continue
        if termId in seenIds:
            raise ValueError("OKF bundle 术语 id 重复: %s" % termId)
        seenIds.add(termId)
        spec = specFromPayload(payload)
        spec["termId"] = termId
        spec["kind"] = kind
        spec["label"] = str(payload.get("label") or frontmatter.get("title") or termId)
        spec["definition"] = str(payload.get("definition")
                                 or frontmatter.get("description") or "")
        termSpecs.append(spec)

    termSpecs = orderSpecsForApply(termSpecs)
    preflight = preflightSpecs(store, tenant, termSpecs)
    base = {
        "documentKind": "okf_bundle",
        "okfVersion": report["okfVersion"],
        "terms": len(termSpecs),
        "rules": len(ruleSpecs),
        "skipped": skipped,
        "preflight": preflight,
    }
    if not apply:
        return {**base, "accepted": False, "dry_run": True,
                "note": "dry-run 未落库；apply=true 经本体流水线整批成版"}
    if preflight:
        return {**base, "accepted": False,
                "note": "预检有 finding，拒绝成版（零落盘）"}
    registry = OntologyTermRegistry(store)
    engine = ForwardChainingEngine(store)
    pipeline = OntologyPipeline(store, registry=registry, engine=engine)
    result = pipeline.run(
        agentId="default", tenantId=tenant,
        termUpserts=termSpecs, ruleRegistrations=ruleSpecs, factCandidates=[],
        createdBy=createdBy, reason=reason or "OKF bundle 导入",
    )
    result.update(base)
    return result


__all__ = [
    "OKF_BUNDLE_FORMAT",
    "OKF_VERSION",
    "conceptPath",
    "exportOkfBundle",
    "importOkfBundle",
    "parseOkfDocument",
    "validateOkfBundle",
]
