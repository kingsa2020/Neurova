/**
 * 会话键属主模块自身的契约（C8-B 后 access token 只驻内存，三把旧键仅用于迁移清理）
 *
 * 1. 键名保持与线上历史一致：旧 localStorage 三键的清理与一次性 refresh 迁移依赖它；
 * 2. 读取口不给 null：调用方拼 `Bearer ${…}` 不会拼出字面 "Bearer null"；
 * 3. 读取口读的是内存单源（不再把登录态放进 localStorage）。
 */
import { beforeEach, describe, expect, it } from 'vitest'
import {
  AUTH_REFRESH_TOKEN_KEY,
  AUTH_TOKEN_KEY,
  AUTH_USER_KEY,
  clearAccessToken,
  readAccessToken,
  storeAccessToken,
  takeLegacyRefreshToken,
} from '@/utils/authSession'

beforeEach(() => {
  localStorage.clear()
  clearAccessToken()
})

describe('会话键属主契约', () => {
  it('三把键名与线上历史一致（旧键清理/迁移依赖）', () => {
    expect(AUTH_TOKEN_KEY).toBe('auth_token')
    expect(AUTH_REFRESH_TOKEN_KEY).toBe('refresh_token')
    expect(AUTH_USER_KEY).toBe('user')
  })

  it('无凭证时给空串而不是 null：调用方拼出的头不会是字面 "Bearer null"', () => {
    expect(readAccessToken()).toBe('')
    expect(`Bearer ${readAccessToken()}`).not.toContain('null')
  })

  it('读的就是内存单源（storeAccessToken 写入即可读出，不落 localStorage）', () => {
    localStorage.setItem(AUTH_TOKEN_KEY, 'LEGACY-JWT')
    expect(readAccessToken()).toBe('')
    storeAccessToken('WS-LIVE-JWT')
    expect(readAccessToken()).toBe('WS-LIVE-JWT')
    expect(localStorage.getItem(AUTH_TOKEN_KEY)).toBe('LEGACY-JWT')
  })

  it('旧 localStorage refresh 迁移取一次并清掉三把旧键', () => {
    localStorage.setItem(AUTH_TOKEN_KEY, 'LEGACY-A')
    localStorage.setItem(AUTH_REFRESH_TOKEN_KEY, 'LEGACY-R')
    localStorage.setItem(AUTH_USER_KEY, '{"id":"u1"}')
    expect(takeLegacyRefreshToken()).toBe('LEGACY-R')
    expect(localStorage.getItem(AUTH_TOKEN_KEY)).toBeNull()
    expect(localStorage.getItem(AUTH_REFRESH_TOKEN_KEY)).toBeNull()
    expect(localStorage.getItem(AUTH_USER_KEY)).toBeNull()
    expect(takeLegacyRefreshToken()).toBeNull()
  })
})
