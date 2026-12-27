#!/usr/bin/env python3
"""
启动 Neurova API 服务器
"""

import sys
# 本档全程往终端念中文；cp936 控制台上不钉这一行，一句 print 就能把流程自己打断。
# 钉 stdout 是进程所有者的责任——被 import 的模块不各自钉（那会劫持导入方的流）。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
import os
import logging

# 强制 UTF-8 输出：stdout/stderr 重定向到文件时 Python 默认用系统 ANSI
# 代码页（中文 Windows = GBK），桌面壳按 UTF-8 读取会乱码。须在 stderr
# 首次使用前设置（io 编码在解释器初始化后只认环境变量/重配置）。
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
except Exception:
    pass

# 添加项目路径
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# AGENTS.md §0：解释器一律用项目 .venv。本地仓库存在可用 .venv 时，先于 .env 装配
# 与任何项目模块导入完成重执行；容器镜像/桌面运行时没有 .venv，沿用当前解释器。
if __name__ == "__main__":
    from pathlib import Path

    from neurova.core.server_bootstrap import ensureProjectInterpreter

    ensureProjectInterpreter(__file__, root=Path(__file__).resolve().parent)

# .env 装配必须先于任何环境变量读取（含本模块顶部的 NEUROVA_LOG_LEVEL）。
# 标准启动器此前不加载 .env，凡经 start.py 的重启都会丢掉 .env 里的部署配置
# （NEUROVA_ADVERTISED_BASE_URL 丢失 → 移动端 ws_url 通告退回 ws:// → 空回复）。
from neurova.core.config import clearProxyEnv, loadEnvFile

loadEnvFile()
# AGENTS.md §0：清掉宿主会话带进来的代理变量（含小写形态），避免 httpx 解析
# NO_PROXY 的 CIDR/方括号 IPv6 时抛 InvalidURL 伪装成本项目端点故障。
clearProxyEnv()

# 配置日志
# 日志级别读 NEUROVA_LOG_LEVEL（ConfigMap/env 注入面）；解析与默认值单源在
# neurova.core.server_bootstrap（与 run_server/scripts.config 共用，OPS-03/06）。
from neurova.core.server_bootstrap import (
    DEFAULT_HOST as _DEFAULT_HOST,
    DEFAULT_PORT as _DEFAULT_PORT,
    DEFAULT_LOG_LEVEL_NAME as _DEFAULT_LOG_LEVEL_NAME,
    VALID_LOG_LEVEL_NAMES as _VALID_LOG_LEVEL_NAMES,
    bootstrapRuntimeServices,
    normalizeLogLevelName,
    prepareServerEnvironment,
    resolveBindAddress,
)

_LOG_LEVEL_NAME = normalizeLogLevelName()
_LOG_LEVEL = getattr(logging, _LOG_LEVEL_NAME, logging.INFO)

logging.basicConfig(
    level=_LOG_LEVEL,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

try:
    from neurova.core.port_guard import PortUnavailableError
except Exception:  # noqa: BLE001 - 判据缺席时退化为"无此类"，不阻断入口
    logging.getLogger(__name__).warning(
        "neurova.core.port_guard 不可导入——端口预检退化为占位"
        "（预检判据缺席，端口占用要到绑定期才暴露）"
    )

    class PortUnavailableError(RuntimeError):  # type: ignore[no-redef]
        """占位：port_guard 不可导入时不该让入口本身炸在 import 期。"""


def _get_app_version():
    try:
        from neurova import __version__

        return __version__
    except Exception:
        return "unknown"


def main(host: str | None = None, port: int | None = None):
    """启动服务器（显式参数 > 环境/`.env` > 默认 127.0.0.1:9527）。"""
    print("=" * 60)
    print("Starting Neurova API Server...")
    print("=" * 60)

    try:
        import uvicorn

        from neurova.api.app import create_app
        from neurova.core import config

        prepareServerEnvironment()

        # 端口预检必须在**任何重型装配之前**：uvicorn 的次序是 lifespan.startup()
        # 先跑完、再 loop.create_server()，所以端口被占的失败会落在全量装配（实测
        # 约 8 秒：4 个 Agent、LLM providers、DB、torch 预检、1253 行日志）之后，
        # 且还会再触发一轮完整关机整理——真正的失败信息被埋在日志尾部。
        # 判据与 `start.py` 同源（neurova/core/port_guard.py），两套启动器行为一致。
        # 默认只绑回环（2026-10-26 点单丙）。原先默认 0.0.0.0 与"记忆面曾对匿名敞着"
        # 叠过一次现网事故面：同网段任一设备可无凭据读走会话转写。要从局域网访问时
        # 显式设 NEUROVA_HOST=0.0.0.0，让暴露面成为一个**被写下过的决定**，而不是默认值。
        host, port = resolveBindAddress(host, port)
        try:
            from neurova.core.port_guard import preflightPortAvailable

            preflightPortAvailable(host, port)
        except PortUnavailableError:
            raise
        except Exception as _port_probe_err:  # noqa: BLE001 - 探针自身故障不阻断启动
            print(f"Warning: 端口预检无法执行（忽略）: {_port_probe_err}")

        # 与 run_server 共用的运行期预检/装配（torch/进化持久化/RSI 回执/工具防护）；
        # 每步失败只告警不阻断启动。此前入口 #3 完全缺席这组装配（OPS-03）。
        bootstrapRuntimeServices()

        # 创建应用
        app = create_app(host=host, port=port)

        print(f"App: {app.title}")
        print(f"Version: {app.version}")

        # 启动服务器
        # host/port 已在上方预检处读出。缺省 127.0.0.1:9527（本地单机）；
        # 容器部署由 compose / Helm 显式设 NEUROVA_HOST=0.0.0.0，端口与
        # Dockerfile EXPOSE / compose 映射 / Helm service 同源；跨文件一致性见
        # scripts/ci/deploy_config_consistency_check.py 的 R1。
        print(f"Health: http://{host}:{port}/health")
        print("=" * 60)
        uvicorn.run(
            app,
            host=host,
            port=port,
            log_level=_LOG_LEVEL_NAME.lower(),
            **config.proxyUvicornArgs(),
        )

    except KeyboardInterrupt:
        print("\nServer stopped by user")
    except SystemExit as e:
        # SystemExit 不是 Exception，上面的分支接不住——uvicorn（server.py:118/192
        # 的 sys.exit(STARTUP_FAILURE)）与部分依赖库会以 sys.exit(1) 终止进程。
        # 实测（2026-11-21 凌晨）后端两次以退出码 1 零痕迹消失，server.log 无任何
        # 收尾记录，无法归案。这里把退出码与抛出点 traceback 落进 stdout
        # （start.py 已把后端 stdout/stderr 重定向进 server.log），并走启动失败
        # 上报面留底；退出码语义保持不变。
        print(f"\n[fatal] Server requested exit ({type(e).__name__}): code={e.code}")
        import traceback
        traceback.print_exc()
        try:
            from neurova.core.crash_report import report_startup_failure

            report_startup_failure(e, stage="runtime-exit", app_version=_get_app_version())
        except Exception:
            pass
        return e.code if isinstance(e.code, int) else 1
    except PortUnavailableError as e:
        # 端口被占是**可自辨的启动失败**：不是崩溃，也不必走启动失败上报
        # （那是给"解释器都起不来"这类故障用的）。一条点名端口的显式提示就够。
        print()
        print(f"[启动中止] {e}")
        return 1
    except Exception as e:
        print(f"Server failed to start: {e}")
        import traceback
        traceback.print_exc()

        # 启动失败上报远程错误日志（尽力而为：无网/关闭/失败都不影响退出）
        try:
            from neurova.core.crash_report import report_startup_failure

            report_startup_failure(e, stage="startup", app_version=_get_app_version())
        except Exception:
            pass
        return 1

    return 0


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Neurova API Server")
    parser.add_argument("--host", default=None, help="监听地址（显式参数优先于环境/.env）")
    parser.add_argument("--port", type=int, default=None, help="监听端口（显式参数优先于环境/.env）")
    cliArgs = parser.parse_args()
    sys.exit(main(host=cliArgs.host, port=cliArgs.port))
