/**
 * StudioReasoningSection SPARQL 元数据开关（OC-3 前端适配）。
 *
 * - 默认不勾选：runOntologySparql(query, { includeMetadata: false })；
 * - 勾选后调用带 includeMetadata:true，结果区显示元数据模式徽标；
 * - 服务端返回 projection.include_metadata 才显示徽标（不凭开关伪造状态）。
 */
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import StudioReasoningSection from '../StudioReasoningSection.vue'
import { runOntologySparql } from '@/api/modules/ontology'
import { ontologySection } from '@/i18n/locales/_ontologySection'
import type { OntologySchemaData } from '@/types/ontology'

vi.mock('@/api/modules/ontology', () => ({
  runOntologySparql: vi.fn(),
  runOntologyAbduce: vi.fn(),
  proveGoal: vi.fn(),
  explainFact: vi.fn(),
  listPrototypeCandidates: vi.fn().mockResolvedValue({ data: { items: [] } }),
  decidePrototypeCandidate: vi.fn(),
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: vi.fn(() => ({ user: { role: 'admin' } })),
}))

const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  messages: { 'zh-CN': { ontology: ontologySection('zh-CN'), common: { yes: '是', no: '否' } } },
})

const sparqlMock = runOntologySparql as unknown as ReturnType<typeof vi.fn>
const schema: OntologySchemaData = { terms: [], rules: [], schema_version: 1, tenant_scoped: true }

function mountSection() {
  return mount(StudioReasoningSection, {
    props: { schema },
    global: {
      plugins: [i18n],
      stubs: {
        'a-alert': { props: ['message'], template: '<div class="stub-alert">{{ message }}</div>' },
        'a-input': {
          props: ['value'],
          emits: ['update:value'],
          template: '<input class="stub-input" :value="value" />',
        },
        'a-tag': { template: '<span class="stub-tag"><slot /></span>' },
        'a-empty': { props: ['description'], template: '<div class="stub-empty">{{ description }}</div>' },
      },
    },
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  sparqlMock.mockReset()
})

describe('StudioReasoningSection SPARQL 元数据开关（OC-3）', () => {
  it('勾选元数据后调用 includeMetadata:true 并展示服务端真回执徽标', async () => {
    sparqlMock.mockResolvedValue({
      data: {
        row_count: 1,
        rows: [{ fact: 'fact_1' }],
        projection: { include_metadata: true },
      },
    } as never)
    const wrapper = mountSection()
    await flushPromises()
    await wrapper.find('[data-testid="sparql-input"]').setValue(
      'SELECT ?fact WHERE { ?f <https://neurova.local/knowledge/factId> ?fact }')
    const checkbox = wrapper.find('[data-testid="sparql-include-metadata"]')
    expect(checkbox.exists()).toBe(true)
    await checkbox.setValue(true)
    await wrapper.find('[data-testid="sparql-run"]').trigger('click')
    await flushPromises()

    expect(sparqlMock).toHaveBeenCalledWith(expect.any(String), { includeMetadata: true })
    expect(wrapper.find('[data-testid="sparql-metadata-active"]').exists()).toBe(true)
  })

  it('未勾选默认不启用元数据（参数 false，无徽标）', async () => {
    sparqlMock.mockResolvedValue({
      data: { row_count: 0, rows: [] },
    } as never)
    const wrapper = mountSection()
    await flushPromises()
    await wrapper.find('[data-testid="sparql-run"]').trigger('click')
    await flushPromises()

    expect(sparqlMock).toHaveBeenCalledWith(expect.any(String), { includeMetadata: false })
    expect(wrapper.find('[data-testid="sparql-metadata-active"]').exists()).toBe(false)
  })
})
