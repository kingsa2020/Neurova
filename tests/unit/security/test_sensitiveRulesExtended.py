# -*- coding: utf-8 -*-
"""HS-20 安全模式库扩展、bank_card Luhn、审计指纹与作用域策略红灯测试。

覆盖（每条新规则先红后绿）：
1. `SENSITIVE_RULES` 单源补缺口类（AWS secret、云/CI/通讯 token、DB URL 变体、
   通用密码赋值变体），每条带 severity 与可排除标签；
2. `bank_card` 命中加 Luhn 校验：16/19 位合法卡仍识别，Luhn 不过不匹配且不脱敏；
3. CJK 邻接仍可识别 + ASCII token 边界不误报；
4. 审计证据使用指纹 + `redactedExcerpt` 打码片段，审计载荷不含任何原文；
5. 按四元作用域（agent/租户/用户/chat_scope）配置策略与排除标签，复用既有治理
   设置通道：只影响当前作用域，可回退，写/清落审计，提供 API 读写面。
"""
from __future__ import annotations

import json

import pytest

SCOPE_A = ("agent-a", "tenant-a", "alice", "direct")
SCOPE_B = ("agent-b", "tenant-b", "bob", "direct")


def _shared():
    from neurova.security import sensitive_info

    return sensitive_info


def _policyModule():
    try:
        from neurova.cognitive_layers.memory_layer import sensitive_policy
    except ImportError as exc:
        pytest.fail(
            "作用域敏感策略模块尚未落地"
            "（neurova.cognitive_layers.memory_layer.sensitive_policy）：%r" % (exc,)
        )
    return sensitive_policy


@pytest.fixture(autouse=True)
def _isolateSecurityState(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv(
        "NEUROVA_GOVERNANCE_SETTINGS", str(tmp_path / "governance_settings.json")
    )
    monkeypatch.setenv("NEUROVA_MEMORY_SECURITY_WRITE_ACTION", "redact")
    monkeypatch.delenv("NEUROVA_MEMORY_ADMISSION", raising=False)
    from neurova.cognitive_layers.memory_layer.security import reset_memory_security
    from neurova.memory_admission import setMemoryAdmissionPolicy

    reset_memory_security()
    setMemoryAdmissionPolicy("enforce")
    yield
    reset_memory_security()
    setMemoryAdmissionPolicy("enforce")


@pytest.fixture
def captureAudit(monkeypatch):
    calls: list = []

    def _fakeLog(*args, **kwargs):
        calls.append({"args": args, "kwargs": kwargs})
        return True

    monkeypatch.setattr("neurova.security.audit_logger.log_audit", _fakeLog)
    monkeypatch.setattr("neurova.memory_admission.log_audit", _fakeLog)
    return calls


# ──────────────────────────────────────────────────────────────
# 1. 模式库扩展：新规则逐条识别 + 脱敏
# ──────────────────────────────────────────────────────────────

_NEW_RULE_SAMPLES = (
    # 云/CI/通讯 token 值形状
    ("github_fine_grained_pat",
     "仓库令牌 github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuvwx 已生效",
     "abcdefghijklmnopqrstuvwx"),
    ("gitlab_token",
     "CI 令牌 glpat-abcdefghijklmnopqrstuvwx 已写入",
     "abcdefghijklmnopqrstuvwx"),
    ("google_oauth_token",
     "授权码 ya29.a0AfH6SMBabcdefghijklmnopqrstuvwxyz 待刷新",
     "a0AfH6SMBabcdefghijklmnopqrstuvwxyz"),
    ("google_api_key",
     "地图服务密钥 AIzaSyA1234567890abcdefghijklmnopqrstuvwxyzAB 配置完成",
     "SyA1234567890abcdefghijklmnopqrstuvwxyzAB"),
    ("stripe_key",
     "支付密钥 sk_live_51AbCdEfGhIjKlMnOpQrStUv 已配置",
     "51AbCdEfGhIjKlMnOpQrStUv"),
    ("sendgrid_key",
     "邮件密钥 SG.abcdefghijklmnop.qrstuvwxyzABCDEFGHIJKLMNOP 已配置",
     "qrstuvwxyzABCDEFGHIJKLMNOP"),
    ("telegram_bot_token",
     "机器人 1234567890:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw 已绑定",
     "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"),
    ("hf_token",
     "模型仓库 hf_abcdefghijklmnopqrstuvwxABCD 已登录",
     "abcdefghijklmnopqrstuvwxABCD"),
    ("npm_token",
     "发包令牌 npm_abcdefghijklmnopqrstuvwx1234 已保存",
     "abcdefghijklmnopqrstuvwx1234"),
    ("pypi_token",
     "发布凭据 pypi-AgEIcHlwaS5vcmcCJGFiY2RlZmdoaWprbG1u 已配置",
     "AgEIcHlwaS5vcmcCJGFiY2RlZmdoaWprbG1u"),
    ("digitalocean_token",
     "dop_v1_" + "a" * 64,
     "a" * 24),
    ("alibaba_access_key_id",
     "云账号 LTAI5tAbCdEfGhIjKlMnOpQr 已启用",
     "5tAbCdEfGhIjKlMnOpQr"),
    ("tencent_cloud_secret_id",
     "云凭证 AKIDabcdefghijklmnopqrstuvwx12345 已启用",
     "abcdefghijklmnopqrstuvwx12345"),
    ("docker_pat",
     "镜像令牌 dckr_pat_abcdefghijklmnopqrstuvwx1234 已登录",
     "abcdefghijklmnopqrstuvwx1234"),
    ("linear_api_key",
     "任务令牌 lin_api_abcdefghijklmnopqrstuvwxyz1234567890 已配置",
     "abcdefghijklmnopqrstuvwxyz1234567890"),
    ("sonar_token",
     "扫描令牌 sqp_" + "b" * 40 + " 已配置",
     "b" * 20),
    ("mailchimp_key",
     "邮件账号 0123456789abcdef0123456789abcdef-us12 已配置",
     "0123456789abcdef0123456789abcdef"),
    # 键值式缺口
    ("aws_secret_access_key",
     "部署凭据 AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY 已配置",
     "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"),
    ("password",
     'passphrase: "Alpha7 Bravo9" 已保存',
     "Alpha7 Bravo9"),
    ("password",
     "登录密码：SecretPass9 已保存",
     "SecretPass9"),
    ("connection_string",
     "数据库 mssql://user:pass@db.example.com:1433/app 已配置",
     "user:pass@db.example.com:1433/app"),
    ("connection_string",
     "数据库 jdbc:mysql://user:pass@db.example.com:3306/app 已配置",
     "user:pass@db.example.com:3306/app"),
    ("connection_string",
     "数据库 postgresql+psycopg2://user:pass@db.example.com/app 已配置",
     "user:pass@db.example.com/app"),
    ("connection_string",
     "缓存 redis://:p4ssw0rd@cache.example.com:6379/0 已配置",
     "p4ssw0rd@cache.example.com:6379/0"),
)

_RULE_SAMPLE_IDS = [
    "%s-%d" % (ruleName, index)
    for index, (ruleName, _text, _fragment) in enumerate(_NEW_RULE_SAMPLES)
]


@pytest.mark.parametrize("ruleName,text,fragment", _NEW_RULE_SAMPLES, ids=_RULE_SAMPLE_IDS)
def testNewRuleIsDetectedAndRedactedFromSingleTable(ruleName, text, fragment):
    detections = _shared().detectSensitive(text)
    names = {item.rule.name for item in detections}
    assert ruleName in names, (
        "单源规则表未识别新形状 %s（命中：%s）" % (ruleName, sorted(names))
    )
    assert fragment in text, "测试样本必须真的包含待脱敏片段"
    out = _shared().sanitizeSensitive(text)
    assert fragment not in out, "规则 %s 脱敏后仍残留原文片段：%r" % (ruleName, out)
    assert "***" in out, "脱敏输出缺少打码标记：%r" % (out,)


def testEveryRuleCarriesSeverityAndExclusionTagsAndTableIsWidened():
    module = _shared()
    assert len(module.SENSITIVE_RULES) >= 35, (
        "规则表仅 %d 条，缺口类（云/CI/通讯 token、DB URL、密码赋值变体）未补齐"
        % len(module.SENSITIVE_RULES)
    )
    for rule in module.SENSITIVE_RULES:
        assert isinstance(rule.severity, module.SensitivityLevel), rule.name
        assert isinstance(getattr(rule, "tags", None), tuple) and rule.tags, (
            "规则 %s 未声明排除标签（无法按作用域排除）" % rule.name
        )
        assert module.severityOf(rule.name) is rule.severity
    allRuleTags = getattr(module, "allRuleTags", None)
    assert callable(allRuleTags), "缺少规则标签枚举单源 allRuleTags()"
    knownTags = set(allRuleTags())
    assert {"credential", "secret", "pii", "low-risk-pii", "high-risk-pii", "chinese-pii"} <= knownTags
    for name in ("phone", "id_card", "bank_card"):
        rule = module.ruleByName(name)
        assert rule is not None, "中文 PII 规则 %s 丢失" % name
        assert "chinese-pii" in rule.tags, "中文 PII 规则 %s 缺 chinese-pii 标签" % name
        assert "high-risk-pii" in rule.tags


# ──────────────────────────────────────────────────────────────
# 2. bank_card Luhn 校验（16/19 合法卡仍识别；非法 Luhn 不误报）
# ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("card", ("4111111111111111", "6222021234567890128"))
def testLuhnValidCardStillRecognizedAndMasked(card):
    detections = _shared().detectSensitive(card)
    assert "bank_card" in {item.rule.name for item in detections}, (
        "Luhn 合法卡 %s 未被识别" % card
    )
    out = _shared().sanitizeSensitive(card)
    assert card not in out, "卡号原文仍留在脱敏出口：%r" % (out,)
    assert out.endswith(card[-4:]) and set(out[:-4]) == {"*"}, (
        "卡号脱敏形状应保留末四位、其余打星：%r" % (out,)
    )


def testLuhnValidSpacedCardGroupingIsRecognized():
    card = "4111 1111 1111 1111"
    assert "bank_card" in {item.rule.name for item in _shared().detectSensitive(card)}
    out = _shared().sanitizeSensitive("绑定卡号 %s 完成" % card)
    assert card not in out and "4111 1111 1111 1111" not in out, out
    assert "4111111111111111" not in out


@pytest.mark.parametrize("card", ("4111111111111112", "6222021234567890123"))
def testLuhnInvalidCardIsNotFlaggedAndNotMasked(card):
    names = {item.rule.name for item in _shared().detectSensitive(card)}
    assert "bank_card" not in names, (
        "Luhn 不通过的 %s 仍被识别为银行卡（误报）" % card
    )
    assert _shared().sanitizeSensitive(card) == card, (
        "Luhn 不通过的 %s 仍被脱敏（检测与脱敏分叉）" % card
    )


def testLuhnHelperIsSingleSource():
    module = _shared()
    passesLuhn = getattr(module, "passesLuhn", None)
    assert callable(passesLuhn), "缺少单源 Luhn 校验 passesLuhn()"
    assert passesLuhn("4111 1111 1111 1111") is True
    assert passesLuhn("4111111111111112") is False
    assert passesLuhn("6222021234567890128") is True
    assert passesLuhn("not-a-card") is False


# ──────────────────────────────────────────────────────────────
# 3. CJK 邻接与 ASCII token 边界
# ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("text,ruleName", (
    ("银行卡号4111111111111111已绑定", "bank_card"),
    ("联系电话13812345678请保存", "phone"),
    ("身份证号110101199003071234已核验", "id_card"),
    ("机器地址10.12.0.7正常", "ip_address"),
    ("数据库连接postgresql://user:pass@db.example.com/app", "connection_string"),
    ("仓库令牌ghp_AAAAAAAAAAAAAAAAAAAA完成", "github_token"),
    ("云密钥AKIAIOSFODNN7EXAMPLE已启用", "aws_access_key_id"),
    ("登录令牌eyJabcdefgh.abcdefgh.abcdefgh完成", "jwt_credential"),
    ("用户邮箱alice@example.com已登记", "email"),
))
def testCjkAdjacentSecretOrPiiIsStillRecognizedAndMasked(text, ruleName):
    names = {item.rule.name for item in _shared().detectSensitive(text)}
    assert ruleName in names, (
        "CJK 邻接文本未被 %s 识别（命中：%s）" % (ruleName, sorted(names))
    )
    out = _shared().sanitizeSensitive(text)
    assert out != text, "CJK 邻接文本未被脱敏：%r" % (out,)


@pytest.mark.parametrize("text", (
    "task-abcdefgh12345678",
    "xghp_AAAAAAAAAAAAAAAAAAAA",
    "991381234567890",
    "4111111111111112",
    "10.0.0.8.9",
))
def testAsciiTokenBoundariesDoNotPartialMatch(text):
    detections = _shared().detectSensitive(text)
    assert not detections, (
        "ASCII 边界内嵌片段被误识别：%s" % [(d.rule.name, d.evidence) for d in detections]
    )
    assert _shared().sanitizeSensitive(text) == text, "正常 ASCII 串被误脱敏"


# ──────────────────────────────────────────────────────────────
# 4. 审计证据：指纹 + redactedExcerpt，不含原文
# ──────────────────────────────────────────────────────────────


def testSensitiveFingerprintIsStableOneWaySingleSource():
    module = _shared()
    sensitiveFingerprint = getattr(module, "sensitiveFingerprint", None)
    assert callable(sensitiveFingerprint), "缺少单源指纹函数 sensitiveFingerprint()"
    secret = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    fp = sensitiveFingerprint(secret)
    assert fp == sensitiveFingerprint(secret)
    assert fp != sensitiveFingerprint(secret + "x")
    assert secret not in fp, "指纹不得包含原文片段"
    assert len(fp) >= 12, "指纹过短无法复核：%r" % fp


def testAuditEvidenceUsesFingerprintAndRedactedExcerptWithoutAnyRawText(captureAudit):
    from neurova.memory_admission import (
        MEMORY_ADMISSION_REJECT_ACTION,
        enforceMemoryAdmission,
    )

    module = _shared()
    secret = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    secondSecret = "AlphaSecretPass9"
    raw = (
        "部署凭据 AWS_SECRET_ACCESS_KEY=%s "
        "备用密码 password=%s 请牢记" % (secret, secondSecret)
    )
    out = enforceMemoryAdmission(raw, origin="hs20-test", scope=SCOPE_A)
    assert secret not in out and secondSecret not in out, "落库内容未脱敏：%r" % (out,)

    entries = [
        call for call in captureAudit
        if call["kwargs"].get("action") == MEMORY_ADMISSION_REJECT_ACTION
    ]
    assert entries, "敏感写入未产生审计条目"
    details = entries[-1]["kwargs"]["details"]
    payload = json.dumps(details, ensure_ascii=False)
    assert secret not in payload, "审计载荷泄漏原始 AWS secret：%s" % payload
    assert secondSecret not in payload, "审计摘录上下文泄漏另一处凭据原文：%s" % payload
    assert details.get("fingerprint") == module.sensitiveFingerprint(secret), (
        "审计缺少可复核指纹：%r" % (details,)
    )
    assert "***" in str(details.get("excerpt")), "审计摘要未走 redactedExcerpt 打码：%r" % (details,)


def testAuditPiiHitUsesRedactedExcerptAndFingerprint():
    from neurova.memory_admission import WRITE_PENDING, decideMemoryWrite

    module = _shared()
    decision = decideMemoryWrite("用户手机号 13800138000", scope=SCOPE_A)
    assert decision.action == WRITE_PENDING
    hit = decision.hit
    assert hit is not None
    assert hit.ruleName == "phone"
    assert "13800138000" not in hit.redactedExcerpt, (
        "PII 命中摘录未复用 redactedExcerpt 打码：%r" % (hit.redactedExcerpt,)
    )
    assert "***" in hit.redactedExcerpt
    assert hit.fingerprint == module.sensitiveFingerprint("13800138000"), (
        "PII 命中未附带指纹：%r" % (hit.fingerprint,)
    )


# ──────────────────────────────────────────────────────────────
# 5. 按作用域配置策略与排除标签（复用既有治理设置通道，单源）
# ──────────────────────────────────────────────────────────────


def testScopePolicyValidationPersistAuditAndIsolation():
    module = _policyModule()
    from neurova.cognitive_layers.memory_layer.consolidation_policy import scopePolicyKey

    effectiveA = module.setSensitivePolicy(
        SCOPE_A, {"writeAction": "redact", "excludedTags": ["low-risk-pii"]},
        actor="tester",
    )
    assert effectiveA["writeAction"] == "redact"
    assert effectiveA["excludedTags"] == ["low-risk-pii"]
    assert effectiveA["overridden"] is True

    effectiveB = module.effectiveSensitivePolicy(SCOPE_B)
    assert effectiveB["overridden"] is False
    assert effectiveB["excludedTags"] == []
    assert effectiveB["writeAction"] == "redact"
    assert effectiveB["writeActionSource"] == "global"

    view = module.getSensitivePolicy(SCOPE_A)
    assert view["scope"] == list(SCOPE_A)
    assert view["scope_key"] == scopePolicyKey(SCOPE_A)
    assert view["override"]["excludedTags"] == ["low-risk-pii"]
    assert "low-risk-pii" in view["availableTags"]

    module.setSensitivePolicy(SCOPE_B, {"writeAction": "log_only"}, actor="tester")
    assert module.resolveSensitiveWriteAction(SCOPE_A) == "redact"
    assert module.resolveSensitiveWriteAction(SCOPE_B) == "log_only"
    assert module.resolveSensitiveWriteAction(None) == "redact"

    # 排除标签生效：A 排除低风险 PII 后 email/ip 规则不在本作用域规则集，B 不受影响
    namesA = {rule.name for rule in module.rulesForScope(SCOPE_A)}
    namesB = {rule.name for rule in module.rulesForScope(SCOPE_B)}
    assert "email" not in namesA and "ip_address" not in namesA
    assert "phone" in namesA and "bank_card" in namesA and "secret_literal" in namesA
    assert {"email", "ip_address"} <= namesB
    assert module.excludedRuleNamesForScope(SCOPE_A) == frozenset({"email", "ip_address"})

    # 清空 A 只撤 A 的配置，B 仍保留
    cleared = module.clearSensitivePolicy(SCOPE_A, actor="tester")
    assert cleared["overridden"] is False
    assert module.effectiveSensitivePolicy(SCOPE_B)["writeAction"] == "log_only"
    assert module.excludedRuleNamesForScope(SCOPE_A) == frozenset()

    # 非法策略拒写并点名原因
    for bad in (
        {"unknownField": 1},
        {"writeAction": "pending"},
        {"writeAction": 123},
        {"excludedTags": "low-risk-pii"},
        {"excludedTags": ["not-a-real-tag"]},
    ):
        with pytest.raises(module.SensitivePolicyError):
            module.setSensitivePolicy(SCOPE_A, bad, actor="tester")

    # 落既有治理设置单源键
    stored = module.getSensitivePolicy(SCOPE_B)["override"]
    assert stored == {"writeAction": "log_only"}


def testScopePolicySetAndClearAreAudited(captureAudit):
    module = _policyModule()
    module.setSensitivePolicy(SCOPE_A, {"excludedTags": ["low-risk-pii"]}, actor="alice")
    module.clearSensitivePolicy(SCOPE_A, actor="alice")
    actions = [call["kwargs"].get("action") for call in captureAudit]
    assert "sensitive_policy_set" in actions
    assert "sensitive_policy_clear" in actions
    setCall = next(
        call for call in captureAudit
        if call["kwargs"].get("action") == "sensitive_policy_set"
    )
    details = setCall["kwargs"].get("details") or {}
    assert details.get("scope") == list(SCOPE_A)
    assert details.get("policy", {}).get("excludedTags") == ["low-risk-pii"]


def testScopeWriteActionOverrideFallsBackToGlobalEnv(monkeypatch):
    module = _policyModule()
    from neurova.cognitive_layers.memory_layer.security import reset_memory_security

    monkeypatch.setenv("NEUROVA_MEMORY_SECURITY_WRITE_ACTION", "log_only")
    reset_memory_security()
    assert module.resolveSensitiveWriteAction(SCOPE_B) == "log_only"

    module.setSensitivePolicy(SCOPE_A, {"writeAction": "redact"}, actor="tester")
    assert module.resolveSensitiveWriteAction(SCOPE_A) == "redact"
    assert module.resolveSensitiveWriteAction(SCOPE_B) == "log_only"

    module.clearSensitivePolicy(SCOPE_A, actor="tester")
    assert module.resolveSensitiveWriteAction(SCOPE_A) == "log_only"


def testScopePolicyAffectsDecisionOnlyForItsOwnScope():
    module = _policyModule()
    from neurova.memory_admission import (
        WRITE_ALLOW,
        WRITE_BLOCK,
        WRITE_REDACT,
        decideMemoryWrite,
    )

    module.setSensitivePolicy(
        SCOPE_A, {"writeAction": "redact", "excludedTags": ["low-risk-pii"]},
        actor="tester",
    )
    piiText = "联系人邮箱 alice@example.com，来源 IP 10.12.0.7"
    decisionA = decideMemoryWrite(piiText, scope=SCOPE_A)
    decisionB = decideMemoryWrite(piiText, scope=SCOPE_B)
    assert decisionA.action == WRITE_ALLOW, (
        "A 作用域排除了 low-risk-pii，却仍按低风险 PII 处置：%r" % (decisionA,)
    )
    assert "alice@example.com" in str(decisionA.content)
    assert decisionB.action == WRITE_REDACT
    assert "alice@example.com" not in str(decisionB.content)
    assert "10.12.0.7" not in str(decisionB.content)

    # 普通凭据在 A 仍受保护
    secret = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    credText = "部署凭据 AWS_SECRET_ACCESS_KEY=%s" % secret
    credA = decideMemoryWrite(credText, scope=SCOPE_A)
    assert credA.action == WRITE_REDACT
    assert secret not in str(credA.content)

    # writeAction 覆写只作用于 A：A 的 log_only 对凭据判 block，B 仍按默认 redact
    module.setSensitivePolicy(SCOPE_A, {"writeAction": "log_only"}, actor="tester")
    policyA = decideMemoryWrite(credText, scope=SCOPE_A)
    policyB = decideMemoryWrite(credText, scope=SCOPE_B)
    assert policyA.action == WRITE_BLOCK
    assert policyB.action == WRITE_REDACT


def testScopePolicyWiredThroughRealMemoryManagerAcrossBothGates(tmp_path):
    module = _policyModule()
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager

    module.setSensitivePolicy(
        SCOPE_A, {"writeAction": "redact", "excludedTags": ["low-risk-pii"]},
        actor="tester",
    )
    module.setSensitivePolicy(SCOPE_B, {"writeAction": "redact"}, actor="tester")
    managerA = MemoryManager(
        db_path=str(tmp_path / "a.db"), agent_id="agent-a",
        neuser_id="tenant-a", user_id="alice",
    )
    managerB = MemoryManager(
        db_path=str(tmp_path / "b.db"), agent_id="agent-b",
        neuser_id="tenant-b", user_id="bob",
    )
    try:
        emailText = "联系人邮箱 alice@example.com"
        idA = managerA.remember(emailText)
        storedA = managerA.get_memory(idA)["content"]
        assert "alice@example.com" in storedA, (
            "作用域 A 排除了 low-risk-pii，但内存写入链仍把邮箱脱敏：%r" % (storedA,)
        )
        idB = managerB.remember(emailText)
        storedB = managerB.get_memory(idB)["content"]
        assert "alice@example.com" not in storedB, (
            "作用域 B 未配置排除标签，邮箱必须照旧脱敏：%r" % (storedB,)
        )

        secret = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
        credId = managerA.remember("部署凭据 AWS_SECRET_ACCESS_KEY=%s" % secret)
        credStored = managerA.get_memory(credId)["content"]
        assert secret not in credStored, (
            "排除 low-risk-pii 不得放松凭据脱敏：%r" % (credStored,)
        )
    finally:
        managerA.close()
        managerB.close()


def testSensitivePolicyApiScopeGateInvalid400AndAudit(captureAudit):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.endpoints.memory import sensitive_policy as sp_api
    from neurova.cognitive_layers.memory_layer.consolidation_policy import scopePolicyKey
    from tests.auth_headers import bearerHeaders

    app = FastAPI()
    app.include_router(sp_api.router, prefix="/api/v1/memory")
    apiScope = ("agentA", "alice", "alice", "direct")

    with TestClient(app) as client:
        put = client.put(
            "/api/v1/memory/sensitive-policy",
            params={"agent_id": "agentA", "chat_scope": "direct"},
            json={"writeAction": "redact", "excludedTags": ["low-risk-pii"]},
            headers=bearerHeaders("alice"),
        )
        assert put.status_code == 200, put.text
        policy = (put.json().get("data") or {}).get("policy") or {}
        assert policy["writeAction"] == "redact"
        assert policy["excludedTags"] == ["low-risk-pii"]
        assert policy["overridden"] is True

        getAlice = client.get(
            "/api/v1/memory/sensitive-policy",
            params={"agent_id": "agentA", "chat_scope": "direct"},
            headers=bearerHeaders("alice"),
        )
        assert getAlice.status_code == 200, getAlice.text
        aliceData = getAlice.json().get("data") or {}
        assert aliceData["policy"]["excludedTags"] == ["low-risk-pii"]
        assert aliceData["override"]["excludedTags"] == ["low-risk-pii"]

        getBob = client.get(
            "/api/v1/memory/sensitive-policy",
            params={"agent_id": "agentA", "chat_scope": "direct"},
            headers=bearerHeaders("bob"),
        )
        assert getBob.status_code == 200, getBob.text
        bobData = getBob.json().get("data") or {}
        assert bobData["policy"]["overridden"] is False
        assert bobData["policy"]["excludedTags"] == []

        for bad in (
            {"writeAction": "pending"},
            {"excludedTags": ["not-a-real-tag"]},
            {"unknownField": 1},
        ):
            resp = client.put(
                "/api/v1/memory/sensitive-policy",
                params={"agent_id": "agentA", "chat_scope": "direct"},
                json=bad,
                headers=bearerHeaders("alice"),
            )
            assert resp.status_code == 400, f"{bad}: {resp.status_code} {resp.text}"

        badScope = client.get(
            "/api/v1/memory/sensitive-policy",
            params={"agent_id": "agentA", "chat_scope": "bad"},
            headers=bearerHeaders("alice"),
        )
        assert badScope.status_code == 422, badScope.text

        delete = client.delete(
            "/api/v1/memory/sensitive-policy",
            params={"agent_id": "agentA", "chat_scope": "direct"},
            headers=bearerHeaders("alice"),
        )
        assert delete.status_code == 200, delete.text
        afterDelete = (delete.json().get("data") or {}).get("policy") or {}
        assert afterDelete["overridden"] is False
        assert afterDelete["excludedTags"] == []

    actions = [call["kwargs"].get("action") for call in captureAudit]
    assert "sensitive_policy_set" in actions
    assert "sensitive_policy_clear" in actions
    setCall = next(
        call for call in captureAudit
        if call["kwargs"].get("action") == "sensitive_policy_set"
    )
    details = setCall["kwargs"].get("details") or {}
    assert details.get("scope") == list(apiScope)
    assert details.get("scope_key") == scopePolicyKey(apiScope)