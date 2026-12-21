/**
 * UO-5 前端适配判据：分类审核员可见待审面板 + 页面术语链接 + 页面视图。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { ref } from 'vue'
import KnowledgePage from '@/pages/KnowledgePage.vue'

const {
  getKnowledgeNodes,
  listKnowledgeCategories,
  listPublicSubmissions,
  reviewKnowledgePublic,
  createKnowledgeNode,
  updateKnowledgeNode,
  getKnowledgePage,
  listOntologyTerms,
} = vi.hoisted(() => ({
  getKnowledgeNodes: vi.fn(),
  listKnowledgeCategories: vi.fn(),
  listPublicSubmissions: vi.fn(),
  reviewKnowledgePublic: vi.fn(),
  createKnowledgeNode: vi.fn(),
  updateKnowledgeNode: vi.fn(),
  getKnowledgePage: vi.fn(),
  listOntologyTerms: vi.fn(),
}))

vi.mock('@/api/modules/knowledge', async (importOriginal) => {
  const actual = await importOriginal<any>()
  return {
    ...actual,
    getKnowledgeNodes,
    listKnowledgeCategories,
    listPublicSubmissions,
    reviewKnowledgePublic,
    createKnowledgeNode,
    updateKnowledgeNode,
    getKnowledgePage,
    searchKnowledge: vi.fn(),
    deleteKnowledgeNode: vi.fn(),
    hybridKnowledgeSearch: vi.fn(),
    shareKnowledgeNode: vi.fn(),
    submitKnowledgeToPublic: vi.fn(),
    listKbConfigs: vi.fn().mockResolvedValue({ data: { configs: [] } }),
    createKbConfig: vi.fn(),
    deleteKbConfig: vi.fn(),
    listKbCollections: vi.fn().mockResolvedValue({ data: { collections: [] } }),
    createKbCollection: vi.fn(),
    deleteKbCollection: vi.fn(),
    syncKbConfig: vi.fn(),
    listKnowledgeChunks: vi.fn().mockResolvedValue({ data: [] }),
    updateKnowledgeChunk: vi.fn(),
    listKnowledgeChunkRevisions: vi.fn().mockResolvedValue({ data: [] }),
    previewChunking: vi.fn(),
    listIngressTasks: vi.fn().mockResolvedValue({ data: { tasks: [], stats: {} } }),
    getIngressTask: vi.fn(),
    cancelIngressTask: vi.fn(),
    listMcpSources: vi.fn().mockResolvedValue({ data: { items: [] } }),
    probeMcpTools: vi.fn(),
    createMcpSource: vi.fn(),
    updateMcpSource: vi.fn(),
    pullMcpSource: vi.fn(),
    deleteMcpSource: vi.fn(),
    importKnowledgeFile: vi.fn(),
    importKnowledgeFromUrl: vi.fn(),
    listKnowledgeConflicts: vi.fn().mockResolvedValue({ data: { items: [] } }),
    resolveKnowledgeConflict: vi.fn(),
    requestConflictLlmAdvice: vi.fn(),
    listDeletedKnowledge: vi.fn().mockResolvedValue({ data: { items: [] } }),
    restoreKnowledgeNode: vi.fn(),
    listKnowledgeVersions: vi.fn().mockResolvedValue({ data: [] }),
    rollbackKnowledgeRevision: vi.fn(),
    listKnowledgeRevisions: vi.fn().mockResolvedValue({ data: [] }),
    listResolutionReviews: vi.fn().mockResolvedValue({ data: { items: [] } }),
    resolveResolutionReview: vi.fn(),
    runEntityResolution: vi.fn(),
    listIdentityReviews: vi.fn().mockResolvedValue({ data: { items: [] } }),
    resolveIdentityReview: vi.fn(),
    scanIdentityReviews: vi.fn(),
    publishKnowledgeCopy: vi.fn(),
    listKnowledgeCopies: vi.fn().mockResolvedValue({ data: { items: [] } }),
    recallKnowledgeCopy: vi.fn(),
    listKnowledgeCopyRequests: vi.fn().mockResolvedValue({ data: { items: [] } }),
    decideKnowledgeCopyRequest: vi.fn(),
  }
})

vi.mock('@/api/modules/ontology', async (importOriginal) => {
  const actual = await importOriginal<any>()
  return {
    ...actual,
    listOntologyTerms,
    listChunkStrategies: vi.fn().mockResolvedValue({ data: { items: [] } }),
    searchCommunityGraph: vi.fn(),
    getOntologyBlockingStats: vi.fn().mockResolvedValue({ data: null }),
    getOntologyConflictPolicy: vi.fn().mockResolvedValue({ data: {} }),
  }
})

vi.mock('@/api', () => ({
  request: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ user: { id: 'u-rev1', username: 'rev1', role: 'user' } }),
}))

vi.mock('@/composables/useAgentPage', () => ({
  useAgentPage: () => ({ agentId: ref('default') }),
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
        title: '知识库', adminReview: '公共库审核', reviewEmpty: '暂无待审',
        reviewApprove: '通过', reviewReject: '拒绝', create: '新建',
        linkedTerms: '关联术语', linkedTermsPlaceholder: '选择本体术语',
        pageViewBtn: '页面', pageViewTitle: '知识页面视图', pageViewError: '页面视图读取失败',
        itemCategory: '分类', itemTitle: '标题', itemContent: '内容', itemTags: '标签',
        itemAuthor: '作者', itemGeo: '坐标', colTitle: '标题', colCategory: '分类',
        colVisibility: '可见性', colContent: '内容', colCreated: '创建时间',
        colModified: '修改时间', colActions: '操作', filterCategory: '分类',
        export: '导出', import: '导入', remoteConfig: '远程配置', createItem: '新建条目',
      },
      common: { noData: '暂无数据', create: '新建', edit: '编辑', delete: '删除', cancel: '取消', save: '保存' },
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
  'a-table': {
    props: ['dataSource', 'columns'],
    template: `<div class="ant-table"><div v-for="r in dataSource || []" :key="r.id" class="ant-table-row"><template v-for="c in columns || []" :key="c.key"><slot name="bodyCell" :column="c" :record="r" /></template></div></div>`,
  },
  'a-modal': { props: ['open', 'title'], template: '<div v-if="open" class="ant-modal"><slot/></div>' },
  'a-form': passthrough,
  'a-form-item': { props: ['label'], template: '<div class="form-item" :data-label="label"><slot/></div>' },
  'a-input': { props: ['value'], emits: ['update:value'], template: '<input :value="value" @input="$emit(\'update:value\',$event.target.value)" />' },
  'a-textarea': { props: ['value'], emits: ['update:value'], template: '<textarea :value="value" @input="$emit(\'update:value\',$event.target.value)" />' },
  'a-select': { props: ['value', 'options', 'mode'], emits: ['update:value'], template: '<select :multiple="mode===\'multiple\'" :value="value" @change="$emit(\'update:value\',$event.target.value)"><option v-for="o in options || []" :key="o.value" :value="o.value">{{ o.label }}</option></select>' },
  'a-button': { props: ['type', 'size', 'danger'], emits: ['click'], template: '<button @click="$emit(\'click\')"><slot /></button>' },
  'a-tag': passthrough, 'a-space': passthrough, 'a-alert': passthrough, 'a-spin': passthrough,
  'a-checkbox': passthrough, 'a-radio-group': passthrough, 'a-radio-button': passthrough,
  'a-divider': true, 'a-popconfirm': passthrough, 'a-empty': true,
  'a-list': { props: ['dataSource'], template: '<div class="ant-list"><template v-for="(item, index) in dataSource || []" :key="index"><slot name="renderItem" :item="item" /></template></div>' },
  'a-list-item': { template: '<div class="ant-list-item"><slot /><div class="ant-list-actions"><slot name="actions" /></div></div>' },
  'a-list-item-meta': { props: ['title', 'description'], template: '<div class="ant-list-item-meta"><span class="ant-list-item-meta-title">{{ title }}</span><span class="ant-list-item-meta-description">{{ description }}</span></div>' },
  'a-upload-dragger': passthrough, 'a-upload': passthrough,
  'a-switch': true, 'a-input-number': true, 'a-input-password': true, 'a-popover': passthrough,
  'a-badge': passthrough, 'a-drawer': passthrough, 'a-tabs': passthrough, 'a-tab-pane': passthrough,
  'a-card': passthrough, 'a-collapse': passthrough, 'a-collapse-panel': passthrough,
  'a-descriptions': passthrough, 'a-descriptions-item': passthrough, 'a-tooltip': passthrough,
  'a-result': passthrough, 'a-steps': passthrough, 'a-step': passthrough, 'a-timeline': passthrough,
  'a-timeline-item': passthrough, 'a-tree': passthrough, 'a-transfer': passthrough,
  'a-pagination': true, 'a-menu': passthrough, 'a-menu-item': passthrough,
  'a-layout': passthrough, 'a-layout-header': passthrough, 'a-layout-content': passthrough,
  'a-layout-sider': passthrough, 'a-breadcrumb': passthrough, 'a-breadcrumb-item': passthrough,
  'a-dropdown': passthrough, 'a-avatar': true, 'a-progress': true, 'a-statistic': true,
  'a-empty-state': true,
}

function mountPage() {
  return mount(KnowledgePage, { global: { plugins: [i18n], stubs } })
}

beforeEach(() => {
  vi.clearAllMocks()
  getKnowledgeNodes.mockResolvedValue({ data: { items: [], total: 0 } })
  listKnowledgeCategories.mockResolvedValue({
    data: [{ category_id: 'finance', name: '财务', is_active: true, reviewer_ids: ['u-rev1'] }],
  })
  listPublicSubmissions.mockResolvedValue({
    data: [{ id: 'k-pending', knowledge_id: 'k-pending', title: '待审页', content: '正文', category: 'finance' }],
  })
  reviewKnowledgePublic.mockResolvedValue({ data: {} })
  listOntologyTerms.mockResolvedValue({
    data: { items: [{ term_id: 'Order', kind: 'concept', label: '订单' }], total: 1 },
  })
  createKnowledgeNode.mockResolvedValue({ data: { id: 'k-new' } })
  updateKnowledgeNode.mockResolvedValue({ data: {} })
  getKnowledgePage.mockResolvedValue({
    data: {
      knowledge_id: 'k-pending', page_state: 'pending_review',
      domain: { category_id: 'finance', name: '财务', reviewer_ids: ['u-rev1'] },
      linked_terms: [{ term_id: 'Order', label: '订单', kind: 'concept' }],
      revision_count: 2,
    },
  })
})

describe('KnowledgePage UO-5 审核员与页面对象', () => {
  it('分类审核员（非 admin）可见待审队列并审批', async () => {
    const wrapper = mountPage()
    await flushPromises()
    expect(listPublicSubmissions).toHaveBeenCalled()
    const review = wrapper.find('.kb-review')
    expect(review.exists()).toBe(true)
    expect(review.text()).toContain('待审页')
    const approve = review.findAll('button').find((b) => b.text() === '通过')
    expect(approve).toBeTruthy()
    await approve!.trigger('click')
    await flushPromises()
    expect(reviewKnowledgePublic).toHaveBeenCalledWith('k-pending', true)
    wrapper.unmount()
  })

  it('新建表单承载 linked_term_ids 并随创建提交', async () => {
    const wrapper = mountPage()
    await flushPromises()
    const vm = wrapper.vm as any
    const createBtn = wrapper.findAll('button').find((b) => b.text() === '新建')
    expect(createBtn).toBeTruthy()
    await createBtn!.trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="knowledge-linked-terms"]').exists()).toBe(true)
    vm.form.title = '页面条目'
    vm.form.content = '正文'
    vm.form.linked_term_ids = ['Order']
    await vm.saveItem()
    await flushPromises()
    expect(createKnowledgeNode).toHaveBeenCalledWith(expect.objectContaining({
      title: '页面条目', content: '正文', linked_term_ids: ['Order'],
    }))
    wrapper.unmount()
  })

  it('页面视图按钮读取 /page 并展示状态/域/术语链接/修订数', async () => {
    getKnowledgeNodes.mockResolvedValue({
      data: { items: [{ id: 'k-pending', knowledge_id: 'k-pending', title: '待审页', content: '正文', category: 'finance' }], total: 1 },
    })
    const wrapper = mountPage()
    await flushPromises()
    const pageBtn = wrapper.find('[data-testid="kb-page-btn"]')
    expect(pageBtn.exists()).toBe(true)
    await pageBtn.trigger('click')
    await flushPromises()
    expect(getKnowledgePage).toHaveBeenCalledWith('k-pending')
    const view = wrapper.find('[data-testid="knowledge-page-view"]')
    expect(view.exists()).toBe(true)
    expect(view.text()).toContain('pending_review')
    expect(view.text()).toContain('财务')
    expect(view.text()).toContain('订单')
    expect(view.text()).toContain('2')
    wrapper.unmount()
  })
})
