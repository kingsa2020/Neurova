# -*- coding: utf-8 -*-
"""文件、Git、数据库与文档产物工具族。"""
import asyncio
import os
import re
import sqlite3
from typing import Dict, List, Optional

from neurova.document_model import DocSettings
from neurova.document_pdf import RenderUnavailable, render_document
from neurova.document_sources import parse_html, parse_markdown
from neurova.tool_layers.tool_process import reapToolProcessTree
from neurova.tool_layers.tool_unsupported import toolUnsupportedResult

__all__ = ["FileDataToolsMixin"]


_SLUG_RE = re.compile(r"[^A-Za-z0-9]+")


def _ascii_slug(text: str, max_len: int = 40) -> str:
    """产物文件名用的 ASCII slug。

    产物路由 `GET /generation/files/{name}` 有 `[A-Za-z0-9._-]+` 白名单，
    中文名会被拒在鉴权路由之外——标题进 PDF 元数据，不进文件名。
    """
    return (_SLUG_RE.sub("-", text or "").strip("-").lower()[:max_len]) or "document"


class FileDataToolsMixin:
    # file_search 跳过的噪音目录（依赖/构建/版本控制）
    _SEARCH_SKIP_DIRS = frozenset({
        ".git", ".hg", ".svn", "node_modules", "__pycache__",
        ".venv", "venv", "dist", "build", ".idea", ".vscode",
    })

    # file_parse 文本族扩展名：走 decode 通道（与 attachment_parser 文本族口径一致）
    _PARSE_TEXT_EXTS = frozenset({".txt", ".md", ".rst", ".json", ".yaml", ".yml", ".toml", ".log"})

    # 解析前置体积闸门（50MB）——防超大文件拖垮内存；超限诚实报错
    _PARSE_MAX_BYTES = 50 * 1024 * 1024

    # git 子命令白名单（工具输入域契约，非治理守卫）：读操作 + 写操作
    # （写操作能否执行由 tool_guard git_write_operation 规则在治理层裁决）
    _GIT_ALLOWED_SUBCOMMANDS = frozenset({
        # 读
        "status", "diff", "log", "show", "blame", "ls-files", "cat-file",
        "rev-parse", "describe", "shortlog", "grep", "branch", "tag",
        "remote", "config", "ls-tree",
        # 写（治理层 ASK 确认后才到这）
        "add", "commit", "push", "pull", "fetch", "clone", "checkout",
        "switch", "restore", "merge", "rebase", "reset", "revert",
        "cherry-pick", "stash", "clean", "am", "apply", "init", "mv", "rm",
        "worktree", "submodule", "gc", "prune", "bisect",
    })

    # 改变仓库锚点/执行路径的全局选项——仓库位置只由 path 参数决定
    # （09-08 工作区契约），执行路径不得被命令行改写。
    _GIT_REPO_ANCHOR_OPTIONS = ("--git-dir", "--work-tree", "-C", "--namespace", "--exec-path")

    _PDF_MAX_IMAGES = 20

    _PDF_MAX_IMAGE_BYTES = 20 * 1024 * 1024

    async def _execute_file_read(self, params: Dict) -> Dict:
        """执行文件读取"""
        offset = params.get("offset", 0)
        encoding = params.get("encoding", "utf-8")

        file_path, err = self._resolve_agent_path(params.get("file_path", ""))
        if err:
            return {"error": err}

        try:
            # 审计 P1-E1：同步文件 I/O 经 to_thread 下沉（同 web_search 模式）
            def _read() -> Dict:
                with open(file_path, "r", encoding=encoding) as f:
                    lines = f.readlines()
                    if offset > 0:
                        lines = lines[offset - 1 :]  # offset 从 1 开始
                    content = "".join(lines)
                    return {"content": content, "lines": len(lines)}

            return await asyncio.to_thread(_read)
        except Exception as e:
            return {"error": str(e)}

    async def _execute_enterprise_data_query(self, params: Dict) -> Dict:
        """企业数据只读问数（P2-2 车道D）：nl2sql 管线生成只读 SQL，连接器只读执行。

        - 总闸 ``NEUROVA_NL2SQL_ENABLED`` 关 → 结构化 ``capability_disabled``
          工具错误（转译为工具错误，不抛裸异常；总闸语义与 REST 面同源不变）；
        - 租户隔离在源配置层（loadConfig 本租户查无即 source_not_found）；
        - 只读硬闸在连接器层（``connectors_sql.assertReadonlySelect``）；
        - LLM 生成走本仓 llm_client 管线，usage 由既有 cost 链自动记账。
        """
        from neurova.api.endpoints.knowledge_nl2sql import (
            llmCallFromClients,
            runReadonlyDataQuestion,
        )

        question = str(params.get("question") or "").strip()
        if not question:
            return {"success": False, "code": "invalid_params",
                    "error": "缺少 question 参数（自然语言数据问题）"}
        sourceId = str(params.get("source_id") or "").strip()
        try:
            maxRows = int(params.get("max_rows") or 50)
        except (TypeError, ValueError):
            maxRows = 50
        maxRows = max(1, min(maxRows, 200))

        # LLM 候选：执行本工具的 agent 自己的 llm_client 优先，回退运行时
        # 注册表其余活跃 agent（与 REST 面同一解析单源，不新造解析式）。
        clients = []
        own = getattr(self._agent, "llm_client", None)
        if own is not None:
            clients.append(own)
        try:
            from neurova.api.endpoints.knowledge_common import resolveAgentLlmClients

            clients.extend(c for c in resolveAgentLlmClients(None) if c is not own)
        except Exception:  # noqa: BLE001 - 注册表不可用只剩自身候选
            pass
        llmCall = llmCallFromClients(clients)

        from neurova.auth.user_group_model import currentUserTenantId

        tenant = currentUserTenantId()
        _user_id, agent_id = self._agent_identity()
        # 管线是同步阻塞段（LLM + SQL 执行），落线程池不拖垮事件循环；
        # 内部 run_async_safely 桥在 worker 线程自洽（mem_core 既有语义）。
        result = await asyncio.to_thread(
            runReadonlyDataQuestion, tenant, sourceId, question,
            llmCall, str(agent_id or ""), maxRows)

        status = str(result.get("status") or "")
        if status == "capability_disabled":
            return {"success": False, "code": "capability_disabled",
                    "error": str(result.get("error") or "NL2SQL 能力未开启")}
        if status == "source_not_found":
            return {"success": False, "code": "source_not_found",
                    "error": str(result.get("error") or "企业源不可见或未提交")}
        return result

    async def _execute_query_database(self, params: Dict) -> Dict:
        """只读数据集查询（T-05）：附件句柄 → 表结构 / 样例行 / 只读 SQL。

        安全边界四道全在 `attachment_dataset`（句柄域 / 只读连接 / SQL 白名单 /
        有界），本处只做**身份串联**：属主校验用 `get_attachment_info(file_id, 调用者)`
        取元数据，取字节用 `get_attachment_bytes(file_id)`。两者都走附件域的既有
        咽喉，本处**不开任何按路径读取的口子**（D1：形参里没有 file_path）。
        """
        from neurova.api.endpoints import files_api
        from neurova.attachment_dataset import (
            assertReadOnlySql,
            extractSqlTables,
            materializeReadOnlyCopy,
            normalizeRowLimit,
            openReadOnlyConnection,
            readDatasetSummary,
            runReadOnlyQuery,
        )

        file_id = str(params.get("file_id") or "").strip()
        if not file_id:
            return {"error": "缺少 file_id 参数（附件取用凭证，见注入文案里的句柄）"}

        caller_user_id, _agent_id = self._agent_identity()
        info = files_api.get_attachment_info(file_id, caller_user_id)
        if not info:
            return {
                "error": f"附件不存在或不属于当前用户: {file_id}（跨用户句柄一律拒绝）"
            }

        data = files_api.get_attachment_bytes(file_id)
        if not data:
            return {"error": f"附件字节不可读: {file_id}"}

        row_limit = normalizeRowLimit(params.get("row_limit"))
        sql = params.get("sql")
        if sql is not None and not str(sql).strip():
            sql = None

        def _run() -> Dict:
            copy_path = materializeReadOnlyCopy(
                file_id, data, str(info.get("filename") or "")
            )
            conn = openReadOnlyConnection(copy_path)
            try:
                if sql is None:
                    return readDatasetSummary(conn, row_limit)
                # 白名单判定要在这条**真连接**上干跑：`WITH … DELETE` 这类
                # "语句头非写、最外层动作是写"的形态，只有带 schema 的连接
                # 才分得出来（内存探针实测漏放）。
                assertReadOnlySql(str(sql), conn)
                query_result = runReadOnlyQuery(conn, str(sql), row_limit)
                # 表名审计读数：这次查询动了哪些表，有账可查（sqlglot 提取）
                tables_accessed = extractSqlTables(str(sql))
                if tables_accessed:
                    query_result = dict(query_result)
                    query_result["tables_accessed"] = tables_accessed
                return query_result
            finally:
                conn.close()

        try:
            return await asyncio.to_thread(_run)
        except ValueError as e:
            return {"error": f"SQL 被只读白名单拒绝: {e}"}
        except sqlite3.Error as e:
            return {"error": f"数据集读取失败: {type(e).__name__}: {e}"}
        except Exception as e:  # noqa: BLE001 - 失败以诚实体暴露，不吞
            return {"error": f"数据集读取失败: {type(e).__name__}: {e}"}

    async def _execute_attachment_read(self, params: Dict) -> Dict:
        """按附件句柄 file_id 取回用户上传的附件（跨轮找回上一轮附件用）。

        安全边界（与 query_database 同源）：只认 file_id（形参里没有 file_path），
        属主校验走 `files_api.get_attachment_info(file_id, 调用者)`，取字节走
        `files_api.get_attachment_bytes(file_id)` 同一条咽喉；返回体不含服务端路径。
        正文抽取复用 `attachment_parser.extract_attachment_text` 单源；图片/音视频
        没有可抽取文本，如实返回元数据与原因，不伪造正文。
        """
        from neurova.api.endpoints import files_api
        from neurova.attachment_parser import (
            extract_attachment_text,
            suggestExtractionPrimitive,
        )

        file_id = str(params.get("file_id") or "").strip()
        if not file_id:
            return {"error": "缺少 file_id 参数（附件取用凭证，见历史消息里的附件句柄）"}
        try:
            max_chars = int(params.get("max_chars") or 20000)
        except (TypeError, ValueError):
            max_chars = 20000
        max_chars = max(1, min(max_chars, 200000))

        caller_user_id, _agent_id = self._agent_identity()
        info = files_api.get_attachment_info(file_id, caller_user_id)
        if not info:
            return {"error": f"附件不存在或不属于当前用户: {file_id}（跨用户句柄一律拒绝）"}

        data = await asyncio.to_thread(files_api.get_attachment_bytes, file_id)
        if not data:
            return {"error": f"附件字节不可读: {file_id}"}

        filename = str(info.get("filename") or "")
        file_type = str(info.get("file_type") or "file")
        result: Dict = {
            "success": True,
            "file_id": file_id,
            "filename": filename,
            "file_type": file_type,
            "mime_type": str(info.get("mime_type") or ""),
            "size": int(info.get("size") or len(data)),
        }
        text, status = await asyncio.to_thread(
            extract_attachment_text, data, filename, file_type
        )
        if text:
            result["text"] = text[:max_chars]
            result["truncated"] = len(text) > max_chars
            result["extraction_status"] = status
            return result
        result["extraction_status"] = status
        if file_type in ("image", "audio", "video"):
            result["note"] = (
                "该类型无文本可抽取，仅返回附件元数据；"
                "如需画面/语音内容，请由当轮附件通道处理或让用户重新附加。"
            )
        else:
            primitive = suggestExtractionPrimitive(filename, file_type)
            if primitive and primitive != "attachment_read":
                result["note"] = (
                    f"该附件无文本可抽取，仅返回元数据；可按专用原语 `{primitive}` 处理。"
                )
            else:
                result["note"] = "该附件无文本可抽取，仅返回附件元数据。"
        return result

    async def _execute_file_parse(self, params: Dict) -> Dict:
        """执行文档解析（P0-1：PDF/Office 二进制 → 文本，复用 attachment_parser）"""
        max_chars = int(params.get("max_chars") or 50000)

        file_path, err = self._resolve_agent_path(params.get("file_path", ""))
        if err:
            return {"error": err}

        try:

            if not os.path.isfile(file_path):
                return {"error": f"文件不存在: {file_path}"}
            size = os.path.getsize(file_path)
            if size > self._PARSE_MAX_BYTES:
                return {"error": f"文件过大（{size} 字节 > {self._PARSE_MAX_BYTES} 上限），无法解析"}

            from neurova.attachment_parser import extract_attachment_text

            def _parse() -> Dict:
                with open(file_path, "rb") as f:
                    data = f.read()
                filename = os.path.basename(file_path)
                ext = os.path.splitext(filename)[1].lower()
                file_type = "text" if ext in self._PARSE_TEXT_EXTS else "document"
                text, status = extract_attachment_text(data, filename, file_type)
                if text is None:
                    return {"error": f"无法解析文档 {filename}: {status}"}
                total = len(text)
                return {
                    "content": text[:max_chars],
                    "format": status,
                    "total_chars": total,
                    "truncated": total > max_chars,
                }

            return await asyncio.to_thread(_parse)
        except Exception as e:
            return {"error": str(e)}

    async def _execute_file_write(self, params: Dict) -> Dict:
        """执行文件写入"""
        content = params.get("content", "")
        encoding = params.get("encoding", "utf-8")

        file_path, err = self._resolve_agent_path(params.get("file_path", ""))
        if err:
            return {"error": err}
        from neurova.security.protected_paths import isHooksConfigPath

        if isHooksConfigPath(file_path):
            return {"error": "hooks.json 是 hooks 执行配置，禁止通过文件工具写入"}

        try:
            from pathlib import Path

            def _write() -> Dict:
                Path(file_path).parent.mkdir(parents=True, exist_ok=True)
                with open(file_path, "w", encoding=encoding) as f:
                    f.write(content)
                return {"success": True, "file_path": file_path}

            return await asyncio.to_thread(_write)
        except Exception as e:
            return {"error": str(e)}

    async def _execute_file_create(self, params: Dict) -> Dict:
        """执行文件创建"""
        content = params.get("content", "")

        file_path, err = self._resolve_agent_path(params.get("file_path", ""))
        if err:
            return {"error": err}
        from neurova.security.protected_paths import isHooksConfigPath

        if isHooksConfigPath(file_path):
            return {"error": "hooks.json 是 hooks 执行配置，禁止通过文件工具创建"}

        try:
            from pathlib import Path

            def _create() -> Dict:
                Path(file_path).parent.mkdir(parents=True, exist_ok=True)
                with open(file_path, "w", encoding="utf-8") as f:
                    f.write(content)
                return {"success": True, "file_path": file_path}

            return await asyncio.to_thread(_create)
        except Exception as e:
            return {"error": str(e)}

    async def _execute_file_delete(self, params: Dict) -> Dict:
        """执行文件删除"""

        file_path, err = self._resolve_agent_path(params.get("file_path", ""))
        if err:
            return {"error": err}
        from neurova.security.protected_paths import isHooksConfigPath

        if isHooksConfigPath(file_path):
            return {"error": "hooks.json 是 hooks 执行配置，禁止通过文件工具删除"}

        try:
            def _delete() -> Dict:
                if os.path.exists(file_path):
                    os.remove(file_path)
                    return {"success": True, "file_path": file_path}
                else:
                    return {"error": f"文件不存在: {file_path}"}

            return await asyncio.to_thread(_delete)
        except Exception as e:
            return {"error": str(e)}

    async def _execute_file_edit(self, params: Dict) -> Dict:
        """执行文件编辑"""
        old_str = params.get("old_str", "")
        new_str = params.get("new_str", "")

        file_path, err = self._resolve_agent_path(params.get("file_path", ""))
        if err:
            return {"error": err}
        from neurova.security.protected_paths import isHooksConfigPath

        if isHooksConfigPath(file_path):
            return {"error": "hooks.json 是 hooks 执行配置，禁止通过文件工具编辑"}

        try:
            def _edit() -> Dict:
                with open(file_path, "r", encoding="utf-8") as f:
                    content = f.read()

                if old_str in content:
                    new_content = content.replace(old_str, new_str, 1)
                    with open(file_path, "w", encoding="utf-8") as f:
                        f.write(new_content)
                    return {"success": True, "file_path": file_path}
                else:
                    return {"error": "未找到目标文本"}

            return await asyncio.to_thread(_edit)
        except Exception as e:
            return {"error": str(e)}

    async def _execute_git(self, params: Dict) -> Dict:
        """执行 git 命令（P0-3）：shlex 拆分 + 列表式 subprocess，零 shell 注入面。

        裁决链：command 参数经 _governance_precheck → tool_guard 规则
        （写动词 HIGH→ASK / RCE 形态 CRITICAL→DENY / 读动词放行）。
        本方法只守工具输入域契约（git 前缀/子命令白名单/仓库锚点唯一入口），
        策略裁决一律在治理层，执行体内不放策略守卫。
        """
        import shlex
        import subprocess

        command = (params.get("command") or "").strip()
        if not command:
            return {"error": "缺少 command 参数"}

        # 工具输入域契约：必须是 git 命令行（不是通用 shell——那是 run_code）
        try:
            argv = shlex.split(command, posix=True)
        except ValueError as e:
            return {"error": f"命令引号不配对，无法解析: {e}"}
        if not argv or argv[0] != "git":
            return {"error": "command 必须以 git 开头（通用命令请用 run_code/computer_shell）"}
        if len(argv) < 2:
            return {"error": "缺少 git 子命令"}

        # 全局选项扫描（git <全局选项> <子命令> ...）：锚点/执行路径选项拒绝；
        # -c/--config-env 危险键拒绝，常规身份键（user.email 等）放行——
        # 治理层 git_rce_vectors 规则同特征双保险。
        i = 1
        while i < len(argv) and argv[i].startswith("-"):
            tok = argv[i]
            base = tok.split("=", 1)[0]
            if base in self._GIT_REPO_ANCHOR_OPTIONS:
                return {"error": f"禁止用 {base} 改变仓库锚点/执行路径，仓库目录请用 path 参数"}
            if base in ("-c", "--config-env"):
                kv = tok.split("=", 1)[1] if "=" in tok else (argv[i + 1] if i + 1 < len(argv) else "")
                if self._is_git_rce_config_key(kv):
                    return {"error": f"禁止的 git 配置键: {kv}"}
                i += 1 if "=" in tok else 2
                continue
            i += 1
        if i >= len(argv):
            return {"error": "缺少 git 子命令"}
        subcommand = argv[i]
        if subcommand not in self._GIT_ALLOWED_SUBCOMMANDS:
            # U12：端不支持该子命令 → 结构化拒绝（supported=子命令白名单）
            return toolUnsupportedResult(
                f"不支持的 git 子命令: {subcommand}",
                supported=sorted(self._GIT_ALLOWED_SUBCOMMANDS),
            )

        path, err = self._resolve_agent_path(params.get("path") or ".")
        if err:
            return {"error": err}
        timeout = max(1, min(int(params.get("timeout") or 60), 600))

        try:
            import shutil

            from neurova.core.cancel_token import registerKillAction
            from neurova.sandbox.exec_sandbox import (
                KILL_GRACE_S,
                spawnKwargsForKill,
            )

            git_bin = shutil.which("git")
            if not git_bin:
                return {"error": "系统未安装 git（PATH 中找不到 git）"}

            def _run() -> Dict:
                env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat", "GIT_EDITOR": "true"}
                # 超时/取消时须能杀掉整棵进程树，故用 Popen 而非 subprocess.run：
                # `run` 的 timeout 只杀直接子进程，且它把 proc 关在内部，外部
                # 取消时拿不到句柄。`start_new_session` 让 git 自成一团——
                # 这也是杀灭安全的前提（未成团的进程 `getpgid` 返回宿主进程组）。
                proc = subprocess.Popen(
                    [git_bin, *argv[1:]],
                    cwd=path, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace",
                    env=env, shell=False,
                    **spawnKwargsForKill(),
                )
                # 句柄在进程刚起来时就交给取消令牌：置位可能发生在注册之**前**
                # （上层已超时），而 `onCancel` 对迟到回调立即兑现，故两种次序都安全。
                # U10：清算走 kill_tree 单源（含孙进程），失败降级逐 pid。
                registerKillAction(lambda: reapToolProcessTree(proc.pid))
                try:
                    stdout, stderr = proc.communicate(timeout=timeout)
                except subprocess.TimeoutExpired:
                    reapToolProcessTree(proc.pid)
                    try:
                        stdout, stderr = proc.communicate(timeout=KILL_GRACE_S)
                    except Exception:  # noqa: BLE001 - 收尸失败不改变超时契约
                        stdout, stderr = "", ""
                    return {
                        "success": False,
                        "returncode": -1,
                        "stdout": stdout or "",
                        "stderr": stderr or "",
                        "command": command,
                        "path": path,
                        "error": f"git 命令超时（{timeout}s）: {command}",
                    }
                return {
                    "success": proc.returncode == 0,
                    "returncode": proc.returncode,
                    "stdout": stdout or "",
                    "stderr": stderr or "",
                    "command": command,
                    "path": path,
                }

            return await asyncio.to_thread(_run)
        except asyncio.CancelledError:
            # 取消原样上抛（本层不吞）：进程的收尸由注册的杀灭回调负责（见 `_run`）。
            raise
        except FileNotFoundError:
            return {"error": "系统未安装 git"}
        except Exception as e:
            return {"error": f"git 执行失败: {e}"}

    async def _execute_file_list(self, params: Dict) -> Dict:
        """文件枚举（glob 模式，默认递归子目录）。

        目录遍历与 glob 都是同步阻塞 I/O：本工具已声明可并行，执行体若留在
        事件循环里，成组批中会把同批**全部**兄弟一起卡住（比串行更差）。
        故整段求值下沉线程池，与 file_read / file_parse 的既证处置同口径。
        """
        return await asyncio.to_thread(self._list_files_sync, params)

    async def _execute_file_search(self, params: Dict) -> Dict:
        """文件内容搜索（grep：返回 文件/行号/行内容）。

        遍历范围被 `_safe_search_base` 规范化并禁止 ..，打开的文件全部来自
        校验后基准目录内的 `os.walk` 结果。

        与 file_list 同因：整段是同步目录遍历 + 逐文件读取，又已声明可并行，
        留在事件循环里会在成组批中连累同批全部兄弟。下沉线程池。
        """
        return await asyncio.to_thread(self._search_files_sync, params)

    async def _execute_write_pdf(self, params: Dict) -> Dict:
        """Markdown → PDF 出件，落产物目录并回鉴权下载口（工单 001）。

        产物命名复用 persist_bytes：与图片/音频产物同一套白名单与属主口径，
        所以中文标题只能进 PDF 元数据，不进文件名。`content`（Markdown）与
        `content_html`（HTML 子集）二选一，两条入口归一到同一棵中间树；
        模板与 path 分支分别属工单 005/006。
        """
        content, content_html = params.get("content"), params.get("content_html")
        if bool(content) == bool(content_html):
            return {"error": "content 与 content_html 只能二选一，且其一必填"}
        if content_html:
            parsed = parse_html(str(content_html))
        else:
            parsed = parse_markdown(str(content))
        if not str(content or content_html or "").strip():
            return {"error": "content 为空，未出件"}
        if not parsed.blocks:
            return {"error": "content 未解析出任何可渲染内容，未出件"}

        title = str(params.get("title") or "")
        try:
            margin = float(params.get("margin_mm") or 18.0)
        except (TypeError, ValueError):
            return {"error": "margin_mm 必须是数字（毫米）"}
        settings = DocSettings(
            template=str(params.get("template") or "report"),
            title=title,
            header_text=params.get("header_text"),
            footer_text=params.get("footer_text"),
            page_number=params.get("page_number"),
            margin_mm=margin,
        )
        slug = _ascii_slug(title or "document")
        blocks, image_warnings = await self._resolve_pdf_images(parsed.blocks, slug)
        try:
            rendered = render_document(blocks, settings)
        except RenderUnavailable as e:
            return {"error": str(e)}
        except (ValueError, FileNotFoundError) as e:
            return {"error": f"未出件：{e}"}

        pdf = rendered["pdf"]
        warnings = list(parsed.warnings) + image_warnings + list(rendered["warnings"])
        base = {
            "bytes": len(pdf),
            "pages": rendered["pages"],
            "font": rendered["font"],
            "decor": rendered["decor"],
            "warnings": warnings,
        }

        target = str(params.get("path") or "").strip()
        if target:
            resolved, err = self._resolve_pdf_target_path(target)
            if err:
                return {"error": err}
            try:
                resolved.parent.mkdir(parents=True, exist_ok=True)
                resolved.write_bytes(pdf)
            except OSError as e:
                return {"error": f"出件已渲染但写入失败：{e}"}
            return {**base, "file_path": str(resolved), "file_name": resolved.name}

        import hashlib

        from pathlib import Path

        from neurova.core.turn_context import get_turn_session_id
        from neurova.llm.generators.runtime import persist_bytes

        stem = f"{slug}-{hashlib.sha256(pdf).hexdigest()[:8]}"
        # U20 配套：产物属主登记（与 browser_pdf/browser_download 同批口径）。
        # 登记用**原始 uid**（非 resolveBrowserOwnerKey 的 "user:<uid>" 池化键）——
        # 账本属主与 serve 端 current_user["user_id"] 同命名空间，登记池化键
        # 会导致属主本人 403（U20 实测的命名空间错位）。无用户上下文（agent
        # 自主任务）保持既有不登记行为（登录即可读，向后兼容）。
        path = await persist_bytes(
            pdf, "pdf", stem,
            owner_user_id=self._artifactOwnerUserId(),
            session_id=get_turn_session_id(),
            kind="write_pdf",
        )
        name = Path(path).name
        return {**base, "file_name": name, "file_path": path, "download_url": f"/api/v1/generation/files/{name}"}

    @staticmethod
    def _is_git_rce_config_key(key_val: str) -> bool:
        """key=value 形态的配置项是否为可执行代码注入的危险键（core.pager 等）。"""
        if not key_val or "=" not in key_val:
            return False
        key = key_val.split("=", 1)[0].lower()
        if key in {
            "core.pager", "core.editor", "core.fsmonitor", "core.sshcommand",
            "core.ssh_command", "core.attributefile", "core.hookspath",
            "sequence.editor",
        }:
            return True
        return key.endswith((".cmd", ".command", ".hookspath", ".fsmonitor", ".pager", ".editor"))

    def _workspace_base(self) -> str:
        """agent 工作区根（内置文件工具的锚定基准）。

        根因修复（2026-09-08 事故）：内置文件工具与 file_operation 技能的
        相对路径解析各随其便（进程 CWD），写盘散落项目根且与 SSE artifact
        注册不一致。统一锚定 agent.workspace_path；拿不到有效工作区时
        回退 "."（保持无 agent 上下文构造的旧语义）。

        **解析委托单源**：口径（缺失/非真实目录/异常 → `.`）由
        `skills/sandbox_root.resolveWorkspaceRoot` 唯一回答。本方法此前自带
        一份同形实现，与 helper 已经分叉（helper 不校验 `is_dir()`）——同一条
        事实两个答案，而 `_base_dir` 是覆盖 LLM 伪造参数的服务端赋值。
        保留本方法是因为内置文件工具有 5 处消费点（`_resolve_agent_path` /
        `file_list` / `file_search` / `write_pdf` 源解析），它们锚定的正是同一个
        工作区，不该各持一份口径。
        """
        from neurova.skills.sandbox_root import resolveWorkspaceRoot

        return resolveWorkspaceRoot(self._agent)

    def _resolve_agent_path(self, file_path: str) -> tuple:
        """内置文件读写类工具的路径解析咽喉。

        - 相对路径：锚定 agent 工作区（_workspace_base），并拒绝 .. 逃逸
          （与 file_operation 技能面 _resolve 同语义）；
        - 绝对路径：保持原显式语义（现有调用方契约）。

        Returns:
            (路径字符串, None) 或 ("", 错误信息)
        """
        from pathlib import Path

        if not file_path:
            return "", "缺少 file_path 参数"
        from neurova.security.protected_paths import protectedDataPathReason

        p = Path(file_path)
        if p.is_absolute():
            reason = protectedDataPathReason(
                str(p), workspace_root=self._workspace_base()
            )
            if reason:
                return "", (
                    f"访问受保护路径被拒绝（数据根/凭据/执行配置边界）: {reason}"
                )
            return str(p), None
        base = Path(self._workspace_base()).resolve()
        resolved = (base / p).resolve()
        if resolved != base and base not in resolved.parents:
            return "", (
                f"路径越界: '{file_path}' 不在 agent 工作区 {base} 内"
                "（相对路径锚定 agent 工作区，禁止 .. 逃逸）"
            )
        return str(resolved), None

    @staticmethod
    def _safe_search_base(path: str) -> tuple:
        """规范化搜索根目录并防路径穿越。

        Returns:
            (绝对路径, None) 或 ("", 错误信息)
        """

        raw = (path or "").strip() or "."
        normalized = os.path.normpath(raw)
        segments = [s for s in normalized.replace("\\", "/").split("/") if s not in ("", ".")]
        if ".." in segments:
            return "", "路径包含 ..，已禁止（防路径穿越）"
        return os.path.abspath(normalized), None

    @staticmethod
    def _path_within(child: str, base: str) -> bool:
        """child 是否位于 base 目录内（均为绝对路径）"""

        return child == base or child.startswith(base + os.sep)

    def _list_files_sync(self, params: Dict) -> Dict:
        """`_execute_file_list` 的同步执行体（线程池内调用）。"""
        import glob

        pattern = params.get("pattern", "")
        if not pattern:
            return {"error": "缺少 pattern 参数"}
        if ".." in pattern.replace("\\", "/").split("/"):
            return {"error": "pattern 包含 ..，已禁止（防路径穿越）"}
        # 基准目录缺省锚定 agent 工作区（原 "." 按进程 CWD 解析，同事故面）
        workspace_root = self._workspace_base()
        base = params.get("path") or workspace_root
        recursive = bool(params.get("recursive", True))

        try:
            from neurova.security.protected_paths import protectedDataPathReason

            if os.path.isabs(pattern):
                reason = protectedDataPathReason(pattern, workspace_root=workspace_root)
                if reason:
                    return {"error": f"访问受保护路径被拒绝（数据根/凭据/执行配置边界）: {reason}"}
                # 绝对模式：已单独拒绝 ..，不做基目录约束
                full_pattern = pattern
                base_abs = None
            else:
                if os.path.isabs(str(base)):
                    reason = protectedDataPathReason(
                        str(base), workspace_root=workspace_root
                    )
                    if reason:
                        return {"error": f"访问受保护路径被拒绝（数据根/凭据/执行配置边界）: {reason}"}
                base_abs, err = self._safe_search_base(base)
                if err:
                    return {"error": err}
                if recursive:
                    # recursive 下 ** 匹配零或多层目录，根目录下的文件也能命中
                    full_pattern = os.path.join(base_abs, "**", pattern)
                else:
                    full_pattern = os.path.join(base_abs, pattern)

            matches = sorted(glob.glob(full_pattern, recursive=recursive))
            if base_abs is not None:
                # 纵深防御：结果必须全部落在基准目录内（防符号链接逃逸）
                matches = [
                    m for m in matches
                    if self._path_within(os.path.abspath(m), base_abs)
                ]
            # 上限 2000：响应体积仍需有界（glob 结果本就全量物化在内存里）
            try:
                max_results = max(1, min(2000, int(params.get("max_results", 500))))
            except (TypeError, ValueError):
                max_results = 500
            try:
                offset = max(0, int(params.get("offset", 0)))
            except (TypeError, ValueError):
                offset = 0
            page = matches[offset : offset + max_results]
            payload = {
                "files": page,
                "count": len(page),
                "truncated": len(matches) > offset + len(page),
                "pattern": pattern,
            }
            if payload["truncated"]:
                payload["next_offset"] = offset + len(page)
            return payload
        except Exception as e:
            return {"error": f"文件枚举失败: {e}"}

    def _search_files_sync(self, params: Dict) -> Dict:
        """`_execute_file_search` 的同步执行体（线程池内调用）。"""
        import fnmatch

        pattern = params.get("pattern", "")
        if not pattern:
            return {"error": "缺少 pattern 参数"}
        path = params.get("path", "")
        if not path:
            return {"error": "缺少 path 参数"}
        include = params.get("include") or None
        try:
            # 下限 1：max_results=0 会让 next_offset 恒等于 offset，调用方翻页死循环
            max_results = max(1, int(params.get("max_results", 50)))
        except (TypeError, ValueError):
            max_results = 50
        try:
            offset = max(0, int(params.get("offset", 0)))
        except (TypeError, ValueError):
            offset = 0

        # 相对基准目录同样锚定 agent 工作区（与文件读写同一解析口径）
        workspace_root = self._workspace_base()
        if os.path.isabs(path):
            from neurova.security.protected_paths import protectedDataPathReason

            reason = protectedDataPathReason(path, workspace_root=workspace_root)
            if reason:
                return {"error": f"访问受保护路径被拒绝（数据根/凭据/执行配置边界）: {reason}"}
        else:
            path = os.path.join(workspace_root, path)

        target, err = self._safe_search_base(path)
        if err:
            return {"error": err}
        if not os.path.exists(target):
            return {"error": f"路径不存在: {path}"}

        try:
            regex = re.compile(pattern)
        except re.error:
            # 非法正则降级为字面量匹配，而不是报错
            regex = re.compile(re.escape(pattern))

        if os.path.isfile(target):
            candidates = [target]
        else:
            candidates = []
            file_cap = 2000  # 防止超大目录拖垮搜索
            for root, dirs, names in os.walk(target):
                dirs[:] = [d for d in dirs if d not in self._SEARCH_SKIP_DIRS]
                for name in names:
                    if include and not fnmatch.fnmatch(name, include):
                        continue
                    candidates.append(os.path.join(root, name))
                    if len(candidates) >= file_cap:
                        break
                if len(candidates) >= file_cap:
                    break

        matches = []
        skipped = 0
        probe_limit = max_results + 1  # 多取一条探测"还有下一页"，避免为计数重扫整棵树
        for candidate in candidates:
            try:
                with open(candidate, "r", encoding="utf-8", errors="replace") as f:
                    if "\x00" in f.read(4096):
                        continue  # 跳过二进制文件
                    f.seek(0)
                    for lineno, line in enumerate(f, 1):
                        if not regex.search(line):
                            continue
                        if skipped < offset:
                            skipped += 1
                            continue
                        matches.append(
                            {
                                "file": candidate,
                                "line": lineno,
                                "text": line.strip()[:200],
                            }
                        )
                        if len(matches) >= probe_limit:
                            break
            except (OSError, UnicodeDecodeError):
                continue
            if len(matches) >= probe_limit:
                break

        has_more = len(matches) >= probe_limit
        matches = matches[:max_results]
        payload = {
            "matches": matches,
            "count": len(matches),
            "truncated": has_more,
            "pattern": pattern,
        }
        if has_more:
            payload["next_offset"] = offset + len(matches)
        return payload

    async def _resolve_pdf_images(self, blocks: List, slug: str) -> tuple:
        """图片引用 → 本地可读路径（工单 003）。

        三路来源：工作区内路径、产物目录内文件名、http(s)。远程一律经 persist_media，
        它带全局出网 SSRF 校验——不在别处再开第二条下载路（两条路的校验强度会漂移）。
        解析不到的图降级成一行文字并报告：少一张图的报告仍然有用，但要说清少了。
        """
        import os as _os
        from pathlib import Path

        from neurova.document_model import Block, InlineRun, NodeKind
        from neurova.llm.generators.runtime import GENERATION_OUTPUT_DIR, persist_media

        kept: List = []
        warnings: List[str] = []
        seen = 0
        for block in blocks:
            if block.kind != NodeKind.IMAGE:
                kept.append(block)
                continue
            if seen >= self._PDF_MAX_IMAGES:
                seen += 1
                warnings.append(
                    f"图片数量上限 {self._PDF_MAX_IMAGES} 张，第 {seen} 张起已跳过（含：{block.alt or block.src}）"
                )
                continue
            seen += 1
            src = (block.src or "").strip()
            label = block.alt or src

            if src.startswith(("http://", "https://")):
                try:
                    block.src = await persist_media(src, "image", slug, seen)
                    kept.append(block)
                except Exception as e:  # noqa: BLE001 - 远程图失败不该带走整份文档
                    warnings.append(f"图片已跳过（远程取回失败：{type(e).__name__}）：{label}")
                    if block.alt:
                        kept.append(Block(NodeKind.PARAGRAPH, runs=[InlineRun(f"[图：{block.alt}]")]))
                continue

            candidates = (
                [Path(src)]
                if _os.path.isabs(src)
                else [Path(self._workspace_base()) / src, GENERATION_OUTPUT_DIR / src]
            )
            hit = next((c for c in candidates if c.is_file()), None)
            if hit is None:
                warnings.append(f"图片已跳过（解析不到本地文件）：{label}")
                if block.alt:
                    kept.append(Block(NodeKind.PARAGRAPH, runs=[InlineRun(f"[图：{block.alt}]")]))
                continue
            if hit.stat().st_size > self._PDF_MAX_IMAGE_BYTES:
                warnings.append(f"图片已跳过（超过 {self._PDF_MAX_IMAGE_BYTES // (1024 * 1024)}MB）：{label}")
                continue

            block.src = str(hit)
            kept.append(block)
        return kept, warnings

    @staticmethod
    def _artifactOwnerUserId() -> Optional[str]:
        """U20 配套：产物属主登记用的**原始 uid**（write_pdf 链）。

        取数口径与 ``browser_manager.resolveBrowserOwnerKey`` 同源（请求级
        身份单通道 neurova_request_user_id），但登记用原始 uid 而非
        "user:<uid>" 池化键——账本属主与 serve 端 ``current_user["user_id"]``
        是同一命名空间，登记池化键会导致属主本人 403（U20 实测的错位）。
        无用户上下文（agent 自主任务）返回 None → persist_bytes 保持既有
        不登记行为（登录即可读，向后兼容）。
        """
        from neurova.computer_use.browser_manager import resolveBrowserOwnerKey

        ownerKey = resolveBrowserOwnerKey()
        if ownerKey.startswith("user:"):
            return ownerKey[len("user:"):] or None
        return None

    def _resolve_pdf_target_path(self, target: str):
        """`path` 落在工作区内（与 file_write 同锚定口径），越界一律拒。"""
        import os as _os
        from pathlib import Path

        base = Path(self._workspace_base()).resolve()
        candidate = Path(target)
        if not candidate.is_absolute():
            candidate = base / candidate
        candidate = candidate.resolve()
        if candidate != base and not str(candidate).startswith(str(base) + _os.sep):
            return None, f"path 越出工作区（{base}），已拒绝：{target}"
        if candidate.suffix.lower() != ".pdf":
            return None, "path 必须以 .pdf 结尾"
        return candidate, None
