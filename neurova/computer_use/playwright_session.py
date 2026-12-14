# -*- coding: utf-8 -*-
"""Playwright 属主 context 池、tab 代际、事件监听与整体关闭。"""

import time
import uuid
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger
from neurova.computer_use.browser_contract import (
    BROWSER_NOT_STARTED_ERROR, BrowserResult, DEFAULT_BROWSER_CONFIG,
    NO_ACTIVE_TAB_ERROR, resolveBrowserOwnerKey,
)

logger = get_logger(__name__)


class PlaywrightSessionMixin:
    """Playwright 会话与 tab 生命周期实现。"""

    def __init__(self, config: Optional[Dict[str, Any]] = None, dialog_handler=None):
        super().__init__(config)
        self._browser = None
        # ── 按属主池化（U20 会话隔离）──
        # 不再有全后端共享的单 BrowserContext/tab/活动指针/console 缓冲：
        # 每属主（resolveBrowserOwnerKey）各一份，cookie/storage/tab 互不可见。
        # 池带上限（max_user_contexts），超限按 LRU 关最久未用属主的 context。
        self._userContexts: "OrderedDict[str, Any]" = OrderedDict()
        self._tabsByOwner: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self._activeByOwner: Dict[str, Optional[str]] = {}
        self._consoleByOwner: Dict[str, List[Dict[str, Any]]] = {}
        self._contextCap: int = max(
            1, int((config or {}).get("max_user_contexts")
                   or DEFAULT_BROWSER_CONFIG.get("max_user_contexts", 4))
        )
        # 启动参数：声明位在 `backends.playwright`（DEFAULT_BROWSER_CONFIG 同源），
        # 顶层同名键保留兼容。channel 为空 = 先试内置内核，缺失时再回退系统通道。
        backendConfig = (config or {}).get("backends")
        playwrightConfig = backendConfig.get("playwright") if isinstance(backendConfig, dict) else None
        if not isinstance(playwrightConfig, dict):
            playwrightConfig = {}
        self._headless = bool(
            playwrightConfig.get("headless", (config or {}).get("headless", True))
        )
        self._launchChannel = str(
            playwrightConfig.get("channel") or (config or {}).get("channel") or ""
        ).strip()
        # JS 对话框的应答与留档都交给 manager 那一份 `DialogHandler`（不是自己新建一份，
        # 否则事件写进第二个口袋，`BrowserManager.dialogLog()` 永远读不到）。
        # 只有本后端拿得到这个事件：`ScraplingBackend` 走 fetcher 没有实时页面，
        # camofox／remote 是 REST／action RPC 面，词汇里没有 dialog。
        self._dialog_handler = dialog_handler
        # 最近一次 initialize 失败的分诊（diagnoseKernelFailure 产物）；成功后清空。
        # 供 _get_backend 拒绝文案与 browser_install 的引导面读取。
        self.initFailure: Optional[Dict[str, str]] = None

    async def _launchBrowser(self):
        """启动浏览器：显式 channel 优先；未配置时内置内核缺失则回退系统通道。

        本机常见形态：Playwright 缓存没有 chromium 内核，但系统装有 Edge/Chrome。
        此时直接报 “Executable doesn't exist” 等于把可用浏览器一起判死；回退只
        发生在 `diagnoseKernelFailure` 确认是内核缺失时，其它启动错误原样抛出。
        显式配置 channel 时只认配置，不偷偷换通道。
        """
        from neurova.computer_use.capability_state import diagnoseKernelFailure

        launch = self._playwright.chromium.launch
        if self._launchChannel:
            return await launch(headless=self._headless, channel=self._launchChannel)
        try:
            return await launch(headless=self._headless)
        except Exception as firstError:
            if diagnoseKernelFailure(str(firstError)) is None:
                raise
            for candidate in ("msedge", "chrome"):
                try:
                    browser = await launch(headless=self._headless, channel=candidate)
                    logger.warning(
                        "Playwright 内置内核缺失，回退系统浏览器通道: %s", candidate
                    )
                    return browser
                except Exception as candidateError:  # noqa: BLE001 - 逐个探通道
                    logger.debug(
                        "系统浏览器通道 %s 不可用: %s", candidate, candidateError
                    )
            # 全部通道失败：保留内置内核缺失的原始分诊（install 指引不能丢）
            raise firstError

    @property
    def _context(self):
        """当前属主的 BrowserContext（创建一律走 `_contextForOwner`）。"""
        return self._userContexts.get(resolveBrowserOwnerKey())

    @_context.setter
    def _context(self, value) -> None:
        self._userContexts[resolveBrowserOwnerKey()] = value

    @property
    def _tabs(self) -> Dict[str, Dict[str, Any]]:
        """当前属主的 tab 表（target_id → {page, generation, ...}）。"""
        return self._tabsByOwner.setdefault(resolveBrowserOwnerKey(), {})

    @_tabs.setter
    def _tabs(self, value) -> None:
        self._tabsByOwner[resolveBrowserOwnerKey()] = dict(value or {})

    @property
    def _active_target_id(self) -> Optional[str]:
        """当前属主的活动 tab id。"""
        return self._activeByOwner.get(resolveBrowserOwnerKey())

    @_active_target_id.setter
    def _active_target_id(self, value) -> None:
        self._activeByOwner[resolveBrowserOwnerKey()] = value

    @property
    def _consoleLog(self) -> List[Dict[str, Any]]:
        """当前属主的 console/pageerror 环形缓冲。"""
        return self._consoleByOwner.setdefault(resolveBrowserOwnerKey(), [])

    @_consoleLog.setter
    def _consoleLog(self, value) -> None:
        self._consoleByOwner[resolveBrowserOwnerKey()] = list(value or [])

    async def _contextForOwner(self):
        """取（或懒建）当前属主独立的 BrowserContext；池超上限按 LRU 关最久未用。

        每属主一个 context ⇒ cookie/localStorage/sessionStorage 天然隔离
        （对齐 camofox 按 user_id 池化的先例）。"""
        owner = resolveBrowserOwnerKey()
        ctx = self._userContexts.get(owner)
        if ctx is not None:
            self._userContexts.move_to_end(owner)
            return ctx
        if not self._browser:
            raise RuntimeError(BROWSER_NOT_STARTED_ERROR)
        ctx = await self._browser.new_context()
        # 对话框/console 事件侧：建 context 时注册并**钉住属主**——事件派发是
        # 异步的，归槽以产生者为准，不随读取时的身份上下文漂移。
        self._attachDialogListener(ctx)
        self._attachConsoleListener(ctx, owner)
        self._userContexts[owner] = ctx
        await self._evictContextOverflow(owner)
        return ctx

    async def _evictContextOverflow(self, protectedOwner: str) -> None:
        """池超过 max_user_contexts 时，按 LRU 关闭最久未用属主的整个 context。"""
        while len(self._userContexts) > self._contextCap:
            evictOwner = next(iter(self._userContexts))
            if evictOwner == protectedOwner:
                break
            evictCtx = self._userContexts.pop(evictOwner)
            self._dropOwnerState(evictOwner)
            try:
                await evictCtx.close()
            except Exception as e:  # noqa: BLE001 - 驱逐关闭失败不阻断新属主
                logger.debug("关闭被驱逐属主 %s 的 context 失败（忽略）: %s", evictOwner, e)
            logger.info("browser context 池超上限（%s），已按 LRU 关闭属主 %s 的 context",
                        self._contextCap, evictOwner)

    def _dropOwnerState(self, owner: str) -> None:
        """属主被驱逐/整体关闭时，连带清掉它的 tab 表、活动指针与 console 缓冲。"""
        self._tabsByOwner.pop(owner, None)
        self._activeByOwner.pop(owner, None)
        self._consoleByOwner.pop(owner, None)

    async def ensureOwnerSession(self) -> None:
        """确保当前属主已有独立 context 与活动页（manager `_get_backend` 统一钩子）。

        新属主的首个 browser_* 动作由此拿到**自己的** context+首页，而不是落进
        别人的 tab；已就绪的属主零开销直通。"""
        owner = resolveBrowserOwnerKey()
        if self._userContexts.get(owner) is not None and self._activeByOwner.get(owner):
            self._userContexts.move_to_end(owner)
            return
        ctx = await self._contextForOwner()
        if not self._activeByOwner.get(owner):
            page = await ctx.new_page()
            self._register_tab(page)

    def _recordConsoleFor(self, ownerKey: str, kind: str, text: str) -> None:
        """console/pageerror 按**产生事件的属主**归槽（事件异步派发，不随读取者漂移）。"""
        buf = self._consoleByOwner.setdefault(ownerKey, [])
        buf.append({"type": kind, "text": text})
        if len(buf) > 200:
            del buf[:-200]

    def _recordConsole(self, kind: str, text: str) -> None:
        self._recordConsoleFor(resolveBrowserOwnerKey(), kind, text)

    def _attachConsoleListener(self, target, owner: Optional[str] = None) -> None:
        """把 console 事件收进环形缓冲，供 browser_console 读取排障。

        **console 是 context 级事件**（一处注册覆盖全部 tab）；`pageerror` 是
        **page 级事件**（context 上没有这个事件，挂上去静默无效）——它在
        `_register_tab` 里逐 page 挂载。缓冲按建 context 时的属主归槽（U20）。
        """
        ownerKey = owner or resolveBrowserOwnerKey()
        try:
            target.on("console", lambda msg: self._recordConsoleFor(ownerKey, "console", getattr(msg, "text", None) or str(msg)))
        except Exception as e:  # noqa: BLE001 - 监听注册失败不阻断浏览器主链，但留痕
            logger.debug("console 监听注册失败（忽略）: %s", e)

    def _attachDialogListener(self, target) -> None:
        """把对话框应答挂到 context（或 page）的 `dialog` 事件上。

        没有这一步，页面弹 `alert/confirm/prompt` 时 Playwright 默认**自动忽略**——
        `DialogHandler` 被实例化后一次也不会被叫到，那正是 §6-404 档案里"只写不读"的
        那只手（`_dialog_handler:1596` 全仓零读者）。
        挂在 context 级而不是 page 级：一处注册覆盖该 context 内全部页面，含 `open_target()`
        新开的 tab；page 级注册要跟着 tab 生命周期到处补。

        失败必须出声：asyncio 派发里的异常会化成 "Task exception was never retrieved"，
        等于把"对话框没答上"改写成看不见（教义第 2 条），所以这里就地记一条点名原因的 warning。
        """
        handler = self._dialog_handler
        if handler is None:
            return

        async def _answerDialog(dialog) -> None:
            try:
                await handler.handle_dialog(dialog)
            except Exception as e:  # noqa: BLE001 - 旁路应答失败不得打断页面主链，但必须留痕
                logger.warning(
                    "对话框应答失败(type=%s): %s", getattr(dialog, "type", "unknown"), e
                )

        target.on("dialog", _answerDialog)

    @property
    def _page(self):
        """活动 tab 的页面（兼容既有单页面方法的读取路径）"""
        tab = self._tabs.get(self._active_target_id) if self._active_target_id else None
        return tab["page"] if tab else None

    def _register_tab(self, page) -> Dict[str, Any]:
        target_id = f"tab_{uuid.uuid4().hex[:8]}"
        ownerKey = resolveBrowserOwnerKey()
        self._tabs[target_id] = {"page": page, "generation": 1}
        self._active_target_id = target_id
        # pageerror 是 page 级事件：每个 tab 各挂一份，汇入**登记时属主**的缓冲
        try:
            page.on("pageerror", lambda exc: self._recordConsoleFor(ownerKey, "pageerror", str(exc)))
        except Exception as e:  # noqa: BLE001 - 监听注册失败不阻断浏览器主链
            logger.debug("pageerror 监听注册失败（忽略）: %s", e)
        return {"target_id": target_id, "generation": 1}

    def _check_active_generation(self, generation: Optional[int]) -> Optional[BrowserResult]:
        """校验调用方持有的 generation 是否仍是活动 tab 的当前值"""
        if generation is None:
            return None
        tab = self._tabs.get(self._active_target_id) if self._active_target_id else None
        if not tab:
            return BrowserResult(success=False, error=NO_ACTIVE_TAB_ERROR)
        if tab["generation"] != generation:
            return BrowserResult(
                success=False,
                error=(
                    f"target generation 过期（当前 {tab['generation']}，传入 {generation}）——"
                    "页面已变化，快照事实失效，请重新 dom_snapshot"
                ),
                data={"stale": True, "current_generation": tab["generation"]},
            )
        return None

    def _invalidateActiveTabFacts(self, reason: str) -> None:
        """使活动 tab 的既有快照事实失效（递增 generation，并**清掉 ref 表**）。

        与 camofox 侧同一语义（`camofox_server_backend.py:396` 注释："交互使快照
        事实失效"）。此前只有 navigate 递增，而 `click` / `type_text` /
        `click_role` / `fill_role` 照样校验 generation 却不递增 —— 于是模型
        "快照 → 点一个会改 DOM 的目标 → 用旧 generation 点下一个"**照样通过**，
        拿到的是按旧事实定位的点击。判据见
        `tests/unit/computer_use/test_snapshot_freshness_parity.py`。
        """
        tab = self._tabs.get(self._active_target_id) if self._active_target_id else None
        if tab:
            tab["generation"] += 1
            # ref 表随代次一起作废：留着旧表，模型拿旧编号 + 新 generation 仍能解到
            # 一个"名字对得上但位置已变"的元素——D-1 的绑代次承诺就成了一句注释。
            tab.pop("refs", None)
            # reason 必须被读：否则它就是一个只写不读的参数（本仓协作红线点名的形态）
            logger.debug("tab generation 递增(%s) → %s", reason, tab["generation"])

    def _active_generation(self) -> Optional[int]:
        tab = self._tabs.get(self._active_target_id) if self._active_target_id else None
        return tab["generation"] if tab else None

    async def open_target(self, url: Optional[str] = None) -> BrowserResult:
        """新开 tab 并激活；给 url 时顺带导航"""
        start_time = time.time()
        try:
            ctx = await self._contextForOwner()
            page = await ctx.new_page()
            info = self._register_tab(page)
            if url:
                await page.goto(url, wait_until="networkidle")
            return BrowserResult(
                success=True,
                data=info,
                url=getattr(page, "url", ""),
                title=await page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=info["generation"],
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def list_targets(self) -> BrowserResult:
        """列出全部 tab（含 generation 与活动标记）"""
        start_time = time.time()
        data = []
        for tid, tab in self._tabs.items():
            page = tab["page"]
            data.append(
                {
                    "target_id": tid,
                    "generation": tab["generation"],
                    "url": getattr(page, "url", ""),
                    "active": tid == self._active_target_id,
                }
            )
        return BrowserResult(success=True, data=data, duration_ms=(time.time() - start_time) * 1000)

    async def switch_target(self, target_id: str, generation: Optional[int] = None) -> BrowserResult:
        """切换活动 tab；携带过期 generation 时拒绝"""
        tab = self._tabs.get(target_id)
        if not tab:
            return BrowserResult(success=False, error=f"target 不存在: {target_id}")
        if generation is not None and tab["generation"] != generation:
            return BrowserResult(
                success=False,
                error=f"target generation 过期（当前 {tab['generation']}，传入 {generation}）——请重新 list_targets",
                data={"stale": True, "current_generation": tab["generation"]},
            )
        self._active_target_id = target_id
        return BrowserResult(success=True, url=getattr(tab["page"], "url", ""))

    async def close_target(self, target_id: str, generation: Optional[int] = None) -> BrowserResult:
        """关闭 tab；活动 tab 被关时回落到剩余第一个 tab"""
        tab = self._tabs.get(target_id)
        if not tab:
            return BrowserResult(success=False, error=f"target 不存在: {target_id}")
        if generation is not None and tab["generation"] != generation:
            return BrowserResult(
                success=False,
                error=f"target generation 过期（当前 {tab['generation']}，传入 {generation}）",
                data={"stale": True, "current_generation": tab["generation"]},
            )
        try:
            await tab["page"].close()
        except Exception as e:  # noqa: BLE001 - 关闭失败不阻碍移除登记
            logger.debug("关闭 tab 页面失败（忽略）: %s", e)
        del self._tabs[target_id]
        if self._active_target_id == target_id:
            self._active_target_id = next(iter(self._tabs), None)
        return BrowserResult(success=True)

    async def close(self) -> None:
        """收尾：关闭**全部属主**的 tab 与 context，再关浏览器与驱动。"""
        try:
            for tabs in self._tabsByOwner.values():
                for tab in tabs.values():
                    try:
                        await tab["page"].close()
                    except Exception as e:  # noqa: BLE001 - 单 tab 关闭失败不阻碍整体收尾
                        logger.debug("关闭 tab 失败（忽略）: %s", e)
            self._tabsByOwner.clear()
            self._activeByOwner.clear()
            self._consoleByOwner.clear()
            for ctx in list(self._userContexts.values()):
                try:
                    await ctx.close()
                except Exception as e:  # noqa: BLE001 - 单 context 关闭失败不阻碍收尾
                    logger.debug("关闭 context 失败（忽略）: %s", e)
            self._userContexts.clear()
            if self._browser:
                await self._browser.close()
            if hasattr(self, "_playwright"):
                await self._playwright.stop()
        except Exception as e:
            logger.error("Error closing Playwright: %s", str(e))
