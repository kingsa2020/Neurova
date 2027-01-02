<script setup lang="ts">
/**
 * 电脑操作分屏面板
 *
 * Agent 调用 computer_* 与 browser_* 工具时由聊天页自动展开：
 * 上半部分实时显示操作截图（WS computer_action 事件推送），
 * 下方为动作日志；同时保留手动控制（点击截图/导航/Shell），
 * 复用"电脑操控"页同款 REST 接口。
 */
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import UiIcon from '@/components/UiIcon.vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import {
  actionBadgeText,
  createDoubleEscapeDetector,
  snapshotMetaText,
  useComputerPanel,
} from '@/composables/useComputerPanel'
import type { ComputerOverlayNote } from '@/composables/useComputerPanel'
import {
  screenshot as apiScreenshot,
  click as apiClick,
  navigate as apiNavigate,
  shell as apiShell,
  desktopPause,
  desktopResume,
  desktopTakeover,
  desktopRelease,
  desktopRealtimeStop,
} from '@/api/modules/computer'

const props = defineProps<{
  agentId?: string
  /** C1-2（加固批）：当前会话 id——暂停/接管按钮的目标对象 */
  sessionId?: string | null
}>()

// 审计 2026-11-18 D 组：state 原先经 props 传入又被本组件改写（模板与脚
// 本各多处），vue/no-mutating-props 正确拦截了这一反模式——改为直接取用
// useComputerPanel 共享单例，单向数据流语义恢复。
const { state } = useComputerPanel()

// C1-2：控制权动作回调（paused/controller 状态由 desktop_control 帧回填）
const controlBusy = ref(false)

async function runControl(fn: (sid: string) => Promise<unknown>): Promise<void> {
  if (!props.sessionId || controlBusy.value) return
  controlBusy.value = true
  try {
    await fn(props.sessionId)
  } catch {
    // 控制权动作失败静默（后端 403/409 已有结构化语义；面板以状态帧为准）
  } finally {
    controlBusy.value = false
  }
}

/** R3：双击 Esc = Stop——阻断 Agent 桌面变更（desktopPause）；实时会话活动时一并停流
 *  （desktopRealtimeStop）。恢复走既有 ▶（desktopResume）/ 交还（desktopRelease）。 */
async function stopFromDoubleEscape(): Promise<void> {
  const sessionId = props.sessionId
  if (!sessionId || controlBusy.value) return
  const tasks: Array<(sid: string) => Promise<unknown>> = []
  if (state.realtimeActive) tasks.push(desktopRealtimeStop)
  if (!state.paused) tasks.push(desktopPause)
  if (!tasks.length) return
  controlBusy.value = true
  try {
    await Promise.allSettled(tasks.map((fn) => fn(sessionId)))
  } finally {
    controlBusy.value = false
  }
}

const escapeDetector = createDoubleEscapeDetector()

function onWindowKeydown(e: KeyboardEvent): void {
  if (escapeDetector.onKeydown(e, Date.now())) {
    void stopFromDoubleEscape()
  }
}

onMounted(() => {
  if (typeof window !== 'undefined') window.addEventListener('keydown', onWindowKeydown)
})

onBeforeUnmount(() => {
  if (typeof window !== 'undefined') window.removeEventListener('keydown', onWindowKeydown)
  escapeDetector.reset()
})

const emit = defineEmits<{ (e: 'close'): void }>()

const { t } = useI18n()

const manualNavUrl = ref('')
const manualCommand = ref('')
const manualLoading = ref(false)
const lastClickCoords = ref<{ x: number; y: number } | null>(null)
const shotImgEl = ref<HTMLImageElement | null>(null)
/** B5：截图自然尺寸（overlay 标记与截图同像素空间；图片加载后才渲染 SVG） */
const shotNatural = ref<{ w: number; h: number }>({ w: 0, h: 0 })

function onShotLoad(e: Event): void {
  const img = e.target as HTMLImageElement
  shotNatural.value = { w: img.naturalWidth || 0, h: img.naturalHeight || 0 }
}

const overlayMarks = computed(() => state.latestOverlay?.marks ?? [])
const overlayNotes = computed(() => state.latestOverlay?.notes ?? [])
const overlayViewBox = computed(() =>
  shotNatural.value.w > 0 && shotNatural.value.h > 0
    ? `0 0 ${shotNatural.value.w} ${shotNatural.value.h}`
    : '',
)
const overlayPointRadius = computed(() =>
  Math.max(8, Math.min(shotNatural.value.w || 0, shotNatural.value.h || 0) * 0.012),
)

function overlayNotePositioned(note: ComputerOverlayNote): boolean {
  const space = state.latestOverlay?.coordinate_space
  if (space && space !== 'frame_px') return false
  return (
    typeof note.x === 'number' &&
    typeof note.y === 'number' &&
    shotNatural.value.w > 0 &&
    shotNatural.value.h > 0
  )
}

/** R3：note 坐标与截图同像素空间（frame_px），随自然尺寸换算百分比；颜色默认走主题令牌 */
function overlayNoteStyle(note: ComputerOverlayNote): Record<string, string> {
  const style: Record<string, string> = {}
  if (note.color) {
    style.color = note.color
    style.borderColor = note.color
  }
  if (overlayNotePositioned(note)) {
    const left = Math.max(0, Math.min(100, (note.x! / shotNatural.value.w) * 100))
    const top = Math.max(0, Math.min(100, (note.y! / shotNatural.value.h) * 100))
    style.left = `${left}%`
    style.top = `${top}%`
  }
  return style
}

/** R2-5 agent 点击标记：截图像素坐标 → 图片容器百分比（跟随 object-fit 缩放） */
const markerStyle = computed(() => {
  const m = state.clickMarker
  const img = shotImgEl.value
  if (!m || !img || !img.naturalWidth || !img.naturalHeight) return null
  return {
    left: `${(m.x / img.naturalWidth) * 100}%`,
    top: `${(m.y / img.naturalHeight) * 100}%`,
  }
})

const statusText = computed(() => (state.busy ? t('computerPanel.live') : t('computerPanel.idle')))

function formatTime(ts: string): string {
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

function extractPayload(resp: any): any {
  // 兼容 axios 包装 / {code,message,data} 包装 / 裸数据
  if (resp?.data?.data !== undefined) return resp.data.data
  if (resp?.data !== undefined) return resp.data
  return resp ?? {}
}

/** 手动刷新截图（REST 直取，不依赖 Agent 执行） */
async function refreshScreenshot() {
  if (!props.agentId) {
    message.warning(t('computerPanel.selectAgentFirst'))
    return
  }
  manualLoading.value = true
  try {
    const res: any = await apiScreenshot(props.agentId)
    const data = extractPayload(res)
    const b64 = data?.base64 || data?.image || ''
    if (b64) {
      state.latestScreenshot = `data:image/png;base64,${b64}`
    } else {
      message.warning(t('computerPanel.screenshotFailed'))
    }
  } catch {
    message.warning(t('computerPanel.screenshotFailed'))
  } finally {
    manualLoading.value = false
  }
}

/** 点击截图位置 → 换算真实屏幕坐标并控制鼠标 */
async function onScreenshotClick(e: MouseEvent) {
  if (!props.agentId) return
  const img = e.target as HTMLImageElement
  const rect = img.getBoundingClientRect()
  const x = Math.round(((e.clientX - rect.left) * img.naturalWidth) / rect.width)
  const y = Math.round(((e.clientY - rect.top) * img.naturalHeight) / rect.height)
  lastClickCoords.value = { x, y }
  try {
    await apiClick(props.agentId, x, y)
    await refreshScreenshot()
  } catch {
    message.warning(t('computerPanel.actionFailed'))
  }
}

/** 手动导航浏览器 */
async function doNavigate() {
  const url = manualNavUrl.value.trim()
  if (!url || !props.agentId) return
  manualLoading.value = true
  try {
    await apiNavigate(props.agentId, url)
    manualNavUrl.value = ''
    await refreshScreenshot()
  } catch {
    message.warning(t('computerPanel.actionFailed'))
  } finally {
    manualLoading.value = false
  }
}

/** 手动执行 Shell */
async function doRunCommand() {
  const command = manualCommand.value.trim()
  if (!command || !props.agentId) return
  manualLoading.value = true
  try {
    await apiShell(props.agentId, command)
    manualCommand.value = ''
  } catch {
    message.warning(t('computerPanel.actionFailed'))
  } finally {
    manualLoading.value = false
  }
}
</script>

<template>
  <aside class="cu-panel" :class="{ minimized: state.minimized }">
    <!-- Header -->
    <div class="cu-header">
      <span class="cu-icon"><UiIcon name="monitor" :size="15" /></span>
      <span class="cu-title">{{ t('computerPanel.title') }}</span>
      <span class="cu-status" :class="{ busy: state.busy }">
        <span class="cu-status-dot" />{{ statusText }}
      </span>
      <!-- C1-2：会话内控制权——暂停只停控制监看继续；接管=人工持键鼠；交还=回 agent -->
      <button
        v-if="!state.paused && !state.controller"
        class="cu-btn"
        :title="t('computerPanel.pauseAgent')"
        :disabled="controlBusy"
        @click.stop="runControl(desktopPause)"
      >
        ⏸
      </button>
      <button
        v-if="state.paused && state.controller === 'user'"
        class="cu-btn"
        :title="t('computerPanel.resumeAgent')"
        :disabled="controlBusy"
        @click.stop="runControl(desktopResume)"
      >
        ▶
      </button>
      <button
        v-if="!state.paused && !state.controller"
        class="cu-btn"
        :title="t('computerPanel.takeover')"
        :disabled="controlBusy"
        @click.stop="runControl(desktopTakeover)"
      >
        ✋
      </button>
      <button
        v-if="state.controller.startsWith('manual:')"
        class="cu-btn"
        :title="t('computerPanel.release')"
        :disabled="controlBusy"
        @click.stop="runControl(desktopRelease)"
      >
        ↩
      </button>
      <button class="cu-btn" :title="t('computerPanel.refreshShot')" @click.stop="refreshScreenshot"><UiIcon name="reload" :size="13" /></button>
      <button class="cu-btn" :title="state.minimized ? t('ui.expand') : t('ui.minimize')" @click.stop="state.minimized = !state.minimized">
        {{ state.minimized ? '▢' : '—' }}
      </button>
      <button class="cu-btn" :title="t('common.close')" @click.stop="emit('close')">✕</button>
    </div>

    <template v-if="!state.minimized">
      <!-- Screenshot / Terminal viewport -->
      <div class="cu-shot-wrap">
        <pre v-if="state.view === 'terminal' && state.terminalTranscript" class="cu-terminal">{{ state.terminalTranscript }}</pre>
        <div v-else-if="state.latestScreenshot" class="cu-shot-frame">
          <img
            ref="shotImgEl"
            :src="state.latestScreenshot"
            :alt="t('computerPanel.title')"
            class="cu-shot"
            :title="t('computerPanel.clickHint')"
            @load="onShotLoad"
            @click="onScreenshotClick"
          />
          <!-- R2-5 agent 点击位置标记（脉冲两次后淡出） -->
          <span v-if="markerStyle" class="cu-marker" :style="markerStyle" />
          <!-- R3 持续文本/笔记覆盖层（与截图同像素空间；随自然尺寸缩放） -->
          <div v-if="overlayNotes.length" class="cu-overlay-notes">
            <div
              v-for="(n, idx) in overlayNotes"
              :key="n.id || `${idx}-${n.text}`"
              class="cu-overlay-note-item"
              :class="{ positioned: overlayNotePositioned(n) }"
              :style="overlayNoteStyle(n)"
            >{{ n.text }}</div>
          </div>
          <!-- B5 覆盖层四形状（point/box/circle/arrow；坐标与截图同像素空间） -->
          <svg
            v-if="overlayViewBox && overlayMarks.length"
            class="cu-overlay-svg"
            :viewBox="overlayViewBox"
            preserveAspectRatio="none"
          >
            <defs>
              <marker
                id="cu-overlay-arrow-head"
                viewBox="0 0 10 10"
                refX="9"
                refY="5"
                markerWidth="6"
                markerHeight="6"
                orient="auto-start-reverse"
              >
                <path d="M 0 0 L 10 5 L 0 10 z" class="cu-overlay-arrow-head" />
              </marker>
            </defs>
            <template v-for="(m, idx) in overlayMarks" :key="idx">
              <circle
                v-if="m.shape === 'point'"
                :cx="m.x ?? 0"
                :cy="m.y ?? 0"
                :r="overlayPointRadius"
                class="cu-overlay-shape cu-overlay-point"
              />
              <rect
                v-else-if="m.shape === 'box'"
                :x="m.x ?? 0"
                :y="m.y ?? 0"
                :width="m.width ?? 0"
                :height="m.height ?? 0"
                class="cu-overlay-shape"
              />
              <circle
                v-else-if="m.shape === 'circle'"
                :cx="m.x ?? 0"
                :cy="m.y ?? 0"
                :r="m.radius ?? 0"
                class="cu-overlay-shape"
              />
              <line
                v-else-if="m.shape === 'arrow'"
                :x1="m.from_x ?? 0"
                :y1="m.from_y ?? 0"
                :x2="m.to_x ?? 0"
                :y2="m.to_y ?? 0"
                class="cu-overlay-shape"
                marker-end="url(#cu-overlay-arrow-head)"
              />
            </template>
          </svg>
        </div>
        <div v-else class="cu-shot-empty">
          <span><UiIcon name="monitor" :size="13" /></span>
          <p>{{ t('computerPanel.empty') }}</p>
        </div>
        <!-- R3：无截图时 notes 仍以文本层渲染（不依赖画面） -->
        <div
          v-if="!state.latestScreenshot && overlayNotes.length"
          class="cu-overlay-notes cu-overlay-notes-detached"
        >
          <div
            v-for="(n, idx) in overlayNotes"
            :key="n.id || `${idx}-${n.text}`"
            class="cu-overlay-note-item"
            :style="overlayNoteStyle(n)"
          >{{ n.text }}</div>
        </div>
        <!-- B5：无前端 overlay 渲染场景也有文本/坐标退化说明 -->
        <div v-if="state.latestOverlay?.summary" class="cu-overlay-note">
          {{ state.latestOverlay.summary }}
        </div>
        <div v-if="lastClickCoords" class="cu-coords">
          {{ t('computer.click') }}: ({{ lastClickCoords.x }}, {{ lastClickCoords.y }})
        </div>
      </div>

      <!-- Browser URL bar -->
      <div v-if="state.browserUrl" class="cu-urlbar">
        <span class="cu-url-icon"><UiIcon name="globe" :size="12" /></span>
        <span class="cu-url" :title="state.browserUrl">{{ state.browserUrl }}</span>
      </div>

      <!-- 增强③：窗口清单表格（computer_list_windows 结果） -->
      <div v-if="state.latestWindows && state.latestWindows.length" class="cu-windows">
        <div class="cu-windows-head">{{ t('computerPanel.windowListTitle') }}</div>
        <div class="cu-windows-scroll">
          <table class="cu-win-table">
            <thead>
              <tr>
                <th>{{ t('computerPanel.winTitle') }}</th>
                <th>{{ t('computerPanel.winClass') }}</th>
                <th>{{ t('computerPanel.winPid') }}</th>
                <th class="cu-win-focused">{{ t('computerPanel.winFocused') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="w in state.latestWindows" :key="w.hwnd || w.title" :class="{ focused: w.focused }">
                <td class="cu-win-title" :title="w.title">{{ w.title || '—' }}</td>
                <td>{{ w.class_name || '—' }}</td>
                <td class="cu-win-mono">{{ w.pid }}</td>
                <td class="cu-win-focused">{{ w.focused ? '●' : '○' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Action log -->
      <div class="cu-log">
        <div class="cu-log-head">
          <span>{{ t('computerPanel.actionsTitle') }}</span>
          <span class="cu-log-count">{{ state.actions.length }}</span>
        </div>
        <div class="cu-log-list">
          <div v-for="entry in [...state.actions].reverse()" :key="entry.id" class="cu-log-item" :class="{ failed: !entry.success }">
            <span class="cu-log-time">{{ formatTime(entry.timestamp) }}</span>
            <span class="cu-log-kind"><UiIcon :name="entry.kind === 'browser' ? 'globe' : 'monitor'" :size="12" /></span>
            <span class="cu-log-summary" :title="entry.error || entry.summary">
              {{ entry.summary }}
              <template v-if="entry.error"> · {{ entry.error }}</template>
            </span>
            <!-- R2-5/T-01 ActionResult 契约徽标：route·delivery·effect（有验证证据才带 ✓）；
                 refused 显示精确拒绝码与跳级去向。文本单源出自 actionBadgeText，模板不再各拼一份 -->
            <!-- AD 批：快照质量元信息（深度剪枝/骨架折叠/下钻来源），按需出现 -->
            <span
              v-if="entry.snapshotMeta"
              class="cu-badge snap-meta"
              :title="t('computerPanel.actionResultHint')"
            >
              {{ snapshotMetaText(entry.snapshotMeta) }}
            </span>
            <span
              v-if="entry.route || entry.delivery || entry.effect || entry.cached || entry.sideEffectPossible"
              class="cu-badge"
              :class="{ refused: entry.effect === 'refused', unverified: entry.effect === 'unverifiable' }"
              :title="t('computerPanel.actionResultHint')"
            >
              {{ actionBadgeText(entry) }}
            </span>
            <span class="cu-log-status">{{ entry.success ? '✓' : '✗' }}</span>
          </div>
          <div v-if="state.actions.length === 0" class="cu-log-empty">{{ t('computerPanel.empty') }}</div>
        </div>
      </div>

      <!-- Manual controls -->
      <div class="cu-manual">
        <input
          v-model="manualNavUrl"
          class="cu-input"
          :placeholder="t('computerPanel.navPlaceholder')"
          data-testid="cu-nav-input"
          @keydown.enter="doNavigate"
        />
        <button class="cu-go" :disabled="manualLoading || !manualNavUrl.trim()" @click="doNavigate">
          {{ t('computerPanel.go') }}
        </button>
        <input
          v-model="manualCommand"
          class="cu-input cu-input--mono"
          :placeholder="t('computerPanel.shellPlaceholder')"
          data-testid="cu-shell-input"
          @keydown.enter="doRunCommand"
        />
        <button class="cu-go" :disabled="manualLoading || !manualCommand.trim()" @click="doRunCommand">
          {{ t('computerPanel.run') }}
        </button>
      </div>
    </template>
  </aside>
</template>

<style scoped>
.cu-panel {
  width: clamp(320px, 30vw, 480px);
  display: flex;
  flex-direction: column;
  border-left: 1px solid rgba(99, 102, 241, 0.25);
  background: rgba(13, 16, 28, 0.92);
  backdrop-filter: blur(10px);
  overflow: hidden;
}
.cu-panel.minimized {
  width: auto;
  border-left: none;
}

/* Header */
.cu-header {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.06);
  background: rgba(99, 102, 241, 0.08);
  user-select: none;
}
.cu-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--nr-text-primary, #e2e8f0);
}
.cu-status {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  color: var(--nr-text-tertiary, var(--nr-text-tertiary));
  margin-right: auto;
}
.cu-status-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--nr-text-tertiary);
}
.cu-status.busy .cu-status-dot {
  background: var(--nr-warning);
  animation: cu-pulse 1s ease-in-out infinite;
}
@keyframes cu-pulse {
  50% { opacity: 0.3; }
}
.cu-btn {
  border: none;
  background: transparent;
  color: var(--nr-text-tertiary, var(--nr-text-tertiary));
  cursor: pointer;
  font-size: 12px;
  padding: 2px 5px;
  border-radius: 4px;
}
.cu-btn:hover { color: var(--nr-text-primary, #e2e8f0); background: rgba(255, 255, 255, 0.06); }

/* Screenshot */
.cu-shot-wrap {
  position: relative;
  min-height: 160px;
  max-height: 42%;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba(0, 0, 0, 0.35);
  overflow: hidden;
  border-bottom: 1px solid rgba(255, 255, 255, 0.06);
}
.cu-shot {
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
  cursor: crosshair;
}
/* SSH/shell 终端视图：等宽、左对齐、可滚动 */
.cu-terminal {
  width: 100%;
  height: 100%;
  margin: 0;
  padding: 10px 12px;
  box-sizing: border-box;
  overflow: auto;
  text-align: left;
  font-family: 'Cascadia Code', 'Consolas', 'Menlo', monospace;
  font-size: 12px;
  line-height: 1.5;
  color: var(--nr-text-primary);
  white-space: pre-wrap;
  word-break: break-word;
  align-self: stretch;
}
/* R2-5：图片容器（与 img 同尺寸），标记百分比相对它定位 */
.cu-shot-frame {
  position: relative;
  display: inline-flex;
  max-width: 100%;
  max-height: 100%;
}
/* B5 覆盖层：坐标与截图同像素空间，随截图缩放 */
.cu-overlay-svg {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
}
.cu-overlay-shape {
  fill: none;
  stroke: var(--nr-warning);
  stroke-width: 2;
  vector-effect: non-scaling-stroke;
}
.cu-overlay-point {
  fill: var(--nr-warning);
}
.cu-overlay-arrow-head {
  fill: var(--nr-warning);
}
/* R3 持续文本/笔记覆盖层：默认颜色走主题令牌（note.color 由后端校验为十六进制） */
.cu-overlay-notes {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--nr-space-xs);
  padding: var(--nr-space-sm);
  pointer-events: none;
  overflow: hidden;
}
.cu-overlay-notes-detached {
  inset: auto 0 0 0;
  padding: var(--nr-space-sm);
  overflow-y: auto;
}
.cu-overlay-note-item {
  max-width: calc(100% - var(--nr-space-md));
  padding: 2px 6px;
  border-radius: var(--nr-radius-sm);
  border: 1px solid var(--nr-warning-soft-border);
  background: var(--nr-bg-overlay);
  color: var(--nr-warning);
  font-size: 11px;
  line-height: 1.4;
  white-space: pre-wrap;
  word-break: break-word;
}
.cu-overlay-note-item.positioned {
  position: absolute;
  transform: translate(-50%, -50%);
  max-width: 60%;
}
.cu-overlay-note {
  position: absolute;
  left: 8px;
  top: 6px;
  max-width: calc(100% - 16px);
  padding: 2px 6px;
  border-radius: 4px;
  border: 1px solid var(--nr-warning);
  background: var(--nr-bg-overlay);
  color: var(--nr-text-primary);
  font-size: 11px;
  line-height: 1.4;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  pointer-events: none;
}
/* R2-5：agent 点击位置标记（脉冲动画） */
.cu-marker {
  position: absolute;
  width: 14px;
  height: 14px;
  margin: -7px 0 0 -7px;
  border-radius: 50%;
  border: 2px solid var(--nr-warning);
  box-shadow: 0 0 0 2px rgba(250, 204, 21, 0.25);
  pointer-events: none;
  animation: cu-marker-pulse 1s ease-out 2;
}
@keyframes cu-marker-pulse {
  0% { transform: scale(0.6); opacity: 1; }
  100% { transform: scale(1.8); opacity: 0; }
}
/* R2-5：ActionResult 契约徽标 */
.cu-badge {
  flex-shrink: 0;
  font-family: var(--nr-font-mono, monospace);
  font-size: 10px;
  line-height: 1;
  padding: 2px 5px;
  border-radius: 4px;
  color: var(--nr-success);
  background: rgba(74, 222, 128, 0.1);
  border: 1px solid rgba(74, 222, 128, 0.3);
}
/* AD 批：快照质量徽标（深度剪枝/骨架折叠/下钻）——与 unverified 同族警示色，
   选择器并入上组共享同一组色值（硬编码色基线冻结，不再新增裸值） */
.cu-badge.unverified,
.cu-badge.snap-meta {
  color: var(--nr-warning);
  background: rgba(250, 204, 21, 0.08);
  border-color: rgba(250, 204, 21, 0.3);
}
.cu-badge.refused {
  color: var(--nr-error);
  background: rgba(252, 165, 165, 0.08);
  border-color: rgba(252, 165, 165, 0.3);
}
.cu-shot-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 20px;
  text-align: center;
}
.cu-shot-empty span { font-size: 28px; opacity: 0.4; }
.cu-shot-empty p {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--nr-text-tertiary, var(--nr-text-tertiary));
  max-width: 260px;
}
.cu-coords {
  position: absolute;
  left: 8px;
  bottom: 6px;
  font-family: var(--nr-font-mono, monospace);
  font-size: 11px;
  color: var(--nr-text-tertiary, var(--nr-text-tertiary));
  background: rgba(0, 0, 0, 0.55);
  padding: 2px 6px;
  border-radius: 4px;
}

/* URL bar */
.cu-urlbar {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 12px;
  font-size: 11px;
  color: var(--nr-text-secondary, #cbd5e1);
  background: rgba(255, 255, 255, 0.03);
  border-bottom: 1px solid rgba(255, 255, 255, 0.05);
}
.cu-url {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  direction: rtl;
  text-align: left;
}

/* 增强③：窗口清单表格（颜色一律 var() 兜底形态，不新增裸色值） */
.cu-windows {
  flex-shrink: 0;
  max-height: 30%;
  display: flex;
  flex-direction: column;
  border-bottom: 1px solid var(--nr-border-light, rgba(255, 255, 255, 0.04));
}
.cu-windows-head {
  padding: 6px 12px 3px;
  font-size: 11px;
  font-weight: 600;
  color: var(--nr-text-tertiary, var(--nr-text-tertiary));
  text-transform: uppercase;
  letter-spacing: 0.04em;
}
.cu-windows-scroll {
  overflow-y: auto;
  padding: 0 6px 6px;
}
.cu-win-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 11px;
  color: var(--nr-text-secondary, #cbd5e1);
}
.cu-win-table th {
  text-align: left;
  padding: 3px 6px;
  font-weight: 500;
  color: var(--nr-text-tertiary, var(--nr-text-tertiary));
  border-bottom: 1px solid var(--nr-border-light, rgba(255, 255, 255, 0.04));
}
.cu-win-table td {
  padding: 3px 6px;
  border-bottom: 1px solid var(--nr-border-light, rgba(255, 255, 255, 0.04));
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 160px;
}
.cu-win-table tr.focused td {
  color: var(--nr-text-primary, #e2e8f0);
  background: var(--nr-primary-soft, rgba(99, 102, 241, 0.12));
}
.cu-win-title { max-width: 180px; }
.cu-win-mono { font-family: var(--nr-font-mono, monospace); }
.cu-win-focused { text-align: center; }

/* Action log */
.cu-log {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 80px;
}
.cu-log-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 7px 12px 4px;
  font-size: 11px;
  font-weight: 600;
  color: var(--nr-text-tertiary, var(--nr-text-tertiary));
  text-transform: uppercase;
  letter-spacing: 0.04em;
}
.cu-log-count {
  font-weight: 400;
}
.cu-log-list {
  flex: 1;
  overflow-y: auto;
  padding: 0 6px 6px;
}
.cu-log-item {
  display: flex;
  align-items: baseline;
  gap: 6px;
  padding: 4px 6px;
  font-size: 12px;
  line-height: 1.5;
  border-radius: 6px;
  color: var(--nr-text-secondary, #cbd5e1);
}
.cu-log-item:nth-child(odd) { background: rgba(255, 255, 255, 0.02); }
.cu-log-item.failed { color: var(--nr-error); }
.cu-log-time {
  font-family: var(--nr-font-mono, monospace);
  font-size: 10px;
  color: var(--nr-text-tertiary, var(--nr-text-tertiary));
  flex-shrink: 0;
}
.cu-log-summary {
  flex: 1;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.cu-log-status { flex-shrink: 0; font-size: 11px; }
.cu-log-item:not(.failed) .cu-log-status { color: var(--nr-success); }
.cu-log-empty {
  padding: 14px;
  text-align: center;
  font-size: 12px;
  color: var(--nr-text-tertiary, var(--nr-text-tertiary));
}

/* Manual controls */
.cu-manual {
  display: grid;
  grid-template-columns: 1fr auto 1fr auto;
  gap: 6px;
  padding: 8px 10px;
  border-top: 1px solid rgba(255, 255, 255, 0.06);
  background: rgba(255, 255, 255, 0.02);
}
.cu-input {
  min-width: 0;
  height: 26px;
  padding: 0 8px;
  font-size: 11px;
  color: var(--nr-text-primary, #e2e8f0);
  background: rgba(255, 255, 255, 0.05);
  border: 1px solid rgba(255, 255, 255, 0.1);
  border-radius: 6px;
  outline: none;
}
.cu-input:focus { border-color: rgba(129, 140, 248, 0.6); }
.cu-input--mono { font-family: var(--nr-font-mono, monospace); }
.cu-go {
  height: 26px;
  padding: 0 10px;
  font-size: 11px;
  color: #fff;
  background: rgba(99, 102, 241, 0.75);
  border: none;
  border-radius: 6px;
  cursor: pointer;
}
.cu-go:disabled { opacity: 0.4; cursor: not-allowed; }
.cu-go:hover:not(:disabled) { background: rgba(99, 102, 241, 0.95); }

@media (max-width: 900px) {
  .cu-panel { position: absolute; right: 0; top: 0; bottom: 0; z-index: 30; }
  .cu-manual { grid-template-columns: 1fr auto; }
}
</style>
