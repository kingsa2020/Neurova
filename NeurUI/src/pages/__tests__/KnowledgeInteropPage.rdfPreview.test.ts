/**
 * KnowledgeInteropPage — OC-5 RDF/XML 导入预览 UI。
 *
 * - sha 查询调用 previewOntologyRdfImport，渲染 inert/三元组/OWL/SHACL/不支持；
 * - 失败显式回显后端 detail，不留旧结果；
 * - 非管理员按钮禁用。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import { useAuthStore } from '@/stores/auth'
import { ontologySection } from '@/i18n/locales/_ontologySection'

const previewMock = vi.fn()
const uploadMock = vi.fn()

vi.mock('@/api/modules/ontology', () => ({
  exportOntologyTtl: vi.fn(),
  exportOntologyJsonLd: vi.fn(),
  exportOntologyOwl: vi.fn(),
  exportOntologyShacl: vi.fn(),
  exportOntologyProv: vi.fn(),
  exportOntologyCsv: vi.fn(),
  exportOntologyCypher: vi.fn(),
  exportOntologyGexf: vi.fn(),
  exportOntologyGraphML: vi.fn(),
  exportOssieYaml: vi.fn(),
  importOssieYaml: vi.fn(),
  uploadOntologyRdfXml: (...args: unknown[]) => uploadMock(...args),
  previewOntologyRdfImport: (...args: unknown[]) => previewMock(...args),
  resolveOntologyIri: vi.fn(),
}))

vi.mock('ant-design-vue', () => ({
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

import KnowledgeInteropPage from '@/pages/KnowledgeInteropPage.vue'

const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  messages: { 'zh-CN': { ontology: ontologySection('zh-CN'), common: { error: '操作失败' } } },
})

const mountPage = () =>
  mount(KnowledgeInteropPage, {
    global: {
      plugins: [i18n],
      stubs: {
        'a-tag': { template: '<span><slot /></span>' },
        'a-alert': { props: ['message'], template: '<div>{{ message }}</div>' },
        'a-input': {
          props: ['value', 'placeholder'],
          emits: ['update:value'],
          template: '<input :value="value" :placeholder="placeholder" @input="$emit(\'update:value\', $event.target.value)" />',
        },
        'a-textarea': { props: ['value'], emits: ['update:value'], template: '<textarea :value="value" />' },
        'a-checkbox': { props: ['checked'], template: '<input type="checkbox" />' },
        'a-button': { template: '<button><slot /></button>' },
        GlassPanel: { template: '<div><slot /></div>' },
        GlassButton: {
          props: ['loading', 'disabled', 'variant'],
          emits: ['click'],
          template: '<button class="stub-glass-btn" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
        },
      },
    },
  })

const PREVIEW = {
  triple_count: 5,
  inert: true,
  sha256: '07e9',
  unsupported_total: 1,
  unsupported: ['http://example.org/Shape1 http://www.w3.org/ns/shacl#targetClass http://example.org/Customer'],
  unsupported_truncated: false,
  owl: { class_count: 1, object_property_count: 1, sub_class_of: 1 },
  shacl: { node_shape_count: 1, target_class: 1 },
  predicates: [{ iri: 'http://example.org/p', count: 2 }],
  predicates_total: 1,
  predicates_truncated: false,
  namespaces: [{ namespace: 'http://example.org/', count: 7 }],
  namespaces_total: 1,
  namespaces_truncated: false,
  artifact_kind: 'rdf_import',
}

beforeEach(() => {
  vi.clearAllMocks()
  setActivePinia(createPinia())
  previewMock.mockReset()
  uploadMock.mockReset()
  useAuthStore().user = { user_id: 'a1', username: 'admin', role: 'admin' } as any
})

describe('KnowledgeInteropPage RDF/XML 预览（OC-5）', () => {
  it('按 sha 查询渲染 inert/三元组/OWL/SHACL/不支持清单', async () => {
    previewMock.mockResolvedValue({ code: 0, message: 'success', data: PREVIEW })
    const wrapper = mountPage()
    await flushPromises()
    await wrapper.find('[data-testid="rdf-preview-sha"]').setValue('07e9')
    await wrapper.find('[data-testid="rdf-preview-lookup"]').trigger('click')
    await flushPromises()

    expect(previewMock).toHaveBeenCalledWith('07e9')
    const result = wrapper.find('[data-testid="rdf-preview-result"]')
    expect(result.exists()).toBe(true)
    expect(result.text()).toContain('不会自动生效')
    expect(wrapper.find('[data-testid="rdf-preview-triples"]').text()).toContain('5')
    expect(wrapper.find('[data-testid="rdf-preview-owl"]').text()).toContain('class_count=1')
    expect(wrapper.find('[data-testid="rdf-preview-shacl"]').text()).toContain('node_shape_count=1')
    expect(wrapper.find('[data-testid="rdf-preview-unsupported-list"]').text()).toContain('targetClass')
  })

  it('查询失败显式回显 detail 且不渲染旧结果', async () => {
    previewMock.mockRejectedValue({ response: { data: { detail: '导入工件不存在: deadbeef' } } })
    const wrapper = mountPage()
    await flushPromises()
    await wrapper.find('[data-testid="rdf-preview-sha"]').setValue('deadbeef')
    await wrapper.find('[data-testid="rdf-preview-lookup"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="rdf-preview-error"]').text()).toContain('导入工件不存在: deadbeef')
    expect(wrapper.find('[data-testid="rdf-preview-result"]').exists()).toBe(false)
  })

  it('非管理员上传/查询按钮禁用', async () => {
    useAuthStore().user = { user_id: 'u1', username: 'u', role: 'user' } as any
    const wrapper = mountPage()
    await flushPromises()
    expect((wrapper.find('[data-testid="rdf-preview-upload"]').element as HTMLButtonElement).disabled).toBe(true)
    expect((wrapper.find('[data-testid="rdf-preview-lookup"]').element as HTMLButtonElement).disabled).toBe(true)
  })

  it('文件上传后调 uploadOntologyRdfXml 并以 artifact_sha256 查预览', async () => {
    uploadMock.mockResolvedValue({
      code: 0,
      data: { artifact_sha256: 'sha-uploaded', sha256: 'sha-uploaded', triple_count: 1, inert: true },
    })
    previewMock.mockResolvedValue({ code: 0, message: 'success', data: PREVIEW })
    const wrapper = mountPage()
    await flushPromises()
    const input = wrapper.find('[data-testid="rdf-preview-file"]')
    const fakeFile = { name: 'sample.rdf', text: async () => '<rdf:RDF/>' }
    Object.defineProperty(input.element, 'files', { value: [fakeFile], configurable: true })
    await input.trigger('change')
    await wrapper.find('[data-testid="rdf-preview-upload"]').trigger('click')
    await flushPromises()

    expect(uploadMock).toHaveBeenCalledWith('<rdf:RDF/>')
    expect(previewMock).toHaveBeenCalledWith('sha-uploaded')
    expect(wrapper.find('[data-testid="rdf-preview-result"]').exists()).toBe(true)
  })
})
