/**
 * Chat Store 核心状态机单测（§4.7 F-30：替换原占位空壳）。
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useChatStore } from '@/stores/chat'

describe('useChatStore', () => {
  let store: ReturnType<typeof useChatStore>

  beforeEach(() => {
    setActivePinia(createPinia())
    store = useChatStore()
  })

  it('session actions：增删改查/置顶/当前会话', () => {
    store.setSessions([{ id: 's1', title: 'A' } as any, { id: 's2', title: 'B' } as any])
    expect(store.sessions.map((s) => s.id)).toEqual(['s1', 's2'])
    store.addSession({ id: 's0', title: 'New' } as any)
    expect(store.sessions[0].id).toBe('s0')
    store.renameSessionTitle('s1', 'Renamed')
    expect(store.sessions.find((s) => s.id === 's1')?.title).toBe('Renamed')
    store.setSessionPinned('s2', true)
    expect(store.sessions.find((s) => s.id === 's2')?.pinned).toBe(true)
    store.removeSession('s0')
    expect(store.sessions.some((s) => s.id === 's0')).toBe(false)
  })

  it('setCurrentSession 同时复位会话级 permissionMode', () => {
    store.setCurrentSession('s1')
    store.permissionMode = 'yolo'
    store.setCurrentSession('s2')
    expect(store.currentSessionId).toBe('s2')
    expect(store.permissionMode).toBe('')
  })

  it('message actions：addMessage 返回响应式引用，clearMessages 清空', () => {
    const msg = store.addMessage({ role: 'user', content: 'hi', timestamp: 't1' } as any)
    expect(store.messages).toHaveLength(1)
    expect(store.messages[0]).toBe(msg)
    store.clearMessages()
    expect(store.messages).toEqual([])
  })

  it('removeRoundFrom 删除用户消息及其连续 assistant，遇到下一 user 停止', () => {
    store.addMessage({ role: 'assistant', content: 'old', timestamp: 't0' } as any)
    store.addMessage({ role: 'user', content: 'q', timestamp: 't1' } as any)
    store.addMessage({ role: 'assistant', content: 'a', timestamp: 't1' } as any)
    store.addMessage({ role: 'user', content: 'next', timestamp: 't2' } as any)
    store.removeRoundFrom(1)
    expect(store.messages.map((m) => m.content)).toEqual(['old', 'next'])
  })

  it('streaming / composer 状态写入', () => {
    store.setStreaming(true)
    store.setInputText('draft')
    store.setSearchQuery('q')
    expect(store.isStreaming).toBe(true)
    expect(store.inputText).toBe('draft')
    expect(store.searchQuery).toBe('q')
    store.setStreaming(false)
    expect(store.isStreaming).toBe(false)
  })
})
