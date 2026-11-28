"""CLI 工具执行族。"""
import shlex
from typing import Dict, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ["CliToolsMixin"]


class CliToolsMixin:
    async def execute_cli_tool(self, command: str, args: Optional[Dict] = None) -> Dict:
        """
        执行 CLI 工具

        Args:
            command: 命令
            args: 参数

        Returns:
            执行结果
        """
        try:
            # 构建完整命令
            # BE-CORE-011 修复: 用 shlex.quote() 转义 command 和 value，
            # 防止 shell 元字符（; | & ` $ 等）构成命令注入
            if args:
                # 将参数字典转换为命令行参数
                arg_parts = []
                for key, value in args.items():
                    if isinstance(value, bool):
                        if value:
                            arg_parts.append(f"--{key}")
                    else:
                        arg_parts.append(f"--{key}={shlex.quote(str(value))}")
                full_command = f"{shlex.quote(command)} {' '.join(arg_parts)}"
            else:
                full_command = shlex.quote(command)

            # 使用 ComputerUseManager 执行命令
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            result = await manager.shell(full_command)

            return {
                "success": result.get("returncode", -1) == 0,
                "returncode": result.get("returncode", -1),
                "stdout": result.get("stdout", ""),
                "stderr": result.get("stderr", ""),
                "command": full_command,
                "tool_name": command,
            }
        except Exception as e:
            logger.error("CLI 工具执行失败: %s", e)
            return {"error": f"CLI 工具执行失败: {str(e)}"}
