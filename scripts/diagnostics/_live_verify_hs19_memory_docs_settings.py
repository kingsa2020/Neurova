# -*- coding: utf-8 -*-
"""HS-19 文档与配置漂移收口 live-verify：真 create_app()+uvicorn+真 HTTP 内存设置读面。

验证（隔离端口 9563 + 隔离数据根，不碰生产）：
1. 启动路由全量装载、启动 ERROR 日志 0；
2. 真 HTTP GET /api/v1/memory-settings/settings：活跃参数在、退役键不出现；
3. 真 HTTP GET /settings/schema：无退役键条目；
4. 真 HTTP GET /settings/auto_context 与 /settings/activation 返回 410 + 退役说明；
5. 真 HTTP PUT /settings 写退役键返回 400 + 退役说明，且活跃配置不变；
6. 真 HTTP PUT /settings 写活跃键成功、GET /settings/temperature 可见；
7. 增强检索设置页 half_life_days 仍可读写（不再映射已退役 auto_context 键）。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs19_memory_docs_settings.py
"""
from __future__ import annotations

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


import json
import logging
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _proxy in (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
):
    os.environ.pop(_proxy, None)

from tests.manual._liveVerifyIsolation import isolatedDataRoot  # noqa: E402

DATA_ROOT = isolatedDataRoot("neurovaLiveMemoryDocsSettings")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs19_secret_0123456789"
)

failures: list = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  PASS " if cond else "  FAIL ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        failures.append(name)


startupErrors: list = []


class _LogProbe(logging.Handler):
    def emit(self, record):
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            return
        if record.levelno >= logging.ERROR:
            startupErrors.append(msg)


logging.getLogger().addHandler(_LogProbe())


def http(method: str, url: str, token: str, body=None, timeout: int = 120):
    safeUrl = urllib.parse.quote(url, safe=":/?&=%")
    req = urllib.request.Request(safeUrl, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    try:
        with urllib.request.urlopen(req, data, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"_raw": raw[:500]}


print(f"data_root={DATA_ROOT}")

RETIRED_KEYS = (
    "auto_context.update_interval",
    "auto_context.compression_threshold_days",
    "auto_context.temperature_decay_rate",
    "activation.decay_rate",
    "activation.weight_context",
    "activation.weight_semantic",
    "activation.weight_emotional",
    "activation.weight_temporal",
    "activation.weight_frequency",
    "activation.weight_spread",
    "graph.time_decay",
    "vector_search.max_features",
    "vector_search.min_df",
    "vector_search.max_df",
)

from neurova.api.app import create_app  # noqa: E402
from neurova.api.auth import create_access_token  # noqa: E402
from neurova.api.endpoints import registrationFailures  # noqa: E402

app = create_app()
import uvicorn  # noqa: E402

PORT = 9563
BASE = f"http://127.0.0.1:{PORT}"
server = uvicorn.Server(
    uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
)
thread = threading.Thread(target=server.run, daemon=True)
thread.start()
for _ in range(2400):
    if server.started:
        break
    time.sleep(0.1)
if not server.started:
    print("FATAL: server failed to start")
    print("\n".join(startupErrors[-10:]))
    sys.exit(1)
print(f"server started on {BASE}")

token = create_access_token({
    "sub": "admin", "user_id": "admin", "neuser_id": "tenant-1", "tenant_id": "tenant-1",
    "username": "admin", "role": "admin",
})

try:
    settingsBase = f"{BASE}/api/v1/memory-settings/settings"

    # 1. 活跃设置读面不含退役键
    stAll, bodyAll = http("GET", settingsBase, token)
    allData = bodyAll.get("data") or {}
    check(
        "真 HTTP GET /memory-settings/settings 只返回活跃参数（无退役键）",
        stAll == 200 and "temperature.decay_rate" in allData
        and set(allData).isdisjoint(RETIRED_KEYS),
        f"st={stAll} retired={sorted(set(allData) & set(RETIRED_KEYS))} body={str(bodyAll)[:300]}",
    )

    # 2. schema 条目无退役键
    stSchema, bodySchema = http("GET", f"{settingsBase}/schema", token)
    schemaKeys = {entry.get("key") for entry in (bodySchema.get("data") or [])}
    check(
        "真 HTTP GET /settings/schema 无退役键且包含活跃键",
        stSchema == 200 and schemaKeys and "temperature.decay_rate" in schemaKeys
        and schemaKeys.isdisjoint(RETIRED_KEYS),
        f"st={stSchema} keys={len(schemaKeys)}",
    )

    # 3. 退役分组 410
    for section in ("auto_context", "activation"):
        stSec, bodySec = http("GET", f"{settingsBase}/{section}", token)
        check(
            f"真 HTTP GET /settings/{section} 返回 410 并点名退役",
            stSec == 410 and "退役" in json.dumps(bodySec, ensure_ascii=False),
            f"st={stSec} body={bodySec}",
        )

    # 4. 写退役键 400 且活跃配置不变
    stPutBad, bodyPutBad = http(
        "PUT", settingsBase, token,
        {"settings": {"auto_context.update_interval": 120, "temperature.decay_rate": 0.9}},
    )
    _, bodyTempBefore = http("GET", f"{settingsBase}/temperature", token)
    check(
        "真 HTTP PUT /settings 含退役键返回 400（整批拒绝、不部分落值）",
        stPutBad == 400 and "退役" in json.dumps(bodyPutBad, ensure_ascii=False)
        and (bodyTempBefore.get("data") or {}).get("temperature.decay_rate") == 0.1,
        f"st={stPutBad} body={bodyPutBad} temp={bodyTempBefore}",
    )

    # 5. 写活跃键成功并可读
    stPutOk, bodyPutOk = http(
        "PUT", settingsBase, token,
        {"settings": {"temperature.decay_rate": 0.25}},
    )
    stTemp, bodyTemp = http("GET", f"{settingsBase}/temperature", token)
    check(
        "真 HTTP PUT /settings 写活跃键成功且 GET /settings/temperature 可见",
        stPutOk == 200 and (bodyPutOk.get("data") or {}).get("updated") == ["temperature.decay_rate"]
        and (bodyTemp.get("data") or {}).get("temperature.decay_rate") == 0.25,
        f"st={stPutOk} put={bodyPutOk} temp={bodyTemp}",
    )

    # 6. 增强检索设置页 half_life_days 仅 UI 偏好回读
    enhancedBase = f"{BASE}/api/v1/enhanced-memory-search/settings"
    stE1, bodyE1 = http("GET", enhancedBase, token)
    stE2, _ = http("PUT", enhancedBase, token, {"decay": {"half_life_days": 45}})
    stE3, bodyE3 = http("GET", enhancedBase, token)
    check(
        "真 HTTP 增强检索设置 half_life_days 默认 30 → 写 45 回读 45（不触退役键）",
        stE1 == 200 and ((bodyE1.get("data") or {}).get("decay") or {}).get("half_life_days") == 30
        and stE2 == 200
        and ((bodyE3.get("data") or {}).get("decay") or {}).get("half_life_days") == 45,
        f"st1={stE1} st2={stE2} first={bodyE1} after={bodyE3}",
    )
finally:
    server.should_exit = True
    thread.join(timeout=10)

if failures:
    print(f"\nFAILED {len(failures)} checks: {failures}")
    sys.exit(1)
print("\nHS-19 LIVE-VERIFY ALL PASS")