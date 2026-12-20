"""记忆准入（S7 轻量先行）——写入前拦截 + 准入清单提示词。

两道闸（写入前、单点）：
1. **敏感信息正则拦截**：api key / token / password / 私钥模式族命中即拒收。
   审计落 `neurova.security.audit_logger`（仓内审计单源），同时附结构化日志
   与进程内计数；审计写失败不阻断拒收判定（宁可拒收可查，不可静默放行）。
2. **准入清单提示词**：模型可见守则（该记：用户明确偏好/事实；不记：一次性
   感想/中间过程；绝不记：密钥凭据）。本模块是清单文本的唯一事实源；拒收
   反馈（异常消息 / memory 技能 store 的 error 回显）内嵌清单，使守则出现在
   写入链路的提示面上——模型在写入被拦时当场看到该记与绝不记的边界。

单点包一层：`MemCore.memory_manager` 装配点经 :func:`installMemoryAdmission`
把 `remember` 写入口统一过闸。chat 主路（post_chat_pipeline → remember）、
mem_core.save_conversation_memory、memory 技能 store、API 记忆写入、缓冲
队列落库全部汇到同一 memory_manager 实例的 remember，一处包层全链路生效。

放行通道：:func:`setMemoryAdmissionPolicy`（或环境变量
``NEUROVA_MEMORY_ADMISSION``）。``enforce``（默认）命中即拒收；``audit``
放行但逐条留痕计数；``off`` 运行期紧急开关（仍有 debug 日志，不静默）。
S16 人工审阅接通后另有作用域放行令牌 :func:`memoryAdmissionRelease`——仅供
pending confirm 的人工显式放行使用，放行逐次留痕，不改变全局策略。
"""

from __future__ import annotations

import os
import re
import threading
from contextlib import contextmanager
from typing import Any, Dict, NamedTuple, Optional, Tuple

from neurova.core.identity_context import get_request_user_id
from neurova.core.logger import get_logger
from neurova.security.audit_logger import AuditEventType, AuditSeverity, log_audit
from neurova.security.sensitive_info import (
    SENSITIVE_RULES,
    SUMMARY_RULES,
    sensitiveFingerprint,
    valueSpanOfMatch,
)

logger = get_logger(__name__)

# ──────────────────────────────────────────────────────────────
# 常量（截断/阈值一律具名，不散落字面量）
# ──────────────────────────────────────────────────────────────

#: 拒收审计在审计单源里的 action 标识
MEMORY_ADMISSION_REJECT_ACTION = "memory_admission.rejected"

#: 拒收摘要里密钥匹配段之外的上下文字符数（前后各留一点，便于人工定位误杀）
EXCERPT_CONTEXT_CHARS = 24

#: 脱敏时保留的密钥头部/尾部字符数（中间以 *** 遮蔽）
REDACT_KEEP_HEAD_CHARS = 4
REDACT_KEEP_TAIL_CHARS = 2
REDACT_MASK = "***"

#: 摘要首尾的省略标记
EXCERPT_ELLIPSIS = "…"

#: 准入策略环境变量（进程启动时读一次作初值；运行期用 setter 调整）
ADMISSION_POLICY_ENV = "NEUROVA_MEMORY_ADMISSION"

POLICY_ENFORCE = "enforce"
POLICY_AUDIT_ONLY = "audit"
POLICY_DISABLED = "off"
VALID_ADMISSION_POLICIES: Tuple[str, ...] = (
    POLICY_ENFORCE,
    POLICY_AUDIT_ONLY,
    POLICY_DISABLED,
)

WRITE_ALLOW = "allow"
WRITE_PENDING = "pending"
WRITE_BLOCK = "block"
WRITE_REDACT = "redact"
VALID_WRITE_ACTIONS: Tuple[str, ...] = (
    WRITE_ALLOW, WRITE_PENDING, WRITE_BLOCK, WRITE_REDACT,
)

#: installMemoryAdmission 的幂等标记属性名
ADMISSION_MARKER_ATTR = "_memoryAdmissionGated"

# ──────────────────────────────────────────────────────────────
# 敏感信息模式族（具名常量，命中规则名随审计/日志/异常一起给出，可解释）
# ──────────────────────────────────────────────────────────────


class SensitivePattern(NamedTuple):
    """一条敏感信息规则：ruleName 用于审计与误杀复核，regex 为匹配式。

    `canonicalName` 指向单源规则表里的原名（作用域排除标签按原名过滤）；`ruleName`
    保留既有审计/降级契约的旧名。缺省空串仅兼容旧构造方，默认表里每条都会填。
    """

    ruleName: str
    regex: "re.Pattern[str]"
    canonicalName: str = ""


_LEGACY_RULE_NAMES = {
    "bearer_literal": "bearerToken",
    "secret_literal": "openaiStyleKey",
    "github_token": "githubToken",
    "github_fine_grained_pat": "githubFineGrainedPat",
    "gitlab_token": "gitlabToken",
    "google_oauth_token": "googleOAuthToken",
    "google_api_key": "googleApiKey",
    "stripe_key": "stripeKey",
    "sendgrid_key": "sendgridKey",
    "telegram_bot_token": "telegramBotToken",
    "hf_token": "hfToken",
    "npm_token": "npmToken",
    "pypi_token": "pypiToken",
    "digitalocean_token": "digitalOceanToken",
    "alibaba_access_key_id": "alibabaAccessKeyId",
    "tencent_cloud_secret_id": "tencentCloudSecretId",
    "docker_pat": "dockerPat",
    "linear_api_key": "linearApiKey",
    "sonar_token": "sonarToken",
    "mailchimp_key": "mailchimpKey",
    "neurova_key_literal": "neurovaKeyLiteral",
    "slack_bot_token": "slackToken",
    "slack_app_token": "slackAppToken",
    "notion_token": "notionToken",
    "aws_access_key_id": "awsAccessKeyId",
    "aws_secret_access_key": "awsSecretAccessKey",
    "private_key_pem": "privateKeyPem",
    "connection_string": "connectionString",
    "jwt_credential": "jwtCredential",
    "password": "credentialAssignment",
    "api_key": "credentialAssignment",
    "token": "credentialAssignment",
    "credential_assignment_cn": "credentialAssignmentCn",
}

# S7 只做凭据类投影；正则与脱敏引擎仍归 security.sensitive_info 单源。
_secretRuleNames = {rule.name for rule in SUMMARY_RULES}
SENSITIVE_KEY_PATTERNS: Tuple[SensitivePattern, ...] = tuple(
    SensitivePattern(
        ruleName=_LEGACY_RULE_NAMES.get(rule.name, rule.name),
        regex=rule.pattern,
        canonicalName=rule.name,
    )
    for rule in SENSITIVE_RULES
    if rule.name in _secretRuleNames
)

# ──────────────────────────────────────────────────────────────
# 准入清单提示词（唯一事实源）
# ──────────────────────────────────────────────────────────────

ADMISSION_CHECKLIST_PROMPT = (
    "## 记忆准入清单\n"
    "写入长期记忆前逐条核对：\n"
    "- 该记：用户明确表达的偏好、稳定事实、重要约定与决策结论\n"
    "- 不记：一次性感想、客套话、中间推理过程、临时任务状态\n"
    "- 绝不记：密钥、token、密码、私钥等敏感凭据，这类内容一律不得进入记忆\n"
    "- 拿不准时先向用户确认，不要默认写入"
)


def admissionChecklistPrompt() -> str:
    """准入清单提示词（模型可见守则）。

    清单文本的唯一事实源：拒收反馈内嵌本清单；提示词装配面（规则段/
    工具描述）如需展示守则，一律从本函数取，不得另写一份。
    """
    return ADMISSION_CHECKLIST_PROMPT


# ──────────────────────────────────────────────────────────────
# 命中结果与脱敏摘要
# ──────────────────────────────────────────────────────────────


class SensitiveHit(NamedTuple):
    """一次敏感命中：规则名 + 脱敏后的原文摘要（供人工复核误杀）+ 单向指纹。"""

    ruleName: str
    redactedExcerpt: str
    fingerprint: str = ""


def redactSecret(secretText: str) -> str:
    """遮蔽密钥本体：保留首尾少量字符，中间以 *** 代替。"""
    keepHead = REDACT_KEEP_HEAD_CHARS
    keepTail = REDACT_KEEP_TAIL_CHARS
    if len(secretText) <= keepHead + keepTail:
        return REDACT_MASK
    return secretText[:keepHead] + REDACT_MASK + secretText[-keepTail:]


def buildRedactedExcerptSpan(content: str, start: int, end: int) -> str:
    """以命中区间为中心取一小段上下文，命中本体与上下文一并脱敏后返回。

    上下文也走单源 `sanitizeSensitive`：同一行里若还并排写着另一条凭据，
    只脱命中本体会让审计摘录把邻居凭据原文带出去——审计证据不得含任何原文。
    """
    from neurova.security.sensitive_info import sanitizeSensitive

    start = max(0, min(int(start), len(content)))
    end = max(start, min(int(end), len(content)))
    windowStart = max(0, start - EXCERPT_CONTEXT_CHARS)
    windowEnd = min(len(content), end + EXCERPT_CONTEXT_CHARS)
    head = EXCERPT_ELLIPSIS if windowStart > 0 else ""
    tail = EXCERPT_ELLIPSIS if windowEnd < len(content) else ""
    body = (
        sanitizeSensitive(content[windowStart:start])
        + redactSecret(content[start:end])
        + sanitizeSensitive(content[end:windowEnd])
    )
    return head + body + tail


def buildRedactedExcerpt(content: str, match: "re.Match[str]") -> str:
    """以命中点为中心取一小段原文，密钥本体脱敏后返回。"""
    return buildRedactedExcerptSpan(content, match.start(), match.end())


def _excludedRuleNames(scope: Optional[tuple]) -> frozenset:
    if not scope:
        return frozenset()
    from neurova.cognitive_layers.memory_layer.sensitive_policy import (
        excludedRuleNamesForScope,
    )

    return excludedRuleNamesForScope(scope)


def screenMemoryContent(content: str, *, scope: Optional[tuple] = None) -> Optional[SensitiveHit]:
    """写入前筛查：命中敏感模式族返回 SensitiveHit，否则 None。"""
    if not content or not isinstance(content, str):
        return None
    excluded = _excludedRuleNames(scope)
    for pattern in SENSITIVE_KEY_PATTERNS:
        if pattern.canonicalName in excluded:
            continue
        matched = pattern.regex.search(content)
        if matched:
            return SensitiveHit(
                ruleName=pattern.ruleName,
                redactedExcerpt=buildRedactedExcerpt(content, matched),
                fingerprint=sensitiveFingerprint(valueSpanOfMatch(matched)),
            )
    return None


def redactMemorySecrets(content: str, *, scope: Optional[tuple] = None) -> str:
    """按唯一 S7 规则表改写凭据；PII 不在此列，交人工审阅。"""
    text = str(content or "")
    excluded = _excludedRuleNames(scope)
    for pattern in SENSITIVE_KEY_PATTERNS:
        if pattern.canonicalName in excluded:
            continue
        text = pattern.regex.sub(f"[REDACTED:{pattern.ruleName}]", text)
    return text


def sanitizeMemoryPayload(
    value: Any, *, origin: str = "", scope: Optional[tuple] = None,
) -> Tuple[bool, Any]:
    """递归净化待落盘载荷；pending/block 任一字符串即整包拒绝。"""
    if isinstance(value, str):
        decision = decideMemoryWrite(value, origin=origin, scope=scope)
        if decision.action not in (WRITE_ALLOW, WRITE_REDACT):
            return False, None
        return True, decision.content
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            safeKey, sanitizedKey = sanitizeMemoryPayload(
                key, origin=origin, scope=scope,
            )
            if not safeKey:
                return False, None
            safe, sanitized = sanitizeMemoryPayload(
                item, origin=origin, scope=scope,
            )
            if not safe:
                return False, None
            out[sanitizedKey] = sanitized
        return True, out
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            safe, sanitized = sanitizeMemoryPayload(
                item, origin=origin, scope=scope,
            )
            if not safe:
                return False, None
            out.append(sanitized)
        return True, out
    return True, value


def memoryWriteAction(scope: Optional[tuple] = None) -> str:
    from neurova.cognitive_layers.memory_layer.sensitive_policy import (
        resolveSensitiveWriteAction,
    )

    return resolveSensitiveWriteAction(scope)


def _piiFindings(content: str, *, scope: Optional[tuple] = None) -> list:
    """全部 PII 命中（规则/位置/已打码证据）；识别引擎与规则表均来自单源。"""
    from neurova.security.sensitive_info import PII_RULES, detectSensitive

    rules = PII_RULES
    excluded = _excludedRuleNames(scope)
    if excluded:
        rules = tuple(rule for rule in PII_RULES if rule.name not in excluded)
    return detectSensitive(content, rules=rules)


def _piiHit(findings: list, content: str) -> Optional[SensitiveHit]:
    """取最高风险的 PII 命中（同一文本多条时按 severityRank 取最高）。"""
    if not findings:
        return None
    from neurova.security.sensitive_info import severityRank

    top = max(findings, key=lambda finding: severityRank(finding.severity))
    return SensitiveHit(
        top.rule.name,
        buildRedactedExcerptSpan(content, top.start, top.end),
        top.fingerprint,
    )


def _piiNeedsPending(findings: list) -> bool:
    """高风险（HIGH/CRITICAL）PII 转待审；LOW/MEDIUM 就地脱敏。"""
    if not findings:
        return False
    from neurova.security.sensitive_info import SensitivityLevel, severityRank

    highest = max(severityRank(finding.severity) for finding in findings)
    return highest >= severityRank(SensitivityLevel.HIGH)


def _redactPiiFindings(content: str, findings: list) -> str:
    """按命中区间就地打码（右到左替换，重叠区间只取先处理的那条）。

    打码形状取规则自身 ``maskText``（邮箱整段、手机号保留首末位），与
    脱敏单源同形；不新增第二套 PII 正则。
    """
    if not findings:
        return content
    out = content
    covered: list = []
    for finding in sorted(findings, key=lambda item: item.start, reverse=True):
        if any(
            not (finding.end <= start or finding.start >= end)
            for start, end in covered
        ):
            continue
        original = content[finding.start : finding.end]
        out = (
            out[: finding.start]
            + finding.rule.maskText(original)
            + out[finding.end :]
        )
        covered.append((finding.start, finding.end))
    return out


class MemoryWriteDecision(NamedTuple):
    action: str
    content: Any
    hit: Optional[SensitiveHit] = None


def decideMemoryWrite(
    content: Any, *, origin: str = "", scope: Optional[tuple] = None,
) -> MemoryWriteDecision:
    """四态决策单源：allow/pending/block/redact；不产生副作用。"""
    text = content if isinstance(content, str) else ("" if content is None else str(content))
    policy = currentAdmissionPolicy()
    if policy == POLICY_DISABLED:
        return MemoryWriteDecision(WRITE_ALLOW, content)
    if memoryWriteAction(scope) != "redact":
        hit = screenMemoryContent(text, scope=scope)
        if hit is None:
            return MemoryWriteDecision(WRITE_ALLOW, content)
        if _releaseTokenActive() or policy == POLICY_AUDIT_ONLY:
            return MemoryWriteDecision(WRITE_ALLOW, content, hit)
        return MemoryWriteDecision(WRITE_BLOCK, content, hit)

    hit = screenMemoryContent(text, scope=scope)
    if hit is not None:
        if _releaseTokenActive():
            return MemoryWriteDecision(WRITE_ALLOW, content, hit)
        if hit.ruleName == "privateKeyPem":
            return MemoryWriteDecision(WRITE_BLOCK, content, hit)
        return MemoryWriteDecision(WRITE_REDACT, redactMemorySecrets(text, scope=scope), hit)
    piiFindings = _piiFindings(text, scope=scope)
    if piiFindings:
        pii = _piiHit(piiFindings, text)
        if _releaseTokenActive():
            return MemoryWriteDecision(WRITE_ALLOW, content, pii)
        if _piiNeedsPending(piiFindings):
            return MemoryWriteDecision(WRITE_PENDING, content, pii)
        # 低风险 PII：就地脱敏后照常落库（不把邮箱/IP 这类常见资料全送人工待审）
        return MemoryWriteDecision(
            WRITE_REDACT, _redactPiiFindings(text, piiFindings), pii
        )
    return MemoryWriteDecision(WRITE_ALLOW, content)


# ──────────────────────────────────────────────────────────────
# 策略（放行通道）与计数
# ──────────────────────────────────────────────────────────────

_admissionPolicy = os.environ.get(ADMISSION_POLICY_ENV, POLICY_ENFORCE).strip().lower()
if _admissionPolicy not in VALID_ADMISSION_POLICIES:
    logger.warning(
        "环境变量 %s 取值非法（%s），回落默认策略 %s",
        ADMISSION_POLICY_ENV,
        _admissionPolicy,
        POLICY_ENFORCE,
    )
    _admissionPolicy = POLICY_ENFORCE

_policyLock = threading.Lock()

_counters = {
    "sensitiveHits": 0,
    "rejected": 0,
    "auditOnlyPassed": 0,
    "auditWriteFailures": 0,
    "releasedSensitiveWrites": 0,
    "redacted": 0,
    "pending": 0,
}
_countersLock = threading.Lock()


def currentAdmissionPolicy() -> str:
    with _policyLock:
        return _admissionPolicy


def setMemoryAdmissionPolicy(policy: str) -> str:
    """设置准入策略（放行通道）。enforce=拒收；audit=放行但留痕；off=紧急开关。"""
    global _admissionPolicy
    normalized = str(policy or "").strip().lower()
    if normalized not in VALID_ADMISSION_POLICIES:
        raise ValueError(
            f"非法准入策略：{policy!r}，可选值 {VALID_ADMISSION_POLICIES}"
        )
    with _policyLock:
        _admissionPolicy = normalized
    logger.warning("记忆准入策略已切换为 %s", normalized)
    return normalized


def admissionCounters() -> dict:
    """进程内准入计数快照（命中/拒收/放行留痕/审计落库失败）。"""
    with _countersLock:
        return dict(_counters)


def _bumpCounter(name: str) -> None:
    with _countersLock:
        _counters[name] = _counters.get(name, 0) + 1


# ──────────────────────────────────────────────────────────────
# 审计（复用仓内审计单源 neurova.security.audit_logger）
# ──────────────────────────────────────────────────────────────


def _recordRejectionAudit(
    hit: SensitiveHit, contentLength: int, origin: str, policy: str,
    *, action: str = WRITE_BLOCK, scope: Optional[tuple] = None,
) -> None:
    """拒收/放行留痕写入审计单源；写失败降级为错误日志+计数，绝不阻断主流程。"""
    scopeValues = tuple(str(value or "") for value in (scope or ("", "", "", "")))
    details = {
        "rule": hit.ruleName,
        "excerpt": hit.redactedExcerpt,
        "fingerprint": getattr(hit, "fingerprint", ""),
        "contentLength": contentLength,
        "origin": origin,
        "policy": policy,
        "action": action,
        "agent_id": scopeValues[0],
        "neuser_id": scopeValues[1],
        "user_id": scopeValues[2],
        "chat_scope": scopeValues[3],
    }
    try:
        ok = log_audit(
            AuditEventType.SECURITY_EVENT,
            AuditSeverity.MEDIUM,
            user_id=str(get_request_user_id() or ""),
            action=MEMORY_ADMISSION_REJECT_ACTION,
            details=details,
            resource_type="memory",
        )
    except Exception as exc:  # noqa: BLE001 - 审计异常不得影响准入判定
        logger.error("记忆准入审计异常（%s）：%s", hit.ruleName, exc)
        ok = False
    if not ok:
        _bumpCounter("auditWriteFailures")
        logger.error(
            "记忆准入审计未落库（rule=%s excerpt=%s）——判定已生效，这条须人工复核",
            hit.ruleName,
            hit.redactedExcerpt,
        )


# ──────────────────────────────────────────────────────────────
# 人工放行令牌（S16 人工审阅接通：pending confirm 显式放行敏感候选的唯一通道）
# ──────────────────────────────────────────────────────────────

_releaseState = threading.local()


@contextmanager
def memoryAdmissionRelease():
    """作用域内放行一次敏感写入（S16 人工审阅：pending confirm 显式放行用）。

    仅显式人工决定（allow_sensitive=True 的 confirm）允许进入本作用域，
    且放行本身逐次审计留痕（releasedSensitiveWrites 计数 + 审计单源），
    绝不静默放行。作用域退出即恢复原策略（不黏连、不全局改策）。
    """
    _releaseState.active = True
    try:
        yield
    finally:
        _releaseState.active = False


def _releaseTokenActive() -> bool:
    return bool(getattr(_releaseState, "active", False))


# ──────────────────────────────────────────────────────────────
# 准入异常与强制闸
# ──────────────────────────────────────────────────────────────


class MemoryAdmissionRejected(RuntimeError):
    """敏感信息写入被拒。消息内嵌命中规则、脱敏摘要与准入清单（可解释）。"""

    def __init__(self, violation: SensitiveHit):
        self.violation = violation
        super().__init__(
            f"记忆准入拒收（规则 {violation.ruleName}）：命中内容摘要"
            f"「{violation.redactedExcerpt}」。{admissionChecklistPrompt()}"
        )


class MemoryAdmissionPending(RuntimeError):
    """敏感内容已转入人工审阅；主库未写入。"""

    def __init__(self, pending_id: str, rule_name: str):
        self.pending_id = pending_id
        self.rule_name = rule_name
        super().__init__(f"记忆准入待审（规则 {rule_name}）：pending_id={pending_id}")


def sanitizeMemoryMetadata(
    metadata: Any, *, origin: str = "", scope: Optional[tuple] = None,
) -> Optional[Dict[str, Any]]:
    """净化记忆 metadata；含待审或拒收信息时整条写入显式拒绝。"""
    if metadata is None:
        return None
    safe, sanitized = sanitizeMemoryPayload(metadata, origin=origin, scope=scope)
    if not safe:
        raise MemoryAdmissionRejected(SensitiveHit(
            "metadataPayload", "记忆 metadata 含待审或拒收敏感信息",
        ))
    return sanitized


def _queuePending(content: str, hit: SensitiveHit, origin: str, scope: Optional[tuple]) -> str:
    from neurova.memory.pending_memory import get_pending_memory_store

    scopeValues = tuple(str(value or "") for value in (scope or ("default", "default", str(get_request_user_id() or "default"), "direct")))
    record = get_pending_memory_store().propose(
        content=content,
        category="general",
        memory_type="semantic",
        source_sentence="",
        proposed_by=scopeValues[2],
        scope=scopeValues,
        sensitive_rule=hit.ruleName,
    )
    return str(record.get("id") or "")


def enforceMemoryAdmission(
    content: Any, *, origin: str = "", scope: Optional[tuple] = None,
) -> Any:
    """写入前强制闸：按四态决策改写、拒收或转人工审阅。"""
    text = content if isinstance(content, str) else ("" if content is None else str(content))
    decision = decideMemoryWrite(content, origin=origin, scope=scope)
    if decision.action == WRITE_ALLOW:
        if decision.hit is not None:
            _bumpCounter("sensitiveHits")
            _recordRejectionAudit(
                decision.hit, len(text), origin, currentAdmissionPolicy(),
                action=WRITE_ALLOW, scope=scope,
            )
            if _releaseTokenActive():
                _bumpCounter("releasedSensitiveWrites")
            elif currentAdmissionPolicy() == POLICY_AUDIT_ONLY:
                _bumpCounter("auditOnlyPassed")
        return decision.content
    if decision.hit is None:
        return decision.content
    _bumpCounter("sensitiveHits")
    _recordRejectionAudit(
        decision.hit, len(text), origin, currentAdmissionPolicy(),
        action=decision.action, scope=scope,
    )
    if decision.action == WRITE_REDACT:
        _bumpCounter("redacted")
        logger.warning(
            "记忆准入脱敏：rule=%s origin=%s policy=%s",
            decision.hit.ruleName, origin, currentAdmissionPolicy(),
        )
        return decision.content
    if decision.action == WRITE_PENDING:
        pending_id = _queuePending(decision.content, decision.hit, origin, scope)
        _bumpCounter("pending")
        raise MemoryAdmissionPending(pending_id, decision.hit.ruleName)
    _bumpCounter("rejected")
    logger.warning(
        "记忆准入拒收：rule=%s origin=%s policy=%s excerpt=%s",
        decision.hit.ruleName, origin, currentAdmissionPolicy(), decision.hit.redactedExcerpt,
    )
    raise MemoryAdmissionRejected(decision.hit)


def rememberToleratingPending(memoryManager: Any, **kwargs):
    """写一条记忆；高风险 PII 转人工待审时返回 (None, pending_id)。

    待审不是故障：内容已进 pending_memories 等人工裁决，调用方只需如实
    降级并继续写同一轮其余内容——不得把一条待审升级成整批失败。
    单源供 chat 主路、MemCore.save_conversation_memory、缓冲落库与技能面共用。
    """
    try:
        return memoryManager.remember(**kwargs), None
    except MemoryAdmissionPending as exc:
        logger.info(
            "记忆转人工待审（规则 %s，pending_id=%s），继续写其余内容",
            exc.rule_name, exc.pending_id,
        )
        return None, exc.pending_id


# ──────────────────────────────────────────────────────────────
# 单点包一层：把 memory_manager 的 remember 写入口装上闸
# ──────────────────────────────────────────────────────────────


def _extractRememberContent(args: tuple, kwargs: dict) -> Any:
    """从 remember 调用里取 content：显式 kwarg 优先，其次首个字符串位置参。"""
    if "content" in kwargs:
        return kwargs["content"]
    for arg in args:
        if isinstance(arg, str):
            return arg
    return ""


def _extractRememberMetadata(args: tuple, kwargs: dict) -> Dict[str, Any]:
    if isinstance(kwargs.get("metadata"), dict):
        return kwargs["metadata"]
    return args[5] if len(args) > 5 and isinstance(args[5], dict) else {}


def installMemoryAdmission(memoryManager: Any) -> Any:
    """给 memory_manager 的 remember 写入口包一层准入闸（幂等，原地包装）。

    生产装配点：MemCore.memory_manager setter。凡经 MemCore 装配的
    memory_manager，其 remember（chat 主路、技能 store、API 写入、缓冲
    落库的共同汇点）统一过闸；返回原实例，不替换对象、不改内部结构。
    """
    if memoryManager is None:
        return None
    if getattr(memoryManager, ADMISSION_MARKER_ATTR, False):
        return memoryManager
    originalRemember = memoryManager.remember

    def gatedRemember(*args, **kwargs):
        from neurova.collaboration.memory_scope import scope_from_metadata
        import time as _time

        _opStart = _time.perf_counter()
        neuser_id, user_id = "default", "default"
        if hasattr(memoryManager, "memoryScope"):
            neuser_id, user_id = memoryManager.memoryScope()
        scope = (
            str(getattr(memoryManager, "_agent_id", "default") or "default"),
            str(neuser_id or "default"), str(user_id or "default"),
            scope_from_metadata(_extractRememberMetadata(args, kwargs)),
        )
        try:
            content = enforceMemoryAdmission(
                _extractRememberContent(args, kwargs),
                origin="memory_manager.remember", scope=scope,
            )
        except Exception as exc:
            try:
                from neurova.cognitive_layers.memory_layer.memory_operation_log import (
                    OPERATION_WRITE,
                    OUTCOME_FAILED,
                    OUTCOME_SKIPPED,
                    recordMemoryOperation,
                )

                if getattr(memoryManager, "_hit_writeback", True):
                    recordMemoryOperation(
                        OPERATION_WRITE,
                        OUTCOME_SKIPPED if isinstance(exc, MemoryAdmissionPending) else OUTCOME_FAILED,
                        reason=type(exc).__name__,
                        durationMs=(_time.perf_counter() - _opStart) * 1000.0,
                        scope=scope,
                    )
            except Exception as logExc:  # noqa: BLE001 - 操作记录失败不掩盖原异常
                logger.warning("记忆写入操作记录失败（保留原异常）: %s", logExc)
            raise
        if "content" in kwargs:
            kwargs["content"] = content
        else:
            for index, arg in enumerate(args):
                if isinstance(arg, str):
                    args = args[:index] + (content,) + args[index + 1:]
                    break
        return originalRemember(*args, **kwargs)

    try:
        memoryManager.remember = gatedRemember
        setattr(memoryManager, ADMISSION_MARKER_ATTR, True)
    except Exception as exc:  # noqa: BLE001 - 只读对象装不上闸时保持原样并留痕
        logger.error("记忆准入闸装配失败（remember 未包层）：%s", exc)
        return memoryManager
    logger.debug("记忆准入闸已装配：remember 写入口已包层")
    return memoryManager
