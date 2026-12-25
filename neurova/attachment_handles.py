# -*- coding: utf-8 -*-
"""附件句柄文案与历史附件句柄补全（唯一出处）。

附件落在 `data/storage/users/**`，取用凭证只有 `file_id`（D1：服务端路径不对外）。
本模块把三处会复述同一口径的文案收在一处：

- 预算裁断时的句柄说明（`context/attachment_budget.py` 的 HANDLE_NOTE_TEMPLATE）；
- 附件注入标记里的紧凑引用（`agent/attachment_turn_injection.py` 的图片/视频/音频/文档头）；
- 模型上下文恢复时为旧会话从 `metadata.attachments` 补齐的句柄清单
  （`session_manager.get_recent_model_context`）。

历史补全只在正文里**没有**该 `file_id` 时追加，已有句柄的新消息不重复写。
输出一律不含服务端路径；附件项数有上限，避免长附件列表撑大历史消息。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List

#: 与既有 `composeUnparseableAttachmentNotice` / `attachment_budget` 同口径的句柄句。
HANDLE_NOTE_TEMPLATE = "附件句柄 file_id={file_id}（服务端路径不对外，取用一律凭该句柄）"

#: 历史消息补句柄时的块头（人/模型都可读的固定标记）。
HISTORY_MANIFEST_HEADER = "[历史附件句柄]"

#: 单条历史消息最多补多少条附件句柄（防异常长附件列表）。
MAX_MANIFEST_ENTRIES = 20


def attachmentHandleNote(fileId: str) -> str:
    """完整句柄说明（无 file_id 时为空串）。"""
    normalized = str(fileId or "").strip()
    return HANDLE_NOTE_TEMPLATE.format(file_id=normalized) if normalized else ""


def attachmentHandleRef(fileId: str) -> str:
    """紧凑句柄引用（进图片/视频/音频/文档注入标记）。"""
    normalized = str(fileId or "").strip()
    return f"file_id={normalized}" if normalized else ""


def formatAttachmentHandleManifest(attachments: Iterable[Dict[str, Any]]) -> str:
    """把附件元数据渲染成句柄清单行（无 file_id 的条目跳过；不含服务端路径）。"""
    lines: List[str] = []
    seen = set()
    for attachment in attachments or ():
        if not isinstance(attachment, dict):
            continue
        fileId = str(attachment.get("file_id") or "").strip()
        if not fileId or fileId in seen:
            continue
        seen.add(fileId)
        filename = str(attachment.get("filename") or "附件")
        fileType = str(attachment.get("file_type") or "file")
        mime = str(attachment.get("mime_type") or "")
        detail = f"类型={fileType}" + (f"，{mime}" if mime else "")
        lines.append(f"- {filename}（file_id={fileId}，{detail}）")
        if len(lines) >= MAX_MANIFEST_ENTRIES:
            break
    return "\n".join(lines)


def appendMissingAttachmentHandles(
    content: str, attachments: Iterable[Dict[str, Any]]
) -> str:
    """历史 user 消息缺句柄时补一段清单；正文已含该 file_id 的不重复补。"""
    text = str(content or "")
    missing: List[Dict[str, Any]] = []
    for attachment in attachments or ():
        if not isinstance(attachment, dict):
            continue
        fileId = str(attachment.get("file_id") or "").strip()
        if not fileId or fileId in text:
            continue
        missing.append(attachment)
    if not missing:
        return text
    manifest = formatAttachmentHandleManifest(missing)
    if not manifest:
        return text
    block = f"{HISTORY_MANIFEST_HEADER}\n{manifest}"
    return f"{text}\n\n{block}" if text else block


__all__ = [
    "HANDLE_NOTE_TEMPLATE",
    "HISTORY_MANIFEST_HEADER",
    "MAX_MANIFEST_ENTRIES",
    "appendMissingAttachmentHandles",
    "attachmentHandleNote",
    "attachmentHandleRef",
    "formatAttachmentHandleManifest",
]
