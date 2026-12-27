#!/usr/bin/env bash
# ============================================================================
# Neurova 一键启动脚本 (Linux/macOS)
# ============================================================================
#
# 使用方式:
#   ./start.sh              # 同时启动前后端
#   ./start.sh --backend    # 仅启动后端
#   ./start.sh --frontend   # 仅启动前端
#   ./start.sh --cli        # 启动后端 + CLI 聊天
#   ./start.sh --chat       # 启动前后端 + 自动打开浏览器
#   ./start.sh --check      # 检查服务状态
#   ./start.sh --skip-install  # 跳过自动环境检查
#
# ============================================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# 解释器判据与 start.py / start.bat 同一口径（AGENTS.md §0：项目 .venv 优先）：
# 可运行且 >= 3.10 才算可用。Windows Git Bash 的 .venv 解释器在 Scripts/python.exe，
# 不能只找 bin/python（旧版正是在 Windows Git Bash 下落到宿主 Python）。
isSupportedPython() {
    "$1" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1
}

PYTHON_CMD=""
for candidate in ".venv/bin/python" ".venv/Scripts/python.exe"; do
    if [ -x "$candidate" ] && isSupportedPython "$candidate"; then
        PYTHON_CMD="$candidate"
        break
    fi
done

# 无可用 .venv 时由宿主 Python 启动 start.py：start.py 会先自愈/重执行到项目 .venv。
if [ -z "$PYTHON_CMD" ]; then
    for cmd in python3.10 python3 python; do
        if command -v "$cmd" &>/dev/null && isSupportedPython "$cmd"; then
            PYTHON_CMD="$cmd"
            break
        fi
    done
fi

if [ -z "$PYTHON_CMD" ]; then
    echo ""
    echo "  ✗ 未找到 Python 3.10 或更高版本"
    echo "  请安装 Python 3.10+ 后重试"
    echo "  下载地址: https://www.python.org/downloads/"
    echo ""
    exit 1
fi

# 运行 start.py，传递所有参数
exec "$PYTHON_CMD" start.py "$@"
