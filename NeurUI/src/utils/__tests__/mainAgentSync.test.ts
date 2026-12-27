import { describe, expect, it } from 'vitest'
import type { ChatMessage } from '@/types/chat'
import {
  MainAgentSyncProjector,
  isMainAgentSyncEvent,
  mainAgentSseEvents,
  tailReplayEvents,
  type MainAgentSyncRecord,
} from '@/utils/mainAgentSync'

function evt(event_type: string, payload: Record<string, unknown> = {}, extra: Partial<MainAgentSyncRecord> = {}): MainAgentSyncRecord {
  return { event_type, payload, session_id: 's1', ...extra }
}

describe('mainAgentSseEvents — 会话同步事件投影为现有 SSE 事件', () => {
  it('正文增量/思考增量映射为 chunk / reasoning，忽略无正文的阶段事件', () => {
    expect(mainAgentSseEvents(evt('agent_stream_chunk', { content: '你好' }))).toEqual([
      { type: 'chunk', content: '你好' },
    ])
    expect(mainAgentSseEvents(evt('agent_thinking', { stage: 'reasoning', content: '想想' }))).toEqual([
      { type: 'reasoning', content: '想想' },
    ])
    expect(mainAgentSseEvents(evt('agent_thinking', { stage: 'llm_call', tools_count: 2 }))).toEqual([])
  })

  it('工具调用/结果映射为 processSSEEvent 既有形态', () => {
    expect(mainAgentSseEvents(evt('agent_tool_call', {
      type: 'tool_call', name: 'vault_read', arguments: '{"x":1}', task_name: '读文件',
    }))).toEqual([{ type: 'tool_call', name: 'vault_read', arguments: '{"x":1}', task_name: '读文件' }])
    expect(mainAgentSseEvents(evt('agent_tool_result', {
      type: 'tool_result', name: 'vault_read', result: '{"ok":true}',
    }))).toEqual([{ type: 'tool_result', name: 'vault_read', result: '{"ok":true}' }])
  })

  it('回合末汇总 tool_messages 形态也能展开为工具事件（非流式/兼容路径）', () => {
    const sse = mainAgentSseEvents(evt('agent_tool_result', {
      tool_messages: [
        { type: 'tool_call', tool_name: 'search', params: { q: 'x' } },
        { type: 'tool_result', tool_name: 'search', result: 'ok' },
      ],
    }))
    expect(sse.map((e) => e.type)).toEqual(['tool_call', 'tool_result'])
    expect(sse[0].name).toBe('search')
    expect(sse[1].result).toBe('ok')
  })

  it('非主 Agent 事件（subagent/computer）不归本投影', () => {
    expect(isMainAgentSyncEvent('subagent_chunk')).toBe(false)
    expect(isMainAgentSyncEvent('computer_action')).toBe(false)
    expect(mainAgentSseEvents(evt('agent_reply', { content: '定稿' }))).toEqual([])
  })
})

describe('tailReplayEvents — 重放只取最后定稿之后未收口的事件', () => {
  it('已完成轮次全部丢弃', () => {
    const events = [
      evt('agent_thinking', { content: '旧想' }),
      evt('agent_stream_chunk', { content: '旧答' }),
      evt('agent_reply', { content: '旧答' }),
    ]
    expect(tailReplayEvents(events)).toEqual([])
  })

  it('已定稿轮次 + 进行中回合 → 只保留进行中的事件', () => {
    const events = [
      evt('agent_stream_chunk', { content: '旧答' }),
      evt('agent_reply', { content: '旧答' }),
      evt('agent_stream_chunk', { content: '新答半截' }),
    ]
    expect(tailReplayEvents(events)).toEqual([events[2]])
  })

  it('尚无定稿的进行中回合全部保留', () => {
    const events = [
      evt('agent_thinking', { content: '想' }),
      evt('agent_stream_chunk', { content: '半截' }),
    ]
    expect(tailReplayEvents(events)).toEqual(events)
  })
})

describe('MainAgentSyncProjector — 复用 SSE 渲染 + 定稿去重', () => {
  function makeHarness() {
    const sseCalls: Array<{ event: Record<string, unknown>; msg: ChatMessage }> = []
    let placeholders = 0
    const callbacks = {
      processSse: (event: Record<string, unknown>, msg: ChatMessage) => {
        sseCalls.push({ event, msg })
        if (event.type === 'chunk') msg.content += String(event.content || '')
        if (event.type === 'reasoning') msg.reasoning = (msg.reasoning || '') + String(event.content || '')
      },
      createPlaceholder: (messages: ChatMessage[]) => {
        placeholders += 1
        const msg: ChatMessage = { role: 'assistant', content: '', streaming: true, steps: [] }
        messages.push(msg)
        return msg
      },
      finalize: () => {},
    }
    return { sseCalls, callbacks, count: () => placeholders }
  }

  it('思考/工具/正文增量都落到同一个流式占位气泡，定稿后清 streaming 且不重复', () => {
    const { sseCalls, callbacks, count } = makeHarness()
    const messages: ChatMessage[] = [{ role: 'user', content: '触发' }]
    const projector = new MainAgentSyncProjector()

    expect(projector.handle(messages, evt('agent_thinking', { stage: 'reasoning', content: '想' }), callbacks)).toBe('applied')
    expect(projector.handle(messages, evt('agent_tool_call', { name: 'tool', arguments: '{}' }), callbacks)).toBe('applied')
    expect(projector.handle(messages, evt('agent_tool_result', { name: 'tool', result: 'ok' }), callbacks)).toBe('applied')
    expect(projector.handle(messages, evt('agent_stream_chunk', { content: '正文' }), callbacks)).toBe('applied')
    expect(count()).toBe(1)
    expect(messages).toHaveLength(2)
    expect(sseCalls.map((c) => c.event.type)).toEqual(['reasoning', 'tool_call', 'tool_result', 'chunk'])

    expect(projector.handle(messages, evt('agent_reply', { content: '正文定稿' }), callbacks)).toBe('finalized')
    expect(messages[1].content).toBe('正文定稿')
    expect(messages[1].streaming).toBe(false)
    expect(projector.handle(messages, evt('agent_reply', { content: '正文定稿' }), callbacks)).toBe('deduped')
    expect(messages).toHaveLength(2)
  })

  it('历史已落盘同内容定稿时，重放/迟到的 agent_reply 不重复建气泡', () => {
    const { callbacks } = makeHarness()
    const messages: ChatMessage[] = [
      { role: 'user', content: '问' },
      { role: 'assistant', content: '已落盘答案' },
    ]
    const projector = new MainAgentSyncProjector()
    expect(projector.handle(messages, evt('agent_reply', { content: '已落盘答案' }), callbacks)).toBe('deduped')
    expect(messages).toHaveLength(2)
  })

  it('未见过增量但末条是用户消息时，定稿 agent_reply 仍补出一条最终助手消息', () => {
    const { callbacks } = makeHarness()
    const messages: ChatMessage[] = [{ role: 'user', content: '问' }]
    const projector = new MainAgentSyncProjector()
    expect(projector.handle(messages, evt('agent_reply', { content: '迟到的定稿', reasoning: '想' }), callbacks)).toBe('finalized')
    expect(messages).toHaveLength(2)
    expect(messages[1].content).toBe('迟到的定稿')
    expect(messages[1].reasoning).toBe('想')
    expect(messages[1].streaming).toBe(false)
  })

  it('历史末尾已是定稿 assistant 时，迟到增量不得再造新占位气泡', () => {
    const { callbacks, count } = makeHarness()
    const messages: ChatMessage[] = [
      { role: 'user', content: '问' },
      { role: 'assistant', content: '答案' },
    ]
    const projector = new MainAgentSyncProjector()
    expect(projector.handle(messages, evt('agent_stream_chunk', { content: '迟到碎片' }), callbacks)).toBe('ignored')
    expect(count()).toBe(0)
    expect(messages).toHaveLength(2)
  })

  it('reset 后新一轮重新建占位，不写入上一轮气泡', () => {
    const { callbacks, count } = makeHarness()
    const messages: ChatMessage[] = [{ role: 'user', content: '第一轮' }]
    const projector = new MainAgentSyncProjector()
    projector.handle(messages, evt('agent_stream_chunk', { content: '甲' }), callbacks)
    const first = messages[1]
    projector.reset()
    messages.push({ role: 'user', content: '第二轮' })
    projector.handle(messages, evt('agent_stream_chunk', { content: '乙' }), callbacks)
    expect(count()).toBe(2)
    expect(first.content).toBe('甲')
    expect(messages[3].content).toBe('乙')
  })
})
