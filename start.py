#!/usr/bin/env python3
"""
Neurova 统一启动脚本
====================

启动前后端服务：
- 后端: FastAPI (端口 9527)
- 前端: Vite Dev Server (端口 8100)
- CLI:  命令行聊天客户端

环境要求:
- Python >= 3.10
- 虚拟环境 (.venv) 已创建

启动时自动检查环境，如不满足则自动执行一键安装（已安装的跳过）。
支持 Windows / Linux / macOS 跨平台运行。

使用方式（AGENTS.md §0：解释器唯一口径是项目 .venv）:
    Windows:   .venv\\Scripts\\python.exe start.py   [选项]
    Linux/Mac: .venv/bin/python start.py           [选项]
    或一键入口: start.bat / ./start.sh（内部固定优先选项目 .venv）

    以宿主 Python 调用时，start.py 会在加载 .env / 导入项目模块之前先自动重执行
    到项目 .venv（缺失则先经 install.py 自愈），因此参数写法不变：
    start.py                     # 同时启动前后端 (默认，自动检查环境)
    start.py --backend           # 仅启动后端
    start.py --frontend          # 仅启动前端
    start.py --prod              # 生产模式（仅后端，服务静态文件）
    start.py --cli               # 启动后端 + CLI 聊天
    start.py --chat              # 启动前后端 + 自动打开浏览器
    start.py --restart           # 交互式重启前后端
    start.py --force-restart     # 强制重启（跳过确认 + 强制释放端口）
    start.py --restart --backend # 仅重启后端
    start.py --check             # 仅检查服务状态
    start.py --skip-install      # 跳过自动环境检查
"""

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

# 本启动器全程往终端念中文（进度条、[OK]/[ERROR] 行）。Windows 默认 cp936 控制台上
# 不钉这一行，任何一句 print 都会抛 UnicodeEncodeError 把启动流程自己打断——
# 报错指向输出编码而不是被诊断的行为，且下面 import 的 `scripts/*` 显示面也一起遭殃。
# 被 import 的模块不自己钉（那会劫持导入方的流），钉 stdout 是**进程所有者**的责任。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# 添加项目路径
sys.path.insert(0, str(Path(__file__).parent.resolve()))

# 项目解释器（AGENTS.md §0）与启动环境单源：解释器路径/探测/重执行判据统一来自
# neurova.core.server_bootstrap，start.py / start_server.py / cli.py / scripts.config
# 全部消费同一份，不在各入口各写一套平台分支。
from neurova.core.config import clearProxyEnv, loadEnvFile
from neurova.core.server_bootstrap import (
    isSameInterpreter,
    probeProjectInterpreter,
    projectVenvDir,
    projectVenvPython,
    reexecIntoProjectInterpreter,
)
from scripts.common import print_logo, c, Colors, ProgressBar

ROOT_DIR = Path(__file__).resolve().parent
VENV_DIR = projectVenvDir(ROOT_DIR)


def get_venv_python() -> Path:
    """项目 .venv 解释器路径（平台差异由 server_bootstrap 单源定义）。"""
    return projectVenvPython(VENV_DIR)


def _rotateLogFile(path: Path, max_bytes: int, backups: int, *, logFailure: bool) -> None:
    try:
        if not path.exists() or path.stat().st_size < max_bytes:
            return
        oldest = path.with_name(f"{path.name}.{backups}")
        oldest.unlink(missing_ok=True)
        for i in range(backups - 1, 0, -1):
            src = path.with_name(f"{path.name}.{i}")
            if src.exists():
                os.replace(src, path.with_name(f"{path.name}.{i + 1}"))
        os.replace(path, path.with_name(f"{path.name}.1"))
    except Exception as exc:
        # 轮转失败不阻塞启动，但必须留痕（A01-03：静默吞掉会让 20MB 上限悄悄失效）。
        # 错误路径禁止再触发 launcher.log 轮转：那会在轮转再次失败时递归到栈溢出。
        if logFailure:
            _appendLauncherLog(f"[launcher] 日志轮转失败: {type(exc).__name__}: {exc}")


def _rotate_log_file(path: Path, max_bytes: int = 20 * 1024 * 1024, backups: int = 3) -> None:
    """资源修复: 日志单文件只增不减, 长跑后磁盘无界增长。
    启动时若超出阈值则轮转: server.log → .1 → .2 → .3, 最旧丢弃。"""
    _rotateLogFile(path, max_bytes, backups, logFailure=True)


def _appendLauncherLog(message: str) -> None:
    """快速退出路径取证：_mirror_console_log 生效前也把原因落到 launcher.log。

    2026-12-09 闪退事故：.venv 被清空后入口守卫只打三行控制台就 Exit 1，
    而镜像写在守卫之后——logs/launcher.log 全空，窗口一关现场不可归案。
    日志不可写只丢证据，不改变启动行为（与轮转同姿态：不阻塞）。
    """
    try:
        log_dir = ROOT_DIR / "logs"
        log_dir.mkdir(exist_ok=True)
        path = log_dir / "launcher.log"
        _rotateLogFile(path, 20 * 1024 * 1024, 3, logFailure=False)
        with open(path, "a", encoding="utf-8", errors="replace") as fh:
            fh.write(message.rstrip("\n") + "\n")
    except OSError:
        pass


def _runProjectInstaller(reason: str) -> bool:
    """用项目 install.py 自动补全 venv/Python 依赖；返回是否成功。

    只传跳过可选资产的开关：启动修复只补解释器与运行期依赖，不触发
    模型/前端/浏览器下载（那三件各自有显式安装入口）。
    """
    install_script = ROOT_DIR / "install.py"
    print(f"\n  {c('!', Colors.YELLOW)} {reason}，正在自动执行 install.py 修复...")
    _appendLauncherLog(f"[launcher] {reason}，自动执行 install.py")
    if not install_script.exists():
        print(f"  {c('✗', Colors.RED)} 安装脚本不存在: {install_script}")
        _appendLauncherLog(f"[launcher] install.py 不存在: {install_script}")
        return False
    try:
        result = subprocess.run(
            [
                sys.executable, str(install_script), "--lang", "zh",
                "--skip-models", "--skip-asr", "--skip-frontend", "--skip-browser",
            ],
            cwd=str(ROOT_DIR),
            check=False,
        )
    except OSError as exc:
        print(f"  {c('✗', Colors.RED)} install.py 启动失败: {exc}")
        _appendLauncherLog(f"[launcher] install.py 启动失败: {exc}")
        return False
    _appendLauncherLog(f"[launcher] install.py 退出码: {result.returncode}")
    if result.returncode != 0:
        print(f"  {c('✗', Colors.RED)} install.py 退出码 {result.returncode}")
        return False
    return True


def _probeVenvInterpreter(venv_python: Path) -> bool:
    """venv 解释器可用判据：委托 server_bootstrap 单源（30s 超时防挂死启动器）。"""
    return probeProjectInterpreter(venv_python, timeout=30)


def _quarantineBrokenVenv(venv_python: Path) -> None:
    """venv 目录非空但解释器不可用时，改名保留现场，让 install.py 重建。

    空目录直接交给 python -m venv 覆写即可，不必改名；非空坏件若不挪开，
    install.py 会因解释器路径已存在而跳过创建，修复永远不生效。
    安全闸：只有被探测的解释器确实位于 VENV_DIR 内才改名——否则
    （测试替换 get_venv_python、或自定义解释器路径）挪动 .venv 会误伤真环境。
    """
    try:
        resolved_venv = VENV_DIR.resolve()
        resolved_python = Path(venv_python).resolve()
        if resolved_venv not in resolved_python.parents:
            _appendLauncherLog(
                f"[launcher] 解释器不在项目 .venv 下，跳过改名: {venv_python}"
            )
            return
        if not VENV_DIR.exists() or not any(VENV_DIR.iterdir()):
            return
        backup = VENV_DIR.with_name(
            f"{VENV_DIR.name}.broken-{time.strftime('%Y%m%d%H%M%S')}"
        )
        VENV_DIR.rename(backup)
        _appendLauncherLog(f"[launcher] 损坏的 .venv 已改名保留: {backup.name}")
    except OSError as exc:
        _appendLauncherLog(f"[launcher] 损坏的 .venv 无法改名: {exc}")


def _ensureProjectInterpreter() -> None:
    """启动器自身也只允许项目 .venv；缺失/损坏时先自动补全再重执行。

    首次启动（或 .venv 被清空/损坏）不再三行报错走人：先按项目安装器
    install.py 补 venv 与运行期依赖，成功后再重执行到项目解释器；
    补全失败保持诚实 Exit 1，并把原因写进 logs/launcher.log。
    已在项目解释器内运行时直接返回——不再为确认自己起子进程探测。
    """
    venv_python = get_venv_python()
    if isSameInterpreter(sys.executable, venv_python):
        return
    if not _probeVenvInterpreter(venv_python):
        _appendLauncherLog(f"[launcher] 项目虚拟环境不可用: {venv_python}")
        _quarantineBrokenVenv(venv_python)
        if not _runProjectInstaller("项目虚拟环境缺失或不完整"):
            print(f"\n  {c('✗', Colors.RED)} 自动补全失败，无法启动项目解释器。")
            print(f"  请手动运行: {c('python install.py', Colors.BOLD)}")
            _appendLauncherLog("[launcher] 自动补全失败，启动中止")
            raise SystemExit(1)
        venv_python = get_venv_python()
        if not _probeVenvInterpreter(venv_python):
            print(f"\n  {c('✗', Colors.RED)} install.py 完成后虚拟环境仍不可用: {venv_python}")
            print("  请检查安装日志后重试。")
            _appendLauncherLog("[launcher] install.py 完成后虚拟环境仍不可用")
            raise SystemExit(1)

    script = str(Path(__file__).resolve())
    try:
        reexecIntoProjectInterpreter(
            venv_python,
            script,
            sys.argv[1:],
            cwd=str(Path(script).parent),
        )
    except OSError as exc:
        print(f"\n  {c('✗', Colors.RED)} 项目解释器无法运行: {venv_python} ({exc})")
        _appendLauncherLog(f"[launcher] 项目解释器重执行失败: {exc}")
        raise SystemExit(1)


if __name__ == "__main__":
    # 必须先于 .env 加载与 scripts.* 导入：此后整段启动流程（含依赖检查、子进程）
    # 都跑在项目 .venv 里，宿主 Python 只负责把进程交给它。
    _ensureProjectInterpreter()

# OPS-02 / OPS-04：.env 必须在 scripts.config 求值前加载（BACKEND_PORT 等模块级常量
# 在 import 期就读取环境变量）；代理变量在启动器进程内清一次，子进程继承的就是干净环境。
# 显式进程环境优先于 .env（loadEnvFile -> python-dotenv override=False），CLI 参数优先于两者。
loadEnvFile(Path(__file__).resolve().parent / ".env")
clearProxyEnv()

from scripts.config import (
    FRONTEND_DIR, BACKEND_PORT, FRONTEND_PORT,
    get_backend_script, is_venv_available,
    is_frontend_available, frontendInstallArgv,
)
from scripts.port_utils import (
    check_port, kill_port, wait_for_port, get_processes_by_port, wait_for_port_free,
    terminate_process_tree,
)
from scripts.health_check import (
    health_check, wait_for_server, check_all_services, print_services_status,
)


# ═══════════════════════════════════════════════════════════════
# 服务启动
# ═══════════════════════════════════════════════════════════════

def _terminateProcessTree(proc) -> None:
    """终止本次启动器拉起的子进程整棵树。

    Windows 下 `.venv` 的 python 是重定向壳：只 terminate 壳进程会留下真正的
    uvicorn 子进程继续占端口，所以交给 port_utils 的树回收入口连子进程一起收。
    """
    if proc.poll() is not None:
        return
    pid = getattr(proc, "pid", None)
    if sys.platform == "win32" and isinstance(pid, int):
        terminate_process_tree(pid)
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


def _stopSpawnedProcesses(processes) -> None:
    """启动失败时只回收本次拉起的子进程（含日志句柄），不碰其它监听者。

    旧实现在等待失败后直接 return 1，子进程留在后台成为孤儿；下一次启动又会
    在端口上撞出第二个后端。清理只作用于自己 spawn 的进程，避免误杀已有实例。
    """
    for _name, proc, log_fh in processes:
        try:
            if proc.poll() is None:
                _terminateProcessTree(proc)
        except Exception:
            pass
        finally:
            if log_fh:
                try:
                    log_fh.close()
                except Exception:
                    pass


def _backendExitServedExternally(name: str, proc, port: int) -> bool:
    """自己拉起的 Backend 异常退出、但端口上已有健康后端在服务 → 视为可沿用。

    典型场景：旧后端仍在初始化时用户重跑启动器，第二个后端完整装配后 bind 失败
    以退出码 3 结束；此时端口上是先到的健康实例，清场 kill_port 会把它一起杀掉。
    判据只认「非零退出 + /health 可达」，正常退出/前端进程一律不采用。
    """
    if "Backend" not in name:
        return False
    code = proc.poll()
    if code in (None, 0):
        return False
    return bool(health_check(port=port))


def _get_backend_python() -> list:
    """获取后端 Python 命令——只允许项目 .venv（AGENTS.md §0）。

    旧形态在 venv 缺失时静默回退 `sys.executable`：系统 Python 恰好装了
    fastapi 就能把服务拉起来，而缺的依赖（prometheus-client / jwt /
    langchain 系列）留到运行期才爆——端点注册表缺角、鉴权面静默降级、
    LLM 客户端退化，日志读数全像"本项目坏了"却查不到启动错。现改为
    启动期显式报错退出，把"先建 .venv"这件事提前暴露。
    """
    venv_python = get_venv_python()
    if venv_python.exists():
        return [str(venv_python)]
    print(f"\n  {c('✗', Colors.RED)} 项目虚拟环境缺失: {venv_python}")
    print(f"  {c('!', Colors.YELLOW)} 后端只允许用项目 .venv 解释器启动——"
          f"系统 Python 缺 prometheus-client/jwt/langchain 等依赖时会静默降级。")
    print(f"  请先运行: {c('python install.py', Colors.BOLD)} 创建虚拟环境后重试。")
    # 2026-12-09 闪退取证：本函数在 _mirror_console_log() 之前被调用，若只 print，
    # 窗口一关现场即灭。此路径必须自带落盘，launcher.log 才有「为什么没起来」。
    _appendLauncherLog(
        f"[launcher] 项目虚拟环境缺失: {venv_python}\n"
        "[launcher] 后端只允许用项目 .venv 解释器启动——"
        "系统 Python 缺 prometheus-client/jwt/langchain 等依赖时会静默降级。"
    )
    raise SystemExit(1)


def _mirror_console_log():
    """取证修复（2026-09-16 "依旧闪退"排查）：start.py 自身输出此前只进控制台，
    窗口随进程退出即灭——快速退出路径（服务已在运行/后端启动失败/子进程停止
    触发清场）里用户永远读不到原因，闪退故障无法归案。镜像写入
    logs/launcher.log（append + 启动轮转，与 server.log 同因同法）。"""
    try:
        log_dir = ROOT_DIR / "logs"
        log_dir.mkdir(exist_ok=True)
        path = log_dir / "launcher.log"
        _rotate_log_file(path)
        fh = open(path, "a", encoding="utf-8", errors="replace")
    except OSError:
        return None

    class _Tee:
        def __init__(self, stream, file):
            self._stream, self._file = stream, file

        def write(self, data):
            try:
                self._stream.write(data)
            except Exception:
                pass
            try:
                self._file.write(data)
                self._file.flush()
            except Exception:
                pass

        def flush(self):
            for s in (self._stream, self._file):
                try:
                    s.flush()
                except Exception:
                    pass

        def isatty(self):
            return self._stream.isatty()

        def fileno(self):
            return self._stream.fileno()

    sys.stdout = _Tee(sys.stdout, fh)
    sys.stderr = _Tee(sys.stderr, fh)
    return fh


def _close_console_mirror(fh) -> None:
    if fh is None:
        return
    for attr in ("stdout", "stderr"):
        inner = getattr(getattr(sys, attr, None), "_stream", None)
        if inner is not None:
            setattr(sys, attr, inner)
    try:
        fh.close()
    except Exception:
        pass


def start_backend(port: int = BACKEND_PORT, log_file: str = None, host: str = None) -> tuple:
    """
    启动后端服务器

    Args:
        port: 后端端口
        log_file: 日志文件名，写入 logs/{log_file}。传 None 则不重定向（输出到控制台）。
        host: 监听地址覆盖（None = 沿用环境/`.env`；CLI --host 显式优先）

    Returns:
        tuple: (subprocess.Popen 进程, 日志文件句柄 或 None)
    """
    print(f"\n  {c('▸', Colors.CYAN)} {c('启动后端服务', Colors.BOLD)}")
    print(f"    地址: {c(f'http://localhost:{port}', Colors.SKY_BLUE_BRIGHT)}")
    print(f"    健康检查: {c(f'http://localhost:{port}/health', Colors.SKY_BLUE_BRIGHT)}")
    print()

    env = os.environ.copy()
    env["NEUROVA_PORT"] = str(port)
    if host:
        env["NEUROVA_HOST"] = host

    # Bug S-4 修复: 支持 log_file=None，此时不打开日志文件，输出到控制台
    stdout_target = None
    if log_file:
        log_dir = ROOT_DIR / "logs"
        log_dir.mkdir(exist_ok=True)
        _rotate_log_file(log_dir / log_file)
        # append 而非 "w"：旧模式每次重启清空 server.log，重启前窗口的
        # 故障现场（扫码/渠道连接记录）随之丢失，事后无法取证
        # （2026-09-15 QQ 扫码排查实坑）；无界增长已由 _rotate_log_file 兜住
        stdout_target = open(log_dir / log_file, "a", encoding="utf-8")

    cmd = _get_backend_python() + [str(get_backend_script())]

    kwargs = {
        "cwd": str(ROOT_DIR),
        "env": env,
    }

    if stdout_target:
        kwargs["stdout"] = stdout_target
        kwargs["stderr"] = subprocess.STDOUT

    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    return subprocess.Popen(cmd, **kwargs), stdout_target


def start_frontend(port: int = FRONTEND_PORT, open_browser: bool = False) -> subprocess.Popen:
    """
    启动前端开发服务器
    
    Args:
        port: 前端端口
        open_browser: 是否在服务就绪后自动打开浏览器
        
    Returns:
        subprocess.Popen: 前端进程
    """
    print(f"\n  {c('▸', Colors.CYAN)} {c('启动前端服务', Colors.BOLD)}")
    print(f"    地址: {c(f'http://localhost:{port}', Colors.SKY_BLUE_BRIGHT)}")
    print(f"    API 代理: {c(f'http://localhost:{BACKEND_PORT}', Colors.SKY_BLUE_BRIGHT)}")
    print()

    if not is_frontend_available():
        print(f"  {c('✗', Colors.RED)} 前端目录不存在或缺少 package.json: {FRONTEND_DIR}")
        return None

    cmd = ["npm", "run", "dev", "--", "--port", str(port)]
    
    kwargs = {
        "cwd": str(FRONTEND_DIR),
        "shell": True,
    }
    
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    proc = subprocess.Popen(cmd, **kwargs)
    
    # 自动打开浏览器
    if open_browser:
        _open_chat_browser(port)
    
    return proc


def _open_chat_browser(port: int = FRONTEND_PORT):
    """等待前端就绪后自动打开浏览器"""
    url = f"http://localhost:{port}"
    print(f"  {c('▸', Colors.CYAN)} 等待前端就绪...")
    
    # 等待前端服务启动（最多 60 秒）
    # 同时尝试 IPv4 和 IPv6，因为 Vite 可能只监听其中一个
    for i in range(60):
        try:
            import socket
            connected = False
            for family in (socket.AF_INET, socket.AF_INET6):
                try:
                    sock = socket.socket(family, socket.SOCK_STREAM)
                    sock.settimeout(1)
                    host = '127.0.0.1' if family == socket.AF_INET else '::1'
                    result = sock.connect_ex((host, port))
                    sock.close()
                    if result == 0:
                        connected = True
                        break
                except OSError:
                    pass
            if connected:
                print(f"  {c('✓', Colors.GREEN)} 前端已就绪，正在打开浏览器...")
                webbrowser.open(url)
                return
        except Exception:
            pass
        time.sleep(1)
    
    print(f"  {c('!', Colors.YELLOW)} 前端启动超时，请手动打开: {url}")


def start_prod(host: str = None) -> tuple:
    """
    生产模式：后端服务静态文件
    
    Returns:
        tuple: (process, log_file_handle)
    """
    print(f"\n  {c('▸', Colors.CYAN)} {c('启动 Neurova (生产模式)', Colors.BOLD)}")
    print(f"    地址: {c(f'http://localhost:{BACKEND_PORT}', Colors.SKY_BLUE_BRIGHT)}")
    print()

    # 复制前端构建产物到后端静态目录
    static_dir = ROOT_DIR / "neurova" / "static"
    dist_dir = FRONTEND_DIR / "dist"

    if dist_dir.exists():
        import shutil
        if static_dir.exists():
            shutil.rmtree(static_dir)
        shutil.copytree(dist_dir, static_dir)
        print(f"  {c('✓', Colors.GREEN)} 前端文件已复制到 {static_dir}")

    return start_backend(BACKEND_PORT, log_file="server.log", host=host)


# ═══════════════════════════════════════════════════════════════
# 重启服务
# ═══════════════════════════════════════════════════════════════

def _show_service_status():
    """显示当前服务运行状态"""
    services = check_all_services()

    backend = services["backend"]
    frontend = services["frontend"]

    if backend["occupied"]:
        pids = get_processes_by_port(backend["port"])
        pid_str = f", PID: {pids[0]}" if pids else ""
        print(f"  {c('后端', Colors.BOLD)} (端口 {backend['port']}): "
              f"{c('运行中', Colors.GREEN)}{pid_str}")
    else:
        print(f"  {c('后端', Colors.BOLD)} (端口 {backend['port']}): "
              f"{c('未启动', Colors.RED)}")

    if frontend["occupied"]:
        pids = get_processes_by_port(frontend["port"])
        pid_str = f", PID: {pids[0]}" if pids else ""
        print(f"  {c('前端', Colors.BOLD)} (端口 {frontend['port']}): "
              f"{c('运行中', Colors.GREEN)}{pid_str}")
    else:
        print(f"  {c('前端', Colors.BOLD)} (端口 {frontend['port']}): "
              f"{c('未启动', Colors.RED)}")


def restart_services(
    restart_backend: bool = True,
    restart_frontend: bool = True,
    backend_port: int = BACKEND_PORT,
    frontend_port: int = FRONTEND_PORT,
    auto_yes: bool = False,
    host: str = None,
) -> int:
    """
    交互式重启服务

    Args:
        restart_backend: 是否重启后端
        restart_frontend: 是否重启前端
        backend_port: 后端端口
        frontend_port: 前端端口

    Returns:
        int: 退出码
    """
    services = check_all_services()

    # Bug S-1 修复: 在函数作用域内定义 processes，避免 NameError
    # 原代码在"没有需要停止的服务"分支引用 processes，但该变量未定义
    processes = []  # [(name, process, log_handle)]

    # 确定需要停止的服务
    need_stop_backend = restart_backend and services["backend"]["occupied"]
    need_stop_frontend = restart_frontend and services["frontend"]["occupied"]

    # 如果没有需要停止的服务，直接启动
    if not need_stop_backend and not need_stop_frontend:
        print(f"  {c('▸', Colors.CYAN)} 没有运行中的服务，直接启动...\n")
        # 启动慢根修（2026-09-16）：前后端并行拉起，wait_for_server 不再挡在前端之前
        backend_proc = log_fh = None
        if restart_backend:
            if not _requirePythonDeps():
                return 1
            backend_proc, log_fh = start_backend(backend_port, log_file="server.log", host=host)
        if restart_frontend:
            check_node_deps()
            proc = start_frontend(frontend_port)
            if proc:
                processes.append(("Frontend", proc, None))
        if restart_backend:
            if not wait_for_server(port=backend_port):
                if backend_proc.poll() is not None:
                    print(f"  {c('✗', Colors.RED)} 后端进程已退出 (退出码: {backend_proc.returncode})")
                else:
                    print(f"  {c('✗', Colors.RED)} 后端启动超时")
                print(f"  请检查日志: logs/server.log")
                _stopSpawnedProcesses([("Backend", backend_proc, log_fh), *processes])
                return 1
            processes.append(("Backend", backend_proc, log_fh))
        print(f"\n  {c('✓', Colors.GREEN)} 服务已启动")
        return 0

    # 显示当前状态
    print(f"\n  {c('当前服务状态:', Colors.SKY_BLUE_BRIGHT)}")
    _show_service_status()
    print()

    # 确认操作
    targets = []
    if need_stop_backend:
        targets.append("后端")
    if need_stop_frontend:
        targets.append("前端")
    target_str = " + ".join(targets)
    confirm = "y"
    if not auto_yes:
        confirm = input(f"  是否重启 {c(target_str, Colors.BOLD)}? (Y/n): ").strip().lower()
    if confirm and confirm != "y":
        print(f"\n  {c('已取消', Colors.YELLOW)}")
        return 0

    print()

    # 停止服务
    if need_stop_backend:
        print(f"  {c('▸', Colors.CYAN)} {c('停止后端', Colors.BOLD)} ...")
        kill_port(backend_port)
        wait_for_port_free(backend_port, timeout=10)
        print()

    if need_stop_frontend:
        print(f"  {c('▸', Colors.CYAN)} {c('停止前端', Colors.BOLD)} ...")
        kill_port(frontend_port)
        # Bug S-2 修复: 删除原代码中按进程映像名杀全部 Node 进程的 Windows 命令
        # 原代码会误杀系统上所有 Node 进程（VSCode、其他 dev server、Discord 等）
        # 现在只用 kill_port(frontend_port) 精准释放端口，跨平台且不误杀
        wait_for_port_free(frontend_port, timeout=10)
        print()

    # 启动服务（启动慢根修 2026-09-16：并行拉起；浏览器待后端就绪后再开，旧语义保持）
    if restart_backend:
        print(f"  {c('▸', Colors.CYAN)} {c('启动后端', Colors.BOLD)} (端口 {backend_port}) ...")
        if not _requirePythonDeps():
            return 1
        proc, log_fh = start_backend(backend_port, log_file="server.log", host=host)

    if restart_frontend:
        print(f"  {c('▸', Colors.CYAN)} {c('启动前端', Colors.BOLD)} (端口 {frontend_port}) ...")
        check_node_deps()
        fe_proc = start_frontend(frontend_port)

    if restart_backend:
        # 等待后端就绪，同时检测进程是否存活
        if not wait_for_server(port=backend_port):
            # 进程可能已崩溃，检查是否还活着
            if proc.poll() is not None:
                print(f"  {c('✗', Colors.RED)} 后端进程已退出 (退出码: {proc.returncode})")
                print(f"  请检查日志: logs/server.log")
            else:
                print(f"  {c('✗', Colors.RED)} 后端启动超时，请检查日志: logs/server.log")
            _stopSpawnedProcesses([("Backend", proc, log_fh)])
            return 1
        print(f"  {c('✓', Colors.GREEN)} 后端已就绪\n")

    if restart_frontend:
        # _open_chat_browser 自带端口轮询（最多 60s），替代旧 sleep(3)+open_browser 内开
        if fe_proc:
            _open_chat_browser(frontend_port)
            print(f"  {c('✓', Colors.GREEN)} 前端已就绪\n")

    print(f"  {c('═' * 50, Colors.DIM)}")
    print(f"  {c('重启完成!', Colors.GREEN)}")
    print(f"  后端: http://localhost:{backend_port}")
    print(f"  前端: http://localhost:{frontend_port}")
    print(f"  {c('═' * 50, Colors.DIM)}\n")

    return 0


# ═══════════════════════════════════════════════════════════════
# 依赖检查
# ═══════════════════════════════════════════════════════════════

def pythonRequirementsPath() -> Path:
    """依赖安装目标由 MANIFEST 选择，启动器不另抄文件名。"""
    manifest = json.loads(
        (ROOT_DIR / "models" / "MANIFEST.json").read_text(encoding="utf-8")
    )
    requirements = manifest["runtime"]["pip"]["requirements"]
    if not requirements:
        raise RuntimeError("models/MANIFEST.json 缺少 runtime.pip.requirements")
    return ROOT_DIR / requirements


def pythonProbeModules() -> list:
    """运行期依赖探针模块——取 MANIFEST 单源（install.py 用同一份判定）。"""
    manifest = json.loads(
        (ROOT_DIR / "models" / "MANIFEST.json").read_text(encoding="utf-8")
    )
    probes = ((manifest.get("runtime") or {}).get("pip") or {}).get("probe") or []
    if not probes:
        raise RuntimeError("models/MANIFEST.json 缺少 runtime.pip.probe")
    return list(probes)


def check_python_deps() -> bool:
    """检查 Python 依赖——在后端解释器（venv 优先）上检查。

    旧版用当前 sys.executable import fastapi：系统 Python 恰好有 fastapi
    就跳过，而 venv 缺依赖时后端照样崩——检查对象与运行对象错位。
    探针清单取 MANIFEST 单源；缺失时按 MANIFEST 选中的锁安装并复探，
    装完仍缺则如实返回 False（旧版装完不看结果就宣告成功）。
    """
    py = _get_backend_python()[0]
    importModules = ", ".join(pythonProbeModules())

    def _probe() -> bool:
        try:
            result = subprocess.run(
                [py, "-c", f"import {importModules}"],
                capture_output=True, timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0

    if _probe():
        return True
    print(f"\n  {c('!', Colors.YELLOW)} 缺少 Python 依赖，正在按 MANIFEST 选中的锁安装...")
    _appendLauncherLog("[launcher] 缺少 Python 依赖，按 MANIFEST 选中的锁安装")
    try:
        result = subprocess.run(
            [py, "-m", "pip", "install", "-r", str(pythonRequirementsPath())],
            cwd=str(ROOT_DIR),
        )
    except OSError as exc:
        print(f"  {c('✗', Colors.RED)} 依赖安装失败: {exc}")
        _appendLauncherLog(f"[launcher] 依赖安装失败: {exc}")
        return False
    if result.returncode != 0:
        print(f"  {c('✗', Colors.RED)} 依赖安装失败 (退出码: {result.returncode})")
        _appendLauncherLog(f"[launcher] 依赖安装失败，退出码 {result.returncode}")
        return False
    if not _probe():
        print(f"  {c('✗', Colors.RED)} 依赖安装后探针仍失败，请检查安装日志")
        _appendLauncherLog("[launcher] 依赖安装后探针仍失败")
        return False
    _appendLauncherLog("[launcher] Python 依赖安装完成")
    return True


def _requirePythonDeps() -> bool:
    """启动前依赖门：不可用则打印/落盘明确原因，由调用方中止启动。"""
    if check_python_deps():
        return True
    print(f"\n  {c('✗', Colors.RED)} Python 依赖不可用，已中止启动。"
          f"请手动运行: {c('python install.py', Colors.BOLD)}")
    _appendLauncherLog("[launcher] Python 依赖不可用，启动中止")
    return False


def check_node_deps() -> bool:
    """检查 Node.js 依赖

    2026-09-15 前端"启动不起来"事故：旧检查只看 node_modules 目录存在——
    半损坏状态（.bin 全丢/部分包缺失，npm 中断或清理工具所伤）骗过检查，
    npm run dev 报 "'vite' 不是内部或外部命令" 且不自愈。判据改为 vite
    可执行文件在位；缺失时按 lock 用 npm ci 干净重装。
    """
    vite_bin = FRONTEND_DIR / "node_modules" / ".bin" / (
        "vite.cmd" if sys.platform == "win32" else "vite"
    )
    if vite_bin.exists():
        return True
    print(f"\n  {c('!', Colors.YELLOW)} 前端依赖缺失或损坏，正在重装...")
    cmd = frontendInstallArgv(FRONTEND_DIR)
    subprocess.run(
        cmd,
        cwd=str(FRONTEND_DIR), check=True,
    )
    return True


# ═══════════════════════════════════════════════════════════════
# CLI 聊天
# ═══════════════════════════════════════════════════════════════

def start_cli() -> int:
    """启动 CLI 聊天客户端"""
    cli_script = ROOT_DIR / "cli.py"
    if not cli_script.exists():
        print(f"  {c('✗', Colors.RED)} CLI 脚本不存在: {cli_script}")
        return 1

    print(f"\n  {'=' * 60}")
    print(f"  提示: 输入消息开始聊天，输入 /help 查看命令，Ctrl+C 退出")
    print(f"  {'=' * 60}\n")

    python_cmd = _get_backend_python()
    try:
        result = subprocess.run(python_cmd + [str(cli_script)], cwd=str(ROOT_DIR))
        return result.returncode
    except KeyboardInterrupt:
        return 0


# ═══════════════════════════════════════════════════════════════
# 状态检查
# ═══════════════════════════════════════════════════════════════

def print_status():
    """打印服务状态"""
    print()
    print_services_status()
    print()


# ═══════════════════════════════════════════════════════════════
# 主入口
# ═══════════════════════════════════════════════════════════════

def check_environment() -> bool:
    """
    检查运行环境是否满足要求
    
    检查项:
    1. Python 版本 >= 3.10
    2. 虚拟环境存在且可用
    3. pip 可用
    
    Returns:
        bool: 环境是否满足要求
    """
    from scripts.config import MIN_PYTHON_VERSION, is_venv_available

    print(f"\n  {c('▸', Colors.CYAN)} {c('检查运行环境', Colors.BOLD)}")

    ok = True

    # 0. 当前进程解释器：必须是项目 .venv（早于模块导入完成交接，这里只是读数）
    print(f"  {c('✓', Colors.GREEN)} 解释器: {sys.executable}")

    # 1. 检查 Python 版本
    current_version = sys.version_info[:2]
    required_version = MIN_PYTHON_VERSION

    if current_version < required_version:
        print(f"  {c('✗', Colors.RED)} Python 版本不符合要求")
        print(f"    当前版本: {c(f'{current_version[0]}.{current_version[1]}', Colors.YELLOW)}")
        print(f"    要求版本: {c(f'{required_version[0]}.{required_version[1]}+', Colors.GREEN)}")
        print(f"\n  {c('!', Colors.YELLOW)} 请升级 Python 到 {required_version[0]}.{required_version[1]} 或更高版本")
        ok = False
    else:
        print(f"  {c('✓', Colors.GREEN)} Python 版本: {current_version[0]}.{current_version[1]}")
    
    # 2. 检查虚拟环境
    if not is_venv_available():
        print(f"  {c('✗', Colors.RED)} 虚拟环境不存在或不完整")
        ok = False
    else:
        print(f"  {c('✓', Colors.GREEN)} 虚拟环境: 已就绪")
    
    # 3. 检查 pip 可用（仅在 venv 存在时检查）
    if ok:
        venv_python = get_venv_python()
        if venv_python.exists():
            try:
                result = subprocess.run(
                    [str(venv_python), "-m", "pip", "--version"],
                    capture_output=True, timeout=10,
                )
                if result.returncode == 0:
                    print(f"  {c('✓', Colors.GREEN)} pip: 可用")
                else:
                    print(f"  {c('!', Colors.YELLOW)} pip: 不可用（可选）")
            except Exception:
                print(f"  {c('!', Colors.YELLOW)} pip: 检查失败（可选）")
    
    return ok


def auto_install() -> bool:
    """
    自动执行一键安装
    
    Returns:
        bool: 安装是否成功
    """
    print(f"\n  {c('▸', Colors.CYAN)} {c('环境不满足要求，正在执行一键安装...', Colors.BOLD)}")
    
    install_script = ROOT_DIR / "install.py"
    if not install_script.exists():
        print(f"  {c('✗', Colors.RED)} 安装脚本不存在: {install_script}")
        return False
    
    try:
        # 使用当前 Python 解释器运行安装脚本
        result = subprocess.run(
            [sys.executable, str(install_script), "--lang", "zh"],
            cwd=str(ROOT_DIR),
            check=False,
        )
        
        if result.returncode == 0:
            print(f"\n  {c('✓', Colors.GREEN)} 一键安装完成")
            return True
        else:
            print(f"\n  {c('✗', Colors.RED)} 一键安装失败 (退出码: {result.returncode})")
            return False
            
    except KeyboardInterrupt:
        print(f"\n  {c('!', Colors.YELLOW)} 安装已取消")
        return False
    except Exception as e:
        print(f"\n  {c('✗', Colors.RED)} 安装过程出错: {e}")
        return False


def main():
    parser = argparse.ArgumentParser(
        description="Neurova 启动脚本",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
解释器口径：一律用项目 .venv（Windows .venv\\Scripts\\python.exe；Linux/Mac .venv/bin/python）。
经 start.bat / ./start.sh 或宿主 Python 调用时，start.py 会先自动重执行到 .venv。

示例:
  start.py                     # 同时启动前后端
  start.py --backend           # 仅启动后端
  start.py --frontend          # 仅启动前端
  start.py --prod              # 生产模式
  start.py --cli               # 启动后端 + CLI 聊天
  start.py --chat              # 启动前后端 + 自动打开浏览器
  start.py --check             # 检查服务状态
  start.py --restart           # 交互式重启前后端
  start.py --force-restart     # 强制重启（跳过确认）
  start.py --restart --backend # 仅重启后端
        """,
    )
    parser.add_argument("--backend", action="store_true", help="仅启动后端")
    parser.add_argument("--frontend", action="store_true", help="仅启动前端")
    parser.add_argument("--prod", action="store_true", help="生产模式（仅后端，服务静态文件）")
    parser.add_argument("--cli", action="store_true", help="启动后端 + CLI 聊天")
    parser.add_argument("--chat", action="store_true", help="启动前后端 + 自动打开浏览器聊天")
    parser.add_argument("--check", action="store_true", help="检查服务状态并退出")
    parser.add_argument("--restart", action="store_true", help="交互式重启服务")
    parser.add_argument("--force-restart", action="store_true", help="强制重启（跳过确认 + 强制释放端口）")
    parser.add_argument("--yes", "-y", action="store_true", help="跳过确认提示（用于脚本/批处理调用）")
    parser.add_argument("--backend-port", type=int, default=BACKEND_PORT, help="后端端口")
    parser.add_argument("--host", default=None, help="后端监听地址（显式优先于环境/.env）")
    parser.add_argument("--frontend-port", type=int, default=FRONTEND_PORT, help="前端端口")
    parser.add_argument("--skip-install", action="store_true", help="跳过自动安装检查")
    args = parser.parse_args()

    print_logo(subtitle="智能无限，协作无间")

    # 环境检查（除非 --check 模式或 --skip-install）
    if not args.check and not args.skip_install:
        if not check_environment():
            print(f"\n  {c('!', Colors.YELLOW)} 正在尝试自动修复环境问题...")
            if not auto_install():
                print(f"\n  {c('✗', Colors.RED)} 无法自动修复环境，请手动运行: python install.py")
                return 1
            # 安装完成后重新检查
            print(f"\n  {c('▸', Colors.CYAN)} 重新检查环境...")
            if not check_environment():
                print(f"\n  {c('✗', Colors.RED)} 环境检查仍然失败，请手动运行: python install.py")
                return 1

    # 仅检查状态
    if args.check:
        print_status()
        return 0

    # 重启服务
    # Bug S-3 修复: --force-restart 等价于 --restart + --yes
    if args.restart or args.force_restart:
        restart_backend = not args.frontend or args.backend
        restart_frontend = not args.backend or args.frontend
        if not args.backend and not args.frontend:
            restart_backend = True
            restart_frontend = True
        return restart_services(
            restart_backend=restart_backend,
            restart_frontend=restart_frontend,
            backend_port=args.backend_port,
            frontend_port=args.frontend_port,
            auto_yes=args.yes or args.force_restart,
            host=args.host,
        )

    processes = []  # [(name, process, log_handle)]

    try:
        # 生产模式
        if args.prod:
            if not _requirePythonDeps():
                return 1
            proc, log_fh = start_prod(host=args.host)
            processes.append(("Backend (Production)", proc, log_fh))

        # 仅后端
        elif args.backend and not args.frontend:
            if not _requirePythonDeps():
                return 1
            if check_port(args.backend_port):
                print(f"  {c('✓', Colors.GREEN)} 后端已在运行 (端口 {args.backend_port})")
            else:
                proc, log_fh = start_backend(args.backend_port, log_file="server.log", host=args.host)
                processes.append(("Backend", proc, log_fh))
                if not wait_for_server(port=args.backend_port):
                    print(f"\n  {c('✗', Colors.RED)} 后端启动失败")
                    _stopSpawnedProcesses(processes)
                    return 1

        # 仅前端
        elif args.frontend and not args.backend:
            check_node_deps()
            if check_port(args.frontend_port):
                print(f"  {c('✓', Colors.GREEN)} 前端已在运行 (端口 {args.frontend_port})")
            else:
                proc = start_frontend(args.frontend_port)
                if proc:
                    processes.append(("Frontend", proc, None))

        # CLI 模式
        elif args.cli:
            if not _requirePythonDeps():
                return 1
            if not check_port(args.backend_port):
                proc, log_fh = start_backend(args.backend_port, log_file="server.log", host=args.host)
                processes.append(("Backend", proc, log_fh))
                if not wait_for_server(port=args.backend_port):
                    print(f"\n  {c('✗', Colors.RED)} 后端启动失败")
                    _stopSpawnedProcesses(processes)
                    return 1
            else:
                print(f"  {c('✓', Colors.GREEN)} 后端已在运行 (端口 {args.backend_port})")
            
            return start_cli()

        # Chat 模式：前后端 + 自动打开浏览器（2026-09-16 启动慢根修：并行拉起，
        # 旧实现在 wait_for_server（~14s）之后才启动 vite，浏览器打开被整体拖后）
        elif args.chat:
            if not _requirePythonDeps():
                return 1
            
            # 启动后端
            if check_port(args.backend_port):
                print(f"  {c('✓', Colors.GREEN)} 后端已在运行 (端口 {args.backend_port})")
            else:
                proc, log_fh = start_backend(args.backend_port, log_file="server.log", host=args.host)
                processes.append(("Backend", proc, log_fh))

            # 启动前端（不在此开浏览器——等后端就绪后统一 _open_chat_browser）
            if check_port(args.frontend_port):
                print(f"  {c('✓', Colors.GREEN)} 前端已在运行 (端口 {args.frontend_port})")
            else:
                check_node_deps()
                proc = start_frontend(args.frontend_port)
                if proc:
                    processes.append(("Frontend", proc, None))
            
            # 等待后端就绪
            if not wait_for_server(port=args.backend_port):
                print(f"\n  {c('✗', Colors.RED)} 后端启动失败")
                _stopSpawnedProcesses(processes)
                return 1

            _open_chat_browser(args.frontend_port)

        # 默认：同时启动前后端（启动慢根修 2026-09-16：并行拉起，
        # 浏览器打开仍保持"后端就绪后"旧语义）
        else:
            if not _requirePythonDeps():
                return 1
            fe_started = False
            
            # 启动后端
            if check_port(args.backend_port):
                print(f"  {c('✓', Colors.GREEN)} 后端已在运行 (端口 {args.backend_port})")
            else:
                proc, log_fh = start_backend(args.backend_port, log_file="server.log", host=args.host)
                processes.append(("Backend", proc, log_fh))

            # 前端不再排在 /health 等待之后（vite ≈2s，旧串行让用户首帧空等 16s）
            if check_port(args.frontend_port):
                print(f"  {c('✓', Colors.GREEN)} 前端已在运行 (端口 {args.frontend_port})")
            else:
                check_node_deps()
                proc = start_frontend(args.frontend_port)
                fe_started = proc is not None
                if proc:
                    processes.append(("Frontend", proc, None))
            
            # 等待后端就绪
            if not wait_for_server(port=args.backend_port):
                print(f"\n  {c('✗', Colors.RED)} 后端启动失败")
                _stopSpawnedProcesses(processes)
                return 1

            if fe_started:
                _open_chat_browser(args.frontend_port)

        if not processes:
            print(f"\n  {c('✓', Colors.GREEN)} 所有服务已在运行")
            print_status()
            
            # Chat 模式下即使所有服务都已运行，也要保持脚本运行
            if args.chat:
                print(f"\n  {c('▸', Colors.CYAN)} Chat 模式：保持脚本运行")
                print(f"  按 {c('Ctrl+C', Colors.YELLOW)} 停止所有服务\n")
                try:
                    while True:
                        time.sleep(1)
                except KeyboardInterrupt:
                    print(f"\n\n  正在停止所有服务...")
                    print(f"\n  所有服务已停止。再见！")
                return 0
            else:
                return 0

        print(f"\n  {c('✓', Colors.GREEN)} 所有服务已启动")
        print(f"\n  按 {c('Ctrl+C', Colors.YELLOW)} 停止所有服务\n")

        # 等待进程结束
        while True:
            for entry in list(processes):
                name, proc, log_fh = entry
                if proc.poll() is None:
                    continue
                if _backendExitServedExternally(name, proc, args.backend_port):
                    # 端口上已有健康后端（例如另一个仍在初始化的实例先 bind 成功）；
                    # 退出的是后到的重复子进程——沿用现有实例，绝不能进清场杀端口。
                    print(
                        f"\n  {c('!', Colors.YELLOW)} {name} 子进程退出 (退出码: {proc.returncode})，"
                        f"但端口 {args.backend_port} 已有健康后端在服务，沿用现有实例"
                    )
                    processes.remove(entry)
                    if log_fh:
                        try:
                            log_fh.close()
                        except Exception:
                            pass
                    continue
                print(f"\n  {c('!', Colors.YELLOW)} {name} 已停止 (退出码: {proc.returncode})")
                raise KeyboardInterrupt
            time.sleep(1)

    except KeyboardInterrupt:
        print(f"\n\n  正在停止所有服务...")
        for name, proc, log_fh in processes:
            try:
                proc.terminate()
                proc.wait(timeout=5)
                print(f"  {c('✓', Colors.GREEN)} {name} 已停止")
            except subprocess.TimeoutExpired:
                proc.kill()
                print(f"  {c('!', Colors.YELLOW)} {name} 已强制停止")
            except Exception:
                pass
            finally:
                if log_fh:
                    try:
                        log_fh.close()
                    except Exception:
                        pass

        # 确保端口释放
        for name, proc, _ in processes:
            if "Backend" in name:
                kill_port(args.backend_port)
            elif "Frontend" in name:
                kill_port(args.frontend_port)

        print(f"\n  所有服务已停止。再见！")

    return 0


if __name__ == "__main__":
    _log_fh = _mirror_console_log()
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print(f"\n\n  用户中断，正在退出...")
        sys.exit(0)
    except Exception as e:
        print(f"\n\n  {c('✗', Colors.RED)} 发生未预期的错误: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
    finally:
        _close_console_mirror(_log_fh)
