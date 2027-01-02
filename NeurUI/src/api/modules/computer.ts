import api from '@/api'
import type { ApiResponse } from '@/types/response'

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export interface ScreenshotResult {
  url?: string
  image?: string
  base64?: string
}

export interface ShellResult {
  stdout?: string
  stderr?: string
  returncode?: number
}

/** 按后端 shell 契约（stdout/stderr/returncode）格式化输出；非 0 退出码显式展示。 */
export function formatShellResult(result: Partial<ShellResult> | null | undefined): string {
  const data = result || {}
  const parts: string[] = []
  if (data.stdout) parts.push(String(data.stdout).replace(/\n+$/, ''))
  if (data.stderr) parts.push(String(data.stderr).replace(/\n+$/, ''))
  if (typeof data.returncode === 'number' && data.returncode !== 0) {
    parts.push(`[exit ${data.returncode}]`)
  }
  return parts.join('\n')
}

// ---------------------------------------------------------------------------
// API
// ---------------------------------------------------------------------------

const BASE = '/computer'

/** Take a screenshot of the agent's desktop. */
export function screenshot(agentId: string) {
  return api.post<ApiResponse<ScreenshotResult>>(`${BASE}/screenshot`, { agent_id: agentId })
}

/** Click at coordinates on the agent's desktop. */
export function click(agentId: string, x: number, y: number) {
  return api.post<ApiResponse<{ success: boolean }>>(`${BASE}/click`, { agent_id: agentId, x, y })
}

/** Type text on the agent's desktop. */
export function type(agentId: string, text: string) {
  return api.post<ApiResponse<{ success: boolean }>>(`${BASE}/type`, { agent_id: agentId, text })
}

/** Scroll on the agent's desktop. 前端方向/步数转换为后端 dx/dy（y 正=上，x 正=右）。 */
export function scroll(agentId: string, direction: string, amount: number) {
  const clicks = Math.abs(Math.trunc(Number(amount) || 0))
  let dx = 0
  let dy = 0
  if (direction === 'up') dy = clicks
  else if (direction === 'left') dx = -clicks
  else if (direction === 'right') dx = clicks
  else dy = -clicks
  return api.post<ApiResponse<{ success: boolean; dx: number; dy: number }>>(
    `${BASE}/scroll`, { agent_id: agentId, dx, dy })
}

/** Navigate the agent's browser to a URL. */
export function navigate(agentId: string, url: string) {
  return api.post<ApiResponse<{ success: boolean }>>(`${BASE}/browser/navigate`, { agent_id: agentId, url })
}

/** Extract content from the agent's current browser page. */
export function extractPage(agentId: string) {
  return api.post<ApiResponse<unknown>>(`${BASE}/browser/extract`, { agent_id: agentId })
}

/** Browser screenshot（真实浏览器后端；区别于桌面 screenshot）。 */
export function browserScreenshot(fullPage = false) {
  return api.post<ApiResponse<ScreenshotResult>>(`${BASE}/browser/screenshot`, { full_page: fullPage })
}

/** Browser click by selector or visible text（区别于桌面坐标 click）。 */
export function browserClick(params: { selector?: string; text?: string }) {
  return api.post<ApiResponse<{ success?: boolean }>>(`${BASE}/browser/click`, params)
}

/** Browser type into selector（区别于桌面键盘 type）。 */
export function browserType(selector: string, text: string) {
  return api.post<ApiResponse<{ success?: boolean }>>(`${BASE}/browser/type`, { selector, text })
}

/** Semantic click: resolve the target against current snapshot facts on the server.
 *  `ref` is the second addressing entry: after a 409 the response lists the ambiguous
 *  candidates with their snapshot-bound ids (e1/e2...), and resending with one of them
 *  clicks exactly that element. */
export function smartClick(target: string, ref = '') {
  return api.post<ApiResponse<{ success: boolean; matched: { role?: string; name?: string; ref?: string } }>>(
    `${BASE}/smart-click`, { target, ref })
}

/** Semantic type: same resolution and same ref escape hatch as smartClick. */
export function smartType(target: string, text: string, ref = '') {
  return api.post<ApiResponse<{ success: boolean; matched: { role?: string; name?: string; ref?: string } }>>(
    `${BASE}/smart-type`, { target, text, ref })
}

// ── C1-2（加固批）：桌面会话控制权端面（人工暂停/接管/交还）──────────
export interface DesktopControlResult {
  session_id: string
  paused: boolean
  controller: string
  deprived_from?: string
}

/** Pause the agent's desktop actions in a session (observe continues). */
export function desktopPause(sessionId: string) {
  return api.post<ApiResponse<DesktopControlResult>>(`${BASE}/desktop/pause`, { session_id: sessionId })
}

/** Resume agent control. */
export function desktopResume(sessionId: string) {
  return api.post<ApiResponse<DesktopControlResult>>(`${BASE}/desktop/resume`, { session_id: sessionId })
}

/** Human takeover: pause bit + manual foreground lease. */
export function desktopTakeover(sessionId: string) {
  return api.post<ApiResponse<DesktopControlResult>>(`${BASE}/desktop/takeover`, { session_id: sessionId })
}

/** Release control back to the agent (forcibly deprivates any holder). */
export function desktopRelease(sessionId: string) {
  return api.post<ApiResponse<DesktopControlResult>>(`${BASE}/desktop/release`, { session_id: sessionId })
}

export interface DesktopRealtimeStopResult {
  session_id: string
  stopped: boolean
  reason?: string
  status?: unknown
}

/** Stop the session's realtime stream/session (no active session reports stopped=false). */
export function desktopRealtimeStop(sessionId: string) {
  return api.post<ApiResponse<DesktopRealtimeStopResult>>(`${BASE}/desktop/realtime/stop`, {
    session_id: sessionId,
  })
}

// ── P2：租户级紧急停止（admin-only，影响本租户全部 Agent 会话）──────────
export interface DesktopEmergencyResult {
  paused: boolean
  scope: string
  tenant_id: string
  controller?: string
  paused_ok?: boolean
  deprived_from?: string
  resumed?: boolean
}

/** Emergency stop: pause every agent desktop action in this tenant. */
export function desktopEmergencyStop() {
  return api.post<ApiResponse<DesktopEmergencyResult>>(`${BASE}/desktop/emergency-stop`)
}

/** Resume every agent desktop action in this tenant. */
export function desktopEmergencyResume() {
  return api.post<ApiResponse<DesktopEmergencyResult>>(`${BASE}/desktop/emergency-resume`)
}

/** Execute a shell command on the agent's machine. */
export function shell(agentId: string, command: string) {
  return api.post<ApiResponse<ShellResult>>(`${BASE}/shell`, { agent_id: agentId, command })
}
