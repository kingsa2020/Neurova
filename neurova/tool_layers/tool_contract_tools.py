"""工具参数与消息契约族。"""
import json
import re
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ["ToolContractMixin"]


class ToolContractMixin:
    @staticmethod
    def _parse_params(params_str: str) -> Dict[str, Any]:
        """解析工具参数字符串（P0 契约恢复）。

        优先级：JSON 对象 > key=value 逐段解析（bool/int/float/带引号字符串）。
        空串返回空 dict。
        """
        text = (params_str or "").strip()
        if not text:
            return {}
        # 1) JSON 对象
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except (json.JSONDecodeError, ValueError):
                pass
        # 2) key=value 逗号分段（值可为 "..." / '...' / bool / 数字 / 裸词）
        result: Dict[str, Any] = {}
        for part in re.split(r",(?=(?:[^\"]*\"[^\"]*\")*(?:[^\"]*)$)", text):
            part = part.strip()
            if not part or "=" not in part:
                continue
            key, _, value = part.partition("=")
            key = key.strip().strip('"').strip("'")
            value = value.strip()
            if not key:
                continue
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                result[key] = value[1:-1]
            elif value.lower() == "true":
                result[key] = True
            elif value.lower() == "false":
                result[key] = False
            elif re.fullmatch(r"-?\d+", value):
                result[key] = int(value)
            elif re.fullmatch(r"-?\d+\.\d+", value):
                result[key] = float(value)
            else:
                result[key] = value
        return result


    def _get_builtin_tool_params(self, tool_name: str) -> Optional[Dict]:
        """
        获取内置工具参数

        Args:
            tool_name: 工具名称

        Returns:
            工具参数 schema
        """
        try:
            from neurova.builtin_tools import get_builtin_tool_params

            return get_builtin_tool_params(tool_name)
        except ImportError as e:
            logger.debug("get_builtin_tool_params 延迟导入失败: %s", e)
            return {}


    def get_tool_messages(self) -> List[Dict]:
        """获取工具消息列表。

        Bug N-4 修复: 消费者（chat_pipeline._collect_tool_messages、
        Agent.get_tool_messages）读取 agent._tool_messages_list，原代码返回
        self._messages_list（ToolExecutor 本地列表），属性名不匹配导致工具消息丢失。
        改为读 agent._tool_messages_list，与写入端（line 155, 217）一致。
        """
        # P0-B1：轮次级状态已迁 ContextVar，经 Agent 公有快照 API 读取
        return self._agent.get_tool_messages_snapshot()


    def clear_tool_messages(self):
        """清空工具消息列表。

        Bug N-4 修复: 清空 agent._tool_messages_list（消费者读取的列表），
        而非 self._messages_list（本地列表，清空不影响消费者，导致跨轮次累积）。
        """
        # P0-B1：经 Agent 公有 API 清空（ContextVar 存储）
        self._agent.reset_tool_messages()
