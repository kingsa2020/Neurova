# -*- coding: utf-8 -*-
"""CUA 代码动作车道（J8）：code_exec 解析白名单 + 沙箱执行。

定位（计划 2026-12-04 §2.4）：评测/显式审批沙箱专用车道，生产 computer_* 面
零变化。口径与 C1 动作白名单一致——非法形态显式记 invalid，不静默 no-op。

两层：
- ``parseCodeAction``：AST 静态校验（导入/危险调用/helper 开关/批量语句数），
  产出 executor-neutral 的 code_exec/finished/FAIL 字典；
- ``runInSandbox``：每步独立 ``python -I`` 子进程，代理 env 清洗、超时 kill、
  输出有界；变量不跨步（文件/应用状态跨步）。

诚实性：invalid/timed_out 都如实计数与回带，不冒充已执行/已成功。
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "ALLOWED_IMPORTS",
    "BLOCKED_CALLS",
    "OUTPUT_LIMIT_CHARS",
    "CuaFeatureFlags",
    "parseCodeAction",
    "scrubSandboxEnv",
    "runInSandbox",
]

#: 允许 import 的顶层模块（评测目标所需的封闭集；不开放任意导入）。
ALLOWED_IMPORTS = frozenset({
    "time", "os", "sys", "re", "json", "subprocess", "pathlib", "math",
    "random", "datetime", "io", "base64", "shutil", "glob", "csv",
    "statistics", "PIL", "pyautogui",
})

#: 恒禁调用（沙箱逃逸/自省面）；helper 开关另算。
BLOCKED_CALLS = frozenset({"eval", "exec", "compile", "__import__", "globals", "locals"})

#: helper 名 → flags 字段（未开 flag 即 invalid）。
_HELPER_FLAG = {
    "bash": "enable_bash",
    "ask_user": "enable_ask_user",
}

#: helper 前缀门（todo.update / todo.list）。
_HELPER_PREFIX = "todo."

OUTPUT_LIMIT_CHARS = 12_000
_DEFAULT_TIMEOUT_S = 300.0

_PROXY_ENV_KEYS = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
)


@dataclass
class CuaFeatureFlags:
    """车道能力开关（默认全关；评测报告必须附 flags 与步数预算）。"""

    enable_code: bool = False
    enable_bash: bool = False
    enable_batch: bool = False
    enable_screenshot_action: bool = False
    enable_todo: bool = False
    enable_intent: bool = False
    extra: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_flags(cls, flags: Any) -> "CuaFeatureFlags":
        """从 ``+code +bash`` 形态或 dict 解析；未知项忽略（不静默提权）。"""
        if isinstance(flags, cls):
            return flags
        if isinstance(flags, dict):
            known = {k: v for k, v in flags.items()
                     if k in cls.__dataclass_fields__ and k != "extra"}
            return cls(**known)
        text = " ".join(flags) if isinstance(flags, (list, tuple)) else str(flags or "")
        normalized = text.lower()
        values: Dict[str, bool] = {}
        for name in ("code", "bash", "batch", "screenshot_action", "todo", "intent"):
            marker = f"+{name.replace('_', '')}"
            compact = normalized.replace("_", "")
            if marker in compact:
                values[f"enable_{name}"] = True
        return cls(**values)


def _calledNames(tree: ast.AST) -> set:
    names: set = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            names.add(node.func.id)
        elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            names.add(f"{node.func.value.id}.{node.func.attr}")
    return names


def _importViolations(tree: ast.AST) -> List[str]:
    bad: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top not in ALLOWED_IMPORTS:
                    bad.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".")[0]
            if top and top not in ALLOWED_IMPORTS:
                bad.append(node.module or "")
    return bad


def parseCodeAction(
    code: str,
    flags: CuaFeatureFlags,
    *,
    timeout_s: float = _DEFAULT_TIMEOUT_S,
    screen_size: Tuple[int, int] = (1920, 1080),
    range_scale: float = 1000.0,
) -> Dict[str, Any]:
    """模型代码 → executor-neutral 动作（code_exec/finished/FAIL）。"""
    code = str(code or "").strip()
    if not code:
        return {"action_type": "FAIL", "error": "代码为空"}
    try:
        tree = ast.parse(code, mode="exec")
    except (SyntaxError, ValueError) as exc:
        return {"action_type": "FAIL", "error": f"invalid python: {exc}"}

    badImports = _importViolations(tree)
    if badImports:
        return {"action_type": "FAIL",
                "error": f"disallowed import(s): {', '.join(sorted(set(badImports)))}"}

    calls = _calledNames(tree)
    blocked = sorted(calls & BLOCKED_CALLS)
    if blocked:
        return {"action_type": "FAIL",
                "error": f"blocked call(s): {', '.join(blocked)}"}
    gatedOff: List[str] = []
    for name in sorted(calls):
        flagField = _HELPER_FLAG.get(name)
        if flagField and not getattr(flags, flagField):
            gatedOff.append(name)
        if name.startswith(_HELPER_PREFIX) and not flags.enable_todo:
            gatedOff.append("todo")
        if name == "web_search":
            gatedOff.append("web_search")
    if gatedOff:
        return {"action_type": "FAIL",
                "error": "disabled helper(s): " + ", ".join(sorted(set(gatedOff)))}

    if not flags.enable_batch and len(tree.body) > 1:
        return {"action_type": "FAIL",
                "error": "multiple top-level statements require enable_batch_actions=True"}

    finished = _terminationLiteral(tree)
    if finished is not None:
        return finished

    if not flags.enable_code:
        return {"action_type": "FAIL", "error": "code lane disabled (enable_code=False)"}

    return {
        "action_type": "code_exec",
        "code": code,
        "code_source": "code",
        "runtime": {
            "screen_w": int(screen_size[0]),
            "screen_h": int(screen_size[1]),
            "range_scale": float(range_scale),
            "enabled_helpers": {
                "bash": flags.enable_bash,
                "batch": flags.enable_batch,
                "screenshot_action": flags.enable_screenshot_action,
                "todo": flags.enable_todo,
                "intent": flags.enable_intent,
            },
        },
        "timeout_s": max(5.0, float(timeout_s)),
    }


def _terminationLiteral(tree: ast.AST) -> Optional[Dict[str, Any]]:
    """独立 ``terminate(...)`` 字面量调用 → finished 动作（参数须字面量）。"""
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.Expr):
        return None
    node = tree.body[0].value
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
        return None
    if node.func.id != "terminate":
        return None
    try:
        args = [ast.literal_eval(value) for value in node.args]
        kwargs = {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords if kw.arg}
    except (ValueError, TypeError):
        return None
    status = str(kwargs.get("status", args[0] if args else "success")).lower()
    status = "success" if status in {"success", "done", "succeeded", "ok"} else "failure"
    action: Dict[str, Any] = {"action_type": "finished", "status": status}
    answer = kwargs.get("answer", args[1] if len(args) > 1 else None)
    if answer is not None:
        action["answer"] = str(answer)
    return action


def scrubSandboxEnv(base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """沙箱 env：清宿主代理（httpx/子进程都吃不了 CIDR 写法），标 sandbox 位。"""
    env = dict(os.environ if base is None else base)
    for key in _PROXY_ENV_KEYS:
        env.pop(key, None)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env["NEUROVA_CUA_SANDBOX"] = "1"
    return env


def _bounded(text: str) -> Tuple[str, bool]:
    if text is None:
        return "", False
    if len(text) > OUTPUT_LIMIT_CHARS:
        return text[:OUTPUT_LIMIT_CHARS], True
    return text, False


def runInSandbox(
    code: str,
    *,
    timeout_s: float = _DEFAULT_TIMEOUT_S,
    workdir: Optional[str] = None,
    python: Optional[str] = None,
) -> Dict[str, Any]:
    """独立 ``python -I -c`` 子进程执行；超时 kill；输出有界；状态不跨步。"""
    exe = python or sys.executable
    startedAt = time.monotonic()
    proc = subprocess.Popen(
        [exe, "-I", "-c", str(code or "")],
        cwd=workdir,
        env=scrubSandboxEnv(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    timedOut = False
    try:
        outBytes, errBytes = proc.communicate(timeout=max(1.0, float(timeout_s)))
    except subprocess.TimeoutExpired:
        timedOut = True
        proc.kill()
        try:
            outBytes, errBytes = proc.communicate(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            outBytes, errBytes = b"", b""
    durationMs = int((time.monotonic() - startedAt) * 1000)
    stdout, outTrunc = _bounded((outBytes or b"").decode("utf-8", errors="replace"))
    stderr, errTrunc = _bounded((errBytes or b"").decode("utf-8", errors="replace"))
    returncode = int(proc.returncode if proc.returncode is not None else (-9 if timedOut else 0))
    return {
        "returncode": returncode,
        "stdout": stdout,
        "stderr": stderr,
        "timed_out": timedOut,
        "truncated": bool(outTrunc or errTrunc),
        "duration_ms": durationMs,
    }
