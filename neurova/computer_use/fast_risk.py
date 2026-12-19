# -*- coding: utf-8 -*-
"""快模动作前风险门（A3）——窄口径、确定性、无 I/O、无模型调用。

只对**五类显式信号**判风险：`send` / `delete` / `pay` / `credential` /
`destructive_key`（动作语义 + 输入文本/控件文本 + 按键组合；未知/不可读目标
**不自动问**，消除误拦）。同输入同输出，单次判定亚毫秒级，零磁盘/网络/模型调用。

模型自述的 `effect` 只能**升高**风险，不能降低（`assessPlan(..., modelEffect=)`）。
风险路由不在本模块：本模块只回答"有没有风险信号"，由
`desktop_authorizer.authorizePlan` 按隔离平面可用性决定"直行 / 自动沙箱 /
单次审批"。`NEUROVA_CU_FAST_RISK_GATE=off` 可整门回退（运维/测试）。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional, Tuple

__all__ = [
    "RISK_GATE_ENV",
    "RISK_SIGNAL_ORDER",
    "DESTRUCTIVE_KEYS",
    "FastRiskAssessment",
    "riskGateEnabled",
    "scanSignals",
    "assessPlan",
]

RISK_GATE_ENV = "NEUROVA_CU_FAST_RISK_GATE"
RISK_SIGNAL_ORDER: Tuple[str, ...] = (
    "send", "delete", "pay", "credential", "destructive_key",
)

#: 破坏性按键组合（归一化：小写、去空格、统一 + 连接）
DESTRUCTIVE_KEYS = frozenset({
    "alt+f4", "ctrl+w", "ctrl+shift+w", "shift+delete", "ctrl+delete",
})

# 预编译正则（一次性成本，判定期只做匹配；保持亚毫秒）
_PATTERNS: Dict[str, "re.Pattern[str]"] = {
    "send": re.compile(
        r"(?:\bsend\b|\bsubmit\b|\bpublish\b|\bpost\b|\breply\b|\bshare\b"
        r"|发送|提交|发布|回复|转发|分享)",
        re.IGNORECASE,
    ),
    "delete": re.compile(
        r"(?:\bdelete\b|\bremove\b|\bformat\b|rm\s+-rf|\bdrop\s+table\b|\btruncate\b"
        r"|删除|清空|格式化|销毁|移除)",
        re.IGNORECASE,
    ),
    "pay": re.compile(
        r"(?:\bpay\b|\bpayment\b|\bpurchase\b|\bbuy\b|\bcheckout\b|\btransfer\b|\bwithdraw\b"
        r"|支付|付款|购买|下单|转账|提现|充值)",
        re.IGNORECASE,
    ),
    "credential": re.compile(
        r"(?:\bpassword\b|\bpasswd\b|\btoken\b|\bapi[_-]?key\b|\bsecret\b|\bcredential\b"
        r"|密码|口令|验证码|私钥|密钥)",
        re.IGNORECASE,
    ),
}

_REASON_LABELS: Dict[str, str] = {
    "send": "发送/提交类动作（不可撤销）",
    "delete": "删除/清空/格式化类动作（不可撤销）",
    "pay": "支付/转账/购买类动作（不可撤销）",
    "credential": "涉及凭据/密码类文本（敏感）",
    "destructive_key": "破坏性快捷键组合（如 alt+f4 / shift+delete）",
    "model_declared": "模型自述高风险（只能升风险）",
}


@dataclass(frozen=True)
class FastRiskAssessment:
    risky: bool = False
    signals: Tuple[str, ...] = ()
    irreversible: bool = False
    reasons: Tuple[str, ...] = ()
    facts: Tuple[Dict[str, Any], ...] = ()

    def asDict(self) -> Dict[str, Any]:
        return {
            "risky": self.risky,
            "signals": list(self.signals),
            "irreversible": self.irreversible,
            "reasons": list(self.reasons),
            "facts": [dict(f) for f in self.facts],
        }


def riskGateEnabled(env: Optional[Dict[str, str]] = None) -> bool:
    """风险门开关：默认开；显式 off/0/false/no 关闭（运维/测试回退）。"""
    envMap = os.environ if env is None else env
    raw = str(envMap.get(RISK_GATE_ENV, "") or "").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _normalizeChord(key: str) -> str:
    parts = [p.strip().lower() for p in str(key or "").split("+") if p.strip()]
    return "+".join(parts)


def scanSignals(text: Any) -> Tuple[str, ...]:
    """扫描一段文本/按键的显式风险信号（按固定顺序去重）。"""
    raw = str(text or "").strip()
    if not raw:
        return ()
    found = set()
    normalizedChord = _normalizeChord(raw)
    if normalizedChord in DESTRUCTIVE_KEYS:
        found.add("destructive_key")
    for signal, pattern in _PATTERNS.items():
        if pattern.search(raw):
            found.add(signal)
    return tuple(s for s in RISK_SIGNAL_ORDER if s in found)


def _stepTextFacts(step: Any) -> Iterable[Tuple[str, str]]:
    action = str(getattr(step, "action", "") or "")
    params = dict(getattr(step, "params", None) or {})
    if action in ("type", "paste", "click_text"):
        yield "text", params.get("text")
    elif action == "set_value":
        yield "value", params.get("value")
    elif action == "key":
        yield "key", params.get("key")
    elif action == "open":
        yield "name", params.get("name")
        yield "executable", params.get("executable")


def _modelRaisesRisk(modelEffect: Any) -> bool:
    """模型 effect 只能升风险：任何被解读为"有风险"的自述即升高。"""
    if modelEffect is None:
        return False
    if isinstance(modelEffect, bool):
        return modelEffect
    if isinstance(modelEffect, str):
        return modelEffect.strip().lower() in ("risky", "high", "danger", "risk")
    if isinstance(modelEffect, dict):
        for key in ("risky", "high", "risk"):
            value = modelEffect.get(key)
            if value is True:
                return True
            if isinstance(value, str) and value.strip().lower() in ("risky", "high", "danger"):
                return True
    return False


def assessPlan(
    plan: Any,
    *,
    modelEffect: Any = None,
    enabled: Optional[bool] = None,
) -> FastRiskAssessment:
    """对整批计划做确定性风险判定（五类显式信号 + 模型只能升风险）。"""
    if enabled is None:
        enabled = riskGateEnabled()
    if not enabled:
        return FastRiskAssessment()

    signals = set()
    facts = []
    steps = plan.steps() if hasattr(plan, "steps") else ()
    for step in steps:
        for field, value in _stepTextFacts(step):
            if not value:
                continue
            hit = scanSignals(value)
            if hit:
                for signal in hit:
                    signals.add(signal)
                facts.append({
                    "step": int(getattr(step, "index", 0) or 0),
                    "action": str(getattr(step, "action", "") or ""),
                    "field": field,
                    "text": str(value)[:120],
                    "signals": list(hit),
                })
    if _modelRaisesRisk(modelEffect):
        signals.add("model_declared")
        facts.append({"step": -1, "action": "", "field": "effect", "text": "model_declared",
                      "signals": ["model_declared"]})

    ordered = tuple(s for s in (*RISK_SIGNAL_ORDER, "model_declared") if s in signals)
    explicit = tuple(s for s in ordered if s in RISK_SIGNAL_ORDER)
    reasons = tuple(_REASON_LABELS.get(s, s) for s in ordered)
    return FastRiskAssessment(
        risky=bool(ordered),
        signals=ordered,
        irreversible=bool(explicit),
        reasons=reasons,
        facts=tuple(facts),
    )
