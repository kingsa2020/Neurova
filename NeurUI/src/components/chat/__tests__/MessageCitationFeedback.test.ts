/**
 * UO-6 逐引用结果反馈组件契约：
 * 1. 每个引用结果提供有用/无用按钮，提交 `citations:[id] + outcome` 到既有反馈写面；
 * 2. 回执 recorded=true 才点亮状态并提示成功；
 * 3. recorded=false（如 not_found_or_forbidden）与网络失败均回滚状态并报错。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'

const { submitKnowledgeFeedback, uiMessage } = vi.hoisted(() => ({
  submitKnowledgeFeedback: vi.fn(),
  uiMessage: { success: vi.fn(), error: vi.fn() },
}))

vi.mock('@/api/modules/knowledge', () => ({ submitKnowledgeFeedback }))
vi.mock('@/utils/message', () => ({ uiMessage }))

import MessageCitationFeedback from '@/components/chat/MessageCitationFeedback.vue'

const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  missingWarn: false,
  fallbackWarn: false,
  messages: {
    'zh-CN': {
      chat: {
        citationsTitle: '引用结果（{n}）',
        citationUseful: '这条引用有用',
        citationUseless: '这条引用无用',
        citationFeedbackSaved: '引用反馈已保存',
        citationFeedbackFailed: '引用反馈保存失败',
        citationFeedbackRejected: '该引用暂不可反馈（可能无权访问或已失效）',
      },
    },
  },
})

const mountFeedback = (citationIds: string[]) =>
  mount(MessageCitationFeedback, {
    props: { citationIds },
    global: {
      plugins: [i18n],
      stubs: { UiIcon: true },
    },
  })

beforeEach(() => {
  vi.clearAllMocks()
  submitKnowledgeFeedback.mockResolvedValue({
    data: { recorded: 1, results: [{ layer: 'fact', id: 'fact_1', outcome: 'success', recorded: true }], count: 1 },
  })
})

describe('MessageCitationFeedback UO-6', () => {
  it('渲染引用列表并提交单条 success 反馈', async () => {
    const wrapper = mountFeedback(['fact_1', 'item_2'])
    expect(wrapper.find('[data-testid="message-citation-feedback"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('引用结果（2）')
    expect(wrapper.text()).toContain('fact_1')
    expect(wrapper.text()).toContain('item_2')

    await wrapper.find('[data-testid="citation-success-fact_1"]').trigger('click')
    await flushPromises()
    expect(submitKnowledgeFeedback).toHaveBeenCalledWith({
      citations: ['fact_1'],
      outcome: 'success',
    })
    expect(wrapper.find('[data-testid="citation-success-fact_1"]').classes()).toContain('nr-citation-btn--active')
    expect(uiMessage.success).toHaveBeenCalled()
  })

  it('切换为失败反馈时提交 failure', async () => {
    submitKnowledgeFeedback.mockResolvedValueOnce({
      data: { recorded: 1, results: [{ layer: 'fact', id: 'fact_1', outcome: 'failure', recorded: true }], count: 1 },
    })
    const wrapper = mountFeedback(['fact_1'])
    await wrapper.find('[data-testid="citation-failure-fact_1"]').trigger('click')
    await flushPromises()
    expect(submitKnowledgeFeedback).toHaveBeenCalledWith({
      citations: ['fact_1'],
      outcome: 'failure',
    })
    expect(wrapper.find('[data-testid="citation-failure-fact_1"]').classes()).toContain('nr-citation-btn--active-negative')
  })

  it('回执 recorded=false 时回滚并提示不可反馈', async () => {
    submitKnowledgeFeedback.mockResolvedValueOnce({
      data: {
        recorded: 0,
        results: [{ layer: 'fact', id: 'fact_1', outcome: 'success', recorded: false, error: 'not_found_or_forbidden' }],
        count: 1,
      },
    })
    const wrapper = mountFeedback(['fact_1'])
    await wrapper.find('[data-testid="citation-success-fact_1"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="citation-success-fact_1"]').classes()).not.toContain('nr-citation-btn--active')
    expect(uiMessage.error).toHaveBeenCalledWith('该引用暂不可反馈（可能无权访问或已失效）')
    expect(uiMessage.success).not.toHaveBeenCalled()
  })

  it('接口异常时回滚并提示保存失败', async () => {
    submitKnowledgeFeedback.mockRejectedValueOnce(new Error('network'))
    const wrapper = mountFeedback(['fact_1'])
    await wrapper.find('[data-testid="citation-success-fact_1"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="citation-success-fact_1"]').classes()).not.toContain('nr-citation-btn--active')
    expect(uiMessage.error).toHaveBeenCalledWith('引用反馈保存失败')
  })
})
