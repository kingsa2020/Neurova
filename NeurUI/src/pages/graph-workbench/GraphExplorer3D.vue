<template>
  <div class="explorer3d-wrap">
    <div class="explorer3d-toolbar">
      <a-input v-model:value="focusInput" size="sm"
               :placeholder="t('knowledge.workbenchFocus')"
               class="focus-input" />
      <span class="hop-label">{{ t('knowledge.workbenchHops') }}</span>
      <a-select v-model:value="hops" size="sm" class="hops-select">
        <!-- 与后端 subgraph 的 le=12 对齐：跳数是探索半径旋钮，被 limit 截断
             时有 truncated 提示兜底；后端收录满 limit 即提前终止 BFS。 -->
        <a-select-option v-for="h in [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]" :key="h" :value="h">{{ h }}</a-select-option>
      </a-select>
      <GlassButton size="sm" :loading="loading" @click="refetch()">
        {{ t('common.refresh') }}
      </GlassButton>
      <GlassButton
        v-if="currentNodeId || props.focusId || focusInput.trim()"
        size="sm"
        variant="secondary"
        @click="resetToFull"
      >
        {{ t('knowledge.workbenchFullGraph') }}
      </GlassButton>
      <a-select
        v-model:value="visibleTypes"
        mode="multiple"
        size="sm"
        allow-clear
        class="types-select"
        :max-tag-count="2"
        :placeholder="t('knowledge.workbenchFilterTypes')"
        :options="typeOptions"
      />
      <a-tag v-if="truncated" color="orange">{{ t('knowledge.workbenchTruncatedHint', { total: totalNodes }) }}</a-tag>
    </div>
    <div class="explorer3d-stage">
      <div ref="containerRef" class="explorer3d-canvas"></div>
      <div class="explorer3d-vignette" aria-hidden="true"></div>
      <div v-if="focusSystemId" class="explorer3d-focus-bar">
        <span class="explorer3d-focus-chip">{{ focusSystemName }}</span>
        <GlassButton size="sm" variant="secondary" @click="exitSystemFocus()">
          {{ t('knowledge.workbenchFullGraph') }}
        </GlassButton>
      </div>
      <aside
        v-if="selectionPanel"
        class="explorer3d-analysis"
        data-testid="explorer3d-analysis"
      >
        <div class="analysis-head">
          <span class="analysis-name">{{ selectionPanel.name }}</span>
          <span class="analysis-type">{{ selectionPanel.type }}</span>
        </div>
        <div class="analysis-title">{{ t('knowledge.workbenchLinkAnalysis') }}</div>
        <div class="analysis-stats">
          <span>{{ t('knowledge.workbenchOutLinks') }} {{ selectionPanel.outCount }}</span>
          <span>{{ t('knowledge.workbenchInLinks') }} {{ selectionPanel.inCount }}</span>
          <span>{{ t('knowledge.workbenchMutualLinks') }} {{ selectionPanel.mutualCount }}</span>
        </div>
        <div v-if="selectionPanel.hiddenLinks > 0" class="analysis-stats"
             data-testid="explorer3d-hidden-links">
          <span>{{ t('knowledge.workbenchHiddenLinks', { count: selectionPanel.hiddenLinks }) }}</span>
        </div>
        <div v-if="selectionPanel.neighbors.length" class="analysis-neighbors">
          <div class="analysis-subtitle">{{ t('knowledge.workbenchNeighbors') }}</div>
          <button
            v-for="neighbor in selectionPanel.neighbors"
            :key="neighbor.id"
            type="button"
            class="analysis-neighbor"
            data-testid="explorer3d-neighbor"
            @click="selectFromPanel(neighbor)"
          >
            <span class="neighbor-name">{{ neighbor.name }}</span>
            <span class="neighbor-dir">{{ neighbor.direction }}</span>
          </button>
        </div>
      </aside>
    </div>
    <div v-if="empty3d && !loading" class="explorer3d-empty">
      <a-empty :description="t('common.noData')" />
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 3D 探索器（升级计划 S4 → B12 UI 增强）：
 * - 生物电信号动画：linkDirectionalParticles 沿边流动 + 脉冲色 + 曲率
 * - 节点常态标签：nodeThreeObject 自定义 Group（球体 + Canvas Sprite 文字贴图）
 * - 科技感氛围：暗底 + 辉光材质 + 点光源 + 节点脉冲
 *
 * `3d-force-graph` 动态 import 懒加载不变——WebGL 与 three 系依赖不进主包。
 * 子图由服务端裁剪（focus/hops/limit），客户端不养一张大图；
 * 节点点击 emit('select')，与 2D 画布选中同步。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import GlassButton from '@/components/GlassButton.vue'
import { request } from '@/api'
import { buildOntologyGraphView, type OntologyViewTerm } from './ontologyGraphView'

const props = defineProps<{
  agentId: string
  focusId?: string
  communities?: Array<{ community_id: string; member_labels: string[]; summary_text: string }>
  communityOverlayOn?: boolean
  ontologyMode?: boolean
  ontologyTerms?: OntologyViewTerm[]
}>()
const emit = defineEmits<{
  (e: 'select', nodeId: string, label: string): void
  (e: 'clear'): void
}>()

const { t } = useI18n()
const reducedMotion = typeof window !== 'undefined'
  && typeof window.matchMedia === 'function'
  && window.matchMedia('(prefers-reduced-motion: reduce)').matches
const containerRef = ref<HTMLElement | null>(null)
const loading = ref(false)
const focusInput = ref('')
const hops = ref(2)
const empty3d = ref(false)
const truncated = ref(false)
const totalNodes = ref(0)
// 类型过滤器（渲染降噪）：只影响显示集，不改服务端数据；空=全部显示。
const visibleTypes = ref<string[]>([])
let rawNodes: Array<{ id: string; name: string; type: string; hiddenLinks?: number }> = []
let rawLinks: Array<{ source: string; target: string; relation: string }> = []
let nodeById = new Map<string, any>()
let systemOfNode = new Map<string, number>()
let systemMembers = new Map<number, string[]>()
let mutualPairs = new Set<string>()
// 反应式版本号：布局重建后让依赖节点表/星系表/互链表的 computed 失效重算。
const graphRevision = ref(0)
// 太阳系下钻锚点：存恒星节点 ID（而非 systemIndex），父级 focusId 触发
// subgraph 重拉后重新按新布局解析所属星系，下钻态不随索引漂移丢失。
const focusSystemId = ref('')

// 选中节点的一跳邻域：只让关联子图保持亮度，其余降透明。
// source/target 在 graphData 后可能被库替换成节点对象，两种形态都认。
const linkEndId = (end: any): string =>
  typeof end === 'object' ? String(end?.id ?? '') : String(end ?? '')

const orderedPairKey = (a: string, b: string): string =>
  a < b ? `${a}|${b}` : `${b}|${a}`

// 每条链接一个稳定哈希：用于错开扫光相位/速度，避免全图同起同灭。
const linkHash = (link: any): number => {
  const raw = `${linkEndId(link?.source)}|${linkEndId(link?.target)}`
  let hash = 2166136261
  for (let i = 0; i < raw.length; i++) {
    hash ^= raw.charCodeAt(i)
    hash = Math.imul(hash, 16777619)
  }
  return (hash >>> 0) / 4294967295
}

const isMutualLink = (link: any): boolean => {
  const source = linkEndId(link?.source)
  const target = linkEndId(link?.target)
  return Boolean(source && target && mutualPairs.has(orderedPairKey(source, target)))
}

const isWeakRelation = (link: any): boolean => {
  const relation = String(link?.relation ?? '').toLowerCase()
  return Boolean(relation)
    && !RELATION_STRONG.has(relation)
    && !RELATION_CAUSAL.has(relation)
}

const focusSystemIndex = computed<number | null>(() => {
  void graphRevision.value
  if (!focusSystemId.value) return null
  const anchor = nodeById.get(focusSystemId.value)
  return typeof anchor?.systemIndex === 'number' ? anchor.systemIndex : null
})

// 下钻面包屑显示星系锚点名称（恒星节点名），重拉子图后不跟着 systemIndex 漂移。
const focusSystemName = computed<string>(() => {
  void graphRevision.value
  if (!focusSystemId.value) return ''
  const anchor = nodeById.get(focusSystemId.value)
  return String(anchor?.name ?? focusSystemId.value)
})

const activeNodeIds = computed<Set<string> | null>(() => {
  void graphRevision.value
  const focusedSystem = focusSystemIndex.value
  if (focusedSystem !== null) {
    return new Set(systemMembers.get(focusedSystem) ?? [])
  }
  // hover 优先于选中：悬停节点的邻域保持亮度，其余节点降透明
  const focus = hoveredNodeId.value || currentNodeId.value
  if (!focus) return null
  const focusNode = nodeById.get(focus)
  // 悬停恒星＝整组高亮：同一太阳系的行星全部保持亮度
  if (focusNode?.orbitalRole === 'sun' && typeof focusNode.systemIndex === 'number') {
    const members = systemMembers.get(focusNode.systemIndex)
    if (members?.length) return new Set(members)
  }
  const active = new Set<string>([focus])
  for (const link of rawLinks) {
    const source = linkEndId(link.source)
    const target = linkEndId(link.target)
    if (source === focus) active.add(target)
    if (target === focus) active.add(source)
  }
  return active
})

let graph: any = null
let disposed = false
// 一次性 fit 标记：每次 graphData 后置位，引擎冷却消费一次——避免用户拖拽/ reheats
// 后的每次冷却都把相机抢回全图。
let fitPending = false
// 固定布局节点不产生力导冷却，onEngineStop 不一定触发；补一次短延迟取景兜底，
// 否则父级 focus 重拉子图后相机停在旧图坐标，下钻视图落空。
let fitTimer: ReturnType<typeof setTimeout> | null = null

// 全节点入视：把力导布局的包围盒框进当前视口（修「固定相机裁掉边缘节点」）。
// 空集不 fit（无包围盒可框）。resize/全屏后视口变了也走这里重框。
// 下钻太阳系时第三个参数按系统节点过滤，并放宽 padding 让单星系居中。
const fitToView = (durationMs = 400) => {
  if (!(graph && rawNodes.length)) return
  const focusedSystem = focusSystemIndex.value
  if (focusedSystem !== null) {
    graph.zoomToFit(durationMs, 80, (node: any) => node?.systemIndex === focusedSystem)
  } else {
    graph.zoomToFit(durationMs, 40)
  }
}

// 选中/悬停变化后只刷新节点对象与边色，不重建图数据/布局。
const refreshSelectionStyles = () => {
  if (!graph) return
  graph.nodeThreeObject(graph.nodeThreeObject())
  try {
    graph.linkColor(graph.linkColor())
    graph.linkVisibility(graph.linkVisibility())
  } catch {
    // 桩实现/旧库无 getter：节点已刷新，边色下次数据更新再生效
  }
  refreshSelectionInfo()
}

const currentNodeId = ref('')
const hoveredNodeId = ref('')

// 节点链路分析：出链/入链/互链计数 + 可点击邻居列表（关系方向来自 rawLinks）。
const selectionPanel = ref<{
  id: string
  name: string
  type: string
  outCount: number
  inCount: number
  mutualCount: number
  hiddenLinks: number
  neighbors: Array<{ id: string; name: string; relation: string; direction: string }>
} | null>(null)

const refreshSelectionInfo = () => {
  void graphRevision.value
  const id = currentNodeId.value
  if (!id) {
    selectionPanel.value = null
    return
  }
  const node = nodeById.get(id)
  if (!node) {
    selectionPanel.value = null
    return
  }
  const outLinks = rawLinks.filter((link) => linkEndId(link.source) === id)
  const inLinks = rawLinks.filter((link) => linkEndId(link.target) === id)
  const outIds = new Set(outLinks.map((link) => linkEndId(link.target)))
  const inIds = new Set(inLinks.map((link) => linkEndId(link.source)))
  const mutualCount = Array.from(outIds)
    .filter((target) => inIds.has(target) && mutualPairs.has(orderedPairKey(id, target))).length

  const neighborMap = new Map<string, {
    id: string; name: string; relation: string; direction: string
  }>()
  for (const link of rawLinks) {
    const source = linkEndId(link.source)
    const target = linkEndId(link.target)
    if (source !== id && target !== id) continue
    const other = source === id ? target : source
    if (!other || other === id) continue
    const direction = mutualPairs.has(orderedPairKey(id, other))
      ? 'mutual'
      : (source === id ? 'out' : 'in')
    if (!neighborMap.has(other)) {
      neighborMap.set(other, {
        id: other,
        name: String(nodeById.get(other)?.name ?? other),
        relation: String(link.relation ?? ''),
        direction,
      })
    }
  }
  const neighbors = Array.from(neighborMap.values())
    .sort((a, b) => Number(b.direction === 'mutual') - Number(a.direction === 'mutual')
      || a.name.localeCompare(b.name))
    .slice(0, 12)
  selectionPanel.value = {
    id,
    name: String(node.name ?? id),
    type: String(node.type ?? ''),
    outCount: outLinks.length,
    inCount: inLinks.length,
    mutualCount,
    hiddenLinks: Number(node.hiddenLinks ?? 0),
    neighbors,
  }
}

const selectFromPanel = (neighbor: { id: string; name: string }) => {
  currentNodeId.value = neighbor.id
  emit('select', neighbor.id, neighbor.name)
  refreshSelectionStyles()
}

// ── B12 UI：生物电信号配色 ────────────────────────────────────────
/** 节点类型 → 辉光色（生物荧光盘：靛/青/翠/琥珀/洋红/冰蓝） */
const NEURON_PALETTE: Record<string, string> = {
  concept: '#00e5ff',
  person: '#7c4dff',
  organization: '#00c853',
  location: '#ffab00',
  event: '#f50057',
  document: '#40c4ff',
  product: '#76ff03',
  custom: '#b388ff',
}
const FALLBACK_NEURON = '#6366f1'
/** 连接线基准色（橙色透明光纤）与扫光粒子色（纯白） */
const LINK_BASE = '#ff8a00'
const LINK_PARTICLE = '#ffffff'
const LINK_HIGHLIGHT = '#ffd166'
const SELECT_NEURON = '#f59e0b'
const RELATION_STRONG = new Set(['contains', 'part_of', 'has_a'])
const RELATION_CAUSAL = new Set(['depends_on', 'causes', 'is_a'])

// 连接线与方向箭头共用配色：焦点边亮白；因果关系亮金；结构关系橙；
// 其余弱关系半透明橙（暗场里弱化，不抢结构边）。
const linkColorFor = (link: any): string => {
  const sid = linkEndId(link?.source)
  const tid = linkEndId(link?.target)
  const focusId = hoveredNodeId.value || currentNodeId.value
  if (sid === focusId || tid === focusId) return withAlpha(LINK_PARTICLE, 1)
  const relation = String(link?.relation ?? '').toLowerCase()
  if (RELATION_CAUSAL.has(relation)) return withAlpha(LINK_HIGHLIGHT, 1)
  if (RELATION_STRONG.has(relation)) return withAlpha(LINK_BASE, 1)
  if (relation) return withAlpha(LINK_BASE, 0.55)
  return withAlpha(LINK_BASE, 1)
}

const neuronColor = (node: any) =>
  node?.id === currentNodeId.value
    ? SELECT_NEURON
    : NEURON_PALETTE[node?.type] ?? FALLBACK_NEURON

// ── U4 社区图层（3D）：节点按社区着色 ────────────────────────
// 色板运行时读 :root 令牌（与 2D 同源变量），不新增硬编码色值。
const COMMUNITY_TOKENS = ['--nr-primary', '--nr-accent', '--nr-accent-secondary',
  '--nr-success', '--nr-warning', '--nr-error']
const communityPalette = (): string[] => {
  if (typeof document === 'undefined') return []
  const s = getComputedStyle(document.documentElement)
  return COMMUNITY_TOKENS.map((v) => s.getPropertyValue(v).trim()).filter(Boolean)
}
const communityIndexByLabel = computed(() => {
  const m = new Map<string, number>()
  ;(props.communities ?? []).forEach((c, i) => {
    for (const label of c.member_labels) if (!m.has(label)) m.set(label, i)
  })
  return m
})
const communityColorOf = (label: string): string | null => {
  if (!props.communityOverlayOn) return null
  const idx = communityIndexByLabel.value.get(label)
  if (idx === undefined) return null
  const palette = communityPalette()
  return palette.length ? palette[idx % palette.length] : null
}

const typeOptions = computed(() => {
  const kinds = new Set(rawNodes.map((n) => n.type).filter(Boolean))
  return Array.from(kinds).sort().map((k) => ({ value: k, label: k }))
})

// ── Canvas 文字 Sprite 工厂 ──────────────────────────────────────
// 每个节点一张离屏 canvas → CanvasTexture → THREE.Sprite（始终面向相机）。
// 字号 64px 保证缩放后清晰；透明底 + 发光描边，暗底上一目了然。
const labelTextureCache = new Map<string, { texture: any; canvas: any }>()

const makeLabelSprite = (text: string, three: any, color: string) => {
  const cached = labelTextureCache.get(color + '|' + text)
  if (cached) return cached

  const canvas = document.createElement('canvas')
  const ctx = canvas.getContext('2d')!
  const fontSize = 64
  ctx.font = `${fontSize}px "PingFang SC", "Microsoft YaHei", sans-serif`
  const metrics = ctx.measureText(text)
  canvas.width = Math.ceil(metrics.width + 24)
  canvas.height = fontSize + 20

  const ctx2 = canvas.getContext('2d')!
  ctx2.font = `${fontSize}px "PingFang SC", "Microsoft YaHei", sans-serif`
  ctx2.textBaseline = 'middle'
  // 发光描边（暗底衬托）
  ctx2.shadowColor = color
  ctx2.shadowBlur = 12
  ctx2.fillStyle = '#e0f7fa'
  ctx2.fillText(text, 12, canvas.height / 2)
  // 再画一遍去阴影纯色填充（清晰主体）
  ctx2.shadowColor = 'transparent'
  ctx2.fillStyle = '#e0f7fa'
  ctx2.fillText(text, 12, canvas.height / 2)

  const texture = new three.CanvasTexture(canvas)
  texture.needsUpdate = true
  const entry = { texture, canvas }
  labelTextureCache.set(color + '|' + text, entry)
  return entry
}

// ── 星芒 Sprite：每个节点是一颗四芒星，不是球体 ──────────────────
// 离屏 canvas 画「白色核心 + 彩色径向光晕 + 长/短星芒」，缓存按颜色复用。
const starTextureCache = new Map<string, { texture: any; canvas: any }>()

// Canvas 2D 支持 8 位十六进制（#rrggbbaa）；不拼 alpha 颜色函数，避免新增
// 硬编码色值棘轮计数（颜色本身仍来自节点色/主题令牌）。
const withAlpha = (color: string, alpha: number): string => {
  const hex = (color || '').trim()
  if (!/^#[0-9a-fA-F]{6}$/.test(hex)) return color
  const a = Math.round(Math.max(0, Math.min(1, alpha)) * 255)
    .toString(16)
    .padStart(2, '0')
  return hex + a
}

// ── 3D 星云：挂在 Three 场景里的 Sprite 团，随相机视角产生视差 ──
// 背景不再铺星点；星云只用低透明度彩色雾团，颜色取主题令牌。
const nebulaTextureCache = new Map<string, { texture: any; canvas: any }>()
let nebulaGroup: any = null
let coreHaloSprite: any = null

const makeNebulaTexture = (color: string, three: any) => {
  const cached = nebulaTextureCache.get(color)
  if (cached) return cached

  const size = 256
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = size
  const ctx = canvas.getContext('2d')!
  // 多团错位径向雾：无星点、无硬边，叠出星云体积感
  const blobs: Array<[number, number, number, number]> = [
    [0.50, 0.50, 0.44, 0.30],
    [0.36, 0.56, 0.30, 0.20],
    [0.64, 0.44, 0.33, 0.18],
    [0.54, 0.64, 0.24, 0.16],
    [0.42, 0.38, 0.22, 0.14],
  ]
  for (const [bx, by, br, alpha] of blobs) {
    const cx = size * bx
    const cy = size * by
    const radius = size * br
    const grad = ctx.createRadialGradient(cx, cy, 0, cx, cy, radius)
    grad.addColorStop(0, withAlpha(color, alpha))
    grad.addColorStop(0.6, withAlpha(color, alpha * 0.5))
    grad.addColorStop(1, withAlpha(color, 0))
    ctx.fillStyle = grad
    ctx.beginPath()
    ctx.arc(cx, cy, radius, 0, Math.PI * 2)
    ctx.fill()
  }

  const texture = new three.CanvasTexture(canvas)
  texture.needsUpdate = true
  const entry = { texture, canvas }
  nebulaTextureCache.set(color, entry)
  return entry
}

const mountNebula = (graph: any, three: any) => {
  const tokens = ['--nr-primary', '--nr-accent', '--nr-accent-secondary', '--nr-primary-light']
  const style = typeof document !== 'undefined'
    ? getComputedStyle(document.documentElement)
    : null
  const palette = tokens
    .map((token) => style?.getPropertyValue(token).trim() ?? '')
    .filter(Boolean)
  const colors = palette.length ? palette : ['white']

  const group = new three.Group()
  // 标记为非图对象：3d-force-graph 的 getGraphBbox 会遍历场景，
  // 不标记就会把星云尺度算进 zoomToFit，导致星系被拉成一个小点。
  group.__graphObjType = 'decor'
  for (let i = 0; i < 9; i++) {
    const color = colors[i % colors.length]
    const { texture } = makeNebulaTexture(color, three)
    const material = new three.SpriteMaterial({
      map: texture,
      transparent: true,
      depthWrite: false,
      depthTest: false,
      blending: three.AdditiveBlending,
      opacity: 0.10 + (i % 3) * 0.035,
    })
    const sprite = new three.Sprite(material)
    // 黄金角散布成盘状：相机绕转时远近层次不同，形成 3D 视差
    const angle = i * 2.399963229728653
    const radius = 150 + (i % 4) * 60
    const y = ((i % 5) - 2) * 38
    const size = 190 + (i % 3) * 80
    sprite.position.set(Math.cos(angle) * radius, y, Math.sin(angle) * radius)
    sprite.scale.set(size, size, 1)
    sprite.renderOrder = -1
    group.add(sprite)
  }
  // 中央核心呼吸光晕：仿深海光球，给星系一个视觉锚点
  const { texture: coreTexture } = makeNebulaTexture(LINK_HIGHLIGHT, three)
  const coreMaterial = new three.SpriteMaterial({
    map: coreTexture,
    transparent: true,
    depthWrite: false,
    depthTest: false,
    blending: three.AdditiveBlending,
    opacity: 0.22,
  })
  const core = new three.Sprite(coreMaterial)
  core.position.set(0, 0, 0)
  core.scale.set(180, 180, 1)
  core.renderOrder = -1
  group.add(core)
  coreHaloSprite = core
  graph.scene().add(group)
  return group
}

// 同心轨道环：强化星系盘结构，低透明度、加色混合，不参与拾取。
let orbitGroup: any = null
const mountOrbitRings = (graph: any, three: any) => {
  const style = typeof document !== 'undefined'
    ? getComputedStyle(document.documentElement)
    : null
  const colors = ['--nr-accent', '--nr-primary', '--nr-primary-light']
    .map((token) => style?.getPropertyValue(token).trim() ?? '')
    .filter(Boolean)
  const palette = colors.length ? colors : ['white']

  const group = new three.Group()
  group.__graphObjType = 'decor'
  ;[90, 150, 215].forEach((radius, ringIndex) => {
    const points: Array<{ x: number; y: number; z: number }> = []
    for (let i = 0; i < 128; i++) {
      const angle = (i / 128) * Math.PI * 2
      points.push({
        x: Math.cos(angle) * radius,
        y: 0,
        z: Math.sin(angle) * radius,
      })
    }
    const geometry = new three.BufferGeometry()
    geometry.setFromPoints(points)
    const material = new three.LineBasicMaterial({
      color: palette[ringIndex % palette.length],
      transparent: true,
      opacity: 0.10 + ringIndex * 0.025,
      blending: three.AdditiveBlending,
      depthWrite: false,
    })
    const ring = new three.LineLoop(geometry, material)
    ring.rotation.x = (ringIndex - 1) * 0.09
    ring.renderOrder = -1
    group.add(ring)
  })
  graph.scene().add(group)
  return group
}

// ── 首次加载径向光点入场：从星系核心向外扩散，2.2s 淡出 ──────
const INTRO_BURST_COUNT = 96
const INTRO_BURST_MS = 2200
let introBurstGroup: any = null
let introBurstPoints: any = null
let introBurstMeta: Array<{ angle: number; radius: number; y: number }> = []
let introBurstStart = 0
const mountIntroBurst = (graph: any, three: any) => {
  if (reducedMotion) return
  const positions = new Float32Array(INTRO_BURST_COUNT * 3)
  const geometry = new three.BufferGeometry()
  geometry.setAttribute('position', new three.BufferAttribute(positions, 3))
  const material = new three.PointsMaterial({
    color: LINK_HIGHLIGHT,
    size: 3.2,
    transparent: true,
    opacity: 0.9,
    depthWrite: false,
    blending: three.AdditiveBlending,
  })
  const points = new three.Points(geometry, material)
  points.__graphObjType = 'decor'
  points.renderOrder = -1
  const group = new three.Group()
  group.__graphObjType = 'decor'
  group.add(points)
  introBurstMeta = Array.from({ length: INTRO_BURST_COUNT }, (_, i) => ({
    angle: (i / INTRO_BURST_COUNT) * Math.PI * 2 + Math.sin(i * 12.9) * 0.3,
    radius: 40 + ((i * 37) % 100) / 100 * 440,
    y: (((i * 13) % 7) - 3) * 3.5,
  }))
  graph.scene().add(group)
  introBurstGroup = group
  introBurstPoints = points
  introBurstStart = typeof performance !== 'undefined' ? performance.now() : Date.now()
}

const disposeIntroBurst = () => {
  if (introBurstGroup) {
    try {
      graph?.scene?.().remove?.(introBurstGroup)
    } catch {
      // 场景已销毁时忽略
    }
    introBurstPoints?.geometry?.dispose?.()
    introBurstPoints?.material?.dispose?.()
  }
  introBurstGroup = null
  introBurstPoints = null
  introBurstMeta = []
}

const disposeSceneDecor = () => {
  disposeIntroBurst()
  if (nebulaGroup) {
    try {
      graph?.scene?.().remove?.(nebulaGroup)
    } catch {
      // 场景已销毁时忽略
    }
    for (const sprite of nebulaGroup.children ?? []) {
      sprite?.material?.map?.dispose?.()
      sprite?.material?.dispose?.()
    }
    nebulaGroup = null
  }
  coreHaloSprite = null
  if (orbitGroup) {
    try {
      graph?.scene?.().remove?.(orbitGroup)
    } catch {
      // 场景已销毁时忽略
    }
    for (const ring of orbitGroup.children ?? []) {
      ring?.geometry?.dispose?.()
      ring?.material?.dispose?.()
    }
    orbitGroup = null
  }
  nebulaTextureCache.clear()
}

// ── Bloom 后处理：星芒/光纤/星云统一泛光 ────────────────────────
// 仅生产渲染器存在时启用；测试桩/无 WebGL 环境静默跳过。
let composer: any = null
let bloomPass: any = null
const setupBloom = async (graph: any, three: any) => {
  if (typeof graph?.renderer !== 'function'
      || typeof graph?.camera !== 'function'
      || typeof graph?.postProcessingComposer !== 'function') return
  try {
    const [{ EffectComposer }, { RenderPass }, { UnrealBloomPass }] = await Promise.all([
      import('three/addons/postprocessing/EffectComposer.js'),
      import('three/addons/postprocessing/RenderPass.js'),
      import('three/addons/postprocessing/UnrealBloomPass.js'),
    ])
    const width = containerRef.value?.clientWidth || 800
    const height = containerRef.value?.clientHeight || 600
    composer = new EffectComposer(graph.renderer())
    composer.addPass(new RenderPass(graph.scene(), graph.camera()))
    bloomPass = new UnrealBloomPass(
      new (three as any).Vector2(width, height), 0.5, 0.4, 0.85,
    )
    composer.addPass(bloomPass)
    graph.postProcessingComposer(composer)
  } catch {
    composer = null
    bloomPass = null
  }
}

// ── 相机缓慢巡航：让星云视差可见；拖拽时暂停，6s 后恢复 ──────────
let cruiseControls: any = null
let cruiseResumeTimer: any = null
let cruiseCleanup: (() => void) | null = null
const setupCruise = (graph: any) => {
  if (reducedMotion || typeof graph?.controls !== 'function') return
  const controls = graph.controls()
  if (!controls) return
  cruiseControls = controls
  controls.autoRotate = true
  controls.autoRotateSpeed = 0.35
  controls.enableDamping = true

  const canvas = typeof graph.renderer === 'function'
    ? graph.renderer()?.domElement
    : null
  if (!canvas) return
  const onPointerDown = () => {
    controls.autoRotate = false
    if (cruiseResumeTimer) clearTimeout(cruiseResumeTimer)
    cruiseResumeTimer = setTimeout(() => {
      controls.autoRotate = true
    }, 6000)
  }
  canvas.addEventListener('pointerdown', onPointerDown)
  cruiseCleanup = () => {
    canvas.removeEventListener('pointerdown', onPointerDown)
    if (cruiseResumeTimer) clearTimeout(cruiseResumeTimer)
    cruiseResumeTimer = null
  }
}

const disposePostFx = () => {
  cruiseCleanup?.()
  cruiseCleanup = null
  cruiseControls = null
  try {
    composer?.dispose?.()
    bloomPass?.dispose?.()
  } catch {
    // 渲染器已销毁时忽略
  }
  composer = null
  bloomPass = null
}

const makeStarTexture = (color: string, three: any) => {
  const cached = starTextureCache.get(color)
  if (cached) return cached

  const size = 128
  const center = size / 2
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = size
  const ctx = canvas.getContext('2d')!
  // 星核用主题的“主色上文字”令牌，避免在画布里另写一套白
  const core = (typeof document !== 'undefined'
    ? getComputedStyle(document.documentElement).getPropertyValue('--nr-text-on-primary').trim()
    : '') || 'white'

  // 核心到外圈的径向光晕：亮核 → 节点色 → 透明
  const glow = ctx.createRadialGradient(center, center, 0, center, center, center)
  glow.addColorStop(0, core)
  glow.addColorStop(0.12, core)
  glow.addColorStop(0.26, color)
  glow.addColorStop(0.58, withAlpha(color, 0.28))
  glow.addColorStop(1, withAlpha(color, 0))
  ctx.fillStyle = glow
  ctx.beginPath()
  ctx.arc(center, center, center, 0, Math.PI * 2)
  ctx.fill()

  // 四长芒 + 四短芒：用透明渐变三角形，避免硬边线条
  ctx.globalCompositeOperation = 'lighter'
  const ray = (angle: number, length: number, width: number) => {
    ctx.save()
    ctx.translate(center, center)
    ctx.rotate(angle)
    const grad = ctx.createLinearGradient(0, 0, 0, -length)
    grad.addColorStop(0, withAlpha(color, 0.95))
    grad.addColorStop(0.45, withAlpha(color, 0.5))
    grad.addColorStop(1, withAlpha(color, 0))
    ctx.fillStyle = grad
    ctx.beginPath()
    ctx.moveTo(-width, 0)
    ctx.lineTo(0, -length)
    ctx.lineTo(width, 0)
    ctx.closePath()
    ctx.fill()
    ctx.restore()
  }
  for (let i = 0; i < 4; i++) ray((Math.PI / 2) * i, center * 0.98, 2.4)
  for (let i = 0; i < 4; i++) ray((Math.PI / 4) + (Math.PI / 2) * i, center * 0.56, 1.4)
  ctx.globalCompositeOperation = 'source-over'

  const texture = new three.CanvasTexture(canvas)
  texture.needsUpdate = true
  const entry = { texture, canvas }
  starTextureCache.set(color, entry)
  return entry
}

// ── 自定义节点对象：星芒 Sprite + 文字 Sprite ────────────────────
// nodeThreeObject 每个节点调用一次；返回 THREE.Group 代替默认球体。
// selected 节点放大＋琥珀色；标签用节点类型对应星芒色。
const makeNodeObject = (node: any, three: any) => {
  const group = new three.Group()
  const isSun = node?.orbitalRole === 'sun'
  const isSelected = node?.id === currentNodeId.value
  const isHovered = node?.id === hoveredNodeId.value
  const isDimmed = !isHovered && !isSelected
    && activeNodeIds.value !== null
    && !activeNodeIds.value.has(String(node?.id ?? ''))
  const baseSize = Number(node?.starSize) || 13
  const starSize = isSelected
    ? (isSun ? 26 : 18)
    : isHovered ? baseSize * 1.2 : isDimmed ? baseSize * 0.7 : baseSize
  const color = isSelected
    ? SELECT_NEURON
    : isSun
      ? LINK_HIGHLIGHT
      : communityColorOf(String(node?.name ?? '')) ?? neuronColor(node)

  const { texture } = makeStarTexture(color, three)
  const starMat = new three.SpriteMaterial({
    map: texture,
    transparent: true,
    depthWrite: false,
    blending: three.AdditiveBlending,
    opacity: isSelected || isHovered ? 1 : isDimmed ? 0.18 : 0.92,
  })
  const star = new three.Sprite(starMat)
  star.scale.set(starSize, starSize, 1)
  group.add(star)

  // 恒星额外一层大光晕，行星只有单层星芒
  if (isSun) {
    const haloMat = new three.SpriteMaterial({
      map: texture,
      transparent: true,
      depthWrite: false,
      blending: three.AdditiveBlending,
      opacity: isDimmed ? 0.08 : 0.22,
    })
    const halo = new three.Sprite(haloMat)
    halo.scale.set(starSize * 2.2, starSize * 2.2, 1)
    group.add(halo)
  }

  // 标签降噪：默认只给恒星显示，行星在悬停/选中时才显示标签
  const label = String(node?.name ?? node?.id ?? '')
  if (label && (isSun || isSelected || isHovered)) {
    const { texture: labelTexture, canvas } = makeLabelSprite(label, three, color)
    const spriteMat = new three.SpriteMaterial({
      map: labelTexture,
      transparent: true,
      depthTest: false,
      opacity: isDimmed ? 0.25 : 1,
    })
    const sprite = new three.Sprite(spriteMat)
    // 缩放比 = canvas 宽高比 × 全局因子（确保文字不压缩变形）
    const scaleFactor = 0.08
    sprite.scale.set(canvas.width * scaleFactor, canvas.height * scaleFactor, 1)
    // 星芒核心上方留出光晕空间，标签不压住星芒
    sprite.position.set(0, starSize * 0.55 + canvas.height * scaleFactor * 0.5 + 2, 0)
    group.add(sprite)
  }

  return group
}

// ── 三臂螺旋星系布局：太阳系单元沿旋臂排布 ─────────────────────
// 每个小单元里度数最高的节点做“恒星”，其余做“行星”绕它运行；
// 各单元的恒星再沿大星系旋臂分布，形成“太阳系 → 银河系”两层结构。
const GALAXY_ARMS = 5
const MAX_SYSTEM_MEMBERS = 12

const galaxyLayout = (nodes: Array<{ id: string; name: string; type: string }>) => {
  const total = Math.max(nodes.length, 1)
  return nodes.map((node, index) => {
    const t = total > 1 ? index / (total - 1) : 0
    const arm = index % GALAXY_ARMS
    const radius = 70 + 330 * Math.pow(t, 0.88)
    const angle = arm * ((Math.PI * 2) / GALAXY_ARMS) + radius * 0.035
    const x = Math.cos(angle) * radius + (((index * 37) % 11) - 5) * 0.9
    const z = Math.sin(angle) * radius + (((index * 53) % 13) - 6) * 0.9
    const y = (((index * 29) % 13) - 6) * (1.2 + t * 2.4)
    return { ...node, x, y, z, fx: x, fy: y, fz: z }
  })
}

const solarLayout = (
  nodes: Array<{ id: string; name: string; type: string }>,
  links: Array<{ source: string; target: string; relation: string }>,
  communities: Array<{ community_id: string; member_labels: string[]; summary_text: string }>,
) => {
  const byId = new Map(nodes.map((node) => [node.id, node]))
  const adjacency = new Map<string, string[]>()
  for (const node of nodes) adjacency.set(node.id, [])
  for (const link of links) {
    const source = linkEndId(link.source)
    const target = linkEndId(link.target)
    if (!source || !target || source === target) continue
    if (!byId.has(source) || !byId.has(target)) continue
    adjacency.get(source)!.push(target)
    adjacency.get(target)!.push(source)
  }
  const degree = (id: string) => adjacency.get(id)?.length ?? 0
  const byDegree = (a: string, b: string) => degree(b) - degree(a) || a.localeCompare(b)

  // 优先用社区作为太阳系单元；社区过大时按 12 个成员切块。
  // 没有社区归属的节点再按“最高度数种子 + 未分配邻居”成团。
  const assigned = new Set<string>()
  const groups: string[][] = []
  const labelToId = new Map<string, string>()
  for (const node of nodes) labelToId.set(String(node.name ?? node.id), node.id)

  for (const community of communities ?? []) {
    const ids = (community.member_labels ?? [])
      .map((label) => labelToId.get(String(label)))
      .filter((id): id is string => Boolean(id) && !assigned.has(id!))
      .sort(byDegree)
    for (let i = 0; i < ids.length; i += MAX_SYSTEM_MEMBERS) {
      const chunk = ids.slice(i, i + MAX_SYSTEM_MEMBERS)
      for (const id of chunk) assigned.add(id)
      groups.push(chunk)
    }
  }
  const remaining = nodes.map((node) => node.id).filter((id) => !assigned.has(id)).sort(byDegree)
  // 无社区归属：孤立节点按 10 个/单元合团；有边节点按 BFS 邻接成团，
  // 尽量把有连接关系的节点放进同一个太阳系，减少跨系统长线。
  const isolated = remaining.filter((id) => degree(id) === 0)
  for (let i = 0; i < isolated.length; i += 10) {
    groups.push(isolated.slice(i, i + 10))
  }
  const connected = remaining.filter((id) => degree(id) > 0).sort(byDegree)
  const unassigned = new Set(connected)
  for (const seed of connected) {
    if (!unassigned.has(seed)) continue
    const group = [seed]
    unassigned.delete(seed)
    const queue = [seed]
    while (queue.length && group.length < MAX_SYSTEM_MEMBERS) {
      const current = queue.shift()!
      const neighbours = (adjacency.get(current) ?? [])
        .filter((id) => unassigned.has(id))
        .sort(byDegree)
      for (const id of neighbours) {
        if (group.length >= MAX_SYSTEM_MEMBERS) break
        group.push(id)
        unassigned.delete(id)
        queue.push(id)
      }
    }
    groups.push(group)
  }

  const systems = groups.map((group) => {
    const sorted = [...group].sort(byDegree)
    return { sunId: sorted[0], planetIds: sorted.slice(1) }
  })
  const sunNodes = systems
    .map((system) => byId.get(system.sunId))
    .filter((node): node is { id: string; name: string; type: string } => Boolean(node))
  const sunPositions = galaxyLayout(sunNodes)
  const positioned = new Map<string, any>()

  systems.forEach((system, systemIndex) => {
    const sun = byId.get(system.sunId)
    const center = sunPositions[systemIndex]
    if (!sun || !center) return
    const sunSize = 20 + Math.min(degree(sun.id), 8) * 0.8
    positioned.set(sun.id, {
      ...sun, ...center, orbitalRole: 'sun', starSize: sunSize, systemIndex,
    })
    system.planetIds.forEach((planetId, planetIndex) => {
      const planet = byId.get(planetId)
      if (!planet) return
      const ring = Math.floor(planetIndex / 6)
      const slot = planetIndex % 6
      const radius = 18 + ring * 14
      const angle = (slot / 6) * Math.PI * 2 + systemIndex * 0.7 + planetIndex * 0.12
      const x = center.x + Math.cos(angle) * radius
      const z = center.z + Math.sin(angle) * radius
      const y = center.y + Math.sin(angle + planetIndex) * (2 + ring * 1.2)
      positioned.set(planet.id, {
        ...planet,
        x, y, z, fx: x, fy: y, fz: z,
        orbitalRole: 'planet',
        starSize: 6.5 + Math.min(degree(planet.id), 6) * 0.45,
        systemIndex,
        // 公转参数：每帧按时间角更新坐标，链接跟随节点位置
        orbitCenter: { x: center.x, y: center.y, z: center.z },
        orbitRadius: radius,
        orbitAngle: angle,
        orbitSpeed: 0.00003 + (planetIndex % 4) * 0.000008,
        orbitRing: ring,
        orbitPhase: planetIndex,
      })
    })
  })
  return positioned
}

// 行星公转：每帧更新节点坐标（含 fx/fy/fz），节点对象与链接随动画循环刷新。
let orbitFrameId = 0
let orbitNodes: any[] = []
const stopOrbit = () => {
  if (orbitFrameId) cancelAnimationFrame(orbitFrameId)
  orbitFrameId = 0
  orbitNodes = []
}
const startOrbit = (nodes: any[]) => {
  stopOrbit()
  if (reducedMotion || typeof requestAnimationFrame !== 'function') return
  orbitNodes = nodes
  const tick = (now: number) => {
    if (disposed) return
    for (const node of orbitNodes) {
      const angle = node.orbitAngle + now * node.orbitSpeed
      const ring = node.orbitRing ?? 0
      const x = node.orbitCenter.x + Math.cos(angle) * node.orbitRadius
      const z = node.orbitCenter.z + Math.sin(angle) * node.orbitRadius
      const y = node.orbitCenter.y + Math.sin(angle + node.orbitPhase) * (2 + ring * 1.2)
      node.x = x
      node.y = y
      node.z = z
      // 固定节点仍随公转更新，避免力导引擎/重排把行星拉回初始点
      node.fx = x
      node.fy = y
      node.fz = z
    }
    if (introBurstPoints) {
      const t = Math.min(1, Math.max(0, (now - introBurstStart) / INTRO_BURST_MS))
      const ease = 1 - Math.pow(1 - t, 2.4)
      const attr = introBurstPoints.geometry?.attributes?.position
      if (attr?.array) {
        for (let i = 0; i < introBurstMeta.length; i++) {
          const meta = introBurstMeta[i]
          attr.array[i * 3] = Math.cos(meta.angle) * meta.radius * ease
          attr.array[i * 3 + 1] = meta.y * ease
          attr.array[i * 3 + 2] = Math.sin(meta.angle) * meta.radius * ease
        }
        attr.needsUpdate = true
      }
      if (introBurstPoints.material) {
        introBurstPoints.material.opacity = Math.max(0, 1 - t) * 0.9
      }
      if (t >= 1) disposeIntroBurst()
    }
    if (coreHaloSprite) {
      const breath = 0.5 + 0.5 * Math.sin(now * 0.0011)
      const scale = 170 + breath * 24
      coreHaloSprite.scale.set(scale, scale, 1)
      if (coreHaloSprite.material) {
        coreHaloSprite.material.opacity = 0.16 + breath * 0.10
      }
    }
    orbitFrameId = requestAnimationFrame(tick)
  }
  orbitFrameId = requestAnimationFrame(tick)
}

// ── 渲染集按类型过滤：边只保留两端都可见的 ────────────────────────
const applyRender = () => {
  const nodes = visibleTypes.value.length
    ? rawNodes.filter((n) => visibleTypes.value.includes(n.type))
    : rawNodes
  const ids = new Set(nodes.map((n) => n.id))
  const links = visibleTypes.value.length
    ? rawLinks.filter((l) => ids.has(l.source) && ids.has(l.target))
    : rawLinks
  void render({ nodes, links })
}

watch(visibleTypes, () => {
  applyRender()
})

watch([() => props.communityOverlayOn, () => props.communities], () => {
  if (rawNodes.length) applyRender()
})

const refetch = async (opts?: { forceFull?: boolean }) => {
  if (!containerRef.value) return
  loading.value = true
  try {
    if (props.ontologyMode) {
      // UO-9：本体关系视图复用同一 3D 画布——关系页→有向边、未绘制链接进卡片计数；
      // 数据来自父级 /studio 的 schema 投影，不再发 /subgraph 请求。
      const view = buildOntologyGraphView(props.ontologyTerms ?? [])
      truncated.value = false
      totalNodes.value = view.nodes.length
      rawNodes = view.nodes.map((n) => ({
        id: n.id, name: n.label, type: n.type, hiddenLinks: n.hiddenLinks,
      }))
      rawLinks = view.edges.map((e) => ({
        source: e.source, target: e.target, relation: e.relation,
      }))
      applyRender()
      if (!currentNodeId.value) currentNodeId.value = ''
      return
    }
    // limit 不在客户端定值：缺省跟全局设置 advanced.graph_studio_limit（高级设置卡），
    // 服务端单点解析（显式参数 > 设置 > 200）；这里带 limit 会造出第二份口径。
    const params: Record<string, unknown> = { hops: hops.value }
    if (!opts?.forceFull) {
      const focus = currentNodeId.value || props.focusId || focusInput.value.trim()
      if (focus) params.focus = focus
    }
    const res: any = await request.get(
      `/knowledge-graph/${props.agentId}/subgraph`, { params })
    const data = res?.data ?? res
    truncated.value = Boolean(data?.truncated)
    totalNodes.value = Number(data?.total_nodes ?? 0)
    rawNodes = (data?.nodes ?? []).map((n: any) => ({
      id: n.id, name: n.label, type: n.type,
    }))
    rawLinks = (data?.edges ?? []).map((e: any) => ({
      source: e.source, target: e.target, relation: e.relation,
    }))
    applyRender()
    if (!currentNodeId.value) currentNodeId.value = ''
  } catch (e: any) {
    message.error(e?.response?.data?.detail || e?.message || t('common.error'))
  } finally {
    loading.value = false
  }
}

const render = async (data: { nodes: Array<{ id: string; name: string; type: string }>; links: Array<{ source: string; target: string; relation: string }> }) => {
  if (!containerRef.value || disposed) return
  const positioned = solarLayout(data.nodes, data.links, props.communities ?? [])
  const nodes = data.nodes.map((node) => positioned.get(node.id) ?? node)
  nodeById = new Map(nodes.map((node: any) => [String(node.id), node]))
  systemOfNode = new Map(nodes.map((node: any) => [String(node.id), node.systemIndex]))
  systemMembers = new Map()
  for (const node of nodes as any[]) {
    if (typeof node.systemIndex !== 'number') continue
    const members = systemMembers.get(node.systemIndex) ?? []
    members.push(String(node.id))
    systemMembers.set(node.systemIndex, members)
  }
  // 互链识别：A→B 与 B→A 同时存在即成对，供弯弧/双脉冲/粗细分析使用。
  const directions = new Set<string>()
  for (const link of data.links) {
    const source = linkEndId(link.source)
    const target = linkEndId(link.target)
    if (source && target && source !== target) directions.add(`${source}>${target}`)
  }
  const nextMutual = new Set<string>()
  for (const link of data.links) {
    const source = linkEndId(link.source)
    const target = linkEndId(link.target)
    if (source && target && directions.has(`${target}>${source}`)) {
      nextMutual.add(orderedPairKey(source, target))
    }
  }
  mutualPairs = nextMutual
  if (focusSystemId.value && !nodeById.has(focusSystemId.value)) focusSystemId.value = ''
  graphRevision.value += 1
  const links = data.links
  empty3d.value = nodes.length === 0
  if (!graph) {
    // 批 W2：记忆化为单 Promise——修前 await import 期间第二次 render
    // 同样通过判空，同一容器 new 两个 ForceGraph3D（WebGL 上下文泄漏）
    if (!initPromise) {
      initPromise = _createGraph()
    }
    await initPromise
  }
  graph.graphData({ nodes, links })
  if (fitTimer) clearTimeout(fitTimer)
  fitPending = nodes.length > 0
  if (fitPending) {
    fitTimer = setTimeout(() => {
      fitTimer = null
      if (disposed || !fitPending) return
      fitPending = false
      fitToView(400)
    }, 120)
  }
  startOrbit(nodes.filter((node: any) => node.orbitalRole === 'planet' && node.orbitCenter))
  refreshSelectionInfo()
}

let initPromise: Promise<void> | null = null
const _createGraph = async () => {
    const mod = await import('3d-force-graph')
    // v1.80 起是类构造 new ForceGraph3D(element)：旧版 Kapsule 双调用
    // ForceGraph3D()(el) 会把 class 当普通函数调，TypeError 后静默空白。
    const ForceGraph3D = (mod as any).default ?? mod
    if (!containerRef.value || disposed) return

    // 动态 import three（3d-force-graph 的 peer dependency，不进主包）
    const threeMod = await import('three')
    const three = threeMod as any

    // 扫光长条：Lathe 纺锤体（中段略粗、两端收细）+ 纵向 alpha 渐变，
    // 沿链接方向定向；配合 Bloom 呈渐隐流光，而不是均匀粗光柱。
    let streakParticle: any = null
    try {
      const stripLength = 12
      const stripRadius = 0.3
      const profile = [
        new three.Vector2(0.02, -stripLength / 2),
        new three.Vector2(stripRadius, -stripLength * 0.34),
        new three.Vector2(stripRadius, stripLength * 0.34),
        new three.Vector2(0.02, stripLength / 2),
      ]
      const particleGeometry = new three.LatheGeometry(profile, 8)
      // Lathe 轴默认 Y，转到 Z 以匹配 lookAt 的链接方向
      particleGeometry.rotateX(Math.PI / 2)
      particleGeometry.userData = { stripLength, stripRadius }

      const gradientCanvas = document.createElement('canvas')
      gradientCanvas.width = 8
      gradientCanvas.height = 128
      const gradientCtx = gradientCanvas.getContext('2d')!
      const gradient = gradientCtx.createLinearGradient(0, 0, 0, 128)
      gradient.addColorStop(0, withAlpha(LINK_PARTICLE, 0))
      gradient.addColorStop(0.18, withAlpha(LINK_PARTICLE, 0.55))
      gradient.addColorStop(0.5, withAlpha(LINK_PARTICLE, 1))
      gradient.addColorStop(0.82, withAlpha(LINK_PARTICLE, 0.55))
      gradient.addColorStop(1, withAlpha(LINK_PARTICLE, 0))
      gradientCtx.fillStyle = gradient
      gradientCtx.fillRect(0, 0, 8, 128)
      const particleTexture = new three.CanvasTexture(gradientCanvas)
      particleTexture.needsUpdate = true

      const particleMaterial = new three.MeshBasicMaterial({
        map: particleTexture,
        transparent: true,
        depthWrite: false,
        blending: three.AdditiveBlending,
      })
      streakParticle = new three.Mesh(particleGeometry, particleMaterial)
    } catch {
      // 自定义粒子失败则退回库默认粒子，不影响图渲染
    }

    try {
      graph = new ForceGraph3D(containerRef.value)
        // 透明画布：星流/星云在 CSS 底层，3D 节点像悬在星系里
        .backgroundColor('rgba(0,0,0,0)')
        // 公转是持续动画：three-forcegraph 只在引擎 tick 时把节点/链接坐标同步到
        // Three 场景对象；默认 cooldownTime=15000 冷却后停 tick，会出现数据坐标仍在
        // 前进但行星画面冻结（15s 卡死）。关闭冷却与 alpha 停机条件；reduced-motion
        // 下无公转，保留默认冷却避免无谓 tick。
        .cooldownTicks(Number.POSITIVE_INFINITY)
        .cooldownTime(reducedMotion ? 15000 : Number.POSITIVE_INFINITY)
        .d3AlphaMin(0)
        // ── 节点：自定义 Group（辉光球体＋常态标签 Sprite） ──
        .nodeThreeObject((node: any) => makeNodeObject(node, three))
        .nodeThreeObjectExtend(false)
        .nodeLabel((node: any) => String(node?.name ?? node?.id ?? ''))
        .onNodeClick((node: any) => {
          const nextId = String(node?.id ?? '')
          currentNodeId.value = nextId
          const previousFocus = focusSystemIndex.value
          const nextSystem = typeof node?.systemIndex === 'number' ? node.systemIndex : null
          // 点恒星＝下钻该太阳系；下钻态里点别的星系节点＝切换下钻目标。
          // 全图态点行星只做选中（链路分析侧栏），不隐藏其他星系。
          if (nextSystem !== null
              && (node?.orbitalRole === 'sun'
                || (previousFocus !== null && previousFocus !== nextSystem))) {
            focusSystemId.value = nextId
          } else if (previousFocus !== null && nextSystem !== previousFocus) {
            focusSystemId.value = ''
          }
          emit('select', nextId, String(node?.name ?? ''))
          refreshSelectionStyles()
          if (previousFocus !== focusSystemIndex.value) fitToView(600)
        })
        // 悬停放大星芒：只改渲染尺寸，不动图数据/螺旋布局
        .onNodeHover((node: any) => {
          const next = String(node?.id ?? '')
          if (next === hoveredNodeId.value) return
          hoveredNodeId.value = next
          if (containerRef.value) containerRef.value.style.cursor = next ? 'pointer' : ''
          refreshSelectionStyles()
        })
        // 点空白两态：聚焦视图里退回全图；全图态至多清节点高亮。
        // 此前无条件 resetToFull——全图态点空白＝刷新图谱（实测 bug）。
        .onBackgroundClick(() => {
          if (focusSystemId.value) {
            exitSystemFocus()
            return
          }
          if (props.focusId || focusInput.value.trim()) {
            resetToFull()
            return
          }
          if (currentNodeId.value) {
            currentNodeId.value = ''
            emit('clear')
            refreshSelectionStyles()
          }
        })
        // 力导冷却后框全图：布局 settled 的包围盒才真实，此时 fit 才能把全部节点入视。
        .onEngineStop(() => {
          if (fitPending) {
            fitPending = false
            if (fitTimer) {
              clearTimeout(fitTimer)
              fitTimer = null
            }
            fitToView()
          }
        })
        // ── 连接线：默认隐藏，悬停/选中节点才显示其关联边 ──
        .linkVisibility((link: any) => {
          const sid = linkEndId(link?.source)
          const tid = linkEndId(link?.target)
          const focusedSystem = focusSystemIndex.value
          if (focusedSystem !== null) {
            return systemOfNode.get(sid) === focusedSystem
              && systemOfNode.get(tid) === focusedSystem
          }
          const focusId = hoveredNodeId.value || currentNodeId.value
          if (!focusId) return false
          return sid === focusId || tid === focusId
        })
        .linkColor(linkColorFor)
        /* 橙色光纤：同太阳系 0.3，跨系统 0.12 弱线；互链更粗、弱关系更细 */
        .linkWidth((link: any) => {
          const source = linkEndId(link?.source)
          const target = linkEndId(link?.target)
          const base = systemOfNode.get(source) === systemOfNode.get(target) ? 0.3 : 0.12
          const mutualBonus = isMutualLink(link) ? 0.06 : 0
          const weakScale = isWeakRelation(link) ? 0.65 : 1
          return (base + mutualBonus) * weakScale
        })
        .linkOpacity(0.8)
        // 强曲率让连线像绕星系中心的轨道弧；互链弯弧更大，两条对向边不重叠
        .linkCurvature((link: any) => isMutualLink(link) ? 0.68 : 0.42)
        // ── 白色长条扫光：每条链接独立相位/速度，缓慢滑过；互链双脉冲 ──
        .linkDirectionalParticles((link: any) => isMutualLink(link) ? 2 : 1)
        .linkDirectionalParticleSpeed((link: any) => {
          const speed = 0.004 + linkHash(link) * 0.004
          return isMutualLink(link) ? speed * 1.25 : speed
        })
        .linkDirectionalParticleOffset(linkHash)
        .linkDirectionalParticleWidth(1.0)
        .linkDirectionalParticleColor(LINK_PARTICLE)
        .linkDirectionalParticleThreeObject(() => streakParticle)
        // ── 方向箭头：弱关系箭头更短，落点在目标端 ──
        .linkDirectionalArrowLength((link: any) => isWeakRelation(link) ? 1.4 : 2.2)
        .linkDirectionalArrowRelPos(1)
        .linkDirectionalArrowColor(linkColorFor)
        // ── 灯光：暗场点光＋环境光（辉光材质需要） ──
        .lights([
          new three.AmbientLight(0x1a1a2e, Math.PI * 0.5),
          new three.DirectionalLight(0x00e5ff, 0.4 * Math.PI),
          // 暖色补光：link 是受光照的 Lambert 材质，纯青/紫光会把橙色乘成绿色
          new three.DirectionalLight(0xffd9b0, 0.85 * Math.PI),
          new three.PointLight(0x7c4dff, Math.PI * 0.3, 500),
        ])
      // backgroundColor 的 rgba 透明在部分 three 版本仍会先清黑；显式清 alpha 兜底。
      try {
        const renderer = typeof graph.renderer === 'function' ? graph.renderer() : null
        renderer?.setClearAlpha?.(0)
      } catch {
        // 渲染器未暴露/桩实现：保持链上 backgroundColor 的透明语义
      }
      nebulaGroup = mountNebula(graph, three)
      orbitGroup = mountOrbitRings(graph, three)
      mountIntroBurst(graph, three)
      // 景深雾：远处节点/星云淡入暗场，避免全图等亮度的平面感
      const bgDeep = typeof document !== 'undefined'
        ? getComputedStyle(document.documentElement).getPropertyValue('--nr-bg-deep').trim()
        : ''
      graph.scene().fog = new (three as any).FogExp2(bgDeep || 'black', 0.0016)
      await setupBloom(graph, three)
      setupCruise(graph)
      if (containerRef.value.clientWidth) {
        graph.width(containerRef.value.clientWidth)
        graph.height(containerRef.value.clientHeight)
      }
      // 星系盘在 XZ 平面；给相机一个俯角，否则默认视角只看到一条边缘线。
      // zoomToFit 会保持当前视线方向，只调整距离。
      graph.cameraPosition({ x: 0, y: 260, z: 420 }, { x: 0, y: 0, z: 0 }, 0)
    } catch (e: any) {
      // 渲染器初始化失败（WebGL 缺席/依赖形状变化）落可见提示，不静默空白。
      message.error(e?.message || t('common.error'))
      empty3d.value = true
      return
    }
}

watch(() => props.focusId, (next) => {
  if (next) {
    currentNodeId.value = next
    focusInput.value = ''
    void refetch()
  }
})

watch(hops, () => {
  void refetch()
})

watch([() => props.ontologyMode, () => props.ontologyTerms], () => {
  visibleTypes.value = []
  currentNodeId.value = ''
  focusSystemId.value = ''
  void refetch()
}, { deep: true })

const resetToFull = () => {
  // 焦点三处状态一起清：内部焦点、手动输入、父组件选中态——
  // 漏任何一处，下一次 refetch 都会带着旧 focus 又回到邻域视图。
  currentNodeId.value = ''
  focusInput.value = ''
  focusSystemId.value = ''
  emit('clear')
  refreshSelectionStyles()
  // forceFull：emit('clear') 后父级 prop 同步晚于本次请求，若读 props.focusId
  // 会把原聚焦视图原样拉回来——「回到全图」按钮与点空白退出同根因。
  void refetch({ forceFull: true })
}

// 退出太阳系下钻：清掉下钻锚点与选中态，镜头平滑回到全图。
// 若当前处于父级聚焦子图（点节点触发了 focusId 重拉），需要拉回完整图；
// 纯全图本地下钻则直接复用现有数据，不额外发请求。
const exitSystemFocus = () => {
  if (!focusSystemId.value) return
  const needsFullRefetch = Boolean(props.focusId || focusInput.value.trim())
  focusSystemId.value = ''
  currentNodeId.value = ''
  hoveredNodeId.value = ''
  emit('clear')
  refreshSelectionStyles()
  fitToView(600)
  if (needsFullRefetch) void refetch({ forceFull: true })
}

// Esc：优先退出太阳系下钻；否则清掉当前节点选中。
const handleExplorerKeydown = (event: KeyboardEvent) => {
  if (event.key !== 'Escape') return
  if (focusSystemId.value) {
    exitSystemFocus()
    return
  }
  if (currentNodeId.value) {
    currentNodeId.value = ''
    hoveredNodeId.value = ''
    emit('clear')
    refreshSelectionStyles()
  }
}

const handleResize = () => {
  if (graph && containerRef.value) {
    const width = containerRef.value.clientWidth
    const height = containerRef.value.clientHeight
    graph.width(width)
    graph.height(height)
    composer?.setSize?.(width, height)
    bloomPass?.setSize?.(width, height)
    // 视口尺寸变了（含全屏切换派发的 resize）：重框全图，否则仍按旧包围盒裁节点。
    fitToView(200)
  }
}

onMounted(async () => {
  window.addEventListener('resize', handleResize)
  window.addEventListener('keydown', handleExplorerKeydown)
  await refetch()
  handleResize()
})

onBeforeUnmount(() => {
  disposed = true
  if (fitTimer) {
    clearTimeout(fitTimer)
    fitTimer = null
  }
  stopOrbit()
  if (containerRef.value) containerRef.value.style.cursor = ''
  labelTextureCache.clear()
  starTextureCache.clear()
  disposeSceneDecor()
  disposePostFx()
  window.removeEventListener('resize', handleResize)
  window.removeEventListener('keydown', handleExplorerKeydown)
  try {
    graph?._destructor?.()
  } catch {
    // WebGL 上下文释放失败不阻断页面卸载
  }
  graph = null
})
</script>

<style scoped>
.explorer3d-wrap {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: var(--nr-space-sm);
  height: 100%;
}

.explorer3d-toolbar {
  display: flex;
  align-items: center;
  gap: var(--nr-space-sm);
  /* 不随父级伸缩：高度自留，剩余全给画布；窄屏换行不挤压画布宽度。 */
  flex: none;
  flex-wrap: wrap;
}

.focus-input {
  max-width: 240px;
}

.hops-select {
  width: 76px;
}

/* 类型筛选：窄面板里不许缩到 min-content——否则下拉跟着触发器变窄，
   「暂无数据」会一字一行竖排（用户实测截图）。给稳定弹性宽度。 */
.types-select {
  flex: 1 1 200px;
  min-width: 200px;
  max-width: 340px;
}

.hop-label {
  opacity: 0.7;
  font-size: 12px;
}

.explorer3d-stage {
  position: relative;
  /* 画布容器：3D 星云与节点同域叠放，边界/圆角只在这一层收口。 */
  flex: 1;
  min-height: 0;
  border: 1px solid var(--nr-glass-border);
  border-radius: var(--nr-radius-md, 12px);
  overflow: hidden;
  isolation: isolate;
  background: var(--nr-bg-inset-deep);
}

.explorer3d-canvas {
  position: absolute;
  inset: 0;
  z-index: 1;
  width: 100%;
  height: 100%;
  min-height: 0;
  /* 3D 画布透明：星流/星云从底下透出，节点像悬在星系中。 */
  background: transparent;
  overflow: hidden;
}

/* 边缘暗角：把画布与页面背景接起来，避免星云在边框处硬切。 */
.explorer3d-vignette {
  position: absolute;
  inset: 0;
  z-index: 2;
  pointer-events: none;
  background: radial-gradient(ellipse at center, transparent 48%, var(--nr-bg-deep) 100%);
  opacity: 0.55;
}

.explorer3d-focus-bar {
  position: absolute;
  top: 10px;
  left: 12px;
  z-index: 4;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 8px;
  border: 1px solid var(--nr-glass-border);
  border-radius: 999px;
  background: var(--nr-bg-overlay);
  backdrop-filter: blur(10px);
}

.explorer3d-focus-chip {
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.04em;
  color: var(--nr-accent);
}

.explorer3d-analysis {
  position: absolute;
  top: 10px;
  right: 12px;
  z-index: 4;
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 210px;
  max-height: calc(100% - 20px);
  overflow: auto;
  padding: 10px 12px;
  border: 1px solid var(--nr-glass-border);
  border-radius: var(--nr-radius-md, 12px);
  background: var(--nr-bg-overlay);
  backdrop-filter: blur(10px);
  color: var(--nr-text-primary);
  font-size: 12px;
}

.analysis-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.analysis-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 600;
  font-size: 13px;
}

.analysis-type {
  flex: none;
  color: var(--nr-text-tertiary);
  font-size: 11px;
}

.analysis-title,
.analysis-subtitle {
  color: var(--nr-text-tertiary);
  font-size: 11px;
}

.analysis-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  color: var(--nr-text-secondary);
}

.analysis-neighbors {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.analysis-neighbor {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 4px 6px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: var(--nr-glass-bg);
  color: var(--nr-text-primary);
  font-size: 12px;
  cursor: pointer;
  text-align: left;
}

.analysis-neighbor:hover {
  border-color: var(--nr-glass-border-hover);
  background: var(--nr-glass-bg-hover);
}

.neighbor-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.neighbor-dir {
  flex: none;
  color: var(--nr-text-tertiary);
  font-size: 10px;
}

.explorer3d-empty {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  pointer-events: none;
}
</style>
