"""rerank 双模入口。

method="weight"（默认，无外部依赖）/ "model"（需 rerank_provider）。
空输入恒返回 []。
"""

from .model_rerank_runner import ModelRerankRunner
from .weight_rerank_runner import WeightRerankRunner


def rerank(query, docs, method="weight", weights=None, rerank_provider=None):
    """重排入口。

    docs: [{"index": int, "id": str, "bm25"?: f, "vector"?: f, "fts"?: f, "content"?: str}, ...]
    返回 [{"index", "score", "doc"(原引用)}] 按 score 降序。
    method 非法抛 ValueError。
    """
    if not docs:
        return []
    m = (method or "weight").strip().lower()
    if m == "weight":
        return WeightRerankRunner(weights).rerank(query, docs)
    if m == "model":
        if rerank_provider is None:
            raise ValueError("method='model' 需要 rerank_provider")
        return ModelRerankRunner(rerank_provider, fallback_weights=weights).rerank(query, docs)
    raise ValueError(f"未知 rerank method: {method!r}（有效值: weight / model）")


def buildRunner(config: dict, providerResolver=None):
    """唯一的 runner 装配口（工单 014）。旁路 API 与对话主路都从这里拿。

    返回 `(runner, method_label, note)`：`note=None` 表示正常；请求 `model` 而模型通道
    不可用时退化为加权融合，**note 必须带原因**、label 必须是实际生效的那个——
    把退化标成 "model" 就是冒充已生效。

    装配只此一份：两处各写一遍就会各差一段（同 §5 第四条硬约束的病，只是长在排序上）。
    """
    from .model_rerank_runner import ModelRerankRunner
    from .weight_rerank_runner import WeightRerankRunner

    method = (config.get("method") or "weight").strip().lower()
    weights = config.get("weights") or None
    # HS-01：成员链要求失败上抛给链做切换——显式 fallback_weights=None 时不得在成员内静默退化
    fallbackWeights = config.get("fallback_weights", weights)
    providerKind = str(config.get("rerank_provider_kind") or "http").strip().lower()
    if method not in ("weight", "model"):
        raise ValueError(f"未知 rerank method: {method!r}（有效值: weight / model）")
    if providerKind not in ("http", "local_bge", "local", "llm"):
        raise ValueError(
            f"未知 rerank provider 类型: {providerKind!r}（有效值: http / local_bge / llm）"
        )

    if method == "model":
        from neurova.llm import rerank_client as rc

        if providerKind in ("local_bge", "local"):
            from .local_rerank_provider import buildLocalBgeProvider

            try:
                provider = buildLocalBgeProvider(
                    modelPath=str(config.get("rerank_model_path") or ""),
                    modelName=str(config.get("rerank_model_name") or ""),
                )
            except rc.RerankConfigError as e:
                return WeightRerankRunner(weights), "weight", {
                    "requested": "model", "provider_kind": "local_bge", "reason": e.reason}
            return ModelRerankRunner(provider, fallback_weights=fallbackWeights), "model", None

        if providerKind == "llm":
            from .llm_rerank_provider import buildLlmRerankProvider

            try:
                provider = buildLlmRerankProvider(config.get("llm_call"))
            except rc.RerankConfigError as e:
                return WeightRerankRunner(weights), "weight", {
                    "requested": "model", "provider_kind": "llm", "reason": e.reason}
            return ModelRerankRunner(provider, fallback_weights=fallbackWeights), "model", None

        provider_name = str(config.get("rerank_provider") or "").strip()
        if providerResolver is None:
            providerResolver = rc.build_rerank_provider
        try:
            provider = providerResolver(provider_name)
        except rc.RerankConfigError as e:
            # 只吞"配置类"故障：后端故障（RerankBackendError）继续上抛，
            # 让调用方按故障处理而不是被一次静默退化抹平。
            return WeightRerankRunner(weights), "weight", {
                "requested": "model", "reason": e.reason}
        if provider is None:
            return WeightRerankRunner(weights), "weight", {
                "requested": "model", "reason": "provider_unavailable:%s" % (provider_name or "(default)")}
        return ModelRerankRunner(provider, fallback_weights=fallbackWeights), "model", None
    return WeightRerankRunner(weights), "weight", None


class MemberChainRerankRunner:
    """重排成员链（HS-01）：按序尝试成员，失败记冷却并换下一个；全挂退化为输入序。

    members: ``[{"name": str, "runner": <obj with rerank(query, docs)>}, ...]``
    - 成员抛错 → 该成员进入冷却（``cooldownSeconds``，``clock`` 可注入便于测试）；
    - 冷却中的成员跳过（原因记入 errors）；成功成员返回其 scored 列表；
    - 全挂：按输入顺序返回 scored（等价不重排＝融合序），``lastTrace.method="degraded"``、
      ``note="all_members_failed"``，并带 ``failedMembers``/``cooldownRemaining``/``errors``。
    """

    def __init__(self, members, *, cooldownSeconds: float = 30.0, clock=None):
        import time as _time

        self._members = list(members or [])
        self._cooldownSeconds = max(0.0, float(cooldownSeconds))
        self._clock = clock or _time.monotonic
        self._cooldownUntil = {}
        self.lastTrace = {
            "method": "model", "note": None, "degraded": False,
            "member": None, "failedMembers": [], "cooldownRemaining": {}, "errors": [],
        }

    def _cooldownRemaining(self, name: str, now: float) -> float:
        until = self._cooldownUntil.get(name)
        return max(0.0, until - now) if until else 0.0

    def _snapshotCooldown(self, now: float):
        out = {}
        for member in self._members:
            name = str(member.get("name") or "")
            remaining = self._cooldownRemaining(name, now)
            if remaining > 0:
                out[name] = round(remaining, 1)
        return out

    def rerank(self, query, docs):
        if not docs:
            return []
        now = self._clock()
        errors = []
        for member in self._members:
            name = str(member.get("name") or "")
            remaining = self._cooldownRemaining(name, now)
            if remaining > 0:
                errors.append({"member": name, "error": f"cooldown:{remaining:.1f}s"})
                continue
            try:
                scored = member["runner"].rerank(query, docs)
            except Exception as e:  # noqa: BLE001 - 成员失败换下一个成员（冷却后不再重打）
                self._cooldownUntil[name] = now + self._cooldownSeconds
                errors.append({"member": name, "error": f"{type(e).__name__}: {e}"})
                continue
            self._cooldownUntil.pop(name, None)
            self.lastTrace = {
                "method": "model", "note": None, "degraded": False, "member": name,
                "failedMembers": [
                    e["member"] for e in errors
                    if not str(e.get("error") or "").startswith("cooldown:")
                ],
                "cooldownRemaining": self._snapshotCooldown(self._clock()),
                "errors": errors,
            }
            return scored
        self.lastTrace = {
            "method": "degraded", "note": "all_members_failed", "degraded": True,
            "member": None,
            "failedMembers": [str(m.get("name") or "") for m in self._members],
            "cooldownRemaining": self._snapshotCooldown(self._clock()),
            "errors": errors,
        }
        return [
            {"index": int(doc.get("index", pos)), "score": 0.0, "doc": doc}
            for pos, doc in enumerate(docs)
        ]
