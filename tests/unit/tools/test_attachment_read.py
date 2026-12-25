# -*- coding: utf-8 -*-
"""上一轮附件跨轮可取用：历史句柄可见 + `attachment_read` 按 file_id 取回。

根因（本次修复）：
- 图片/音视频等附件当轮走 vision/ASR/占位通道，持久化的 user 文本只剩
  `[用户上传了图片: name（图片已随本轮请求附上）]`——没有 file_id；
- 附件落在 `data/storage/users/**`，`file_read`/`file_list`/`file_search`
  锚定 agent 工作区结构上够不到；
- 工具面除 SQLite 的 `query_database` 外没有任何“按 file_id 读附件”的原语。
  于是下一轮 agent 知道“上一轮有附件”，但既拿不到句柄也没有取用通道。

本文件钉四件事：
1. 附件注入的持久化文本携带 file_id（图片/视频/音频/文档都带）；
2. 历史恢复时对旧消息从 `metadata.attachments` 补齐句柄（已有则不重复）；
3. `attachment_read` 注册与分派同批存在，按 file_id 读文本/文档并返回元数据；
4. 安全与有界：跨用户句柄拒、无服务端路径泄漏、文本截断显式标 `truncated`。
"""

from __future__ import annotations

import asyncio
import base64
from unittest.mock import Mock

import pytest

_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture
def filesStoreGuard():
    from neurova.api.endpoints import files_api

    registered = []

    def register(tmp_path, data, filename="note.txt", file_type="text",
                 mime_type="text/plain", user_id="u1", file_id="file_read_1"):
        blob = tmp_path / f"{file_id}_{filename}"
        blob.write_bytes(data)
        files_api._files_store[file_id] = {
            "file_id": file_id,
            "filename": filename,
            "file_type": file_type,
            "mime_type": mime_type,
            "size": len(data),
            "version": "1.0.0",
            "status": "active",
            "user_id": user_id,
            "agent_id": "kai",
            "path": str(blob),
            "created_at": 0,
            "updated_at": 0,
        }
        registered.append(file_id)
        return file_id

    yield register
    for file_id in registered:
        files_api._files_store.pop(file_id, None)


def _makeExecutor(user_id="u1"):
    from neurova.tool_executor import ToolExecutor

    agent = Mock()
    agent._skill_registry = Mock()
    agent.tool_router = Mock()
    agent.tool_memory = Mock()
    agent.tool_lifecycle = Mock()
    agent.skill_packer = Mock()
    agent.config = Mock()
    agent.memory_manager = Mock()
    agent.asr_manager = None
    agent.tts_manager = None
    agent._current_user_id = user_id
    agent.agent_id = "kai"
    agent.workspace_path = "/tmp/agent-workspace"
    return ToolExecutor(agent)


class TestAttachmentReadRegistration:
    def test_schemaRegisteredWithFileIdOnly(self):
        from neurova.builtin_tools import _BUILTIN_SCHEMAS

        assert "attachment_read" in _BUILTIN_SCHEMAS
        schema = _BUILTIN_SCHEMAS["attachment_read"]
        props = schema["parameters"]["properties"]
        assert "file_id" in props, "附件取用凭证只有 file_id（D1）"
        assert "file_path" not in props, "不得给模型一条按路径读附件的口子（D1）"
        assert schema["parameters"]["required"] == ["file_id"]
        assert "【何时不用】" in schema["description"]

    def test_dispatchHasExecutable(self):
        from neurova.tool_executor import ToolExecutor

        assert "attachment_read" in ToolExecutor._builtin_dispatch
        method = getattr(ToolExecutor, ToolExecutor._builtin_dispatch["attachment_read"], None)
        assert callable(method)

    def test_permissionCategorizedAsReadonlyFileTool(self):
        from neurova.skills.permissions import (
            _FILE_READ_TOOLS,
            SkillPermissions,
            tool_categories,
        )

        assert "file" in tool_categories("attachment_read")
        assert "attachment_read" in _FILE_READ_TOOLS
        assert SkillPermissions(file=True).allows_tool("attachment_read") is True


class TestAttachmentReadBehavior:
    def test_readsTextAttachmentByFileId(self, tmp_path, filesStoreGuard):
        file_id = filesStoreGuard(
            tmp_path, "报告正文 content".encode("utf-8"), "报告.txt", "text", "text/plain"
        )
        result = asyncio.run(
            _makeExecutor()._execute_builtin_tool("attachment_read", {"file_id": file_id})
        )

        assert result.get("success") is True, result
        assert result.get("filename") == "报告.txt"
        assert "报告正文 content" in str(result.get("text"))
        assert "path" not in result, "返回体不得泄露服务端路径（D1）"
        assert str(tmp_path) not in str(result), "返回体不得出现绝对路径"

    def test_crossUserHandleRejected(self, tmp_path, filesStoreGuard):
        file_id = filesStoreGuard(
            tmp_path, b"secret", "secret.txt", "text", "text/plain", user_id="u1"
        )
        result = asyncio.run(
            _makeExecutor(user_id="u2")._execute_builtin_tool(
                "attachment_read", {"file_id": file_id}
            )
        )

        assert "error" in result, result
        assert "不存在或不属于当前用户" in result["error"]
        assert "secret" not in str(result)

    def test_imageReturnsMetadataWithoutClaimingText(self, tmp_path, filesStoreGuard):
        png = base64.b64decode(_PNG_B64)
        file_id = filesStoreGuard(
            tmp_path, png, "shot.png", "image", "image/png", file_id="file_img_1"
        )
        result = asyncio.run(
            _makeExecutor()._execute_builtin_tool("attachment_read", {"file_id": file_id})
        )

        assert result.get("success") is True, result
        assert result.get("file_type") == "image"
        assert result.get("filename") == "shot.png"
        assert not result.get("text"), "图片没有可抽取文本，不得伪造正文"
        assert result.get("note"), "无正文时要如实说明可取到什么"
        assert "path" not in result
        assert str(tmp_path) not in str(result)

    def test_maxCharsTruncatesAndMarksTruncated(self, tmp_path, filesStoreGuard):
        file_id = filesStoreGuard(
            tmp_path, "abcdefghij".encode("utf-8"), "big.txt", "text", "text/plain"
        )
        result = asyncio.run(
            _makeExecutor()._execute_builtin_tool(
                "attachment_read", {"file_id": file_id, "max_chars": 4}
            )
        )

        assert result.get("text") == "abcd"
        assert result.get("truncated") is True

    def test_missingFileBytesIsHonestError(self, tmp_path, filesStoreGuard):
        file_id = filesStoreGuard(tmp_path, b"gone", "gone.txt", "text", "text/plain")
        (tmp_path / f"{file_id}_gone.txt").unlink()

        result = asyncio.run(
            _makeExecutor()._execute_builtin_tool("attachment_read", {"file_id": file_id})
        )

        assert "error" in result and "字节不可读" in result["error"]


class TestAttachmentHandleVisibleAcrossTurns:
    def test_imageMarkerCarriesFileId(self, monkeypatch):
        from neurova.agent.chat_pipeline import ChatPipeline

        pipeline = object.__new__(ChatPipeline)
        png = base64.b64decode(_PNG_B64)
        monkeypatch.setattr(pipeline, "_read_attachment_bytes", lambda file_id: png)

        text, vision_parts = pipeline._inject_attachments_into_input(
            "这是什么",
            [{
                "file_id": "f_img_1",
                "filename": "pic.png",
                "file_type": "image",
                "mime_type": "image/png",
                "size": len(png),
            }],
        )

        assert len(vision_parts) == 1
        assert "f_img_1" in text, f"持久化标记缺 file_id，跨轮拿不到句柄：{text}"

    def test_textAttachmentHeaderCarriesFileId(self, monkeypatch):
        from neurova.agent.chat_pipeline import ChatPipeline

        pipeline = object.__new__(ChatPipeline)
        monkeypatch.setattr(pipeline, "_read_attachment_bytes", lambda file_id: b"hello")

        text, _ = pipeline._inject_attachments_into_input(
            "读一下",
            [{
                "file_id": "f_txt_1",
                "filename": "a.txt",
                "file_type": "text",
                "mime_type": "text/plain",
                "size": 5,
            }],
        )

        assert "hello" in text
        assert "f_txt_1" in text, f"文本附件头缺 file_id，跨轮无法按句柄取用：{text}"

    def test_restoredHistoryBackfillsHandleFromMetadata(self, tmp_path):
        from neurova.session_manager import SessionManager

        manager = SessionManager()
        manager._sessions_dir = tmp_path / "sessions"
        manager._sessions_dir.mkdir(parents=True, exist_ok=True)
        metadata = {
            "attachments": [{
                "file_id": "file_old_9",
                "filename": "old.png",
                "file_type": "image",
                "mime_type": "image/png",
            }]
        }
        manager.save_message(
            "a", "sess-img", "user",
            "看看这个\n\n[用户上传了图片: old.png（图片已随本轮请求附上）]",
            metadata=metadata,
            user_id="u-1",
        )
        manager.save_message("a", "sess-img", "assistant", "好的", user_id="u-1")

        messages = manager.get_recent_model_context("a", "sess-img")

        user_text = str(messages[0].get("content") or "")
        assert "file_old_9" in user_text, f"旧会话恢复未补齐附件句柄：{user_text}"
        assert "old.png" in user_text

    def test_backfillDoesNotDuplicateExistingHandle(self, tmp_path):
        from neurova.session_manager import SessionManager

        manager = SessionManager()
        manager._sessions_dir = tmp_path / "sessions"
        manager._sessions_dir.mkdir(parents=True, exist_ok=True)
        content = "看图\n\n[用户上传了图片: pic.png（图片已随本轮请求附上；file_id=file_new_1）]"
        manager.save_message(
            "a", "sess-dup", "user", content,
            metadata={"attachments": [{"file_id": "file_new_1", "filename": "pic.png", "file_type": "image"}]},
            user_id="u-1",
        )

        messages = manager.get_recent_model_context("a", "sess-dup")

        assert str(messages[0].get("content")).count("file_new_1") == 1
