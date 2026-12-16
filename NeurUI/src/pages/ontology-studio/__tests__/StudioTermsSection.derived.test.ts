/**
 * StudioTermsSection 术语派生属性只读面板（AK-2 前端适配 P2）。
 *
 * - 编辑已有术语时 GET /ontology/terms/{id}/derived，展示祖先/子孙/域/值域等；
 * - 失败态显式回显后端 detail，不造空列表；
 * - 新建术语不请求派生视图、不渲染面板。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'

vi.mock('ant-design-vue', () => ({
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

const listTermsMock = vi.fn()
const createTermMock = vi.fn()
const updateTermMock = vi.fn()
const deleteTermMock = vi.fn()
const derivedMock = vi.fn()
const namespacesMock = vi.fn()

vi.mock('@/api/modules/ontology', () => ({
  listOntologyNamespaces: (...args: unknown[]) => namespacesMock(...args),
  listOntologyTerms: (...args: unknown[]) => listTermsMock(...args),
  createOntologyTerm: (...args: unknown[]) => createTermMock(...args),
  updateOntologyTerm: (...args: unknown[]) => updateTermMock(...args),
  deleteOntologyTerm: (...args: unknown[]) => deleteTermMock(...args),
  getOntologyTermDerived: (...args: unknown[]) => derivedMock(...args),
}))

import StudioTermsSection from '@/pages/ontology-studio/StudioTermsSection.vue'
import { ontologySection } from '@/i18n/locales/_ontologySection'

const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  messages: { 'zh-CN': { ontology: ontologySection('zh-CN'), common: { confirm: '确认', cancel: '取消', required: '必填', actions: '操作' } } },
})

const TERMS = [
  {
    term_id: 'RiskOrder', kind: 'concept', label: '风险订单', version: 'v1', aliases: [],
    parent_term_id: 'Order', domain_terms: [], range_terms: [], range_kinds: [],
    cardinality: null, disjoint_with: [], required_props: [], labels: {}, alt_labels: {},
    definition: '', datatype: '', namespace: '', external_iris: [], deprecated: false,
    replaced_by: '', identity_keys: [], module: '', qualifier_schema: {},
  },
]

const DERIVED = {
  term_id: 'RiskOrder', kind: 'concept', label: '风险订单',
  ancestors: ['Order'],
  descendants: ['CriticalRiskOrder'],
  children: ['CriticalRiskOrder'],
  truncated: false,
  domain_terms: [],
  range_terms: [],
  disjoint_with: ['NormalOrder'],
  inverse_of: '',
  symmetric: false,
  transitive: false,
}

const mountSection = () =>
  mount(StudioTermsSection, {
    props: { isAdmin: true },
    global: {
      plugins: [i18n],
      stubs: {
        'a-empty': { props: ['description'], template: '<div class="stub-empty">{{ description }}</div>' },
        'a-tag': { template: '<span class="stub-tag"><slot /></span>' },
        'a-input': {
          props: ['value'],
          emits: ['update:value'],
          template: '<input class="stub-input" :value="value" @input="$emit(\'update:value\', $event.target.value)" />',
        },
        'a-input-search': {
          props: ['value'],
          emits: ['update:value', 'search'],
          template: '<input class="stub-search" :value="value" @input="$emit(\'update:value\', $event.target.value)" />',
        },
        'a-input-number': {
          props: ['value'],
          emits: ['update:value'],
          template: '<input class="stub-num" :value="value" @input="$emit(\'update:value\', Number($event.target.value))" />',
        },
        'a-select': { props: ['value'], emits: ['update:value'], template: '<select class="stub-select"><slot /></select>' },
        'a-select-option': { props: ['value'], template: '<option :value="value"><slot /></option>' },
        'a-checkbox': { props: ['checked'], emits: ['update:checked'], template: '<input type="checkbox" />' },
        'a-popconfirm': {
          props: ['title'],
          emits: ['confirm'],
          template: '<span class="stub-popconfirm"><button data-testid="popconfirm-ok" @click="$emit(\'confirm\')"><slot /></button></span>',
        },
        'a-button': { template: '<button class="stub-btn" @click="$emit(\'click\', $event)"><slot /></button>' },
        'a-textarea': {
          props: ['value'],
          emits: ['update:value'],
          template: '<textarea class="stub-textarea" :value="value" @input="$emit(\'update:value\', $event.target.value)" />',
        },
      },
    },
  })

beforeEach(() => {
  listTermsMock.mockReset()
  createTermMock.mockReset()
  updateTermMock.mockReset()
  deleteTermMock.mockReset()
  derivedMock.mockReset()
  namespacesMock.mockReset()
  listTermsMock.mockResolvedValue({ data: { items: TERMS } })
  namespacesMock.mockResolvedValue({ data: {} })
  derivedMock.mockResolvedValue({ data: DERIVED })
})

describe('StudioTermsSection 派生属性面板（AK-2）', () => {
  it('打开编辑 → 调 getOntologyTermDerived(id)，渲染祖先/子孙/互斥', async () => {
    const wrapper = mountSection()
    await flushPromises()
    // 行内编辑按钮（表格操作列第一个按钮）
    const editBtn = wrapper.find('tbody tr button.stub-btn')
    await editBtn.trigger('click')
    await flushPromises()

    expect(derivedMock).toHaveBeenCalledWith('RiskOrder')
    const panel = wrapper.find('[data-testid="term-derived"]')
    expect(panel.exists()).toBe(true)
    expect(panel.text()).toContain('派生属性')
    expect(wrapper.find('[data-testid="derived-ancestors"]').text()).toContain('Order')
    expect(wrapper.find('[data-testid="derived-descendants"]').text()).toContain('CriticalRiskOrder')
    expect(wrapper.find('[data-testid="derived-disjoint"]').text()).toContain('NormalOrder')
  })

  it('派生视图加载失败：显式回显后端 detail，不造空列表', async () => {
    derivedMock.mockRejectedValue({ response: { data: { detail: '术语未登记: RiskOrder' } } })
    const wrapper = mountSection()
    await flushPromises()
    await wrapper.find('tbody tr button.stub-btn').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="term-derived-error"]').text()).toContain('术语未登记: RiskOrder')
    expect(wrapper.find('[data-testid="derived-ancestors"]').exists()).toBe(false)
  })

  it('新建术语不请求派生视图、不渲染面板', async () => {
    const wrapper = mountSection()
    await flushPromises()
    await wrapper.find('[data-testid="terms-new"]').trigger('click')
    await flushPromises()
    expect(derivedMock).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="term-derived"]').exists()).toBe(false)
  })
})
