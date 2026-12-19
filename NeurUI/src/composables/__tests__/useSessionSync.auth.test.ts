/**
 * useSessionSync 鉴权契约测试（C8 残余：WS 改用短时签名 ticket）。
 *
 * 此前 buildUrl 把 secureStorage 里的完整登录 JWT 拼进 `?token=`，JWT
 * 进入浏览器历史、代理日志与面板抓包。现契约：
 * - 每次建连/重连先向 `/auth/ws-ticket` 换 60s 单用途 ticket，WS URL 只带
 *   `?ticket=`，不再出现 `?token=` 或登录 JWT；
 * - ticket 获取失败时不建连，进入既有退避重连；
 * - close 4401 = 鉴权失败（非瞬态）：停止重连，避免无限 4401 循环；
 * - 非 4401 关闭（网络抖动等）：保持既有指数退避重连。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { ref } from 'vue'
import { useSessionSync } from '@/composables/useSessionSync'

const { wsTicket } = vi.hoisted(() => ({ wsTicket: vi.fn() }))

vi.mock('@/api/auth', () => ({
  authAPI: { wsTicket },
}))

class FakeWebSocket {
  static instances: FakeWebSocket[] = []
  static OPEN = 1
  url: string
  readyState = FakeWebSocket.OPEN
  onopen: (() => void) | null = null
  onmessage: ((evt: { data: string }) => void) | null = null
  onclose: ((evt: { code: number }) => void) | null = null
  onerror: (() => void) | null = null
  sent: string[] = []
  constructor(url: string) {
    this.url = url
    FakeWebSocket.instances.push(this)
  }
  send(data: string) {
    this.sent.push(data)
  }
  close(code = 1005) {
    this.onclose?.({ code })
  }
  open() {
    this.onopen?.()
  }
}

function lastWs(): FakeWebSocket {
  return FakeWebSocket.instances[FakeWebSocket.instances.length - 1]
}

describe('useSessionSync 鉴权契约', () => {
  beforeEach(() => {
    vi.stubGlobal('WebSocket', FakeWebSocket as unknown as typeof WebSocket)
    FakeWebSocket.instances = []
    wsTicket.mockReset()
    wsTicket.mockResolvedValue({ code: 0, message: 'success', data: { ticket: 'ws-ticket-1', expires_in: 60 } })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('先换短时 ticket 再建连，URL 不再携带登录 JWT', async () => {
    const sid = ref('s1')
    const handle = useSessionSync(() => sid.value, () => {})
    await flushPromises()
    expect(wsTicket).toHaveBeenCalledWith('sync', 's1')
    const url = lastWs().url
    expect(url).toContain('/sync/ws/s1?')
    expect(url).toContain('ticket=ws-ticket-1')
    expect(url).not.toContain('token=')
    expect(url).not.toContain('test-jwt-token')
    expect(url).toMatch(/channel_type=web-chat-/)
    handle.close()
  })

  it('ticket 缺失时不带 token 参数', async () => {
    wsTicket.mockResolvedValue({ code: 0, message: 'success', data: {} })
    const sid = ref('s1')
    const handle = useSessionSync(() => sid.value, () => {})
    await flushPromises()
    expect(lastWs().url).not.toContain('token=')
    expect(lastWs().url).not.toContain('ticket=')
    handle.close()
  })

  it('ticket 签发失败时不建连并安排退避重连', async () => {
    wsTicket.mockRejectedValueOnce(new Error('ticket failed'))
    const st = vi.spyOn(globalThis, 'setTimeout')
    const sid = ref('s1')
    const handle = useSessionSync(() => sid.value, () => {})
    await flushPromises()
    expect(FakeWebSocket.instances.length).toBe(0)
    expect(st).toHaveBeenCalled()
    handle.close()
  })

  it('close 4401（鉴权失败）停止重连', async () => {
    const st = vi.spyOn(globalThis, 'setTimeout')
    const sid = ref('s1')
    const handle = useSessionSync(() => sid.value, () => {})
    await flushPromises()
    const ws = lastWs()
    ws.open()
    st.mockClear()
    ws.close(4401)
    expect(st).not.toHaveBeenCalled()
    expect(FakeWebSocket.instances.length).toBe(1)
    handle.close()
  })

  it('非 4401 关闭保持重连（网络抖动语义不变）', async () => {
    const st = vi.spyOn(globalThis, 'setTimeout')
    const sid = ref('s1')
    const handle = useSessionSync(() => sid.value, () => {})
    await flushPromises()
    lastWs().close(1006)
    expect(st).toHaveBeenCalled()
    handle.close()
  })
})
