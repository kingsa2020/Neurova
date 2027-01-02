"""
Computer Use API 端点 v1.0.1-beta3 - 浏览器自动化增强版

隔离层级: 全局共享 + L1/L2 防火墙
"""

import asyncio
import os
import signal
from neurova.core.logger import get_logger
from pathlib import Path
import typing
from typing import Any, Dict, List, Optional

from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
import pydantic
from pydantic import BaseModel, Field, model_validator

from neurova.api.auth import get_current_user

logger = get_logger(__name__)


def _require_admin_dep():
    """路由内延迟获取 require_admin（模块导入顺序安全，参考 audio.py 做法）"""
    from neurova.api.deps import require_admin

    return require_admin()


def _resolve_safe_path(raw: str) -> Path:
    """把用户提供的路径限制在工作区根目录内，阻断路径穿越（BUG AUDIT S-02）。

    默认根目录为数据根下 `computer_root/`（F-51：原为 Path.cwd()，会随启动目录
    漂移），可用环境变量 NEUROVA_COMPUTER_ROOT 覆盖。
    未加约束前 /file/read 可读 /etc/passwd、.env、data/users.db，
    /file/write 可覆盖任意代码与配置文件。
    """
    from neurova.core.data_root import dataPath

    root = Path(os.environ.get("NEUROVA_COMPUTER_ROOT") or dataPath("computer_root")).resolve()
    candidate = Path(raw)
    target = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    if target != root and root not in target.parents:
        raise HTTPException(status_code=403, detail=f"路径越界，拒绝访问: {raw}")
    return target


# P0 安全修复: /shell、/file/read、/file/write 等端点可执行任意命令/读写任意文件，
# 必须要求认证（此前完全无鉴权，任何能访问端口的人均可 RCE）。
# BUG AUDIT S-01: 仅"已登录"仍不够——注册端点开放，攻击者可自注册后
# 直接拿到 shell。命令执行/文件读写进一步收敛到 admin。
router = APIRouter(dependencies=[Depends(get_current_user)])


# ── Models ─────────────────────────────────────────────


class ScreenshotRequest(BaseModel):
    region: typing.Optional[typing.List[int]] = None  # [x, y, w, h]
    format: str = "png"


class ClickRequest(BaseModel):
    x: int
    y: int
    button: str = "left"
    clicks: int = 1


class TypeRequest(BaseModel):
    text: str
    interval: Optional[float] = Field(
        default=None,
        description="逐字符间隔（缺省跟随动作速度档 NEUROVA_CU_ACTION_SPEED / advanced.computer_action_speed）",
    )


class ScrollRequest(BaseModel):
    x: int = 0
    y: int = 0
    dx: int = 0
    dy: int = -3


class ShellRequest(BaseModel):
    command: str
    timeout: int = 30


class CommandRequest(BaseModel):
    """B1 本地零模型命令（受控 REST 面；不进模型工具 schema）。"""

    text: str
    session_id: typing.Optional[str] = None


class FileReadRequest(BaseModel):
    path: str
    encoding: str = "utf-8"


class FileWriteRequest(BaseModel):
    path: str
    content: str
    encoding: str = "utf-8"


class SmartClickRequest(BaseModel):
    target: str = ""  # e.g. "登录按钮"
    ref: typing.Optional[str] = None  # 歧义后照 409 里的编号重发时带；与 target 二选一
    screenshot: typing.Optional[str] = None

    @model_validator(mode="after")
    def _requireOneAddressing(self) -> "SmartClickRequest":
        if not (self.target or "").strip() and not (self.ref or "").strip():
            raise ValueError("target 与 ref 至少给一个：前者按语义解析、后者按本次快照的编号")
        return self


class SmartTypeRequest(BaseModel):
    target: str = ""  # e.g. "用户名输入框"
    text: str
    ref: typing.Optional[str] = None  # 同上：歧义后照编号重发
    screenshot: typing.Optional[str] = None

    @model_validator(mode="after")
    def _requireOneAddressing(self) -> "SmartTypeRequest":
        if not (self.target or "").strip() and not (self.ref or "").strip():
            raise ValueError("target 与 ref 至少给一个：前者按语义解析、后者按本次快照的编号")
        return self


class BrowserNavigateRequest(BaseModel):
    url: str
    wait_until: str = "domcontentloaded"


class BrowserScreenshotRequest(BaseModel):
    full_page: bool = False


class BrowserClickRequest(BaseModel):
    selector: typing.Optional[str] = None
    text: typing.Optional[str] = None


class BrowserTypeRequest(BaseModel):
    selector: str
    text: str


class BrowserExtractTextRequest(BaseModel):
    selector: typing.Optional[str] = None


class BrowserExtractLinksRequest(BaseModel):
    selector: typing.Optional[str] = None


class BrowserExecuteJsRequest(BaseModel):
    script: str


class BrowserSnapshotRequest(BaseModel):
    pass


class BrowserClickRoleRequest(BaseModel):
    # 严格 schema：未知字段直接拒绝，防幻觉参数
    class Config:
        extra = "forbid"

    role: str
    name: typing.Optional[str] = None


class BrowserFillRoleRequest(BaseModel):
    class Config:
        extra = "forbid"

    role: str
    name: typing.Optional[str] = None
    text: str = ""


class BrowserScrapeRequest(BaseModel):
    url: str
    selectors: typing.Optional[dict] = None


# ── 浏览器命令总线──
# 判别联合：command Literal 字段区分命令；extra="forbid" 逐命令拒绝幻觉参数
class NavigateCmd(BaseModel):
    class Config:
        extra = "forbid"

    command: typing.Literal["navigate"] = "navigate"
    url: str
    generation: typing.Optional[int] = None


class DomSnapshotCmd(BaseModel):
    class Config:
        extra = "forbid"

    command: typing.Literal["dom_snapshot"] = "dom_snapshot"
    generation: typing.Optional[int] = None


class ClickRoleCmd(BaseModel):
    class Config:
        extra = "forbid"

    command: typing.Literal["click_role"] = "click_role"
    role: str
    name: typing.Optional[str] = None
    generation: typing.Optional[int] = None


class FillRoleCmd(BaseModel):
    class Config:
        extra = "forbid"

    command: typing.Literal["fill_role"] = "fill_role"
    role: str
    name: typing.Optional[str] = None
    text: str = ""
    generation: typing.Optional[int] = None


class ScreenshotCmd(BaseModel):
    class Config:
        extra = "forbid"

    command: typing.Literal["screenshot"] = "screenshot"


class ExtractTextCmd(BaseModel):
    class Config:
        extra = "forbid"

    command: typing.Literal["extract_text"] = "extract_text"


class ListTargetsCmd(BaseModel):
    class Config:
        extra = "forbid"

    command: typing.Literal["list_targets"] = "list_targets"


class OpenTargetCmd(BaseModel):
    class Config:
        extra = "forbid"

    command: typing.Literal["open_target"] = "open_target"
    url: typing.Optional[str] = None


class SwitchTargetCmd(BaseModel):
    class Config:
        extra = "forbid"

    command: typing.Literal["switch_target"] = "switch_target"
    target_id: str
    generation: typing.Optional[int] = None


class CloseTargetCmd(BaseModel):
    class Config:
        extra = "forbid"

    command: typing.Literal["close_target"] = "close_target"
    target_id: str
    generation: typing.Optional[int] = None


BrowserCommand = typing.Union[
    NavigateCmd,
    DomSnapshotCmd,
    ClickRoleCmd,
    FillRoleCmd,
    ScreenshotCmd,
    ExtractTextCmd,
    ListTargetsCmd,
    OpenTargetCmd,
    SwitchTargetCmd,
    CloseTargetCmd,
]

# 程序化校验入口（FastAPI 请求体校验与本适配器共享同一份 schema）
# pydantic v2 用 TypeAdapter；v1 环境回退 parse_obj_as（双版本兼容——
# 此前曾因"当前环境为 v1"的误判整体删除，实测 venv 为 pydantic 2.13）
if pydantic.VERSION >= "2":
    BrowserCommandAdapter = pydantic.TypeAdapter(BrowserCommand)
else:  # pragma: no cover - v1 环境兜底
    class _BrowserCommandAdapterV1:
        @staticmethod
        def validate_python(data):
            return pydantic.parse_obj_as(BrowserCommand, data)

    BrowserCommandAdapter = _BrowserCommandAdapterV1()


async def _dispatch_browser_command(cmd) -> Any:
    """命令 → BrowserManager 方法分发（generation 随命令透传）。

    R1-4 单源化：这是全部浏览器命令的唯一映射点——此前 /browser/execute
    注册了两条路由、三份 if/elif 副本，历史上已漂移。
    """
    from neurova.computer_use import get_computer_use_manager

    mgr = get_computer_use_manager()
    if isinstance(cmd, NavigateCmd):
        return await mgr.browser_navigate(cmd.url, generation=cmd.generation)
    if isinstance(cmd, DomSnapshotCmd):
        return await mgr.browser_dom_snapshot(generation=cmd.generation)
    if isinstance(cmd, ClickRoleCmd):
        return await mgr.browser_click_role(cmd.role, cmd.name, generation=cmd.generation)
    if isinstance(cmd, FillRoleCmd):
        return await mgr.browser_fill_role(cmd.role, cmd.name, cmd.text, generation=cmd.generation)
    if isinstance(cmd, ScreenshotCmd):
        return await mgr.browser_screenshot()
    if isinstance(cmd, ExtractTextCmd):
        return await mgr.browser_extract_text()
    if isinstance(cmd, ListTargetsCmd):
        return await mgr.browser_list_targets()
    if isinstance(cmd, OpenTargetCmd):
        return await mgr.browser_open_target(cmd.url)
    if isinstance(cmd, SwitchTargetCmd):
        return await mgr.browser_switch_target(cmd.target_id, cmd.generation)
    if isinstance(cmd, CloseTargetCmd):
        return await mgr.browser_close_target(cmd.target_id, cmd.generation)
    raise HTTPException(status_code=422, detail=f"未知浏览器命令类型: {type(cmd).__name__}")



# ── In-memory state ────────────────────────────────────

# 审计 §3.1-16：浏览器状态原为全局单份（跨用户串读——A 用户导航的 URL 出现在
# B 用户的读数里），且 history 无界增长。改为**按用户隔离 + 双限量**：
# 每用户 history 上限 _BROWSER_HISTORY_LIMIT，用户数上限 _BROWSER_STATE_MAX_USERS
# （LRU 逐出最旧），长驻进程内存不再单向膨胀。
_BROWSER_HISTORY_LIMIT = 50
_BROWSER_STATE_MAX_USERS = 64
_browser_state: Dict[str, Dict[str, Any]] = {}
_browser_state_order: List[str] = []
_action_log: typing.List[dict] = []


def _browserStateFor(user_id: str) -> Dict[str, Any]:
    """取当前用户的浏览器状态（懒创建，LRU 封顶用户数）。"""
    uid = str(user_id or "default")
    state = _browser_state.get(uid)
    if state is not None and uid in _browser_state_order:
        _browser_state_order.remove(uid)
    if state is None:
        while len(_browser_state_order) >= _BROWSER_STATE_MAX_USERS:
            oldest = _browser_state_order.pop(0)
            _browser_state.pop(oldest, None)
        state = {"url": None, "history": []}
        _browser_state[uid] = state
    _browser_state_order.append(uid)
    return state


def _recordBrowserNavigate(user_id: str, url: str) -> None:
    """记录一次导航（分用户、history 有界）。"""
    state = _browserStateFor(user_id)
    state["url"] = url
    state["history"].append(url)
    if len(state["history"]) > _BROWSER_HISTORY_LIMIT:
        del state["history"][: len(state["history"]) - _BROWSER_HISTORY_LIMIT]


def _log_action(action: str, detail: dict):
    import datetime

    _action_log.append({"action": action, "detail": detail, "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()})
    if len(_action_log) > 1000:
        _action_log.pop(0)


# ── Desktop endpoints ──────────────────────────────────


def _get_manager():
    """获取 ComputerUseManager（真实桌面/浏览器能力）"""
    from neurova.computer_use import get_computer_use_manager

    return get_computer_use_manager()


# ── C1-0（加固批）：REST 手动面与 agent 注入同域互斥 ──────────────
# 手动操控也是"前台输入"：click/type/scroll 执行窗口持前台租约 + desktop
# 车道，agent 会话持租约时手动操作得 409/controller_busy，反之 agent 前台
# 动作同样被拒（此前 REST 直调 manager，双向互不互斥）。screenshot 观察类
# 不 gate（暂停只停控制、监看继续）。本地物理桌面无租户归属（宿主资产，
# 登录门即归属面）；远程隔离平面的手动查看走面板截图事件面，不经本端点。
@contextmanager
def _manual_desktop_gate():
    from neurova.computer_use import foreground_lease
    from neurova.computer_use.lane_mutex import DESKTOP_LANE, LaneRefusal, get_lane_mutex

    token = foreground_lease.acquireForegroundLease("rest-manual")
    if token is None:
        raise HTTPException(
            status_code=409,
            detail={"code": "controller_busy",
                    "message": "另一会话正持有前台输入（agent 正在操作桌面），请稍后再试"},
        )
    try:
        try:
            lane = get_lane_mutex().hold(DESKTOP_LANE, scope="rest-manual", owner="rest-manual")
        except LaneRefusal as refusal:
            raise HTTPException(
                status_code=409,
                detail={"code": refusal.code, "message": refusal.message},
            )
        with lane:
            yield
    finally:
        foreground_lease.releaseForegroundLease(token)


def _normalize_browser_result(result) -> dict:
    """BrowserResult(dataclass)/dict/None → 紧凑 dict"""
    if isinstance(result, dict):
        return result
    if result is None:
        return {"success": False, "error": "浏览器管理器不可用"}
    to_dict = getattr(result, "to_dict", None)
    if callable(to_dict):
        return dict(to_dict())
    return {"success": False, "error": "浏览器返回格式未知"}


def _browserFailureEnvelope(normalized: dict, fallbackDetail: str) -> JSONResponse:
    """浏览器失败 502 信封（W3 结构化错误信封透传）。

    detail 串原样保留（前端按字符串判读的契约不动）；normalized 里的结构化
    字段（error_code/phase/retryable/route 等）随 result 透传，不再压扁成裸串。
    """
    return JSONResponse(
        status_code=502,
        content={"detail": normalized.get("error") or fallbackDetail, "result": normalized},
    )


@router.post("/screenshot")
async def screenshot(body: ScreenshotRequest):
    """获取桌面截图（真实实现：PIL ImageGrab 后端）"""
    import base64

    _log_action("screenshot", {"region": body.region})
    region = tuple(body.region) if body.region else None
    data = await asyncio.to_thread(_get_manager().screenshot, region)
    if not data:
        raise HTTPException(status_code=503, detail="截图失败：无可用后端（需要 PIL/Pillow）")
    return {
        "code": 0,
        "message": "Screenshot captured",
        "data": {"format": body.format, "base64": base64.b64encode(data).decode("utf-8")},
    }


@router.post("/click")
async def click(body: ClickRequest):
    """鼠标点击操作（真实实现：pyautogui；入参=截图像素坐标，经坐标链换算）"""
    _log_action("click", {"x": body.x, "y": body.y, "button": body.button})
    with _manual_desktop_gate():
        ok = await asyncio.to_thread(_get_manager().click_screenshot_point, body.x, body.y, body.button)
    if not ok:
        raise HTTPException(status_code=503, detail="点击失败：需要 pyautogui")
    return {
        "code": 0,
        "message": f"Clicked ({body.x}, {body.y})",
        "data": {"success": True, "x": body.x, "y": body.y, "button": body.button},
    }


@router.post("/type")
async def type_text(body: TypeRequest):
    """键盘输入操作（真实实现：pyautogui；interval 缺省消费动作速度档单源）"""
    from neurova.computer_use.input_defaults import resolveInputPacing

    _log_action("type", {"length": len(body.text)})
    interval = (
        body.interval
        if body.interval is not None
        else resolveInputPacing().type_interval_seconds
    )
    with _manual_desktop_gate():
        ok = await asyncio.to_thread(_get_manager().type_text, body.text, interval)
    if not ok:
        raise HTTPException(status_code=503, detail="输入失败：需要 pyautogui")
    return {"code": 0, "message": f"Typed {len(body.text)} characters", "data": {"success": True, "length": len(body.text)}}


@router.post("/scroll")
async def scroll(body: ScrollRequest):
    """滚轮操作（真实实现：pyautogui；方向语义经 scroll_semantics 单源——符号保留）"""
    from neurova.computer_use import scroll_semantics

    _log_action("scroll", {"dx": body.dx, "dy": body.dy})
    vertical, horizontal = scroll_semantics(body.dx, body.dy)
    with _manual_desktop_gate():
        ok = await asyncio.to_thread(_get_manager().scroll, None, None, vertical, horizontal)
    if not ok:
        raise HTTPException(status_code=503, detail="滚动失败：需要 pyautogui")
    return {
        "code": 0,
        "message": "Scrolled",
        "data": {
            "success": True,
            "dx": body.dx,
            "dy": body.dy,
            "vertical_clicks": vertical,
            "horizontal_clicks": horizontal,
        },
    }


def _commandExecutor(currentUser: Dict[str, Any], sessionId: str):
    """REST /command 的最小执行器（同一 ToolExecutor 管道/授权/租约/审计）。"""
    from types import SimpleNamespace

    from neurova.tool_executor import ToolExecutor

    userId = str((currentUser or {}).get("user_id") or "")
    agent = SimpleNamespace(
        _current_user_id=userId,
        current_user_id=userId,
        config=SimpleNamespace(agent_id="rest-computer", user_id=userId),
        current_session_id=sessionId,
        _current_user_input="",
    )
    return ToolExecutor(agent)


@router.post("/command")
async def command(
    body: CommandRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """B1：本地零模型电脑命令（受控 REST 面）。

    复用 `/v1/computer/*` 鉴权（router 级 get_current_user）、前台租约/暂停位（同一
    `foreground_lease`/`desktop_pause` 单源）与共享 FastPlan 链（`validateFastPlan`
    →`DesktopAuthorizer`→`SharedStepExecutor`→`action_result`）。只接受白名单命令，
    不接受任意 shell/脚本；模型工具 schema 不含此入口。
    """
    from neurova.computer_use import fast_commands, mode_resolver

    text = str(body.text or "")
    _log_action("command", {"text_len": len(text)})
    if not fast_commands.localCommandsEnabled():
        raise HTTPException(
            status_code=403,
            detail={"code": "unsupported_method",
                    "message": "本地电脑命令通道已关闭（NEUROVA_CU_LOCAL_COMMANDS=off）"},
        )
    parsed = fast_commands.parseFastCommand(text)
    if parsed is None:
        raise HTTPException(
            status_code=400,
            detail={"code": "missing_params",
                    "message": "未命中本地命令白名单（仅支持 scroll/zoom/tab/按键/type/wait）"},
        )
    userId = str((current_user or {}).get("user_id") or "").strip()
    if not userId:
        raise HTTPException(
            status_code=401,
            detail={"code": "permission_required", "message": "缺少用户身份"},
        )
    if mode_resolver.requestedMode() == "off":
        raise HTTPException(
            status_code=403,
            detail={"code": "unsupported_method",
                    "message": "电脑操控已被 NEUROVA_CU_MODE=off 关闭"},
        )
    sessionId = str(body.session_id or "rest-command").strip() or "rest-command"
    from neurova.agent.turn_state import TurnState
    from neurova.auth.user_group_model import currentUserTenantId
    from neurova.computer_use import desktop_pause
    from neurova.core import turn_context as _tc
    from neurova.core.identity_context import (
        clear_request_user_id,
        get_request_user_id,
        set_request_user_id,
    )

    prevUser = get_request_user_id()
    prevSession = _tc.get_turn_session_id()
    prevInput = _tc.get_turn_user_input()
    set_request_user_id(userId)
    TurnState().set_request_identity(text, sessionId)
    try:
        tenant = str(currentUserTenantId() or "default")
        if desktop_pause.checkPaused(tenant, sessionId):
            raise HTTPException(
                status_code=409,
                detail={"code": "desktop_paused",
                        "message": "用户已暂停 Agent 桌面操作；恢复后再试"},
            )
        try:
            from neurova.computer_use import task_state as _task_state

            _task_state.bindTurnComputerState()
        except Exception:  # noqa: BLE001 - 状态绑定失败不阻断命令
            pass
        executor = _commandExecutor(current_user, sessionId)
        result = await fast_commands.executeLocalCommand(
            executor, text, tenantId=tenant, sessionKey=sessionId, source="rest",
        )
    finally:
        if prevUser:
            set_request_user_id(prevUser)
        else:
            clear_request_user_id()
        TurnState().set_request_identity(prevInput or "", prevSession)

    if result is None:
        raise HTTPException(
            status_code=403,
            detail={"code": "unsupported_method", "message": "本地命令通道关闭或模式被禁用"},
        )
    anchor = result.get("anchor") if isinstance(result.get("anchor"), dict) else {}
    anchorAr = anchor.get("action_result") if isinstance(anchor, dict) else {}
    topAr = result.get("action_result") if isinstance(result.get("action_result"), dict) else {}
    refusalCode = str(
        (anchorAr or {}).get("refusal_code")
        or (topAr or {}).get("refusal_code")
        or result.get("code")
        or ""
    )
    if refusalCode in ("controller_busy", "desktop_paused"):
        raise HTTPException(
            status_code=409,
            detail={"code": refusalCode,
                    "message": str(result.get("error") or refusalCode),
                    "result": result},
        )
    if refusalCode in ("permission_required", "unsupported_method", "sandbox_session_required"):
        raise HTTPException(
            status_code=403,
            detail={"code": refusalCode,
                    "message": str(result.get("error") or refusalCode),
                    "result": result},
        )
    return {"code": 0, "message": "command executed", "data": result}



# ── C1-2（加固批）：桌面会话控制权端面（人工暂停/接管/交还）──────────
# 暂停位与租约的归属校验在此层：属主本人或 admin；租户段现取。状态广播走
# computer_action 帧（tool=desktop_control，paused/controller 可选键）——
# 前端零新订阅。
class DesktopControlRequest(BaseModel):
    session_id: str = Field(..., description="目标会话 id")


class DesktopControlModeRequest(DesktopControlRequest):
    mode: str = Field(..., description="会话控制模式：view（只读观察）|background（终端/远程/设备）|operate（全量 GUI）")
    ttl_seconds: Optional[int] = Field(default=None, description="可选滑动租约秒数（缺省/0=不过期；到期自动回落 fallback）")
    fallback_mode: Optional[str] = Field(default=None, description="可选租约到期回落档 view|background（禁 operate）")


class DesktopRealtimeStartRequest(DesktopControlRequest):
    enable_audio: bool = Field(default=True, description="是否请求麦克风音频上行（受 NEUROVA_CU_VOICE 开关约束）")
    enable_frames: bool = Field(default=True, description="是否请求连续桌面帧上行（受 NEUROVA_CU_STREAM 开关约束）")
    fps: float = Field(default=10.0, description="连续帧目标帧率")
    max_edge: int = Field(default=960, description="连续帧最长边像素")
    text: Optional[str] = Field(default=None, description="启动后立即送入实时会话的初始文字指令")
    provider_id: str = Field(default="", description="指定实时 provider（缺省按 NEUROVA_REALTIME_* 或既有实时模型配置解析）")
    model: str = Field(default="", description="指定实时模型（缺省按 NEUROVA_REALTIME_* 或既有实时模型配置解析）")


class DesktopRealtimeTextRequest(DesktopControlRequest):
    text: str = Field(default="", description="送入实时会话的文字指令")


class DesktopRealtimeReviewRequest(DesktopControlRequest):
    review_id: str = Field(default="", description="待人工批准的评审单号")


def _requireSessionController(session_id, current_user, action):
    """会话控制权校验：属主本人或 admin；未知会话 404（暂停一个不存在的
    会话没有意义，不静默）。"""
    from neurova.session_repository import get_session_repository as get_session_manager

    uid = str((current_user or {}).get("user_id") or "")
    role = str((current_user or {}).get("role") or "user")
    summaries = get_session_manager().list_sessions()
    rec = next((x for x in summaries if str(x.get("session_id") or "") == str(session_id)), None)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"会话不存在: {session_id}")
    if role != "admin" and str(rec.get("user_id") or "") != uid:
        raise HTTPException(
            status_code=403,
            detail=f"无权{action}该会话（仅属主本人或管理员可操作）",
        )
    return rec


async def _broadcastDesktopControl(session_id, *, paused, controller, control_mode=None):
    """状态广播（computer_action 帧；失败静默不影响控制权操作本身）。

    直接 await（create_task 即发即忘在 TestClient 关 loop 前不执行，也不保证
    送达时序）——广播是本地内存队列投递，延迟可忽略。
    """
    try:
        from datetime import datetime

        from neurova.sync.session_sync_manager import (
            EventType,
            SessionEvent,
            get_session_sync_manager,
        )

        mgr = get_session_sync_manager()
        mgr.register_or_create_session(session_id=session_id, user_id="agent")
        payload = {
            "tool": "desktop_control",
            "params": {},
            "success": True,
            "summary": "用户暂停了 Agent 桌面操作" if paused else "Agent 桌面操作已恢复",
            "controller": controller,
            "timestamp": datetime.now().isoformat(),
        }
        # 恒带布尔：状态事件缺省即歧义（前端按"声明才更新"，False 也是事实）
        payload["paused"] = bool(paused)
        if control_mode is not None:
            payload["control_mode"] = control_mode
        event = SessionEvent(
            event_type=EventType.COMPUTER_ACTION,
            session_id=session_id,
            source_channel="tool",
            payload=payload,
        )
        await mgr.broadcast_event(session_id, event)
    except Exception:  # noqa: BLE001 - 广播失败不影响控制权操作本身
        logger.debug("desktop_control 状态广播失败", exc_info=True)


@router.post("/desktop/pause")
async def desktop_pause(body: DesktopControlRequest,
                        current_user: Any = Depends(get_current_user)):
    """人工暂停：置暂停位（agent 变更动作 desktop_paused 拒；观察类照常）。"""
    from neurova.auth.user_group_model import currentUserTenantId
    from neurova.computer_use import desktop_pause

    rec = _requireSessionController(body.session_id, current_user, "暂停")
    uid = str((current_user or {}).get("user_id") or "")
    ok = desktop_pause.pauseSession(
        str(currentUserTenantId() or ""), body.session_id, ownerKey=uid)
    await _broadcastDesktopControl(body.session_id, paused=True, controller="user")
    return {"code": 0, "data": {"session_id": body.session_id, "paused": ok,
                                "controller": "user", "agent": rec.get("agent_id") or ""}}


@router.post("/desktop/resume")
async def desktop_resume(body: DesktopControlRequest,
                         current_user: Any = Depends(get_current_user)):
    """恢复：清暂停位。"""
    from neurova.auth.user_group_model import currentUserTenantId
    from neurova.computer_use import desktop_pause

    _requireSessionController(body.session_id, current_user, "恢复")
    desktop_pause.resumeSession(str(currentUserTenantId() or ""), body.session_id)
    await _broadcastDesktopControl(body.session_id, paused=False, controller="agent")
    return {"code": 0, "data": {"session_id": body.session_id, "paused": False,
                                "controller": "agent"}}


@router.post("/desktop/takeover")
async def desktop_takeover(body: DesktopControlRequest,
                           current_user: Any = Depends(get_current_user)):
    """人工接管：暂停位 + 前台租约人工持有（owner=manual:<uid>）。

    双保险：agent 变更动作被暂停位拒（desktop_paused），即使有旁路也被租约
    controller_busy 拒。若 agent 正持有租约，归属校验通过即强制剥夺。
    """
    from neurova.auth.user_group_model import currentUserTenantId
    from neurova.computer_use import desktop_pause, foreground_lease

    _requireSessionController(body.session_id, current_user, "接管")
    uid = str((current_user or {}).get("user_id") or "")
    desktop_pause.pauseSession(
        str(currentUserTenantId() or ""), body.session_id, ownerKey=uid)
    prev = foreground_lease.forceRelease()
    token = foreground_lease.acquireForegroundLease(
        f"manual:{uid}", ttlSeconds=0)
    await _broadcastDesktopControl(body.session_id, paused=True, controller=f"manual:{uid}")
    return {"code": 0, "data": {"session_id": body.session_id, "paused": True,
                                "controller": f"manual:{uid}",
                                "deprived_from": prev or "", "leased": token is not None}}


@router.post("/desktop/release")
async def desktop_release(body: DesktopControlRequest,
                          current_user: Any = Depends(get_current_user)):
    """交还 Agent：清暂停位 + 释放/剥夺租约（本人持有直释，他人持有强制
    剥夺——剥夺入口的归属校验即本端点的会话控制权校验）。"""
    from neurova.auth.user_group_model import currentUserTenantId
    from neurova.computer_use import desktop_pause, foreground_lease

    _requireSessionController(body.session_id, current_user, "交还")
    desktop_pause.resumeSession(str(currentUserTenantId() or ""), body.session_id)
    prev = foreground_lease.forceRelease()
    await _broadcastDesktopControl(body.session_id, paused=False, controller="agent")
    return {"code": 0, "data": {"session_id": body.session_id, "paused": False,
                                "controller": "agent", "deprived_from": prev or ""}}


@router.post("/desktop/foreground-grant")
async def desktop_foreground_grant(body: DesktopControlRequest,
                                   ttl_seconds: int = 600,
                                   current_user: Any = Depends(get_current_user)):
    """授予该会话前台输入许可（J3，TTL 秒；属主/admin）。

    与 `/desktop/takeover`（人工接管/Agent 让位）是反向语义：本端点允许
    Agent 在用户在场时抢前台，TTL 到期自动失效。
    """
    from neurova.auth.user_group_model import currentUserTenantId
    from neurova.computer_use import delivery_policy

    _requireSessionController(body.session_id, current_user, "授予前台许可")
    uid = str((current_user or {}).get("user_id") or "")
    granted = delivery_policy.grantForeground(
        str(currentUserTenantId() or ""), body.session_id,
        ttlSeconds=ttl_seconds, owner=uid,
    )
    await _broadcastDesktopControl(body.session_id, paused=False, controller="agent")
    return {"code": 0, "data": {"session_id": body.session_id, **granted}}


@router.post("/desktop/foreground-revoke")
async def desktop_foreground_revoke(body: DesktopControlRequest,
                                    current_user: Any = Depends(get_current_user)):
    """撤销前台输入许可（J3，属主/admin）。"""
    from neurova.auth.user_group_model import currentUserTenantId
    from neurova.computer_use import delivery_policy

    _requireSessionController(body.session_id, current_user, "撤销前台许可")
    revoked = delivery_policy.revokeForeground(
        str(currentUserTenantId() or ""), body.session_id
    )
    return {"code": 0, "data": {"session_id": body.session_id, "revoked": revoked}}


@router.post("/desktop/control-mode")
async def desktop_control_mode_set(body: DesktopControlModeRequest,
                                   current_user: Any = Depends(get_current_user)):
    """设置会话控制模式（RA-3；属主/admin）：view/background/operate + 可选滑动租约。"""
    from neurova.auth.user_group_model import currentUserTenantId
    from neurova.computer_use import control_mode

    _requireSessionController(body.session_id, current_user, "设置控制模式")
    uid = str((current_user or {}).get("user_id") or "")
    try:
        data = control_mode.setMode(
            str(currentUserTenantId() or ""), body.session_id, body.mode,
            ttlSeconds=body.ttl_seconds or 0,
            fallbackMode=body.fallback_mode, owner=uid,
        )
    except control_mode.ControlModeError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "missing_params", "message": str(exc)},
        ) from exc
    await _broadcastDesktopControl(
        body.session_id, paused=False, controller=f"mode:{uid}",
        control_mode={"mode": data["mode"], "fallback": data["fallback"],
                      "lease_remaining_seconds": data["lease_remaining_seconds"]},
    )
    return {"code": 0, "data": data}


@router.get("/desktop/control-mode")
async def desktop_control_mode_get(session_id: str,
                                   current_user: Any = Depends(get_current_user)):
    """读取会话当前控制模式（RA-3；属主/admin）。"""
    from neurova.auth.user_group_model import currentUserTenantId
    from neurova.computer_use import control_mode

    _requireSessionController(session_id, current_user, "读取控制模式")
    data = control_mode.status(str(currentUserTenantId() or ""), session_id)
    return {"code": 0, "data": data}


@router.post("/desktop/emergency-stop", dependencies=[Depends(_require_admin_dep())])
async def desktop_emergency_stop(current_user: Any = Depends(get_current_user)):
    """租户全域紧急停止（admin）：暂停本租户全部 Agent 桌面变更动作并剥夺前台租约。

    与 QuickDesk emergency_stop 同语义：只停 Agent 控制，观察类（截图/快照/等待）
    与人工手动面照常；解除走 `/desktop/emergency-resume`。复用 desktop_pause 单源，
    不新建第二套停止机制。
    """
    from neurova.auth.user_group_model import currentUserTenantId
    from neurova.computer_use import desktop_pause, foreground_lease

    tenant = str(currentUserTenantId() or "")
    uid = str((current_user or {}).get("user_id") or "")
    ok = desktop_pause.pauseAll(tenant, ownerKey=uid)
    deprived = foreground_lease.forceRelease()
    return {"code": 0, "data": {
        "paused": True, "scope": "tenant", "tenant_id": tenant,
        "controller": f"manual:{uid}", "paused_ok": ok,
        "deprived_from": deprived or "",
    }}


@router.post("/desktop/emergency-resume", dependencies=[Depends(_require_admin_dep())])
async def desktop_emergency_resume(current_user: Any = Depends(get_current_user)):
    """解除租户全域紧急停止（admin）。"""
    from neurova.auth.user_group_model import currentUserTenantId
    from neurova.computer_use import desktop_pause

    tenant = str(currentUserTenantId() or "")
    resumed = desktop_pause.resumeAll(tenant)
    return {"code": 0, "data": {
        "paused": False, "scope": "tenant", "tenant_id": tenant,
        "resumed": resumed,
    }}


# ── 实时会话（Realtime Lane）产品入口：/desktop/realtime/* ──────────────
# 属主本人或 admin（与 /desktop/* 家族同一 _requireSessionController）；能力门复用
# resolveStreamLane（realtime_host → negotiateRealtimeCapability 同一道门，不新造）；
# 会话事件经 computer_action 帧（tool=realtime）广播给前端既有订阅，前端零新订阅。
_PENDING_REALTIME_BROADCASTS: set = set()


def _realtimeScope(session_id: str):
    from neurova.auth.user_group_model import currentUserTenantId
    from neurova.computer_use.scoped_state import SessionScope

    return SessionScope(str(currentUserTenantId() or "default"), str(session_id))


def _realtimeEventSummary(kind: str, fields: Dict[str, Any]) -> str:
    if kind == "status":
        state = str(fields.get("state") or "")
        reason = str(fields.get("reason") or "")
        return f"实时会话状态：{state}" + (f"（{reason}）" if reason else "")
    if kind == "speech":
        return str(fields.get("text") or "实时语音输出")
    if kind == "overlay":
        from neurova.computer_use.overlay import overlayEventSummary

        state = fields.get("overlay") if isinstance(fields.get("overlay"), dict) else fields
        return overlayEventSummary(state)
    if kind == "safety_verdict":
        return str(fields.get("message") or fields.get("code") or "实时安全裁决")
    if kind == "voice_control":
        return f"语音控制：{fields.get('action', '')}"
    return f"实时会话事件：{kind}"


async def _broadcastRealtimeEvent(session_id: str, event: Dict[str, Any]) -> None:
    """实时会话 UI 事件广播（computer_action 帧，tool=realtime；失败静默不影响会话）。

    R3 覆盖层契约：`kind=overlay` 帧的 `payload.overlay` 恒为
    `{marks, notes, summary, revision, coordinate_space}`（`buildOverlayStatePayload`
    单源产出，无像素/无 base64）；不再把状态键摊平到 payload 顶层，事件顶层 `summary`
    只给计数/版本摘要（`overlayEventSummary`，不含 note 原文）。旧四形状
    `payload.overlay = {marks, summary}`（`computer_point_at`）由同一键位兼容。
    """
    try:
        from datetime import datetime

        from neurova.sync.session_sync_manager import (
            EventType,
            SessionEvent,
            get_session_sync_manager,
        )

        kind = str((event or {}).get("kind") or "")
        fields = dict((event or {}).get("payload") or {})
        actionTool = str(fields.pop("tool", "") or "")
        if kind == "overlay":
            from neurova.computer_use.overlay import buildOverlayStatePayload

            rawState = fields.get("overlay") if isinstance(fields.get("overlay"), dict) else fields
            fields = {"overlay": buildOverlayStatePayload(rawState)}
        payload = {
            "tool": "realtime",
            "kind": kind,
            **fields,
            "params": {},
            "success": True,
            "summary": _realtimeEventSummary(kind, fields),
            "timestamp": datetime.now().isoformat(),
        }
        if actionTool and actionTool != "realtime":
            payload["action_tool"] = actionTool
        mgr = get_session_sync_manager()
        mgr.register_or_create_session(session_id=session_id, user_id="agent")
        syncEvent = SessionEvent(
            event_type=EventType.COMPUTER_ACTION,
            session_id=session_id,
            source_channel="tool",
            payload=payload,
        )
        await mgr.broadcast_event(session_id, syncEvent)
    except Exception:  # noqa: BLE001 - 广播失败不影响实时会话本身
        logger.debug("realtime 事件广播失败", exc_info=True)


def _realtimeForwarder(loop: asyncio.AbstractEventLoop, session_id: str):
    """会话事件转发回调：把同步事件投递到请求所在事件循环广播。"""

    def forward(scope, event) -> None:
        coro = _broadcastRealtimeEvent(session_id, dict(event or {}))
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop and not loop.is_closed():
            task = loop.create_task(coro)
            _PENDING_REALTIME_BROADCASTS.add(task)
            task.add_done_callback(_PENDING_REALTIME_BROADCASTS.discard)
            return
        if loop.is_closed():
            coro.close()
            return
        try:
            future = asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:
            coro.close()
            return
        _PENDING_REALTIME_BROADCASTS.add(future)
        future.add_done_callback(_PENDING_REALTIME_BROADCASTS.discard)

    return forward


def _realtimeUnavailableMessage(reason: str) -> str:
    if reason == "stream_disabled":
        return "实时通道已关闭（NEUROVA_CU_STREAM=off），回退快慢批模式"
    if reason == "no_realtime_capability":
        return "当前模型不支持实时协议（no_realtime_capability）"
    if reason in ("permission_denied", "system_permission_missing"):
        return f"系统权限不足，无法启动实时会话（{reason}）"
    return f"实时会话不可用：{reason}"


@router.post("/desktop/realtime/start")
async def desktop_realtime_start(body: DesktopRealtimeStartRequest,
                                 current_user: Any = Depends(get_current_user)):
    """启动该会话的实时会话（属主/admin；能力门/ provider 不可用如实拒绝）。"""
    from neurova.computer_use import realtime_host as rh

    _requireSessionController(body.session_id, current_user, "启动实时会话")
    enableAudio = bool(body.enable_audio)
    enableFrames = bool(body.enable_frames)
    initialText = str(body.text or "").strip()
    if not enableAudio and not enableFrames and not initialText:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "missing_params",
                "reason": "no_media_requested",
                "message": "未请求任何媒体：至少开启 enable_audio 或 enable_frames 之一，或提供初始 text",
            },
        )
    scope = _realtimeScope(body.session_id)
    loop = asyncio.get_running_loop()
    uid = str((current_user or {}).get("user_id") or "")
    result = rh.startRealtimeForSession(
        scope,
        manager=_get_manager(),
        enableAudio=enableAudio,
        enableFrames=enableFrames,
        fps=body.fps,
        maxEdge=body.max_edge,
        providerId=body.provider_id,
        model=body.model,
        eventForward=_realtimeForwarder(loop, body.session_id),
        owner=uid,
    )
    if not result.get("ok"):
        code = str(result.get("code") or "realtime_start_failed")
        reason = str(result.get("reason") or code)
        if code == "realtime_unavailable":
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "unsupported_method",
                    "reason": reason,
                    "message": _realtimeUnavailableMessage(reason),
                    "lane": result.get("lane") or {},
                },
            )
        if code == "realtime_provider_unavailable":
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "realtime_provider_unavailable",
                    "reason": reason,
                    "message": f"实时 provider 不可用：{reason}（配置 NEUROVA_REALTIME_* 或既有实时模型配置）",
                    "provider": result.get("provider") or {},
                },
            )
        if code == "missing_params":
            raise HTTPException(
                status_code=400,
                detail={"code": "missing_params", "reason": reason,
                        "message": "实时会话参数不足"},
            )
        raise HTTPException(
            status_code=503,
            detail={"code": code, "reason": reason,
                    "message": f"实时会话启动失败：{reason}"},
        )
    if initialText:
        sent = rh.submitRealtimeText(scope, initialText, source="rest")
        if not sent.get("ok"):
            rh.stopRealtimeForSession(scope, reason="initial_text_failed")
            raise HTTPException(
                status_code=503,
                detail={
                    "code": str(sent.get("code") or "initial_text_failed"),
                    "reason": str(sent.get("reason") or "initial_text_failed"),
                    "message": "实时会话已建立但初始文字指令被拒，已回收会话",
                },
            )
        result = {**result, "initial_text": {"ok": True}}
    return {"code": 0, "data": result}


@router.post("/desktop/realtime/stop")
async def desktop_realtime_stop(body: DesktopControlRequest,
                                current_user: Any = Depends(get_current_user)):
    """停止该会话的实时会话（回收采集、关闭 provider；未运行如实回报 stopped=False）。"""
    from neurova.computer_use import realtime_host as rh

    _requireSessionController(body.session_id, current_user, "停止实时会话")
    scope = _realtimeScope(body.session_id)
    result = rh.stopRealtimeForSession(scope, reason="stopped")
    return {"code": 0, "data": {"session_id": body.session_id, **result}}


@router.get("/desktop/realtime/status")
async def desktop_realtime_status(session_id: str,
                                  current_user: Any = Depends(get_current_user)):
    """读取该会话的实时会话状态（无运行时 active=False / realtime=None）。"""
    from neurova.computer_use import realtime_host as rh

    _requireSessionController(session_id, current_user, "读取实时会话状态")
    scope = _realtimeScope(session_id)
    runtime = rh.activeRealtimeForScope(scope)
    entry = rh.getRealtimeEntry(scope)
    realtime = None
    if runtime is not None:
        rt = runtime.status()
        sessionStatus = dict(rt.get("session") or {})
        realtime = {
            "state": sessionStatus.get("state"),
            "reason": sessionStatus.get("reason") or "",
            "provider": sessionStatus.get("provider") or "",
            "contract": sessionStatus.get("contract"),
            "scope": rt.get("scope"),
            "runtime": rt.get("runtime"),
            "session": sessionStatus,
            "frames": rt.get("frames"),
            "audio": rt.get("audio"),
            "media_policy": rt.get("media_policy"),
            "provider_network": dict(sessionStatus.get("provider_network") or {}),
            "lane": dict(entry.lane) if entry is not None else {},
            "owner": entry.owner if entry is not None else "",
        }
    try:
        from neurova.computer_use.native_hud import nativeHudStatus

        hud = nativeHudStatus(scope)
    except Exception as e:  # noqa: BLE001 - HUD 状态读取失败如实进状态面
        hud = {
            "enabled": False,
            "running": False,
            "reason": "status_error",
            "error": type(e).__name__,
        }
    return {"code": 0, "data": {
        "session_id": session_id,
        "active": runtime is not None,
        "realtime": realtime,
        "hud": hud,
    }}


@router.post("/desktop/realtime/text")
async def desktop_realtime_text(body: DesktopRealtimeTextRequest,
                                current_user: Any = Depends(get_current_user)):
    """文字指令进实时会话（与语音同入口；无运行时 404、空文本 400、被拒 409）。"""
    from neurova.computer_use import realtime_host as rh

    _requireSessionController(body.session_id, current_user, "向实时会话发送文字")
    scope = _realtimeScope(body.session_id)
    result = rh.submitRealtimeText(scope, body.text, source="rest")
    code = str(result.get("code") or "")
    reason = str(result.get("reason") or "")
    if code == "realtime_not_active":
        raise HTTPException(
            status_code=404,
            detail={"code": "realtime_not_active", "reason": reason or code,
                    "message": "该会话没有运行中的实时会话"},
        )
    if code == "missing_params":
        raise HTTPException(
            status_code=400,
            detail={"code": "missing_params", "reason": reason or "empty_text",
                    "message": "实时会话文字指令不能为空"},
        )
    if not result.get("ok"):
        raise HTTPException(
            status_code=409,
            detail={"code": code or "realtime_rejected", "reason": reason,
                    "message": f"实时会话拒绝了文字指令：{reason or code}"},
        )
    return {"code": 0, "data": {"session_id": body.session_id, **result}}


@router.post("/desktop/realtime/review")
async def desktop_realtime_review(body: DesktopRealtimeReviewRequest,
                                  current_user: Any = Depends(get_current_user)):
    """人工批准一笔停在 review_required 的实时动作（属主/admin；过期/未知如实拒绝）。"""
    from neurova.computer_use import realtime_host as rh

    _requireSessionController(body.session_id, current_user, "批准实时会话评审")
    reviewId = str(body.review_id or "").strip()
    if not reviewId:
        raise HTTPException(
            status_code=400,
            detail={"code": "missing_params", "reason": "empty_review_id",
                    "message": "review_id 不能为空"},
        )
    scope = _realtimeScope(body.session_id)
    uid = str((current_user or {}).get("user_id") or "")
    result = rh.approveRealtimeReview(scope, reviewId, approver=uid)
    if result.get("code") == "realtime_not_active":
        raise HTTPException(
            status_code=404,
            detail={"code": "realtime_not_active", "reason": "realtime_not_active",
                    "message": "该会话没有运行中的实时会话"},
        )
    if not result.get("approved"):
        rejectedCode = str(result.get("code") or "review_rejected")
        raise HTTPException(
            status_code=409,
            detail={"code": rejectedCode, "reason": rejectedCode,
                    "message": "评审单已过期或不存在，无法批准"},
        )
    return {"code": 0, "data": {"session_id": body.session_id, **result}}


async def _terminateShellProcess(proc) -> None:
    """终止并回收 shell 子进程（F-51）：Windows 走 taskkill /T，POSIX 杀进程组。"""
    if proc is None or proc.returncode is not None:
        return
    try:
        if os.name == "nt":
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/F", "/T", "/PID", str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
        else:
            from neurova.security.process_reaper import signalGroup

            signalGroup(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:  # noqa: BLE001 - 回退到 proc.kill，仍须回收
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=3.0)
    except Exception:  # noqa: BLE001 - 回收超时不阻塞响应
        pass


@router.post("/shell", dependencies=[Depends(_require_admin_dep())])
async def shell(body: ShellRequest):
    """执行 Shell 命令"""
    proc = None
    try:
        shellKwargs = {} if os.name == "nt" else {"start_new_session": True}
        proc = await asyncio.create_subprocess_shell(
            body.command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            **shellKwargs,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=body.timeout)
        _log_action("shell", {"command": body.command[:100], "returncode": proc.returncode})
        return {
            "code": 0,
            "message": "Command executed",
            "data": {
                "stdout": stdout.decode(errors="replace"),
                "stderr": stderr.decode(errors="replace"),
                "returncode": proc.returncode,
            },
        }
    except asyncio.TimeoutError:
        await _terminateShellProcess(proc)
        raise HTTPException(status_code=408, detail="Command timed out")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/file/read", dependencies=[Depends(_require_admin_dep())])
async def file_read(body: FileReadRequest):
    """读取文件"""
    try:
        p = _resolve_safe_path(body.path)
        if not p.exists():
            raise HTTPException(status_code=404, detail=f"File not found: {body.path}")
        content = p.read_text(encoding=body.encoding)
        _log_action("file_read", {"path": body.path, "size": len(content)})
        return {"code": 0, "message": "File read", "data": {"content": content, "size": len(content)}}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/file/write", dependencies=[Depends(_require_admin_dep())])
async def file_write(body: FileWriteRequest):
    """写入文件"""
    try:
        p = _resolve_safe_path(body.path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body.content, encoding=body.encoding)
        _log_action("file_write", {"path": body.path, "size": len(body.content)})
        return {"code": 0, "message": "File written", "data": {"path": body.path, "size": len(body.content)}}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _refuseUnimplemented(feature: str, previousLie: str) -> typing.NoReturn:
    """占位端点的统一拒绝形态。

    `AGENTS.md` 修复教义第 2 条禁止把"没实现"写成成功：本函数是唯一的出口，
    沿用本仓既有口径（`knowledge_integration.py:205`、`:215`、`personality_router.py:102`）
    ——显式 501 + detail 点名"未实现"与**原先谎报成什么样子**，让调用方与运维可分诊。

    守卫：`tests/unit/api/test_computer_placeholder_honesty.py`
    （逐端点判据 + 全端点源码扫描，新写一个成功壳即红）。
    """
    raise HTTPException(
        status_code=501,
        detail=f"{feature}未实现（原以 {previousLie} 形态谎报成功）",
    )


def _ambiguityDetail(*, word: str, target: str, candidates, refTool: str, plainTool: str) -> str:
    """歧义文案的单源装配：候选带编号时给出可用的出路，没编号时不许空头承诺。

    D-6 第一片只回 `role「name」`——同名同 role 的两个候选照这份清单再发一次
    `target`，得到的还是同一个 409，等于"列得出、动不了"。T-08 之后候选带得上本次
    快照的 ref，歧义才真有出口：选一个把编号带回来。
    """
    listing = "、".join(
        f"{c.role}「{c.name}」" + (f"[{c.ref}]" if getattr(c, "ref", None) else "")
        for c in candidates[:8]
    )
    head = (
        f"目标「{target}」在当前快照里命中 {len(candidates)} 个{word}元素"
        f"（{listing}），不代为挑选——"
    )
    if candidates and all(getattr(c, "ref", None) for c in candidates):
        return head + (
            f'选一个把它的编号放进 ref 字段重发本端点（例如 ref="{candidates[-1].ref}"，'
            f"示例刻意取末位候选，免得读数偏向第一个）；模型侧改用 {refTool} 传同一个编号"
        )
    return head + (
        "请给更具体的目标（带角色说法或唯一名称），"
        f"或改用 browser_dom_snapshot + {plainTool} 按事实定位"
    )


def _refActionResult(result, *, verb: str, ref: str) -> dict:
    """按编号动作的响应装配：失败必须原样带出产出侧的具名原因，不许改写成一坨。"""
    if not getattr(result, "success", False):
        raise HTTPException(
            status_code=502,
            detail=f"按编号 ref={ref} {verb}未执行：{getattr(result, 'error', '未知原因')}",
        )
    data = getattr(result, "data", None)
    matched = {"ref": ref}
    if isinstance(data, dict):
        for key in ("role", "name"):
            if data.get(key) is not None:
                matched[key] = data[key]
    return {
        "success": True,
        "matched": matched,
        "matchedBy": "ref",
        "generation": getattr(result, "generation", None),
    }


@router.post("/smart-click")
async def smart_click(body: SmartClickRequest):
    """智能点击：把语义目标解析到**当前快照事实**，唯一命中才动作。

    两条寻址入口：`target` 走语义解析（唯一命中才动），`ref` 走 T-08 的编号
    （歧义后照 409 给出的编号重发）。编号不配一次快照——`generation=None`，
    页面若已变，编号表随之作废，由产出侧回 `ref-not-found`/代次过期。
    """
    _log_action("smart_click", {"target": body.target, "ref": body.ref})
    from neurova.computer_use import get_computer_use_manager
    from neurova.computer_use.browser_manager import snapshotActionableCandidates
    from neurova.computer_use.target_resolver import resolveTarget

    manager = get_computer_use_manager()
    ref = (body.ref or "").strip()
    if ref:
        return _refActionResult(
            await manager.browser_click_ref(ref), verb="点击", ref=ref)
    snap = await manager.browser_dom_snapshot()
    if not getattr(snap, "success", False):
        raise HTTPException(
            status_code=502,
            detail=f"无法取得页面快照事实，语义点击未执行：{getattr(snap, 'error', '未知原因')}",
        )
    tree = snap.data if isinstance(snap.data, str) else (snap.data or {}).get("snapshot", "")
    resolution = resolveTarget(body.target, snapshotActionableCandidates(tree))
    if resolution.state == "ambiguous":
        raise HTTPException(
            status_code=409,
            detail=_ambiguityDetail(
                word="可交互", target=body.target, candidates=resolution.candidates,
                refTool="browser_click_ref", plainTool="browser_click_role"),
        )
    if resolution.state != "resolved":
        raise HTTPException(
            status_code=404,
            detail=f"目标「{body.target}」在当前快照事实里无可交互命中（先 browser_navigate 打开页面）",
        )
    hit = resolution.candidate
    result = await manager.browser_click_role(hit.role, hit.name, generation=snap.generation)
    if not getattr(result, "success", False):
        raise HTTPException(
            status_code=502,
            detail=f"已解析到 {hit.role}「{hit.name}」但点击失败：{getattr(result, 'error', '未知原因')}",
        )
    return {
        "success": True,
        "matched": {"role": hit.role, "name": hit.name},
        "matchedBy": resolution.matchedBy,
        "generation": snap.generation,
    }


@router.post("/smart-type")
async def smart_type(body: SmartTypeRequest):
    """智能输入：把语义目标解析到**当前快照事实里的可输入元素**，唯一命中才写入。

    与 `smart-click` 同一套码位、同一份事实来源、同一条 ref 出路（§19 附带项 + §20）。
    候选面收窄到可输入 role，是为了让"选错了工具"如实表现为
    404（这个页面上没有可输入的目标），而不是 fill 抛错后的 502。
    """
    _log_action("smart_type", {"target": body.target, "text_len": len(body.text), "ref": body.ref})
    from neurova.computer_use import get_computer_use_manager
    from neurova.computer_use.browser_manager import snapshotFillableCandidates
    from neurova.computer_use.target_resolver import resolveTarget

    manager = get_computer_use_manager()
    ref = (body.ref or "").strip()
    if ref:
        return _refActionResult(
            await manager.browser_fill_ref(ref, body.text), verb="输入", ref=ref)
    snap = await manager.browser_dom_snapshot()
    if not getattr(snap, "success", False):
        raise HTTPException(
            status_code=502,
            detail=f"无法取得页面快照事实，语义输入未执行：{getattr(snap, 'error', '未知原因')}",
        )
    tree = snap.data if isinstance(snap.data, str) else (snap.data or {}).get("snapshot", "")
    resolution = resolveTarget(body.target, snapshotFillableCandidates(tree))
    if resolution.state == "ambiguous":
        raise HTTPException(
            status_code=409,
            detail=_ambiguityDetail(
                word="可输入", target=body.target, candidates=resolution.candidates,
                refTool="browser_fill_ref", plainTool="browser_fill_role"),
        )
    if resolution.state != "resolved":
        raise HTTPException(
            status_code=404,
            detail=(
                f"目标「{body.target}」在当前快照事实里无可输入命中"
                "（先 browser_navigate 打开页面；若目标是按钮/链接，请改用 smart-click）"
            ),
        )
    hit = resolution.candidate
    result = await manager.browser_fill_role(hit.role, name=hit.name, text=body.text,
                                             generation=snap.generation)
    if not getattr(result, "success", False):
        raise HTTPException(
            status_code=502,
            detail=f"已解析到 {hit.role}「{hit.name}」但输入失败：{getattr(result, 'error', '未知原因')}",
        )
    return {
        "success": True,
        "matched": {"role": hit.role, "name": hit.name},
        "matchedBy": resolution.matchedBy,
        "generation": getattr(result, "generation", None) or snap.generation,
    }


@router.get("/status")
async def get_status(refresh: bool = False, current_user: Dict[str, Any] = Depends(get_current_user)):
    """查询 Computer Use 服务状态（T-07：能力面升成三态读数，旧布尔改为派生值）。

    旧形态的病：`vision_available` 是常量 `False`（全仓无消费方，纯谎报），
    而 camofox 那一类只看环境变量——配置指向的服务连不上也报"已启用"。
    现在六条轴（截图/输入/UIA/aria/camofox/视觉）各给 `state`+`owner`+`reason`，
    旧键仍在，但由同一份读数派生，不再各自探一遍。
    `refresh=true` 绕过 TTL 强探；默认读缓存，免得前端轮询反复付网络与系统调用的钱。
    A1：附只读 `computer_use_mode` 块（与工具执行同一 `mode_resolver` 单源，不发起动作）。
    """
    from neurova.computer_use import capability_state, mode_resolver

    # 桌面三轴走本端点自己的装配点：判据替身"外部世界"，不绕过装配点
    try:
        desktopManager = _get_manager()
    except Exception as e:  # noqa: BLE001 - 管理器起不来也是一种能力读数，交给探测层报
        logger.warning("取桌面管理器失败: %s", e)
        desktopManager = None
    capabilities = capability_state.probeAll(refresh=refresh, manager=desktopManager)

    def usable(axis: str) -> bool:
        return capabilities[axis]["state"] == capability_state.CAP_AVAILABLE

    browser_backends: typing.List[str] = []
    try:
        from neurova.computer_use.browser_manager import get_browser_manager

        browser_backends = list(get_browser_manager().get_status().get("available_backends", []))
    except Exception as e:
        logger.warning("探测浏览器后端失败: %s", e)
    try:
        tenantId = str((current_user or {}).get("tenant_id") or "default")
        computer_use_mode = mode_resolver.statusBlock(tenantId=tenantId)
    except Exception as e:  # noqa: BLE001 - 模式读数失败不拖垮状态面，如实点名
        logger.warning("快慢模式读数失败（%s）", type(e).__name__)
        computer_use_mode = {
            "mode": "unknown",
            "reason": "mode_resolver_error",
            "error_type": type(e).__name__,
        }
    try:
        from neurova.computer_use.input_defaults import inputSpeedSnapshot

        input_speed = inputSpeedSnapshot()
    except Exception as e:  # noqa: BLE001 - 速度档读数失败如实点名
        input_speed = {"speed": "unknown", "error": type(e).__name__}
    try:
        from neurova.computer_use.native_hud import nativeHudSummary

        native_hud = nativeHudSummary()
    except Exception as e:  # noqa: BLE001 - 原生 HUD 读数失败如实点名
        native_hud = {"enabled": False, "running": False, "error": type(e).__name__}
    try:
        from neurova.computer_use.realtime_providers import networkPolicySnapshot

        realtime_network = networkPolicySnapshot()
    except Exception as e:  # noqa: BLE001 - 实时网络策略读数失败如实点名
        realtime_network = {"local_only": False, "source": "error", "error": type(e).__name__}

    return {
        "code": 0,
        "message": "success",
        "data": {
            # desktop_available 语义收紧：截图+输入都可用才算（旧键保留向后兼容）
            "desktop_available": usable("screenshot") and usable("input"),
            "screenshot_available": usable("screenshot"),
            "input_available": usable("input"),
            "uia_available": usable("uia"),
            "browser_available": bool(browser_backends),
            "browser_backends": browser_backends,
            "vision_available": usable("vision"),
            "capabilities": capabilities,
            "actions_logged": len(_action_log),
            "computer_use_mode": computer_use_mode,
            "input_speed": input_speed,
            "native_hud": native_hud,
            "realtime_network": realtime_network,
            # browser_url 不再回全局值：状态面无用户上下文，回任何一个用户的
            # 当前 URL 都是跨用户串读（审计 §3.1-16）；前端 URL 展示吃的是
            # 动作流 payload.url，不依赖该字段。
        },
    }


@router.get("/doctor")
async def doctor():
    """桌面能力自检：逐项真实探测，绝不报假可用"""
    try:
        report = _get_manager().doctor_report()
    except Exception as e:
        logger.warning("doctor 自检失败: %s", e)
        report = {
            "pillow": False,
            "pyautogui_input": False,
            "uia": False,
            "dpi_aware": False,
            "screen_metadata": None,
        }
    return {"code": 0, "message": "success", "data": report}


# ── Browser endpoints ──────────────────────────────────


def _with_browser_identity(current_user: typing.Dict[str, typing.Any]) -> str:
    """三层隔离:从 Depends(get_current_user) 取 userId,推送到 ContextVar + supervisor。
    让 BrowserManager 单例能按 user 池化 camofox 后端。
    """
    user_id = (current_user or {}).get("user_id") or "default"
    try:
        from neurova.core.identity_context import set_request_user_id

        set_request_user_id(user_id)
    except ImportError:
        pass
    try:
        from neurova.computer_use.camofox_supervisor import get_camofox_supervisor

        get_camofox_supervisor().track_user_id(user_id)
    except Exception:
        pass
    return user_id


@router.post("/browser/navigate")
async def browser_navigate(
    body: BrowserNavigateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """浏览器导航（真实实现：BrowserManager 多后端）"""
    user_id = _with_browser_identity(current_user)
    result = await _get_manager().browser_navigate(body.url)
    normalized = _normalize_browser_result(result)
    if not normalized.get("success"):
        return _browserFailureEnvelope(normalized, "导航失败：无可用浏览器后端")
    _recordBrowserNavigate(user_id, body.url)
    _log_action("browser_navigate", {"url": body.url})
    return {"code": 0, "message": f"Navigated to {body.url}", "data": normalized}


@router.post("/browser/screenshot")
async def browser_screenshot(
    body: BrowserScreenshotRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """浏览器截图（真实实现）"""
    user_id = _with_browser_identity(current_user)
    _log_action("browser_screenshot", {"full_page": body.full_page})
    raw = await _get_manager().browser_screenshot()
    shot = getattr(raw, "screenshot", None)  # BrowserResult 携带 base64
    if not shot:
        raise HTTPException(status_code=503, detail="截图失败：无可用浏览器后端")
    return {
        "code": 0,
        "message": "Browser screenshot captured",
        "data": {
            "base64": shot,
            "url": getattr(raw, "url", None) or _browserStateFor(user_id).get("url"),
        },
    }


@router.post("/browser/click")
async def browser_click(
    body: BrowserClickRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """浏览器点击（selector 或可见文本）"""
    _with_browser_identity(current_user)
    target = body.selector or (f"text={body.text}" if body.text else "")
    if not target:
        raise HTTPException(status_code=422, detail="缺少 selector 或 text 参数")
    raw = await _get_manager().browser_click(target)
    normalized = _normalize_browser_result(raw)
    _log_action("browser_click", {"target": target, "success": normalized.get("success")})
    return {"code": 0, "message": "Browser click executed", "data": normalized}


@router.post("/browser/type")
async def browser_type(
    body: BrowserTypeRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """浏览器输入（真实实现）"""
    _with_browser_identity(current_user)
    raw = await _get_manager().browser_type(body.selector, body.text)
    normalized = _normalize_browser_result(raw)
    _log_action("browser_type", {"selector": body.selector})
    return {"code": 0, "message": "Typed into element", "data": normalized}


@router.post("/browser/extract-text")
async def browser_extract_text(
    body: BrowserExtractTextRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """浏览器提取文本（真实实现）"""
    _with_browser_identity(current_user)
    raw = await _get_manager().browser_extract_text()
    normalized = _normalize_browser_result(raw)
    data = normalized.get("data")
    if isinstance(data, str) and len(data) > 20000:
        normalized["data"] = data[:20000] + "…[已截断]"
        normalized["truncated"] = True
    _log_action("browser_extract_text", {"selector": body.selector, "size": len(str(data or ""))})
    return {"code": 0, "message": "Text extracted", "data": {"text": normalized.get("data", ""), "url": normalized.get("url")}}


@router.post("/browser/extract")
async def browser_extract_alias(
    body: BrowserExtractTextRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """浏览器提取内容（/browser/extract-text 的别名，兼容前端 extractPage 调用）"""
    _with_browser_identity(current_user)
    return await browser_extract_text(body, current_user)


@router.post("/browser/extract-links")
async def browser_extract_links(
    body: BrowserExtractLinksRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """浏览器提取链接"""
    _with_browser_identity(current_user)
    _log_action("browser_extract_links", {"selector": body.selector})
    _refuseUnimplemented("浏览器链接提取", "code 0 + links 恒空")


@router.post("/browser/execute-js")
async def browser_execute_js(
    body: BrowserExecuteJsRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """浏览器执行 JavaScript"""
    _with_browser_identity(current_user)
    _log_action("browser_execute_js", {"script_len": len(body.script)})
    _refuseUnimplemented("浏览器 JS 执行", 'code 0 + 谎报 "JS executed"')


@router.post("/browser/snapshot")
async def browser_snapshot(
    body: BrowserSnapshotRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """浏览器获取 aria 可访问性树快照（真实实现：PlaywrightBackend.aria_snapshot）"""
    _with_browser_identity(current_user)
    _log_action("browser_snapshot", {})
    result = _normalize_browser_result(await _get_manager().browser_dom_snapshot())
    if not result.get("success"):
        return _browserFailureEnvelope(result, "快照失败：无可用浏览器后端")
    return {
        "code": 0,
        "message": "Snapshot captured",
        "data": {"tree": result.get("data", ""), "url": result.get("url"), "title": result.get("title")},
    }


@router.post("/browser/click-role")
async def browser_click_role(
    body: BrowserClickRoleRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """按 ARIA role + accessible name 定位点击（快照事实驱动，严格 schema）"""
    _with_browser_identity(current_user)
    _log_action("browser_click_role", {"role": body.role, "name": body.name})
    result = _normalize_browser_result(await _get_manager().browser_click_role(body.role, body.name))
    if not result.get("success"):
        return _browserFailureEnvelope(result, "role 点击失败")
    return {"code": 0, "message": f"Clicked {body.role}「{body.name or ''}」", "data": result}


@router.post("/browser/fill-role")
async def browser_fill_role(
    body: BrowserFillRoleRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """按 ARIA role + accessible name 定位输入（text 空串=清空）"""
    _with_browser_identity(current_user)
    _log_action("browser_fill_role", {"role": body.role, "name": body.name})
    result = _normalize_browser_result(await _get_manager().browser_fill_role(body.role, body.name, body.text))
    if not result.get("success"):
        return _browserFailureEnvelope(result, "role 输入失败")
    return {"code": 0, "message": f"Filled {body.role}「{body.name or ''}」", "data": result}


@router.post("/browser/capabilities")
async def browser_capabilities(
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """查询当前浏览器后端能力清单（aria 快照 / role 定位 / 像素截图）"""
    _with_browser_identity(current_user)
    result = await _get_manager().browser_capabilities()
    if isinstance(result, dict) and result.get("error"):
        raise HTTPException(status_code=503, detail=result["error"])
    return {"code": 0, "message": "Capabilities", "data": result}


@router.post("/browser/execute")
async def browser_execute_route(
    cmd: BrowserCommand,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """浏览器命令总线：POST /browser/execute 唯一入口（R1-4 单源化）。

    严格 schema 在解析层生效——未知命令无法构成判别联合、多余字段被
    extra_forbidden 拒绝；命令映射单点走 _dispatch_browser_command，
    失败返回 502 携带后端错误说明。
    """
    _with_browser_identity(current_user)
    _log_action("browser_execute", {"command": getattr(cmd, "command", "?")})
    try:
        result = await _dispatch_browser_command(cmd)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 - 上游异常统一 502，不裸穿
        raise HTTPException(status_code=502, detail=f"浏览器命令执行失败: {e}")
    normalized = _normalize_browser_result(result)
    if isinstance(cmd, ScreenshotCmd):
        normalized.pop("has_screenshot", None)
    if not normalized.get("success"):
        return _browserFailureEnvelope(normalized, "浏览器命令执行失败")
    return {"code": 0, "message": f"Command {cmd.command} executed", "data": normalized}


@router.post("/browser/scrape")
async def browser_scrape(
    body: BrowserScrapeRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """浏览器抓取（支持自适应解析）"""
    _with_browser_identity(current_user)
    _log_action("browser_scrape", {"url": body.url})
    _refuseUnimplemented("网页自适应抓取", 'code 0 + 谎报 "Scrape complete"')
