# -*- coding: utf-8 -*-
"""浏览器、社交内容与 agent reach 工具族。"""
from typing import Dict

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ["BrowserToolsMixin"]


class BrowserToolsMixin:
    async def _execute_browser_navigate(self, params: Dict) -> Dict:
        """浏览器导航到 URL"""
        url = str(params.get("url") or "").strip()
        if not url:
            return {"error": "缺少 URL 参数"}
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(await manager.browser_navigate(url))
            await self._emit_computer_event("browser_navigate", params, result)
            return result
        except Exception as e:
            logger.error("浏览器导航失败: %s", e)
            return {"error": f"浏览器导航失败: {str(e)}"}

    async def _execute_browser_click(self, params: Dict) -> Dict:
        """点击页面元素（CSS 选择器或可见文本）"""
        selector = str(params.get("selector") or "").strip()
        text = str(params.get("text") or "").strip()
        if not selector and not text:
            return {"error": "缺少 selector 或 text 参数"}
        target = selector or f"text={text}"
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(await manager.browser_click(target))
            await self._emit_computer_event("browser_click", params, result)
            return result
        except Exception as e:
            logger.error("浏览器点击失败: %s", e)
            return {"error": f"浏览器点击失败: {str(e)}"}

    async def _execute_browser_type(self, params: Dict) -> Dict:
        """向页面输入框填写文本"""
        selector = str(params.get("selector") or "").strip()
        text = params.get("text")
        if not selector:
            return {"error": "缺少 selector 参数"}
        if text is None or str(text) == "":
            return {"error": "缺少 text 参数"}
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(await manager.browser_type(selector, str(text)))
            await self._emit_computer_event("browser_type", params, result)
            return result
        except Exception as e:
            logger.error("浏览器输入失败: %s", e)
            return {"error": f"浏览器输入失败: {str(e)}"}

    async def _execute_browser_screenshot(self, params: Dict) -> Dict:
        """截取当前页面；完整截图走 computer_action 事件，不进 LLM 消息"""
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            raw = await manager.browser_screenshot()
            shot_b64 = getattr(raw, "screenshot", None)
            result = self._normalize_browser_result(raw)
            if result.get("success") and shot_b64:
                result.setdefault("format", "png")
            await self._emit_computer_event("browser_screenshot", params, result, screenshot_base64=shot_b64)
            return result
        except Exception as e:
            logger.error("浏览器截图失败: %s", e)
            return {"error": f"浏览器截图失败: {str(e)}"}

    async def _execute_browser_extract_text(self, params: Dict) -> Dict:
        """提取当前页面正文文本"""
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            raw = await manager.browser_extract_text()
            result = self._normalize_browser_result(raw)
            data = result.get("data")
            from neurova.computer_use.browser_manager import SNAPSHOT_CONTEXT_BUDGET

            if isinstance(data, str) and len(data) > SNAPSHOT_CONTEXT_BUDGET:
                # 正文不是树、无可折结构，仍按同一口径切（预算单源见 SNAPSHOT_CONTEXT_BUDGET）
                result["data"] = data[:SNAPSHOT_CONTEXT_BUDGET] + "…[已截断]"
                result["truncated"] = True
            await self._emit_computer_event("browser_extract_text", params, result)
            return result
        except Exception as e:
            logger.error("页面文本提取失败: %s", e)
            return {"error": f"页面文本提取失败: {str(e)}"}

    async def _execute_browser_dom_snapshot(self, params: Dict) -> Dict:
        """获取 aria 可访问性树快照（观察优先：先快照拿 role+name，再 role 定位交互）"""
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            generation = params.get("generation")
            result = self._normalize_browser_result(
                await manager.browser_dom_snapshot(
                    generation=int(generation) if generation is not None else None,
                    max_nodes=params.get("max_nodes"),
                    max_depth=params.get("max_depth"),
                )
            )
            data = result.get("data")
            from neurova.computer_use.browser_manager import (
                SNAPSHOT_CONTEXT_BUDGET,
                foldSnapshotTree,
            )

            # 两个后端的载荷形状不同（playwright=字符串，camofox=dict）——
            # 只认 str 会让 camofox 这条首选路由整条绕过字符预算
            if isinstance(data, str):
                inner, key = data, None
            elif isinstance(data, dict) and isinstance(data.get("snapshot"), str):
                inner, key = data["snapshot"], "snapshot"
            else:
                inner, key = None, None
            if inner is not None:
                fold = foldSnapshotTree(inner, SNAPSHOT_CONTEXT_BUDGET)
                if fold.didFold:
                    if key is None:
                        result["data"] = fold.text
                    else:
                        result["data"] = dict(data, **{key: fold.text})
                    result["truncated"] = True
                    # 规模三件：全树多大、共几项、藏了几项。只回布尔会让模型把
                    # "看到 50 条"读成"页面只有 50 条"。与正文 /folded 行同源。
                    result["dataCharsTotal"] = fold.charsTotal
                    result["actionableCandidates"] = fold.actionableTotal
                    result["foldedActionableCount"] = fold.hiddenCount
            await self._emit_computer_event("browser_dom_snapshot", params, result)
            return result
        except Exception as e:
            logger.error("页面快照失败: %s", e)
            return {"error": f"页面快照失败: {str(e)}"}

    async def _execute_browser_dom_read(self, params: Dict) -> Dict:
        """快照正文分片读取（browser_dom_read）：一次观察、按 chunk 续读，
        取代对超长 aria 树的硬截断（尾部不再丢失）。"""
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            session_id = params.get("session_id")
            offset = params.get("offset")
            chunk_size = params.get("chunk_size")
            result = self._normalize_browser_result(
                await manager.browser_dom_read(
                    session_id=str(session_id) if session_id else None,
                    offset=int(offset) if offset is not None else None,
                    chunk_size=int(chunk_size) if chunk_size else None,
                )
            )
            await self._emit_computer_event("browser_dom_read", params, result)
            return result
        except Exception as e:
            logger.error("快照分片读取失败: %s", e)
            return {"error": f"快照分片读取失败: {str(e)}"}

    async def _execute_browser_click_role(self, params: Dict) -> Dict:
        """按 ARIA role + accessible name 定位点击（从 dom_snapshot 的快照事实取参）"""
        role = str(params.get("role") or "").strip()
        name = params.get("name")
        generation = params.get("generation")
        if not role:
            return {"error": "缺少 role 参数（先调用 browser_dom_snapshot 从快照获取 role+name）"}
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_click_role(
                    role, str(name) if name is not None else None,
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_click_role", params, result)
            return result
        except Exception as e:
            logger.error("role 点击失败: %s", e)
            return {"error": f"role 点击失败: {str(e)}"}

    async def _execute_browser_fill_role(self, params: Dict) -> Dict:
        """按 ARIA role + accessible name 定位输入框填写"""
        role = str(params.get("role") or "").strip()
        name = params.get("name")
        text = params.get("text")
        generation = params.get("generation")
        if not role:
            return {"error": "缺少 role 参数（先调用 browser_dom_snapshot 从快照获取 role+name）"}
        if text is None:
            return {"error": "缺少 text 参数（空串表示清空输入框）"}
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_fill_role(
                    role, str(name) if name is not None else None, str(text),
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_fill_role", params, result)
            return result
        except Exception as e:
            logger.error("role 输入失败: %s", e)
            return {"error": f"role 输入失败: {str(e)}"}

    async def _execute_browser_click_ref(self, params: Dict) -> Dict:
        """按快照 `[eN]` 点击。编号来自最近一次 browser_dom_snapshot，跨代即失效。"""
        ref = str(params.get("ref") or "").strip()
        generation = params.get("generation")
        if not ref:
            return {"error": "缺少 ref 参数（先调用 browser_dom_snapshot，取快照行尾的 [eN] 编号）"}
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_click_ref(
                    ref, generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_click_ref", params, result)
            return result
        except Exception as e:
            logger.error("ref 点击失败: %s", e)
            return {"error": f"ref 点击失败: {str(e)}"}

    async def _execute_browser_fill_ref(self, params: Dict) -> Dict:
        """按快照 `[eN]` 输入文本（空串清空）。失效与自证语义同 browser_click_ref。"""
        ref = str(params.get("ref") or "").strip()
        text = params.get("text")
        generation = params.get("generation")
        if not ref:
            return {"error": "缺少 ref 参数（先调用 browser_dom_snapshot，取快照行尾的 [eN] 编号）"}
        if text is None:
            return {"error": "缺少 text 参数（空串表示清空输入框）"}
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_fill_ref(
                    ref, str(text),
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_fill_ref", params, result)
            return result
        except Exception as e:
            logger.error("ref 输入失败: %s", e)
            return {"error": f"ref 输入失败: {str(e)}"}

    async def _execute_browser_tab_open(self, params: Dict) -> Dict:
        """新开标签页并激活（可顺带导航到 URL）"""
        url = str(params.get("url") or "").strip() or None
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(await manager.browser_open_target(url))
            await self._emit_computer_event("browser_tab_open", params, result)
            return result
        except Exception as e:
            logger.error("新开标签页失败: %s", e)
            return {"error": f"新开标签页失败: {str(e)}"}

    async def _execute_browser_tab_list(self, params: Dict) -> Dict:
        """列出全部标签页（target_id/URL/活动标记/generation）"""
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(await manager.browser_list_targets())
            await self._emit_computer_event("browser_tab_list", params, result)
            return result
        except Exception as e:
            logger.error("列出标签页失败: %s", e)
            return {"error": f"列出标签页失败: {str(e)}"}

    async def _execute_browser_tab_switch(self, params: Dict) -> Dict:
        """切换活动标签页（此后 browser_* 作用于新活动页）"""
        target_id = str(params.get("target_id") or "").strip()
        if not target_id:
            return {"error": "缺少 target_id 参数（先调用 browser_tab_list 获取）"}
        generation = params.get("generation")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_switch_target(
                    target_id,
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_tab_switch", params, result)
            return result
        except Exception as e:
            logger.error("切换标签页失败: %s", e)
            return {"error": f"切换标签页失败: {str(e)}"}

    async def _execute_browser_tab_close(self, params: Dict) -> Dict:
        """关闭指定标签页（关闭活动页时自动回落到剩余第一个标签页）"""
        target_id = str(params.get("target_id") or "").strip()
        if not target_id:
            return {"error": "缺少 target_id 参数（先调用 browser_tab_list 获取）"}
        generation = params.get("generation")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_close_target(
                    target_id,
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_tab_close", params, result)
            return result
        except Exception as e:
            logger.error("关闭标签页失败: %s", e)
            return {"error": f"关闭标签页失败: {str(e)}"}

    async def _execute_browser_eval(self, params: Dict) -> Dict:
        """在当前页面上下文执行 JavaScript（快照协议的逃逸舱）"""
        script = str(params.get("script") or "").strip()
        if not script:
            return {"error": "缺少 script 参数"}
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(await manager.browser_execute_js(script))
            await self._emit_computer_event("browser_eval", params, result)
            return result
        except Exception as e:
            logger.error("页面脚本执行失败: %s", e)
            return {"error": f"页面脚本执行失败: {str(e)}"}

    async def _execute_browser_back(self, params: Dict) -> Dict:
        """浏览器后退（无历史时诚实报错）"""
        generation = params.get("generation")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_back(
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_back", params, result)
            return result
        except Exception as e:
            logger.error("浏览器后退失败: %s", e)
            return {"error": f"浏览器后退失败: {str(e)}"}

    async def _execute_browser_forward(self, params: Dict) -> Dict:
        """浏览器前进（无历史时诚实报错）"""
        generation = params.get("generation")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_forward(
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_forward", params, result)
            return result
        except Exception as e:
            logger.error("浏览器前进失败: %s", e)
            return {"error": f"浏览器前进失败: {str(e)}"}

    async def _execute_browser_reload(self, params: Dict) -> Dict:
        """刷新当前活动页"""
        generation = params.get("generation")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_reload(
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_reload", params, result)
            return result
        except Exception as e:
            logger.error("页面刷新失败: %s", e)
            return {"error": f"页面刷新失败: {str(e)}"}

    async def _execute_browser_wait(self, params: Dict) -> Dict:
        """等待页面条件（ms/selector/state 至少一项）"""
        ms = params.get("ms")
        selector = str(params.get("selector") or "").strip() or None
        state = str(params.get("state") or "").strip() or None
        generation = params.get("generation")
        if ms is None and not selector and not state:
            return {"error": "等待条件至少给一个：ms / selector / state"}
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_wait(
                    ms=int(ms) if ms is not None else None,
                    selector=selector,
                    state=state,
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_wait", params, result)
            return result
        except Exception as e:
            logger.error("页面等待失败: %s", e)
            return {"error": f"页面等待失败: {str(e)}"}

    async def _execute_browser_scroll(self, params: Dict) -> Dict:
        """按像素相对滚动当前页"""
        scroll_x = int(params.get("scroll_x") or 0)
        scroll_y = int(params.get("scroll_y") or 0)
        generation = params.get("generation")
        if not scroll_x and not scroll_y:
            return {"error": "滚动量至少给一个非零：scroll_x / scroll_y"}
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_scroll(
                    scroll_x=scroll_x,
                    scroll_y=scroll_y,
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_scroll", params, result)
            return result
        except Exception as e:
            logger.error("页面滚动失败: %s", e)
            return {"error": f"页面滚动失败: {str(e)}"}

    async def _execute_browser_press(self, params: Dict) -> Dict:
        """向当前页派发单个按键"""
        key = str(params.get("key") or "").strip()
        if not key:
            return {"error": "缺少 key 参数（如 Enter/Escape/ArrowDown/Control+a）"}
        delay = params.get("delay")
        generation = params.get("generation")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_press(
                    key,
                    delay=int(delay) if delay is not None else None,
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_press", params, result)
            return result
        except Exception as e:
            logger.error("按键派发失败: %s", e)
            return {"error": f"按键派发失败: {str(e)}"}

    async def _execute_browser_hover(self, params: Dict) -> Dict:
        """按 role+name 悬停元素（触发菜单/提示类交互）"""
        role = str(params.get("role") or "").strip()
        if not role:
            return {"error": "缺少 role 参数（来自 browser_dom_snapshot 快照）"}
        name = params.get("name")
        generation = params.get("generation")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_hover(
                    role,
                    name=name,
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_hover", params, result)
            return result
        except Exception as e:
            logger.error("悬停失败: %s", e)
            return {"error": f"悬停失败: {str(e)}"}

    async def _execute_browser_select(self, params: Dict) -> Dict:
        """按 role+name 选中下拉选项"""
        role = str(params.get("role") or "").strip()
        values = params.get("values")
        if not role:
            return {"error": "缺少 role 参数（来自 browser_dom_snapshot 快照）"}
        if not isinstance(values, list) or not [v for v in values if str(v).strip()]:
            return {"error": "缺少 values（要选中的 option 值/标签列表）"}
        name = params.get("name")
        generation = params.get("generation")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_select(
                    role,
                    [str(v) for v in values],
                    name=name,
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_select", params, result)
            return result
        except Exception as e:
            logger.error("下拉选择失败: %s", e)
            return {"error": f"下拉选择失败: {str(e)}"}

    async def _execute_browser_check(self, params: Dict) -> Dict:
        """按 role+name 勾选/取消勾选"""
        role = str(params.get("role") or "").strip()
        checked = params.get("checked")
        if not role:
            return {"error": "缺少 role 参数（来自 browser_dom_snapshot 快照）"}
        if checked is None:
            return {"error": "缺少 checked 参数（true=勾选，false=取消勾选）"}
        name = params.get("name")
        generation = params.get("generation")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_check(
                    role,
                    bool(checked),
                    name=name,
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_check", params, result)
            return result
        except Exception as e:
            logger.error("勾选失败: %s", e)
            return {"error": f"勾选失败: {str(e)}"}

    async def _execute_browser_cookies(self, params: Dict) -> Dict:
        """Cookie 读/写/清（BrowserContext 级，跨 tab 生效）"""
        action = str(params.get("action") or "").strip().lower()
        if action not in ("get", "set", "clear"):
            return {"error": "action 必须是 get/set/clear"}
        generation = params.get("generation")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_cookies(
                    action=action,
                    name=params.get("name"),
                    value=params.get("value"),
                    url=params.get("url"),
                    domain=params.get("domain"),
                    path=params.get("path"),
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_cookies", params, result)
            return result
        except Exception as e:
            logger.error("Cookie 操作失败: %s", e)
            return {"error": f"Cookie 操作失败: {str(e)}"}

    async def _execute_browser_storage(self, params: Dict) -> Dict:
        """localStorage/sessionStorage 读/写/删/清"""
        kind = str(params.get("kind") or "").strip().lower()
        action = str(params.get("action") or "").strip().lower()
        if kind not in ("local", "session"):
            return {"error": "kind 必须是 local/session"}
        if action not in ("get", "set", "remove", "clear"):
            return {"error": "action 必须是 get/set/remove/clear"}
        generation = params.get("generation")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_storage(
                    kind=kind,
                    action=action,
                    key=params.get("key"),
                    value=params.get("value"),
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_storage", params, result)
            return result
        except Exception as e:
            logger.error("页面存储操作失败: %s", e)
            return {"error": f"页面存储操作失败: {str(e)}"}

    async def _execute_browser_console(self, params: Dict) -> Dict:
        """读取会话内 console/pageerror 环形缓冲"""
        limit = params.get("limit")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_console(int(limit) if limit is not None else 50)
            )
            await self._emit_computer_event("browser_console", params, result)
            return result
        except Exception as e:
            logger.error("控制台读取失败: %s", e)
            return {"error": f"控制台读取失败: {str(e)}"}

    async def _execute_browser_download(self, params: Dict) -> Dict:
        """拉取 URL 字节落产物目录（二进制保真）"""
        url = str(params.get("url") or "").strip()
        if not url:
            return {"error": "缺少 url 参数"}
        filename = params.get("filename")
        generation = params.get("generation")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_download(
                    url,
                    filename=str(filename) if filename else None,
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_download", params, result)
            return result
        except Exception as e:
            logger.error("文件下载失败: %s", e)
            return {"error": f"文件下载失败: {str(e)}"}

    async def _execute_browser_pdf(self, params: Dict) -> Dict:
        """打印当前页为 PDF（落产物目录）"""
        generation = params.get("generation")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_pdf(
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_pdf", params, result)
            return result
        except Exception as e:
            logger.error("页面转 PDF 失败: %s", e)
            return {"error": f"页面转 PDF 失败: {str(e)}"}

    async def _execute_browser_drag(self, params: Dict) -> Dict:
        """按 role+name 拖拽（source→target）"""
        source_role = str(params.get("source_role") or "").strip()
        target_role = str(params.get("target_role") or "").strip()
        if not source_role:
            return {"error": "缺少 source_role 参数（拖拽起点，来自快照）"}
        if not target_role:
            return {"error": "缺少 target_role 参数（拖拽落点，来自快照）"}
        generation = params.get("generation")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_drag(
                    source_role,
                    target_role,
                    source_name=params.get("source_name"),
                    target_name=params.get("target_name"),
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_drag", params, result)
            return result
        except Exception as e:
            logger.error("拖拽失败: %s", e)
            return {"error": f"拖拽失败: {str(e)}"}

    async def _execute_browser_upload(self, params: Dict) -> Dict:
        """向文件输入元素上传本地文件"""
        role = str(params.get("role") or "").strip()
        paths = params.get("paths")
        if not role:
            return {"error": "缺少 role 参数（文件输入元素，来自快照）"}
        if not isinstance(paths, list) or not [p for p in paths if str(p).strip()]:
            return {"error": "缺少 paths（要上传的本地文件路径列表）"}
        from pathlib import Path

        from neurova.security.tool_guard import FilePathGuardian
        from neurova.skills.sandbox_root import resolveWorkspaceRoot

        # 上传边界（审计 C3 / F-04）：逐路径锚定 agent 工作区并做 containment，
        # 拒绝工作区外文件与工作区内的凭据文件；相对路径按工作区解析后传给后端。
        from neurova.core.safe_paths import isPathWithin, resolvePathForBoundary

        workspace = resolvePathForBoundary(resolveWorkspaceRoot(getattr(self, "_agent", None)))
        guardian = FilePathGuardian()
        resolvedPaths = []
        for raw in paths:
            text = str(raw).strip()
            if not text:
                continue
            rawPath = Path(text)
            candidate = resolvePathForBoundary(
                text if rawPath.is_absolute() else str(Path(workspace) / text)
            )
            if not candidate or not isPathWithin(candidate, workspace):
                return {
                    "success": False,
                    "error": (
                        f"路径越界: '{text}' 不在 agent 工作区 {workspace} 内"
                        "（browser_upload 只允许上传工作区内文件）"
                    ),
                }
            if not Path(candidate).is_file():
                return {"success": False, "error": f"文件不存在: {text}"}
            sensitive = guardian._match_sensitive_component(candidate)
            if sensitive:
                return {"success": False, "error": f"拒绝上传敏感文件（{sensitive}）: {text}"}
            resolvedPaths.append(candidate)
        name = params.get("name")
        generation = params.get("generation")
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(
                await manager.browser_upload(
                    role,
                    resolvedPaths,
                    name=name,
                    generation=int(generation) if generation is not None else None,
                )
            )
            await self._emit_computer_event("browser_upload", params, result)
            return result
        except Exception as e:
            logger.error("文件上传失败: %s", e)
            return {"error": f"文件上传失败: {str(e)}"}

    async def _execute_browser_install(self, params: Dict) -> Dict:
        """安装浏览器内核并重探（环境变更动作——调用前模型须先征得用户同意）"""
        browser = str(params.get("browser") or "chromium").strip().lower()
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = self._normalize_browser_result(await manager.browser_install(browser))
            await self._emit_computer_event("browser_install", params, result)
            return result
        except Exception as e:
            logger.error("浏览器内核安装失败: %s", e)
            return {"error": f"浏览器内核安装失败: {str(e)}"}

    async def _execute_youtube_transcript(self, params: Dict) -> Dict:
        return await self._web_reach_call("youtube_transcript", params)

    async def _execute_browser_read(self, params: Dict) -> Dict:
        return await self._web_reach_call("browser_read", params)

    async def _execute_bilibili_search(self, params: Dict) -> Dict:
        return await self._web_reach_call("bilibili_search", params)

    async def _execute_rss_read(self, params: Dict) -> Dict:
        return await self._web_reach_call("rss_read", params)

    async def _execute_v2ex_hot(self, params: Dict) -> Dict:
        return await self._web_reach_call("v2ex_hot", params)

    async def _execute_social_search(self, params: Dict) -> Dict:
        return await self._web_reach_call("social_search", params)

    async def _execute_agent_reach(self, params: Dict) -> Dict:
        """agent-reach CLI 直达：渠道发现 / 链接读取 / 渠道动作（跨平台内容面）。

        未安装 CLI 时桥接返回诚实安装指引（not_installed 形态）；登录态与
        接入引导由上游错误码（NEED_SETUP/NEED_LOGIN）映射，本层不二次猜测。
        """
        import asyncio as _asyncio

        params = params or {}
        try:
            from neurova.web_reach import agent_reach_cli

            mode = str(params.get("mode") or "").strip()
            if mode == "channels":
                return await _asyncio.to_thread(agent_reach_cli.runChannels)
            if mode == "read":
                url = str(params.get("url") or "").strip()
                if not url:
                    return {"success": False, "error": "缺少 url 参数（mode=read 需完整链接）"}
                return await _asyncio.to_thread(agent_reach_cli.runRead, url)
            if mode == "action":
                channel = str(params.get("channel") or "").strip()
                action = str(params.get("action") or "").strip()
                if not channel or not action:
                    return {
                        "success": False,
                        "error": "mode=action 需要 channel 与 action（先用 mode=channels 查渠道语法）",
                    }
                target = params.get("target")
                limit = params.get("limit")
                extraArgs = params.get("extra_args")
                try:
                    limitVal = int(limit) if limit is not None else None
                except (TypeError, ValueError):
                    return {"success": False, "error": f"limit 需为整数（收到 {limit!r}）"}
                return await _asyncio.to_thread(
                    agent_reach_cli.runChannelAction,
                    channel,
                    action,
                    str(target).strip() if target else None,
                    limitVal,
                    [str(flag) for flag in extraArgs] if extraArgs else None,
                )
            return {"success": False, "error": f"未知 mode: {mode}（可选 channels/read/action）"}
        except Exception as e:  # noqa: BLE001 - 工具层兜底，失败以诚实形态上抛
            logger.error("agent_reach 工具执行失败: %s", e)
            return {"success": False, "error": f"agent_reach 执行失败: {e}"}
