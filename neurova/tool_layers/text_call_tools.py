# -*- coding: utf-8 -*-
"""文本工具调用解析与执行工具族。"""
import ast
import json
import re
from datetime import datetime
from typing import Dict, List, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ["TextCallToolsMixin"]


class TextCallToolsMixin:
    def _ensure_messages_list(self, messages: Optional[List[Dict]] = None) -> List[Dict]:
        """确保消息列表存在"""
        if messages is None:
            if not self._messages_list:
                self._messages_list = []
            return self._messages_list
        return messages

    # ── tool-call-repair─────────────────────────────

    # 三种纯文本工具调用文法（OC packages/tool-call-repair/grammar.ts）：
    # XML-ish: <function name="ns.tool">{...}</function>（名称容忍命名空间标点）
    # Harmony: <|channel|>…<|message|>{"name":…,"arguments":…}<|call|>（gpt-oss 系）
    # 尾标:    {"name":…,"arguments":…}[END_TOOL_REQUEST]
    _REPAIR_MAX_PAYLOAD_BYTES = 256_000  # OC 默认上限，防恶意/失控输出

    _XMLISH_RE = re.compile(r'<function\s+name="([A-Za-z0-9_.:-]+)"\s*>(\{.*?\})\s*</function>', re.DOTALL)
    _HARMONY_RE = re.compile(
        r"<\|channel\|>[a-z]+<\|message\|>\s*(\{.*?\})\s*<\|call\|>", re.DOTALL
    )
    # 尾标格式：JSON 对象右边界锚定用反向括号配平扫描（_balanced_json_before），
    # 避免正则贪婪/非贪婪在嵌套与多尾标场景下的跨对象吞并
    _TRAILER_MARKER_RE = re.compile(r"\[END_TOOL_REQUEST\]")
    _CODE_FENCE_RE = re.compile(r"```|~~~")
    # 第四形态（2026-09-14 飞书事故）：qwen3.8-flash 等模型
    # 把工具调用以 <tool_call><function=NAME><parameter=K>V</parameter>… 纯文本
    # 漏出，前三文法均不覆盖 → 调用不执行、原始 XML 直进正文
    _TOOLCALL_XML_RE = re.compile(
        r"\u003c\|tool_call\|\u003e\s*\u003cfunction=([A-Za-z0-9_.:-]+)\u003e(.*?)\u003c/function\u003e\s*\u003c\|/tool_call\|\u003e",
        re.DOTALL,
    )
    _TOOLCALL_PARAM_RE = re.compile(
        r"\u003cparameter=([A-Za-z0-9_.:-]+)\u003e\s*(.*?)\s*\u003c/parameter\u003e",
        re.DOTALL,
    )

    def _protected_ranges(self, text: str):
        """code fence 围栏区（成对 ``` / ~~~ 之间）——保护用户示例原文。"""
        ranges = []
        start = None
        for m in self._CODE_FENCE_RE.finditer(text):
            if start is None:
                start = m.start()
            else:
                ranges.append((start, m.end()))
                start = None
        return ranges

    @classmethod
    def _in_protected(cls, pos: int, ranges) -> bool:
        return any(lo <= pos < hi for lo, hi in ranges)

    @classmethod
    def _parse_call_json(cls, raw: str):
        """候选 JSON → dict；失败返回 None（宁漏勿错，不猜语义）。"""
        if len(raw.encode("utf-8", errors="replace")) > cls._REPAIR_MAX_PAYLOAD_BYTES:
            return None
        try:
            obj = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return None
        return obj if isinstance(obj, dict) else None

    @staticmethod
    def _balanced_json_start(text: str, close_pos: int) -> int:
        """从 close_pos（应为 '}'）反向找字符串感知配平的 '{'，失败返回 -1。"""
        depth = 0
        in_str = False
        esc = False
        i = close_pos
        while i >= 0:
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "}":
                depth += 1
            elif ch == "{":
                depth -= 1
                if depth == 0:
                    return i
            i -= 1
        return -1

    def _extract_repaired_tool_calls(self, reply: str) -> list:
        """从模型纯文本输出中提取"漏出"的工具调用（tool-call-repair）。

        本地小模型（Ollama/vLLM 类）不走 provider 结构化 tool_calls 通道，
        工具调用以三种文本形态漏出。此处流内扫描提升为结构化调用：
        [{"name", "arguments"(dict), "raw"}]。code fence 内不扫描；
        JSON 解析失败的候选跳过（不猜语义）。
        """
        if not reply or ("function" not in reply and "<|" not in reply and "[END_TOOL_REQUEST]" not in reply):
            return []

        protected = self._protected_ranges(reply)
        calls = []

        for m in self._XMLISH_RE.finditer(reply):
            if self._in_protected(m.start(), protected):
                continue
            args = self._parse_call_json(m.group(2))
            if args is None:
                continue
            calls.append({"name": m.group(1), "arguments": args, "raw": m.group(0)})

        for m in self._TOOLCALL_XML_RE.finditer(reply):
            if self._in_protected(m.start(), protected):
                continue
            # parameter 子标签值是换行文本（非 JSON）；无参数 → 空 dict
            args = dict(self._TOOLCALL_PARAM_RE.findall(m.group(2)))
            calls.append({"name": m.group(1), "arguments": args, "raw": m.group(0)})

        for m in self._HARMONY_RE.finditer(reply):
            if self._in_protected(m.start(), protected):
                continue
            obj = self._parse_call_json(m.group(1))
            if obj is None:
                continue
            name = obj.get("name")
            if not isinstance(name, str) or not name:
                continue
            calls.append({"name": name, "arguments": obj.get("arguments") or {}, "raw": m.group(0)})

        for m in self._TRAILER_MARKER_RE.finditer(reply):
            if self._in_protected(m.start(), protected):
                continue
            # 尾标前必须是 JSON 对象闭括号（反向配平取完整对象）
            j = m.start() - 1
            while j >= 0 and reply[j] in " \t\r\n":
                j -= 1
            if j < 0 or reply[j] != "}":
                continue
            start = self._balanced_json_start(reply, j)
            if start < 0 or self._in_protected(start, protected):
                continue
            obj = self._parse_call_json(reply[start : j + 1])
            if obj is None:
                continue
            name = obj.get("name")
            if not isinstance(name, str) or not name:
                continue
            calls.append({"name": name, "arguments": obj.get("arguments") or {}, "raw": reply[start : m.end()]})

        return calls

    async def _execute_from_text(self, reply: str, user_input: str):
        """从文本回复中解析并执行工具调用"""
        import re

        # tool-call-repair（P0-3）：三形态文本工具调用提升执行
        repaired = self._extract_repaired_tool_calls(reply)

        # 简单的文本工具调用解析
        pattern = r'\[TOOL_CALL:(\w+)\((.*?)\)\]'
        matches = re.findall(pattern, reply, re.DOTALL)

        if not matches and not repaired:
            return reply

        # 剥离协议噪声（2026-09-14 飞书"全是代码"事故）：泄漏的调用原文是协议
        # 内容而非用户产物，执行后不得留在回复里发给渠道/控制台；正文保留，
        # 结果以 **工具 结果** 追加。
        for call in repaired:
            reply = reply.replace(call["raw"], "")
        reply = re.sub(pattern, "", reply).strip()

        results = []
        # 修复调用与原生标记调用共用执行链；结果同样入 _tool_messages_list
        for idx, call in enumerate(repaired):
            tool_name, arguments = call["name"], call["arguments"]
            try:
                result = await self._execute_single_tool(tool_name, arguments)
                results.append(f"\n\n**{tool_name} 结果**: {json.dumps(result, ensure_ascii=False)[:2000]}")
                # P0-B1：轮次级工具展示消息经公有 API 写 ContextVar（原直写单例属性并发互踩）
                self._agent.append_tool_messages([
                    {
                        "role": "tool",
                        "tool_call_id": f"repaired_{tool_name}_{idx}",
                        "name": tool_name,
                        "tool_name": tool_name,
                        "content": json.dumps(result, ensure_ascii=False),
                        "type": "tool_result",
                        "result": result,
                        "success": self._result_is_success(result),
                        "timestamp": datetime.now().isoformat(),
                    }
                ])
            except Exception as e:
                logger.error("Repaired tool execution failed: %s", e)
                results.append(f"\n\n**{tool_name} 错误**: {str(e)}")

        for idx, (tool_name, args_str) in enumerate(matches):
            try:
                # 尝试解析 JSON 参数
                try:
                    arguments = json.loads(args_str) if args_str.strip() else {}
                except json.JSONDecodeError:
                    # 非 JSON 参数不要静默设为空字典——会导致 run_code/file_write 等
                    # 破坏性工具以空参数执行（P2-#12）。先尝试字面量解析，失败则保留
                    # 原始文本，交由工具层决定，而非丢失参数。
                    try:
                        parsed = ast.literal_eval(args_str)
                        arguments = parsed if isinstance(parsed, dict) else {"_raw": args_str}
                    except (ValueError, SyntaxError):
                        logger.warning("工具 %s 参数非合法 JSON，按原始文本处理: %r", tool_name, args_str)
                        arguments = {"_raw": args_str}

                result = await self._execute_single_tool(tool_name, arguments)
                results.append(f"\n\n**{tool_name} 结果**: {json.dumps(result, ensure_ascii=False)[:2000]}")

                # Bug T-4 修复: 文本模式也写入 _tool_messages_list，与 list 模式（line 203-209）一致
                # 否则 chat_pipeline._collect_tool_messages() 收不到工具结果，
                # 前端 AGENT_TOOL_RESULT 事件的 tool_messages 永远为空
                # Bug A-2 修复: 添加 tool_name 字段，与 base.py 格式一致，
                # 使 post_chat_pipeline 的 tm.get("tool_name") 可正常工作
                # P0-B1：轮次级工具展示消息经公有 API 写 ContextVar（原直写单例属性并发互踩）
                self._agent.append_tool_messages([
                    {
                        "role": "tool",
                        "tool_call_id": f"text_{tool_name}_{idx}",
                        "name": tool_name,
                        "tool_name": tool_name,
                        "content": json.dumps(result, ensure_ascii=False),
                        # P2-12 修复: 补齐 type/success/timestamp, 与 agent/loops/base.py
                        # 写入格式一致（理由同 list 模式）。
                        "type": "tool_result",
                        "result": result,
                        "success": self._result_is_success(result),
                        "timestamp": datetime.now().isoformat(),
                    }
                ])
            except Exception as e:
                logger.error("Text tool execution failed: %s", e)
                results.append(f"\n\n**{tool_name} 错误**: {str(e)}")

        if results:
            return reply + "\n".join(results)
        return reply

    async def execute_text_tool_calls(
        self, tool_calls, messages: Optional[List[Dict]] = None
    ):
        """
        执行文本工具调用

        支持两种调用方式:
        1. execute_text_tool_calls(reply: str, user_input: str) — 从文本解析工具调用
        2. execute_text_tool_calls(tool_calls: List[Dict], messages) — 直接执行工具调用列表
        """
        # 如果第一个参数是字符串，从文本中解析工具调用
        if isinstance(tool_calls, str):
            return await self._execute_from_text(tool_calls, messages or "")

        messages = self._ensure_messages_list(messages)
        results = []

        for tool_call in tool_calls:
            try:
                # 解析工具调用
                function = tool_call.get("function", {})
                tool_name = function.get("name", "")
                arguments_str = function.get("arguments", "{}")

                # 解析参数
                # P2-7 修复: 原实现在 JSONDecodeError 时静默 arguments={} 继续执行,
                # 会让 file_write/run_code 等破坏性工具以空参数执行。
                # 对齐 loops/base.py TOOLROBUST-A 策略: 解析失败不执行, 把错误作为该工具
                # 的结果回传(success=False), 交由 LLM 自行纠正参数格式。
                # 同时兼容部分 provider 直接传 dict 参数的情况。
                if isinstance(arguments_str, dict):
                    arguments = arguments_str
                else:
                    try:
                        arguments = json.loads(arguments_str) if str(arguments_str).strip() else {}
                    except (json.JSONDecodeError, TypeError, ValueError) as parse_err:
                        error_msg = f"工具 {tool_name} 参数 JSON 解析失败: {parse_err}"
                        logger.warning("%s | 原始参数: %r", error_msg, arguments_str)
                        results.append(
                            {
                                "tool_call_id": tool_call.get("id", ""),
                                "name": tool_name,
                                "result": {"error": error_msg},
                                "success": False,
                            }
                        )
                        continue

                # 执行工具
                result = await self._execute_single_tool(tool_name, arguments)
                results.append(
                    {
                        "tool_call_id": tool_call.get("id", ""),
                        "name": tool_name,
                        "result": result,
                        # P1 一致性修复: 成败依据结果内容判定, 不能无条件 True
                        "success": self._result_is_success(result),
                    }
                )

                # 记录到消息列表
                # BE-CORE-008 修复: 写入 agent._tool_messages_list（消费者读取此属性），
                # 而非 self._messages_list（ToolExecutor 本地列表，消费者不可见）
                # Bug A-2 修复: 添加 tool_name 字段，与 base.py 格式一致，
                # 使 post_chat_pipeline 的 tm.get("tool_name") 可正常工作
                # P0-B1：轮次级工具展示消息经公有 API 写 ContextVar（原直写单例属性并发互踩）
                self._agent.append_tool_messages([
                    {
                        "role": "tool",
                        "tool_call_id": tool_call.get("id", ""),
                        "tool_name": tool_name,
                        "content": json.dumps(result, ensure_ascii=False),
                        # P2-12 修复: 补齐 type/success/timestamp, 与 agent/loops/base.py
                        # 写入格式一致。否则 post_chat_pipeline._step_marketplace_publish 的
                        # `tm.get("type")=="tool_result" and tm.get("success")` 恒 False,
                        # 工具市场自动发布成为死步骤。
                        "type": "tool_result",
                        "result": result,
                        "success": self._result_is_success(result),
                        "timestamp": datetime.now().isoformat(),
                    }
                ])

            except Exception as e:
                logger.error("工具执行失败: %s", e)
                results.append(
                    {
                        "tool_call_id": tool_call.get("id", ""),
                        "name": tool_name if "tool_name" in locals() else "unknown",
                        "error": str(e),
                        "success": False,
                    }
                )

        return results
