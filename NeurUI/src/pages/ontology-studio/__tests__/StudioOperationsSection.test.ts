/**
 * UO-4 管理员只读运营读数面板判据：渲染使用概况/术语榜/缺口队列/带影响面建议与失败态。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'

const getOntologyOperations = vi.fn()
vi.mock('@/api/modules/ontology', () => ({
  getOntologyOperations: (...args: unknown[]) => getOntologyOperations(...args),
}))

import StudioOperationsSection from '../StudioOperationsSection.vue'
import { ontologySection } from '@/i18n/locales/_ontologySection'

const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  missingWarn: false,
  fallbackWarn: false,
  messages: {
    'zh-CN': {
      ontology: ontologySection('zh-CN'),
      common: { refresh: '刷新' },
    },
  },
})

const readout = {
  tenant_id: 'default',
  agent_id: 'a1',
  usage: {
    fact_count: 2, injected_total: 6, adoption_rate: 0.5,
    outcome_success: 1, outcome_failure: 1,
  },
  by_term: [
    { term_id: 'OrderStatus', label: '订单状态', fact_count: 2, injected_total: 6, adoption_rate: 0.5 },
  ],
  by_category: [], by_source_type: [], top_facts: [],
  gap_queue: [
    { query: '订单 广告投放 竞品', occurrences: 2, missing_entities: [{ entity: '广告投放' }] },
  ],
  suggestions: [
    {
      kind: 'high_frequency_gap', target: '订单 广告投放 竞品',
      impact_estimate: { conversations: 2 }, suggested_action: '补充受治理定义',
    },
  ],
}

function mountSection() {
  return mount(StudioOperationsSection, {
    props: { agentId: 'a1' },
    global: { plugins: [i18n] },
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  getOntologyOperations.mockResolvedValue({ data: readout })
})

describe('StudioOperationsSection（UO-4）', () => {
  it('按 agent 读取运营读数并渲染使用概况/术语榜/缺口/建议', async () => {
    const wrapper = mountSection()
    await flushPromises()
    expect(getOntologyOperations).toHaveBeenCalledWith({ agent_id: 'a1' })
    expect(wrapper.find('[data-testid="ops-fact-count"]').text()).toBe('2')
    expect(wrapper.find('[data-testid="ops-injected-total"]').text()).toBe('6')
    expect(wrapper.find('[data-testid="ops-adoption-rate"]').text()).toBe('50%')
    expect(wrapper.find('[data-testid="ops-outcomes"]').text()).toContain('1/1')
    expect(wrapper.find('[data-testid="operations-by-term"]').text()).toContain('订单状态')
    expect(wrapper.find('[data-testid="operations-gap-queue"]').text()).toContain('广告投放')
    const suggestions = wrapper.find('[data-testid="operations-suggestions"]').text()
    expect(suggestions).toContain('high_frequency_gap')
    expect(suggestions).toContain('conversations=2')
    expect(suggestions).toContain('补充受治理定义')
    wrapper.unmount()
  })

  it('读取失败显式报错，不冒充零读数', async () => {
    getOntologyOperations.mockRejectedValueOnce(new Error('403'))
    const wrapper = mountSection()
    await flushPromises()
    expect(wrapper.find('[data-testid="operations-load-error"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="operations-usage"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
