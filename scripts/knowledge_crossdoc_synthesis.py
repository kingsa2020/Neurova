# -*- coding: utf-8 -*-
"""M5-lite CLI：跨文档合成候选的扫描 / 审阅 / 审批。

用法（默认关，必须显式开）：
    NEUROVA_CROSSDOC_SYNTHESIS=1 python scripts/knowledge_crossdoc_synthesis.py scan \
        --agent-id default --tenant-id default --user-id 1 --max-candidates 20
    python scripts/knowledge_crossdoc_synthesis.py list --status pending
    python scripts/knowledge_crossdoc_synthesis.py approve <candidate_id> --user-id 1
    python scripts/knowledge_crossdoc_synthesis.py reject <candidate_id> --reason "证据不足"

审批只在人工显式执行时发生；approve 写知识条目（source_type=crossdoc_synthesis），
不直写 knowledge_facts，不自动转正。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

# 本脚本全程往终端念中文（扫描/审批读数）。Windows 默认 cp936 控制台上不钉这两行，
# 任何一句 print 都会抛 UnicodeEncodeError 把退出码变 1——报错指向编码而非被诊断的
# 行为。钉 stdout 是**进程所有者**的责任（被 import 的模块不自己钉）。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
from typing import Any, Dict, List, Optional

# 直接 `python scripts/...` 执行时脚本目录在 sys.path，仓库根不在——补一次。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from neurova.knowledge.crossdoc_synthesis import (
    CrossDocCandidateStore,
    SYNTHESIS_ENV,
    synthesizeCandidates,
    synthesisEnabled,
)


#: 合成调用的输出预算。600 实测会被推理模型耗尽（finish=length、content 空），
#: 2000 在 free provider 上稳定产出 JSON；真实 provider 可按需下调。
MAX_SYNTH_TOKENS = 2000


def _llmFn(
    model: str,
    providerId: str = "",
    fallbackModel: str = "",
    fallbackProvider: str = "",
):
    from neurova.agent_core import AgentLLMClient
    from neurova.llm.json_retry import chatJsonWithRetry

    clients = [AgentLLMClient(model=model or "auto", provider_id=providerId or "")]
    if fallbackModel:
        clients.append(AgentLLMClient(
            model=fallbackModel, provider_id=fallbackProvider or "",
        ))

    def _call(prompt: str) -> str:
        return asyncio.run(chatJsonWithRetry(
            clients,
            prompt,
            maxTokens=MAX_SYNTH_TOKENS,
            attemptsPerClient=2,
            validate=lambda text: "{" in text,
        ))

    return _call


def _userScope(args: argparse.Namespace) -> Dict[str, Any]:
    return {
        "user_id": str(args.user_id),
        "role": "admin",
        "tenant_id": str(args.tenant_id),
    }


def cmdScan(args: argparse.Namespace) -> int:
    if not synthesisEnabled():
        print(json.dumps({
            "error": "M5-lite 合成门控未开（默认 off）",
            "env": SYNTHESIS_ENV,
        }, ensure_ascii=False))
        return 2
    from neurova.benchmark.rag_dataset_gen import generate_items
    from neurova.knowledge.repository import get_knowledge_repository

    repo = get_knowledge_repository()
    items = repo.visible_items(
        _userScope(args), scope="all", agent_id=str(args.agent_id),
    )
    if not items:
        print(json.dumps({"error": "知识库没有可见条目"}, ensure_ascii=False))
        return 2
    dataset = generate_items(
        items,
        # 出题采样必须比合成上限宽：max_candidates 是“最多合成几条”，
        # 不是“只尝试几个候选”。样本过窄时两题都可能因诱饵不足被丢弃。
        sample_n=max(int(args.max_candidates) * 5, 10),
        mode="cross_entry",
        rng_seed=args.rng_seed,
    )
    if dataset.get("error"):
        print(json.dumps({"error": dataset["error"]}, ensure_ascii=False))
        return 2
    result = synthesizeCandidates(
        dataset["dataset"],
        _llmFn(args.model, args.provider_id, args.fallback_model, args.fallback_provider),
        maxCandidates=args.max_candidates,
    )
    store = CrossDocCandidateStore()
    proposed: List[Dict[str, Any]] = []
    for cand in result["candidates"]:
        proposed.append(store.propose(
            question=cand["question"],
            answer=cand["answer"],
            support_chunk_ids=cand["support_chunk_ids"],
            used_chunk_ids=cand["used_chunk_ids"],
            quotes=cand["quotes"],
            agent_id=str(args.agent_id),
            tenant_id=str(args.tenant_id),
            owner_user_id=str(args.user_id),
        ))
    print(json.dumps({
        "gate": SYNTHESIS_ENV,
        "attempted": result["attempted"],
        "candidates": len(result["candidates"]),
        "rejected": len(result["rejected"]),
        "proposed": len(proposed),
        "pending": len(store.list(
            status="pending",
            agentId=str(args.agent_id),
            tenantId=str(args.tenant_id),
            ownerUserId=str(args.user_id),
        )),
        "reject_reasons": result["rejected"][:10],
    }, ensure_ascii=False, indent=2))
    return 0


def cmdList(args: argparse.Namespace) -> int:
    store = CrossDocCandidateStore()
    rows = store.list(
        status=args.status or None,
        agentId=str(args.agent_id),
        tenantId=str(args.tenant_id),
        ownerUserId=str(args.user_id),
    )
    print(json.dumps({"candidates": rows}, ensure_ascii=False, indent=2))
    return 0


def cmdApprove(args: argparse.Namespace) -> int:
    from neurova.knowledge.repository import get_knowledge_repository

    store = CrossDocCandidateStore()
    row = store.approve(
        args.candidate_id,
        get_knowledge_repository(),
        agentId=str(args.agent_id),
        tenantId=str(args.tenant_id),
        userName=str(args.user_id),
    )
    print(json.dumps(row, ensure_ascii=False, indent=2))
    return 0


def cmdReject(args: argparse.Namespace) -> int:
    store = CrossDocCandidateStore()
    row = store.reject(
        args.candidate_id, reason=str(args.reason), decided_by=str(args.user_id),
    )
    print(json.dumps(row, ensure_ascii=False, indent=2))
    return 0


def _addScopeArgs(subparser: argparse.ArgumentParser) -> None:
    """作用域参数挂到每个子命令：允许 `approve <id> --user-id 1` 这种自然写法。

    只挂顶层时，argparse 会在子命令后拒绝 `--user-id`（实测 CLI approve 空输出，
    错误被 2>/dev/null 吞掉）。挂子命令后，before/after 两种位置都可解析。
    """
    subparser.add_argument("--agent-id", default="default")
    subparser.add_argument("--tenant-id", default="default")
    subparser.add_argument("--user-id", default="1")


def buildParser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="M5-lite 跨文档合成候选（默认关，人工审批）")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="扫描知识库并生成候选")
    _addScopeArgs(scan)
    scan.add_argument("--max-candidates", type=int, default=20)
    scan.add_argument("--rng-seed", type=int, default=7)
    scan.add_argument("--model", default="auto")
    scan.add_argument("--provider-id", default="", help="钉死 provider（如 sensetime）；空=按模型解析")
    scan.add_argument("--fallback-model", default="", help="主模型空返回/非 JSON 时的备用模型")
    scan.add_argument("--fallback-provider", default="", help="备用模型的 provider")
    scan.set_defaults(func=cmdScan)

    lst = sub.add_parser("list", help="列出候选")
    _addScopeArgs(lst)
    lst.add_argument("--status", default="pending", choices=["", "pending", "approved", "rejected"])
    lst.set_defaults(func=cmdList)

    approve = sub.add_parser("approve", help="审批通过并写知识条目")
    _addScopeArgs(approve)
    approve.add_argument("candidate_id")
    approve.set_defaults(func=cmdApprove)

    reject = sub.add_parser("reject", help="拒绝候选")
    _addScopeArgs(reject)
    reject.add_argument("candidate_id")
    reject.add_argument("--reason", default="")
    reject.set_defaults(func=cmdReject)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = buildParser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:  # noqa: BLE001 - CLI 诚实报错，不静默零分
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
