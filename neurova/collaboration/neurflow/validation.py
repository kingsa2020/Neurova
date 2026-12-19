"""
节点配置与工作流输入校验器 — 执行前硬失败拦截（画布“节点数据异常”弹窗数据源）

背景：节点配置缺失时 executor 要么返回 failed（带病跑到最后，问题被吞），
要么运行时抛错。执行前集中校验收集全图问题：run 端点 400 返回
{[{node_id, label, type, message}...]}（缺失字段级），前端弹窗逐条展示。

规则覆盖 executor 硬性需求（"缺少 X 无法执行"）；condition 有默认值
（expression 空 = "True"）不告警；动态 tool:/skill: 节点执行器自适应不校验。

工作流输入契约（start 节点 inputs_schema / fields）的唯一解析与校验实现在本模块：
- startInputFields：归一两种声明形态（fields 列表优先；inputs_schema dict 等价）；
- validateWorkflowInputs：必填缺失与基础类型错显式报错。
消费方：executor、execute API、workflow_as_tool、builtin:subflow 同一来源。
"""
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .models import WorkflowDefinition


@dataclass
class NodeConfigIssue:
    """节点配置缺失issue（字段级）"""

    node_id: str
    label: str
    type: str
    missing: List[str] = field(default_factory=list)
    message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "node_id": self.node_id,
            "label": self.label,
            "type": self.type,
            "missing": self.missing,
            "message": self.message,
        }


def _is_empty(value: Any) -> bool:
    """空值判定：None / 空串 / 空白串；0 与 False 合法。"""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    return False


# 特例规则：type -> [(config 键, 描述)]；键空即缺失
_SPECIAL_RULES: Dict[str, List[tuple]] = {
    "builtin:llm": [("prompt", "提示词")],
    "builtin:variable": [("name", "变量名")],
    "builtin:transform": [("expression", "转换表达式")],
    "builtin:subflow": [("workflow_id", "目标工作流 ID")],
    "builtin:agent": [("agent_id", "Agent ID"), ("task", "任务描述")],
    "builtin:approval": [("approver", "审批人")],
    "builtin:human_input": [("prompt", "提示信息")],
}


def validate_node_configs(workflow: WorkflowDefinition) -> List[NodeConfigIssue]:
    """收集全图节点配置缺失；返回 issue 列表（空=可通过）。"""
    issues: List[NodeConfigIssue] = []
    for node in workflow.nodes:
        config = node.config or {}
        missing: List[str] = []
        # 通用：config 内已登记的必填语义键（覆盖前端默认空对象的情况）
        rules = _SPECIAL_RULES.get(node.type, [])
        for key, desc in rules:
            if _is_empty(config.get(key)):
                missing.append(f"{desc}（{key}）")
        if missing:
            issues.append(
                NodeConfigIssue(
                    node_id=node.id,
                    label=node.label or node.id,
                    type=node.type,
                    missing=missing,
                    message=f"节点「{node.label or node.id}」配置缺失: " + "、".join(missing),
                )
            )
    return issues


def issues_to_payload(issues: List[NodeConfigIssue]) -> Dict[str, Any]:
    """包装为 API 400 detail：前端直接可展示的清单。"""
    return {
        "code": 1,
        "message": "节点配置异常，已停止执行",
        "errors": [i.to_dict() for i in issues],
    }


# ── 工作流输入契约（start 节点声明；单一解析/校验源） ──────────────────

_INPUT_TYPE_MAP = {
    "textarea": "string", "input": "string", "select": "string",
    "file": "string", "code": "string", "text": "string", "string": "string",
    "slider": "number", "number": "number", "integer": "number",
    "toggle": "boolean", "switch": "boolean", "boolean": "boolean",
    "array": "array", "object": "object",
}


def startInputFields(workflow: Any) -> List[Dict[str, Any]]:
    """start 节点入参声明规一为 [{name,type,label,description,required,options}]。

    两种声明形态等价：``fields`` 列表优先；否则读 ``inputs_schema`` dict
    （值为字符串时按 type=string 处理）。缺 start 节点 / 非 WorkflowDefinition
    桩对象返回空表——调用方按"无声明=不约束"处理。
    """
    nodes = getattr(workflow, "nodes", None)
    if not isinstance(nodes, (list, tuple)):
        return []
    start_config: Dict[str, Any] = {}
    for node in nodes:
        if getattr(node, "type", "") == "builtin:start":
            start_config = getattr(node, "config", None) or {}
            break

    fields = start_config.get("fields")
    if isinstance(fields, list) and fields:
        return [f for f in fields if isinstance(f, dict)]

    schema = start_config.get("inputs_schema")
    if isinstance(schema, dict):
        normalized: List[Dict[str, Any]] = []
        for name, spec in schema.items():
            if not isinstance(spec, dict):
                spec = {"type": "string"}
            rawType = str(spec.get("type") or "string")
            ftype = _INPUT_TYPE_MAP.get(rawType.lower(), "string")
            entry: Dict[str, Any] = {
                "name": str(name),
                "type": ftype,
                "label": spec.get("label") or spec.get("description") or str(name),
                "description": spec.get("description") or spec.get("label") or "",
                "required": bool(spec.get("required")),
            }
            options = spec.get("options")
            if isinstance(options, list) and options and ftype == "string":
                entry["options"] = [
                    o.get("value", o) if isinstance(o, dict) else o for o in options
                ]
            normalized.append(entry)
        return normalized
    return []


def _inputKindOf(field: Dict[str, Any]) -> str:
    """字段声明的可校验基础类型（未知类型不做过严类型拒绝）。"""
    raw = str(field.get("type") or "").strip().lower()
    if not raw:
        return "string"
    return _INPUT_TYPE_MAP.get(raw, "")


def _matchesInputKind(value: Any, kind: str) -> bool:
    if kind == "string":
        return isinstance(value, str)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "array":
        return isinstance(value, list)
    if kind == "object":
        return isinstance(value, dict)
    return True


def validateWorkflowInputs(workflow: Any, inputs: Optional[Dict[str, Any]]) -> Optional[str]:
    """工作流输入契约校验：返回错误消息（无错返回 None）。

    - 必填缺失（None / 空白串；0/False 是合法值）用现有 ``_is_empty``；
    - 类型错按 start 声明的 string/number/boolean/array/object 基础类型报；
    - 缺失优先于类型错，消息格式沿用 workflow_as_tool 的历史口径。
    """
    fields = startInputFields(workflow)
    if not fields:
        return None
    data = inputs if isinstance(inputs, dict) else {}
    workflowId = getattr(workflow, "id", "") or ""
    missing: List[str] = []
    typeErrors: List[str] = []
    for field in fields:
        name = str(field.get("name") or "").strip()
        if not name:
            continue
        value = data.get(name)
        if field.get("required") and _is_empty(value):
            missing.append(name)
            continue
        if _is_empty(value):
            continue
        kind = _inputKindOf(field)
        if kind and not _matchesInputKind(value, kind):
            typeErrors.append(
                "%s 期望 %s，收到 %s" % (name, kind, type(value).__name__)
            )
    if missing:
        return "缺少必填输入: %s（工作流 %s 的 start 节点声明）" % (
            ", ".join(missing), workflowId)
    if typeErrors:
        return "输入类型错误: %s（工作流 %s 的 start 节点声明）" % (
            "；".join(typeErrors), workflowId)
    return None
