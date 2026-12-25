"""Windows Sandbox 会话提供者

生成 .wsb 配置（挂载 guest agent 启动命令 + 共享目录），经 WindowsSandbox.Client
拉起一次性隔离桌面，返回指向来宾 guest agent 的 DesktopSession。用完即毁（Sandbox
天然全重置）。

真机拉起依赖 Win Pro + 虚拟化，本模块把**可机械验证的部分**（wsb XML 生成、端口/
token 注入、生命周期状态机）做实；subprocess 启动器可注入，真实 sandbox.exe 拉起
留待人工真机验收（立项书 RS-1 验收判据）。

§3.3-4 修复：一次性 token 不再明文进 .wsb 的 LogonCommand / 来宾命令行——改为写入
仅当前用户可读的临时 token 文件（0600），以只读映射目录挂进来宾，来宾经
`--token-file` 读取；destroy 时随 .wsb 一同清除。
"""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from xml.sax.saxutils import escape as _xmlEscape

from neurova.core.logger import get_logger
from neurova.computer_use.session_pool import DesktopSession, SessionProvider
from neurova.sandbox.exec_sandbox import killProcessTree

logger = get_logger(__name__)

DEFAULT_GUEST_PORT = 8765

_WSB_TEMPLATE = """<Configuration>
  <VGpu>Disable</VGpu>
  <Networking>Enable</Networking>
  <MappedFolders>
    <MappedFolder>
      <HostFolder>{shared_dir}</HostFolder>
      <SandboxFolder>C:\\NeurovaRepo</SandboxFolder>
      <ReadOnly>true</ReadOnly>
    </MappedFolder>
    <MappedFolder>
      <HostFolder>{token_dir}</HostFolder>
      <SandboxFolder>C:\\NeurovaToken</SandboxFolder>
      <ReadOnly>true</ReadOnly>
    </MappedFolder>
  </MappedFolders>
  <LogonCommands>
    <SynchronousCommand LogonCommand="true">
      <CommandLine>cmd /c start /min python C:\\NeurovaRepo\\neurova\\guest_agent\\run_guest_agent.py --host 0.0.0.0 --port {port} --token-file C:\\NeurovaToken\\token.txt</CommandLine>
    </SynchronousCommand>
  </LogonCommands>
</Configuration>
"""

#: 默认映射仓根：HostFolder 必须真实存在且包含 neurova/guest_agent/run_guest_agent.py
_DEFAULT_SHARED_DIR = str(Path(__file__).resolve().parents[2])


class WindowsSandboxProvider(SessionProvider):
    """Windows Sandbox 一次性桌面提供者。"""

    def __init__(
        self,
        *,
        guest_port: int = DEFAULT_GUEST_PORT,
        guest_host: Optional[str] = None,
        shared_dir: str = _DEFAULT_SHARED_DIR,
        sandbox_exe: str = "C:\\Windows\\System32\\WindowsSandbox.Client.exe",
        runner: Optional[Callable[..., Any]] = None,
    ):
        self._port = guest_port
        # Windows Sandbox 有独立网络命名空间：宿主必须配可路由的来宾地址/端口转发，
        # 不能假设 127.0.0.1 可达。显式配置优先（env NEUROVA_SANDBOX_GUEST_HOST）。
        self._guest_host = (
            guest_host
            or os.environ.get("NEUROVA_SANDBOX_GUEST_HOST", "").strip()
            or "127.0.0.1"
        )
        self._shared_dir = shared_dir
        self._exe = sandbox_exe
        # runner 注入：默认 subprocess.Popen，测试用假 runner
        self._runner = runner or subprocess.Popen
        self._procs: Dict[str, Any] = {}
        self._wsb_paths: Dict[str, str] = {}
        self._tokenDirs: Dict[str, str] = {}

    @property
    def base_url(self) -> str:
        return f"http://{self._guest_host}:{self._port}"

    def build_wsb(self, token: str = "", token_dir: Optional[str] = None) -> str:
        """生成 .wsb 配置文本（确定性；token 值不进 XML，只经只读映射文件下发）。"""
        return _WSB_TEMPLATE.format(
            shared_dir=_xmlEscape(str(self._shared_dir)),
            token_dir=_xmlEscape(str(token_dir or r"C:\NeurovaToken")),
            port=self._port,
        )

    def _writeTokenFile(self, token: str, tokenDir: str) -> str:
        os.makedirs(tokenDir, exist_ok=True)
        tokenPath = os.path.join(tokenDir, "token.txt")
        with open(tokenPath, "w", encoding="utf-8") as f:
            f.write(token)
        try:
            os.chmod(tokenPath, 0o600)
        except OSError:
            pass
        return tokenPath

    def create(self, user_id: str) -> DesktopSession:
        token = secrets.token_urlsafe(16)
        tokenDir = tempfile.mkdtemp(prefix="nvguest-token-")
        try:
            self._writeTokenFile(token, tokenDir)
            wsb = self.build_wsb(token, token_dir=tokenDir)
            name = f"neurova-guest-{user_id}-{secrets.token_hex(3)}"
            # 真实环境：写 wsb 文件 + 拉起 sandbox；此处经注入 runner 执行
            try:
                proc, path = self._launch(name, wsb)
            except Exception as e:  # noqa: BLE001
                logger.warning("Windows Sandbox 拉起失败（user=%s）: %s", user_id, e)
                raise
        except Exception:
            shutil.rmtree(tokenDir, ignore_errors=True)
            raise
        sid = name
        self._procs[sid] = proc
        self._wsb_paths[sid] = path
        self._tokenDirs[sid] = tokenDir
        return DesktopSession(
            session_id=sid,
            base_url=self.base_url,
            token=token,
            user_id=user_id,
        )

    def _launch(self, name: str, wsb: str) -> tuple:
        path = os.path.join(tempfile.gettempdir(), f"{name}.wsb")
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(wsb)
            return self._runner([self._exe, path]), path
        except Exception as launchError:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError as cleanupError:
                logger.debug("sandbox wsb 清理失败（忽略）: %s", cleanupError)
            raise launchError

    def destroy(self, session: DesktopSession) -> None:
        proc = self._procs.pop(session.session_id, None)
        if proc is not None:
            try:
                killProcessTree(proc)
            except Exception:
                if hasattr(proc, "terminate"):
                    try:
                        proc.terminate()
                    except Exception as e:  # noqa: BLE001
                        logger.debug("sandbox 终止失败（忽略）: %s", e)
        path = self._wsb_paths.pop(session.session_id, "")
        if path:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError as e:
                logger.debug("sandbox wsb 清理失败（忽略）: %s", e)
        tokenDir = self._tokenDirs.pop(session.session_id, "")
        if tokenDir:
            shutil.rmtree(tokenDir, ignore_errors=True)
