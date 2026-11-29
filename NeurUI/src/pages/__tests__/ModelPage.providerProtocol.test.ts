import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'

vi.mock('@/api/modules/providers', () => ({
  listProviders: vi.fn(),
  getActiveModel: vi.fn().mockResolvedValue({ data: {} }),
  activateModel: vi.fn().mockResolvedValue({ data: null }),
  updateProvider: vi.fn().mockResolvedValue({ data: null }),
  createProvider: vi.fn().mockResolvedValue({ data: null }),
  deleteProvider: vi.fn().mockResolvedValue({ data: null }),
  discoverModels: vi.fn(),
  discoverModelsStructured: vi.fn(),
  mergeDiscoveredModels: vi.fn(),
  filterProviderModels: vi.fn(),
  getProviderSeries: vi.fn().mockResolvedValue({ data: [] }),
  testConnection: vi.fn(),
}))
vi.mock('@/api/modules/models', () => ({
  listModels: vi.fn().mockResolvedValue({ data: [] }),
  updateModel: vi.fn().mockResolvedValue({ data: null }),
  deleteModel: vi.fn().mockResolvedValue({ data: null }),
  detectCapabilities: vi.fn(),
  checkModelConnection: vi.fn(),
  probeModelMultimodal: vi.fn(),
  probeOutputLimit: vi.fn(),
}))
vi.mock('@/api/modules/settings', () => ({
  getSettings: vi.fn().mockResolvedValue({ data: {} }),
  updateSettings: vi.fn().mockResolvedValue({ data: {} }),
}))
vi.mock('@/api', () => ({
  request: {
    get: vi.fn().mockResolvedValue({ data: {} }),
    put: vi.fn().mockResolvedValue({ data: {} }),
    post: vi.fn().mockResolvedValue({ data: {} }),
    delete: vi.fn().mockResolvedValue({ data: {} }),
  },
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))
vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ user: { username: 'admin', role: 'admin' } }),
}))
vi.mock('ant-design-vue', () => ({
  message: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}))

import ModelPage from '../ModelPage.vue'
import { createProvider, listProviders, updateProvider } from '@/api/modules/providers'

const messages = {
  common: { cancel: '取消', save: '保存', success: '成功', error: '失败', confirm: '确认' },
  model: {
    searchProviders: '搜索服务商',
    addProvider: '新增服务商',
    addCustomProvider: '新增自定义服务商',
    displayName: '显示名称',
    providerType: '服务商类型',
    typeOpenAI: 'OpenAI 兼容',
    typeAnthropic: 'Anthropic',
    typeGemini: 'Google Gemini',
    typeOllama: 'Ollama',
    typeOpenRouter: 'OpenRouter',
    defaultBaseUrl: '默认 Base URL',
    baseUrl: 'Base URL',
    apiKey: 'API Key',
    apiKeyOptional: '可选',
    create: '创建',
    save: '保存',
    testConnection: '测试连接',
    settings: '设置',
    configureTitle: '配置 {name}',
    providers: '服务商',
    models: '模型',
    noProviders: '暂无服务商',
    custom: '自定义',
    builtin: '内置',
    local: '本地',
    free: '免费',
    modelCount: '{n} 模型',
    noModels: '暂无模型',
  },
  nav: {},
  ui: { providerNsc: '国家超算互联网', providerSensetime: '商汤', providerXiaomi: '小米' },
}

const globalStubs = {
  GlassCard: { props: ['title'], template: '<div><slot name="header"/><slot/></div>' },
  GlassButton: {
    props: ['variant', 'size', 'loading', 'title'],
    emits: ['click'],
    template: '<button :title="title" @click="$emit(\'click\')"><slot/></button>',
  },
  'a-select': {
    props: ['value'],
    emits: ['update:value'],
    template: '<select class="a-select-stub" :data-value="value ?? \'\'" @change="$emit(\'update:value\', $event.target.value)"><slot/></select>',
  },
  'a-select-option': { props: ['value'], template: '<option :value="value"><slot/></option>' },
  'a-spin': { props: ['spinning'], template: '<div><slot/></div>' },
  'a-tag': { template: '<span><slot/></span>' },
  'a-popconfirm': { template: '<span><slot/></span>' },
  Teleport: { template: '<div><slot/></div>' },
}

function mountPage() {
  const i18n = createI18n({ legacy: false, locale: 'zh-CN', missingWarn: false, messages: { 'zh-CN': messages } })
  return mount(ModelPage, { global: { plugins: [i18n], stubs: globalStubs }, attachTo: document.body })
}

function providerCard(wrapper: ReturnType<typeof mountPage>, name: string) {
  const card = wrapper.findAll('.nr-pv-card').find((item) => item.text().includes(name))
  if (!card) throw new Error(`provider card not found: ${name}`)
  return card
}

function buttonByText(root: ParentNode, text: string): HTMLButtonElement {
  const buttons = [...root.querySelectorAll('button')]
  const button = buttons.find((item) => (item.textContent || '').trim() === text)
  if (!button) {
    const labels = buttons.map((item) => (item.textContent || '').trim())
    throw new Error(`button not found: ${text}; available=${JSON.stringify(labels)}`)
  }
  return button as HTMLButtonElement
}

describe('ModelPage — 服务商协议编辑', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(listProviders).mockReset().mockResolvedValue({ data: [] } as never)
    vi.mocked(createProvider).mockReset().mockResolvedValue({ data: null } as never)
    vi.mocked(updateProvider).mockReset().mockResolvedValue({ data: null } as never)
  })

  afterEach(() => {
    document.body.innerHTML = ''
  })

  it('新增服务商后编辑时回显所选协议，修改后随保存下发', async () => {
    vi.mocked(listProviders)
      .mockResolvedValueOnce({ data: [] } as never)
      .mockResolvedValueOnce({
        data: [{
          provider_id: 'my-gemini',
          name: 'My Gemini',
          provider_type: 'gemini',
          base_url: 'https://example.com/v1',
        }],
      } as never)

    const wrapper = mountPage()
    await flushPromises()

    buttonByText(document.body, '+ 新增服务商').click()
    await flushPromises()

    const addModal = wrapper.findAll('.nr-modal').find((modal) => modal.text().includes('新增自定义服务商'))!
    const nameInput = addModal.find('input.nr-input')
    await nameInput.setValue('My Gemini')
    await addModal.find('select.a-select-stub').setValue('gemini')
    buttonByText(addModal.element, '创建').click()
    await flushPromises()

    expect(createProvider).toHaveBeenCalledWith(expect.objectContaining({
      name: 'My Gemini',
      provider_type: 'gemini',
    }))
    expect(listProviders).toHaveBeenCalledTimes(2)

    buttonByText(providerCard(wrapper, 'My Gemini').element, '设置').click()
    await flushPromises()

    const configureModal = wrapper.findAll('.nr-modal').find((modal) => modal.text().includes('配置 My Gemini'))!
    const protocolSelect = configureModal.find('select.a-select-stub')
    expect(protocolSelect.exists(), '编辑弹窗应有协议选择器').toBe(true)
    expect(protocolSelect.attributes('data-value')).toBe('gemini')

    await protocolSelect.setValue('anthropic')
    buttonByText(configureModal.element, '保存').click()
    await flushPromises()

    expect(updateProvider).toHaveBeenCalledWith(
      'my-gemini',
      expect.objectContaining({ provider_type: 'anthropic' }),
    )
  })

  it.each(['openai', 'anthropic', 'gemini', 'ollama', 'openrouter'])(
    '自定义服务商协议 %s 不被压缩成 openai',
    async (providerType) => {
      vi.mocked(listProviders).mockResolvedValue({
        data: [{
          provider_id: `custom-${providerType}`,
          name: `Custom ${providerType}`,
          provider_type: providerType,
          base_url: 'https://example.com/v1',
        }],
      } as never)

      const wrapper = mountPage()
      await flushPromises()
      buttonByText(providerCard(wrapper, `Custom ${providerType}`).element, '设置').click()
      await flushPromises()

      const configureModal = wrapper.findAll('.nr-modal').find((modal) => modal.text().includes(`Custom ${providerType}`))!
      const protocolSelect = configureModal.find('select.a-select-stub')
      expect(protocolSelect.exists(), '编辑弹窗应有协议选择器').toBe(true)
      expect(protocolSelect.attributes('data-value')).toBe(providerType)
    },
  )
})
