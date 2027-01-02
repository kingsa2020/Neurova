import { reactive } from 'vue'
import i18n from '@/i18n'

/**
 * 电脑操作分屏面板状态机
 *
 * 数据来源（双通道，任一到达都驱动面板）：
 * - WS 会话同步事件 computer_action（后端工具执行时实时广播，主通道）
 * - SSE tool_call/tool_result 中的 computer_* 与 browser_* 工具名（兜底开屏）
 *
 * Agent 操作电脑/浏览器时面板自动打开（分屏），展示实时截图与动作日志。
 */

/** 窗口清单行（computer_list_windows 的事件载荷形状，增强③） */
export interface ComputerWindowRow {
  title: string
  class_name: string
  pid: number
  hwnd: number
  rect: { x: number; y: number; w: number; h: number }
  focused: boolean
}

/** AD 批：dom_snapshot 快照质量元信息（后端按需出现——确有截断/骨架/下钻才带） */
export interface ComputerSnapshotMeta {
  truncated: boolean
  depthTruncated: boolean
  observedMaxDepth?: number
  skeleton: boolean
  omittedCount?: number
  drilledFromIndex?: number
  drilledFromRuntimeId?: string
  subtreeTruncatedCount: number
}

export type ComputerOverlayShape = 'point' | 'box' | 'circle' | 'arrow'

/** B5 覆盖层标记（后端 payload.overlay.marks 的形状；坐标与截图同像素空间） */
export interface ComputerOverlayMark {
  shape: ComputerOverlayShape
  x?: number
  y?: number
  width?: number
  height?: number
  radius?: number
  from_x?: number
  from_y?: number
  to_x?: number
  to_y?: number
  label?: string
}

/** R3 持续文本/笔记覆盖层条目（与后端 OverlayBoard.normalizeOverlayNote 同源字段与上限） */
export interface ComputerOverlayNote {
  text: string
  x?: number
  y?: number
  color?: string
  ttlMs?: number
  id?: string
}

/**
 * 覆盖层状态（payload.overlay）。
 * - 旧四形状 `{marks, summary}`（computer_point_at）保持兼容：notes/revision/coordinate_space 缺省；
 * - R3 实时覆盖层帧（tool=realtime, kind=overlay）恒为
 *   `{marks, notes, summary, revision, coordinate_space}`，clear/clear_all 后
 *   marks/notes 为空、summary 为空串、revision 递增。
 */
export interface ComputerOverlayState {
  marks: ComputerOverlayMark[]
  notes?: ComputerOverlayNote[]
  summary: string
  revision?: number
  coordinate_space?: string
}

export interface ComputerActionEntry {
  id: string
  /** 工具名，如 computer_click / browser_navigate */
  tool: string
  kind: 'desktop' | 'browser'
  /** 一句话摘要（操作日志） */
  summary: string
  success: boolean
  error?: string
  timestamp: string
  /** data URL 形式的截图（截图类动作携带） */
  screenshot?: string
  /** 浏览器当前 URL */
  url?: string
  /** R1-2 ActionResult 契约：投递路径（uia/app_post/playwright_role/...） */
  route?: string
  /** R1-2 ActionResult 契约：效果档（confirmed/unverifiable/refused/...） */
  effect?: string
  /** R1-2 ActionResult 契约：精确拒绝码（refused 时） */
  refusalCode?: string
  /** P1-2 ActionResult 契约：重试建议（reobserve/retry/never） */
  retry?: string
  /** T-01 ActionResult 契约：投递平面（background/foreground/isolated_plane/not_applicable） */
  delivery?: string
  /** T-01 ActionResult 契约：验证证据（有则面板给"已验证"档，无则明示未验证） */
  evidence?: string[]
  /** T-01 ActionResult 契约：跳级去向（refused 时点名"为何降级到下一级"） */
  escalation?: Record<string, string>
  /** A2（加固批）：操作幂等缓存命中（真实执行体未跑，结果来自缓存） */
  cached?: boolean
  /** A1（加固批）：executed="unknown"——副作用可能已发生，禁止盲目重发 */
  sideEffectPossible?: boolean
  /** 增强③：窗口清单（computer_list_windows 结果） */
  windows?: ComputerWindowRow[]
  /** SSH/shell 终端负载（命令 + 输出），面板渲染成终端窗口 */
  terminal?: { command: string; stdout: string; stderr: string; host?: string; exit?: number }
  /** AD 批：dom_snapshot 快照质量（深度剪枝/骨架折叠/下钻来源），按需出现 */
  snapshotMeta?: ComputerSnapshotMeta
  /** B5：带坐标的覆盖层标记与文本/坐标退化摘要（无像素） */
  overlay?: ComputerOverlayState
}

export interface ComputerPanelState {
  open: boolean
  minimized: boolean
  /** Agent 正在执行电脑类操作 */
  busy: boolean
  /** C1-2（加固批）：会话控制权状态——暂停位生效中 */
  paused: boolean
  /** C1-2：当前控制者（''=agent / 'user' / 'manual:<uid>'） */
  controller: string
  /** R3：实时会话是否处于活动态（由 tool=realtime, kind=status 帧更新） */
  realtimeActive: boolean
  actions: ComputerActionEntry[]
  latestScreenshot?: string
  browserUrl?: string
  /** R2-5 agent 点击位置标记（截图像素坐标，面板按图片尺寸换算成百分比） */
  clickMarker?: { x: number; y: number; ts: number }
  /** 主视口模式：桌面截图 / 终端（SSH·shell 命令流） */
  view: 'desktop' | 'terminal'
  /** 累积终端转录（$ 命令 + stdout + stderr），终端视口渲染 */
  terminalTranscript: string
  /** 增强③：最近一次窗口清单（computer_list_windows），面板渲染表格 */
  latestWindows?: ComputerWindowRow[]
  /** B5：最近一次带坐标覆盖层（point/box/circle/arrow）与文本退化摘要 */
  latestOverlay?: ComputerOverlayState
}

const COMPUTER_TOOL_PREFIXES = ['computer_', 'browser_']

/** R3：双击 Esc 判定窗口（毫秒） */
export const DOUBLE_ESCAPE_WINDOW_MS = 1000

export interface DoubleEscapeDetector {
  onKeydown: (event: { key?: string; repeat?: boolean }, now?: number) => boolean
  reset: () => void
}

/**
 * R3：1 秒内连续两次 Esc（忽略长按 repeat；其它键打断连击）判定为双击停止。
 * 时间由调用方传入（默认 Date.now），测试可注入。
 */
export function createDoubleEscapeDetector(windowMs = DOUBLE_ESCAPE_WINDOW_MS): DoubleEscapeDetector {
  let lastAt: number | null = null
  return {
    onKeydown(event, now = Date.now()) {
      if (event.repeat) return false
      if (event.key !== 'Escape') {
        lastAt = null
        return false
      }
      if (lastAt !== null && now >= lastAt && now - lastAt <= windowMs) {
        lastAt = null
        return true
      }
      lastAt = now
      return false
    },
    reset() {
      lastAt = null
    },
  }
}

/**
 * 模块级共享单例（2026-09-08 dock 收编）：ChatPage 的 WS/SSE 处理器与
 * dock 的 ComputerTab 必须共享同一 state；useComputerPanel() 每次调用
 * 返回同一实例（工厂签名保留兼容既有调用方）。
 */
export interface ComputerPanelApi {
  state: ComputerPanelState
  handleComputerAction: (payload: Record<string, any> | undefined | null) => void
  handleToolCall: (toolName: string) => void
  markIdle: () => void
  /** U8：park 轮询开始 → 终端视图提示（按 poll_after 间隔轮询中） */
  noteParkPolling: (park: { parkId: string; pollAfterSec: number }) => void
  /** U8：park 终态回灌 → 用最终结果刷新终端视图（completed=结果，failed=失败原因） */
  applyParkResult: (data: Record<string, unknown>) => void
  /** U8：轮询自身失败（404/超限/网络）→ 终端视图诚实报错 */
  applyParkFailure: (reason: string) => void
  open: () => void
  close: () => void
  toggleMinimized: () => void
  clear: () => void
}

let _sharedPanel: ComputerPanelApi | null = null

// 测试环境清理钩子（可选注入；生产无感知）
export function resetComputerPanelForTest(): void {
  _sharedPanel = null
}

export function isComputerTool(name: string): boolean {
  if (!name) return false
  return COMPUTER_TOOL_PREFIXES.some((p) => name.startsWith(p))
}

export function describeComputerAction(tool: string, params: Record<string, unknown> = {}): string {
  const p = params || {}
  const ellipsize = (s: string, max: number) => `${s.slice(0, max)}${s.length > max ? '…' : ''}`
  switch (tool) {
    case 'computer_screenshot':
      return i18n.global.t('ui.actScreenshot')
    case 'computer_click':
      return i18n.global.t('ui.actClick', { x: p.x ?? '?', y: p.y ?? '?' })
    case 'computer_type':
      return i18n.global.t('ui.actType', { text: ellipsize(String(p.text ?? ''), 30) })
    case 'computer_scroll':
      return i18n.global.t('ui.actScroll')
    case 'computer_shell':
      return i18n.global.t('ui.actShell', { cmd: ellipsize(String(p.command ?? ''), 60) })
    case 'browser_navigate':
      return i18n.global.t('ui.actNavigate', { url: String(p.url ?? '') })
    case 'browser_click':
      return i18n.global.t('ui.actBrowserClick', { sel: String(p.selector ?? p.text ?? '') })
    case 'browser_type':
      return i18n.global.t('ui.actBrowserType', { sel: String(p.selector ?? '?') })
    case 'browser_screenshot':
      return i18n.global.t('ui.actBrowserScreenshot')
    case 'browser_extract_text':
      return i18n.global.t('ui.actExtractText')
    case 'browser_dom_snapshot':
      return i18n.global.t('computerPanel.actBrowserDomSnapshot')
    case 'browser_dom_read':
      return i18n.global.t('computerPanel.actBrowserDomRead')
    case 'browser_click_role':
      return i18n.global.t('computerPanel.actBrowserClickRole', {
        role: String(p.role ?? '?'),
        name: String(p.name ?? ''),
      })
    case 'browser_fill_role':
      return i18n.global.t('computerPanel.actBrowserFillRole', {
        role: String(p.role ?? '?'),
        name: String(p.name ?? ''),
      })
    case 'browser_click_ref':
      return i18n.global.t('computerPanel.actBrowserClickRef', { ref: String(p.ref ?? '?') })
    case 'browser_fill_ref':
      return i18n.global.t('computerPanel.actBrowserFillRef', { ref: String(p.ref ?? '?') })
    case 'browser_tab_open':
      return i18n.global.t('computerPanel.actBrowserTabOpen', { url: String(p.url ?? '') })
    case 'browser_tab_list':
      return i18n.global.t('computerPanel.actBrowserTabList')
    case 'browser_tab_switch':
      return i18n.global.t('computerPanel.actBrowserTabSwitch', { id: String(p.target_id ?? '?') })
    case 'browser_tab_close':
      return i18n.global.t('computerPanel.actBrowserTabClose', { id: String(p.target_id ?? '?') })
    case 'browser_eval':
      return i18n.global.t('computerPanel.actBrowserEval', {
        script: ellipsize(String(p.script ?? ''), 40),
      })
    case 'browser_back':
      return i18n.global.t('computerPanel.actBrowserBack')
    case 'browser_forward':
      return i18n.global.t('computerPanel.actBrowserForward')
    case 'browser_reload':
      return i18n.global.t('computerPanel.actBrowserReload')
    case 'browser_wait': {
      const cond = String(p.selector ?? p.state ?? (p.ms != null ? `${p.ms}ms` : '?'))
      return i18n.global.t('computerPanel.actBrowserWait', { cond })
    }
    case 'browser_scroll':
      return i18n.global.t('computerPanel.actBrowserScroll', { x: p.scroll_x ?? 0, y: p.scroll_y ?? 0 })
    case 'browser_press':
      return i18n.global.t('computerPanel.actBrowserPress', { key: String(p.key ?? '?') })
    case 'browser_hover':
      return i18n.global.t('computerPanel.actBrowserHover', {
        role: String(p.role ?? '?'),
        name: String(p.name ?? ''),
      })
    case 'browser_select':
      return i18n.global.t('computerPanel.actBrowserSelect', {
        role: String(p.role ?? '?'),
        values: String((p.values as string[] | undefined)?.join(',') ?? ''),
      })
    case 'browser_check':
      return i18n.global.t(
        p.checked ? 'computerPanel.actBrowserCheck' : 'computerPanel.actBrowserUncheck',
        { role: String(p.role ?? '?'), name: String(p.name ?? '') },
      )
    case 'browser_cookies':
      return i18n.global.t('computerPanel.actBrowserCookies', { action: String(p.action ?? 'get') })
    case 'browser_storage':
      return i18n.global.t('computerPanel.actBrowserStorage', {
        kind: String(p.kind ?? 'local'),
        action: String(p.action ?? 'get'),
      })
    case 'browser_console':
      return i18n.global.t('computerPanel.actBrowserConsole')
    case 'browser_download':
      return i18n.global.t('computerPanel.actBrowserDownload', { url: String(p.url ?? '') })
    case 'browser_pdf':
      return i18n.global.t('computerPanel.actBrowserPdf')
    case 'browser_drag':
      return i18n.global.t('computerPanel.actBrowserDrag', {
        source: String(p.source_role ?? '?'),
        target: String(p.target_role ?? '?'),
      })
    case 'browser_upload':
      return i18n.global.t('computerPanel.actBrowserUpload', {
        n: (p.paths as unknown[] | undefined)?.length ?? 0,
      })
    case 'computer_dom_snapshot':
      return i18n.global.t('computerPanel.actDesktopSnapshot')
    case 'computer_click_element':
      return i18n.global.t('computerPanel.actClickElement', {
        target: String(p.runtime_id ?? p.index ?? '?'),
      })
    case 'computer_set_value':
      return i18n.global.t('computerPanel.actSetValue', {
        text: ellipsize(String(p.value ?? ''), 30),
      })
    case 'computer_som_snapshot':
      return i18n.global.t('computerPanel.actSomSnapshot')
    case 'computer_click_mark':
      return i18n.global.t('computerPanel.actClickMark', { id: String(p.index ?? '?') })
    case 'computer_ssh_exec':
      return i18n.global.t('computerPanel.actSsh', {
        host: String(p.host ?? ''),
        cmd: ellipsize(String(p.command ?? ''), 60),
      })
    case 'computer_list_windows':
      return i18n.global.t('computerPanel.actListWindows')
    case 'computer_key':
      return i18n.global.t('computerPanel.actKey', { key: String(p.key ?? '?') })
    case 'computer_paste':
      return i18n.global.t('computerPanel.actPaste', { text: ellipsize(String(p.text ?? ''), 30) })
    case 'computer_drag':
      return i18n.global.t('computerPanel.actDrag', {
        sx: p.start_x ?? '?',
        sy: p.start_y ?? '?',
        ex: p.end_x ?? '?',
        ey: p.end_y ?? '?',
      })
    case 'computer_wait_surface':
      return i18n.global.t('computerPanel.actWaitSurface', { kind: String(p.kind ?? 'any') })
    case 'computer_wait_element':
      return i18n.global.t('computerPanel.actWaitElement', {
        role: String(p.role ?? '*'),
        name: String(p.name ?? '—'),
      })
    case 'computer_read_text':
      return i18n.global.t('computerPanel.actReadText')
    case 'computer_find_element':
      return i18n.global.t('computerPanel.actFindElement', {
        text: ellipsize(String(p.text ?? ''), 30),
      })
    case 'computer_click_text':
      return i18n.global.t('computerPanel.actClickText', {
        text: ellipsize(String(p.text ?? ''), 30),
      })
    case 'computer_wait_text':
      return i18n.global.t('computerPanel.actWaitText', {
        text: ellipsize(String(p.text ?? ''), 30),
      })
    case 'computer_assert_text_present':
      return i18n.global.t('computerPanel.actAssertText', {
        text: ellipsize(String(p.text ?? ''), 30),
      })
    case 'computer_verify':
      return i18n.global.t('computerPanel.actVerify', {
        n: Array.isArray(p.conditions) ? p.conditions.length : 0,
      })
    case 'computer_retry_alternative':
      return i18n.global.t('computerPanel.actRetryAlternative', {
        n: Array.isArray(p.attempts) ? p.attempts.length : 0,
      })
    case 'computer_history':
      return i18n.global.t('computerPanel.actHistory')
    case 'computer_failure_memory':
      return i18n.global.t('computerPanel.actFailureMemory')
    case 'computer_remote_open':
    case 'computer_remote_list':
    case 'computer_remote_select':
    case 'computer_remote_clear':
    case 'computer_remote_close':
      return i18n.global.t('computerPanel.actRemoteSession', {
        action: tool.replace('computer_remote_', ''),
        id: String(p.session_id ?? '') || '—',
      })
    case 'computer_record_workflow':
      return i18n.global.t('computerPanel.actRecordWorkflow', {
        action: String(p.action ?? '?'),
      })
    default:
      return tool
  }
}

let entrySeq = 0

/** R1-2/T-01 ActionResult 契约落到条目展示字段的形状 */
interface ActionResultFields {
  route?: string
  effect?: string
  refusalCode?: string
  retry?: string
  delivery?: string
  evidence?: string[]
  escalation?: Record<string, string>
}

/** R2-5/T-01 ActionResult 契约字段抽取（payload.action_result → 条目展示字段）
 *
 * `delivery`/`evidence`/`escalation` 后端一直在产出并整体透传，此前只抽三键
 * 等于把"走哪条通道、有没有碰用户桌面、为何跳到下一级"在 dock 上抹掉了——
 * 无抢占这件事本来就该在这儿被看见。
 */
function extractActionResult(payload: Record<string, any>): ActionResultFields | undefined {
  const ar = payload.action_result
  if (!ar || typeof ar !== 'object') return undefined
  const out: ActionResultFields = {}
  if (typeof ar.route === 'string') out.route = ar.route
  if (typeof ar.effect === 'string') out.effect = ar.effect
  if (typeof ar.refusal_code === 'string') out.refusalCode = ar.refusal_code
  if (typeof ar.retry === 'string') out.retry = ar.retry
  if (typeof ar.delivery === 'string') out.delivery = ar.delivery
  if (Array.isArray(ar.evidence)) {
    out.evidence = ar.evidence.filter((kind: unknown) => typeof kind === 'string')
  }
  if (ar.escalation && typeof ar.escalation === 'object' && !Array.isArray(ar.escalation)) {
    out.escalation = ar.escalation as Record<string, string>
  }
  const hasAny =
    out.route || out.effect || out.refusalCode || out.retry || out.delivery || out.evidence || out.escalation
  return hasAny ? out : undefined
}

/** 增强①：重试建议 → 徽标提示（技术码形态，与 route/effect 同风格） */
const RETRY_HINTS: Record<string, string> = {
  reobserve: '↻reobserve',
  retry: '↻retry',
  never: '⛔never',
}

/** AD 批：payload.snapshot_meta（snake_case）→ 条目展示形状（camelCase），无则 undefined */
function extractSnapshotMeta(payload: Record<string, any>): ComputerSnapshotMeta | undefined {
  const m = payload.snapshot_meta
  if (!m || typeof m !== 'object') return undefined
  const drilled = m.drilled_from
  const meta: ComputerSnapshotMeta = {
    truncated: m.truncated === true,
    depthTruncated: m.depth_truncated === true,
    skeleton: m.skeleton === true,
    subtreeTruncatedCount: typeof m.subtree_truncated_count === 'number' ? m.subtree_truncated_count : 0,
  }
  if (typeof m.observed_max_depth === 'number') meta.observedMaxDepth = m.observed_max_depth
  if (typeof m.omitted_count === 'number') meta.omittedCount = m.omitted_count
  if (drilled && typeof drilled === 'object') {
    if (typeof drilled.index === 'number') meta.drilledFromIndex = drilled.index
    if (typeof drilled.runtime_id === 'string') meta.drilledFromRuntimeId = drilled.runtime_id
  }
  return meta
}

/** AD 批：快照质量 → 一行可读摘要（只拼存在的维度；全无则空串） */
export function snapshotMetaText(meta: ComputerSnapshotMeta): string {
  const parts: string[] = []
  if (meta.depthTruncated) {
    parts.push(i18n.global.t('computerPanel.snapDepthCut', { depth: meta.observedMaxDepth ?? '?' }))
  }
  if (meta.omittedCount != null) {
    parts.push(i18n.global.t('computerPanel.snapSkeletonFold', { n: meta.omittedCount }))
  }
  if (meta.drilledFromIndex != null || meta.drilledFromRuntimeId) {
    parts.push(
      i18n.global.t('computerPanel.snapDrilledFrom', {
        target: meta.drilledFromIndex ?? meta.drilledFromRuntimeId,
      }),
    )
  }
  if (meta.subtreeTruncatedCount > 0) {
    parts.push(i18n.global.t('computerPanel.snapSubtreeCut', { n: meta.subtreeTruncatedCount }))
  }
  return parts.join(' · ')
}

function retryHint(retry?: string): string {
  if (!retry) return ''
  return RETRY_HINTS[retry] ?? `↻${retry}`
}

/** T-01 投递事实徽标文本：一行呈现"走了哪条通道 / 有没有碰真实输入设备 / 是否被验证"。
 *
 * 无抢占不是口号——`delivery=foreground` 就意味着动了用户的光标键盘，
 * `evidence` 为空则代表"投递了但没验证手段"。这一行是该事实在 dock 上唯一可被证伪处。
 * 增强①：`retry` 建议随行（reobserve=先重观察 / never=不可重试 / retry=可重试）。
 */
export function actionBadgeText(
  entry: Pick<
    ComputerActionEntry,
    | 'route'
    | 'delivery'
    | 'effect'
    | 'refusalCode'
    | 'retry'
    | 'evidence'
    | 'escalation'
    | 'cached'
    | 'sideEffectPossible'
  >,
): string {
  // A1/A2（加固批）：副作用警示与缓存命中位——技术码风格与 route/effect 同源，
  // 不进语言面（RETRY_HINTS 先例）
  const extra: string[] = []
  if (entry.cached === true) extra.push('⟲cached')
  if (entry.sideEffectPossible === true) extra.push('⚠side-effect?')
  const hint = retryHint(entry.retry)
  if (entry.effect === 'refused') {
    const code = entry.refusalCode ?? ''
    const to = entry.escalation?.target
    const base = to ? (code ? `${code}→${to}` : `→${to}`) : code
    const parts = [...extra, base].filter(Boolean)
    const merged = parts.join(' ')
    return hint ? (merged ? `${merged} ${hint}` : hint) : merged
  }
  const head = [entry.route, entry.delivery, entry.effect, ...extra]
    .filter((part): part is string => !!part)
    .join('·')
  const parts = [head, hint].filter((part): part is string => !!part)
  if (!parts.length) return ''
  const text = parts.join(' ')
  return entry.evidence && entry.evidence.length > 0 ? `${text} ✓` : text
}

function finiteNumber(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined
}

const MAX_OVERLAY_MARKS = 32
const MAX_OVERLAY_NOTES = 32
const MAX_OVERLAY_LABEL_CHARS = 120
const MAX_OVERLAY_NOTE_CHARS = 280
const MAX_OVERLAY_NOTE_ID_CHARS = 64
const MAX_OVERLAY_SUMMARY_CHARS = 400
const OVERLAY_COLOR_RE = /^#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3}(?:[0-9a-fA-F]{2})?)?$/

/** B5/R3：解析后端 payload.overlay（四形状标记 + notes + revision + 摘要）；
 * 非法标记/注记丢弃，字段按后端同源上限截断，摘要保留作退化文本。 */
export function parseOverlayPayload(raw: unknown): ComputerOverlayState | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined
  const payload = raw as Record<string, unknown>
  const rawMarks = Array.isArray(payload.marks) ? payload.marks.slice(0, MAX_OVERLAY_MARKS) : []
  const marks: ComputerOverlayMark[] = []
  for (const item of rawMarks) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) continue
    const m = item as Record<string, unknown>
    const shape = String(m.shape || '')
    const label =
      typeof m.label === 'string' && m.label ? m.label.slice(0, MAX_OVERLAY_LABEL_CHARS) : undefined
    if (shape === 'point') {
      const x = finiteNumber(m.x)
      const y = finiteNumber(m.y)
      if (x === undefined || y === undefined) continue
      marks.push({ shape, x, y, ...(label ? { label } : {}) })
    } else if (shape === 'box') {
      const x = finiteNumber(m.x)
      const y = finiteNumber(m.y)
      const width = finiteNumber(m.width)
      const height = finiteNumber(m.height)
      if (x === undefined || y === undefined || width === undefined || height === undefined) continue
      if (width <= 0 || height <= 0) continue
      marks.push({ shape, x, y, width, height, ...(label ? { label } : {}) })
    } else if (shape === 'circle') {
      const x = finiteNumber(m.x)
      const y = finiteNumber(m.y)
      const radius = finiteNumber(m.radius)
      if (x === undefined || y === undefined || radius === undefined || radius <= 0) continue
      marks.push({ shape, x, y, radius, ...(label ? { label } : {}) })
    } else if (shape === 'arrow') {
      const from_x = finiteNumber(m.from_x)
      const from_y = finiteNumber(m.from_y)
      const to_x = finiteNumber(m.to_x)
      const to_y = finiteNumber(m.to_y)
      if (from_x === undefined || from_y === undefined || to_x === undefined || to_y === undefined) continue
      marks.push({ shape, from_x, from_y, to_x, to_y, ...(label ? { label } : {}) })
    }
  }
  const hasNotesField = Array.isArray(payload.notes)
  const notes: ComputerOverlayNote[] = []
  if (hasNotesField) {
    for (const item of (payload.notes as unknown[]).slice(0, MAX_OVERLAY_NOTES)) {
      if (!item || typeof item !== 'object' || Array.isArray(item)) continue
      const n = item as Record<string, unknown>
      const rawText = typeof n.text === 'string' ? n.text.trim() : ''
      if (!rawText) continue
      const note: ComputerOverlayNote = { text: rawText.slice(0, MAX_OVERLAY_NOTE_CHARS) }
      const x = finiteNumber(n.x)
      const y = finiteNumber(n.y)
      if (x !== undefined) note.x = x
      if (y !== undefined) note.y = y
      const color = typeof n.color === 'string' ? n.color.trim() : ''
      if (color && OVERLAY_COLOR_RE.test(color)) note.color = color
      if (typeof n.ttlMs === 'number' && Number.isFinite(n.ttlMs) && n.ttlMs >= 0) {
        note.ttlMs = Math.floor(n.ttlMs)
      }
      const id = typeof n.id === 'string' ? n.id.trim() : ''
      if (id) note.id = id.slice(0, MAX_OVERLAY_NOTE_ID_CHARS)
      notes.push(note)
    }
  }
  const summary =
    typeof payload.summary === 'string' ? payload.summary.slice(0, MAX_OVERLAY_SUMMARY_CHARS) : ''
  const revision =
    typeof payload.revision === 'number' &&
    Number.isFinite(payload.revision) &&
    payload.revision >= 0
      ? Math.floor(payload.revision)
      : undefined
  const coordinate_space =
    typeof payload.coordinate_space === 'string' && payload.coordinate_space.trim()
      ? payload.coordinate_space.trim().slice(0, 32)
      : undefined
  const hasStructured = hasNotesField || revision !== undefined || coordinate_space !== undefined
  if (!marks.length && !notes.length && !summary && !hasStructured) return undefined
  const state: ComputerOverlayState = { marks, summary }
  if (hasNotesField) state.notes = notes
  if (revision !== undefined) state.revision = revision
  if (coordinate_space !== undefined) state.coordinate_space = coordinate_space
  return state
}

/** F5（加固批）：面板截图内存预算——最近 N 条保留 data URL，更早的释放引用 */
const SCREENSHOT_BUDGET = 3

export function createComputerPanel(maxActions = 50): ComputerPanelApi {
  const state = reactive<ComputerPanelState>({
    open: false,
    minimized: false,
    busy: false,
    paused: false,
    controller: '',    // '' = agent 控制
    realtimeActive: false,
    actions: [],
    view: 'desktop',
    terminalTranscript: '',
  })
  /** R3 覆盖层 revision 单调游标（-1 = 尚未见过实时覆盖层状态） */
  let overlayRevision = -1
  /** note TTL 到期时间表（key → expiresAt ms；与后端 OverlayBoard purge 同语义） */
  let overlayExpiryByKey = new Map<string, number>()
  let overlayTtlTimer: ReturnType<typeof setTimeout> | undefined

  function overlayNoteTtlKey(note: ComputerOverlayNote): string {
    return note.id ? `id:${note.id}` : `text:${note.text}|${note.x ?? ''}|${note.y ?? ''}`
  }

  function clearOverlayTtl(): void {
    if (overlayTtlTimer !== undefined && typeof clearTimeout === 'function') {
      clearTimeout(overlayTtlTimer)
    }
    overlayTtlTimer = undefined
    overlayExpiryByKey = new Map()
  }

  /** 本地 TTL 到期后从摘要退化文本中剔除已过期 note 片段，避免清除后文本残留 */
  function dropExpiredNoteSummary(summary: string, expired: ComputerOverlayNote[]): string {
    if (!summary || !expired.length) return summary
    const kept = summary.split('；').filter((part) => {
      const trimmed = part.trim()
      if (!trimmed.startsWith('注记「')) return true
      return !expired.some((note) => trimmed === `注记「${note.text}」` || trimmed.includes(note.text))
    })
    return kept.join('；').slice(0, MAX_OVERLAY_SUMMARY_CHARS)
  }

  function pruneExpiredOverlayNotes(): void {
    const current = state.latestOverlay
    if (!current) {
      clearOverlayTtl()
      return
    }
    const notes = current.notes ?? []
    if (!notes.length) {
      scheduleOverlayTtl()
      return
    }
    const now = Date.now()
    const living: ComputerOverlayNote[] = []
    const expired: ComputerOverlayNote[] = []
    for (const note of notes) {
      const ttl = note.ttlMs
      if (typeof ttl !== 'number' || !Number.isFinite(ttl) || ttl <= 0) {
        living.push(note)
        continue
      }
      const key = overlayNoteTtlKey(note)
      const expiresAt = overlayExpiryByKey.get(key)
      if (expiresAt !== undefined && now >= expiresAt) {
        expired.push(note)
        overlayExpiryByKey.delete(key)
      } else {
        living.push(note)
      }
    }
    if (expired.length) {
      const nextSummary = dropExpiredNoteSummary(current.summary, expired)
      if (!current.marks.length && !living.length && !nextSummary) {
        state.latestOverlay = undefined
      } else {
        state.latestOverlay = { ...current, notes: living, summary: nextSummary }
      }
    }
    scheduleOverlayTtl()
  }

  function scheduleOverlayTtl(): void {
    if (overlayTtlTimer !== undefined && typeof clearTimeout === 'function') {
      clearTimeout(overlayTtlTimer)
    }
    overlayTtlTimer = undefined
    if (typeof setTimeout !== 'function') return
    const notes = state.latestOverlay?.notes ?? []
    let earliest = Infinity
    for (const note of notes) {
      const ttl = note.ttlMs
      if (typeof ttl !== 'number' || !Number.isFinite(ttl) || ttl <= 0) continue
      const expiresAt = overlayExpiryByKey.get(overlayNoteTtlKey(note))
      if (expiresAt !== undefined && expiresAt < earliest) earliest = expiresAt
    }
    if (!Number.isFinite(earliest)) return
    const delay = Math.max(0, Math.min(earliest - Date.now(), 2147483647))
    overlayTtlTimer = setTimeout(() => {
      overlayTtlTimer = undefined
      pruneExpiredOverlayNotes()
    }, delay)
  }

  function trackOverlayExpiries(overlay: ComputerOverlayState): void {
    const now = Date.now()
    const next = new Map<string, number>()
    for (const note of overlay.notes ?? []) {
      const ttl = note.ttlMs
      if (typeof ttl !== 'number' || !Number.isFinite(ttl) || ttl <= 0) continue
      const key = overlayNoteTtlKey(note)
      const prior = overlayExpiryByKey.get(key)
      next.set(key, prior !== undefined && prior > now ? prior : now + ttl)
    }
    overlayExpiryByKey = next
  }

  /** 应用覆盖层状态：带 revision 时按单调递增消费（旧/重复 revision 丢弃）；
   * 空快照（clear/clear_all）清空 latestOverlay；notes TTL 到期后本地剔除。 */
  function applyOverlayState(overlay: ComputerOverlayState): boolean {
    if (typeof overlay.revision === 'number') {
      if (overlay.revision <= overlayRevision) return false
      overlayRevision = overlay.revision
    }
    const noteCount = overlay.notes?.length ?? 0
    if (!overlay.marks.length && !noteCount && !overlay.summary) {
      state.latestOverlay = undefined
      clearOverlayTtl()
      return true
    }
    trackOverlayExpiries(overlay)
    state.latestOverlay = overlay
    scheduleOverlayTtl()
    return true
  }

  /** R3：实时覆盖层帧（tool=realtime, kind=overlay）——状态事件，不进普通动作日志行 */
  function handleRealtimeOverlayFrame(payload: Record<string, any>): void {
    const nested = payload.overlay
    const rawOverlay =
      nested && typeof nested === 'object' && !Array.isArray(nested)
        ? nested
        : {
            marks: payload.marks,
            notes: payload.notes,
            summary: payload.summary,
            revision: payload.revision,
            coordinate_space: payload.coordinate_space,
          }
    const overlay = parseOverlayPayload(rawOverlay)
    if (!overlay) return
    const applied = applyOverlayState(overlay)
    if (applied && (overlay.marks.length > 0 || (overlay.notes?.length ?? 0) > 0)) {
      state.open = true
      openComputerDockTab()
    }
  }

  /** 处理 WS computer_action 事件 payload */
  function handleComputerAction(payload: Record<string, any> | undefined | null): void {
    if (!payload || typeof payload !== 'object') return
    const tool = String(payload.tool || '')
    if (!tool) return
    // C1-2（加固批）：desktop_control 是状态事件非动作——驱动 paused/controller
    // 状态（computer_action 动作帧也随行这两键），不进操作日志
    if (typeof payload.paused === 'boolean') state.paused = payload.paused
    if (typeof payload.controller === 'string') state.controller = payload.controller
    if (tool === 'realtime' && payload.kind === 'status') {
      const rtState = String(payload.state || '').toLowerCase()
      if (rtState) {
        state.realtimeActive =
          rtState === 'active' || rtState === 'paused' || rtState === 'connecting'
      }
    }
    if (tool === 'desktop_control') return
    if (tool === 'realtime' && payload.kind === 'overlay') {
      handleRealtimeOverlayFrame(payload)
      return
    }

    const b64 = typeof payload.screenshot === 'string' && payload.screenshot ? payload.screenshot : undefined
    const params = (payload.params && typeof payload.params === 'object' ? payload.params : {}) as Record<
      string,
      unknown
    >
    const actionResult = extractActionResult(payload)
    const snapshotMeta = extractSnapshotMeta(payload)
    const overlay = parseOverlayPayload(payload.overlay)
    // 增强③：窗口清单（computer_list_windows 载荷）吸收进条目与面板状态
    const windows = Array.isArray(payload.windows)
      ? (payload.windows as ComputerWindowRow[]).filter((w) => w && typeof w === 'object')
      : undefined
    const term =
      payload.terminal && typeof payload.terminal === 'object'
        ? (payload.terminal as { command?: string; stdout?: string; stderr?: string; host?: string; exit?: number })
        : undefined

    // R0-3/R2-5 刷新事件：不新开日志行，把操作后画面补到最近一条同工具动作上
    if (payload.refreshed === true) {
      const last = [...state.actions].reverse().find((e) => e.tool === tool)
      if (b64) {
        const dataUrl = `data:image/png;base64,${b64}`
        if (last) last.screenshot = dataUrl
        state.latestScreenshot = dataUrl
        state.latestOverlay = undefined
        clearOverlayTtl()
      }
      state.busy = false
      return
    }

    entrySeq += 1
    const entry: ComputerActionEntry = {
      id: `${Date.now()}-${entrySeq}`,
      tool,
      kind: tool.startsWith('browser_') ? 'browser' : 'desktop',
      summary: String(payload.summary || describeComputerAction(tool, params)),
      success: payload.success !== false,
      error: payload.error ? String(payload.error) : undefined,
      timestamp: String(payload.timestamp || new Date().toISOString()),
      screenshot: b64 ? `data:image/png;base64,${b64}` : undefined,
      url: payload.url ? String(payload.url) : undefined,
      terminal: term
        ? { command: String(term.command ?? ''), stdout: String(term.stdout ?? ''), stderr: String(term.stderr ?? ''), host: term.host ? String(term.host) : undefined, exit: typeof term.exit === 'number' ? term.exit : undefined }
        : undefined,
      ...(windows && windows.length ? { windows } : {}),
      ...(snapshotMeta ? { snapshotMeta } : {}),
      ...(overlay ? { overlay } : {}),
      ...(actionResult ?? {}),
      // A1/A2（加固批）：SSH 相位化载荷顶层新键（不在 action_result 内）——
      // side_effect_possible 声明了就带值（false 也是"确认无副作用"的事实），
      // 缺位（undefined）=载荷未声明，徽标不渲染
      ...(payload.cached === true ? { cached: true } : {}),
      ...(typeof payload.side_effect_possible === 'boolean'
        ? { sideEffectPossible: payload.side_effect_possible }
        : {}),
    }

    state.actions.push(entry)
    if (state.actions.length > maxActions) {
      state.actions.splice(0, state.actions.length - maxActions)
    }
    // F5（加固批）：截图内存预算——日志行保留，但只留最近 3 条的画面引用；
    // 旧条目的 data URL（全尺寸图，E1-0 降档后仍数百 KB）由 GC 回收，
    // 防长任务下面板持有几十张图的内存积累。
    const shotBudgetStart = state.actions.length - SCREENSHOT_BUDGET
    if (shotBudgetStart > 0) {
      for (let i = 0; i < shotBudgetStart; i++) {
        if (state.actions[i].screenshot) state.actions[i].screenshot = undefined
      }
    }
    if (entry.screenshot) {
      state.latestScreenshot = entry.screenshot
      if (!overlay) {
        state.latestOverlay = undefined
        clearOverlayTtl()
      }
    }
    if (overlay) applyOverlayState(overlay)
    if (entry.url) state.browserUrl = entry.url
    // 增强③：窗口清单刷新面板状态（表格视图数据源）
    if (entry.windows && entry.windows.length) state.latestWindows = entry.windows
    // 终端视图：SSH/shell 命令到达 → 累积转录并切到终端视口；截图动作切回桌面
    if (entry.terminal) {
      appendTerminal(entry.terminal)
    } else if (entry.screenshot) {
      state.view = 'desktop'
    }
    // R2-5 agent 点击位置标记（截图像素坐标）
    if (tool === 'computer_click' && entry.success && typeof params.x === 'number' && typeof params.y === 'number') {
      state.clickMarker = { x: params.x, y: params.y, ts: Date.now() }
      scheduleMarkerClear()
    }
    state.busy = false
    // 自动分屏：Agent 操作电脑时自动展开。
    // 2026-09-08 dock 收编：开屏统一走 rightDock（computer tab），state.open
    // 保留为兼容位（组件挂载已迁入 dock，不再由它驱动 v-if）。
    state.open = true
    openComputerDockTab()
  }

  /** R2-5 标记 2s 后自动淡出（测试环境无计时器依赖问题） */
  function scheduleMarkerClear(): void {
    const ts = state.clickMarker?.ts
    if (typeof setTimeout !== 'function') return
    setTimeout(() => {
      if (state.clickMarker?.ts === ts) state.clickMarker = undefined
    }, 2000)
  }

  /** 终端转录追加（$ 命令头 + stdout/stderr + 非 0 exit），并切到终端视口 */
  function appendTerminal(t: { command: string; stdout: string; stderr: string; host?: string; exit?: number }): void {
    const head = t.host ? `$ [${t.host}] ${t.command}` : `$ ${t.command}`
    state.terminalTranscript += (state.terminalTranscript ? '\n' : '') + head
    if (t.stdout) state.terminalTranscript += '\n' + t.stdout.replace(/\n+$/, '')
    if (t.stderr) state.terminalTranscript += '\n' + t.stderr.replace(/\n+$/, '')
    if (typeof t.exit === 'number' && t.exit !== 0) state.terminalTranscript += `\n[exit ${t.exit}]`
    state.view = 'terminal'
  }

  /** U8：park 轮询开始 → 终端视图提示一行（不打断既有转录） */
  function noteParkPolling(park: { parkId: string; pollAfterSec: number }): void {
    state.terminalTranscript +=
      (state.terminalTranscript ? '\n' : '') +
      i18n.global.t('computerPanel.parkPolling', { seconds: park.pollAfterSec }) +
      ` [${park.parkId}]`
    state.view = 'terminal'
    state.busy = true
  }

  /** U8：park 终态回灌 → 用最终结果刷新终端视图 */
  function applyParkResult(data: Record<string, unknown>): void {
    if (data.status === 'failed') {
      const reason = String(data.error || '')
      state.terminalTranscript +=
        (state.terminalTranscript ? '\n' : '') +
        `[park] ${i18n.global.t('computerPanel.parkFailed', { error: reason })}`
      state.view = 'terminal'
      state.busy = false
      return
    }
    const result = (data.result && typeof data.result === 'object' ? data.result : {}) as Record<string, unknown>
    appendTerminal({
      command: String(result.command ?? ''),
      stdout: String(result.stdout ?? ''),
      stderr: String(result.stderr ?? ''),
      host: result.host ? String(result.host) : undefined,
      exit: typeof result.returncode === 'number' ? result.returncode : undefined,
    })
    state.terminalTranscript += `\n[park] ${i18n.global.t('computerPanel.parkDone')}`
    state.busy = false
  }

  /** U8：轮询自身失败（404/超限/网络）→ 终端视图诚实报错 */
  function applyParkFailure(reason: string): void {
    state.terminalTranscript +=
      (state.terminalTranscript ? '\n' : '') +
      `[park] ${i18n.global.t('computerPanel.parkTimeout')}` +
      (reason ? ` (${reason})` : '')
    state.view = 'terminal'
    state.busy = false
  }

  /** 打开 dock 的 computer tab（延迟导入防循环依赖：rightDock 不依赖本模块） */
  function openComputerDockTab(): void {
    void import('@/stores/rightDock').then(({ useRightDockStore }) => {
      useRightDockStore().openComputer()
    })
  }

  /** SSE 兜底：看到电脑类工具调用即开屏并置忙碌 */
  function handleToolCall(toolName: string): void {
    if (!isComputerTool(toolName)) return
    state.open = true
    state.busy = true
    openComputerDockTab()
  }

  function markIdle(): void {
    state.busy = false
  }

  function open(): void {
    state.open = true
  }

  function close(): void {
    state.open = false
  }

  function toggleMinimized(): void {
    state.minimized = !state.minimized
  }

  /** §4.7 F-23：切会话/切 Agent 整面回收（控制态也不得跨会话残留）。 */
  function clear(): void {
    state.actions.splice(0)
    state.latestScreenshot = undefined
    state.browserUrl = undefined
    state.clickMarker = undefined
    state.terminalTranscript = ''
    state.view = 'desktop'
    state.latestWindows = undefined
    state.latestOverlay = undefined
    overlayRevision = -1
    clearOverlayTtl()
    state.paused = false
    state.controller = ''
    state.realtimeActive = false
    state.busy = false
    state.minimized = false
    state.open = false
  }

  return (_sharedPanel = {
    state,
    handleComputerAction,
    handleToolCall,
    markIdle,
    noteParkPolling,
    applyParkResult,
    applyParkFailure,
    open,
    close,
    toggleMinimized,
    clear,
  })
}

/**
 * 共享实例入口：ChatPage 与 dock ComputerTab 调用同一单例
 * （WS/SSE 处理器写入的状态必须与 dock 面板读到的状态一致）。
 */
export function useComputerPanel(): ComputerPanelApi {
  if (!_sharedPanel) createComputerPanel()
  return _sharedPanel!
}
