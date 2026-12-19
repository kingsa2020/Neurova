import { describe, it, expect } from 'vitest'
import { consumeSseChunk, MAX_SSE_FRAME_CHARS } from '@/utils/sse'

describe('B12 SSE 增量解析', () => {
  it('跨 chunk 半行缓冲并按行回调', () => {
    const lines: string[] = []
    let buf = ''
    buf = consumeSseChunk(buf, 'data: {"a":1}\ndata: {"b"', (l) => lines.push(l))
    buf = consumeSseChunk(buf, ':2}\n\n', (l) => lines.push(l))
    expect(lines).toEqual(['data: {"a":1}', 'data: {"b":2}', ''])
    expect(buf).toBe('')
  })

  it('单帧超过上限立即报错而不是无限缓冲', () => {
    expect(() => consumeSseChunk('', 'x'.repeat(MAX_SSE_FRAME_CHARS + 1), () => {})).toThrow(
      /SSE/,
    )
  })

  it('一次性大块多行不丢行且不留残片', () => {
    const lines: string[] = []
    const chunk = `${'data: 1\n'.repeat(1000)}data: last`
    const rest = consumeSseChunk('', chunk, (l) => lines.push(l))
    expect(lines).toHaveLength(1000)
    expect(rest).toBe('data: last')
  })
})
