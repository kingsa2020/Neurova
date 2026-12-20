# -*- coding: utf-8 -*-
"""浏览器会话凭据：refresh token 走 HttpOnly Cookie（C8-B）。

契约：
- 浏览器前端带 `X-Neurova-Client: web`；后端在登录/注册/2FA/刷新时把 refresh token
  写入 `neurova_refresh_token` HttpOnly Cookie，响应体不再回传 refresh_token；
- Cookie 只随 `/api/v1/auth` 路径发送（refresh/logout），不进入普通 API 请求；
- 同站默认 `SameSite=Lax`；跨站客户端（Tauri 桌面壳等）按 Origin 与请求 Host 判定后用
  `SameSite=None; Secure`；HTTPS/反代 https 自动加 Secure；
- 非浏览器客户端（Android/Harmony/旧脚本）不带该头，保持 JSON refresh_token 契约。
"""
from __future__ import annotations

from urllib.parse import urlparse

from fastapi import Request, Response

from neurova.api.auth import REFRESH_TOKEN_EXPIRE_DAYS

BROWSER_CLIENT_HEADER = "x-neurova-client"
BROWSER_CLIENT_VALUE = "web"
REFRESH_COOKIE_NAME = "neurova_refresh_token"
REFRESH_COOKIE_PATH = "/api/v1/auth"
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_CROSS_SITE_CLIENTS = {"tauri.localhost"}


def isBrowserRequest(request: Request) -> bool:
    """显式标记的浏览器客户端请求（移动端不发送该头）。"""
    value = (request.headers.get(BROWSER_CLIENT_HEADER) or "").strip().lower()
    return value == BROWSER_CLIENT_VALUE


def _cookieAttributes(request: Request) -> tuple[bool, str]:
    """返回 (secure, samesite)：按请求协议与 Origin/Host 关系判定。"""
    forwardedProto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    https = request.url.scheme == "https" or forwardedProto == "https"
    origin = (request.headers.get("origin") or "").strip()
    crossSite = False
    if origin:
        originHost = (urlparse(origin).hostname or "").lower()
        requestHost = (urlparse(str(request.base_url)).hostname or "").lower()
        if originHost in _CROSS_SITE_CLIENTS:
            crossSite = True
        elif originHost and requestHost and originHost != requestHost:
            bothLoopback = originHost in _LOOPBACK_HOSTS and requestHost in _LOOPBACK_HOSTS
            crossSite = not bothLoopback
    if crossSite:
        return True, "none"
    return https, "lax"


def setBrowserRefreshCookie(response: Response, request: Request, refreshToken: str) -> None:
    secure, samesite = _cookieAttributes(request)
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refreshToken,
        max_age=REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=secure,
        samesite=samesite,
    )


def clearBrowserRefreshCookie(response: Response, request: Request) -> None:
    secure, samesite = _cookieAttributes(request)
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=secure,
        samesite=samesite,
    )


def readBrowserRefreshCookie(request: Request) -> str:
    return (request.cookies.get(REFRESH_COOKIE_NAME) or "").strip()
