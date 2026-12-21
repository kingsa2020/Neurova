/**
 * UO-6：历史消息引用 id 映射契约。
 *
 * 后端 post_chat_session 把 knowledge_citation_ids / knowledge_entry_citation_ids
 * 落在 assistant metadata；useChat 切会话时必须暴露为 citationIds，逐结果反馈
 * 组件才有入口。事实 id 优先、条目 id 兜底并去重保序。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

vi.mock('@/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))

vi.mock('@/api/modules/console', async () => ({
  ...(await vi.importActual<typeof import('@/api/modules/console')>('@/api/modules/console')),
  deleteConsoleSession: vi.fn(),
  archiveConsoleSession: vi.fn(),
  unarchiveConsoleSession: vi.fn(),
}))

import api from '@/api'
import { useChat } from '@/composables/useChat'

describe('useChat.switchSession — UO-6 引用 id 历史映射', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('合并事实引用与条目引用并去重保序', async () => {
    vi.mocked(api.get).mockResolvedValueOnce({
      data: {
        messages: [
          { role: 'user', content: 'Q1', timestamp: 't1' },
          {
            role: 'assistant',
            content: 'A1',
            timestamp: 't1',
            metadata: {
              knowledge_citation_ids: ['fact_a', 'fact_b'],
              knowledge_entry_citation_ids: ['item_c', 'fact_a'],
            },
          },
        ],
      },
    } as any)

    const { switchSession, store } = useChat()
    const res = await switchSession('sess-uo6-1')
    expect(res.ok).toBe(true)
    expect(store.messages[1].citationIds).toEqual(['fact_a', 'fact_b', 'item_c'])
  })

  it('无引用 metadata 时 citationIds 为 undefined（不渲染反馈区）', async () => {
    vi.mocked(api.get).mockResolvedValueOnce({
      data: {
        messages: [
          { role: 'user', content: 'Q1', timestamp: 't1' },
          { role: 'assistant', content: 'A1', timestamp: 't1', metadata: {} },
        ],
      },
    } as any)

    const { switchSession, store } = useChat()
    await switchSession('sess-uo6-2')
    expect(store.messages[1].citationIds).toBeUndefined()
  })
})
