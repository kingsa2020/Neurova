/**
 * StudioShapesSection 形状表单（OC-4）：path.predicate 字段与 datatype 约束选项。
 *
 * - 表单提交 path { predicate }（concept 目标必填字段的落点）；
 * - 约束类型下拉含 datatype；
 * - 提交后调 createOntologyShape 带 path。
 */
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import StudioShapesSection from '../StudioShapesSection.vue'
import { createOntologyShape, listOntologyShapes } from '@/api/modules/ontology'
import { ontologySection } from '@/i18n/locales/_ontologySection'

vi.mock('@/api/modules/ontology', () => ({
  listOntologyShapes: vi.fn(),
  createOntologyShape: vi.fn(),
  deleteOntologyShape: vi.fn(),
  validateShacl: vi.fn(),
}))

const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  messages: {
    'zh-CN': {
      ontology: ontologySection('zh-CN'),
      common: { confirm: '确认', cancel: '取消', delete: '删除', error: '操作失败', required: '必填' },
    },
  },
})

const shapesMock = listOntologyShapes as unknown as ReturnType<typeof vi.fn>
const createMock = createOntologyShape as unknown as ReturnType<typeof vi.fn>

function mountAdmin() {
  return mount(StudioShapesSection, {
    props: { isAdmin: true },
    global: {
      plugins: [i18n],
      stubs: {
        'a-input': {
          props: ['value'],
          emits: ['update:value'],
          template: '<input class="stub-input" :value="value" @input="$emit(\'update:value\', $event.target.value)" />',
        },
        'a-select': {
          props: ['value'],
          emits: ['update:value'],
          template: '<select class="stub-select" :value="value" @change="$emit(\'update:value\', $event.target.value)"><slot /></select>',
        },
        'a-select-option': { props: ['value'], template: '<option :value="value"><slot /></option>' },
        'a-textarea': {
          props: ['value'],
          emits: ['update:value'],
          template: '<textarea class="stub-textarea" :value="value" />',
        },
        'a-checkbox': { props: ['checked'], emits: ['update:checked'], template: '<input type="checkbox" />' },
        'a-spin': { template: '<div class="stub-spin"><slot /></div>' },
        'a-pagination': { template: '<div class="stub-pagination" />' },
        'a-empty': { props: ['description'], template: '<div class="stub-empty">{{ description }}</div>' },
        'a-tag': { template: '<span class="stub-tag"><slot /></span>' },
        'a-button': { template: '<button class="stub-btn" @click="$emit(\'click\', $event)"><slot /></button>' },
        'a-alert': { props: ['message', 'description'], template: '<div class="stub-alert">{{ message }}</div>' },
      },
    },
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  shapesMock.mockResolvedValue({ data: { items: [], total: 0 } } as never)
  createMock.mockResolvedValue({ data: { shape: {}, activity_id: 'act_1' } } as never)
})

describe('StudioShapesSection 表单（OC-4）', () => {
  it('表单含 datatype 约束选项与 path.predicate 输入，提交带 path', async () => {
    const wrapper = mountAdmin()
    await flushPromises()
    await wrapper.find('[data-testid="shapes-new"]').trigger('click')
    await flushPromises()

    const kindSelect = wrapper.find('[data-testid="shape-constraint-kind"]')
    expect(kindSelect.text()).toContain('datatype')
    expect(wrapper.find('[data-testid="shape-path-predicate"]').exists()).toBe(true)

    await wrapper.find('[data-testid="shape-id"]').setValue('order_status_required')
    await wrapper.find('[data-testid="shape-target-term"]').setValue('Order')
    await wrapper.find('[data-testid="shape-path-predicate"]').setValue('hasStatus')
    await kindSelect.setValue('datatype')
    await wrapper.find('[data-testid="shape-constraint-json"]').setValue('{"datatype":"number"}')
    await wrapper.find('[data-testid="shape-create"]').trigger('click')
    await flushPromises()

    expect(createMock).toHaveBeenCalledTimes(1)
    const payload = createMock.mock.calls[0][0] as Record<string, unknown>
    expect(payload.path).toEqual({ predicate: 'hasStatus' })
    expect(payload.constraint_kind).toBe('datatype')
    expect(payload.target_term_id).toBe('Order')
  })
})
