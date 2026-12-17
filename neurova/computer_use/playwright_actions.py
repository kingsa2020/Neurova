# -*- coding: utf-8 -*-
"""Playwright ref/role/CSS 交互、导航历史、页面动作与产物采集。"""

import time
import uuid
from typing import TYPE_CHECKING, List, Optional
from urllib.parse import urljoin, urlparse

from neurova.computer_use.browser_contract import (
    NO_ACTIVE_TAB_ERROR, BrowserResult, _currentRequestUserId,
    _currentTurnSessionId, resolveBrowserOwnerKey,
)
from neurova.security.url_guard import resolvePublicUrl

if TYPE_CHECKING:
    from neurova.computer_use.playwright_observation import PlaywrightObservationMixin
    from neurova.computer_use.playwright_session import PlaywrightSessionMixin


class PlaywrightActionsMixin:
    """Playwright 动作面实现；观察与会话能力由前置 mixin 提供。"""

    async def click_ref(self, ref: str, generation: Optional[int] = None) -> BrowserResult:
        """按 ref 点击：仅在本代快照内有效（D-1），解不到/错位一律拒且不动手。"""
        start_time = time.time()
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        target, why = self._resolveRefTarget(ref)
        if target is None:
            return BrowserResult(success=False, error=why,
                                 duration_ms=(time.time() - start_time) * 1000,
                                 generation=self._active_generation())
        try:
            page = self._page
            mismatch = await self._verifyRefTarget(page, target)
            if mismatch:
                return BrowserResult(success=False, error=mismatch,
                                     duration_ms=(time.time() - start_time) * 1000,
                                     generation=self._active_generation())
            await self._refLocator(page, target).click(timeout=10000)
            self._invalidateActiveTabFacts("click_ref")
            return BrowserResult(
                success=True, route="playwright_ref",
                data={"ref": target.ref, "role": target.role, "name": target.name},
                url=page.url, title=await page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e),
                                 duration_ms=(time.time() - start_time) * 1000)

    async def fill_ref(self, ref: str, text: str = "", generation: Optional[int] = None) -> BrowserResult:
        """按 ref 写入文本（空串=清空）。同 `click_ref` 的自证与失效语义。"""
        start_time = time.time()
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        target, why = self._resolveRefTarget(ref)
        if target is None:
            return BrowserResult(success=False, error=why,
                                 duration_ms=(time.time() - start_time) * 1000,
                                 generation=self._active_generation())
        try:
            page = self._page
            mismatch = await self._verifyRefTarget(page, target)
            if mismatch:
                return BrowserResult(success=False, error=mismatch,
                                     duration_ms=(time.time() - start_time) * 1000,
                                     generation=self._active_generation())
            await self._refLocator(page, target).fill(text, timeout=10000)
            self._invalidateActiveTabFacts("fill_ref")
            return BrowserResult(
                success=True, route="playwright_ref",
                data={"ref": target.ref, "role": target.role, "name": target.name},
                url=page.url, title=await page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e),
                                 duration_ms=(time.time() - start_time) * 1000)

    async def click_role(self, role: str, name: Optional[str] = None, generation: Optional[int] = None) -> BrowserResult:
        """按 ARIA role + accessible name 定位点击（快照事实驱动，不猜 CSS 选择器）"""
        start_time = time.time()
        if not role or not str(role).strip():
            return BrowserResult(success=False, error="缺少 ARIA role（如 button/link/textbox）")
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            locator = self._page.get_by_role(str(role).strip(), **({"name": name} if name is not None else {}))
            await locator.click(timeout=10000)
            self._invalidateActiveTabFacts("click_role")
            return BrowserResult(
                success=True,
                route="playwright_role",
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, route="playwright_role", error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def fill_role(
        self, role: str, name: Optional[str] = None, text: str = "", generation: Optional[int] = None
    ) -> BrowserResult:
        """按 ARIA role + accessible name 定位输入框并填写（空串=清空）"""
        start_time = time.time()
        if not role or not str(role).strip():
            return BrowserResult(success=False, error="缺少 ARIA role（如 textbox/searchbox）")
        if text is None:
            return BrowserResult(success=False, error="缺少输入文本（空串表示清空）")
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            locator = self._page.get_by_role(str(role).strip(), **({"name": name} if name is not None else {}))
            await locator.fill(text, timeout=10000)
            self._invalidateActiveTabFacts("fill_role")
            return BrowserResult(
                success=True,
                route="playwright_role",
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def hover_role(self, role: str, name: Optional[str] = None, generation: Optional[int] = None) -> BrowserResult:
        """按 ARIA role + accessible name 定位悬停（触发菜单/提示类交互）"""
        start_time = time.time()
        if not role or not str(role).strip():
            return BrowserResult(success=False, error="缺少 ARIA role（如 button/link）")
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            locator = self._page.get_by_role(str(role).strip(), **({"name": name} if name is not None else {}))
            await locator.hover(timeout=10000)
            # hover 可展开菜单/提示使 DOM 变化，快照事实随之失效
            self._invalidateActiveTabFacts("hover_role")
            return BrowserResult(
                success=True,
                route="playwright_role",
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, route="playwright_role", error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def select_role(
        self, role: str, values: Optional[List[str]] = None, name: Optional[str] = None, generation: Optional[int] = None
    ) -> BrowserResult:
        """按 ARIA role + accessible name 定位下拉框并选中选项（values=value 或标签列表）"""
        start_time = time.time()
        if not role or not str(role).strip():
            return BrowserResult(success=False, error="缺少 ARIA role（如 combobox）")
        option_values = [str(v).strip() for v in (values or []) if str(v).strip()]
        if not option_values:
            return BrowserResult(success=False, error="缺少 values（要选中的 option 值/标签列表）")
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            locator = self._page.get_by_role(str(role).strip(), **({"name": name} if name is not None else {}))
            await locator.select_option(option_values, timeout=10000)
            self._invalidateActiveTabFacts("select_role")
            return BrowserResult(
                success=True,
                route="playwright_role",
                data={"selected": option_values},
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, route="playwright_role", error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def check_role(
        self, role: str, checked: bool = True, name: Optional[str] = None, generation: Optional[int] = None
    ) -> BrowserResult:
        """按 ARIA role + accessible name 定位复选框/单选框勾选（checked=False 取消勾选）"""
        start_time = time.time()
        if not role or not str(role).strip():
            return BrowserResult(success=False, error="缺少 ARIA role（如 checkbox/radio）")
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            locator = self._page.get_by_role(str(role).strip(), **({"name": name} if name is not None else {}))
            if checked:
                await locator.check(timeout=10000)
            else:
                await locator.uncheck(timeout=10000)
            self._invalidateActiveTabFacts("check_role")
            return BrowserResult(
                success=True,
                route="playwright_role",
                data={"checked": bool(checked)},
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, route="playwright_role", error=str(e), duration_ms=(time.time() - start_time) * 1000)

    def _artifactStem(self, base: str) -> str:
        """产物 stem：语义前缀 + **属主段** + 唯一后缀。

        改前 stem 是固定串（"browser-pdf" / "browser-download"），不同用户、
        甚至同一用户的两次调用都落同一个文件名互相覆盖；属主段让跨属主必然
        不同名，唯一后缀让同属主两次调用也不同名。扩展名由 persist_bytes
        按调用方传入的 ext 追加，保持不变。
        """
        from neurova.llm.generators.runtime import safe_task_name

        return (
            f"{safe_task_name(base)}-"
            f"{safe_task_name(resolveBrowserOwnerKey())}-{uuid.uuid4().hex[:8]}"
        )

    async def print_pdf(self, generation: Optional[int] = None) -> BrowserResult:
        """打印当前页为 PDF，落产物目录（复用 persist_bytes 落盘单源）"""
        start_time = time.time()
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            pdf_bytes = await self._page.pdf(format="A4")
            from neurova.llm.generators.runtime import persist_bytes

            # 产物 stem 带属主段+唯一后缀（防跨属主/同属主覆盖），并在生成账本
            # 登记属主（原始 user id，与 serve 端比对口径同命名空间）——他人读取
            # 403（U20 红1 的根修）；无用户上下文不登记（保持既有行为）。
            path = await persist_bytes(
                pdf_bytes, "pdf", self._artifactStem("browser-pdf"),
                owner_user_id=_currentRequestUserId(),
                session_id=_currentTurnSessionId(),
                kind="browser_pdf",
            )
            from pathlib import Path

            return BrowserResult(
                success=True,
                data={"file_path": path, "file_name": Path(path).name, "bytes": len(pdf_bytes)},
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def download_file(self, url: str, filename: Optional[str] = None, generation: Optional[int] = None) -> BrowserResult:
        """拉取 URL 字节落产物目录（走浏览器会话网络栈，二进制保真）"""
        start_time = time.time()
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        url = str(url or "").strip()
        if not url:
            return BrowserResult(success=False, error="缺少 url 参数", duration_ms=(time.time() - start_time) * 1000)
        try:
            ctx = await self._contextForOwner()
            from neurova import http_fetch

            # SSRF 单源：每跳（含重定向目标）先过 url_guard，再单跳请求；
            # 禁止 Playwright 自动跟随重定向（否则 302 到私网/元数据会绕过校验）。
            current = url
            response = None
            for hop in range(http_fetch.MAX_REDIRECT_HOPS + 1):
                try:
                    resolvePublicUrl(current)
                except ValueError as bad:
                    return BrowserResult(
                        success=False,
                        error=f"URL 未通过出站安全校验: {bad}",
                        duration_ms=(time.time() - start_time) * 1000,
                    )
                response = await ctx.request.get(current, max_redirects=0)
                hopStatus = int(getattr(response, "status", 0) or 0)
                if 300 <= hopStatus < 400:
                    headers = getattr(response, "headers", None) or {}
                    location = headers.get("location") or headers.get("Location")
                    if not location or hop >= http_fetch.MAX_REDIRECT_HOPS:
                        return BrowserResult(
                            success=False,
                            error=f"下载失败：HTTP {hopStatus}（重定向被拒绝或超过上限）",
                            duration_ms=(time.time() - start_time) * 1000,
                        )
                    current = urljoin(current, str(location))
                    continue
                break
            status = int(getattr(response, "status", 0) or 0)
            if status < 200 or status >= 300:
                return BrowserResult(
                    success=False,
                    error=f"下载失败：HTTP {status}（{current}）",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            body = await response.body()
            from pathlib import Path

            from neurova.llm.generators.runtime import persist_bytes

            tail = [s for s in urlparse(current).path.split("/") if s]
            ext = tail[-1].rsplit(".", 1)[-1] if tail and "." in tail[-1] else "bin"
            ext = ("".join(c for c in ext.lower() if c.isalnum())[:8]) or "bin"
            # 产物 stem 带属主段+唯一后缀（防覆盖），账本登记属主（原始 user id，
            # 与 serve 端比对口径同命名空间；U20 红1 根修）
            path = await persist_bytes(
                body, ext, self._artifactStem(str(filename or "browser-download")),
                owner_user_id=_currentRequestUserId(),
                session_id=_currentTurnSessionId(),
                kind="browser_download",
            )
            return BrowserResult(
                success=True,
                data={"file_path": path, "file_name": Path(path).name, "bytes": len(body), "status": status},
                url=current,
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def drag_role(
        self,
        source_role: str,
        target_role: str,
        source_name: Optional[str] = None,
        target_name: Optional[str] = None,
        generation: Optional[int] = None,
    ) -> BrowserResult:
        """按 role+name 定位拖拽（source 拖到 target 上）"""
        start_time = time.time()
        if not source_role or not str(source_role).strip():
            return BrowserResult(success=False, error="缺少 source_role（拖拽起点，来自快照）")
        if not target_role or not str(target_role).strip():
            return BrowserResult(success=False, error="缺少 target_role（拖拽落点，来自快照）")
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            source = self._page.get_by_role(str(source_role).strip(), **({"name": source_name} if source_name is not None else {}))
            target = self._page.get_by_role(str(target_role).strip(), **({"name": target_name} if target_name is not None else {}))
            await source.drag_to(target, timeout=10000)
            self._invalidateActiveTabFacts("drag_role")
            return BrowserResult(
                success=True,
                route="playwright_role",
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, route="playwright_role", error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def upload_files(
        self, role: str, paths: Optional[List[str]] = None, name: Optional[str] = None, generation: Optional[int] = None
    ) -> BrowserResult:
        """向文件输入元素上传本地文件（路径须存在）"""
        start_time = time.time()
        if not role or not str(role).strip():
            return BrowserResult(success=False, error="缺少 ARIA role（文件输入元素，来自快照）")
        file_paths = [str(p).strip() for p in (paths or []) if str(p).strip()]
        if not file_paths:
            return BrowserResult(success=False, error="缺少 paths（要上传的本地文件路径列表）")
        from pathlib import Path

        missing = [p for p in file_paths if not Path(p).exists()]
        if missing:
            return BrowserResult(success=False, error=f"文件不存在: {missing}")
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            locator = self._page.get_by_role(str(role).strip(), **({"name": name} if name is not None else {}))
            await locator.set_input_files(file_paths, timeout=10000)
            self._invalidateActiveTabFacts("upload_files")
            return BrowserResult(
                success=True,
                route="playwright_role",
                data={"uploaded": [Path(p).name for p in file_paths]},
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, route="playwright_role", error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def navigate(self, url: str, generation: Optional[int] = None) -> BrowserResult:
        start_time = time.time()
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            await self._page.goto(url, wait_until="networkidle")
            self._invalidateActiveTabFacts("navigate")
            return BrowserResult(
                success=True,
                url=url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def click(self, selector: str) -> BrowserResult:
        start_time = time.time()
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            await self._page.click(selector)
            self._invalidateActiveTabFacts("click")
            return BrowserResult(
                success=True,
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def type_text(self, selector: str, text: str) -> BrowserResult:
        start_time = time.time()
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            await self._page.fill(selector, text)
            self._invalidateActiveTabFacts("type_text")
            return BrowserResult(
                success=True,
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    _MAX_WAIT_MS = 30_000

    async def go_back(self, generation: Optional[int] = None) -> BrowserResult:
        start_time = time.time()
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            # 无历史判据用 **URL 是否变化**，不用 go_back 返回值——Playwright 对
            # data: URL 等无网络响应的导航即使成功也返回 None，按返回值判会
            # 把成功后退误报成"无历史"。
            before_url = self._page.url
            await self._page.go_back()
            if self._page.url == before_url:
                return BrowserResult(
                    success=False,
                    error="无后退历史（当前页已是本次会话的第一个页面）",
                    duration_ms=(time.time() - start_time) * 1000,
                    generation=self._active_generation(),
                )
            self._invalidateActiveTabFacts("go_back")
            return BrowserResult(
                success=True,
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def go_forward(self, generation: Optional[int] = None) -> BrowserResult:
        start_time = time.time()
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            before_url = self._page.url
            await self._page.go_forward()
            if self._page.url == before_url:
                return BrowserResult(
                    success=False,
                    error="无前进历史（当前页已是本次会话的最新页面）",
                    duration_ms=(time.time() - start_time) * 1000,
                    generation=self._active_generation(),
                )
            self._invalidateActiveTabFacts("go_forward")
            return BrowserResult(
                success=True,
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def reload_page(self, generation: Optional[int] = None) -> BrowserResult:
        start_time = time.time()
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            await self._page.reload(wait_until="load")
            self._invalidateActiveTabFacts("reload")
            return BrowserResult(
                success=True,
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def wait_for(
        self,
        ms: Optional[int] = None,
        selector: Optional[str] = None,
        state: Optional[str] = None,
        generation: Optional[int] = None,
    ) -> BrowserResult:
        start_time = time.time()
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            if ms is None and not selector and not state:
                return BrowserResult(
                    success=False,
                    error="等待条件至少给一个：ms / selector / state",
                    duration_ms=(time.time() - start_time) * 1000,
                    generation=self._active_generation(),
                )
            waited: List[str] = []
            timeout_ms = min(int(ms), self._MAX_WAIT_MS) if ms else None
            if timeout_ms is not None:
                await self._page.wait_for_timeout(timeout_ms)
                waited.append(f"{timeout_ms}ms")
            if selector:
                await self._page.wait_for_selector(selector, timeout=timeout_ms or self._MAX_WAIT_MS)
                waited.append(f"selector={selector}")
            if state:
                await self._page.wait_for_load_state(state)
                waited.append(f"state={state}")
            return BrowserResult(
                success=True,
                data={"waited": waited},
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def scroll_by(self, scroll_x: int = 0, scroll_y: int = 0, generation: Optional[int] = None) -> BrowserResult:
        start_time = time.time()
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            if not scroll_x and not scroll_y:
                return BrowserResult(
                    success=False,
                    error="滚动量至少给一个非零：scroll_x / scroll_y",
                    duration_ms=(time.time() - start_time) * 1000,
                    generation=self._active_generation(),
                )
            await self._page.mouse.wheel(int(scroll_x), int(scroll_y))
            position = await self._page.evaluate("() => ({x: window.scrollX, y: window.scrollY})")
            return BrowserResult(
                success=True,
                data=position,
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def press_key(self, key: str, delay: Optional[int] = None, generation: Optional[int] = None) -> BrowserResult:
        start_time = time.time()
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            key = str(key or "").strip()
            if not key:
                return BrowserResult(
                    success=False,
                    error="缺少 key 参数（如 Enter/Escape/ArrowDown/Control+a）",
                    duration_ms=(time.time() - start_time) * 1000,
                    generation=self._active_generation(),
                )
            await self._page.keyboard.press(key, delay=delay)
            self._invalidateActiveTabFacts("press_key")
            return BrowserResult(
                success=True,
                data={"key": key},
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)
