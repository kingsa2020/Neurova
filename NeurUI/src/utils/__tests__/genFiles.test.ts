/**
 * NEW-UI-1：AIGC 产物媒体 URL 不再拼登录 JWT，改用后端短时单文件 ticket。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.mock('@/utils/authSession', () => ({
  readAccessToken: () => 'LOGIN-JWT-SECRET',
}))

const getMock = vi.fn()
vi.mock('@/api', () => ({
  default: { get: (...args: any[]) => getMock(...args) },
}))

import { withFileToken, resolveFileUrl, resetFileTicketCacheForTest } from '@/utils/genFiles'

describe('genFiles 短时 file ticket', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    resetFileTicketCacheForTest()
    getMock.mockResolvedValue({
      code: 0,
      message: 'success',
      data: { ticket: 'ft-abc123', expires_in: 60 },
    })
  })

  it('异步换取单文件 ticket 后返回 ?ticket=，URL 不含登录 JWT', async () => {
    const url = '/api/v1/generation/files/a.png'
    expect(withFileToken(url)).not.toContain('LOGIN-JWT-SECRET')
    await Promise.resolve()
    await Promise.resolve()
    const signed = withFileToken(url)
    expect(signed).toBe(`${url}?ticket=ft-abc123`)
    expect(signed).not.toContain('access_token=')
    expect(getMock).toHaveBeenCalledWith('/generation/files/a.png/ticket')
  })

  it('resolveFileUrl 可直接 await 取得签名 URL', async () => {
    const signed = await resolveFileUrl('/api/v1/generation/files/b.wav')
    expect(signed).toBe('/api/v1/generation/files/b.wav?ticket=ft-abc123')
  })

  it('外链与非产物 URL 原样返回，不请求 ticket', async () => {
    expect(withFileToken('https://cdn.example/x.png')).toBe('https://cdn.example/x.png')
    expect(await resolveFileUrl('/api/v1/other/file.png')).toBe('/api/v1/other/file.png')
    expect(getMock).not.toHaveBeenCalled()
  })
})
