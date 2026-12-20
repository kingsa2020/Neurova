# -*- coding: utf-8 -*-
"""三大管线拆分的真实活验入口。"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterable
import urllib.error
import urllib.request
import uuid


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
PROJECT_PYTHON = REPO_ROOT / ".venv/Scripts/python.exe"
PATH_ENV_KEYS = (
    "NEUROVA_DATA_DIR",
    "NEUROVA_AGENT_WORKSPACES_DIR",
    "NEUROVA_LLM_COST_DB",
    "NEUROVA_RSI_RECEIPTS",
    "NEUROVA_EVOLUTION_ROLLBACK",
)
PROXY_KEYS = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
)
HTTP_SCENARIOS = ("chat", "stream", "console", "console_ws")
PROCESS_SCENARIOS = ("context", "channel", "failure", "feedback", "drain")
ALL_SCENARIOS = (*HTTP_SCENARIOS, *PROCESS_SCENARIOS)


def _utcNow() -> str:
    return datetime.now(timezone.utc).isoformat()


def buildIsolatedEnv(inherited: dict[str, str], tempRoot: Path, port: int = 19527) -> dict[str, str]:
    root = tempRoot.expanduser().resolve()
    env = dict(inherited)
    for key in (*PATH_ENV_KEYS, *PROXY_KEYS):
        env.pop(key, None)
    env.update({
        "NEUROVA_DATA_DIR": str(root),
        "NEUROVA_LLM_COST_DB": str(root / "llm_cost.db"),
        "NEUROVA_RSI_RECEIPTS": str(root / "evolution" / "rsi_receipts.jsonl"),
        "NEUROVA_EVOLUTION_ROLLBACK": str(root / "evolution" / "rsi_rollback.json"),
        "NEUROVA_HOST": "127.0.0.1",
        "NEUROVA_PORT": str(port),
        "NEUROVA_LLM_MOCK": "1",
        "NEUROVA_FFMPEG_AUTODOWNLOAD": "0",
        "NEUROVA_BOOTSTRAP_USER": "pipeline_split_live:pipeline-split-local-only",
        "PYTHONPATH": str(REPO_ROOT),
        "PYTHONIOENCODING": "utf-8",
    })
    return env


def prepareIsolation(port: int) -> tuple[Path, dict[str, str], dict[str, str]]:
    inherited = {key: os.environ[key] for key in PATH_ENV_KEYS if os.environ.get(key)}
    for key in (*PATH_ENV_KEYS, *PROXY_KEYS):
        os.environ.pop(key, None)
    root = tempfile.mkdtemp(prefix="neurovaPipelineSplit-")
    env = buildIsolatedEnv(os.environ, Path(root), port=port)
    os.environ.update(env)
    from tests.manual._liveVerifyIsolation import isolatedDataRoot

    isolatedRoot = isolatedDataRoot(prefix="neurovaPipelineSplit-")
    if isolatedRoot.resolve() != Path(root).resolve():
        raise RuntimeError(f"隔离单点未沿用本轮临时根: {isolatedRoot}")
    from neurova.shared_config import get_shared_config_manager

    sharedConfig = get_shared_config_manager()
    for server in list(sharedConfig.list_mcp_servers()):
        if not sharedConfig.remove_mcp_server(str(server.get("id") or "")):
            raise RuntimeError(f"临时根 MCP 配置清理失败: {server.get('id')}")
    if sharedConfig.list_mcp_servers():
        raise RuntimeError("临时根仍存在 MCP 服务配置")
    from neurova.llm.provider_manager import get_provider_manager

    providerManager = get_provider_manager()
    provider = providerManager.get_default_provider() or next(iter(providerManager.list_providers()), None)
    if provider is None:
        provider = providerManager.add_provider(
            name="本地活验", provider="openai", base_url="http://127.0.0.1:9/v1",
            api_key="pipeline-split-local-only", default_model="gpt-4o-mini",
            models=["gpt-4o-mini"], enabled=True,
        )
    if not providerManager.update_provider(
        provider.id,
        api_key="pipeline-split-local-only",
        base_url="http://127.0.0.1:9/v1",
        default_model="gpt-4o-mini",
        models=["gpt-4o-mini"],
        enabled=True,
    ):
        raise RuntimeError("临时 LLM provider 配置失败")
    if not providerManager.set_default_provider(provider.id):
        raise RuntimeError("临时默认 LLM provider 设置失败")
    return Path(root), env, inherited


def parseSseFrames(text: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    event = "message"
    dataLines: list[str] = []
    for rawLine in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not rawLine:
            if not dataLines:
                event = "message"
                continue
            payload = json.loads("\n".join(dataLines))
            if not isinstance(payload, dict):
                raise AssertionError(f"SSE data 必须是对象: {payload!r}")
            frames.append((event, payload))
            event = "message"
            dataLines = []
            continue
        if rawLine.startswith(":"):
            continue
        field, separator, value = rawLine.partition(":")
        if separator and value.startswith(" "):
            value = value[1:]
        if field == "event":
            event = value
        elif field == "data":
            dataLines.append(value)
    if dataLines:
        payload = json.loads("\n".join(dataLines))
        if not isinstance(payload, dict):
            raise AssertionError(f"SSE data 必须是对象: {payload!r}")
        frames.append((event, payload))
    return frames


def requireSingleDone(frames: Iterable[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    done = [payload for event, payload in frames if event == "done"]
    if len(done) != 1:
        raise AssertionError(f"SSE 必须恰好一个 done，实际 {len(done)}")
    return done[0]


def requireConsoleTurn(
    frames: Iterable[tuple[str, dict[str, Any]]],
    expectedInput: str,
) -> dict[str, Any]:
    payloads = [payload for _, payload in frames]
    first = payloads[0] if payloads else {}
    done = [payload for payload in payloads if payload.get("type") == "done"]
    if len(done) != 1:
        raise AssertionError(f"console SSE 必须恰好一个 done，实际 {len(done)}")
    content = "".join(
        str(payload.get("content") or "")
        for payload in payloads
        if payload.get("type") == "chunk"
    )
    if first.get("type") != "session" or not first.get("session_id"):
        raise AssertionError(f"console SSE 首帧必须是 session: {first}")
    if done[0].get("session_id") != first["session_id"]:
        raise AssertionError("console SSE done 与 session 归属不一致")
    if "[mock-llm] echo:" not in content or expectedInput not in content:
        raise AssertionError("console SSE 聚合内容缺少 mock 回显或本轮输入")
    return {"content": content, "done": done[0]}


def parseWsFrame(text: str) -> dict[str, Any]:
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise AssertionError(f"WebSocket 帧必须是对象: {payload!r}")
    return payload


def classifyErrors(
    lines: Iterable[str],
    expectedSignatures: tuple[str, ...] = ("Chat error:",),
) -> dict[str, int]:
    counts = {"expected": 0, "unexpected": 0}
    for line in lines:
        if "[ERROR]" not in line:
            continue
        if any(signature in line for signature in expectedSignatures):
            counts["expected"] += 1
        else:
            counts["unexpected"] += 1
    return counts


def _sha256File(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def treeState(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    if root.is_symlink():
        return {".": f"symlink:{os.readlink(root)}"}
    if root.is_file():
        return {".": _sha256File(root)}
    state: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            state[relative] = f"symlink:{os.readlink(path)}"
        elif path.is_file():
            state[relative] = _sha256File(path)
    return state


def _stateFingerprint(state: dict[str, str]) -> str:
    digest = hashlib.sha256()
    for relative, contentHash in sorted(state.items()):
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(contentHash.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def treeFingerprint(root: Path) -> str:
    return _stateFingerprint(treeState(root))


def externalRootPaths(inherited: dict[str, str]) -> dict[str, Path]:
    roots = {
        "repo_data": REPO_ROOT / "data",
        "repo_agent_workspaces": REPO_ROOT / "agent_workspaces",
    }
    for key, rawPath in inherited.items():
        roots[key] = Path(rawPath).expanduser().resolve()
    return roots


def externalRootStates(inherited: dict[str, str]) -> dict[str, dict[str, str]]:
    return {name: treeState(path) for name, path in externalRootPaths(inherited).items()}


def externalFingerprints(inherited: dict[str, str]) -> dict[str, str]:
    return {name: _stateFingerprint(state) for name, state in externalRootStates(inherited).items()}


def changedExternalPaths(
    before: dict[str, dict[str, str]],
    after: dict[str, dict[str, str]],
) -> dict[str, list[str]]:
    changes: dict[str, list[str]] = {}
    for name in sorted(set(before) | set(after)):
        oldState = before.get(name, {})
        newState = after.get(name, {})
        paths = sorted(
            path for path in set(oldState) | set(newState)
            if oldState.get(path) != newState.get(path)
        )
        if paths:
            changes[name] = paths
    return changes


def _resolveEvidencePath(rawPath: str) -> Path:
    path = Path(rawPath).expanduser()
    if not path.is_absolute():
        path = REPO_ROOT / path
    return path.resolve()


def _writerRoots(writer: dict[str, Any]) -> tuple[Path, ...]:
    roots = []
    for key in ("data_root", "workspace_root"):
        rawPath = str(writer.get(key) or "").strip()
        if rawPath:
            roots.append(_resolveEvidencePath(rawPath))
    return tuple(roots)


def attributeExternalChanges(
    changedPaths: Iterable[str],
    beforeWriters: list[dict[str, Any]],
    afterWriters: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    stableWriters: dict[int, dict[str, Any]] = {}
    for after in afterWriters:
        pid = after.get("pid")
        createdAt = after.get("created_at")
        if not isinstance(pid, int) or pid == os.getpid() or createdAt is None:
            continue
        before = next((writer for writer in beforeWriters if writer.get("pid") == pid), None)
        if before is None or before.get("created_at") != createdAt:
            continue
        if _writerRoots(before) != _writerRoots(after) or not _writerRoots(after):
            continue
        stableWriters[pid] = after
    attributed: list[dict[str, Any]] = []
    unattributed: list[str] = []
    for rawPath in changedPaths:
        path = _resolveEvidencePath(rawPath)
        writer = next(
            (stableWriters[pid] for pid in sorted(stableWriters)
             if any(root == path or root in path.parents for root in _writerRoots(stableWriters[pid]))),
            None,
        )
        if writer is None:
            unattributed.append(rawPath)
        else:
            attributed.append({"path": rawPath, "pid": writer["pid"]})
    return attributed, unattributed


def _isRepoServer(cmdline: list[str], cwd: Path) -> bool:
    serverScript = (REPO_ROOT / "start_server.py").resolve()
    for argument in cmdline:
        candidate = Path(argument).expanduser()
        if candidate.name == "start_server.py":
            resolved = candidate if candidate.is_absolute() else cwd / candidate
            if resolved.resolve() == serverScript:
                return True
    if cwd.resolve() != REPO_ROOT.resolve():
        return False
    hasUvicorn = any(Path(argument).name == "uvicorn" for argument in cmdline)
    hasModule = any(
        cmdline[index:index + 2] == ["-m", "uvicorn"]
        for index in range(max(0, len(cmdline) - 1))
    )
    return (hasUvicorn or hasModule) and any(
        argument.startswith("neurova.") for argument in cmdline
    )


def externalDataWriterSnapshot() -> list[dict[str, Any]]:
    import psutil

    try:
        excluded = {os.getpid(), *(child.pid for child in psutil.Process(os.getpid()).children(recursive=True))}
    except psutil.Error as exc:
        raise RuntimeError("无法排除活验自身子进程，拒绝取证外部写进程") from exc
    writers: list[dict[str, Any]] = []
    for process in psutil.process_iter(["pid", "name", "cmdline", "cwd", "create_time"]):
        info = process.info
        pid = info.get("pid")
        if pid in excluded:
            continue
        cmdline = info.get("cmdline") or []
        rawCwd = info.get("cwd")
        if not isinstance(rawCwd, str):
            continue
        cwd = Path(rawCwd).resolve()
        if not _isRepoServer(cmdline, cwd):
            continue
        try:
            environ = process.environ()
        except psutil.Error:
            continue
        rawDataRoot = str(environ.get("NEUROVA_DATA_DIR") or "").strip()
        if rawDataRoot:
            dataRoot = Path(rawDataRoot).expanduser()
            if not dataRoot.is_absolute():
                continue
            dataRoot = dataRoot.resolve()
        else:
            dataRoot = REPO_ROOT / "data"
        rawWorkspaceRoot = str(environ.get("NEUROVA_AGENT_WORKSPACES_DIR") or "").strip()
        workspaceRoot = Path(rawWorkspaceRoot).expanduser() if rawWorkspaceRoot else dataRoot
        if not workspaceRoot.is_absolute():
            workspaceRoot = cwd / workspaceRoot
        writers.append({
            "pid": pid,
            "name": info.get("name"),
            "created_at": info.get("create_time"),
            "cwd": str(cwd),
            "data_root": str(dataRoot.resolve()),
            "workspace_root": str(workspaceRoot.resolve()),
            "cmdline": cmdline,
        })
    return sorted(writers, key=lambda writer: writer["pid"])


def _externalChangePath(rootName: str, relative: str, inherited: dict[str, str]) -> str:
    roots = externalRootPaths(inherited)
    path = roots[rootName] / relative
    try:
        return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def externalChangeEvidence(
    before: dict[str, dict[str, str]],
    after: dict[str, dict[str, str]],
    beforeWriters: list[dict[str, Any]],
    afterWriters: list[dict[str, Any]],
    inherited: dict[str, str],
) -> dict[str, Any]:
    rootChanges = changedExternalPaths(before, after)
    changedPaths = sorted({
        _externalChangePath(rootName, relative, inherited)
        for rootName, paths in rootChanges.items()
        for relative in paths
    })
    attributed, unattributed = attributeExternalChanges(changedPaths, beforeWriters, afterWriters)
    return {
        "root_changes": rootChanges,
        "changed_paths": changedPaths,
        "attributed": attributed,
        "unattributed": unattributed,
    }


def resolveRuntimeRoots() -> dict[str, str]:
    from neurova.core.agent_workspaces import get_agent_workspaces_root
    from neurova.core.data_root import get_data_root
    from neurova.evolution.rsi.rollback_manager import resolve_rollback_state_path
    from neurova.models.cost_store import LlmCostStore

    cost = LlmCostStore(db_path=os.environ["NEUROVA_LLM_COST_DB"])
    rollback = resolve_rollback_state_path()
    return {
        "data": str(get_data_root().resolve()),
        "workspace": str(get_agent_workspaces_root().resolve()),
        "cost": str(Path(cost._db_path).resolve()),
        "rsi": str(Path(os.environ["NEUROVA_RSI_RECEIPTS"]).resolve()),
        "evolution": str(rollback.resolve()) if rollback else "",
    }


def _assertRootsInside(dataRoot: Path, resolved: dict[str, str]) -> None:
    root = dataRoot.resolve()
    for name, rawPath in resolved.items():
        if not rawPath:
            raise AssertionError(f"生产解析器未给出 {name} 落点")
        path = Path(rawPath).resolve()
        if path != root and root not in path.parents:
            raise AssertionError(f"生产解析器把 {name} 指到临时根外: {path}")


def _freePort() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class HttpClient:
    def __init__(self, baseUrl: str, token: str = ""):
        self.baseUrl = baseUrl.rstrip("/")
        self.token = token
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.baseUrl + path, data=data, headers=headers)
        try:
            with self.opener.open(request, timeout=180) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError:
                parsed = {"raw": body}
            return exc.code, parsed

    def stream(self, path: str, payload: dict[str, Any]) -> str:
        headers = {
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.token}",
        }
        request = urllib.request.Request(
            self.baseUrl + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
        )
        with self.opener.open(request, timeout=180) as response:
            return response.read().decode("utf-8")


def _waitHealth(baseUrl: str, process: subprocess.Popen, timeout: float = 90) -> None:
    client = HttpClient(baseUrl)
    deadline = time.monotonic() + timeout
    lastError: Exception | None = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"后端提前退出: {process.returncode}")
        try:
            status, payload = client.request("/health")
            if status == 200 and payload.get("status") == "ok":
                return
            lastError = AssertionError(f"/health 返回 {status}: {payload}")
        except Exception as exc:
            lastError = exc
        time.sleep(0.25)
    raise TimeoutError(f"后端 {timeout}s 内未就绪: {lastError}")


def _reap(process: subprocess.Popen) -> bool:
    if process.poll() is not None:
        return True
    if os.name == "nt":
        process.send_signal(signal.CTRL_BREAK_EVENT)
    else:
        process.terminate()
    try:
        process.wait(timeout=20)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)
    return process.poll() is not None


@contextmanager
def runningBackend(env: dict[str, str], port: int, logPath: Path):
    if Path(sys.executable).resolve() != PROJECT_PYTHON.resolve():
        raise RuntimeError(f"必须使用项目解释器: {PROJECT_PYTHON}")
    with logPath.open("wb") as log:
        process = subprocess.Popen(
            [sys.executable, str(REPO_ROOT / "start_server.py"), "--backend"],
            cwd=REPO_ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
    try:
        _waitHealth(f"http://127.0.0.1:{port}", process)
        yield process
    finally:
        _reap(process)


def _login(baseUrl: str) -> str:
    status, payload = HttpClient(baseUrl).request("/api/v1/auth/login", {
        "username": "pipeline_split_live",
        "password": "pipeline-split-local-only",
    })
    if status != 200 or not payload.get("access_token"):
        raise AssertionError(f"临时账号登录失败: {status} {payload}")
    return str(payload["access_token"])


def _waitAssistantMessages(sessionId: str, timeout: float = 15) -> list[dict[str, Any]]:
    from neurova.session_repository import get_session_repository

    repo = get_session_repository()
    deadline = time.monotonic() + timeout
    while True:
        messages = repo.get_history(agent_id="default", session_id=sessionId)
        assistants = [
            message for message in messages
            if isinstance(message, dict) and message.get("role") == "assistant"
        ]
        if assistants or time.monotonic() >= deadline:
            return assistants
        time.sleep(0.2)


def runHttpScenarios(
    scenarios: tuple[str, ...], env: dict[str, str], port: int, dataRoot: Path,
) -> tuple[dict[str, Any], list[str]]:
    statuses: dict[str, Any] = {}
    failures: list[str] = []
    baseUrl = f"http://127.0.0.1:{port}"
    logPath = dataRoot / "backend-live.log"
    processReaped = False
    startupErrorCount = 0
    with runningBackend(env, port, logPath) as process:
        try:
            token = _login(baseUrl)
            client = HttpClient(baseUrl, token)
            statuses["health"] = "ok"
            statuses["login"] = "ok"
            startupLines = logPath.read_text(encoding="utf-8", errors="replace").splitlines() if logPath.exists() else []
            startupErrorCount = sum("[ERROR]" in line for line in startupLines)
            if "chat" in scenarios:
                sessionId = f"pipeline-http-{uuid.uuid4().hex}"
                status, payload = client.request("/api/v1/chat", {
                    "message": "请回复：真实 HTTP 活验", "agent_id": "default", "session_id": sessionId,
                })
                data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
                assistants = _waitAssistantMessages(sessionId)
                ok = status == 200 and bool(data.get("reply")) and len(assistants) == 1
                statuses["chat"] = {"status": status, "reply": data.get("reply"), "assistant_count": len(assistants)}
                if not ok:
                    failures.append(f"chat 活验失败: {status} {payload} assistants={len(assistants)}")
            if "stream" in scenarios:
                sessionId = f"pipeline-stream-{uuid.uuid4().hex}"
                text = client.stream("/api/v1/chat/stream", {
                    "message": "请回复：真实 SSE 活验", "agent_id": "default", "session_id": sessionId,
                })
                frames = parseSseFrames(text)
                done = requireSingleDone(frames)
                starts = [payload for event, payload in frames if event == "start"]
                content = "".join(str(payload.get("content") or "") for event, payload in frames if event in ("message", "content"))
                ok = bool(starts and starts[0].get("session_id")) and bool(content.strip()) and bool(done)
                statuses["stream"] = {"start": starts[:1], "content_length": len(content), "done": done}
                if not ok:
                    failures.append(f"stream 活验缺 start/content/done: {statuses['stream']}")
            if "console" in scenarios:
                text = client.stream("/api/v1/console/chat", {
                    "message": "请回复：真实 console SSE 活验", "agent_id": "default", "stream": True,
                })
                frames = parseSseFrames(text)
                first = frames[0][1] if frames else {}
                try:
                    consoleTurn = requireConsoleTurn(frames, "真实 console SSE 活验")
                    statuses["console"] = {
                        "first": first,
                        "frame_count": len(frames),
                        "content_length": len(consoleTurn["content"]),
                        "done": consoleTurn["done"],
                    }
                except AssertionError as exc:
                    statuses["console"] = {"first": first, "frame_count": len(frames)}
                    failures.append(f"console 活验失败: {exc}")
            if "console_ws" in scenarios:
                from websockets.sync.client import connect

                issuedStatus, issuedPayload = client.request(
                    "/api/v1/auth/ws-ticket", {"scope": "console", "target": "pipeline-split"}
                )
                wsTicket = ((issuedPayload.get("data") or {}).get("ticket") or "") if issuedStatus == 200 else ""
                if not wsTicket:
                    failures.append(f"console_ws ticket 签发失败: {issuedStatus} {issuedPayload}")
                with connect(
                    f"ws://127.0.0.1:{port}/api/v1/console/ws/pipeline-split?ticket={wsTicket}",
                    open_timeout=15,
                    close_timeout=5,
                ) as websocket:
                    websocket.send(json.dumps({"type": "ping"}))
                    pong = parseWsFrame(websocket.recv(timeout=15))
                ok = pong.get("type") == "pong" and isinstance(pong.get("timestamp"), (int, float))
                statuses["console_ws"] = pong
                if not ok:
                    failures.append(f"console WebSocket ping/pong 失败: {pong}")
        except Exception as exc:
            failures.append(f"HTTP 活验异常: {type(exc).__name__}: {exc}")
        finally:
            processReaped = _reap(process)
    lines = logPath.read_text(encoding="utf-8", errors="replace").splitlines() if logPath.exists() else []
    expectedSignatures = ("Failed to save trace",) if any(name in scenarios for name in ("stream", "console")) else ()
    expectedErrorBudget = sum(name in scenarios for name in ("stream", "console"))
    errors = classifyErrors(lines, expectedSignatures=expectedSignatures)
    statuses["startup_error_count"] = startupErrorCount
    statuses["unexpected_error_count"] = errors["unexpected"]
    statuses["expected_error_matches"] = errors["expected"]
    statuses["known_baseline_errors"] = list(expectedSignatures) if errors["expected"] else []
    statuses["process_reaped"] = processReaped
    if startupErrorCount:
        failures.append(f"后端启动阶段存在 {startupErrorCount} 条 ERROR")
    if errors["unexpected"]:
        failures.append(f"后端日志存在 {errors['unexpected']} 条非预期 ERROR")
    if errors["expected"] > expectedErrorBudget:
        failures.append(
            f"既存 trace 序列化 ERROR 超出精确预算: {errors['expected']} > {expectedErrorBudget}"
        )
    if not processReaped:
        failures.append("后端子进程未回收")
    return statuses, failures


class DeterministicLlm:
    def __init__(self, config: Any):
        self.config = config

    async def chat(self, messages=None, **kwargs):
        from neurova.llm_client import LLMResponse

        return LLMResponse(content="真实管线本地确定性回复", finish_reason="stop")

    async def chat_stream(self, messages=None, **kwargs):
        from neurova.llm_client import LLMResponse

        yield LLMResponse(content="真实管线本地确定性回复", finish_reason="stop")


class FailingLlm:
    def __init__(self, config: Any):
        self.config = config

    async def chat(self, messages=None, **kwargs):
        from neurova.llm_client import LLMError

        raise LLMError("pipeline-split injected LLM failure")

    async def chat_stream(self, messages=None, **kwargs):
        from neurova.llm_client import LLMError

        raise LLMError("pipeline-split injected LLM failure")
        yield


def _makeLocalSinkAdapter():
    from neurova.channels.base import ChannelAdapter, ChannelConfig

    class LocalSinkAdapter(ChannelAdapter):
        voiceOutMode = "none"

        def __init__(self):
            super().__init__(ChannelConfig(channel_type="local"))
            self._connected = True
            self.sent: list[dict[str, Any]] = []

        async def connect(self):
            return True

        async def disconnect(self):
            self._connected = False

        async def send_message(self, chat_id, content, message_type="text", **kwargs):
            self.sent.append({"chat_id": chat_id, "content": content, "message_type": message_type, **kwargs})
            return f"local-{len(self.sent)}"

    return LocalSinkAdapter()


def _buildLiveAgent(dataRoot: Path):
    from neurova.agent_config import AgentConfigManager
    from neurova.agent_core import Agent, AgentConfig

    registry = AgentConfigManager()
    if registry.get_agent("pipeline_split_live") is None and not registry.create_agent(
        "pipeline_split_live",
        "pipeline_split_live",
        config={"llm_model": "gpt-4o-mini"},
        owner_user_id="pipeline-split-owner",
    ):
        raise RuntimeError("真实 Agent 登记失败")
    config = AgentConfig(
        name="pipeline_split_live",
        agent_id="pipeline_split_live",
        workspace_path=str(dataRoot / "agent-workspace"),
        llm_model="gpt-4o-mini",
        enable_tts=False,
        enable_asr=False,
        enable_evolution=False,
        enable_cognitive_capabilities=False,
        behavior_rules=["DEV_MARK"],
        owner_user_id="pipeline-split-owner",
    )
    agent = Agent(config)
    client = DeterministicLlm(agent.llm_client.config)
    agent.llm_client = client
    if getattr(agent, "loop", None) is not None:
        agent.loop.llm_client = client
    return agent


def _sessionHistory(agent, sessionId: str) -> list[dict[str, Any]]:
    return list(agent.session_manager.get_history(agent.config.agent_id, sessionId) or [])


def _summaryFields(message: dict[str, Any]) -> dict[str, Any]:
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    return {key: metadata[key] for key in ("summary", "memory_summary", "reflection_summary") if key in metadata}


async def _runContext(agent) -> dict[str, Any]:
    from neurova.context.envelope import parse_envelope

    messages = await agent.context_orchestrator.build_context(
        user_input="NOW",
        session_context=[{"role": "user", "content": "WIN_MARK"}],
        relevant_memories=[{"content": "MEM_MARK"}],
    )
    devIndex = next((index for index, message in enumerate(messages) if "DEV_MARK" in str(message.get("content", ""))), -1)
    winIndex = next((index for index, message in enumerate(messages) if "WIN_MARK" in str(message.get("content", ""))), -1)
    if devIndex < 0 or winIndex <= devIndex:
        raise AssertionError(f"developer/window 段序不成立: dev={devIndex} win={winIndex}")
    if not messages or messages[-1].get("role") != "user" or not str(messages[-1].get("content", "")).rstrip().endswith("NOW"):
        raise AssertionError("末条 user/envelope 段序不成立")
    envelope = parse_envelope(str(messages[-1].get("content", "")))
    if "MEM_MARK" not in json.dumps(envelope, ensure_ascii=False):
        raise AssertionError("记忆未进入末条 envelope")
    return {"developer_index": devIndex, "window_index": winIndex, "envelope": envelope}


async def _runChannel(agent) -> dict[str, Any]:
    from neurova.channels.base import ChannelEventType, ChannelMessage
    from neurova.channels.channel_router import make_handler
    from neurova.channels.manager import get_channel_manager

    manager = get_channel_manager()
    sink = _makeLocalSinkAdapter()
    agentId = str(agent.config.agent_id)
    manager.register_adapter(sink, agent_id=agentId)
    manager.set_message_handler(make_handler(manager, lambda requestedId: agent if requestedId == agentId else None))
    message = ChannelMessage(
        channel_type="local",
        message_id=f"live-{uuid.uuid4().hex}",
        sender_id="channel-live-user",
        sender_name="渠道活验",
        content="请回复：真实渠道活验",
        chat_id="channel-live-chat",
        metadata={},
    )
    try:
        await sink._emit_event(ChannelEventType.MESSAGE_RECEIVED, message)
    finally:
        manager.unregister_adapter("local", agent_id=agentId)
    if not sink.sent or "真实管线本地确定性回复" not in str(sink.sent[-1].get("content", "")):
        raise AssertionError(f"渠道真实 Agent.chat 未回写出站: {sink.sent}")
    return {"sent": sink.sent, "session_id": manager.resolve_session_scope_id(message)}


async def _runFailure(agent) -> dict[str, Any]:
    from neurova.agent.chat_pipeline import ChatContext, ChatPipeline
    from neurova.core.identity_context import clear_request_user_id, set_request_user_id
    from neurova.llm_client import LLMError

    sessionId = f"pipeline-failure-{uuid.uuid4().hex}"
    original = agent.llm_client
    failing = FailingLlm(original.config)
    agent.llm_client = failing
    if getattr(agent, "loop", None) is not None:
        agent.loop.llm_client = failing
    context = ChatContext(
        user_input="请触发一次确定性失败",
        session_id=sessionId,
        metadata={"user_id": "pipeline-failure-user"},
    )
    set_request_user_id("pipeline-failure-user")
    try:
        try:
            await ChatPipeline(agent).execute(context)
        except LLMError as exc:
            if "pipeline-split injected LLM failure" not in str(exc):
                raise
        else:
            raise AssertionError("LLM 边界注入失败后管线未如实抛出")
    finally:
        clear_request_user_id()
        agent.llm_client = original
        if getattr(agent, "loop", None) is not None:
            agent.loop.llm_client = original
    history = _sessionHistory(agent, sessionId)
    assistants = [message for message in history if message.get("role") == "assistant"]
    users = [message for message in history if message.get("role") == "user"]
    if len(users) != 1 or len(assistants) != 1 or context.post_chat_ran:
        raise AssertionError(
            f"失败轮落盘不唯一或 post-chat 重复: users={len(users)} assistants={len(assistants)} "
            f"post_chat_ran={context.post_chat_ran}"
        )
    return {"users": len(users), "assistants": len(assistants), "post_chat_ran": context.post_chat_ran}


async def _runDrain(agent, sessionId: str) -> dict[str, Any]:
    before = [message for message in _sessionHistory(agent, sessionId) if message.get("role") == "assistant"]
    if not before:
        raise AssertionError("drain 活验找不到真实 assistant 轮次")
    summariesBefore = [_summaryFields(message) for message in before]
    waited = await agent.post_chat_pipeline.drain_background(timeout=30)
    pending = list(getattr(agent.post_chat_pipeline, "_bg_tasks", set()))
    backgroundFailures = list(agent.post_chat_pipeline._background_failures())
    after = [message for message in _sessionHistory(agent, sessionId) if message.get("role") == "assistant"]
    summariesAfter = [_summaryFields(message) for message in after]
    if pending or backgroundFailures or summariesBefore != summariesAfter:
        raise AssertionError(
            f"drain 未清空或摘要漂移: waited={waited} pending={len(pending)} "
            f"errors={backgroundFailures} before={summariesBefore} after={summariesAfter}"
        )
    return {"waited": waited, "pending": len(pending), "background_failures": backgroundFailures}


def _crystallizerTotals(statePath: Path) -> tuple[int, int]:
    if not statePath.exists():
        return 0, 0
    state = json.loads(statePath.read_text(encoding="utf-8"))
    observations = evidenced = 0
    for key, aggregate in state.items():
        if key == "pending" or not isinstance(aggregate, dict):
            continue
        observations += int(aggregate.get("observations", 0) or 0)
        evidenced += int(aggregate.get("evidenced", 0) or 0)
    return observations, evidenced


def runFeedbackScenario(dataRoot: Path) -> dict[str, Any]:
    from fastapi.testclient import TestClient

    from neurova.agent_config import AgentConfigManager
    from neurova.api.app import create_app
    from neurova.api.auth import decode_token
    from neurova.api.endpoints import get_agent_instance
    from neurova.cognitive_layers.meta_cognition_layer.growth_log import ReflectionType
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.foundation.read_surface import attachGovernance
    from neurova.knowledge.repository import get_knowledge_repository
    from neurova.session_repository import get_session_repository

    app = create_app()
    readings: dict[str, Any] = {}
    with TestClient(app) as client:
        loginResponse = client.post("/api/v1/auth/login", json={
            "username": "pipeline_split_live", "password": "pipeline-split-local-only",
        })
        status, login = loginResponse.status_code, loginResponse.json()
        if status != 200 or not login.get("access_token"):
            raise AssertionError(f"反馈活验登录失败: {status} {login}")
        headers = {"Authorization": f"Bearer {login['access_token']}"}
        identity = decode_token(str(login["access_token"])) or {}
        userId = str(identity.get("user_id") or identity.get("sub") or "")
        if not userId:
            raise AssertionError("登录 token 未携带真实用户身份")
        agent = get_agent_instance(agent_id="default")
        if agent is None:
            raise AssertionError("反馈活验未装配真实 default agent")
        registry = AgentConfigManager()
        if registry.get_agent("default") is None and not registry.create_agent(
            "default", "Neurova", config={"llm_model": "gpt-4o-mini"},
            owner_user_id=userId,
        ):
            raise AssertionError("反馈活验 default agent 登记失败")
        question = "请复述并记住这条活验知识：Neurova 反馈闭环使用真实读写链路"
        knowledge = get_knowledge_repository().create_knowledge(
            agent_id="default",
            title="反馈活验知识",
            content=question,
            category="general",
            source="pipeline-split-live",
            detect_conflict=False,
        )
        knowledgeId = str(knowledge["knowledge_id"])
        factStore = get_knowledge_fact_store()
        factId = factStore.upsertFact(
            "default", "feedback-live-subject", "records", knowledgeId, question,
            recordKind="narrative", sourceTurnId=f"entry:{knowledgeId}",
        )
        reflection = client.portal.call(lambda: agent.growth_log_manager.generate_log(
            type=ReflectionType.IMPROVEMENT,
            title="反馈活验反思",
            content="反馈活验需要读取真实状态，不能只统计调用次数。",
            confidence=0.8,
        ))
        crystallizer = agent.crystallizer
        crystallizer.observe(tool_name="calculator", context=question, success=None)
        observationsSeeded, evidencedSeeded = _crystallizerTotals(Path(crystallizer._state_path))
        sessionId = get_session_repository().create_session(
            agent_id="default", user_id=userId, title="反馈活验会话",
        )
        chatResponse = client.post("/api/v1/chat", headers=headers, json={
            "message": question, "agent_id": "default", "session_id": sessionId,
        })
        status, chat = chatResponse.status_code, chatResponse.json()
        if status != 200:
            raise AssertionError(f"反馈活验聊天失败: {status} {chat}")
        repo = get_session_repository()
        history = repo.get_history(agent_id="default", session_id=sessionId)
        assistants = [message for message in history if message.get("role") == "assistant"]
        if len(assistants) != 1:
            raise AssertionError(f"反馈活验 assistant 轮次不唯一: {len(assistants)}")
        assistant = assistants[0]
        metadata = assistant.get("metadata") if isinstance(assistant.get("metadata"), dict) else {}
        lineageIds = list(metadata.get("knowledge_lineage_ids") or [])
        reflectionIds = list(metadata.get("injected_reflections") or [])
        if factId not in lineageIds:
            raise AssertionError(f"真实聊天未注入预期 fact lineage: {lineageIds}")
        if reflection.id not in reflectionIds:
            raise AssertionError(f"真实聊天未注入预期反思: {reflectionIds}")
        client.portal.call(lambda: agent.post_chat_pipeline.drain_background(timeout=30))
        observationsBefore, evidencedBefore = _crystallizerTotals(Path(crystallizer._state_path))
        memories = [
            memory for memory in agent.memory_agent.get_memories(limit=200)
            if question in str(memory.get("content", ""))
        ]
        if not memories:
            raise AssertionError("反馈活验聊天后未读到真实轮次记忆")
        temperaturesBefore = {str(memory.get("id")): memory.get("temperature") for memory in memories}
        timestamp = str(assistant["timestamp"])
        target = repo.find_session(sessionId)
        if not target:
            raise AssertionError(
                f"真实仓储无法按 session_id 定位会话: session={sessionId} "
                f"history={len(history)} data_root={os.environ.get('NEUROVA_DATA_DIR')}"
            )
        feedbackResponse = client.post("/api/v1/console/chat/feedback", headers=headers, json={
            "session_id": sessionId, "timestamp": timestamp, "feedback": "like",
        })
        status, feedback = feedbackResponse.status_code, feedbackResponse.json()
        if status != 200:
            raise AssertionError(f"反馈端点失败: {status} {feedback}")
        roundData = repo.get_round(agent_id="default", session_id=sessionId, timestamp=timestamp)
        assistantAfter = (roundData or {}).get("assistant") or {}
        metadataAfter = assistantAfter.get("metadata") if isinstance(assistantAfter.get("metadata"), dict) else {}
        if metadataAfter.get("feedback") != "like":
            raise AssertionError("feedback 未读回 assistant metadata")
        facts, factLineage = attachGovernance(
            factStore, [{"knowledge_id": knowledgeId, "lineage_id": factId}], enrich=False,
        )
        adoption = facts[0].get("adoption_outcome") if facts else None
        if adoption != "success":
            raise AssertionError(f"fact adoption 未读回: {adoption}")
        logs = agent.growth_log_manager.read_logs(limit=200)
        reflectionAfter = next((entry for entry in logs if entry.id == reflection.id), None)
        if reflectionAfter is None or getattr(reflectionAfter.status, "value", reflectionAfter.status) != "validated":
            raise AssertionError(f"反思未读回 validated: {reflectionAfter}")
        memoriesAfter = [
            memory for memory in agent.memory_agent.get_memories(limit=200)
            if question in str(memory.get("content", ""))
        ]
        changedTemperatures = {
            str(memory.get("id")): {
                "before": temperaturesBefore.get(str(memory.get("id"))),
                "after": memory.get("temperature"),
            }
            for memory in memoriesAfter
            if memory.get("temperature") != temperaturesBefore.get(str(memory.get("id")))
        }
        if not changedTemperatures:
            raise AssertionError("反馈后记忆温度未发生真实变化")
        observationsAfter, evidencedAfter = _crystallizerTotals(Path(crystallizer._state_path))
        if evidencedAfter <= evidencedBefore or observationsAfter != observationsBefore:
            raise AssertionError(
                f"结晶证据未按补票写入: observations {observationsBefore}->{observationsAfter}, "
                f"evidenced {evidencedBefore}->{evidencedAfter}"
            )
        entryAfter = get_knowledge_repository().get_item("default", knowledgeId) or {}
        readings.update({
            "feedback": metadataAfter.get("feedback"),
            "fact_id": factId,
            "fact_adoption": adoption,
            "fact_lineage": factLineage,
            "reflection_id": reflection.id,
            "reflection_status": getattr(reflectionAfter.status, "value", reflectionAfter.status),
            "memory_temperatures": changedTemperatures,
            "crystallizer": {
                "seeded_observations": observationsSeeded,
                "seeded_evidenced": evidencedSeeded,
                "observations_before": observationsBefore,
                "observations_after": observationsAfter,
                "evidenced_before": evidencedBefore,
                "evidenced_after": evidencedAfter,
            },
            "entry_adoption": entryAfter.get("adoption_outcome"),
        })
    return readings


async def _runProcessScenarios(
    scenarios: tuple[str, ...], dataRoot: Path,
) -> tuple[dict[str, Any], list[str]]:
    statuses: dict[str, Any] = {}
    failures: list[str] = []
    agent = None
    channelSessionId = ""
    try:
        if any(name in scenarios for name in ("context", "channel", "failure", "drain")):
            agent = _buildLiveAgent(dataRoot)
        if "context" in scenarios:
            try:
                statuses["context"] = await _runContext(agent)
            except Exception as exc:
                failures.append(f"context 活验失败: {type(exc).__name__}: {exc}")
        if "channel" in scenarios:
            try:
                channelResult = await _runChannel(agent)
                channelSessionId = str(channelResult.pop("session_id"))
                statuses["channel"] = channelResult
            except Exception as exc:
                failures.append(f"channel 活验失败: {type(exc).__name__}: {exc}")
        if "failure" in scenarios:
            try:
                statuses["failure"] = await _runFailure(agent)
            except Exception as exc:
                failures.append(f"failure 活验失败: {type(exc).__name__}: {exc}")
        if "drain" in scenarios:
            try:
                if not channelSessionId:
                    setupResult = await _runChannel(agent)
                    channelSessionId = str(setupResult.pop("session_id"))
                statuses["drain"] = await _runDrain(agent, channelSessionId)
            except Exception as exc:
                failures.append(f"drain 活验失败: {type(exc).__name__}: {exc}")
        if "feedback" in scenarios:
            try:
                statuses["feedback"] = runFeedbackScenario(dataRoot)
            except Exception as exc:
                failures.append(f"feedback 活验失败: {type(exc).__name__}: {exc}")
    finally:
        if agent is not None:
            try:
                await agent.shutdown()
            except Exception as exc:
                failures.append(f"真实 Agent 关停失败: {type(exc).__name__}: {exc}")
    return statuses, failures


def _writeJson(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", choices=("all", *ALL_SCENARIOS), default="all")
    parser.add_argument("--output", required=True)
    parser.add_argument("--port", type=int, default=19527)
    args = parser.parse_args(argv)
    if Path(sys.executable).resolve() != PROJECT_PYTHON.resolve():
        raise RuntimeError(f"必须使用项目解释器: {PROJECT_PYTHON}")
    scenarios = ALL_SCENARIOS if args.scenario == "all" else (args.scenario,)
    port = _freePort() if args.port == 0 else args.port
    dataRoot, env, inherited = prepareIsolation(port)
    beforeStates: dict[str, dict[str, str]] | None = None
    afterStates: dict[str, dict[str, str]] | None = None
    payload: dict[str, Any] = {
        "created_at": _utcNow(),
        "scenario": args.scenario,
        "ok": False,
        "failures": [],
        "statuses": {},
        "startup_error_count": 0,
        "unexpected_error_count": 0,
        "expected_error_matches": 0,
        "data_root": str(dataRoot),
        "resolved_roots": {},
        "external_roots_before": {},
        "external_roots_after": {},
        "external_writers_before": [],
        "external_writers_after": [],
        "external_root_changes": {},
        "external_changed_paths": [],
        "attributed_external_changes": [],
        "unattributed_external_changes": [],
        "process_reaped": True,
        "python": sys.executable,
    }
    try:
        payload["external_writers_before"] = externalDataWriterSnapshot()
        beforeStates = externalRootStates(inherited)
        payload["external_roots_before"] = {
            name: _stateFingerprint(state) for name, state in beforeStates.items()
        }
        payload["resolved_roots"] = resolveRuntimeRoots()
        _assertRootsInside(dataRoot, payload["resolved_roots"])
        httpScenarios = tuple(name for name in scenarios if name in HTTP_SCENARIOS)
        processScenarios = tuple(name for name in scenarios if name in PROCESS_SCENARIOS)
        if httpScenarios:
            httpStatuses, failures = runHttpScenarios(httpScenarios, env, port, dataRoot)
            payload["statuses"].update(httpStatuses)
            payload["failures"].extend(failures)
            for key in ("startup_error_count", "unexpected_error_count", "expected_error_matches", "process_reaped"):
                payload[key] = httpStatuses.get(key, payload[key])
        if processScenarios:
            processStatuses, failures = asyncio.run(_runProcessScenarios(processScenarios, dataRoot))
            payload["statuses"].update(processStatuses)
            payload["failures"].extend(failures)
    except Exception as exc:
        payload["failures"].append(f"活验入口异常: {type(exc).__name__}: {exc}")
    finally:
        try:
            afterStates = externalRootStates(inherited)
            payload["external_roots_after"] = {
                name: _stateFingerprint(state) for name, state in afterStates.items()
            }
            payload["external_writers_after"] = externalDataWriterSnapshot()
            if beforeStates is not None:
                evidence = externalChangeEvidence(
                    beforeStates,
                    afterStates,
                    payload["external_writers_before"],
                    payload["external_writers_after"],
                    inherited,
                )
                payload["external_root_changes"] = evidence["root_changes"]
                payload["external_changed_paths"] = evidence["changed_paths"]
                payload["attributed_external_changes"] = evidence["attributed"]
                payload["unattributed_external_changes"] = evidence["unattributed"]
                if evidence["unattributed"]:
                    payload["failures"].append(
                        "外部数据根存在未归属变更: " + ", ".join(evidence["unattributed"])
                    )
        except Exception as exc:
            payload["failures"].append(f"外部根取证失败: {type(exc).__name__}: {exc}")
        payload["ok"] = not payload["failures"] and payload["process_reaped"]
        payload["finished_at"] = _utcNow()
        _writeJson(Path(args.output), payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
