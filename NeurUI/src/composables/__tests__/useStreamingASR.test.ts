import { afterEach, describe, expect, it, vi } from 'vitest'
import { StreamingAsrSession, buildAsrStreamUrl, floatToPcm16, openAsrSocket, resampleToPcm16 } from '../useStreamingASR'

const { wsTicket } = vi.hoisted(() => ({ wsTicket: vi.fn() }))

vi.mock('@/api/auth', () => ({
  authAPI: { wsTicket },
}))

afterEach(() => {
  vi.unstubAllEnvs()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('floatToPcm16', () => {
  it('按小端编码并限幅', () => {
    const pcm = floatToPcm16(new Float32Array([0, 0.5, -0.5, 2, -2]))
    const view = new DataView(pcm)
    expect(view.getInt16(0, true)).toBe(0)
    expect(view.getInt16(2, true)).toBeCloseTo(0.5 * 0x7fff, -2)
    expect(view.getInt16(4, true)).toBeCloseTo(-0.5 * 0x8000, -2)
    expect(view.getInt16(6, true)).toBe(0x7fff) // 限幅
    expect(view.getInt16(8, true)).toBe(-0x8000) // 限幅
  })

  it('空输入得空缓冲', () => {
    expect(floatToPcm16(new Float32Array(0)).byteLength).toBe(0)
  })
})

describe('resampleToPcm16', () => {
  it('同采样率直通不重采样', () => {
    const input = new Float32Array([0.1, -0.1, 0.2])
    const pcm = resampleToPcm16(input, 16000, 16000)
    expect(pcm.byteLength).toBe(6)
  })

  it('48k→16k 三取一并保持包络走向', () => {
    // 48 个样本（48kHz 1ms）→ 16 个样本（16kHz 1ms）
    const input = new Float32Array(48)
    for (let i = 0; i < 48; i++) input[i] = i / 48
    const pcm = resampleToPcm16(input, 48000, 16000)
    expect(pcm.byteLength).toBe(16 * 2)
    const view = new DataView(pcm)
    const first = view.getInt16(0, true) / 0x7fff
    expect(first).toBeCloseTo(0, 1)
  })

  it('空输入得空缓冲', () => {
    expect(resampleToPcm16(new Float32Array(0), 48000, 16000).byteLength).toBe(0)
  })
})

describe('buildAsrStreamUrl', () => {
  it('相对 base 直接拼路径（浏览器按页面 origin 解析 WS）', () => {
    vi.stubEnv('VITE_API_BASE_URL', '/api/v1')
    expect(buildAsrStreamUrl()).toBe('/api/v1/audio/asr/stream')
  })

  it('绝对 http base 换 ws/wss 协议', () => {
    vi.stubEnv('VITE_API_BASE_URL', 'https://demo.example.com/api/v1')
    expect(buildAsrStreamUrl()).toBe('wss://demo.example.com/api/v1/audio/asr/stream')
  })

  it('携带 language 参数', () => {
    vi.stubEnv('VITE_API_BASE_URL', '/api/v1')
    expect(buildAsrStreamUrl('en')).toBe('/api/v1/audio/asr/stream?language=en')
    expect(buildAsrStreamUrl('zh')).toBe('/api/v1/audio/asr/stream?language=zh')
  })

  it('携带短时 ticket 且不出现 token 参数', () => {
    vi.stubEnv('VITE_API_BASE_URL', '/api/v1')
    const url = buildAsrStreamUrl('en', 'asr-ticket-1')
    expect(url).toBe('/api/v1/audio/asr/stream?language=en&ticket=asr-ticket-1')
    expect(url).not.toContain('token=')
    expect(buildAsrStreamUrl(undefined, 'asr-ticket-2')).toBe(
      '/api/v1/audio/asr/stream?ticket=asr-ticket-2',
    )
  })
})

describe('openAsrSocket', () => {
  it('先换短时 ticket 再建 WS，URL 不含登录 JWT', async () => {
    vi.stubEnv('VITE_API_BASE_URL', '/api/v1')
    wsTicket.mockResolvedValue({ code: 0, message: 'success', data: { ticket: 'asr-ticket-9', expires_in: 60 } })
    class FakeWS {
      url: string
      constructor(url: string) {
        this.url = url
      }
    }
    vi.stubGlobal('WebSocket', FakeWS as unknown as typeof WebSocket)
    const ws = await openAsrSocket('en')
    expect(wsTicket).toHaveBeenCalledWith('asr')
    expect(ws.url).toBe('/api/v1/audio/asr/stream?language=en&ticket=asr-ticket-9')
    expect(ws.url).not.toContain('token=')
  })

  it('ticket 签发失败则拒绝建连', async () => {
    vi.stubEnv('VITE_API_BASE_URL', '/api/v1')
    wsTicket.mockRejectedValueOnce(new Error('ticket failed'))
    class FakeWS {
      url: string
      constructor(url: string) {
        this.url = url
      }
    }
    vi.stubGlobal('WebSocket', FakeWS as unknown as typeof WebSocket)
    await expect(openAsrSocket('zh')).rejects.toThrow('ticket failed')
  })
})

describe('StreamingAsrSession 握手关闭（§4.7 F-21）', () => {
  it('ready 前 onclose 让 start() 拒绝而不是永久挂起', async () => {
    vi.stubEnv('VITE_API_BASE_URL', '/api/v1')
    wsTicket.mockResolvedValue({ code: 0, message: 'success', data: { ticket: 't-1', expires_in: 60 } })
    const instances: any[] = []
    class FakeWS {
      url: string
      onmessage: ((ev: any) => void) | null = null
      onerror: (() => void) | null = null
      onclose: (() => void) | null = null
      constructor(url: string) {
        this.url = url
        instances.push(this)
      }
      close() {}
      send() {}
    }
    vi.stubGlobal('WebSocket', FakeWS as unknown as typeof WebSocket)
    const session = new StreamingAsrSession({})
    const started = session.start()
    await vi.waitFor(() => expect(instances.length).toBe(1))
    instances[0].onclose?.()
    await expect(started).rejects.toThrow('流式 ASR 连接已关闭')
  })
})
