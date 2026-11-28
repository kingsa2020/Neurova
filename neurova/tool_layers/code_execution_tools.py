# -*- coding: utf-8 -*-
"""受限代码执行工具族。"""
import asyncio
import json
import sys
import time
from typing import Dict

from neurova.core.logger import get_logger
from neurova.tool_layers import tool_park
from neurova.tool_layers.tool_unsupported import toolUnsupportedResult

logger = get_logger(__name__)

__all__ = ["CodeExecutionToolsMixin"]


class CodeExecutionToolsMixin:
    async def _execute_run_code(self, params: Dict) -> Dict:
        """
        执行代码（使用 ExecutionLayers Runtime 抽象）

        支持参数:
            code: 要执行的代码字符串
            language: 代码语言（python / shell），默认 python
            runtime_type: 运行时类型（local / docker），默认从 Agent 配置读取
            timeout: 超时秒数，默认 60
            env: 环境变量字典
            cwd: 工作目录
        """
        code = params.get("code", "")
        language = params.get("language", "python")
        # 资源治理 P1-1：用户参 timeout 是执行层旁路——直通容器/本地运行时前
        # 必须经超时策略单源钳进 [1, 800]s（此前 10**9 之类可原样直达）。
        from neurova.core.timeout_policy import clampToolTimeoutSeconds

        timeout = clampToolTimeoutSeconds(params.get("timeout", 60))
        env = params.get("env")
        cwd = params.get("cwd")

        if not code:
            return {"error": "缺少 code 参数"}

        # U5：isolation 档位分派——strong 走容器档（fail-closed），default 原路径不变。
        isolation = str(params.get("isolation") or "default").strip().lower()
        if isolation not in ("default", "strong"):
            return toolUnsupportedResult(
                f"isolation 仅支持 default/strong，得到 {isolation!r}",
                supported=["default", "strong"])
        if isolation == "strong":
            # ContainerSandbox.run_code 是阻塞 subprocess 调用——按"阻塞调用
            # 一律下沉线程池"的仓规下沉，不占事件循环。
            return await asyncio.to_thread(self._runCodeStrongIsolation, code, language, timeout)

        start_time = time.time()

        try:
            # 延迟导入避免循环依赖
            from neurova.execution_layers import (
                LocalExecutor,
                RuntimeFactory,
                RuntimeType,
                get_runtime_manager,
            )

            # 确定运行时类型
            runtime_type_str = params.get("runtime_type", "local")
            runtime_type = RuntimeType.DOCKER if runtime_type_str == "docker" else RuntimeType.LOCAL

            # 尝试从 RuntimeManager 获取已有运行时，否则创建临时的
            runtime_manager = get_runtime_manager()
            runtime = None

            # 查找同类型且空闲的运行时
            for info_dict in runtime_manager.list_active():
                if info_dict.get("runtime_type") == runtime_type.value and info_dict.get("status") == "running":
                    runtime = runtime_manager.get_runtime(info_dict["runtime_id"])
                    break

            # 没有可用运行时，创建临时的
            owns_runtime = False
            if runtime is None:
                if runtime_type == RuntimeType.DOCKER:
                    # 审计 A2：Docker 不可用必须显式失败——原 hasattr 守卫恒
                    # None 后静默回退 LocalExecutor 裸跑并谎报 runtime_type
                    from neurova.sandbox.exec_sandbox import docker_available

                    if not docker_available():
                        return {
                            "success": False,
                            "error": "Docker 运行时不可用（docker info 探测失败），"
                                     "已拒绝本地裸跑。请启动 Docker 或改用 runtime_type=local。",
                            "runtime_type": "docker",
                        }
                    runtime = RuntimeFactory.create(RuntimeType.DOCKER)
                else:
                    runtime = LocalExecutor(runtime_id=f"run_code_{int(time.time())}")
                owns_runtime = True
                started = await runtime.start()
                if not started:
                    return {
                        "success": False,
                        "error": f"{runtime_type.value} 运行时启动失败",
                        "runtime_type": runtime_type.value,
                    }

            try:
                # 构建执行命令
                if language == "python":
                    # 用**本进程那个解释器**，不写字面量 "python"：后者只在 Windows/部分
                    # 发行版上有那个名字；Debian 系的跑测机只有 `python3`，于是同一段
                    # `run_code` 在 CI 上恒 `exit_code=-9`、`error` 里写着 "No such file or
                    # directory: 'python'"——读起来像"沙箱坏了"，其实是"这台机器没有那个别名"。
                    # sys.executable 还有个额外好处：执行环境与本进程的依赖/虚拟环境一致。
                    command = sys.executable
                    args = ["-c", code]
                elif language in ("shell", "bash", "sh"):
                    command = "sh"
                    args = ["-c", code]
                elif language in ("javascript", "js"):
                    # P3-14 对照：JavaScript 执行（node -e 内联）。node 缺席时
                    # 诚实报错（不静默回落 shell）。
                    import shutil as _shutil

                    if _shutil.which("node") is None:
                        return {
                            "success": False,
                            "error": "node 不可用（未安装或不在 PATH）——JavaScript 执行需要 Node.js",
                        }
                    command = "node"
                    args = ["-e", code]
                else:
                    command = language
                    args = [code]

                exec_result = await runtime.exec(
                    command=command,
                    args=args,
                    env=env,
                    cwd=cwd,
                    timeout=timeout,
                )

                duration_ms = (time.time() - start_time) * 1000

                return {
                    "success": exec_result.success,
                    "stdout": exec_result.stdout,
                    "stderr": exec_result.stderr,
                    "exit_code": exec_result.exit_code,
                    "duration_ms": duration_ms,
                    "runtime_type": runtime_type.value,
                    "error": exec_result.error,
                }
            finally:
                if owns_runtime:
                    await runtime.stop()

        except Exception as e:
            duration_ms = (time.time() - start_time) * 1000
            logger.error("代码执行失败: %s", e)
            return {
                "success": False,
                "error": f"代码执行失败: {str(e)}",
                "duration_ms": duration_ms,
            }

    def _runCodeStrongIsolation(self, code: str, language: str, timeout) -> Dict:
        """U5：run_code 的 strong 档——代码在一次性强隔离容器内执行。

        docker 不可用 / 语言不受容器档支持 / 镜像拉取失败，一律结构化
        TOOL_UNSUPPORTED（诚实拒绝），绝不回退本机明文执行。
        """
        from neurova.sandbox.container_sandbox import (
            SandboxImageUnavailable,
            SandboxLanguageUnsupported,
        )

        sandbox, rejection = self._strongIsolationSandbox()
        if rejection is not None:
            return rejection
        try:
            timeout_s = max(1.0, float(timeout))
        except (TypeError, ValueError):
            timeout_s = 60.0
        try:
            sb = sandbox.run_code(code, language=str(language or "python"),
                                  timeout_s=timeout_s)
        except SandboxLanguageUnsupported as exc:
            return toolUnsupportedResult(str(exc), supported=["python"])
        except SandboxImageUnavailable as exc:
            return toolUnsupportedResult(str(exc))
        if not sb.enforced:
            # enforced=False = 没有真正在隔离容器里跑过——按未支持拒绝，不冒充成功
            return toolUnsupportedResult(sb.detail or "容器档未能提供隔离执行")
        succeeded = sb.exit_code == 0
        return {
            "success": succeeded,
            "stdout": sb.stdout,
            "stderr": sb.stderr,
            "exit_code": sb.exit_code,
            "duration_ms": sb.duration_ms,
            "runtime_type": sb.backend,
            "isolation": "strong",
            "enforced": True,
            "timed_out": sb.timed_out,
            "error": None if succeeded else (sb.stderr or f"exit_code={sb.exit_code}"),
        }


    def _execCommandStrongIsolation(self, command: str, timeout) -> Dict:
        """U5：exec_command 的 strong 档——shell 命令在一次性强隔离容器内执行。

        容器档语言面是 python：把 shell 命令包进一段受控 python wrapper
        （容器内 ``sh -c`` 执行，stdout/stderr/exit_code 以 JSON 回传）。
        docker 不可用 → 结构化 TOOL_UNSUPPORTED，不回退本机明文执行。
        """
        import json as _json

        from neurova.sandbox.container_sandbox import (
            SandboxImageUnavailable,
            SandboxLanguageUnsupported,
        )

        sandbox, rejection = self._strongIsolationSandbox()
        if rejection is not None:
            return rejection
        try:
            inner_timeout_s = min(max(5.0, float(timeout)), tool_park.parkMaxSeconds())
        except (TypeError, ValueError):
            inner_timeout_s = 60.0
        snippet = (
            "import json, subprocess\n"
            f"cmd = {_json.dumps(command)}\n"
            "try:\n"
            f"    p = subprocess.run(['sh', '-c', cmd], capture_output=True, text=True,"
            f" timeout={inner_timeout_s})\n"
            "    print(json.dumps({'returncode': p.returncode, 'stdout': p.stdout,"
            " 'stderr': p.stderr, 'timed_out': False}))\n"
            "except subprocess.TimeoutExpired as e:\n"
            "    out = e.stdout if isinstance(e.stdout, str) else (e.stdout or b'').decode('utf-8', 'replace')\n"
            "    err = e.stderr if isinstance(e.stderr, str) else (e.stderr or b'').decode('utf-8', 'replace')\n"
            "    print(json.dumps({'returncode': -1, 'stdout': out, 'stderr': err,"
            " 'timed_out': True}))\n"
        )
        try:
            sb = sandbox.run_code(snippet, language="python",
                                  timeout_s=inner_timeout_s + 15.0)
        except SandboxLanguageUnsupported as exc:  # pragma: no cover - wrapper 恒为 python
            return toolUnsupportedResult(str(exc), supported=["python"])
        except SandboxImageUnavailable as exc:
            return toolUnsupportedResult(str(exc))
        if not sb.enforced:
            return toolUnsupportedResult(sb.detail or "容器档未能提供隔离执行")
        payload = {}
        try:
            payload = json.loads((sb.stdout or "").strip() or "{}")
        except (json.JSONDecodeError, ValueError):
            payload = {}
        stdout = str(payload.get("stdout") or "")
        stderr = str(payload.get("stderr") or "")
        exitCode = int(payload.get("returncode") if isinstance(payload.get("returncode"), int)
                       else sb.exit_code)
        timedOut = bool(payload.get("timed_out")) or sb.timed_out
        return {
            "status": "completed",
            "exit_code": exitCode,
            "output": (stdout + stderr) if (stdout and stderr) else (stdout or stderr),
            "stdout": stdout,
            "stderr": stderr,
            "truncated": False,
            "command": command,
            "isolation": "strong",
            "enforced": True,
            "runtime_type": sb.backend,
            "timed_out": timedOut,
            "success": exitCode == 0 and not timedOut,
            "error": (f"容器内命令超时（{inner_timeout_s}s）" if timedOut
                      else (stderr or None) if exitCode != 0 else None),
        }
