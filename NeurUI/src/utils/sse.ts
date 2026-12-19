/**
 * SSE 行缓冲增量解析（B12）。
 *
 * 旧实现每 chunk 对累计 buffer 做 split('\n')，无换行/超长流时退化为 O(n²)
 * 且内存无界。这里用 indexOf 游标把已完整行切出、残片只保留一份；单帧超过
 * 4MB 立即报错，避免异常流拖垮页面。
 */
export const MAX_SSE_FRAME_CHARS = 4 * 1024 * 1024

export function consumeSseChunk(
  buffer: string,
  chunk: string,
  onLine: (line: string) => void,
): string {
  const combined = buffer + chunk
  let start = 0
  let idx = combined.indexOf('\n', start)
  while (idx !== -1) {
    const raw = combined.slice(start, idx)
    if (raw.length > MAX_SSE_FRAME_CHARS) {
      throw new Error(`SSE 帧超过上限 ${MAX_SSE_FRAME_CHARS} 字符`)
    }
    onLine(raw.endsWith('\r') ? raw.slice(0, -1) : raw)
    start = idx + 1
    idx = combined.indexOf('\n', start)
  }
  const rest = combined.slice(start)
  if (rest.length > MAX_SSE_FRAME_CHARS) {
    throw new Error(`SSE 帧超过上限 ${MAX_SSE_FRAME_CHARS} 字符`)
  }
  return rest
}
