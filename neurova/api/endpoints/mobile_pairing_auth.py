# -*- coding: utf-8 -*-
"""mobile 端点 JWT 依赖（批次 5 Phase 6：从 mobile_pairing.py 迁出）。

只承载 `HTTPBearer` 方案与 `_get_current_user_id`：移动配对/设备读面拆分到
独立路由模块后仍共用这**同一对象**（FastAPI 的 `Depends` 身份与测试
`dependency_overrides` 都按对象认，复制一份就会变成第二道门）。

门面 `mobile_pairing` 再导出 `security` / `_get_current_user_id`，历史引用
与 monkeypatch 路径不破。
"""

from __future__ import annotations

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from neurova.api.deps import require_admin

security = HTTPBearer(auto_error=False)

#: 连接配置/中继部署写面（全局配置 + 机密令牌）的 admin 门。
#: 与门面 `mobile_pairing._requireAdminDep` 是**同一对象**（Depends 身份判据）。
_requireAdminDep = require_admin()


async def _get_current_user_id(
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> str:
    """从 JWT Token 提取 user_id（真正的 JWT 解析）"""
    if not credentials:
        raise HTTPException(status_code=401, detail="Missing authorization")

    try:
        from neurova.api.auth import verify_access_token

        payload = verify_access_token(credentials.credentials)
        if payload is None:
            raise HTTPException(status_code=401, detail="Invalid or expired token")
        uid = payload.get("sub")
        if not uid:
            raise HTTPException(status_code=401, detail="Token missing subject")
        return uid
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - 解析失败一律 401，不泄露异常细节
        raise HTTPException(status_code=401, detail="Invalid or expired token")
