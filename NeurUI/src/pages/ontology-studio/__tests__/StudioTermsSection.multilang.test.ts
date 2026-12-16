/**
 * StudioTermsSection 多语言标签展示/筛选（AK-4 前端适配 P3）。
 *
 * - 列表展示术语的多语言 labels（lang: value 标签）；
 * - 语言筛选：选 en 只显示有 en label 的术语，标签列优先显示该语言值；
 * - 搜索词命中多语言 labels/alt_labels（原搜索只看 term_id/label/aliases）；
 * - 选回「全部语言」恢复全量列表。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'

vi.mock('ant-design-vue', () => ({
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

const listTermsMock = vi.fn()
const namespacesMock = vi.fn()

vi.mock('@/api/modules/ontology', () => ({
  listOntologyNamespaces: (...args: unknown[]) => namespacesMock(...args),
  listOntologyTerms: (...args: unknown[]) => listTermsMock(...args),
  createOntologyTerm: vi.fn(),
  updateOntologyTerm: vi.fn(),
  deleteOntologyTerm: vi.fn(),
  getOntologyTermDerived: vi.fn(),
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
    parent_term_id: null, domain_terms: [], range_terms: [], range_kinds: [],
    cardinality: null, disjoint_with: [], required_props: [],
    labels: { zh: '风险订单', en: 'Risk Order' },
    alt_labels: { zh: ['高危单'], en: ['High Risk'] },
    definition: '', datatype: '', namespace: '', external_iris: [], deprecated: false,
    replaced_by: '', identity_keys: [], module: '', qualifier_schema: {},
  },
  {
    term_id: 'OnlyZh', kind: 'concept', label: '仅中文', version: 'v1', aliases: [],
    parent_term_id: null, domain_terms: [], range_terms: [], range_kinds: [],
    cardinality: null, disjoint_with: [], required_props: [],
    labels: { zh: '仅中文' }, alt_labels: {},
    definition: '', datatype: '', namespace: '', external_iris: [], deprecated: false,
    replaced_by: '', identity_keys: [], module: '', qualifier_schema: {},
  },
]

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
        'a-select': {
          props: ['value'],
          emits: ['update:value'],
          template: '<select class="stub-select" :value="value" @change="$emit(\'update:value\', $event.target.value)"><slot /></select>',
        },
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
  namespacesMock.mockReset()
  listTermsMock.mockResolvedValue({ data: { items: TERMS } })
  namespacesMock.mockResolvedValue({ data: {} })
})

describe('StudioTermsSection 多语言标签展示/筛选（AK-4）', () => {
  it('表格展示术语的多语言 labels（lang: value 标签）', async () => {
    const wrapper = mountSection()
    await flushPromises()
    const langTags = wrapper.find('.term-lang-list')
    expect(langTags.exists()).toBe(true)
    expect(langTags.text()).toContain('en: Risk Order')
    expect(langTags.text()).toContain('zh: 风险订单')
  })

  it('语言筛选选 en：只显示有 en label 的术语，标签列显示英文值', async () => {
    const wrapper = mountSection()
    await flushPromises()
    const select = wrapper.find('[data-testid="terms-lang-filter"]')
    expect(select.exists()).toBe(true)
    await select.setValue('en')
    await flushPromises()

    const rows = wrapper.findAll('[data-testid="terms-table"] tbody tr')
    // 仅 RiskOrder 有 en label，OnlyZh 被滤掉
    expect(rows.length).toBe(1)
    expect(rows[0].text()).toContain('Risk Order')
    expect(wrapper.text()).not.toContain('OnlyZh')
  })

  it('搜索命中英文 label 与 alt_label', async () => {
    const wrapper = mountSection()
    await flushPromises()
    const search = wrapper.find('.terms-search')
    await search.setValue('Risk Order')
    await flushPromises()
    expect(wrapper.findAll('[data-testid="terms-table"] tbody tr').length).toBe(1)
    expect(wrapper.text()).toContain('RiskOrder')

    await search.setValue('High Risk')
    await flushPromises()
    expect(wrapper.findAll('[data-testid="terms-table"] tbody tr').length).toBe(1)
    expect(wrapper.text()).toContain('RiskOrder')
  })

  it('选回全部语言恢复全量名单', async () => {
    const wrapper = mountSection()
    await flushPromises()
    const select = wrapper.find('[data-testid="terms-lang-filter"]')
    await select.setValue('en')
    await flushPromises()
    expect(wrapper.findAll('[data-testid="terms-table"] tbody tr').length).toBe(1)
    await select.setValue('')
    await flushPromises()
    expect(wrapper.findAll('[data-testid="terms-table"] tbody tr').length).toBe(2)
  })
})
