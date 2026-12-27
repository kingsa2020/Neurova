@echo off
REM ============================================================================
REM Neurova 一键重启脚本 (Windows)
REM 自动提升管理员权限，杀掉旧进程，重新启动前后端
REM ============================================================================

cd /d "%~dp0"

REM 解释器口径（AGENTS.md §0）：与 start.bat / start.sh / start.py 同判据——
REM 项目 .venv 可运行且 >= 3.10 才选它；存在但损坏的 .venv 回退宿主 Python，
REM 让 start.py 走隔离重建，而不是在这层把自愈路径挡死。
set "PYTHON_EXE=python"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
    if not errorlevel 1 set "PYTHON_EXE=.venv\Scripts\python.exe"
)

REM 检查是否以管理员运行
net session >nul 2>&1
if %errorLevel% neq 0 (
    echo 正在请求管理员权限...
    REM 提权路径沿用同一 PYTHON_EXE 判据 + 窗口驻留（%PYTHON_EXE% 此处已展开）
    powershell -Command "Start-Process cmd -ArgumentList '/c cd /d \"%~dp0\" && \"%PYTHON_EXE%\" start.py --restart --yes & echo [诊断驻留] start.py 已退出，完整日志见 logs\launcher.log & pause' -Verb RunAs"
    exit /b
)

REM 已经是管理员，直接重启（--yes 跳过交互确认）
"%PYTHON_EXE%" start.py --restart --yes
REM 驻留窗口：start.py 快速退出路径（启动失败/异常）下，不让错误文本随窗口
REM 关闭而灭；输出同时镜像在 logs\launcher.log
echo.
echo [诊断驻留] start.py 已退出，窗口保持打开以便查看错误；完整日志: logs\launcher.log
pause
