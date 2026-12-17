/**
 * KnowledgePage — 事实侧低置信身份待审队列（OC-2）。
 *
 * 契约：
 * - admin 面板展示 pending 项（左右标签 + 相似度）；
 * - merged 未填理由不发请求（前端拦截，后端仍强制校验）；
 * - 填理由后调 resolveIdentityReview({decision, reason}) 并刷新队列。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import KnowledgePage from '@/pages/KnowledgePage.vue'
import zhCN from '@/i18n/locales/zh-CN'

const api = vi.hoisted(() => ({
  getKnowledgeNodes: vi.fn().mockResolvedValue({ data: { items: [], total: 0 } }),
  searchKnowledge: vi.fn().mockResolvedValue({ data: { items: [], total: 0 } }),
  createKnowledgeNode: vi.fn(),
  updateKnowledgeNode: vi.fn(),
  deleteKnowledgeNode: vi.fn(),
  hybridKnowledgeSearch: vi.fn(),
  shareKnowledgeNode: vi.fn(),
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
  listResolutionReviews: vi.fn().mockResolvedValue({ data: { reviews: [] } }),
  resolveResolutionReview: vi.fn(),
  runEntityResolution: vi.fn(),
  getOntologyBlockingStats: vi.fn().mockResolvedValue({ data: null }),
  listIdentityReviews: vi.fn().mockResolvedValue({ data: { items: [], total: 0 } }),
  resolveIdentityReview: vi.fn().mockResolvedValue({ code: 0, message: 'ok' }),
  scanIdentityReviews: vi.fn().mockResolvedValue({ code: 0, data: { candidate_pairs: 2, created: 1 } }),
  listSubjectSourceIds: vi.fn().mockResolvedValue({ data: { items: [], total: 0 } }),
  addSubjectSourceIds: vi.fn(),
  removeSubjectSourceId: vi.fn(),
  listKnowledgeCategories: vi.fn().mockResolvedValue({ data: [] }),
  listCopyRequests: vi.fn().mockResolvedValue({ data: [] }),
}))

vi.mock('@/api/modules/knowledge', () => api)
vi.mock('@/api', () => ({ request: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() } }))
vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ user: { id: 'u-9', username: 'root', role: 'admin' } }),
}))
vi.mock('@/composables/useAgentPage', () => ({
  useAgentPage: () => ({ agentId: { value: 'default' } }),
}))
vi.mock('ant-design-vue', () => ({
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
  Modal: { confirm: vi.fn() },
}))

const REVIEW = {
  review_id: 'idr_abc123',
  left_subject_key: 'subj_new',
  right_subject_key: 'subj_old',
  left_label: 'Order Alpah',
  right_label: 'Order Alpha',
  similarity: 0.9,
  origin: 'admission',
  status: 'pending',
  decision: '',
  decided_by: '',
  decided_at: null,
  reason: '',
  created_at: '2026-12-17T00:00:00+00:00',
}

const stubs = {
  GlassPanel: { template: '<div class="glass-panel"><slot /></div>' },
  GlassButton: { props: ['variant', 'size'], emits: ['click'], template: '<button @click="$emit(\'click\')"><slot /></button>' },
  'a-list': {
    props: ['dataSource'],
    template: `<div class="ant-list"><template v-for="(item, i) in (dataSource || [])" :key="i">
      <slot name="renderItem" :item="item" :index="i" /></template></div>`,
  },
  'a-list-item': { template: '<div class="ant-list-item"><slot /><slot name="actions" /></div>' },
  'a-list-item-meta': {
    props: ['title', 'description'],
    template: '<div class="meta"><span class="meta-title">{{ title }}</span><span class="meta-desc">{{ description }}</span></div>',
  },
  'a-input': {
    props: ['value', 'placeholder'],
    emits: ['update:value'],
    template: '<input class="stub-input" :value="value" :placeholder="placeholder" @input="$emit(\'update:value\', $event.target.value)" />',
  },
  'a-tag': { template: '<span class="tag"><slot /></span>' },
  'a-empty': { props: ['description'], template: '<div class="empty">{{ description }}</div>' },
  'a-button': { props: ['disabled', 'type', 'size', 'loading'], emits: ['click'], template: '<button :disabled="disabled" @click="$emit(\'click\', $event)"><slot /></button>' },
  'a-spin': { template: '<div><slot /></div>' },
  'a-pagination': { template: '<div />' },
  'a-checkbox': { props: ['checked'], emits: ['update:checked'], template: '<input type="checkbox" />' },
  'a-textarea': { props: ['value'], emits: ['update:value'], template: '<textarea :value="value" />' },
  'a-modal': { template: '<div><slot /></div>' },
  'a-drawer': { template: '<div><slot /></div>' },
  'a-select': { props: ['value'], emits: ['update:value'], template: '<select><slot /></select>' },
  'a-select-option': { template: '<option><slot /></option>' },
  'a-form': { template: '<form><slot /></form>' },
  'a-form-item': { template: '<div><slot /></div>' },
  'a-timeline': { template: '<div><slot /></div>' },
  'a-timeline-item': { template: '<div><slot /></div>' },
}

function mountPage() {
  const i18n = createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': zhCN } })
  return mount(KnowledgePage, { global: { plugins: [i18n], stubs } })
}

beforeEach(() => {
  vi.clearAllMocks()
  api.listIdentityReviews.mockResolvedValue({ data: { items: [REVIEW], total: 1 } })
  api.resolveIdentityReview.mockResolvedValue({ code: 0, message: 'ok' })
})

describe('KnowledgePage 身份待审队列（OC-2）', () => {
  it('展示待审项；合并缺理由不发请求；填理由后带 decision/reason 提交并刷新', async () => {
    const wrapper = mountPage()
    await flushPromises()

    const panel = wrapper.find('[data-testid="identity-review-panel"]')
    expect(panel.exists()).toBe(true)
    expect(panel.text()).toContain('Order Alpah ↔ Order Alpha')
    expect(panel.text()).toContain('90%')

    await wrapper.find('[data-testid="identity-merged-idr_abc123"]').trigger('click')
    await flushPromises()
    expect(api.resolveIdentityReview).not.toHaveBeenCalled()

    await wrapper.find('[data-testid="identity-reason-idr_abc123"]').setValue('同一订单')
    await wrapper.find('[data-testid="identity-merged-idr_abc123"]').trigger('click')
    await flushPromises()
    expect(api.resolveIdentityReview).toHaveBeenCalledWith('idr_abc123', {
      decision: 'merged', reason: '同一订单',
    })
    expect(api.listIdentityReviews.mock.calls.length).toBeGreaterThanOrEqual(2)
  })

  it('kept 无需理由直接提交', async () => {
    const wrapper = mountPage()
    await flushPromises()
    await wrapper.find('[data-testid="identity-kept-idr_abc123"]').trigger('click')
    await flushPromises()
    expect(api.resolveIdentityReview).toHaveBeenCalledWith('idr_abc123', {
      decision: 'kept', reason: '',
    })
  })

  it('扫描存量按钮：调用 scanIdentityReviews（dry_run=false）并刷新队列', async () => {
    const wrapper = mountPage()
    await flushPromises()
    await wrapper.find('[data-testid="identity-review-scan"]').trigger('click')
    await flushPromises()
    expect(api.scanIdentityReviews).toHaveBeenCalledWith({
      agent_id: 'default', dry_run: false, limit: 100,
    })
    expect(api.listIdentityReviews.mock.calls.length).toBeGreaterThanOrEqual(2)
  })
})
