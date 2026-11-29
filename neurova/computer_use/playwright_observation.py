# -*- coding: utf-8 -*-
"""Playwright DOM/ref 观察、页面状态读取与页面内容采集。"""

import base64
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from neurova.computer_use.browser_contract import (
    EMPTY_SNAPSHOT_ERROR, NO_ACTIVE_TAB_ERROR, BrowserResult,
)
from neurova.computer_use.browser_snapshot import (
    RefTarget, _accessibleName, _ariaRoleToken, annotateSnapshotRefs,
    applySnapshotBudget,
)

if TYPE_CHECKING:
    from neurova.computer_use.playwright_session import PlaywrightSessionMixin


class PlaywrightObservationMixin:
    """Playwright 观察面实现；会话能力由 session mixin 提供。"""

    @property
    def capabilities(self) -> Dict[str, bool]:
        return {"aria_snapshot": True, "role_locator": True, "pixel_screenshot": True}

    async def dom_snapshot(
        self,
        generation: Optional[int] = None,
        max_nodes: Optional[int] = None,
        max_depth: Optional[int] = None,
    ) -> BrowserResult:
        """aria 可访问性树快照 —— 结构化观察，代替原始 HTML（省 token、可精确引用）。

        max_nodes/max_depth：观察预算（R1-5），超限裁剪并**如实回传裁掉了多少**
        （`truncated`/`hiddenNodes`/`hiddenActionable`，两后端同一承载）。
        不传预算则不裁剪（无默认值），整棵树受工具结果字符预算约束——那一路的上报
        口径见 `foldSnapshotTree`。

        返回前给可交互行编上 `[eN]` 并把 ref 表按 tab 存下（T-08）：编号在**预算裁剪之后**
        做，保证"模型看到的行"与"它手里的 ref"是同一批，不会拿着被裁掉的号来点。
        """
        start_time = time.time()
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            tree = await self._page.locator("html").aria_snapshot()
            if not (tree or "").strip():
                # 空正文是"没拿到事实"，不是"页面上什么都没有"——两者必须可分诊
                return BrowserResult(
                    success=False,
                    error=EMPTY_SNAPSHOT_ERROR,
                    duration_ms=(time.time() - start_time) * 1000,
                    generation=self._active_generation(),
                )
            budget = applySnapshotBudget(tree, max_nodes, max_depth)
            text, refs = annotateSnapshotRefs(budget.text)
            tab = self._tabs.get(self._active_target_id)
            if tab is not None:
                tab["refs"] = {r.ref: r for r in refs}
            return BrowserResult(
                success=True,
                data=text,
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
                generation=self._active_generation(),
                truncated=budget.truncated,
                hiddenNodes=budget.hiddenNodes,
                hiddenActionable=budget.hiddenActionable,
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    def _resolveRefTarget(self, ref: str) -> Tuple[Optional[RefTarget], Optional[str]]:
        """把 ref 解成 (role, name, 同名序号)；解不出时给可分诊的原因，不猜。"""
        if not self._page:
            return None, NO_ACTIVE_TAB_ERROR
        tab = self._tabs.get(self._active_target_id) or {}
        table = tab.get("refs") or {}
        target = table.get(str(ref))
        if target is None:
            return None, (
                f"ref-not-found: {ref} 不在本代快照的 {len(table)} 个 ref 里"
                "（页面已变化或从未快照）——请先 browser_dom_snapshot 再按新编号操作"
            )
        return target, None

    def _refLocator(self, page, target: RefTarget):
        kwargs = {"name": target.name} if target.name is not None else {}
        return page.get_by_role(target.role, **kwargs).nth(target.occurrence)

    async def _verifyRefTarget(self, page, target: RefTarget) -> Optional[str]:
        """自证：解到的元素用自己的子树 aria_snapshot 回读，role+name 对不上就拒。

        这是自编号方案唯一的护栏。无障碍树序与 DOM 序在绝大多数页面一致，但**没有规范
        保证**；一旦错位，`nth(k)` 会指着另一个元素"成功"完成动作——那是点错了还报成功，
        比拒绝坏得多。宁可让模型重新快照一次。
        """
        try:
            probe = await self._refLocator(page, target).aria_snapshot()
        except Exception as e:  # noqa: BLE001 - 解不到元素也是自证失败
            return (
                f"ref-mismatch: {target.ref} 解不到本代快照里记的 "
                f"{target.role}「{target.name or '（无名）'}」（{e}）"
                "——页面结构已变，请重新 browser_dom_snapshot"
            )
        first = next((ln for ln in (probe or "").splitlines() if ln.strip()), "")
        gotRole, gotName = _ariaRoleToken(first), (_accessibleName(first) or None)
        if gotRole != target.role or gotName != target.name:
            return (
                f"ref-mismatch: {target.ref} 记的是 {target.role}「{target.name or '（无名）'}」，"
                f"解到的却是 {gotRole or '（解出空行）'}「{gotName or '（无名）'}」"
                "——无障碍树序与 DOM 序不一致，已拒绝且未发出任何动作；"
                "请重新 browser_dom_snapshot 后用 role+name 定位"
            )
        return None

    _STORAGE_JS = """
([kind, action, key, value]) => {
  const store = kind === 'session' ? sessionStorage : localStorage;
  if (action === 'get') {
    if (key) return { [key]: store.getItem(key) };
    const out = {};
    for (let i = 0; i < store.length; i++) { const k = store.key(i); out[k] = store.getItem(k); }
    return out;
  }
  if (action === 'set') { store.setItem(key, value); return { [key]: store.getItem(key) }; }
  if (action === 'remove') { store.removeItem(key); return { removed: key }; }
  if (action === 'clear') { store.clear(); return { cleared: true }; }
  return { error: 'unknown action' };
}
"""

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
        """Cookie 读/写/清（走**当前属主的** BrowserContext，跨 tab 生效；登录态管理基础面）"""
        start_time = time.time()
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            ctx = await self._contextForOwner()
            action = str(action or "get").strip().lower()
            if action == "get":
                data = await (ctx.cookies(url) if url else ctx.cookies())
                return BrowserResult(
                    success=True, data=data, url=self._page.url if self._page else "",
                    duration_ms=(time.time() - start_time) * 1000, generation=self._active_generation(),
                )
            if action == "set":
                if not name or value is None:
                    return BrowserResult(
                        success=False, error="set 需要 name 与 value（value 可为空串）",
                        duration_ms=(time.time() - start_time) * 1000,
                    )
                spec: Dict[str, Any] = {"name": name, "value": value}
                if url:
                    spec["url"] = url
                if domain:
                    spec["domain"] = domain
                if path:
                    spec["path"] = path
                await ctx.add_cookies([spec])
                return BrowserResult(
                    success=True, data={"set": name}, url=self._page.url if self._page else "",
                    duration_ms=(time.time() - start_time) * 1000, generation=self._active_generation(),
                )
            if action == "clear":
                await ctx.clear_cookies()
                return BrowserResult(
                    success=True, data={"cleared": True}, url=self._page.url if self._page else "",
                    duration_ms=(time.time() - start_time) * 1000, generation=self._active_generation(),
                )
            return BrowserResult(
                success=False, error=f"未知 action: {action}（可选 get/set/clear）",
                duration_ms=(time.time() - start_time) * 1000,
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def storage(
        self,
        kind: str = "local",
        action: str = "get",
        key: Optional[str] = None,
        value: Optional[str] = None,
        generation: Optional[int] = None,
    ) -> BrowserResult:
        """localStorage/sessionStorage 读/写/删/清（页面内同步执行）"""
        start_time = time.time()
        stale = self._check_active_generation(generation)
        if stale:
            return stale
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            kind = str(kind or "local").strip().lower()
            action = str(action or "get").strip().lower()
            if kind not in ("local", "session"):
                return BrowserResult(
                    success=False, error=f"未知 kind: {kind}（可选 local/session）",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            if action not in ("get", "set", "remove", "clear"):
                return BrowserResult(
                    success=False, error=f"未知 action: {action}（可选 get/set/remove/clear）",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            if action == "set" and (not key or value is None):
                return BrowserResult(
                    success=False, error="set 需要 key 与 value（value 可为空串）",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            if action == "remove" and not key:
                return BrowserResult(
                    success=False, error="remove 需要 key",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            data = await self._page.evaluate(self._STORAGE_JS, [kind, action, key, value])
            if action in ("set", "remove", "clear"):
                # 写操作改页面态，快照事实随之失效
                self._invalidateActiveTabFacts(f"storage_{action}")
            return BrowserResult(
                success=True, data=data, url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000, generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def console_messages(self, limit: int = 50) -> BrowserResult:
        """读取会话内 console/pageerror 环形缓冲（最近 limit 条）"""
        start_time = time.time()
        try:
            bounded = max(1, min(int(limit or 50), 200))
            data = list(self._consoleLog)[-bounded:]
            return BrowserResult(
                success=True, data=data, url=self._page.url if self._page else "",
                duration_ms=(time.time() - start_time) * 1000, generation=self._active_generation(),
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def screenshot(self) -> BrowserResult:
        start_time = time.time()
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            screenshot_bytes = await self._page.screenshot()
            return BrowserResult(
                success=True,
                screenshot=base64.b64encode(screenshot_bytes).decode(),
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def extract_text(self) -> BrowserResult:
        start_time = time.time()
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            text = await self._page.evaluate("() => document.body.innerText")
            return BrowserResult(
                success=True,
                data=text,
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def extract_links(self) -> BrowserResult:
        start_time = time.time()
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            links = await self._page.evaluate("""
                () => Array.from(document.querySelectorAll('a[href]')).map(a => ({text: a.innerText, href: a.href}))
            """)
            return BrowserResult(
                success=True,
                data=links,
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def execute_js(self, script: str) -> BrowserResult:
        start_time = time.time()
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            result = await self._page.evaluate(script)
            return BrowserResult(
                success=True,
                data=result,
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)

    async def snapshot(self) -> BrowserResult:
        start_time = time.time()
        try:
            if not self._page:
                raise RuntimeError(NO_ACTIVE_TAB_ERROR)
            content = await self._page.content()
            return BrowserResult(
                success=True,
                data=content[:10000] + "..." if len(content) > 10000 else content,
                url=self._page.url,
                title=await self._page.title(),
                duration_ms=(time.time() - start_time) * 1000,
            )
        except Exception as e:
            return BrowserResult(success=False, error=str(e), duration_ms=(time.time() - start_time) * 1000)
