/**
 * C8-B 前端登出契约：refresh 由 HttpOnly Cookie 承载，前端不再把 refresh_token 放进 body。
 * 后端 logout 同时撤销 Authorization 头里的 access 与 Cookie 中的 refresh 并清除 Cookie。
 */
import { describe, expect, it, vi } from 'vitest'

const post = vi.fn(async (..._args: unknown[]) => ({ code: 0, message: 'ok', data: null }))

vi.mock('@/api/index', () => ({
  api: {
    get: vi.fn(),
    post: (url: string, body?: unknown) => post(url, body),
  },
}))

import { authAPI } from '../auth'

describe('authAPI.logout uses cookie session', () => {
  it('posts /auth/logout without refresh_token body', async () => {
    await authAPI.logout()
    expect(post).toHaveBeenCalledWith('/auth/logout', undefined)
  })
})
