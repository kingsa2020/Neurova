# -*- coding: utf-8 -*-
"""A3（reference_ag 加固批）live-verify：真桌面采集链路验证 computer_wait。

真链路（计划 §2 A3）：真 Agent 执行器 → computer_wait 工具 → manager.screenshot
真屏幕采集 → framesDiffer 真差分 → matched 终帧签发 frame_id。
- stable 档：桌面静止窗口内真实差分收敛（若恰逢桌面动画如实 timeout）；
- changed 档：受控 tkinter 小窗短暂弹出制造真实画面变化（1.5s 自动关闭）。

运行：
    PYTHONIOENCODING=utf-8 PYTHONPATH=. .venv/Scripts/python.exe tests/manual/screenWait_live.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tests.manual._liveVerifyIsolation import isolatedDataRoot  # noqa: E402

isolatedDataRoot()

_ok = 0
_fail = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global _ok, _fail
    if condition:
        _ok += 1
        print(f"PASS {name}")
    else:
        _fail += 1
        print(f"FAIL {name} {detail}")


def _flashWindow(duration_s: float = 1.5) -> None:
    """受控画面变化：小窗短暂弹出后自动关闭（真采集帧差可判）。"""
    try:
        import tkinter as tk

        def _show():
            try:
                root = tk.Tk()
                root.overrideredirect(True)
                root.geometry("240x120+900+500")
                root.attributes("-topmost", True)
                tk.Label(root, text="live-verify flash", font=("Arial", 16),
                         bg="#2244cc", fg="white").pack(expand=True, fill="both")
                root.after(int(duration_s * 1000), root.destroy)
                root.mainloop()
            except Exception:  # noqa: BLE001 - 无显示环境时如实放弃
                pass

        threading.Thread(target=_show, daemon=True).start()
        time.sleep(0.3)  # 等窗口真上屏
    except Exception:  # noqa: BLE001
        pass


async def _run() -> None:
    from unittest.mock import patch

    from neurova.agent_core import Agent, AgentConfig
    from neurova.core.turn_context import set_turn_tool_call_id

    with patch.object(Agent, "_load_identity"), \
         patch.object(Agent, "_init_memory_modules"), \
         patch.object(Agent, "_init_cognitive_graph"):
        config = AgentConfig(
            agent_id="live_a3", name="LiveA3",
            workspace_path=os.path.join(os.environ["NEUROVA_DATA_DIR"], "ws_live_a3"),
            enable_memory=False, enable_tts=False, enable_asr=False,
            enable_evolution=False, enable_experience_summary=False,
            enable_cognitive_capabilities=False,
        )
        agent = Agent(config=config)
    executor = agent.tool_executor
    check("真 Agent + 真执行器装配", executor is not None)

    # ── 1) stable：真桌面静止差分收敛 ──
    set_turn_tool_call_id("a3-stable")
    stable = await executor.execute(
        "computer_wait", {"condition": "stable", "stable_ms": 800,
                          "timeout_ms": 8000, "poll_interval_ms": 250})
    set_turn_tool_call_id(None)
    print("stable:", {k: v for k, v in stable.items() if k != "note"})
    check("stable matched（真桌面静止差分收敛）", stable.get("matched") is True)
    check("stable 结果带 frame_id（终帧签发）", bool(stable.get("frame_id")))
    check("stable 结果带 screen 元数据",
          isinstance(stable.get("screen"), dict) and stable["screen"].get("width", 0) > 0)
    check("stable 结果提示因果确认边界",
          "因果确认" in str(stable.get("note") or ""))

    # ── 2) changed：受控弹窗制造真画面变化 ──
    def trigger():
        time.sleep(0.8)
        _flashWindow(1.5)

    threading.Thread(target=trigger, daemon=True).start()
    set_turn_tool_call_id("a3-changed")
    changed = await executor.execute(
        "computer_wait", {"condition": "changed", "timeout_ms": 9000,
                          "poll_interval_ms": 300})
    set_turn_tool_call_id(None)
    print("changed:", {k: v for k, v in changed.items() if k != "note"})
    check("changed matched（真画面变化被捕获）", changed.get("matched") is True,
          str({k: changed.get(k) for k in ("matched", "waited_ms", "unverified_intervals")}))
    check("changed 结果带 frame_id（终帧签发）", bool(changed.get("frame_id")))
    check("两帧 frame_id 不同（旧帧已失效）",
          stable.get("frame_id") != changed.get("frame_id"))

    # ── 3) 参数越界：结构化拒绝 ──
    set_turn_tool_call_id("a3-bad")
    bad = await executor.execute(
        "computer_wait", {"condition": "maybe", "timeout_ms": 500})
    set_turn_tool_call_id(None)
    check("condition 越界结构化拒绝", bool(bad.get("error")) and "maybe" in str(bad.get("error")),
          str(bad)[:120])


def main() -> int:
    asyncio.run(_run())
    print(f"\n==== live-verify 结果: PASS {_ok} / FAIL {_fail} ====")
    return 0 if _fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
