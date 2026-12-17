/**
 * OC-1 主体源坐标管理面板（admin）。
 *
 * - 按 subject_key 查询并展示 source_scope/source_id 列表；
 * - 绑定新坐标调用 addSubjectSourceIds 并刷新；
 * - 解绑调用 removeSubjectSourceId；失败显式回显后端 detail。
 */
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import SubjectSourceIdsPanel from '@/pages/KnowledgeSubjectSourceIdsPanel.vue'
import { addSubjectSourceIds, listSubjectSourceIds, removeSubjectSourceId } from '@/api/modules/knowledge'
import zhCN from '@/i18n/locales/zh-CN'

vi.mock('@/api/modules/knowledge', () => ({
  listSubjectSourceIds: vi.fn(),
  addSubjectSourceIds: vi.fn(),
  removeSubjectSourceId: vi.fn(),
}))

vi.mock('ant-design-vue', () => ({
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

const listMock = listSubjectSourceIds as unknown as ReturnType<typeof vi.fn>
const addMock = addSubjectSourceIds as unknown as ReturnType<typeof vi.fn>
const removeMock = removeSubjectSourceId as unknown as ReturnType<typeof vi.fn>

const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  messages: { 'zh-CN': zhCN },
})

const ITEMS = [
  {
    source_scope: 'crm', source_id: 'C001', subject_key: 'subj_a',
    first_seen_at: '2026-12-17T00:00:00+00:00', last_seen_at: '2026-12-17T00:00:00+00:00',
  },
  {
    source_scope: 'erp', source_id: 'A-9001', subject_key: 'subj_a',
    first_seen_at: '2026-12-17T00:00:00+00:00', last_seen_at: '2026-12-17T00:00:00+00:00',
  },
]

function mountPanel() {
  return mount(SubjectSourceIdsPanel, {
    global: {
      plugins: [i18n],
      stubs: {
        'a-input': {
          props: ['value', 'placeholder'],
          emits: ['update:value', 'press-enter'],
          template: '<input class="stub-input" :value="value" :placeholder="placeholder" @input="$emit(\'update:value\', $event.target.value)" />',
        },
        'a-empty': { props: ['description'], template: '<div class="stub-empty">{{ description }}</div>' },
        'a-list': {
          props: ['dataSource'],
          template: `<div class="stub-list"><template v-for="(item, i) in (dataSource || [])" :key="i">
            <slot name="renderItem" :item="item" :index="i" /></template></div>`,
        },
        'a-list-item': { template: '<div class="stub-list-item"><slot /><slot name="actions" /></div>' },
        'a-list-item-meta': {
          props: ['title', 'description'],
          template: '<div class="stub-meta">{{ title }} :: {{ description }}</div>',
        },
        'a-button': { emits: ['click'], template: '<button class="stub-a-btn" @click="$emit(\'click\', $event)"><slot /></button>' },
        GlassButton: {
          props: ['loading', 'disabled', 'size'],
          emits: ['click'],
          template: '<button class="stub-glass-btn" :disabled="disabled" @click="$emit(\'click\', $event)"><slot /></button>',
        },
      },
    },
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  listMock.mockResolvedValue({ data: { subject_key: 'subj_a', items: ITEMS, total: 2 } })
  addMock.mockResolvedValue({ data: { subject_key: 'subj_a', items: ITEMS, total: 2 } })
  removeMock.mockResolvedValue({ data: { removed: true } })
})

describe('KnowledgeSubjectSourceIdsPanel（OC-1）', () => {
  it('查询并展示源坐标；绑定与解绑走各自 API 并刷新', async () => {
    const wrapper = mountPanel()
    await flushPromises()
    await wrapper.find('[data-testid="subject-source-key"]').setValue('subj_a')
    await wrapper.find('[data-testid="subject-source-load"]').trigger('click')
    await flushPromises()

    expect(listMock).toHaveBeenCalledWith('subj_a')
    expect(wrapper.find('[data-testid="subject-source-panel"]').text()).toContain('crm: C001')
    expect(wrapper.find('[data-testid="subject-source-panel"]').text()).toContain('erp: A-9001')

    await wrapper.find('[data-testid="subject-source-scope"]').setValue('crm2')
    await wrapper.find('[data-testid="subject-source-id"]').setValue('C002')
    await wrapper.find('[data-testid="subject-source-bind"]').trigger('click')
    await flushPromises()
    expect(addMock).toHaveBeenCalledWith('subj_a', [{ source_scope: 'crm2', source_id: 'C002' }])

    const before = listMock.mock.calls.length
    await wrapper.find('[data-testid="subject-source-remove"]').trigger('click')
    await flushPromises()
    expect(removeMock).toHaveBeenCalledWith('subj_a', 'crm', 'C001')
    expect(listMock.mock.calls.length).toBeGreaterThan(before)
  })

  it('查询失败显式回显后端 detail', async () => {
    listMock.mockRejectedValue({ response: { data: { detail: '主体不存在: subj_x' } } })
    const wrapper = mountPanel()
    await wrapper.find('[data-testid="subject-source-key"]').setValue('subj_x')
    await wrapper.find('[data-testid="subject-source-load"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="subject-source-error"]').text()).toContain('主体不存在: subj_x')
  })
})
