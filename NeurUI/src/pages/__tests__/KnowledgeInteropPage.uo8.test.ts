/**
 * UO-8 互操作页适配判据：公开词汇表/契约下载、官方 Ossie profile、OKF 导出与导入。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import { useAuthStore } from '@/stores/auth'

const {
  exportOssieYaml, getOntologyVocabulary, getOntologyContract,
  exportOkfBundle, importOkfBundle, message,
} = vi.hoisted(() => ({
  exportOssieYaml: vi.fn(),
  getOntologyVocabulary: vi.fn(),
  getOntologyContract: vi.fn(),
  exportOkfBundle: vi.fn(),
  importOkfBundle: vi.fn(),
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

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
  exportOssieYaml,
  importOssieYaml: vi.fn(),
  uploadOntologyRdfXml: vi.fn(),
  previewOntologyRdfImport: vi.fn(),
  resolveOntologyIri: vi.fn(),
  getOntologyVocabulary,
  getOntologyContract,
  exportOkfBundle,
  importOkfBundle,
}))

vi.mock('ant-design-vue', () => ({ message }))

import KnowledgeInteropPage from '@/pages/KnowledgeInteropPage.vue'
import { ontologySection } from '@/i18n/locales/_ontologySection'

const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  missingWarn: false,
  fallbackWarn: false,
  messages: { 'zh-CN': { ontology: ontologySection('zh-CN'), common: { error: '操作失败', copied: '已复制' } } },
})

const mountPage = () =>
  mount(KnowledgeInteropPage, {
    global: {
      plugins: [i18n],
      stubs: {
        'a-tag': { template: '<span><slot /></span>' },
        'a-alert': { props: ['message'], template: '<div class="alert">{{ message }}</div>' },
        'a-input': { props: ['value'], emits: ['update:value'], template: '<input class="stub-input" :value="value" @input="$emit(\'update:value\', $event.target.value)" />' },
        'a-textarea': { props: ['value'], emits: ['update:value'], template: '<textarea class="stub-textarea" :value="value" @input="$emit(\'update:value\', $event.target.value)" />' },
        'a-checkbox': { props: ['checked'], emits: ['update:checked'], template: '<input type="checkbox" class="stub-checkbox" :checked="checked" />' },
        'a-button': { template: '<button><slot /></button>' },
        GlassPanel: { template: '<div class="stub-panel"><slot /></div>' },
        GlassButton: { props: ['loading', 'disabled', 'variant'], emits: ['click'], template: '<button class="stub-glass-btn" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>' },
      },
    },
  })

beforeEach(() => {
  vi.clearAllMocks()
  setActivePinia(createPinia())
  useAuthStore().user = { user_id: 'a1', username: 'admin', role: 'admin' } as any
  getOntologyVocabulary.mockResolvedValue('@prefix kbg: <https://neurova.local/knowledge/> .')
  getOntologyContract.mockResolvedValue({
    data: {
      contractVersion: '1.0.0',
      vocabulary: { version: '1.0.0' },
      standards: { ossie: { specVersion: '0.3.0.dev0' }, okf: { version: '0.2' } },
    },
  })
  exportOkfBundle.mockResolvedValue({
    data: { okf_version: '0.2', files: { 'index.md': '---\nokf_version: \'0.2\'\n---\n' } },
  })
  importOkfBundle.mockResolvedValue({
    data: { accepted: true, terms: 3, rules: 1, skipped: 0, baselineId: 'kb_abc' },
  })
  globalThis.URL.createObjectURL = vi.fn(() => 'blob:mock')
  globalThis.URL.revokeObjectURL = vi.fn()
})

describe('KnowledgeInteropPage UO-8 适配', () => {
  it('公开词汇表与契约下载（登录可读，不依赖 admin）并显示契约摘要', async () => {
    useAuthStore().user = { user_id: 'u1', username: 'viewer', role: 'user' } as any
    const wrapper = mountPage()
    await flushPromises()
    expect((wrapper.find('[data-testid="download-vocabulary-btn"]').element as HTMLButtonElement).disabled).toBe(false)
    await wrapper.find('[data-testid="download-vocabulary-btn"]').trigger('click')
    await flushPromises()
    expect(getOntologyVocabulary).toHaveBeenCalledWith('turtle')

    await wrapper.find('[data-testid="download-contract-btn"]').trigger('click')
    await flushPromises()
    expect(getOntologyContract).toHaveBeenCalled()
    const summary = wrapper.find('[data-testid="contract-summary"]').text()
    expect(summary).toContain('contract 1.0.0')
    expect(summary).toContain('ossie 0.3.0.dev0')
    expect(summary).toContain('okf 0.2')
    wrapper.unmount()
  })

  it('导出格式包含官方 Ossie profile 并按 profile=ossie 调接口', async () => {
    const wrapper = mountPage()
    await flushPromises()
    expect(wrapper.find('[data-testid="export-ossie-official-card"]').exists()).toBe(true)
    const wrapper2 = mountPage()
    await flushPromises()
    await wrapper2.find('[data-testid="export-ossie-official-btn"]').trigger('click')
    await flushPromises()
    expect(exportOssieYaml).toHaveBeenCalledWith('ossie')
  })

  it('OKF 导出下载 bundle，导入走 dry-run/apply 并展示统计', async () => {
    const wrapper = mountPage()
    await flushPromises()
    await wrapper.find('[data-testid="okf-export-btn"]').trigger('click')
    await flushPromises()
    expect(exportOkfBundle).toHaveBeenCalled()

    const envelope = { okf_version: '0.2', files: { 'index.md': 'x' } }
    await wrapper.find('[data-testid="okf-import-input"]').setValue(JSON.stringify(envelope))
    await wrapper.find('[data-testid="okf-import-btn"]').trigger('click')
    await flushPromises()
    expect(importOkfBundle).toHaveBeenCalledWith({ 'index.md': 'x' }, false)
    expect(wrapper.find('[data-testid="okf-import-result"]').text()).toContain('kb_abc')
    expect(wrapper.find('[data-testid="okf-import-stats"]').text()).toContain('3')

    importOkfBundle.mockResolvedValueOnce({ data: { accepted: false, terms: 3, rules: 0, skipped: 1, note: 'dry-run' } })
    await wrapper.find('[data-testid="okf-import-input"]').setValue(JSON.stringify({ 'index.md': 'x' }))
    await wrapper.find('[data-testid="okf-import-btn"]').trigger('click')
    await flushPromises()
    expect(importOkfBundle).toHaveBeenLastCalledWith({ 'index.md': 'x' }, false)
  })

  it('OKF dry-run 通过显示预检通过，不误报导入被拒', async () => {
    importOkfBundle.mockResolvedValueOnce({
      data: { accepted: false, dry_run: true, terms: 2, rules: 0, skipped: 0, preflight: [] },
    })
    const wrapper = mountPage()
    await flushPromises()
    await wrapper.find('[data-testid="okf-import-input"]').setValue('{"index.md":"x"}')
    await wrapper.find('[data-testid="okf-import-btn"]').trigger('click')
    await flushPromises()
    const resultText = wrapper.find('[data-testid="okf-import-result"]').text()
    expect(resultText).toContain('预检通过（未落库）')
    expect(resultText).not.toContain('导入被拒')
  })

  it('OKF 非法 JSON 显式报错不发请求', async () => {
    const wrapper = mountPage()
    await flushPromises()
    await wrapper.find('[data-testid="okf-import-input"]').setValue('not-json')
    await wrapper.find('[data-testid="okf-import-btn"]').trigger('click')
    await flushPromises()
    expect(importOkfBundle).not.toHaveBeenCalled()
    expect(message.error).toHaveBeenCalled()
  })
})
