/**
 * C8-B：浏览器会话凭据只驻内存 + HttpOnly Cookie 续签，localStorage 不再存 token。
 *
 * 走真链路：useAuthStore -> 真 axios request/响应拦截器 -> 假 adapter（不依赖网络）。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { AxiosError, type AxiosResponse } from 'axios'

vi.mock('@/utils/logger', () => ({
  default: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}))

import { request, resetAuthRedirectForTest } from '@/api/index'
import { readAccessToken } from '@/utils/authSession'
import { useAuthStore } from '@/stores/auth'

const calls: Array<{ url: string; data: string; auth: string; web: string; withCredentials: boolean }> = []
let refreshStatus = 200
let refreshAccess = 'REFRESHED-ACCESS'
let dataRequiresToken = 'REFRESHED-ACCESS'

function headerOf(cfg: any, name: string): string {
  const h = cfg.headers
  if (!h) return ''
  if (typeof h.get === 'function') {
    const v = h.get(name)
    if (v != null) return String(v)
  }
  return String(h[name] ?? h[name.toLowerCase()] ?? '')
}

function ok(cfg: any, data: unknown): AxiosResponse {
  return { data, status: 200, statusText: 'OK', config: cfg, headers: {} } as unknown as AxiosResponse
}

function fail(cfg: any, status: number): AxiosError {
  return new AxiosError(
    `Request failed with status code ${status}`,
    AxiosError.ERR_BAD_REQUEST,
    cfg as never,
    null,
    { status, config: cfg, data: null, headers: {} } as unknown as AxiosResponse,
  )
}

function installAdapter(): void {
  calls.length = 0
  request.defaults.adapter = async (cfg) => {
    const url = cfg.url || ''
    const auth = headerOf(cfg, 'Authorization')
    calls.push({
      url,
      data: typeof cfg.data === 'string' ? cfg.data : '',
      auth,
      web: headerOf(cfg, 'X-Neurova-Client'),
      withCredentials: Boolean(cfg.withCredentials),
    })
    if (url.includes('/auth/login')) {
      return ok(cfg, { access_token: 'MEM-ACCESS', refresh_token: '' })
    }
    if (url.includes('/auth/me')) {
      return ok(cfg, { user_id: 'u1', username: 'alice', role: 'user' })
    }
    if (url.includes('/auth/refresh')) {
      if (refreshStatus !== 200) throw fail(cfg, refreshStatus)
      return ok(cfg, { access_token: refreshAccess, refresh_token: '' })
    }
    if (url.includes('/auth/logout')) {
      return ok(cfg, { code: 0, message: 'ok', data: null })
    }
    if (url.includes('/data')) {
      if (auth !== `Bearer ${dataRequiresToken}`) throw fail(cfg, 401)
      return ok(cfg, { ok: true })
    }
    return ok(cfg, { ok: true })
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  resetAuthRedirectForTest()
  refreshStatus = 200
  refreshAccess = 'REFRESHED-ACCESS'
  dataRequiresToken = 'REFRESHED-ACCESS'
  installAdapter()
  setActivePinia(createPinia())
})

describe('C8-B 浏览器会话凭据', () => {
  it('登录后 token 只驻内存：localStorage 无 auth_token/refresh_token/user，且请求带 X-Neurova-Client', async () => {
    const store = useAuthStore()
    expect(await store.login({ username: 'alice', password: 'pw' })).toBe(true)

    expect(readAccessToken()).toBe('MEM-ACCESS')
    expect(localStorage.getItem('auth_token')).toBeNull()
    expect(localStorage.getItem('refresh_token')).toBeNull()
    expect(localStorage.getItem('user')).toBeNull()

    const loginCall = calls.find((c) => c.url.includes('/auth/login'))
    expect(loginCall?.web).toBe('web')
    expect(loginCall?.withCredentials).toBe(true)
    expect(calls.find((c) => c.url.includes('/auth/me'))?.web).toBe('web')
  })

  it('401 刷新只靠 Cookie：POST /auth/refresh 空 body、withCredentials、不写 localStorage', async () => {
    dataRequiresToken = 'REFRESHED-ACCESS'
    const store = useAuthStore()
    await store.login({ username: 'alice', password: 'pw' })

    await expect(request.get('/data')).resolves.toEqual({ ok: true })

    const refreshCall = calls.find((c) => c.url.includes('/auth/refresh'))
    expect(refreshCall).toBeTruthy()
    expect(refreshCall?.web).toBe('web')
    expect(refreshCall?.withCredentials).toBe(true)
    expect(refreshCall?.data).not.toContain('refresh_token')
    expect(readAccessToken()).toBe('REFRESHED-ACCESS')
    expect(localStorage.getItem('refresh_token')).toBeNull()
    expect(localStorage.getItem('auth_token')).toBeNull()
  })

  it('启动恢复：Cookie 续签成功 → isAuthenticated 且拉取当前用户', async () => {
    const store = useAuthStore()
    expect(await store.ensureSessionRestored()).toBe(true)
    expect(store.isAuthenticated).toBe(true)
    expect(store.user?.username).toBe('alice')
    expect(readAccessToken()).toBe('REFRESHED-ACCESS')
    expect(localStorage.getItem('auth_token')).toBeNull()
  })

  it('旧 localStorage 会话迁移：refresh 带旧 refresh_token 换 Cookie，成功后清空三把旧键', async () => {
    localStorage.setItem('auth_token', 'LEGACY-A')
    localStorage.setItem('refresh_token', 'LEGACY-R')
    localStorage.setItem('user', '{"id":"u1"}')

    const store = useAuthStore()
    expect(await store.ensureSessionRestored()).toBe(true)
    const refreshCall = calls.find((c) => c.url.includes('/auth/refresh'))
    expect(refreshCall?.data).toContain('LEGACY-R')
    expect(localStorage.getItem('auth_token')).toBeNull()
    expect(localStorage.getItem('refresh_token')).toBeNull()
    expect(localStorage.getItem('user')).toBeNull()
  })

  it('登出不带 refresh_token body，只清内存与本地旧键', async () => {
    const store = useAuthStore()
    await store.login({ username: 'alice', password: 'pw' })
    await store.logout()

    const logoutCall = calls.find((c) => c.url.includes('/auth/logout'))
    expect(logoutCall).toBeTruthy()
    expect(logoutCall?.data).not.toContain('refresh_token')
    expect(logoutCall?.web).toBe('web')
    expect(readAccessToken()).toBe('')
    expect(store.isAuthenticated).toBe(false)
    expect(localStorage.getItem('auth_token')).toBeNull()
    expect(localStorage.getItem('refresh_token')).toBeNull()
  })
})
