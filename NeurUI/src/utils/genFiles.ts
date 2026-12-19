import { reactive } from 'vue'
import { readAccessToken } from '@/utils/authSession'
import api from '@/api'

/**
 * NEW-UI-1：AIGC 产物媒体/下载 URL 短时单文件 ticket。
 *
 * 产物端点（GET /api/v1/generation/files/{name}）支持 ?ticket=（后端签发
 * 60s 单文件签名 ticket）。这里不再把登录 JWT 拼进 URL；首次渲染时异步
 * 换取 ticket 并写入响应式缓存，组件重渲染后拿到带 ?ticket= 的 URL。
 */
const ticketUrls = reactive<Record<string, string>>({})
const ticketExpiry = new Map<string, number>()
const ticketFailedAt = new Map<string, number>()
const inFlight = new Map<string, Promise<void>>()
const TICKET_CACHE_MS = 45_000
const TICKET_RETRY_MS = 10_000
const GENERATION_FILE_RE = /\/api\/v1\/generation\/files\/([^/?#]+)$/

function fileNameOf(url: string): string {
  const clean = url.split(/[?#]/)[0]
  const match = clean.match(GENERATION_FILE_RE)
  return match ? decodeURIComponent(match[1]) : ''
}

function withQuery(url: string, key: string, value: string): string {
  return `${url}${url.includes('?') ? '&' : '?'}${key}=${encodeURIComponent(value)}`
}

async function fetchTicket(url: string, name: string): Promise<void> {
  try {
    const res: any = await api.get(`/generation/files/${encodeURIComponent(name)}/ticket`)
    const data = res?.data ?? res
    const ticket = String(data?.ticket || '')
    if (!ticket) throw new Error('missing file ticket')
    ticketUrls[url] = withQuery(url, 'ticket', ticket)
    ticketExpiry.set(url, Date.now() + TICKET_CACHE_MS)
    ticketFailedAt.delete(url)
  } catch {
    delete ticketUrls[url]
    ticketExpiry.delete(url)
    ticketFailedAt.set(url, Date.now())
  }
}

function ensureTicket(url: string, name: string): Promise<void> {
  let task = inFlight.get(url)
  if (!task) {
    task = fetchTicket(url, name).finally(() => { inFlight.delete(url) })
    inFlight.set(url, task)
  }
  return task
}

/**
 * 同步读取签名 URL（供模板/computed 使用）；未命中缓存时触发一次异步换取，
 * 换取完成后响应式缓存更新驱动组件重渲染。外链与非产物 URL 原样返回。
 */
export function withFileToken(url: string): string {
  if (!url) return url
  if (/^https?:\/\//i.test(url)) return url
  const cached = ticketUrls[url]
  if (cached && (ticketExpiry.get(url) || 0) > Date.now()) return cached
  delete ticketUrls[url]
  ticketExpiry.delete(url)
  const name = fileNameOf(url)
  if (!name) return url
  if (!readAccessToken()) return url
  const failedAt = ticketFailedAt.get(url) || 0
  if (failedAt && Date.now() - failedAt < TICKET_RETRY_MS) return url
  void ensureTicket(url, name)
  return ''
}

/** 可直接 await 的签名 URL 解析（组件异步加载场景，如 PDF 预览）。 */
export async function resolveFileUrl(url: string): Promise<string> {
  if (!url) return url
  if (/^https?:\/\//i.test(url)) return url
  const name = fileNameOf(url)
  if (!name) return url
  if (!readAccessToken()) return url
  const cached = ticketUrls[url]
  if (cached && (ticketExpiry.get(url) || 0) > Date.now()) return cached
  await ensureTicket(url, name)
  return ticketUrls[url] || url
}

/** 测试隔离出口：清空内存票据缓存。 */
export function resetFileTicketCacheForTest(): void {
  for (const key of Object.keys(ticketUrls)) delete ticketUrls[key]
  ticketExpiry.clear()
  ticketFailedAt.clear()
  inFlight.clear()
}
