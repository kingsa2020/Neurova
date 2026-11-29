# -*- coding: utf-8 -*-
"""浏览器公共契约、身份属主口径与默认配置。"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

def _currentTurnSessionId() -> str:
    """当前轮次会话键（turn_context 既有通道；不可用时空串）。"""
    try:
        from neurova.core.turn_context import get_turn_session_id

        return str(get_turn_session_id() or "")
    except Exception:  # noqa: BLE001 - 会话上下文不可用按空处置，不阻断
        return ""


def _currentRequestUserId() -> Optional[str]:
    """当前请求用户的**原始 id**（JWT sub；无用户上下文返回 None）。

    产物账本属主列必须与 serve 端（``generation.py`` /files）比对的
    ``current_user["user_id"]`` 同一命名空间——存池化键（``user:alice``）会让
    属主本人都被 403。池化键（``resolveBrowserOwnerKey``）只用于键控/文件名段。
    """
    try:
        from neurova.core.identity_context import get_request_user_id

        return get_request_user_id()
    except Exception:  # noqa: BLE001 - 身份上下文不可用按无用户处置
        return None


def resolveBrowserOwnerKey() -> str:
    """浏览器会话属主键——context 池化、车道键、产物 stem 共用的**这一份**口径。

    身份单通道纪律（AGENTS.md §3）：说话的人只读 ``neurova_request_user_id``；
    无用户上下文（agent 自主任务）退到轮次会话键（turn_context 既有通道，与
    tool_executor 的 ``_somSessionKey`` 同源）——不新造 agent_id 通道。两者皆缺
    落 ``default`` 共享池（与 camofox 池化先例同款兜底）。
    """
    user = _currentRequestUserId()
    if user:
        return f"user:{user}"
    session = _currentTurnSessionId()
    if session:
        return f"agent:{session}"
    return "default"


@dataclass
class BrowserResult:
    """浏览器操作结果"""

    success: bool
    data: Optional[Any] = None
    error: Optional[str] = None
    screenshot: Optional[str] = None  # base64
    url: Optional[str] = None
    title: Optional[str] = None
    duration_ms: float = 0.0
    generation: Optional[int] = None  # 操作时活动 tab 的代数（agent 回传用于新鲜度校验）
    # R1-2 ActionResult：后端自报投递路径（知识在后端）——action/result.py 据此推导契约
    route: Optional[str] = None
    # 观察预算（max_nodes/max_depth）裁剪的如实上报：只回布尔不够，要回数量
    # ——判据与字符预算折叠同源（见 foldSnapshotTree）
    truncated: bool = False
    hiddenNodes: int = 0
    hiddenActionable: int = 0

    def to_dict(self) -> Dict[str, Any]:
        d = {
            "success": self.success,
            "data": self.data,
            "error": self.error,
            "has_screenshot": self.screenshot is not None,
            "url": self.url,
            "title": self.title,
            "duration_ms": self.duration_ms,
        }
        if self.generation is not None:
            d["generation"] = self.generation
        if self.route is not None:
            d["route"] = self.route
        # 未裁剪时不留字段：每次快照都挂三个零值字段是噪声不是信息
        if self.truncated:
            d["truncated"] = True
            d["hiddenNodes"] = self.hiddenNodes
            d["hiddenActionable"] = self.hiddenActionable
        return d


class BrowserBackend(ABC):
    """浏览器后端基类"""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self._config = config or {}
        self._initialized = False

    @abstractmethod
    async def initialize(self) -> bool:
        pass

    @abstractmethod
    async def navigate(self, url: str) -> BrowserResult:
        pass

    @abstractmethod
    async def screenshot(self) -> BrowserResult:
        pass

    @abstractmethod
    async def click(self, selector: str) -> BrowserResult:
        pass

    @abstractmethod
    async def type_text(self, selector: str, text: str) -> BrowserResult:
        pass

    @abstractmethod
    async def extract_text(self) -> BrowserResult:
        pass

    @abstractmethod
    async def extract_links(self) -> BrowserResult:
        pass

    @abstractmethod
    async def execute_js(self, script: str) -> BrowserResult:
        pass

    @abstractmethod
    async def snapshot(self) -> BrowserResult:
        pass

    @abstractmethod
    async def close(self) -> None:
        pass

    # ── 可访问性快照 + role 定位（能力裁剪模式）──
    # 基类默认"不支持"降级：不支持的后端无需改动即自动降级为
    # 错误结果而非抛异常；能力清单供调用方按后端选路
    @property
    def capabilities(self) -> Dict[str, bool]:
        """后端能力清单，子类按实际支持覆盖"""
        return {"aria_snapshot": False, "role_locator": False, "pixel_screenshot": False}

    async def dom_snapshot(self, generation: Optional[int] = None, max_nodes: Optional[int] = None, max_depth: Optional[int] = None) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support aria snapshot")

    async def click_role(self, role: str, name: Optional[str] = None) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support role-based click")

    async def fill_role(self, role: str, name: Optional[str] = None, text: str = "") -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support role-based fill")

    # ref 寻址（T-08）：同样按"能力裁剪"降级——不支持的后端自动得到诚实的失败结果。
    # 两后端都实现了它（Playwright 自编号、camofox 用服务端算好的 [eN]），故这里只剩
    # 第三方/未来后端的兜底位；措辞点名"该后端"而不是含糊的"不支持"。
    async def click_ref(self, ref: str, generation: Optional[int] = None) -> BrowserResult:
        return BrowserResult(
            success=False,
            error=f"ref-not-supported: {type(self).__name__} 不产出 ref 编号，请用 browser_click_role 按 role+name 定位",
        )

    async def fill_ref(self, ref: str, text: str = "", generation: Optional[int] = None) -> BrowserResult:
        return BrowserResult(
            success=False,
            error=f"ref-not-supported: {type(self).__name__} 不产出 ref 编号，请用 browser_fill_role 按 role+name 定位",
        )

    # ── 页面级动作（导航补全/等待/滚动/按键）：同能力裁剪模式，不支持的后端诚实降级 ──
    async def go_back(self, generation: Optional[int] = None) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support go_back")

    async def go_forward(self, generation: Optional[int] = None) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support go_forward")

    async def reload_page(self, generation: Optional[int] = None) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support reload")

    async def wait_for(
        self,
        ms: Optional[int] = None,
        selector: Optional[str] = None,
        state: Optional[str] = None,
        generation: Optional[int] = None,
    ) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support wait_for")

    async def scroll_by(self, scroll_x: int = 0, scroll_y: int = 0, generation: Optional[int] = None) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support scroll")

    async def press_key(self, key: str, delay: Optional[int] = None, generation: Optional[int] = None) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support keyboard press")

    async def hover_role(self, role: str, name: Optional[str] = None, generation: Optional[int] = None) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support hover")

    async def select_role(
        self, role: str, values: Optional[List[str]] = None, name: Optional[str] = None, generation: Optional[int] = None
    ) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support select")

    async def check_role(
        self, role: str, checked: bool = True, name: Optional[str] = None, generation: Optional[int] = None
    ) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support check")

    async def cookies(
        self,
        action: str = "get",
        name: Optional[str] = None,
        value: Optional[str] = None,
        url: Optional[str] = None,
        domain: Optional[str] = None,
        path: Optional[str] = None,
        generation: Optional[int] = None,
    ) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support cookies")

    async def storage(
        self,
        kind: str = "local",
        action: str = "get",
        key: Optional[str] = None,
        value: Optional[str] = None,
        generation: Optional[int] = None,
    ) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support web storage")

    async def console_messages(self, limit: int = 50) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support console capture")

    async def print_pdf(self, generation: Optional[int] = None) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support pdf printing")

    async def download_file(self, url: str, filename: Optional[str] = None, generation: Optional[int] = None) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support file download")

    async def drag_role(
        self,
        source_role: str,
        target_role: str,
        source_name: Optional[str] = None,
        target_name: Optional[str] = None,
        generation: Optional[int] = None,
    ) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support drag")

    async def upload_files(
        self, role: str, paths: Optional[List[str]] = None, name: Optional[str] = None, generation: Optional[int] = None
    ) -> BrowserResult:
        return BrowserResult(success=False, error=f"{type(self).__name__} does not support file upload")


DEFAULT_BROWSER_CONFIG: Dict[str, Any] = {
    "backends": {
        "playwright": {"type": "local", "headless": True},
        "scrapling": {"type": "local"},
    },
    # playwright BrowserContext 按属主池化的容量上限（U20 会话隔离）：
    # 超上限按 LRU 关最久未用属主的 context（连同其 tab/console 状态）。
    "max_user_contexts": 4,
}


# 空快照的可分诊标记：消费方按它判断"未取得任何页面事实"，而不是去匹配中文措辞。
# 为什么要在产出侧失败：调用方各补一次 `if not data` 就是把症状挪到下游，新消费点必漏；
# 且必须与"页面确实没有可交互元素"分开——后者是成功的观察，判成故障就是过度捕获。
EMPTY_SNAPSHOT_MARKER = "snapshot-empty"


EMPTY_SNAPSHOT_ERROR = (
    f"{EMPTY_SNAPSHOT_MARKER}: aria 快照为空，未取得任何页面事实"
    "（无活动 tab、页面未加载或渲染未完成）——请先 browser_navigate"
)


# "取不到事实"的两个不同状态，各一个带 marker 的单源文案（两后端共用）。
# 拆成两个而不是一个，是因为模型的下一步动作不同：没 tab 该去开页面，
# 后端没起来则重试动作也不成立——合成一句就是把两种病写成同一种。
# 此前这里散落 14 处措辞（Playwright 11 处 `RuntimeError("Not initialized")`、
# open_target 与 Scrapling 各 1 处同款、generation 校验 1 处只说"无活动浏览器 tab"），
# camofox 另有 4 处（含 `"CamofoxServerBackend not initialized"` 把类名吐给模型）。
# 一路经 502 detail 直接到达模型（活体取证见工单集 §13.3）。
NO_ACTIVE_TAB_MARKER = "no-active-tab"


BROWSER_NOT_STARTED_MARKER = "browser-not-started"


NO_ACTIVE_TAB_ERROR = (
    f"{NO_ACTIVE_TAB_MARKER}: 无活动浏览器 tab，未取得页面事实"
    "——请先 browser_navigate 打开页面（或 browser_open_target 新开 tab）"
)


BROWSER_NOT_STARTED_ERROR = (
    f"{BROWSER_NOT_STARTED_MARKER}: 浏览器后端尚未初始化或已关闭"
    "——首次 browser_navigate 会触发初始化；仍为此形态说明该后端当前不可用，"
    "请改用其他工具或按能力不可用上报，勿重复同一动作"
)
