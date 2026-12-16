/**
 * StudioReasoningSection SPARQL 诊断展示（AK-1 前端适配 P2）。
 *
 * - 后端 /ontology/sparql 默认返回 diagnostics.findings；面板渲染 level/term/message/建议；
 * - findings 为空时不渲染诊断区（不造假告警）；
 * - 行数仍在原结果区显示（既有行为不回归）。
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
          template: '<input class="stub-input" :value="value" @input="$emit(\'update:value\', $event.target.value)" />',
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

describe('StudioReasoningSection SPARQL 诊断（AK-1）', () => {
  it('findings 非空时渲染诊断区：level/term/message/建议逐条显示', async () => {
    sparqlMock.mockResolvedValue({
      data: {
        row_count: 0,
        rows: [],
        diagnostics: {
          healthy: false,
          findings: [{
            level: 'warning',
            code: 'unregistered_term',
            term: 'lienked',
            message: '谓词位使用了未登记术语 kbg:lienked',
            suggestions: [{ term_id: 'linked', label: '连接', score: 0.923 }],
          }],
        },
      },
    } as never)
    const wrapper = mountSection()
    await flushPromises()
    await wrapper.find('textarea[data-testid="sparql-input"]').setValue(
      'PREFIX kbg: <https://neurova.local/knowledge/> SELECT ?o WHERE { ?s kbg:lienked ?o }')
    await wrapper.find('[data-testid="sparql-run"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="sparql-result"]').text()).toContain('0')
    const diag = wrapper.find('[data-testid="sparql-diagnostics"]')
    expect(diag.exists()).toBe(true)
    expect(diag.text()).toContain('查询诊断')
    expect(diag.text()).toContain('warning')
    expect(diag.text()).toContain('lienked')
    expect(diag.text()).toContain('谓词位使用了未登记术语')
    expect(diag.text()).toContain('linked')
  })

  it('error 级诊断同样渲染（red 标级别）且不吞 message', async () => {
    sparqlMock.mockResolvedValue({
      data: {
        row_count: 0,
        rows: [],
        diagnostics: {
          healthy: false,
          findings: [{
            level: 'error',
            code: 'kind_mismatch',
            term: 'linked',
            message: 'rdf:type 宾语位要求 concept 类别，但 kbg:linked 是 relation',
            suggestions: [],
          }],
        },
      },
    } as never)
    const wrapper = mountSection()
    await flushPromises()
    await wrapper.find('[data-testid="sparql-run"]').trigger('click')
    await flushPromises()
    const diag = wrapper.find('[data-testid="sparql-diagnostics"]')
    expect(diag.exists()).toBe(true)
    expect(diag.text()).toContain('error')
    expect(diag.text()).toContain('kind_mismatch')
  })

  it('diagnostics.findings 为空时不渲染诊断区', async () => {
    sparqlMock.mockResolvedValue({
      data: { row_count: 2, rows: [], diagnostics: { healthy: true, findings: [] } },
    } as never)
    const wrapper = mountSection()
    await flushPromises()
    await wrapper.find('[data-testid="sparql-run"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="sparql-result"]').text()).toContain('2')
    expect(wrapper.find('[data-testid="sparql-diagnostics"]').exists()).toBe(false)
  })
})
