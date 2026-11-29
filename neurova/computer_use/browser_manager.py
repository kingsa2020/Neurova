# -*- coding: utf-8 -*-
"""
Browser Manager - 浏览器自动化管理器

- 多后端支持
- 混合路由（自动选择云端/本地）
- CDP WebSocket 监控
- 反检测浏览（camofox-browser 后端）
- 对话框自动处理
- 快照压缩
"""

import asyncio
import json
import os
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from neurova.core.logger import get_logger
from neurova.computer_use import guardrail as guardrailSeam
from neurova.computer_use import lane_mutex as laneSeam
from neurova.computer_use.capability_state import diagnoseKernelFailure
from neurova.computer_use.browser_contract import (
    _currentTurnSessionId,
    _currentRequestUserId,
    resolveBrowserOwnerKey,
    BrowserResult,
    BrowserBackend,
    DEFAULT_BROWSER_CONFIG,
    EMPTY_SNAPSHOT_MARKER,
    EMPTY_SNAPSHOT_ERROR,
    NO_ACTIVE_TAB_MARKER,
    BROWSER_NOT_STARTED_MARKER,
    NO_ACTIVE_TAB_ERROR,
    BROWSER_NOT_STARTED_ERROR,
)
from neurova.computer_use.browser_snapshot import (
    RefTarget,
    parseRefLine,
    refFromLine,
    annotateSnapshotRefs,
    _bumpOccurrence,
    _trim_snapshot_tree,
    SnapshotBudget,
    applySnapshotBudget,
    SNAPSHOT_CONTEXT_BUDGET,
    SnapshotFold,
    _FOLD_K_CEILING,
    _FOLD_ANCESTRY_DEPTH,
    _FOLD_MARKER_ROLE,
    _ariaRoleToken,
    _snapshotActionableRoles,
    _foldLine,
    _countActionableLines,
    _accessibleName,
    snapshotActionableCandidates,
    _snapshotFillableRoles,
    snapshotFillableCandidates,
    foldSnapshotTree,
)
from neurova.computer_use.playwright_actions import PlaywrightActionsMixin
from neurova.computer_use.playwright_observation import PlaywrightObservationMixin
from neurova.computer_use.playwright_session import PlaywrightSessionMixin

logger = get_logger(__name__)

# 可选依赖
def _playwrightAvailable() -> bool:
    """真探测运行时面是否齐：`import playwright` 在 Linux/Windows 上对**任一**发行版都成立
    （上游同一个分发名），故"能 import"只说明名字被占，不说明 `async_api` 在。

    判据是那两件**本文件真要调**的东西：`PlaywrightBackend` 用 `async_playwright()` 起浏览器，
    `DialogHandler` 读 `Dialog.type/.message`、调 `.accept()/.dismiss()`。名字被别的包占着、
    或装了个缺 `async_api` 的残体时，`HAS_PLAYWRIGHT` 必须是 False——否则 `_load_config` 会
    造出一个一调就炸的后端，把"没装"伪造成"装了但坏了"。
    """
    try:
        import playwright  # noqa: F401 - 仅探测可用性
        from playwright.async_api import Dialog, async_playwright  # noqa: F401
    except Exception:  # noqa: BLE001 - 名字被占/残体装法都按"没装"处置
        return False
    return True


HAS_PLAYWRIGHT = _playwrightAvailable()

try:
    import scrapling.fetchers

    HAS_SCRAPLING = True
except ImportError:
    HAS_SCRAPLING = False

try:
    import websockets

    HAS_WEBSOCKETS = True
except ImportError:
    HAS_WEBSOCKETS = False

try:
    import httpx  # noqa: F401 - 仅探测可用性

    HAS_HTTPX = True
except ImportError:
    HAS_HTTPX = False


class DialogHandler:
    """对话框处理器"""

    def __init__(self, auto_accept: bool = True):
        self._auto_accept = auto_accept
        self._dialogs: List[Dict[str, Any]] = []

    async def handle_dialog(self, dialog: Any) -> None:
        """处理对话框"""
        dialog_info = {
            "type": getattr(dialog, "type", "unknown"),
            "message": getattr(dialog, "message", ""),
            "accepted": self._auto_accept,
            "timestamp": time.time(),
        }
        self._dialogs.append(dialog_info)

        if self._auto_accept:
            await dialog.accept()
        else:
            await dialog.dismiss()

    def get_dialogs(self) -> List[Dict[str, Any]]:
        return self._dialogs.copy()

    def clear_dialogs(self) -> None:
        self._dialogs.clear()


class BrowserSupervisor:
    """浏览器监控器（CDP WebSocket）"""

    def __init__(self, ws_url: str):
        self._ws_url = ws_url
        self._ws = None
        self._running = False
        self._next_msg_id = 0
        self._pending_responses: Dict[int, asyncio.Future] = {}

    async def connect(self) -> bool:
        if not HAS_WEBSOCKETS:
            logger.warning("websockets not available")
            return False

        try:
            self._ws = await websockets.connect(self._ws_url)
            self._running = True
            asyncio.create_task(self._event_loop())
            logger.info("Connected to CDP WebSocket: %s", self._ws_url)
            return True
        except Exception as e:
            logger.error("Failed to connect to CDP: %s", str(e))
            return False

    async def send(self, method: str, params: Optional[Dict[str, Any]] = None) -> Any:
        if not self._ws:
            raise RuntimeError("Not connected")

        msg_id = self._next_id()
        message = {"id": msg_id, "method": method, "params": params or {}}

        future = asyncio.get_event_loop().create_future()
        self._pending_responses[msg_id] = future

        await self._ws.send(json.dumps(message))

        try:
            return await asyncio.wait_for(future, timeout=30.0)
        except asyncio.TimeoutError:
            del self._pending_responses[msg_id]
            raise TimeoutError(f"CDP command timed out: {method}")

    async def _event_loop(self) -> None:
        try:
            async for message in self._ws:
                data = json.loads(message)
                if "id" in data:
                    msg_id = data["id"]
                    if msg_id in self._pending_responses:
                        future = self._pending_responses.pop(msg_id)
                        if not future.done():
                            if "error" in data:
                                future.set_exception(RuntimeError(data["error"].get("message", "Unknown")))
                            else:
                                future.set_result(data.get("result"))
        except Exception as e:
            logger.error("CDP event loop error: %s", str(e))
        finally:
            self._running = False

    def _next_id(self) -> int:
        self._next_msg_id += 1
        return self._next_msg_id

    def _compress_snapshot(self, snapshot: str, max_length: int = 10000) -> str:
        if len(snapshot) <= max_length:
            return snapshot
        return snapshot[:max_length] + "... [truncated]"

    async def disconnect(self) -> None:
        self._running = False
        if self._ws:
            await self._ws.close()
            self._ws = None


DEFAULT_SPIDER_CONFIG: Dict[str, Any] = {
    "default_concurrency": 5,
    "default_domain_delay": 1.0,
    "obey_robots": True,
}


class ScraplingSpiderTool:
    """Scrapling 爬虫编排：按域分组抓取，三个旋钮都真有读者。

    `create_spider` 收的 kwargs 曾被原样存进记录却无人读（只写不读的幻影旋钮），
    而 `obey_robots` 从未生效意味着默认口径下抓取不受 robots.txt 约束——那是合规
    缺陷不是测试缺陷。现在 `run_spider` 逐条读生效值：并发 = 跨域并行上限（Semaphore），
    域内一律串行以让 `domain_delay` 有意义（域内并行会让 delay 变成空话），
    `obey_robots` = 抓取前真取 robots.txt 并判定。
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self._config = config or {}
        self._spiders: Dict[str, Any] = {}
        spider = self._config.get("spider") or {}
        self.default_concurrency = int(
            spider.get("default_concurrency", DEFAULT_SPIDER_CONFIG["default_concurrency"]))
        self.default_domain_delay = float(
            spider.get("default_domain_delay", DEFAULT_SPIDER_CONFIG["default_domain_delay"]))
        self.obey_robots = bool(
            spider.get("obey_robots", DEFAULT_SPIDER_CONFIG["obey_robots"]))

    def create_spider(self, name: str, start_urls: List[str], **kwargs) -> str:
        """登记一次抓取任务，返回 spider_id（`run/stop/resume` 都按它寻址）。

        生效值在这里定稿：kwargs 缺项落工具默认，显式传入的非法值不静默改写类型，
        直接点名——把 `concurrency="abc"` 变成 5 会让调用方以为自己的设置生效了。
        """
        if not HAS_SCRAPLING:
            raise RuntimeError("Scrapling not available")
        if not start_urls:
            raise ValueError("start_urls 为空：没有目标的爬虫不该被登记")

        try:
            concurrency = int(kwargs.get("concurrency", self.default_concurrency))
            domain_delay = float(kwargs.get("domain_delay", self.default_domain_delay))
        except (TypeError, ValueError) as e:
            raise ValueError(f"爬虫旋钮取值非法: {e}") from e
        if concurrency < 1:
            raise ValueError(f"concurrency 至少为 1（得到 {concurrency}）")
        if domain_delay < 0:
            raise ValueError(f"domain_delay 不能为负（得到 {domain_delay}）")

        obey_robots = bool(kwargs.get("obey_robots", self.obey_robots))
        spider_id = f"spider_{name}_{int(time.time() * 1000)}_{len(self._spiders)}"
        self._spiders[spider_id] = {
            "spider_id": spider_id,
            "name": name,
            "start_urls": list(start_urls),
            "status": "created",
            "concurrency": concurrency,
            "domain_delay": domain_delay,
            "obey_robots": obey_robots,
        }
        return spider_id

    def spiderConfig(self, spider_id: str) -> Optional[Dict[str, Any]]:
        """已登记任务的**生效值**（读侧）：调用方据此确认自己的 kwargs 落到哪了。"""
        spider = self._spiders.get(spider_id)
        return dict(spider) if spider else None

    async def _fetchPage(self, url: str) -> str:
        """取一页正文。独立成方法是为了让判据能替身"外部世界"而不绕过编排逻辑。

        SSRF 闸豁免（fullrepo 审计 2026-11-18 D 组，2026-11-19 裁定）：本类是
        **浏览器自动化工具面**，职能就是访问用户指定的任意 URL（含本地/内网
        调试页），与 web_reach 那类**服务端取数面**不同——后者才要求
        validate_public_http_url。故此处不套 url_guard；滥用边界由工具调用层
        的权限与审计面承担。
        """
        page = await asyncio.to_thread(scrapling.fetchers.Fetcher().get, url)
        return (getattr(page, "text", None) or "")[:1000]

    async def _fetchRobots(self, origin: str) -> Tuple[Optional[str], str]:
        """取 `robots.txt` 文本，返回 `(文本, 具名状态)`。

        状态是判据不是风格：404（没有这个文件）与"取不到"在合规上是两件事——
        前者标准语义是"无限制"，后者必须 fail-closed（不知道限制就别抓）。
        """
        try:
            import httpx

            async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
                response = await client.get(f"{origin}/robots.txt")
            if response.status_code == 404:
                return None, "absent"
            if response.status_code >= 400:
                return None, f"http_{response.status_code}"
            return response.text, "ok"
        except Exception as e:  # noqa: BLE001 - 取不到即无法判定，交调用方 fail-closed
            return None, f"unreachable: {type(e).__name__}: {e}"

    async def _allowedByRobots(self, url: str, userAgent: str = "*") -> Tuple[bool, str]:
        """robots.txt 判定。返回 `(允许?, 依据)`。"""
        import urllib.parse as _up
        from urllib import robotparser

        parsed = _up.urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        text, state = await self._fetchRobots(origin)
        if state == "absent":
            return True, "robots.txt 不存在（无限制）"
        if text is None:
            return False, f"robots.txt 取不到（{state}），无法判定是否允许 → 拒绝抓取"
        parser = robotparser.RobotFileParser()
        try:
            parser.parse(text.splitlines())
        except Exception as e:  # noqa: BLE001 - 解析不了就不知道限制
            return False, f"robots.txt 解析失败: {type(e).__name__}: {e}"
        if parser.can_fetch(userAgent, url):
            return True, "robots.txt 允许"
        return False, "robots.txt 禁止该 URL"

    async def run_spider(self, spider_id: str) -> BrowserResult:
        start_time = time.time()
        if spider_id not in self._spiders:
            return BrowserResult(success=False, error=f"Spider not found: {spider_id}")

        spider = self._spiders[spider_id]
        spider["status"] = "running"

        # 按域分组：域内串行（domain_delay 才有意义），跨域并发（concurrency 是上限）
        from urllib.parse import urlparse as _urlparse

        groups: Dict[str, List[str]] = {}
        for url in spider["start_urls"]:
            origin = _urlparse(url).netloc or url
            groups.setdefault(origin, []).append(url)

        semaphore = asyncio.Semaphore(max(1, int(spider["concurrency"])))
        delay = float(spider["domain_delay"])
        obey = bool(spider["obey_robots"])

        async def runGroup(origin: str, urls: List[str]) -> List[Dict[str, Any]]:
            out: List[Dict[str, Any]] = []
            async with semaphore:
                for index, url in enumerate(urls):
                    if index and delay > 0:
                        await asyncio.sleep(delay)
                    if obey:
                        allowed, why = await self._allowedByRobots(url)
                        if not allowed:
                            out.append({"url": url, "skipped": True, "reason": f"obey_robots: {why}"})
                            continue
                    try:
                        text = await self._fetchPage(url)
                        out.append({"url": url, "text": text})
                    except Exception as e:  # noqa: BLE001 - 单 URL 失败不拖垮整轮
                        out.append({"url": url, "error": str(e)})
            return out

        try:
            chunks = await asyncio.gather(*(
                runGroup(origin, urls) for origin, urls in groups.items()))
            results = [item for chunk in chunks for item in chunk]
            spider["status"] = "completed"
            return BrowserResult(
                success=True, data=results, duration_ms=(time.time() - start_time) * 1000)
        except Exception as e:
            spider["status"] = "failed"
            return BrowserResult(
                success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    def stop_spider(self, spider_id: str) -> bool:
        if spider_id in self._spiders:
            self._spiders[spider_id]["status"] = "stopped"
            return True
        return False

    def resume_spider(self, spider_id: str) -> bool:
        if spider_id in self._spiders and self._spiders[spider_id]["status"] == "stopped":
            self._spiders[spider_id]["status"] = "running"
            return True
        return False


class PlaywrightBackend(PlaywrightSessionMixin, PlaywrightObservationMixin, PlaywrightActionsMixin, BrowserBackend):
    """Playwright 浏览器后端"""

    async def initialize(self) -> bool:
        self.initFailure = None
        if not HAS_PLAYWRIGHT:
            logger.warning("Playwright not available")
            self.initFailure = {
                "missing": "python-package",
                "remediation": "playwright Python 库未安装（requirements.txt 已登记）：pip install playwright",
            }
            return False
        try:
            from playwright.async_api import async_playwright

            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(headless=self._headless)
            # 首个 BrowserContext 归**当前属主**（U20 池化；其余属主经
            # ensureOwnerSession/_contextForOwner 懒建，各自独立不共享）。
            # 对话框/console 事件侧在 _contextForOwner 建 context 时注册。
            ctx = await self._contextForOwner()
            page = await ctx.new_page()
            self._register_tab(page)
            self._initialized = True
            return True
        except Exception as e:
            logger.error("Failed to initialize Playwright: %s", str(e))
            self.initFailure = diagnoseKernelFailure(str(e)) or {"missing": "startup", "remediation": str(e)}
            return False


class ScraplingBackend(BrowserBackend):
    """"""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(config)
        self._fetcher = None
        self._current_page = None

    async def initialize(self) -> bool:
        if not HAS_SCRAPLING:
            logger.warning("Scrapling not available")
            return False
        try:
            self._fetcher = scrapling.fetchers.Fetcher()
            self._initialized = True
            return True
        except Exception as e:
            logger.error("Failed to initialize Scrapling: %s", str(e))
            return False

    async def navigate(self, url: str) -> BrowserResult:
        start_time = time.time()
        try:
            if not self._fetcher:
                raise RuntimeError(BROWSER_NOT_STARTED_ERROR)
            # 审计 §3.5-4：Scrapling Fetcher.get 是同步 HTTP，最长可堵满超时——
            # 下沉线程执行，避免卡死整个事件循环。
            self._current_page = await asyncio.to_thread(self._fetcher.get, url)
            return BrowserResult(
                success=True,
                url=url,
                title=getattr(self._current_page, "title", ""),
                duration_ms=(time.time() - start_time) * 1000,
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def screenshot(self) -> BrowserResult:
        return BrowserResult(success=False, error="Scrapling does not support screenshots")

    async def click(self, selector: str) -> BrowserResult:
        return BrowserResult(success=False, error="Scrapling does not support click")

    async def type_text(self, selector: str, text: str) -> BrowserResult:
        return BrowserResult(success=False, error="Scrapling does not support type_text")

    async def extract_text(self) -> BrowserResult:
        start_time = time.time()
        try:
            if not self._current_page:
                raise RuntimeError("No page loaded")
            return BrowserResult(
                success=True,
                data=getattr(self._current_page, "text", ""),
                duration_ms=(time.time() - start_time) * 1000,
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def extract_links(self) -> BrowserResult:
        start_time = time.time()
        try:
            if not self._current_page:
                raise RuntimeError("No page loaded")
            links = [
                {"text": getattr(link, "text", ""), "href": getattr(link, "url", "")}
                for link in getattr(self._current_page, "links", [])
            ]
            return BrowserResult(success=True, data=links, duration_ms=(time.time() - start_time) * 1000)
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def execute_js(self, script: str) -> BrowserResult:
        return BrowserResult(success=False, error="Scrapling does not support JavaScript")

    async def snapshot(self) -> BrowserResult:
        return await self.extract_text()

    async def close(self) -> None:
        self._fetcher = None
        self._current_page = None


def loadBackendConfigFile(path: str) -> Tuple[Dict[str, Any], Optional[str]]:
    """读后端配置 YAML，返回 `(配置, 具名错误)`；出错时配置为 `{}`。

    失败必须叫得出名字（缺库 / 文件不存在 / 顶层不是 mapping / 语法错）：调用方要把它
    落成可分诊的状态读数，而不是"看起来悄悄用了默认配置"。空文件不算错误——它确实
    表示"没有覆盖项"。
    """
    try:
        import yaml
    except ImportError:
        return {}, "缺 PyYAML，config_path 无法解析"
    try:
        with open(path, "r", encoding="utf-8") as handle:
            loaded = yaml.safe_load(handle)
    except FileNotFoundError:
        return {}, f"配置文件不存在: {path}"
    except OSError as e:
        return {}, f"配置文件读取出错: {type(e).__name__}: {e}"
    except yaml.YAMLError as e:
        return {}, f"YAML 语法错误: {e}"
    if loaded is None:
        return {}, None
    if not isinstance(loaded, dict):
        return {}, f"配置顶层不是 mapping（得到 {type(loaded).__name__}）"
    return loaded, None


def _deepMerge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """mapping 递归合并、其它类型整体替换；不改传入对象（默认表是模块级共享的）。"""
    out = dict(base)
    for key, value in (override or {}).items():
        current = out.get(key)
        if isinstance(value, dict) and isinstance(current, dict):
            out[key] = _deepMerge(current, value)
        elif isinstance(value, dict):
            out[key] = dict(value)
        else:
            out[key] = value
    return out


class BrowserManager:
    """浏览器管理器

    配置面分两张表，合表就造出第二份事实源（教义第 6 条）：`_backend_configs` 是
    **配置文件声明**要提供哪些后端（`backends` 段），`_backends` 是**这台机器真能用**的
    （由 `HAS_*` 探测决定）。声明了却不可用不是配置错误，而是 T-07 三态里的
    `configured-unreachable`——所以两张表都留着、各答各的问题，可用性一律问
    `capability_state`，不在这里再造第三个布尔。
    """

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        config_path: Optional[str] = None,
    ):
        self._config_path = config_path
        self._config = self._mergedConfig(config, config_path)
        self._backend_configs: Dict[str, Any] = dict(self._config.get("backends") or {})
        self._backends: Dict[str, BrowserBackend] = {}
        self._user_camofox_backends: Dict[str, BrowserBackend] = {}  # 三层隔离:按 userId 池化
        self._camofox_enabled: bool = False  # 由 _load_config 设置
        self._active_backend: Optional[BrowserBackend] = None
        self._spider_tool = ScraplingSpiderTool(self._config)
        self._dialog_handler = DialogHandler()
        self._lock = threading.RLock()  # 池化场景下必须——保护 _user_camofox_backends
        self._load_config()
        logger.info("BrowserManager initialized")

    def _mergedConfig(
        self, config: Optional[Dict[str, Any]], config_path: Optional[str]
    ) -> Dict[str, Any]:
        """默认配置 ← YAML 文件 ← 显式 config，逐层覆盖；读不到文件留痕不静默。

        静默回落会把"配置文件写坏了"伪装成"没配过"——运维对这两件事的处置完全不同。
        这里保留默认配置继续跑（manager 是进程级单例，构造期抛错会把整个电脑操控面
        一起带走），但把原因记进 `_configLoadError`，由状态面读得到。
        """
        merged: Dict[str, Any] = {
            key: (dict(value) if isinstance(value, dict) else value)
            for key, value in DEFAULT_BROWSER_CONFIG.items()
        }
        self._configLoadError: Optional[str] = None
        if config_path:
            loaded, error = loadBackendConfigFile(config_path)
            if error:
                self._configLoadError = error
                logger.warning("浏览器后端配置未生效（%s）: %s", config_path, error)
            else:
                merged = _deepMerge(merged, loaded)
        if isinstance(config, dict):
            merged = _deepMerge(merged, config)
        return merged

    def configLoadError(self) -> Optional[str]:
        """配置文件读不通时的具名原因（正常加载则 None）。"""
        return getattr(self, "_configLoadError", None)

    def dialogLog(self) -> List[Dict[str, Any]]:
        """已应答过的 JS 对话框留档（快照，不是内部列表）。

        这一只是 `_dialog_handler` 的**读路**：改前它被实例化后全仓零读者（§6-404 档案 M1
        记的那条"只写不读"断点），事件侧也没人注册监听，于是"对话框自动应答"这项能力
        在实装里存在、在运行时从不发生。现在 `PlaywrightBackend` 在 `initialize()` 建
        context 时注册监听、`DialogHandler` 应答并留档、这里读回——写→读→反馈成环。
        调用方（工具面／UI）目前还没消费它：那是另一拍的产品决定，不在本批顺手加面。
        """
        return self._dialog_handler.get_dialogs()

    def availableBackendNames(self) -> List[str]:
        """这台机器真能用的浏览器后端名（含按需池化的 camofox）。

        与 `_backends`/`_backend_configs` 的关系：前者是运行时实装、后者是配置声明；
        本方法只报实装，供 system prompt 的能力描述按真后端渲染，不把配置声明
        当成可用能力。
        """
        names = sorted(self._backends.keys())
        if self._camofox_enabled:
            names.append("camofox")
        return names

    def _load_config(self) -> None:
        """加载配置"""
        # 要交下去的那一份 handler **先记下来**，再决定注册哪几路后端："交出去"这件事
        # 与"这台机器装没装 playwright"是两回事——受保护子集跑在薄依赖集上
        # （`requirements-ci.lock` 无 playwright），接线是否成立在那里也必须读得到。
        # 读者：`tests/unit/computer_use/test_dialogResponseIsWired.py` 的接线格（不留只写不读）。
        self._lastDialogHandler: Optional[DialogHandler] = self._dialog_handler
        # 自动检测可用后端
        if HAS_PLAYWRIGHT:
            # 事件源只有 playwright 一路（见 `PlaywrightBackend._attachDialogListener`），
            # 另两路拿不到 dialog 事件。
            self._backends["playwright"] = PlaywrightBackend(
                self._config, dialog_handler=self._lastDialogHandler
            )
        if HAS_SCRAPLING:
            self._backends["scrapling"] = ScraplingBackend(self._config)
        # camofox-browser 反检测后端:三层隔离——按 userId 池化,延迟到首次 get 时创建。
        # 不再直接注册到 _backends(否则所有 user 共享同一后端,_tabs 跨用户污染)。
        if HAS_HTTPX and (
            os.environ.get("NEUROVA_CAMOFOX_URL")
            or (self._config or {}).get("camofox", {}).get("enabled")
        ):
            self._camofox_enabled = True

    def _routeForUrl(self, url: str) -> Optional[str]:
        """按 `routing.rules` 给目标 URL 选后端；无命中返回 None（回落默认优先级链）。

        规则**有序**：第一条命中即生效——把特例写在前面是配置文件的常规写法。
        pattern 取 `re.search` 语义（`localhost|127\\.0\\.0\\.1` 这类写法）。
        坏正则跳过并 warning：一条笔误不该炸掉整条选路，也不该静默失效。
        """
        rules = ((self._config or {}).get("routing") or {}).get("rules") or []
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            pattern, backend = rule.get("pattern"), rule.get("backend")
            if not pattern or not backend:
                continue
            try:
                if re.search(str(pattern), url):
                    return str(backend)
            except re.error as e:
                logger.warning("routing.rules 的 pattern %r 不是合法正则，跳过该条: %s", pattern, e)
        return None

    def _resolve_backend(self, preferred: Optional[str] = None) -> str:
        """解析要使用的后端。

        `preferred` 有两类入参，这是事实不是风格：调用方既可能指名"用哪个后端"
        （`browser_*` 工具透传的 backend 名），也可能只给了**要去哪儿**（目标 URL）。
        含 `://` 即按 URL 处理——后端名里不可能出现它，所以判别不会两义。
        URL 未命中任何规则时回到默认优先级链而不是报错：路由表是可选增强，
        没写过规则的系统必须照旧工作。
        """
        if preferred and "://" in preferred:
            routed = self._routeForUrl(preferred)
            if routed:
                return routed
            preferred = None
        if preferred and preferred in self._backends:
            return preferred
        if "playwright" in self._backends:
            return "playwright"
        if self._camofox_enabled:
            return "camofox"
        if "scrapling" in self._backends:
            return "scrapling"
        raise RuntimeError("没有可用的浏览器后端（在册表为空，Playwright 与 Scrapling 都没导入成功）")

    def camofoxConfigured(self) -> bool:
        """配置面问题：camofox 这条后端**启用**了吗（不看它在选路里排第几）。

        与 `camofox_active()` 是两个谓词，别互相顶替：后者答"这次动作会不会真的
        以携带登录态的 profile 对外"（playwright 在册时为 False），前者只答配没配。
        拿授权门当配置读侧，会让能力面在"配了但被 playwright 挡住"的机器上永远
        报 `not-configured`，于是那次真 `/health` 探测从来不会发生。
        """
        return bool(self._camofox_enabled)

    def camofox_active(self) -> bool:
        """R3-4 附身授权门判据：本次 browser_* 是否会走携带登录态的 camofox
        profile。默认优先级 playwright > camofox，故仅当 camofox 启用且无
        playwright 兜底时，动作才真正以用户身份对外——此时需显式授权。"""
        return bool(self._camofox_enabled) and "playwright" not in self._backends

    def camofoxBaseUrl(self) -> str:
        """camofox 的 base_url 单源读法：有在册实例就用它的，否则按后端同口径算。"""
        for backend in self._user_camofox_backends.values():
            url = getattr(backend, "_base_url", "")
            if url:
                return str(url)
        from neurova.computer_use.camofox_server_backend import DEFAULT_CAMOFOX_URL

        cfg = (self._config or {}).get("camofox") or {}
        return str(cfg.get("base_url") or os.environ.get("NEUROVA_CAMOFOX_URL") or DEFAULT_CAMOFOX_URL)

    def _requireCamofoxSelectable(self, name: str) -> None:
        """选路命中 camofox 时先问能力读数——不可达就具名拒绝，不代宿主去拉起外部服务。

        改前的形状：`_resolve_backend` 只看配置位 `_camofox_enabled`，于是"配了 URL 但
        服务没起"会一路走到 `initialize()` 的 supervisor 分支，而那里的
        `NEUROVA_CAMOFOX_AUTOSTART` 默认为 True。能力面（T-07）早就报得出
        `configured-unreachable`，选路上却没有消费方——只写不读就是断点（教义第 6 条）。

        放行有两种：探到了服务（`available`），或宿主**显式**开过 autostart
        （那条拉起是它自己要的，不是默认值给的）。两者都没有时给出的文案点名了
        唯一能修的人与那个开关名。
        """
        from neurova.computer_use import capability_state
        from neurova.computer_use.camofox_supervisor import get_camofox_supervisor

        if capability_state.reading("camofox").usable():
            return
        if get_camofox_supervisor().autostartExplicit():
            return
        raise RuntimeError(self._capabilityRefusal(
            name,
            "选路命中 camofox 但探不到服务；宿主未显式开启 NEUROVA_CAMOFOX_AUTOSTART，"
            "本进程不会代它拉起外部服务",
        ))

    def _capabilityRefusal(self, name: Optional[str], context: str) -> str:
        """后端起不来时给出的**三态**拒绝原文（T-07）。

        原先这里是三处英文裸串（`No browser backend available` /
        `Browser backend not available: x` / `Failed to initialize backend: x`）——
        模型读到只知道"坏了"，不知道是"没装"还是"装了但连不上"，也就不知道该找谁。
        状态与 owner 由 `capability_state` 单源给，本处不手抄口径。
        """
        from neurova.computer_use import capability_state

        axis = "camofox" if name == "camofox" else "aria"
        capability_state.invalidate(axis)
        return f"{capability_state.reading(axis).refusal()}｜本次要用的后端={name or '（无）'}（{context}）"

    async def _get_backend(self, backend_name: Optional[str] = None) -> BrowserBackend:
        """获取并初始化后端(camofox 按 user 池化,其它共享)"""
        try:
            name = self._resolve_backend(backend_name)
        except RuntimeError as e:
            raise RuntimeError(self._capabilityRefusal(backend_name, str(e))) from e
        if name == "camofox":
            self._requireCamofoxSelectable(name)
        with self._lock:
            if name == "camofox" and self._camofox_enabled:
                backend = self._get_or_create_user_camofox_backend()
            else:
                backend = self._backends.get(name)
                if backend is None:
                    raise RuntimeError(self._capabilityRefusal(name, "在册表里没有这个后端"))

        if not backend._initialized:
            success = await backend.initialize()
            if not success:
                diagnosis = getattr(backend, "initFailure", None) or {}
                remediation = str(diagnosis.get("remediation") or "").strip()
                raise RuntimeError(self._capabilityRefusal(
                    name,
                    "initialize() 返回失败" + (f"｜{remediation}" if remediation else ""),
                ))

        # U20 会话隔离统一钩子：playwright 后端在此确保**当前属主**已有自己的
        # context+活动页（camofox/scrapling 无此方法，getattr 直通）。
        ensure = getattr(backend, "ensureOwnerSession", None)
        if ensure is not None:
            await ensure()

        self._active_backend = backend
        return backend

    def _get_or_create_user_camofox_backend(self) -> BrowserBackend:
        """按当前请求 userId 池化 camofox 后端(必须持 _lock 调用)

        - 同 user:返回同一实例(_tabs / _active_target_id 共享)
        - 不同 user:返回不同实例(隔离 cookie / tab)
        - 无 userId 注入:回退到 "default" 实例
        """
        try:
            from neurova.core.identity_context import get_request_user_id

            user_id = get_request_user_id() or "default"
        except ImportError:
            user_id = "default"
        if user_id not in self._user_camofox_backends:
            from neurova.computer_use.camofox_server_backend import CamofoxServerBackend

            cfg = (self._config or {}).get("camofox") or {}
            self._user_camofox_backends[user_id] = CamofoxServerBackend(cfg, user_id=user_id)
        return self._user_camofox_backends[user_id]

    async def execute(self, action: str, **kwargs) -> BrowserResult:
        """执行浏览器动作"""
        backend = await self._get_backend()

        if action == "navigate":
            return await self.navigate(kwargs.get("url", ""))
        elif action == "screenshot":
            return await backend.screenshot()
        elif action == "click":
            return await backend.click(kwargs.get("selector", ""))
        elif action == "type":
            return await backend.type_text(kwargs.get("selector", ""), kwargs.get("text", ""))
        elif action == "extract_text":
            return await backend.extract_text()
        elif action == "extract_links":
            return await backend.extract_links()
        elif action == "execute_js":
            return await backend.execute_js(kwargs.get("script", ""))
        elif action == "snapshot":
            return await backend.snapshot()
        else:
            return BrowserResult(success=False, error=f"Unknown action: {action}")

    # ── 护栏（项 8）接缝：实现体在 guardrail/lane_mutex，这里只留委托 ──
    def noteSeenLinks(self, links: Any) -> None:
        guardrailSeam.noteSeenLinks(self, links)
    def guardrailSeenLinks(self) -> frozenset:
        return guardrailSeam.guardrailSeenLinks(self)
    def currentUrl(self) -> str:
        return guardrailSeam.currentUrl(self)
    def _activeSessionKey(self) -> str:
        return laneSeam.activeSessionKey(self)
    async def _guardrailNavigateRefusal(self, url: str) -> Optional[BrowserResult]:
        return await guardrailSeam.navigationRefusal(self, url)
    async def navigate(self, url: str, backend: Optional[str] = None, generation: Optional[int] = None) -> BrowserResult:
        """导航到 URL（导航使活动 tab 快照事实失效 → generation 递增）；护栏复核+车道互斥实现见 lane_mutex.runNavigation"""
        return await laneSeam.runNavigation(self, url, backend, generation)

    async def dom_snapshot(
        self,
        backend: Optional[str] = None,
        generation: Optional[int] = None,
        max_nodes: Optional[int] = None,
        max_depth: Optional[int] = None,
    ) -> BrowserResult:
        """获取 aria 可访问性树快照（观察优先）；预算参数透传后端（R1-5）"""
        b = await self._get_backend(backend)
        return await b.dom_snapshot(generation, max_nodes=max_nodes, max_depth=max_depth)

    # 快照正文分片上限：与 tool_executor 的 LLM 面截断（8000）同口径——
    # 首片即既有契约量，尾部由续读游标接管而非丢弃
    _DOM_READ_CHUNK = 8_000

    async def dom_read(
        self,
        session_id: Optional[str] = None,
        offset: Optional[int] = None,
        chunk_size: Optional[int] = None,
        backend: Optional[str] = None,
    ) -> BrowserResult:
        """快照正文分片读取（续读游标，一代页面一份游标）。

        - 首读：走既有 dom_snapshot 观察链（playwright/camofox 通用），超 chunk
          时全文入 ReadSessionStore 并返回游标字段；未超则与现状一致不建会话
        - 续读：传 session_id 纯缓存切片，零观察开销；会话绑定 (target_id,
          generation)，活动 tab 导航/交互后 generation 递增 → stale 拒绝，
          引导重新 dom_read
        """
        from neurova.core.read_sessions import get_read_session_store

        store = get_read_session_store()
        chunk = int(chunk_size) if chunk_size else self._DOM_READ_CHUNK

        # ── 续读路径：缓存切片 + (tab, generation) 新鲜度守卫 ──
        if session_id:
            session = store.get(session_id)
            if session is None or session.domain != "dom_read":
                return BrowserResult(
                    success=False,
                    error="读取会话不存在或已过期——页面可能已导航，请重新 dom_read",
                    data={"stale": True},
                )
            # fail-closed：取不到当前 (tab, generation) 就不能放行旧游标
            try:
                b = await self._get_backend(backend)
                current_target = getattr(b, "_active_target_id", None)
                current_gen = b._active_generation() if callable(getattr(b, "_active_generation", None)) else None
            except Exception as e:  # noqa: BLE001 - 后端不可用时同样 fail-closed
                return BrowserResult(
                    success=False,
                    error=f"浏览器后端不可用，读取会话失效：{e}",
                    data={"stale": True},
                )
            if session.target_id != current_target or session.generation != current_gen:
                return BrowserResult(
                    success=False,
                    error=(
                        "页面已变化（tab 或 generation 与读取会话不一致）——"
                        "快照事实失效，请重新 dom_read"
                    ),
                    data={"stale": True, "current_generation": current_gen},
                )
            piece = store.read(session_id, offset=offset)
            if piece is None:
                return BrowserResult(
                    success=False,
                    error="读取会话不存在或已过期——请重新 dom_read",
                    data={"stale": True},
                )
            return BrowserResult(success=True, data=piece, generation=current_gen)

        # ── 首读路径：走既有观察链 ──
        b = await self._get_backend(backend)
        snap = await b.dom_snapshot()
        if not snap.success:
            return snap
        tree = snap.data if isinstance(snap.data, str) else str(snap.data or "")
        truncated = len(tree) > chunk
        data = {
            "text": tree[:chunk],
            "offset": 0,
            "next_offset": chunk if truncated else None,
            "can_continue": truncated,
            "total_length": len(tree),
            "session_id": None,
        }
        if truncated:
            session = store.create(
                domain="dom_read",
                url=snap.url or "",
                title=snap.title or "",
                text=tree,
                chunk_size=chunk,
                # 绑定信息必须取自本次观察所用的同一 backend 实例，
                # 不能取 self._active_backend（仅 _get_backend 的副作用）
                target_id=getattr(b, "_active_target_id", None),
                generation=snap.generation,
                served=chunk,
            )
            data["session_id"] = session.session_id
        return BrowserResult(
            success=True,
            data=data,
            url=snap.url,
            title=snap.title,
            duration_ms=snap.duration_ms,
            generation=snap.generation,
        )

    async def click_role(
        self, role: str, name: Optional[str] = None, backend: Optional[str] = None, generation: Optional[int] = None
    ) -> BrowserResult:
        """按 ARIA role + name 定位点击"""
        b = await self._get_backend(backend)
        return await b.click_role(role, name, generation)

    async def fill_role(
        self,
        role: str,
        name: Optional[str] = None,
        text: str = "",
        backend: Optional[str] = None,
        generation: Optional[int] = None,
    ) -> BrowserResult:
        """按 ARIA role + name 定位输入"""
        b = await self._get_backend(backend)
        return await b.fill_role(role, name, text, generation)

    async def click_ref(self, ref: str, backend: Optional[str] = None,
                        generation: Optional[int] = None) -> BrowserResult:
        """按快照里的 `[eN]` 点击（T-08）。代次校验在后端做，绑 generation（D-1）。"""
        b = await self._get_backend(backend)
        return await b.click_ref(ref, generation)

    async def fill_ref(self, ref: str, text: str = "", backend: Optional[str] = None,
                       generation: Optional[int] = None) -> BrowserResult:
        """按快照里的 `[eN]` 输入（空串清空）。同 `click_ref` 的失效与自证语义。"""
        b = await self._get_backend(backend)
        return await b.fill_ref(ref, text, generation)

    async def open_target(self, url: Optional[str] = None, backend: Optional[str] = None) -> BrowserResult:
        """新开 tab 并激活（导航护栏与车道互斥见 lane_mutex.runOpenTarget）"""
        return await laneSeam.runOpenTarget(self, url, backend)

    async def list_targets(self, backend: Optional[str] = None) -> BrowserResult:
        """列出全部 tab（含 generation 与活动标记）"""
        b = await self._get_backend(backend)
        return await b.list_targets()

    async def switch_target(
        self, target_id: str, generation: Optional[int] = None, backend: Optional[str] = None
    ) -> BrowserResult:
        """切换活动 tab"""
        b = await self._get_backend(backend)
        return await b.switch_target(target_id, generation)

    async def close_target(
        self, target_id: str, generation: Optional[int] = None, backend: Optional[str] = None
    ) -> BrowserResult:
        """关闭 tab"""
        b = await self._get_backend(backend)
        return await b.close_target(target_id, generation)

    async def screenshot(self, backend: Optional[str] = None) -> BrowserResult:
        """截图"""
        b = await self._get_backend(backend)
        return await b.screenshot()

    async def click(self, selector: str, backend: Optional[str] = None) -> BrowserResult:
        """点击元素"""
        b = await self._get_backend(backend)
        return await b.click(selector)

    async def type_text(self, selector: str, text: str, backend: Optional[str] = None) -> BrowserResult:
        """输入文本"""
        b = await self._get_backend(backend)
        return await b.type_text(selector, text)

    async def extract_text(self, backend: Optional[str] = None) -> BrowserResult:
        """提取文本"""
        b = await self._get_backend(backend)
        return await b.extract_text()

    async def extract_links(self, backend: Optional[str] = None) -> BrowserResult:
        """提取链接（成功时入册已见链接，供导航护栏免审判据）"""
        b = await self._get_backend(backend)
        result = await b.extract_links()
        guardrailSeam.noteSeenLinks(self, result.data if result.success else None)
        return result

    async def execute_js(self, script: str, backend: Optional[str] = None) -> BrowserResult:
        """执行 JavaScript"""
        b = await self._get_backend(backend)
        return await b.execute_js(script)

    # ── 页面级动作（P2 批A）：透传后端，generation 新鲜度校验在后端内 ──
    async def go_back(self, generation: Optional[int] = None, backend: Optional[str] = None) -> BrowserResult:
        """浏览器后退（导航使快照事实失效）"""
        b = await self._get_backend(backend)
        return await b.go_back(generation)

    async def go_forward(self, generation: Optional[int] = None, backend: Optional[str] = None) -> BrowserResult:
        """浏览器前进（导航使快照事实失效）"""
        b = await self._get_backend(backend)
        return await b.go_forward(generation)

    async def reload_page(self, generation: Optional[int] = None, backend: Optional[str] = None) -> BrowserResult:
        """刷新当前页（导航使快照事实失效）"""
        b = await self._get_backend(backend)
        return await b.reload_page(generation)

    async def wait_for(
        self,
        ms: Optional[int] = None,
        selector: Optional[str] = None,
        state: Optional[str] = None,
        generation: Optional[int] = None,
        backend: Optional[str] = None,
    ) -> BrowserResult:
        """等待页面条件（ms/selector/state 至少一项）"""
        b = await self._get_backend(backend)
        return await b.wait_for(ms=ms, selector=selector, state=state, generation=generation)

    async def scroll_by(self, scroll_x: int = 0, scroll_y: int = 0, generation: Optional[int] = None, backend: Optional[str] = None) -> BrowserResult:
        """按像素滚动当前页（相对滚动）"""
        b = await self._get_backend(backend)
        return await b.scroll_by(scroll_x, scroll_y, generation)

    async def press_key(self, key: str, delay: Optional[int] = None, generation: Optional[int] = None, backend: Optional[str] = None) -> BrowserResult:
        """向当前页派发单个按键"""
        b = await self._get_backend(backend)
        return await b.press_key(key, delay=delay, generation=generation)

    async def hover_role(self, role: str, name: Optional[str] = None, generation: Optional[int] = None, backend: Optional[str] = None) -> BrowserResult:
        """按 role+name 悬停元素"""
        b = await self._get_backend(backend)
        return await b.hover_role(role, name, generation)

    async def select_role(self, role: str, values: Optional[List[str]] = None, name: Optional[str] = None, generation: Optional[int] = None, backend: Optional[str] = None) -> BrowserResult:
        """按 role+name 选中下拉选项"""
        b = await self._get_backend(backend)
        return await b.select_role(role, values, name=name, generation=generation)

    async def check_role(self, role: str, checked: bool = True, name: Optional[str] = None, generation: Optional[int] = None, backend: Optional[str] = None) -> BrowserResult:
        """按 role+name 勾选/取消勾选"""
        b = await self._get_backend(backend)
        return await b.check_role(role, checked, name=name, generation=generation)

    async def cookies(self, action: str = "get", name: Optional[str] = None, value: Optional[str] = None, url: Optional[str] = None, domain: Optional[str] = None, path: Optional[str] = None, generation: Optional[int] = None, backend: Optional[str] = None) -> BrowserResult:
        """Cookie 读/写/清（BrowserContext 级，跨 tab 生效）"""
        b = await self._get_backend(backend)
        return await b.cookies(action=action, name=name, value=value, url=url, domain=domain, path=path, generation=generation)

    async def storage(self, kind: str = "local", action: str = "get", key: Optional[str] = None, value: Optional[str] = None, generation: Optional[int] = None, backend: Optional[str] = None) -> BrowserResult:
        """localStorage/sessionStorage 读/写/删/清"""
        b = await self._get_backend(backend)
        return await b.storage(kind=kind, action=action, key=key, value=value, generation=generation)

    async def console_messages(self, limit: int = 50, backend: Optional[str] = None) -> BrowserResult:
        """读取 console/pageerror 环形缓冲"""
        b = await self._get_backend(backend)
        return await b.console_messages(limit)

    async def print_pdf(self, generation: Optional[int] = None, backend: Optional[str] = None) -> BrowserResult:
        """打印当前页为 PDF（落产物目录）"""
        b = await self._get_backend(backend)
        return await b.print_pdf(generation)

    async def download_file(self, url: str, filename: Optional[str] = None, generation: Optional[int] = None, backend: Optional[str] = None) -> BrowserResult:
        """拉取 URL 字节落产物目录"""
        b = await self._get_backend(backend)
        return await b.download_file(url, filename, generation)

    async def drag_role(self, source_role: str, target_role: str, source_name: Optional[str] = None, target_name: Optional[str] = None, generation: Optional[int] = None, backend: Optional[str] = None) -> BrowserResult:
        """按 role+name 拖拽（source→target）"""
        b = await self._get_backend(backend)
        return await b.drag_role(source_role, target_role, source_name=source_name, target_name=target_name, generation=generation)

    async def upload_files(self, role: str, paths: Optional[List[str]] = None, name: Optional[str] = None, generation: Optional[int] = None, backend: Optional[str] = None) -> BrowserResult:
        """向文件输入元素上传本地文件"""
        b = await self._get_backend(backend)
        return await b.upload_files(role, paths, name=name, generation=generation)

    async def snapshot(self, backend: Optional[str] = None) -> BrowserResult:
        """获取快照"""
        b = await self._get_backend(backend)
        return await b.snapshot()

    async def get_capabilities(self, backend: Optional[str] = None) -> Dict[str, Any]:
        """查询当前后端能力清单（agent 据此选观察/交互方式）"""
        b = await self._get_backend(backend)
        return {"backend": b.__class__.__name__, "capabilities": dict(b.capabilities)}

    async def scrape(self, urls: List[str]) -> BrowserResult:
        """爬取多个 URL"""
        start_time = time.time()
        try:
            results = []
            for url in urls:
                result = await self.navigate(url)
                if result.success:
                    text_result = await self.extract_text()
                    results.append({"url": url, "text": text_result.data if text_result.success else ""})
                else:
                    results.append({"url": url, "error": result.error})

            return BrowserResult(success=True, data=results, duration_ms=(time.time() - start_time) * 1000)
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def close_all(self) -> None:
        """关闭所有后端(共享后端 + 池化的 camofox 后端)"""
        for backend in self._backends.values():
            try:
                await backend.close()
            except Exception as e:
                logger.error("Error closing backend: %s", str(e))
        for backend in self._user_camofox_backends.values():
            try:
                await backend.close()
            except Exception as e:
                logger.error("Error closing user camofox backend: %s", str(e))
        self._user_camofox_backends.clear()
        self._active_backend = None

    # ── 内核安装与重探（browser_install 工具的执行体；环境变更动作）──
    #: Chromium 下载约 150MB，给足慢网余量；超时诚实失败，不吊死事件循环
    INSTALL_TIMEOUT_SECONDS = 600

    async def _runPlaywrightInstall(self, browser: str) -> Tuple[int, str]:
        """执行 playwright 内核安装子进程（subprocess 阻塞调发放线程池，不卡事件循环）。

        命令固定为 `playwright install <browser>`——本工具不接受任意命令，
        任意命令面收在工具语义里（arbitrary_command 高危档照常声明）。
        """
        import subprocess

        def _run() -> Tuple[int, str]:
            try:
                # 子进程文本解码走单源（proc_text）：playwright 输出是 UTF-8，
                # text=True 在中文 Windows 上会按 GBK 解码出错（subprocess 编码棘轮钉点）
                from neurova.core.proc_text import runText

                proc = runText(
                    [sys.executable, "-m", "playwright", "install", browser],
                    timeout=self.INSTALL_TIMEOUT_SECONDS,
                )
                return int(proc.returncode), f"{proc.stdout or ''}{proc.stderr or ''}"
            except subprocess.TimeoutExpired:
                return 124, f"安装超时（超过 {self.INSTALL_TIMEOUT_SECONDS}s）"
            except Exception as e:  # noqa: BLE001 - 安装器起不来也要把原因带回去
                return 1, str(e)

        return await asyncio.to_thread(_run)

    async def install_kernel(self, browser: str = "chromium") -> BrowserResult:
        """安装浏览器内核并重探恢复。

        **环境变更动作**：会下载数百 MB 到本机 Playwright 缓存目录。
        调用前模型必须经 ask_user 征得用户同意（工具描述里点名）。
        """
        browser = str(browser or "chromium").strip().lower()
        if browser != "chromium":
            return BrowserResult(success=False, error=f"仅支持安装 chromium（收到 {browser}）")
        if not HAS_PLAYWRIGHT:
            return BrowserResult(
                success=False,
                error="playwright Python 库未安装——本工具只装浏览器内核，库本身请先 pip install playwright",
            )
        start_time = time.time()
        code, output = await self._runPlaywrightInstall(browser)
        if code != 0:
            return BrowserResult(
                success=False,
                error=f"内核安装失败（退出码 {code}）：{output[-800:]}",
                duration_ms=(time.time() - start_time) * 1000,
            )
        probe = await self.reprobe()
        return BrowserResult(
            success=bool(probe.get("ok")),
            data={"probe": probe, "install_output_tail": output[-300:]},
            duration_ms=(time.time() - start_time) * 1000,
        )

    async def reprobe(self) -> Dict[str, Any]:
        """内核安装后重探：关闭并重建 playwright 后端，重新走 initialize。"""
        with self._lock:
            backend = self._backends.pop("playwright", None)
        if backend is not None:
            try:
                await backend.close()
            except Exception as e:  # noqa: BLE001 - 旧后端关不掉不阻碍重建
                logger.debug("重探前关闭旧 playwright 后端失败（忽略）: %s", e)
        # 重建在册条目（与 _load_config 同口径）——只 pop 不补会让选路落到 scrapling
        self._load_config()
        try:
            new_backend = await self._get_backend()
            return {"ok": bool(getattr(new_backend, "_initialized", False)), "backend": "playwright"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_status(self) -> Dict[str, Any]:
        """获取状态"""
        return {
            "available_backends": list(self._backends.keys()),
            "active_backend": self._active_backend.__class__.__name__ if self._active_backend else None,
            "has_playwright": HAS_PLAYWRIGHT,
            "has_scrapling": HAS_SCRAPLING,
            "has_websockets": HAS_WEBSOCKETS,
            "has_camofox_server": "camofox" in self._backends,
            "camofox_url": os.environ.get("NEUROVA_CAMOFOX_URL", ""),
        }


# 全局单例
_manager_instance: Optional[BrowserManager] = None

_manager_lock = threading.Lock()


def get_browser_manager(
    config: Optional[Dict[str, Any]] = None, config_path: Optional[str] = None
) -> BrowserManager:
    """获取全局 BrowserManager 实例。

    `config_path` 与 `config` 一样**只在首次创建时生效**（单例语义）：后到的路径
    不会改写已加载的配置，否则会出现"路径换了、后端没换"的分裂读数。
    """
    global _manager_instance
    if _manager_instance is None:
        with _manager_lock:
            if _manager_instance is None:
                _manager_instance = BrowserManager(config=config, config_path=config_path)
    return _manager_instance


def reset_browser_manager() -> None:
    """重置全局 BrowserManager 实例（用于测试）"""
    global _manager_instance
    with _manager_lock:
        _manager_instance = None
