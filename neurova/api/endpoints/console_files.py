"""Console file endpoints; runtime state remains owned by console.

属主隔离（批 S1，specs/2026-10-31-full-repo-defect-sweep-fixplan.md）：
附件按上传者 user_id 分域落盘，list/download/delete 只在自己的域内活动——
修前共享目录全可见可删，任何登录用户可动他人附件。
"""
import re
import typing
from typing import Any, Dict

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from neurova.api.auth import get_current_user
from neurova.api.deps import get_current_user_allowQuery
from neurova.api.upload_limits import UploadTooLargeError, streamUploadToFile

router = APIRouter()

#: 控制台上传大小上限（分块流式落盘，超限 413 并清理半截文件）
MAX_CONSOLE_UPLOAD_BYTES = 100 * 1024 * 1024

_SAFE_USER_SEGMENT = re.compile(r"[^A-Za-z0-9_\-]")


def _user_scope(current_user: Dict[str, Any]):
    """当前用户的附件域目录（user_id 归一为安全路径段，空值落 anonymous 域）。"""
    from . import console as api

    user_id = str((current_user or {}).get("user_id") or "")
    safe_user = _SAFE_USER_SEGMENT.sub("_", user_id) or "anonymous"
    scope = api._CONSOLE_UPLOAD_DIR / safe_user
    scope.mkdir(parents=True, exist_ok=True)
    return scope


@router.post("/upload")
async def post_console_upload(
    request: Request,
    file: UploadFile = File(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """上传文件（BUG AUDIT S-08: 原零鉴权, 匿名可投递任意文件）"""
    from . import console as api
    scope = _user_scope(current_user)
    safe_name = api._safe_filename(file.filename or "unnamed")
    file_id = str(api.uuid.uuid4())[:8]
    dest = scope / f"{file_id}_{safe_name}"

    try:
        size = await streamUploadToFile(file, dest, MAX_CONSOLE_UPLOAD_BYTES)
    except UploadTooLargeError as exc:
        raise HTTPException(status_code=413, detail="File too large (max 100MB)") from exc

    file_info = {
        "file_id": file_id,
        "filename": safe_name,
        "size": size,
        "content_type": file.content_type or "application/octet-stream",
        "path": str(dest),
        "uploaded_at": api.datetime.datetime.now(api.datetime.timezone.utc).isoformat(),
    }
    return {"code": 0, "message": "File uploaded", "data": file_info}


@router.get("/uploads")
async def list_console_uploads(
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """列出**本人**已上传文件"""
    scope = _user_scope(current_user)
    files = []
    for f in sorted(scope.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if f.is_file():
            files.append(
                {
                    "filename": f.name,
                    "size": f.stat().st_size,
                    "modified": f.stat().st_mtime,
                }
            )
    from . import console as api

    files.sort(key=lambda x: x["modified"], reverse=True)
    for f in files:
        f["modified"] = api.datetime.datetime.fromtimestamp(f["modified"]).isoformat()
    return {"code": 0, "message": "success", "data": {"files": files, "total": len(files)}}


@router.get("/uploads/{filename}")
async def get_console_upload(
    filename: str,
    current_user: Dict[str, Any] = Depends(get_current_user_allowQuery),
):
    """下载文件（仅本人域内；资源标签面显式允许 ?access_token=）"""
    from . import console as api
    scope = _user_scope(current_user)
    safe = api._safe_filename(filename)
    path = scope / safe
    if not path.exists():
        raise HTTPException(status_code=404, detail="File not found")
    return api.FileResponse(str(path), filename=safe)


@router.delete("/uploads/{filename}")
async def delete_console_upload(
    filename: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """删除文件（仅本人域内）"""
    scope = _user_scope(current_user)
    from . import console as api

    safe = api._safe_filename(filename)
    path = scope / safe
    if not path.exists():
        raise HTTPException(status_code=404, detail="File not found")
    path.unlink()
    return {"code": 0, "message": "File deleted"}


def resolveAttachments(file_ids, userId: str) -> typing.List[dict]:
    """解析前端携带的 file_ids 为附件元数据列表（仅属主可见）。

    R-3 修复: 按 id 从 files_api 存储读取元数据；无效/非属主 id 跳过，
    不中断整轮对话。结果可 JSON 序列化（metadata 落盘经 _json_safe）。
    实现自 console.py 迁出（Phase 11）；门面以 `attach_files` 再导出。
    """
    if not file_ids:
        return []
    try:
        from neurova.api.endpoints import files_api
    except Exception:  # noqa: BLE001 - 依赖缺失时降级为空附件列表
        return []
    attachments: typing.List[dict] = []
    for fid in file_ids:
        info = files_api.get_attachment_info(fid, userId)
        if not info:
            continue
        attachments.append(
            {
                "file_id": info.get("file_id", ""),
                "filename": info.get("filename", ""),
                "file_type": info.get("file_type", "file"),
                "mime_type": info.get("mime_type", ""),
                "size": info.get("size", 0),
                "path": info.get("path", ""),
            }
        )
    return attachments
