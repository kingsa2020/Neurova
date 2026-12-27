import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('@/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))

vi.mock('@/api/modules/console', async () => ({
  ...(await vi.importActual<typeof import('@/api/modules/console')>('@/api/modules/console')),
  getConsoleChatHistory: vi.fn(),
  getConsoleSessionTimeline: vi.fn(),
}))

import { getConsoleChatHistory, getConsoleSessionTimeline } from '@/api/modules/console'
import { useChat } from '@/composables/useChat'
import { useChatStore } from '@/stores/chat'

const historyMock = vi.mocked(getConsoleChatHistory)
const timelineMock = vi.mocked(getConsoleSessionTimeline)

function history(messages: unknown[]) {
  return { code: 0, message: 'success', data: { messages, session_id: 's1' } } as any
}

function timeline(events: unknown[]) {
  return { code: 0, message: 'success', data: { session_id: 's1', events, total: events.length } } as any
}

describe('switchSession 时间线补课：有界 + 不重复历史轮次', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
  })

  it('历史已含完整轮次时不重复追加时间线轮次，且时间线取数带上限', async () => {
    historyMock.mockResolvedValueOnce(history([
      { role: 'user', content: '问一' },
      { role: 'assistant', content: '答一' },
      { role: 'user', content: '问二' },
      { role: 'assistant', content: '答二' },
    ]))
    timelineMock.mockResolvedValueOnce(timeline([
      { type: 'chunk', content: '答一' },
      { type: 'done' },
      { type: 'chunk', content: '答二' },
      { type: 'done' },
    ]))

    const { switchSession, store } = useChat()
    const result = await switchSession('s1')

    expect(result.ok).toBe(true)
    expect(store.messages.map((m) => m.content)).toEqual(['问一', '答一', '问二', '答二'])
    const limit = timelineMock.mock.calls[0][1]
    expect(limit).toBeGreaterThan(0)
    expect(limit).toBeLessThanOrEqual(1000)
  })

  it('历史末条是用户消息（进行中回合）时只补最后一轮，不重放之前已完成轮次', async () => {
    historyMock.mockResolvedValueOnce(history([
      { role: 'user', content: '问一' },
      { role: 'assistant', content: '答一' },
      { role: 'user', content: '问二' },
    ]))
    timelineMock.mockResolvedValueOnce(timeline([
      { type: 'chunk', content: '答一' },
      { type: 'done' },
      { type: 'reasoning', content: '还在想' },
      { type: 'chunk', content: '答二前半' },
    ]))

    const { switchSession, store } = useChat()
    await switchSession('s1')

    expect(store.messages.map((m) => m.content)).toEqual(['问一', '答一', '问二', '答二前半'])
    expect(store.messages).toHaveLength(4)
  })

  it('历史已含定稿但缺失 reasoning 时 continueTail 不重复追加', async () => {
    historyMock.mockResolvedValueOnce(history([
      { role: 'user', content: '问' },
      { role: 'assistant', content: '答' },
    ]))
    timelineMock.mockResolvedValueOnce(timeline([
      { type: 'reasoning', content: '想' },
      { type: 'chunk', content: '答' },
      { type: 'done' },
    ]))

    const { switchSession, store } = useChat()
    await switchSession('s1')

    expect(store.messages.map((m) => m.content)).toEqual(['问', '答'])
  })
})
