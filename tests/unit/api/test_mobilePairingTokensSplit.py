# -*- coding: utf-8 -*-
"""mobile_pairing 票据/密钥段迁出契约（T6 首刀）。

- 实现只在 `mobile_pairing_tokens`（单源），mobile_pairing 以同名再导出；
- 两本票据账仍是同一对象（测试/消费方 `.clear()` 语义不破）；
- 已死的 `_generate_ws_token`（零调用、零测试的旧 24h 凭证生成器）退役。
"""

import ast
from pathlib import Path

from neurova.api.endpoints import mobile_pairing as mp


def _defs(path: str) -> set[str]:
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    return {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def testTokenImplementationLivesInDedicatedModule():
    token_defs = _defs("neurova/api/endpoints/mobile_pairing_tokens.py")
    for name in ("_get_ws_secret", "_issueConnectTicket", "_consumeConnectTicket",
                 "_pruneTickets", "_verify_ws_token"):
        assert name in token_defs, f"{name} 未落在 tokens 模块"
        assert name not in _defs("neurova/api/endpoints/mobile_pairing.py"), (
            f"{name} 在 mobile_pairing 仍有第二份定义"
        )


def testReExportsAreSameObjects():
    from neurova.api.endpoints import mobile_pairing_tokens as tokens

    assert mp._issueConnectTicket is tokens._issueConnectTicket
    assert mp._consumeConnectTicket is tokens._consumeConnectTicket
    assert mp._verify_ws_token is tokens._verify_ws_token
    assert mp._outstanding_tickets is tokens._outstanding_tickets
    assert mp._spent_tickets is tokens._spent_tickets


def testDeadLegacyTokenGeneratorRetired():
    assert "_generate_ws_token" not in _defs("neurova/api/endpoints/mobile_pairing.py")
    assert "_generate_ws_token" not in _defs("neurova/api/endpoints/mobile_pairing_tokens.py")
