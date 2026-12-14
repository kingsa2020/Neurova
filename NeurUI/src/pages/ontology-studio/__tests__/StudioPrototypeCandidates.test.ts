/**
 * O5 原型候选审批面板：admin 读候选队列、approve/reject 调后端并刷新；
 * 非 admin 不显示、不发请求。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'

const authUser: { id: string; username: string; role: string } = {
  id: 'u1',
  username: 'tester',
  role: 'admin',
}
;(globalThis as Record<string, unknown>).__prototypePanelAuthUser = authUser

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({
    get user() {
      return (globalThis as Record<string, unknown>).__prototypePanelAuthUser
    },
  }),
}))

vi.mock('@/api/modules/ontology', () => ({
  explainFact: vi.fn(),
  proveGoal: vi.fn(),
  runOntologyAbduce: vi.fn(),
  runOntologySparql: vi.fn(),
  listPrototypeCandidates: vi.fn(),
  decidePrototypeCandidate: vi.fn(),
}))

import {
  decidePrototypeCandidate,
  listPrototypeCandidates,
} from '@/api/modules/ontology'
import StudioReasoningSection from '@/pages/ontology-studio/StudioReasoningSection.vue'
import { ontologySection } from '@/i18n/locales/_ontologySection'

const listMock = listPrototypeCandidates as unknown as ReturnType<typeof vi.fn>
const decideMock = decidePrototypeCandidate as unknown as ReturnType<typeof vi.fn>

const CANDIDATE = {
  candidateId: 'p1',
  code: 0,
  suggestedLabel: '订单状态候选',
  support: 2,
  purity: 1.0,
  status: 'auto_promoted',
  source: 'codebook',
}

const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  messages: { 'zh-CN': { ontology: ontologySection('zh-CN') } },
})

function mountPanel() {
  return mount(StudioReasoningSection, {
    props: { schema: null },
    global: {
      plugins: [i18n],
      stubs: {
        'a-empty': { props: ['description'], template: '<div class="stub-empty">{{ description }}</div>' },
        'a-tag': { template: '<span class="stub-tag"><slot /></span>' },
        'a-input': { template: '<input />' },
        'a-alert': { template: '<div><slot /></div>' },
        'a-table': { template: '<table><slot /></table>' },
      },
    },
  })
}

describe('O5 原型候选面板', () => {
  beforeEach(() => {
    authUser.role = 'admin'
    listMock.mockReset()
    decideMock.mockReset()
    listMock.mockResolvedValue({ data: { items: [CANDIDATE], count: 1 } })
    decideMock.mockResolvedValue({ data: { status: 'approved' } })
  })

  it('管理员看到候选并批准', async () => {
    const wrapper = mountPanel()
    await flushPromises()

    expect(listMock).toHaveBeenCalled()
    expect(wrapper.text()).toContain('订单状态候选')
    expect(wrapper.text()).toContain('支持数 2')
    expect(wrapper.text()).toContain('纯度 1')

    await wrapper.get('[data-testid="prototype-approve-p1"]').trigger('click')
    await flushPromises()
    expect(decideMock).toHaveBeenCalledWith('p1', 'approve')
  })

  it('拒绝候选走 reject 动作', async () => {
    const wrapper = mountPanel()
    await flushPromises()

    await wrapper.get('[data-testid="prototype-reject-p1"]').trigger('click')
    await flushPromises()
    expect(decideMock).toHaveBeenCalledWith('p1', 'reject')
  })

  it('非管理员不显示面板也不发请求', async () => {
    authUser.role = 'user'
    const wrapper = mountPanel()
    await flushPromises()

    expect(listMock).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="prototype-panel"]').exists()).toBe(false)
  })
})
