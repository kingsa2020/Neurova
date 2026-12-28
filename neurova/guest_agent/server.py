"""neurova-guest-agent 守护进程

来宾（Windows Sandbox / 容器 / VM）内运行的桌面动作守护进程：把与宿主**同一份**
actions.py / desktop_uia.py 动作实现经 HTTP 暴露，端口默认 8765。宿主侧 remote
后端（RS-1）经此驱动来宾桌面。

设计红线（立项书 §3 要点 2）：
- 复用现有契约，不另起实现 → guest 端动作语义与宿主逐字段一致
- 双向 token 鉴权（默认 bind 127.0.0.1 / 容器内网；无 token 拒）
- ActionResult 的 route/delivery 由**宿主侧**按通道附加（guest 只回基础动作结果）

RA-5/RA-6 契约：
- 每次 /action 回带 `ack_seq`（递增）与 `status`（applied / rejected_paused /
  rejected_permission / unsupported / failed），宿主据 ACK 映射 ActionResult；
- 分项 scope 授权：screenshot / input / shell / clipboard（缺省全开=兼容存量能力，
  可经 create_app(allowedScopes=...) 或 CLI --no-* / --allow-* 收窄），越权回
  `{success:false, code:"scope_denied", status:"rejected_permission", missing_permission:...}`；
- GET /capabilities（鉴权）广告运行时权限与 missing_permissions_hint；
- GET /health 也需鉴权（修复无鉴权探活缺口）。

运行：python -m neurova.guest_agent.server --port 8765 --token <secret>
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import hmac
import inspect
import io
import itertools
from typing import Any, Dict, Optional, Tuple

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from neurova.core.logger import get_logger

logger = get_logger(__name__)

DEFAULT_PORT = 8765
PROTOCOL_VERSION = 2

#: 分项授权 scope（唯一词表）
ALL_SCOPES = ("screenshot", "input", "shell", "clipboard")

#: 动作 kind → 所需 scope
SCOPE_BY_KIND: Dict[str, str] = {
    "screenshot": "screenshot",
    "screen_metadata": "screenshot",
    "dom_snapshot": "screenshot",
    "wait_surface": "screenshot",
    "list_windows": "screenshot",
    "click": "input",
    "type": "input",
    "scroll": "input",
    "key": "input",
    "paste": "input",
    "drag": "input",
    "click_element": "input",
    "set_value": "input",
    "shell": "shell",
    "launch_app": "shell",
    "window_control": "input",
    "clipboard_get": "clipboard",
    "clipboard_set": "clipboard",
}

_SCOPE_HINTS: Dict[str, str] = {
    "screenshot": "被控端未开放截图/观察（启动加 --allow-screenshot 或保持默认全开）",
    "input": "被控端未开放 GUI 输入（启动加 --allow-input 或保持默认全开）",
    "shell": "被控端未开放远端 shell（启动加 --allow-shell 或保持默认全开）",
    "clipboard": "被控端未开放剪贴板读写（启动加 --allow-clipboard 或保持默认全开）",
}


class ActionRequest(BaseModel):
    kind: str
    params: Dict[str, Any] = {}


def _make_auth(token: Optional[str], allowUnauthenticated: bool = False):
    async def _require_token(authorization: Optional[str] = Header(default=None)):
        if not token:
            if allowUnauthenticated:
                return  # 仅显式测试/受信内网注入允许绕过
            raise HTTPException(status_code=401, detail="guest agent token 未配置")
        provided = str(authorization or "")
        if not provided.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="guest agent token 校验失败")
        provided = provided[7:]
        if not provided or not hmac.compare_digest(provided, token):
            raise HTTPException(status_code=401, detail="guest agent token 校验失败")
    return _require_token


def _resolveScopes(allowedScopes: Optional[Any]) -> set:
    """scope 集解析：None=默认全开（兼容存量）；显式 iterable 按成员过滤。"""
    if allowedScopes is None:
        return set(ALL_SCOPES)
    try:
        chosen = {str(item).strip().lower() for item in allowedScopes}
    except TypeError:
        chosen = set()
    return chosen & set(ALL_SCOPES)


def _ackStatus(result: Any) -> str:
    """从动作结果推导 ACK 状态（封闭五枚举）。"""
    if not isinstance(result, dict):
        return "failed"
    explicit = str(result.get("status") or "").strip()
    if explicit:
        return explicit
    if result.get("success") is True:
        return "applied"
    if result.get("success") is False or result.get("error"):
        guardrail = result.get("guardrail")
        guardralCode = str(guardrail.get("code") or "") if isinstance(guardrail, dict) else ""
        code = guardralCode or str(result.get("code") or "")
        if code == "desktop_paused":
            return "rejected_paused"
        if code in ("permission_required", "scope_denied", "cursor_unavailable"):
            return "rejected_permission"
        if code in ("unsupported_method", "capability_unsupported"):
            return "unsupported"
        actionResult = result.get("action_result")
        if isinstance(actionResult, dict) and actionResult.get("effect") == "refused":
            refusal = str(actionResult.get("refusal_code") or "")
            if refusal == "desktop_paused":
                return "rejected_paused"
            if refusal in ("permission_required", "scope_denied"):
                return "rejected_permission"
            if refusal == "unsupported_method":
                return "unsupported"
        return "failed"
    return "applied"


def _parseRegion(region: Any) -> Optional[Tuple[int, int, int, int]]:
    if isinstance(region, dict):
        try:
            return (
                int(region["x"]), int(region["y"]),
                int(region["width"]), int(region["height"]),
            )
        except (KeyError, TypeError, ValueError):
            return None
    if isinstance(region, (list, tuple)) and len(region) == 4:
        try:
            return tuple(int(v) for v in region)  # type: ignore[return-value]
        except (TypeError, ValueError):
            return None
    return None


def _cropPng(png: bytes, region: Any) -> Optional[bytes]:
    parsed = _parseRegion(region)
    if parsed is None or not png:
        return None
    x, y, width, height = parsed
    if width <= 0 or height <= 0:
        return None
    from PIL import Image

    img = Image.open(io.BytesIO(png)).convert("RGB")
    imgW, imgH = img.size
    left = max(0, min(x, imgW))
    top = max(0, min(y, imgH))
    right = max(0, min(x + width, imgW))
    bottom = max(0, min(y + height, imgH))
    if right <= left or bottom <= top:
        return None
    buf = io.BytesIO()
    img.crop((left, top, right, bottom)).save(buf, format="PNG")
    return buf.getvalue()


def create_app(manager: Any = None, uia_manager: Any = None, token: Optional[str] = None,
               allowUnauthenticated: bool = False, allowedScopes: Optional[Any] = None) -> FastAPI:
    """构建 guest agent ASGI 应用。manager/uia_manager 注入便于测试
    （默认真机 ComputerUseManager / DesktopUIAManager）。

    安全契约（审计 C2）：未配置 token 时拒绝构建（fail-closed）；仅
    `allowUnauthenticated=True` 的显式测试/受信内网注入允许绕过。token 比较走
    `hmac.compare_digest`（常量时间）。
    """
    # Proactor accept 守护：同 neurova/api/app.py::create_app 的装配理由
    # （WinError 64/995 瞬时失败重挂监听，防一次客户端 RST 拆掉监听）。幂等。
    from neurova.core.proactor_accept_guard import installProactorAcceptGuard

    installProactorAcceptGuard()

    if not token and not allowUnauthenticated:
        raise RuntimeError(
            "guest agent 未配置 --token：拒绝启动（审计 C2 fail-closed）；"
            "测试/受信内网请显式传 allowUnauthenticated=True"
        )
    app = FastAPI(title="neurova-guest-agent")
    auth = _make_auth(token, allowUnauthenticated=allowUnauthenticated)
    scopes = _resolveScopes(allowedScopes)
    ackSeq = itertools.count(1)
    auditKind: "contextvars.ContextVar[str]" = contextvars.ContextVar(
        "guest_audit_kind", default=""
    )

    def _finish(result: Any) -> Dict[str, Any]:
        out = dict(result) if isinstance(result, dict) else {"result": result}
        out.setdefault("ack_seq", next(ackSeq))
        out.setdefault("status", _ackStatus(out))
        logger.info(
            "[GUEST_AUDIT] kind=%s status=%s ack_seq=%s success=%s",
            auditKind.get() or "?", out.get("status"), out.get("ack_seq"),
            bool(out.get("success")),
        )
        return out

    def _mgr():
        if manager is not None:
            return manager
        from neurova.computer_use import get_computer_use_manager

        return get_computer_use_manager()

    def _uia_mgr():
        if uia_manager is not None:
            return uia_manager
        from neurova.computer_use.desktop_uia import get_desktop_uia_manager

        return get_desktop_uia_manager()

    @app.get("/health", dependencies=[Depends(auth)])
    async def health():
        return {"ok": True, "agent": "neurova-guest-agent",
                "protocol_version": PROTOCOL_VERSION}

    @app.get("/capabilities", dependencies=[Depends(auth)])
    async def capabilities():
        scopeMap = {name: (name in scopes) for name in ALL_SCOPES}
        missing = [
            _SCOPE_HINTS[name] for name in ALL_SCOPES if not scopeMap[name]
        ]
        return {
            "success": True,
            "agent": "neurova-guest-agent",
            "protocol_version": PROTOCOL_VERSION,
            "scopes": scopeMap,
            "missing_permissions_hint": missing,
            "actions": sorted(SCOPE_BY_KIND),
        }

    @app.post("/action", dependencies=[Depends(auth)])
    async def action(body: ActionRequest):
        from neurova.computer_use import actions

        mgr = _mgr()
        kind = body.kind
        p = body.params or {}
        auditKind.set(kind)
        scope = SCOPE_BY_KIND.get(kind)
        if scope is None:
            return _finish({
                "success": False,
                "error": f"guest agent 未知动作: {kind}",
                "code": "unsupported_method",
                "status": "unsupported",
            })
        if scope not in scopes:
            return _finish({
                "success": False,
                "error": f"guest agent scope 未授权: {scope}（{kind}）",
                "code": "scope_denied",
                "status": "rejected_permission",
                "missing_permission": scope,
            })
        try:
            if kind == "screenshot":
                png = await asyncio.to_thread(actions.screenshot_bytes, mgr)
                if png is None:
                    result: Dict[str, Any] = {"success": False, "error": "无可用截图后端"}
                else:
                    region = p.get("region")
                    if region is not None:
                        cropped = await asyncio.to_thread(_cropPng, png, region)
                        if cropped is None:
                            result = {"success": False, "error": "region 越界或格式非法",
                                      "code": "missing_params"}
                            return _finish(result)
                        png = cropped
                    result = {"success": True, "format": "png", "size_bytes": len(png),
                              "png_b64": base64.b64encode(png).decode("ascii")}
                    if region is not None:
                        parsed = _parseRegion(region)
                        if parsed is not None:
                            result["region"] = {
                                "x": parsed[0], "y": parsed[1],
                                "width": parsed[2], "height": parsed[3],
                            }
                return _finish(result)
            if kind == "click":
                result = await asyncio.to_thread(
                    actions.click_screenshot_point, mgr, p.get("x"), p.get("y"), p.get("button", "left")
                )
                return _finish(result)
            if kind == "type":
                result = await asyncio.to_thread(
                    actions.type_text, mgr, p.get("text"), p.get("interval", 0.05))
                return _finish(result)
            if kind == "scroll":
                result = await asyncio.to_thread(
                    actions.scroll, mgr, p.get("scroll_x", 0), p.get("scroll_y", 0),
                    p.get("x"), p.get("y"),
                )
                return _finish(result)
            if kind in ("dom_snapshot", "click_element", "set_value"):
                result = await asyncio.to_thread(_uia_action, kind, p, _uia_mgr())
                return _finish(result)
            if kind == "wait_surface":
                result = await asyncio.to_thread(
                    _uia_mgr().wait_surface,
                    p.get("kind"), p.get("window_title"), p.get("pid"),
                    int(p.get("timeout_ms") or 5000),
                )
                return _finish(result)
            if kind == "list_windows":
                result = await asyncio.to_thread(
                    _uia_mgr().list_windows, int(p.get("limit") or 50)
                )
                return _finish(result)
            if kind == "key":
                result = await asyncio.to_thread(
                    actions.press_key, mgr, p.get("key"), p.get("repeat", 1), p.get("interval", 0.05)
                )
                return _finish(result)
            if kind == "paste":
                result = await asyncio.to_thread(actions.paste_text, mgr, p.get("text"))
                return _finish(result)
            if kind == "drag":
                result = await asyncio.to_thread(
                    actions.drag, mgr, p.get("start_x"), p.get("start_y"),
                    p.get("end_x"), p.get("end_y"), p.get("duration", 0.5), p.get("button", "left"),
                )
                return _finish(result)
            if kind == "screen_metadata":
                meta = await asyncio.to_thread(mgr.screen_metadata)
                result = {"success": meta is not None, "metadata": meta}
                return _finish(result)
            if kind == "shell":
                shellFn = getattr(mgr, "shell", None)
                if shellFn is None:
                    return _finish({"success": False, "error": "guest manager 不支持 shell",
                                    "code": "unsupported_method", "status": "unsupported"})
                raw = shellFn(
                    p.get("command"), timeout=int(p.get("timeout") or 30),
                    cwd=p.get("workdir"),
                )
                if inspect.isawaitable(raw):
                    raw = await raw
                result = dict(raw) if isinstance(raw, dict) else {"error": "shell 返回格式异常"}
                result["success"] = int(result.get("returncode", -1)) == 0
                return _finish(result)
            if kind == "clipboard_get":
                getter = getattr(mgr, "_getClipboardText", None)
                if not callable(getter):
                    return _finish({"success": False, "error": "guest manager 不支持剪贴板读取",
                                    "code": "unsupported_method", "status": "unsupported"})
                text = await asyncio.to_thread(getter)
                return _finish({"success": True, "text": str(text or "")})
            if kind == "clipboard_set":
                setter = getattr(mgr, "_setClipboardText", None)
                if not callable(setter):
                    return _finish({"success": False, "error": "guest manager 不支持剪贴板写入",
                                    "code": "unsupported_method", "status": "unsupported"})
                wrote = await asyncio.to_thread(setter, str(p.get("text") or ""))
                return _finish({"success": bool(wrote)})
            if kind == "launch_app":
                from neurova.computer_use import window_ops

                args = p.get("args") or []
                if not isinstance(args, list) or any(not isinstance(a, str) for a in args):
                    return _finish({"success": False, "error": "args 必须是字符串数组",
                                    "code": "missing_params"})
                if p.get("executable"):
                    outcome = await asyncio.to_thread(
                        window_ops.launchExecutable, str(p["executable"]), args, p.get("cwd")
                    )
                    target = outcome.get("executable") or str(p["executable"])
                else:
                    name = str(p.get("name") or "").strip()
                    shortcut, candidates = await asyncio.to_thread(
                        window_ops.resolveStartMenuApp, name
                    )
                    if shortcut is None:
                        code = "ambiguous_ref" if candidates else "ref_not_found"
                        msg = (f"应用名匹配到多个候选，拒绝猜测: {name}"
                               if candidates else f"Start Menu 未找到应用: {name}")
                        out = {"success": False, "error": msg, "code": code}
                        if candidates:
                            out["candidates"] = [c.stem for c in candidates[:10]]
                        return _finish(out)
                    outcome = await asyncio.to_thread(window_ops.launchShortcut, shortcut)
                    target = str(shortcut)
                if not outcome.get("ok"):
                    code = str(outcome.get("code") or "backend_error")
                    return _finish({"success": False,
                                    "error": str(outcome.get("error") or "启动失败"),
                                    "code": code})
                return _finish({"success": True, "target": target,
                                "pid": int(outcome.get("pid") or 0)})
            if kind == "window_control":
                from neurova.computer_use import window_ops

                actionName = str(p.get("action") or "").strip().lower()
                try:
                    hwnd = int(p.get("hwnd") or 0)
                except (TypeError, ValueError):
                    hwnd = 0
                if actionName == "activate":
                    outcome = await asyncio.to_thread(window_ops.activateWindow, hwnd)
                elif actionName == "resize":
                    rect = p.get("rect") or ()
                    try:
                        rectTuple = tuple(int(v) for v in rect)
                    except (TypeError, ValueError):
                        return _finish({"success": False, "error": "rect 须为四整数",
                                        "code": "missing_params"})
                    outcome = await asyncio.to_thread(
                        window_ops.resizeWindow, hwnd, rectTuple)
                else:
                    return _finish({"success": False, "error": "action 须为 activate|resize",
                                    "code": "missing_params"})
                resultDict = dict(outcome) if isinstance(outcome, dict) else {
                    "ok": False, "effect": "refused", "code": "backend_error"}
                resultDict["success"] = (
                    bool(resultDict.get("ok"))
                    or str(resultDict.get("effect") or "") in {
                        "confirmed", "partial", "suspected_noop", "unverifiable",
                    }
                )
                return _finish(resultDict)
            return _finish({"success": False, "error": f"guest agent 未知动作: {kind}",
                            "status": "unsupported"})
        except Exception as e:  # noqa: BLE001 — guest 语义：错误也回结构化
            # 明细进服务端日志，响应只留异常类名 + 稳定 code，避免异常原文
            # （内部路径/参数）经 /action 回给外部调用方（CodeQL #790
            # py/stack-trace-exposure）。
            logger.warning("guest agent 动作 %s 失败: %s", kind, e)
            return _finish({
                "success": False,
                "error": f"guest agent 动作执行失败（{type(e).__name__}）",
                "code": "backend_error",
            })

    return app


def _uia_action(kind: str, p: Dict[str, Any], mgr: Any) -> Dict[str, Any]:
    """桌面语义动作（UIA）——与宿主 desktop_uia 同一实现（mgr 注入）。"""
    gen = int(p["generation"]) if p.get("generation") is not None else None
    if kind == "dom_snapshot":
        return mgr.snapshot(
            window_title=p.get("window_title"),
            max_nodes=p.get("max_nodes"),
            max_depth=p.get("max_depth"),
            root_index=p.get("root_index"),
            root_runtime_id=p.get("root_runtime_id"),
            skeleton=p.get("skeleton") or False,
            surface_hwnd=p.get("surface_hwnd"),
        )
    if kind == "click_element":
        return mgr.click_element(
            p.get("index"), p.get("runtime_id"), p.get("window_title"),
            p.get("button", "left"), gen, p.get("surface_hwnd"),
        )
    return mgr.set_value(
        p.get("value"), p.get("index"), p.get("runtime_id"), p.get("window_title"), gen,
        p.get("surface_hwnd"),
    )


def main(argv: Optional[list] = None) -> None:
    import argparse

    import uvicorn

    ap = argparse.ArgumentParser(prog="neurova-guest-agent")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--token", default=None)
    ap.add_argument("--token-file", default=None,
                    help="从文件读取 token（推荐；避免明文进命令行/.wsb）")
    for scope in ALL_SCOPES:
        ap.add_argument(f"--allow-{scope}", action=argparse.BooleanOptionalAction,
                        default=True, help=f"允许被控端 {scope} 能力（默认开，--no-{scope} 关闭）")
    args = ap.parse_args(argv)
    token = args.token
    if args.token_file:
        try:
            from pathlib import Path

            token = Path(args.token_file).read_text(encoding="utf-8").strip()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"读取 guest agent token 文件失败: {exc}") from exc
    scopes = {scope for scope in ALL_SCOPES if getattr(args, f"allow_{scope}")}
    # 同主入口：端口不可用必须在建 app 之前报出（同源判据，见 neurova/core/port_guard.py）。
    from neurova.core.port_guard import preflightPortAvailable

    preflightPortAvailable(args.host, args.port)
    uvicorn.run(
        create_app(token=token, allowedScopes=scopes),
        host=args.host, port=args.port,
    )


if __name__ == "__main__":
    main()
