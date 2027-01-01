# -*- coding: utf-8 -*-
"""屏幕 OCR 定位与验证/重试工具族（P0-1/P0-2，QuickDesk 对照批）。

- OCR 文本族：read_text / find_element / click_text / wait_text / assert_text_present；
- 验证重试：verify（文本/窗口/元素条件轮询）/ retry_alternative（封闭点击策略逐个试+验证）。

引擎复用 knowledge.ocr_engines（rapidocr 缺省，bbox 由 recognize_blocks 提供）；
坐标是截图像素，点击走 actions.click_screenshot_point（DPI/多屏链与 computer_click 同源）。
retry 的 attempts 刻意收成**封闭点击集合**（click_text/click/click_element），
不开放任意工具递归：避免在一个工具里重入治理/审批造成权限放大。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

from neurova.computer_use import screen_ocr
from neurova.core.logger import get_logger
from neurova.tool_layers.computer_tools import ACTION_REFRESH_NOTE

logger = get_logger(__name__)

_VERIFY_TYPES = frozenset({
    "text_present",
    "text_absent",
    "text_present_exact",
    "window_title_contains",
    "window_title_equals",
    "element_present",
})
_RETRY_ATTEMPT_TOOLS = frozenset({
    "computer_click_text",
    "computer_click",
    "computer_click_element",
})
_READ_TEXT_MAX_BLOCKS = 300
_VERIFY_TIMEOUT_MAX_MS = 25_000
_RETRY_MAX_ATTEMPTS = 8


class ComputerOcrToolsMixin:
    # ── OCR 基础 ─────────────────────────────────────

    async def _ocrFrame(self, region: Any = None) -> Dict[str, Any]:
        """截图 + OCR 一帧（远程会话绑定走来宾画面；region=截图像素区域）。

        region 非空时按虚拟屏截图像素裁剪，OCR 结果 bbox 回加 region 偏移，
        统一为截图像素绝对坐标（与 computer_click 输入同一空间）。
        """
        from neurova.computer_use import get_computer_use_manager
        from neurova.computer_use.region import offsetRegionFrame

        manager = get_computer_use_manager()
        if region is None:
            png = await asyncio.to_thread(manager.screenshot)
        else:
            png = await asyncio.to_thread(
                manager.screenshot, region=region, all_screens=True
            )
        frame = await asyncio.to_thread(screen_ocr.recognizeScreen, png)
        return offsetRegionFrame(frame, region) if region is not None else frame

    @staticmethod
    def _parseRegionParam(params: Dict) -> tuple:
        """工具入参 region → ((x,y,w,h)|None, 错误文案)。"""
        from neurova.computer_use.region import parseRegion

        return parseRegion(params.get("region"))

    def _ocrErrorResult(self, exc: screen_ocr.ScreenOcrError) -> Dict[str, Any]:
        return {"success": False, "error": str(exc), "code": exc.code}

    @staticmethod
    def _matchTextBlocks(
        blocks: List[Dict[str, Any]], text: str, exact: Any, ignore_case: Any,
    ) -> List[Dict[str, Any]]:
        return screen_ocr.findText(
            blocks,
            text,
            exact=bool(exact),
            ignore_case=bool(ignore_case),
            limit=10,
        )

    # ── OCR 观察 ─────────────────────────────────────

    async def _execute_computer_read_text(self, params: Dict) -> Dict:
        """读取屏幕文本块（文本/bbox/置信度/阅读顺序）。"""
        region, regionError = self._parseRegionParam(params)
        if regionError:
            result = {"success": False, "error": regionError, "code": "missing_params"}
            await self._emit_computer_event("computer_read_text", params, result)
            return result
        try:
            frame = await self._ocrFrame(region)
        except screen_ocr.ScreenOcrError as exc:
            result = self._ocrErrorResult(exc)
            await self._emit_computer_event("computer_read_text", params, result)
            return result
        blocks = list(frame.get("blocks") or [])
        truncated = len(blocks) > _READ_TEXT_MAX_BLOCKS
        blocks = blocks[:_READ_TEXT_MAX_BLOCKS]
        result = {
            "success": True,
            "engine": frame.get("engine"),
            "text": frame.get("text") or "",
            "blocks": blocks,
            "block_count": len(frame.get("blocks") or []),
            "confidence": frame.get("confidence"),
            "truncated": truncated,
            "width": frame.get("width"),
            "height": frame.get("height"),
        }
        if frame.get("region"):
            result["region"] = frame["region"]
            result["space"] = frame.get("space")
        await self._emit_computer_event("computer_read_text", params, result)
        return result

    async def _execute_computer_find_element(self, params: Dict) -> Dict:
        """按可见文本查找 OCR 块（不点击）。"""
        text = str(params.get("text") or "").strip()
        if not text:
            return {"success": False, "error": "缺少 text", "code": "missing_params"}
        region, regionError = self._parseRegionParam(params)
        if regionError:
            result = {"success": False, "error": regionError, "code": "missing_params"}
            await self._emit_computer_event("computer_find_element", params, result)
            return result
        try:
            frame = await self._ocrFrame(region)
        except screen_ocr.ScreenOcrError as exc:
            result = self._ocrErrorResult(exc)
            await self._emit_computer_event("computer_find_element", params, result)
            return result
        matches = self._matchTextBlocks(
            frame.get("blocks") or [], text,
            params.get("exact"), params.get("ignore_case"),
        )
        limit = max(1, int(params.get("limit") or 5))
        matches = matches[:limit]
        result = {
            "success": True,
            "engine": frame.get("engine"),
            "text": text,
            "count": len(matches),
            "matches": matches,
            "present": bool(matches),
        }
        if frame.get("region"):
            result["region"] = frame["region"]
            result["space"] = frame.get("space")
        await self._emit_computer_event("computer_find_element", params, result)
        return result

    async def _execute_computer_assert_text_present(self, params: Dict) -> Dict:
        """立即断言文本出现在屏幕上（不轮询）。"""
        text = str(params.get("text") or "").strip()
        if not text:
            return {"success": False, "error": "缺少 text", "code": "missing_params"}
        region, regionError = self._parseRegionParam(params)
        if regionError:
            result = {"success": False, "error": regionError, "code": "missing_params"}
            await self._emit_computer_event("computer_assert_text_present", params, result)
            return result
        try:
            frame = await self._ocrFrame(region)
        except screen_ocr.ScreenOcrError as exc:
            result = self._ocrErrorResult(exc)
            await self._emit_computer_event("computer_assert_text_present", params, result)
            return result
        matches = self._matchTextBlocks(
            frame.get("blocks") or [], text,
            params.get("exact"), params.get("ignore_case"),
        )
        result = {
            "success": True,
            "engine": frame.get("engine"),
            "text": text,
            "present": bool(matches),
            "match": matches[0] if matches else None,
        }
        if frame.get("region"):
            result["region"] = frame["region"]
            result["space"] = frame.get("space")
        await self._emit_computer_event("computer_assert_text_present", params, result)
        return result

    async def _execute_computer_wait_text(self, params: Dict) -> Dict:
        """轮询 OCR 直到文本出现/消失（观察类，不做像素差分）。"""
        text = str(params.get("text") or "").strip()
        if not text:
            return {"success": False, "error": "缺少 text", "code": "missing_params"}
        expect = str(params.get("expect") or "present").strip().lower()
        if expect not in ("present", "absent"):
            return {"success": False, "error": f"expect 越界: {expect!r}（present/absent）",
                    "code": "missing_params"}
        region, regionError = self._parseRegionParam(params)
        if regionError:
            result = {"success": False, "error": regionError, "code": "missing_params"}
            await self._emit_computer_event("computer_wait_text", params, result)
            return result
        timeout_ms = min(max(
            int(params["timeout_ms"]) if params.get("timeout_ms") is not None else 5000,
            0,
        ), _VERIFY_TIMEOUT_MAX_MS)
        poll_ms = max(
            int(params["poll_interval_ms"]) if params.get("poll_interval_ms") is not None else 300,
            100,
        )
        startedAt = time.monotonic()
        lastMatches: List[Dict[str, Any]] = []
        engine = None
        from neurova.computer_use.wait_backoff import initialPollMs, nextPollMs

        nextSleepMs = initialPollMs(poll_ms)
        while True:
            try:
                frame = await self._ocrFrame(region)
            except screen_ocr.ScreenOcrError as exc:
                result = self._ocrErrorResult(exc)
                await self._emit_computer_event("computer_wait_text", params, result)
                return result
            engine = frame.get("engine")
            lastMatches = self._matchTextBlocks(
                frame.get("blocks") or [], text,
                params.get("exact"), params.get("ignore_case"),
            )
            present = bool(lastMatches)
            if (expect == "present" and present) or (expect == "absent" and not present):
                result = {
                    "success": True,
                    "engine": engine,
                    "text": text,
                    "expect": expect,
                    "matched": True,
                    "present": present,
                    "match": lastMatches[0] if lastMatches else None,
                    "waited_ms": int((time.monotonic() - startedAt) * 1000),
                }
                if frame.get("region"):
                    result["region"] = frame["region"]
                    result["space"] = frame.get("space")
                await self._emit_computer_event("computer_wait_text", params, result)
                return result
            elapsedMs = (time.monotonic() - startedAt) * 1000.0
            if elapsedMs >= timeout_ms:
                result = {
                    "success": True,
                    "engine": engine,
                    "text": text,
                    "expect": expect,
                    "matched": False,
                    "wait_timed_out": True,
                    "present": present,
                    "match": lastMatches[0] if lastMatches else None,
                    "waited_ms": int(elapsedMs),
                }
                if frame.get("region"):
                    result["region"] = frame["region"]
                    result["space"] = frame.get("space")
                await self._emit_computer_event("computer_wait_text", params, result)
                return result
            remainingMs = max(0.0, timeout_ms - elapsedMs)
            delayMs = min(float(nextSleepMs), remainingMs)
            if delayMs > 0:
                await asyncio.sleep(delayMs / 1000.0)
            nextSleepMs = nextPollMs(nextSleepMs, poll_ms)

    # ── OCR 点击 ─────────────────────────────────────

    async def _clickTextCore(self, params: Dict) -> Dict:
        """OCR 找文本→中心点击（坐标链/车道/证据帧与 computer_click 同源）。"""
        from neurova.computer_use import actions, get_computer_use_manager

        text = str(params.get("text") or "").strip()
        if not text:
            return {"success": False, "error": "缺少 text", "code": "missing_params"}
        try:
            frame = await self._ocrFrame()
        except screen_ocr.ScreenOcrError as exc:
            return self._ocrErrorResult(exc)
        matches = screen_ocr.findText(
            frame.get("blocks") or [],
            text,
            exact=bool(params.get("exact")),
            ignore_case=bool(params.get("ignore_case")),
            limit=10,
        )
        if not matches:
            return {
                "success": False,
                "error": f"屏幕上未找到文本 {text!r}（engine={frame.get('engine')}）",
                "code": "text_not_found",
                "engine": frame.get("engine"),
            }
        index = max(0, int(params.get("match_index") or 0))
        if index >= len(matches):
            return {
                "success": False,
                "error": f"match_index 越界（命中 {len(matches)} 个，index={index}）",
                "code": "missing_params",
            }
        match = matches[index]
        center = match.get("center") or []
        manager = get_computer_use_manager()
        result = await asyncio.to_thread(
            actions.click_screenshot_point,
            manager,
            center[0],
            center[1],
            params.get("button", "left"),
        )
        if result.get("success") is True:
            from neurova.computer_use import action_result as _ar

            result.update({
                "engine": frame.get("engine"),
                "text": text,
                "matched_text": match.get("text"),
                "bbox": match.get("bbox"),
                "center": center,
                "match_index": index,
            })
            _ar.attach(result, self._pixel_action_result())
        return result

    async def _execute_computer_click_text(self, params: Dict) -> Dict:
        """按屏幕可见文本点击（OCR → 中心坐标 → 坐标链）。"""
        frame_refusal = await self._checkDesktopFrame(
            "computer_click_text", params.get("frame_id"))
        if frame_refusal is not None:
            await self._emit_computer_event("computer_click_text", params, frame_refusal)
            return frame_refusal
        result = await self._clickTextCore(params)
        success = result.get("success") is True
        if not success:
            self._attachRemoteFailure(result)
        if success:
            result["refreshed_screenshot"] = True
            result["note"] = ACTION_REFRESH_NOTE
            self._invalidateDesktopFrame()
        await self._emit_computer_event("computer_click_text", params, result)
        if success:
            await self._emit_action_refreshed_screenshot("computer_click_text", params, result)
        return result

    # ── 验证 / 重试 ─────────────────────────────────

    async def _evaluateVerifyConditions(
        self,
        conditions: List[Dict[str, Any]],
        *,
        window_title: Optional[str] = None,
        timeout_ms: int = 3000,
        poll_interval_ms: int = 300,
    ) -> Dict[str, Any]:
        """轮询条件（OCR 文本 / 窗口标题 / 语义元素）；返回逐条件结果。"""
        normalized = []
        for condition in conditions or []:
            if not isinstance(condition, dict):
                continue
            kind = str(condition.get("type") or "").strip()
            if kind not in _VERIFY_TYPES:
                continue
            normalized.append(dict(condition))
        if not normalized:
            return {
                "success": False,
                "error": "缺少有效 conditions（支持 text_present/text_absent/text_present_exact/"
                         "window_title_contains/window_title_equals/element_present）",
                "code": "missing_params",
            }
        timeout_ms = min(max(int(timeout_ms if timeout_ms is not None else 3000), 0),
                         _VERIFY_TIMEOUT_MAX_MS)
        poll_ms = max(int(poll_interval_ms if poll_interval_ms is not None else 300), 100)
        startedAt = time.monotonic()
        lastResults: List[Dict[str, Any]] = []
        engine = None
        while True:
            lastResults, engine, ocrFailed = await self._evaluateOnce(
                normalized, window_title
            )
            if all(item.get("passed") for item in lastResults):
                return {
                    "success": True,
                    "allPassed": True,
                    "conditions": lastResults,
                    "engine": engine,
                    "waited_ms": int((time.monotonic() - startedAt) * 1000),
                }
            # 纯文本条件且 OCR 不可用：再等也不会变，立即诚实返回未验证
            onlyText = all(
                str(item.get("type") or "").startswith("text_") for item in normalized
            )
            if onlyText and ocrFailed:
                return {
                    "success": True,
                    "allPassed": False,
                    "conditions": lastResults,
                    "engine": engine,
                    "ocr_unavailable": True,
                    "waited_ms": int((time.monotonic() - startedAt) * 1000),
                }
            elapsedMs = (time.monotonic() - startedAt) * 1000.0
            if elapsedMs >= timeout_ms:
                return {
                    "success": True,
                    "allPassed": False,
                    "timed_out": True,
                    "conditions": lastResults,
                    "engine": engine,
                    "waited_ms": int(elapsedMs),
                }
            await asyncio.sleep(poll_ms / 1000.0)

    async def _evaluateOnce(
        self, conditions: List[Dict[str, Any]], window_title: Optional[str]
    ) -> tuple:
        texts = [
            condition for condition in conditions
            if str(condition.get("type") or "").startswith("text_")
        ]
        windows = [
            condition for condition in conditions
            if str(condition.get("type") or "").startswith("window_title_")
        ]
        elements = [
            condition for condition in conditions
            if condition.get("type") == "element_present"
        ]
        blocks: List[Dict[str, Any]] = []
        engine = None
        ocrFailed = False
        ocrDetail = ""
        if texts:
            try:
                frame = await self._ocrFrame()
                blocks = frame.get("blocks") or []
                engine = frame.get("engine")
            except screen_ocr.ScreenOcrError as exc:
                ocrFailed = True
                ocrDetail = f"{exc.code}: {exc}"

        windowTitles: List[str] = []
        if windows:
            try:
                rows = await asyncio.to_thread(self._desktop_uia().list_windows)
                windowTitles = [str(row.get("title") or "") for row in (rows.get("windows") or [])]
            except Exception as exc:  # noqa: BLE001
                windowTitles = []
                logger.debug("verify 窗口枚举失败: %s", exc)

        snapshotElements: List[Dict[str, Any]] = []
        snapshotDetail = ""
        if elements:
            try:
                snapshot = await asyncio.to_thread(
                    self._desktop_uia().snapshot, window_title, 400, 32, None, None, False, None
                )
                snapshotElements = snapshot.get("elements") or []
                if not snapshot.get("success"):
                    snapshotDetail = str(snapshot.get("error") or "snapshot failed")
            except Exception as exc:  # noqa: BLE001
                snapshotDetail = str(exc)

        results = []
        for condition in conditions:
            kind = str(condition.get("type") or "")
            value = str(condition.get("value") or "")
            if kind.startswith("text_"):
                if ocrFailed:
                    results.append({
                        "type": kind, "value": value, "passed": False,
                        "detail": ocrDetail or "ocr_unavailable",
                    })
                    continue
                matches = screen_ocr.findText(
                    blocks, value,
                    exact=(kind == "text_present_exact"),
                    ignore_case=bool(condition.get("ignore_case")),
                    limit=1,
                )
                present = bool(matches)
                passed = (not present) if kind == "text_absent" else present
                results.append({
                    "type": kind, "value": value, "passed": passed, "present": present,
                })
            elif kind.startswith("window_title_"):
                if kind == "window_title_equals":
                    passed = any(title == value for title in windowTitles)
                else:
                    passed = any(value.lower() in title.lower() for title in windowTitles)
                results.append({"type": kind, "value": value, "passed": passed})
            else:  # element_present
                role = str(condition.get("role") or "")
                name = str(condition.get("name") or "")
                exact = bool(condition.get("exact"))
                passed = False
                if not snapshotDetail:
                    for element in snapshotElements:
                        if str(element.get("role") or "") != role:
                            continue
                        elementName = str(element.get("name") or "")
                        hit = elementName == name if exact else name.lower() in elementName.lower()
                        if hit:
                            passed = True
                            break
                results.append({
                    "type": "element_present", "role": role, "name": name,
                    "passed": passed, "detail": snapshotDetail or "",
                })
        return results, engine, ocrFailed

    async def _execute_computer_verify(self, params: Dict) -> Dict:
        """按条件验证屏幕/窗口/元素（轮询到超时）。"""
        try:
            result = await self._evaluateVerifyConditions(
                list(params.get("conditions") or []),
                window_title=params.get("window_title"),
                timeout_ms=(
                    int(params["timeout_ms"]) if params.get("timeout_ms") is not None else 3000
                ),
                poll_interval_ms=(
                    int(params["poll_interval_ms"])
                    if params.get("poll_interval_ms") is not None else 300
                ),
            )
        except Exception as exc:  # noqa: BLE001 - 验证失败按结构化错误返回
            result = {"success": False, "error": f"验证执行失败: {exc}", "code": "backend_error"}
        resolves = params.get("resolves")
        if isinstance(resolves, list) and resolves:
            try:
                from neurova.auth.user_group_model import currentUserTenantId
                from neurova.computer_use import verification_ledger

                tenant = str(currentUserTenantId() or "")
                session = str(
                    getattr(getattr(self, "_agent", None), "current_session_id", "") or ""
                )
                if result.get("allPassed"):
                    result["resolved_actions"] = verification_ledger.resolveActions(
                        tenant, session, [str(item) for item in resolves]
                    )
                else:
                    result["unverified_remaining"] = verification_ledger.count(
                        tenant, session
                    )
            except Exception:  # noqa: BLE001 - 清账失败不改变验证结论
                logger.debug("未核实动作清账失败（忽略）", exc_info=True)
        await self._emit_computer_event("computer_verify", params, result)
        return result

    async def _runRetryAttempt(self, attempt: Dict[str, Any]) -> Dict[str, Any]:
        tool = str(attempt.get("tool") or "")
        attemptParams = attempt.get("params") if isinstance(attempt.get("params"), dict) else {}
        if tool not in _RETRY_ATTEMPT_TOOLS:
            return {"success": False, "error": f"attempt 工具不在封闭集合: {tool!r}",
                    "code": "missing_params"}
        if tool == "computer_click_text":
            return await self._clickTextCore(dict(attemptParams))
        if tool == "computer_click":
            from neurova.computer_use import actions, get_computer_use_manager

            result = await asyncio.to_thread(
                actions.click_screenshot_point,
                get_computer_use_manager(),
                attemptParams.get("x"),
                attemptParams.get("y"),
                attemptParams.get("button", "left"),
            )
            if result.get("success") is True:
                from neurova.computer_use import action_result as _ar

                _ar.attach(result, self._pixel_action_result())
            return result
        # computer_click_element
        return await asyncio.to_thread(
            self._desktop_uia().click_element,
            attemptParams.get("index"),
            attemptParams.get("runtime_id"),
            attemptParams.get("window_title"),
            attemptParams.get("button", "left"),
            int(attemptParams["generation"]) if attemptParams.get("generation") is not None else None,
            int(attemptParams["surface_hwnd"]) if attemptParams.get("surface_hwnd") is not None else None,
        )

    async def _execute_computer_retry_alternative(self, params: Dict) -> Dict:
        """封闭点击策略逐个尝试，每次用 conditions 验证；首个通过即返回。"""
        attempts = params.get("attempts") or []
        if not isinstance(attempts, list) or not attempts:
            return {"success": False, "error": "缺少 attempts", "code": "missing_params"}
        if len(attempts) > _RETRY_MAX_ATTEMPTS:
            return {"success": False, "error": f"attempts 最多 {_RETRY_MAX_ATTEMPTS} 个",
                    "code": "missing_params"}
        conditions = params.get("success_conditions") or []
        verifyTimeout = (
            int(params["verify_timeout_ms"])
            if params.get("verify_timeout_ms") is not None else 2000
        )
        attempted: List[Dict[str, Any]] = []
        for index, attempt in enumerate(attempts):
            if not isinstance(attempt, dict):
                attempted.append({"index": index, "success": False, "error": "attempt 必须是对象"})
                continue
            actionResult = await self._runRetryAttempt(attempt)
            actionOk = actionResult.get("success") is True
            record: Dict[str, Any] = {
                "index": index,
                "tool": attempt.get("tool"),
                "success": actionOk,
                "result": {
                    key: actionResult.get(key)
                    for key in ("success", "error", "code", "matched_text", "center", "action_result")
                    if key in actionResult
                },
            }
            passed = actionOk
            if conditions:
                verification = await self._evaluateVerifyConditions(
                    list(conditions), timeout_ms=verifyTimeout
                )
                record["verification"] = verification
                passed = bool(verification.get("allPassed"))
            attempted.append(record)
            if passed:
                result = {
                    "success": True,
                    "attemptIndex": index,
                    "triedAttempts": index + 1,
                    "attempts": attempted,
                }
                result["refreshed_screenshot"] = True
                result["note"] = ACTION_REFRESH_NOTE
                self._invalidateDesktopFrame()
                await self._emit_computer_event("computer_retry_alternative", params, result)
                await self._emit_action_refreshed_screenshot(
                    "computer_retry_alternative", params, result
                )
                return result
            # 审批/权限类拒绝继续换路径没有意义：停止并如实上报
            refusal = (actionResult.get("action_result") or {}).get("refusal_code")
            if refusal == "permission_required":
                record["stopped"] = "approval_required"
                break
        result = {
            "success": False,
            "error": "所有备选动作均未通过",
            "triedAttempts": len(attempted),
            "attempts": attempted,
            "code": "all_attempts_failed",
        }
        await self._emit_computer_event("computer_retry_alternative", params, result)
        return result
