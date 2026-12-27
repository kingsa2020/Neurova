/**
 * 主 Agent 会话同步事件 → 既有聊天消息流投影。
 *
 * WS（/sync/ws/{session_id}）上的主 Agent 事件与 SSE 事件描述同一份回合过程：
 * 这里只做事件形态映射（复用 ChatPage.processSSEEvent 渲染），不在页面里再写
 * 第二份渲染 switch；同时处理定稿去重与重放裁剪，避免历史重放/双通道重复。
 */
import type { ChatMessage } from '@/types/chat'
import { buildStepsFromHistory, finishAllSteps } from '@/utils/chatSteps'

export interface MainAgentSyncRecord {
  event_type: string
  payload: Record<string, unknown>
  session_id?: string
  timestamp?: string
  replayed?: boolean
  replay_last?: boolean
}

const MAIN_AGENT_EVENT_TYPES = new Set([
  'agent_thinking',
  'agent_tool_call',
  'agent_tool_result',
  'agent_stream_chunk',
  'agent_reply',
])

const TERMINAL_EVENT_TYPES = new Set(['agent_reply', 'agent_error'])

export function isMainAgentSyncEvent(eventType: string): boolean {
  return MAIN_AGENT_EVENT_TYPES.has(eventType)
}

function serializeValue(value: unknown): string {
  if (typeof value === 'string') return value
  if (value === undefined || value === null) return ''
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

/** 把一条会话同步事件投影为 0~N 条现有 SSE 事件（供 processSSEEvent 消费）。 */
export function mainAgentSseEvents(event: MainAgentSyncRecord): Record<string, unknown>[] {
  const p = (event.payload || {}) as Record<string, unknown>
  switch (event.event_type) {
    case 'agent_stream_chunk': {
      const content = String(p.content ?? p.data ?? p.text ?? '')
      return content ? [{ type: 'chunk', content }] : []
    }
    case 'agent_thinking': {
      const content = String(p.content ?? p.text ?? '')
      return content ? [{ type: 'reasoning', content }] : []
    }
    case 'agent_tool_call': {
      const name = String(p.name ?? p.tool_name ?? '')
      if (!name) return []
      const ev: Record<string, unknown> = {
        type: 'tool_call',
        name,
        arguments: p.arguments ?? p.input ?? '',
      }
      if (p.task_name) ev.task_name = String(p.task_name)
      return [ev]
    }
    case 'agent_tool_result': {
      const name = String(p.name ?? p.tool_name ?? '')
      if (name) {
        const ev: Record<string, unknown> = {
          type: 'tool_result',
          name,
          result: serializeValue(p.result),
        }
        if (p.task_name) ev.task_name = String(p.task_name)
        return [ev]
      }
      // 兼容回合末汇总形态（非流式/旧生产方）：tool_messages 数组展开为工具事件。
      const raw = Array.isArray(p.tool_messages) ? (p.tool_messages as unknown[]) : []
      const events: Record<string, unknown>[] = []
      for (const item of raw) {
        if (!item || typeof item !== 'object') continue
        const tm = item as Record<string, unknown>
        const tmName = String(tm.tool_name ?? tm.name ?? '')
        if (!tmName) continue
        const tmType = String(tm.type ?? '')
        if (tmType === 'tool_call') {
          events.push({
            type: 'tool_call',
            name: tmName,
            arguments: serializeValue(tm.params ?? tm.arguments ?? {}),
            ...(tm.task_name ? { task_name: String(tm.task_name) } : {}),
          })
        } else if (tmType === 'tool_result') {
          events.push({
            type: 'tool_result',
            name: tmName,
            result: serializeValue(tm.result ?? ''),
            ...(tm.task_name ? { task_name: String(tm.task_name) } : {}),
          })
        }
      }
      return events
    }
    default:
      return []
  }
}

/**
 * 历史重放裁剪：只保留最后一条定稿/错误之后的事件（当前未收口回合）。
 * 已完成轮次已由历史消息承载，重放它们只会制造重复气泡。
 */
export function tailReplayEvents<T extends MainAgentSyncRecord>(events: T[]): T[] {
  let lastTerminal = -1
  for (let i = 0; i < events.length; i++) {
    if (TERMINAL_EVENT_TYPES.has(events[i].event_type)) lastTerminal = i
  }
  return events.slice(lastTerminal + 1)
}

export interface MainAgentSyncCallbacks {
  processSse: (event: Record<string, unknown>, msg: ChatMessage) => void
  createPlaceholder: (messages: ChatMessage[], payload: Record<string, unknown>) => ChatMessage
  finalize: (msg: ChatMessage, payload: Record<string, unknown>) => void
}

export type MainAgentSyncOutcome = 'applied' | 'finalized' | 'deduped' | 'ignored'

/**
 * 主 Agent 实时事件投影器：同一回合的思考/工具/正文增量归入同一个流式占位气泡，
 * 定稿到达完成收口；与历史/本地 SSE 已落盘内容按正文去重。
 */
export class MainAgentSyncProjector {
  private target: ChatMessage | null = null

  reset(): void {
    this.target = null
  }

  hasActiveTarget(): boolean {
    return this.target !== null
  }

  handle(
    messages: ChatMessage[],
    event: MainAgentSyncRecord,
    callbacks: MainAgentSyncCallbacks,
  ): MainAgentSyncOutcome {
    const payload = (event.payload || {}) as Record<string, unknown>
    if (event.event_type === 'agent_reply') {
      return this.finalizeTurn(messages, payload, callbacks)
    }
    const sseEvents = mainAgentSseEvents(event)
    if (sseEvents.length === 0) return 'ignored'
    const msg = this.ensureTarget(messages, payload, callbacks, Boolean(event.replayed))
    if (!msg) return 'ignored'
    for (const sseEvent of sseEvents) callbacks.processSse(sseEvent, msg)
    return 'applied'
  }

  private ensureTarget(
    messages: ChatMessage[],
    payload: Record<string, unknown>,
    callbacks: MainAgentSyncCallbacks,
    replayed = false,
  ): ChatMessage | null {
    if (this.target && messages.includes(this.target)) return this.target
    this.target = null
    const last = messages[messages.length - 1]
    // 实时增量只在历史尾部是用户消息（回合已开始且尚未产出助手消息）时新建占位；
    // 末尾已是定稿助手消息时，迟到/重放的 WS 增量不得再造第二个气泡。
    // 重放尾段是「最后定稿之后未收口的基础事件」，历史可能比它旧（用户消息尚未
    // 落盘/抓取），允许在旧定稿后新建占位；若末条恰在流式中则接上它。
    if (last && last.role === 'assistant' && last.streaming) {
      this.target = last
      return last
    }
    if (!last || (last.role !== 'user' && !replayed)) return null
    const placeholder = callbacks.createPlaceholder(messages, payload)
    this.target = placeholder
    return placeholder
  }

  private finalizeTurn(
    messages: ChatMessage[],
    payload: Record<string, unknown>,
    callbacks: MainAgentSyncCallbacks,
  ): MainAgentSyncOutcome {
    const content = String(payload.content ?? '')
    const reasoning = typeof payload.reasoning === 'string' ? payload.reasoning : ''
    if (this.target && messages.includes(this.target)) {
      const target = this.target
      this.target = null
      if (content) target.content = content
      if (!target.reasoning && reasoning) target.reasoning = reasoning
      target.streaming = false
      if (target.steps?.some((s) => s.active)) finishAllSteps(target.steps)
      target.repliedAt = new Date().toISOString()
      callbacks.finalize(target, payload)
      return 'finalized'
    }
    this.target = null
    const last = messages[messages.length - 1]
    if (last && last.role === 'assistant' && last.content === content) {
      // 历史/本地 SSE 已有同内容定稿：只收口状态，不重复追加。
      if (last.streaming) last.streaming = false
      if (last.steps?.some((s) => s.active)) finishAllSteps(last.steps)
      return 'deduped'
    }
    if (last && last.role === 'user' && content) {
      const msg = callbacks.createPlaceholder(messages, payload)
      msg.content = content
      if (reasoning) msg.reasoning = reasoning
      const steps = buildStepsFromHistory(reasoning || undefined, undefined)
      if (steps.length > 0) msg.steps = steps
      msg.streaming = false
      msg.repliedAt = new Date().toISOString()
      callbacks.finalize(msg, payload)
      return 'finalized'
    }
    return 'ignored'
  }
}
