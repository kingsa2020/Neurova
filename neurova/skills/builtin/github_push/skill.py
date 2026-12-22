"""
GitHub Push Skill - Neurova GitHub 推送技能

封装完整的 Git 操作流程，支持：
1. 检查 Git 状态
2. 添加文件
3. 提交更改
4. 推送到 main 分支（支持直接推送而非合并）

使用方法：
- action: status, add, commit, push, full_push
- message: 提交信息（仅 commit 操作需要）
- files: 要添加的文件列表（仅 add 操作需要，默认为所有文件）
"""

import asyncio
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger
from neurova.skills.models import Skill, SkillResult


class GitHubPushSkill(Skill):
    """GitHub 推送技能"""

    _SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")

    def __init__(self, allowed_root: Optional[str] = None):
        super().__init__("github_push", "GitHub 推送技能 - 封装完整的 Git 操作流程")
        self.logger = get_logger(__name__)
        # 配置态的仓库允许根（不再在 execute 里被并发改写；单次调用的目标仓库经
        # params.repo_path 传入并校验必须落在该根内）。
        self.repo_path = (
            Path(allowed_root).expanduser().resolve() if allowed_root else Path(".").resolve()
        )
        # 声明式权限（显式注册/治理预检读取）：git 推写涉及文件、网络与子进程。
        self.permissions = {"file": True, "network": True, "system": True}
        self.config = {"permissions": dict(self.permissions)}

    def _resolveRepoPath(self, params: Optional[Dict[str, Any]] = None) -> Path:
        """解析本次调用的仓库路径并强制落在配置的仓库根内（禁止越界推写）。"""
        root = Path(self.repo_path).expanduser().resolve()
        requested = (params or {}).get("repo_path")
        target = Path(requested).expanduser().resolve() if requested else root
        try:
            target.relative_to(root)
        except ValueError:
            raise ValueError(f"仓库路径超出允许的仓库根范围: {target}（允许根: {root}）") from None
        if not target.is_dir():
            raise ValueError(f"仓库路径不存在或不是目录: {target}")
        return target

    @classmethod
    def _isSafeBranch(cls, branch: Any) -> bool:
        text = str(branch or "")
        return bool(cls._SAFE_BRANCH_RE.fullmatch(text)) and ".." not in text

    async def execute(self, params: Dict[str, Any], context: Optional[Dict] = None) -> SkillResult:
        """
        执行 GitHub 推送操作

        Args:
            params: 操作参数
            context: 上下文信息

        Returns:
            SkillResult: 执行结果
        """
        start_time = time.time()

        try:
            action = params.get("action", "status")
            message = params.get("message", "Update from Neurova GitHub Push Skill")
            files = params.get("files", None)
            push_to_main = bool(params.get("push_to_main", False))
            branch = params.get("branch", None)
            try:
                repo_path = self._resolveRepoPath(params)
            except ValueError as exc:
                return SkillResult(
                    success=False, error=str(exc), execution_time=time.time() - start_time
                )
            if branch is not None and not self._isSafeBranch(branch):
                return SkillResult(
                    success=False,
                    error=f"非法分支名: {branch!r}",
                    execution_time=time.time() - start_time,
                )

            if action == "status":
                result = await self._get_status(repo_path)
            elif action == "add":
                result = await self._add_files(files, repo_path)
            elif action == "commit":
                result = await self._commit_changes(message, repo_path)
            elif action == "push":
                result = await self._push_changes(push_to_main, branch, repo_path)
            elif action == "full_push":
                result = await self._full_push_workflow(message, push_to_main, branch, repo_path)
            else:
                return SkillResult(
                    success=False,
                    error=f"未知操作: {action}",
                    execution_time=time.time() - start_time,
                )

            result.execution_time = time.time() - start_time
            return result

        except Exception as e:
            self.logger.error("GitHub 推送操作失败: %s", e)
            return SkillResult(
                success=False,
                error=str(e),
                execution_time=time.time() - start_time,
            )

    async def _run_git_command(self, command: List[str], check_output: bool = True,
                               stdin_text: Optional[str] = None,
                               repo_path: Optional[Path] = None) -> Dict[str, Any]:
        """执行 Git 命令"""
        try:
            self.logger.info("执行 Git 命令: %s", ' '.join(command))

            # 使用 asyncio.create_subprocess_exec 在异步环境中执行
            # stdin_text: 多行内容（如 commit message）必须走 stdin——
            # Windows 命令行传参会把 '-m' 内嵌换行空格化（坑 2 单源防线
            # 见 neurova/core/git_runner.py）
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                stdin=asyncio.subprocess.PIPE if stdin_text is not None else None,
                cwd=str(repo_path or self.repo_path)
            )

            stdout, stderr = await process.communicate(
                input=stdin_text.encode("utf-8") if stdin_text is not None else None
            )

            result = {
                "command": " ".join(command),
                "returncode": process.returncode,
                "stdout": stdout.decode("utf-8", errors="ignore").strip(),
                "stderr": stderr.decode("utf-8", errors="ignore").strip(),
                "success": process.returncode == 0,
            }

            if check_output and not result["success"]:
                self.logger.warning("Git 命令执行失败: %s", result['stderr'])

            return result

        except Exception as e:
            self.logger.error("执行 Git 命令异常: %s", e)
            return {
                "command": " ".join(command),
                "returncode": -1,
                "stdout": "",
                "stderr": str(e),
                "success": False,
            }

    async def _get_status(self, repo_path: Optional[Path] = None) -> SkillResult:
        """获取 Git 状态"""
        result = await self._run_git_command(["git", "status", "--porcelain"], repo_path=repo_path)

        if result["success"]:
            # 解析状态输出
            lines = result["stdout"].split("\n") if result["stdout"] else []
            files = []
            for line in lines:
                if line.strip():
                    # 状态码在前两个字符，文件名在第三个字符后
                    status_code = line[:2].strip()
                    file_path = line[3:].strip() if len(line) > 3 else ""
                    files.append({"status": status_code, "file": file_path})

            return SkillResult(
                success=True,
                data={
                    "files": files,
                    "total_files": len(files),
                    "clean": len(files) == 0,
                    "raw_output": result["stdout"],
                },
                execution_time=0.0,
            )
        else:
            return SkillResult(
                success=False,
                error=f"获取状态失败: {result['stderr']}",
                execution_time=0.0,
            )

    async def _add_files(self, files: Optional[List[str]] = None,
                         repo_path: Optional[Path] = None) -> SkillResult:
        """添加文件到暂存区"""
        if files is None:
            # 添加所有文件
            command = ["git", "add", "--", "."]
        else:
            if not isinstance(files, list) or any(
                not isinstance(f, str) or not f.strip() or f.startswith("-") for f in files
            ):
                return SkillResult(
                    success=False,
                    error="files 参数必须是字符串列表且不得以 - 开头",
                    execution_time=0.0,
                )
            # 添加指定文件（-- 终止选项解析，防注入 git 选项）
            command = ["git", "add", "--"] + files

        result = await self._run_git_command(command, repo_path=repo_path)

        if result["success"]:
            # 检查暂存区状态
            status_result = await self._run_git_command(
                ["git", "diff", "--cached", "--name-only"], repo_path=repo_path
            )
            staged_files = status_result["stdout"].split("\n") if status_result["stdout"] else []
            staged_files = [f for f in staged_files if f.strip()]

            return SkillResult(
                success=True,
                data={
                    "staged_files": staged_files,
                    "staged_count": len(staged_files),
                    "message": f"成功添加 {len(staged_files)} 个文件到暂存区",
                },
                execution_time=0.0,
            )
        else:
            return SkillResult(
                success=False,
                error=f"添加文件失败: {result['stderr']}",
                execution_time=0.0,
            )

    async def _commit_changes(self, message: str,
                              repo_path: Optional[Path] = None) -> SkillResult:
        """提交更改"""
        # 检查是否有暂存的更改
        status_result = await self._run_git_command(
            ["git", "diff", "--cached", "--name-only"], repo_path=repo_path
        )
        staged_files = status_result["stdout"].split("\n") if status_result["stdout"] else []
        staged_files = [f for f in staged_files if f.strip()]

        if not staged_files:
            return SkillResult(
                success=False,
                error="没有暂存的更改可提交",
                execution_time=0.0,
            )

        # 执行提交：message 走 stdin（'-F -'）——'-m' 内嵌换行在 Windows
        # 命令行传参时被空格化，多行提交信息会合并成一行
        result = await self._run_git_command(["git", "commit", "-F", "-"],
                                             stdin_text=message, repo_path=repo_path)

        if result["success"]:
            # 获取提交哈希
            hash_result = await self._run_git_command(["git", "rev-parse", "HEAD"],
                                                      repo_path=repo_path)
            commit_hash = hash_result["stdout"] if hash_result["success"] else "unknown"

            return SkillResult(
                success=True,
                data={
                    "commit_hash": commit_hash,
                    "message": message,
                    "files_committed": len(staged_files),
                    "files": staged_files,
                    "output": result["stdout"],
                },
                execution_time=0.0,
            )
        else:
            return SkillResult(
                success=False,
                error=f"提交失败: {result['stderr']}",
                execution_time=0.0,
            )

    async def _push_changes(self, push_to_main: bool = False, branch: Optional[str] = None,
                            repo_path: Optional[Path] = None) -> SkillResult:
        """推送更改到远程仓库"""
        # 首先获取当前分支
        branch_result = await self._run_git_command(
            ["git", "branch", "--show-current"], repo_path=repo_path
        )
        current_branch = branch_result["stdout"] if branch_result["success"] else "main"

        if branch:
            current_branch = branch

        if not self._isSafeBranch(current_branch):
            return SkillResult(
                success=False,
                error=f"非法分支名: {current_branch!r}",
                execution_time=0.0,
            )

        # 检查远程仓库配置
        remote_result = await self._run_git_command(["git", "remote", "-v"], repo_path=repo_path)
        if not remote_result["success"] or not remote_result["stdout"]:
            return SkillResult(
                success=False,
                error="未配置远程仓库",
                execution_time=0.0,
            )

        # 执行推送
        if push_to_main and current_branch != "main":
            # 直接推送到 main 分支（不合并）
            push_command = ["git", "push", "origin", f"{current_branch}:main"]
        else:
            # 推送到当前分支
            push_command = ["git", "push", "origin", current_branch]

        result = await self._run_git_command(push_command, repo_path=repo_path)

        if result["success"]:
            return SkillResult(
                success=True,
                data={
                    "pushed_to": "main" if push_to_main and current_branch != "main" else current_branch,
                    "branch": current_branch,
                    "output": result["stdout"],
                    "message": "成功推送到远程仓库",
                },
                execution_time=0.0,
            )
        else:
            return SkillResult(
                success=False,
                error=f"推送失败: {result['stderr']}",
                execution_time=0.0,
            )

    async def _full_push_workflow(
        self, message: str, push_to_main: bool = False, branch: Optional[str] = None,
        repo_path: Optional[Path] = None,
    ) -> SkillResult:
        """完整推送工作流：状态 → 添加 → 提交 → 推送"""
        workflow_steps = []
        total_start_time = time.time()

        try:
            # 步骤1: 获取状态
            self.logger.info("步骤1: 获取 Git 状态")
            status_result = await self._get_status(repo_path)
            workflow_steps.append(
                {
                    "step": "status",
                    "success": status_result.success,
                    "data": status_result.data if status_result.success else None,
                    "error": status_result.error if not status_result.success else None,
                }
            )

            if not status_result.success:
                return SkillResult(
                    success=False,
                    error=f"获取状态失败: {status_result.error}",
                    metadata={"workflow_steps": workflow_steps},
                    execution_time=time.time() - total_start_time,
                )

            # 如果没有更改，直接返回
            if status_result.data.get("clean", True):
                return SkillResult(
                    success=True,
                    data={"message": "工作区干净，无需推送", "workflow_steps": workflow_steps},
                    metadata={"workflow_steps": workflow_steps},
                    execution_time=time.time() - total_start_time,
                )

            # 步骤2: 添加文件
            self.logger.info("步骤2: 添加文件到暂存区")
            add_result = await self._add_files(repo_path=repo_path)
            workflow_steps.append(
                {
                    "step": "add",
                    "success": add_result.success,
                    "data": add_result.data if add_result.success else None,
                    "error": add_result.error if not add_result.success else None,
                }
            )

            if not add_result.success:
                return SkillResult(
                    success=False,
                    error=f"添加文件失败: {add_result.error}",
                    metadata={"workflow_steps": workflow_steps},
                    execution_time=time.time() - total_start_time,
                )

            # 步骤3: 提交更改
            self.logger.info("步骤3: 提交更改")
            commit_result = await self._commit_changes(message, repo_path=repo_path)
            workflow_steps.append(
                {
                    "step": "commit",
                    "success": commit_result.success,
                    "data": commit_result.data if commit_result.success else None,
                    "error": commit_result.error if not commit_result.success else None,
                }
            )

            if not commit_result.success:
                return SkillResult(
                    success=False,
                    error=f"提交失败: {commit_result.error}",
                    metadata={"workflow_steps": workflow_steps},
                    execution_time=time.time() - total_start_time,
                )

            # 步骤4: 推送更改
            self.logger.info("步骤4: 推送到远程仓库")
            push_result = await self._push_changes(push_to_main, branch, repo_path=repo_path)
            workflow_steps.append(
                {
                    "step": "push",
                    "success": push_result.success,
                    "data": push_result.data if push_result.success else None,
                    "error": push_result.error if not push_result.success else None,
                }
            )

            if not push_result.success:
                return SkillResult(
                    success=False,
                    error=f"推送失败: {push_result.error}",
                    metadata={"workflow_steps": workflow_steps},
                    execution_time=time.time() - total_start_time,
                )

            # 所有步骤成功
            return SkillResult(
                success=True,
                data={
                    "message": "完整推送工作流成功完成",
                    "workflow_steps": workflow_steps,
                    "commit_hash": commit_result.data.get("commit_hash"),
                    "pushed_to": push_result.data.get("pushed_to"),
                    "files_committed": commit_result.data.get("files_committed"),
                },
                metadata={"workflow_steps": workflow_steps},
                execution_time=time.time() - total_start_time,
            )

        except Exception as e:
            self.logger.error("完整推送工作流异常: %s", e)
            return SkillResult(
                success=False,
                error=f"工作流异常: {str(e)}",
                metadata={"workflow_steps": workflow_steps},
                execution_time=time.time() - total_start_time,
            )

    def get_info(self):
        """获取技能信息"""
        info = super().get_info()
        info.description = "GitHub 推送技能 - 封装完整的 Git 操作流程，支持状态检查、文件添加、提交和推送"
        info.tags = ["git", "github", "push", "version-control"]
        # 参数契约：list-of-dicts（param_to_sub_block/skill_to_node 消费形态；
        # 旧 dict-of-dicts 迭代出字符串键 → 'str' object has no attribute get）
        info.parameters = [
            {
                "name": "action",
                "type": "string",
                "description": "操作类型：status, add, commit, push, full_push",
                "required": False,
                "default": "status",
            },
            {
                "name": "message",
                "type": "string",
                "description": "提交信息（commit 操作需要）",
                "required": False,
                "default": "Update from Neurova GitHub Push Skill",
            },
            {
                "name": "files",
                "type": "array",
                "description": "要添加的文件列表（add 操作需要，默认为所有文件）",
                "required": False,
            },
            {
                "name": "push_to_main",
                "type": "boolean",
                "description": "是否直接推送到 main 分支（默认 false，需显式开启）",
                "required": False,
                "default": False,
            },
            {
                "name": "branch",
                "type": "string",
                "description": "指定分支（可选）",
                "required": False,
            },
            {
                "name": "repo_path",
                "type": "string",
                "description": "仓库路径（必须位于技能配置的仓库允许根内）",
                "required": False,
            },
        ]
        info.required_params = []
        return info


def create_github_push_skill(allowed_root: Optional[str] = None) -> GitHubPushSkill:
    """创建 GitHub 推送技能实例（allowed_root 限定可操作的仓库根）。"""
    return GitHubPushSkill(allowed_root=allowed_root)


# 便捷函数：一键推送
async def push_to_github(
    message: str = "Update from Neurova", push_to_main: bool = False, repo_path: str = "."
) -> SkillResult:
    """
    便捷函数：一键推送到 GitHub

    Args:
        message: 提交信息
        push_to_main: 是否推送到 main 分支
        repo_path: 仓库路径

    Returns:
        SkillResult: 执行结果
    """
    skill = create_github_push_skill(allowed_root=repo_path)
    params = {"action": "full_push", "message": message, "push_to_main": push_to_main}
    return await skill.execute(params)


# 如果直接运行此文件，演示技能使用
if __name__ == "__main__":
    async def demo():
        """演示技能使用"""
        print("=== GitHub Push Skill 演示 ===")

        # 创建技能实例
        skill = create_github_push_skill()
        print(f"技能名称: {skill.name}")
        print(f"技能描述: {skill.description}")

        # 显示技能信息
        info = skill.get_info()
        print(f"技能标签: {info.tags}")
        print(f"参数列表: {[p.get('name') if isinstance(p, dict) else p for p in info.parameters]}")

        # 示例：获取状态
        print("\n--- 获取 Git 状态 ---")
        status_result = await skill.execute({"action": "status"})
        if status_result.success:
            print(f"工作区状态: {'干净' if status_result.data.get('clean') else '有更改'}")
            print(f"更改文件数: {status_result.data.get('total_files', 0)}")
        else:
            print(f"错误: {status_result.error}")

        print("\n=== 演示完成 ===")

    # 运行演示
    asyncio.run(demo())
