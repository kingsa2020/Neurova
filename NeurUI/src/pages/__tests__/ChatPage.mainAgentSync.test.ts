import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const source = readFileSync(resolve(process.cwd(), 'src/pages/ChatPage.vue'), 'utf-8')

function blockAfter(anchor: string): string {
  const idx = source.indexOf(anchor)
  if (idx === -1) return ''
  const braceStart = source.indexOf('{', idx)
  if (braceStart === -1) return ''
  let depth = 0
  for (let i = braceStart; i < source.length; i++) {
    if (source[i] === '{') depth++
    else if (source[i] === '}') {
      depth--
      if (depth === 0) return source.slice(braceStart + 1, i)
    }
  }
  return ''
}

describe('ChatPage 主 Agent 实时事件（WS → 现有消息流）', () => {
  it('onSessionSyncEvent 把主 Agent 事件接入统一投影器', () => {
    const handler = blockAfter('function onSessionSyncEvent(')
    expect(handler).not.toBe('')
    expect(handler).toContain('isMainAgentSyncEvent')
    expect(handler).toContain('handleMainAgentSyncEvent')
  })

  it('只处理当前会话事件，切会话隔离', () => {
    const handler = blockAfter('function handleMainAgentSyncEvent(')
    expect(handler).not.toBe('')
    expect(handler).toMatch(/event\.session_id.*currentSessionId\.value|currentSessionId\.value.*event\.session_id/)
  })

  it('本页 SSE 正在渲染同一会话时抑制 WS 主 Agent 事件，避免双重渲染', () => {
    const guard = blockAfter('function isLocalSseStreaming(')
    expect(guard).toContain('isStreaming')
    expect(guard).toContain('activeStreamSessionId')
    const handler = blockAfter('function handleMainAgentSyncEvent(')
    expect(handler).toContain('isLocalSseStreaming()')
  })

  it('重放帧走缓冲并按最后定稿裁剪，不把历史轮次当实时渲染', () => {
    const handler = blockAfter('function handleMainAgentSyncEvent(')
    expect(handler).toContain('event.replayed')
    expect(handler).toContain('replay_last')
    const flush = blockAfter('function applyMainAgentReplay(')
    expect(flush).toContain('tailReplayEvents')
  })

  it('投影器复用 processSSEEvent 渲染既有消息形状，不另写第二份事件 switch', () => {
    const apply = blockAfter('function applyMainAgentSyncEvent(')
    expect(apply).toContain('processSSEEvent')
    expect(source).toContain('new MainAgentSyncProjector()')
  })

  it('会话切换重置投影器与缓冲', () => {
    const watch = blockAfter('watch(currentSessionId, async (sid) =>')
    expect(watch).not.toBe('')
    expect(watch).toContain('updateMainAgentSyncSession')
  })
})
