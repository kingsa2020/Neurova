import { describe, it, expect, vi, beforeEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

const { get, post, put, del } = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
}))

vi.mock('@/api', () => ({
  default: { get, post, put, delete: del },
  api: { get, post, put, delete: del },
}))

import * as computerApi from '../computer'
import { useAgentStore } from '@/stores/agents'

describe('A12 computer 字段契约', () => {
  beforeEach(() => {
    get.mockReset()
    post.mockReset()
    put.mockReset()
    del.mockReset()
  })

  it('scroll 方向/步数转换为后端 dx/dy', () => {
    computerApi.scroll('a1', 'down', 3)
    expect(post).toHaveBeenLastCalledWith('/computer/scroll', { agent_id: 'a1', dx: 0, dy: -3 })
    computerApi.scroll('a1', 'up', 2)
    expect(post).toHaveBeenLastCalledWith('/computer/scroll', { agent_id: 'a1', dx: 0, dy: 2 })
    computerApi.scroll('a1', 'left', 4)
    expect(post).toHaveBeenLastCalledWith('/computer/scroll', { agent_id: 'a1', dx: -4, dy: 0 })
    computerApi.scroll('a1', 'right', 5)
    expect(post).toHaveBeenLastCalledWith('/computer/scroll', { agent_id: 'a1', dx: 5, dy: 0 })
  })

  it('shell 结果按 stdout/stderr/returncode 格式化', () => {
    expect(computerApi.formatShellResult({
      stdout: 'hello\n', stderr: 'warn\n', returncode: 2,
    })).toBe('hello\nwarn\n[exit 2]')
    expect(computerApi.formatShellResult({ stdout: 'ok', returncode: 0 })).toBe('ok')
  })
})

describe('A12 agent TTS 字段契约', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('读取后端 enable_tts 并发送 enable_tts', async () => {
    get.mockResolvedValueOnce({
      data: [{ id: 'default', name: 'D', config: { enable_tts: true, tts_voice: 'v1' } }],
    })
    const store = useAgentStore()
    await store.loadAgents()
    expect(store.agents[0].config?.ttsEnabled).toBe(true)
    expect(store.agents[0].config?.ttsVoice).toBe('v1')

    post.mockResolvedValueOnce({ data: { id: 'a2', name: 'A2', config: { enable_tts: true } } })
    await store.createAgent({ name: 'A2', config: { ttsEnabled: true } })
    const body = post.mock.calls[0][1]
    expect(body.config.enable_tts).toBe(true)
  })
})
