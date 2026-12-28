/**
 * K07/K08/K09 回归：社区检索入口接线、预览快照失效、策略能力状态展示。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import KnowledgePage from '@/pages/KnowledgePage.vue'
import * as knowledgeApi from '@/api/modules/knowledge'
import * as ontologyApi from '@/api/modules/ontology'
import { message } from 'ant-design-vue'

const api = vi.hoisted(() => ({
  getKnowledgeNodes: vi.fn().mockResolvedValue({ data: { items: [], total: 0 } }),
  searchKnowledge: vi.fn().mockResolvedValue({ data: { items: [], total: 0 } }),
  createKnowledgeNode: vi.fn(),
  updateKnowledgeNode: vi.fn(),
  deleteKnowledgeNode: vi.fn(),
  hybridKnowledgeSearch: vi.fn(),
  shareKnowledgeNode: vi.fn(),
  publishKnowledgeCopy: vi.fn(),
  listKnowledgeCopies: vi.fn().mockResolvedValue({ data: [] }),
  recallKnowledgeCopy: vi.fn(),
  listKnowledgeCopyRequests: vi.fn().mockResolvedValue({ data: [] }),
  decideKnowledgeCopyRequest: vi.fn(),
  submitKnowledgeToPublic: vi.fn(),
  listPublicSubmissions: vi.fn().mockResolvedValue({ data: [] }),
  reviewKnowledgePublic: vi.fn(),
  listKbConfigs: vi.fn().mockResolvedValue({ data: { configs: [] } }),
  createKbConfig: vi.fn(),
  deleteKbConfig: vi.fn(),
  listKbCollections: vi.fn().mockResolvedValue({ data: { collections: [] } }),
  createKbCollection: vi.fn(),
  deleteKbCollection: vi.fn(),
  listKnowledgeChunks: vi.fn().mockResolvedValue({ data: [] }),
  listKnowledgeChunkRevisions: vi.fn().mockResolvedValue({ data: [] }),
  updateKnowledgeChunk: vi.fn(),
  previewChunking: vi.fn(),
  listIngressTasks: vi.fn().mockResolvedValue({ data: { tasks: [], stats: {} } }),
  getIngressTask: vi.fn().mockResolvedValue({ data: { spans: [] } }),
  cancelIngressTask: vi.fn(),
  listDeletedKnowledge: vi.fn().mockResolvedValue({ data: [] }),
  listKnowledgeConflicts: vi.fn().mockResolvedValue({ data: [] }),
  resolveKnowledgeConflict: vi.fn().mockResolvedValue({ code: 0 }),
  listKnowledgeCategories: vi.fn().mockResolvedValue({ data: [] }),
  listKnowledgeRevisions: vi.fn().mockResolvedValue({ data: [] }),
  syncKbConfig: vi.fn().mockResolvedValue({ data: { upserted: 0, deleted: 0, failed: 0 } }),
  listResolutionReviews: vi.fn().mockResolvedValue({ data: [] }),
  resolveResolutionReview: vi.fn(),
  runEntityResolution: vi.fn(),
  listMcpSources: vi.fn().mockResolvedValue({ data: { items: [] } }),
  probeMcpTools: vi.fn().mockResolvedValue({ data: { tools: [] } }),
  createMcpSource: vi.fn(),
  updateMcpSource: vi.fn(),
  pullMcpSource: vi.fn(),
  deleteMcpSource: vi.fn(),
  importKnowledgeFile: vi.fn(),
  importKnowledgeFromUrl: vi.fn(),
  requestConflictLlmAdvice: vi.fn(),
  restoreKnowledgeNode: vi.fn(),
  rollbackKnowledgeRevision: vi.fn(),
  listIdentityReviews: vi.fn().mockResolvedValue({ data: [] }),
  resolveIdentityReview: vi.fn(),
  scanIdentityReviews: vi.fn(),
  getKnowledgePage: vi.fn(),
}))

vi.mock('@/api/modules/knowledge', () => api)
vi.mock('@/api/modules/ontology', () => ({
  listChunkStrategies: vi.fn().mockResolvedValue({ data: [] }),
  searchCommunityGraph: vi.fn().mockResolvedValue({ data: [] }),
  getOntologyBlockingStats: vi.fn().mockResolvedValue({ data: {} }),
  getOntologyConflictPolicy: vi.fn().mockResolvedValue({ data: {} }),
  listOntologyTerms: vi.fn().mockResolvedValue({ data: { items: [], total: 0 } }),
}))
vi.mock('@/api', () => ({ request: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() } }))
vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ user: { id: 'u-9', username: 'root', role: 'admin' } }),
}))
vi.mock('@/composables/useAgentPage', () => ({
  useAgentPage: () => ({ agentId: { value: 'default' } }),
}))
vi.mock('ant-design-vue', () => ({
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
  Modal: { confirm: vi.fn(), info: vi.fn() },
}))

const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  missingWarn: false,
  fallbackWarn: false,
  messages: {
    'zh-CN': {
      knowledge: {
        title: '知识库',
        searchPlaceholder: '搜索知识内容...',
        searchError: '搜索失败',
        communityModeDefault: '缺省检索（四路 RRF）',
        communityModeGlobal: '社区摘要检索',
        communityModeDrift: '邻域漂移检索',
        communityModePlaceholder: '检索模式',
        previewEmpty: '请先填写内容再预览切分',
        previewBtn: '切分预览',
        chunkStrategyPlaceholder: '切块策略',
        chunkStrategyNotSupported: '后端暂不支持',
        chunkStrategyDisabled: '已停用',
        previewResult: '子块 {children} · 父块 {parents}（块宽 {maxChars}）',
      },
      common: { noData: '暂无数据' },
    },
  },
})

const passthrough = { template: '<div><slot /></div>' }
const stubs = {
  GlassPanel: passthrough,
  GlassButton: { props: ['variant', 'size', 'loading'], emits: ['click'], template: '<button @click="$emit(\'click\')"><slot /></button>' },
  KnowledgeSubjectSourceIdsPanel: true,
  AnnotationDrawer: true,
  KnowledgeLineageDrawer: true,
  CategoryManagerModal: true,
  'router-link': true,
  'a-table': { props: ['dataSource', 'columns'], template: '<div class="ant-table"></div>' },
  'a-modal': { props: ['open', 'title'], template: '<div v-if="open" class="ant-modal"><slot/></div>' },
  'a-form': passthrough,
  'a-form-item': passthrough,
  'a-input': passthrough,
  'a-textarea': { props: ['value'], emits: ['update:value'], template: '<textarea :value="value" @input="$emit(\'update:value\',$event.target.value)" />' },
  'a-select': { props: ['value', 'options', 'mode'], emits: ['update:value'], template: '<select :value="value"><option v-for="o in options || []" :key="o.value" :value="o.value" :disabled="o.disabled">{{ o.label }}</option></select>' },
  'a-button': { props: ['type', 'size', 'danger'], emits: ['click'], template: '<button @click="$emit(\'click\')"><slot /></button>' },
  'a-tag': passthrough,
  'a-space': passthrough,
  'a-alert': passthrough,
  'a-spin': passthrough,
  'a-checkbox': passthrough,
  'a-radio-group': passthrough,
  'a-radio-button': passthrough,
  'a-divider': true,
  'a-popconfirm': passthrough,
  'a-empty': true,
  'a-list': passthrough,
  'a-list-item': passthrough,
  'a-list-item-meta': passthrough,
  'a-upload-dragger': passthrough,
  'a-upload': passthrough,
  'a-switch': true,
  'a-input-number': true,
  'a-input-password': true,
  'a-input-search': passthrough,
  'a-popover': passthrough,
  'a-badge': passthrough,
  'a-drawer': passthrough,
  'a-tabs': passthrough,
  'a-tab-pane': passthrough,
  'a-card': passthrough,
  'a-collapse': passthrough,
  'a-collapse-panel': passthrough,
  'a-descriptions': passthrough,
  'a-descriptions-item': passthrough,
  'a-tooltip': passthrough,
  'a-result': passthrough,
  'a-steps': passthrough,
  'a-step': passthrough,
  'a-timeline': passthrough,
  'a-timeline-item': passthrough,
  'a-tree': passthrough,
  'a-transfer': passthrough,
  'a-pagination': true,
  'a-menu': passthrough,
  'a-menu-item': passthrough,
  'a-layout': passthrough,
  'a-layout-header': passthrough,
  'a-layout-content': passthrough,
  'a-layout-sider': passthrough,
  'a-breadcrumb': passthrough,
  'a-breadcrumb-item': passthrough,
  'a-dropdown': passthrough,
  'a-avatar': true,
  'a-progress': true,
  'a-statistic': true,
  'a-empty-state': true,
}

function mountPage() {
  return mount(KnowledgePage, { global: { plugins: [i18n], stubs } })
}

beforeEach(() => {
  vi.clearAllMocks()
  ;(ontologyApi.listChunkStrategies as any).mockResolvedValue({ data: [] })
  ;(ontologyApi.searchCommunityGraph as any).mockResolvedValue({ data: [] })
  ;(knowledgeApi.getKnowledgeNodes as any).mockResolvedValue({ data: { items: [], total: 0 } })
  ;(knowledgeApi.listKnowledgeCategories as any).mockResolvedValue({ data: [] })
  ;(knowledgeApi.listPublicSubmissions as any).mockResolvedValue({ data: [] })
  ;(knowledgeApi.listKbConfigs as any).mockResolvedValue({ data: { configs: [] } })
  ;(knowledgeApi.listKbCollections as any).mockResolvedValue({ data: { collections: [] } })
  ;(knowledgeApi.listMcpSources as any).mockResolvedValue({ data: { items: [] } })
  ;(knowledgeApi.listIngressTasks as any).mockResolvedValue({ data: { tasks: [], stats: {} } })
  ;(knowledgeApi.listDeletedKnowledge as any).mockResolvedValue({ data: [] })
  ;(knowledgeApi.listKnowledgeConflicts as any).mockResolvedValue({ data: [] })
  ;(knowledgeApi.listResolutionReviews as any).mockResolvedValue({ data: [] })
})

describe('KnowledgePage K07/K08/K09', () => {
  it('K07 检索模式位于页头并触发社区检索，渲染结果/空态/错误', async () => {
    const wrapper = mountPage()
    await flushPromises()
    const vm = wrapper.vm as any
    expect(wrapper.find('[data-testid="community-mode-select"]').exists()).toBe(true)
    expect(wrapper.find('.ant-modal [data-testid="community-mode-select"]').exists()).toBe(false)

    vm.searchQuery = '订单'
    vm.communityMode = 'global'
    ;(ontologyApi.searchCommunityGraph as any).mockResolvedValueOnce({
      data: [{ community_id: 'c-1', score: 2, summary: '订单社区摘要', labels: ['订单'] }],
    })
    await vm.handleSearch()
    await flushPromises()
    expect(ontologyApi.searchCommunityGraph).toHaveBeenCalledWith('订单', 'global', expect.any(Number))
    expect(wrapper.find('[data-testid="community-hit"]').text()).toContain('订单社区摘要')

    ;(ontologyApi.searchCommunityGraph as any).mockResolvedValueOnce({ data: [] })
    await vm.handleSearch()
    await flushPromises()
    expect(wrapper.find('[data-testid="community-empty"]').text()).toContain('暂无数据')

    ;(ontologyApi.searchCommunityGraph as any).mockRejectedValueOnce(new Error('boom'))
    await vm.handleSearch()
    await flushPromises()
    expect(wrapper.find('[data-testid="community-error"]').exists()).toBe(true)
    expect(message.error).toHaveBeenCalled()
    wrapper.unmount()
  })

  it('K08 迟到预览被丢弃，切换记录与失败清空旧预览', async () => {
    const wrapper = mountPage()
    await flushPromises()
    const vm = wrapper.vm as any
    vm.openCreateModal()
    vm.form.content = 'A 正文'
    let resolveA: any
    const deferred = new Promise((res) => { resolveA = res })
    ;(knowledgeApi.previewChunking as any).mockReturnValueOnce(deferred)
    const pending = vm.handlePreviewChunking()
    vm.form.content = 'B 正文'
    resolveA({ data: { children: [{ index: 0, content: 'A' }], parents: [], max_chars: 800 } })
    await pending
    await flushPromises()
    expect(vm.previewResult).toBeNull()

    ;(knowledgeApi.previewChunking as any).mockResolvedValueOnce({
      data: { children: [{ index: 0, content: 'B' }], parents: [], max_chars: 800 },
    })
    await vm.handlePreviewChunking()
    await flushPromises()
    expect(vm.previewResult).not.toBeNull()

    vm.editItem({ id: 'kb-2', title: 't2', category: 'c', content: 'C 正文' })
    expect(vm.previewResult).toBeNull()

    ;(knowledgeApi.previewChunking as any).mockResolvedValueOnce({
      data: { children: [{ index: 0, content: 'C' }], parents: [], max_chars: 800 },
    })
    await vm.handlePreviewChunking()
    await flushPromises()
    expect(vm.previewResult).not.toBeNull()
    ;(knowledgeApi.previewChunking as any).mockRejectedValueOnce(new Error('preview failed'))
    await vm.handlePreviewChunking()
    await flushPromises()
    expect(vm.previewResult).toBeNull()
    wrapper.unmount()
  })

  it('K09 策略选项标注并禁用不支持/已停用策略', async () => {
    ;(ontologyApi.listChunkStrategies as any).mockResolvedValueOnce({
      data: [
        { strategy_id: 'para', kind: 'paragraph', params: {}, enabled: true, supported: true, status: 'supported' },
        { strategy_id: 'sem', kind: 'semantic', params: {}, enabled: true, supported: false, status: 'not_supported' },
        { strategy_id: 'off', kind: 'fixed', params: { maxChars: 5 }, enabled: false, supported: true, status: 'supported' },
      ],
    })
    const wrapper = mountPage()
    await flushPromises()
    const options = (wrapper.vm as any).chunkStrategyOptions
    expect(options[0].disabled).toBe(false)
    expect(options[1].disabled).toBe(true)
    expect(options[1].label).toContain('后端暂不支持')
    expect(options[2].disabled).toBe(true)
    expect(options[2].label).toContain('已停用')
    wrapper.unmount()
  })
})
