/**
 * 模型编辑弹窗（按设计稿字段）+ 一键综合检测（单按钮）。
 * - 智能配置 / 模型 ID / 上下文窗口 / 最大输出 Token / 高级配置
 * - 输入类型(文本锁定/图片/视频/PDF)、模型能力(结构化输出/原生联网搜索/对话中系统消息)
 * - 推理等级（低→高，可 + 新增）与当前等级 JSON 参数映射
 * - 行内单按钮 `detectModelCapsTip` 走 deep=true 综合探测并就地显示结果
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'

const listProviders = vi.hoisted(() => vi.fn())
const listModels = vi.hoisted(() => vi.fn())
const updateModel = vi.hoisted(() => vi.fn().mockResolvedValue({ data: null }))
const detectCapabilities = vi.hoisted(() => vi.fn())

vi.mock('@/api/modules/providers', () => ({
  listProviders: (...a: any[]) => listProviders(...a),
  getActiveModel: vi.fn().mockResolvedValue({ data: {} }),
  activateModel: vi.fn().mockResolvedValue({ data: null }),
  updateProvider: vi.fn().mockResolvedValue({ data: null }),
  createProvider: vi.fn().mockResolvedValue({ data: null }),
  deleteProvider: vi.fn().mockResolvedValue({ data: null }),
  discoverModels: vi.fn().mockResolvedValue({ data: { models: [] } }),
  discoverModelsStructured: vi.fn().mockResolvedValue({ data: { models: [], success: true } }),
  mergeDiscoveredModels: vi.fn().mockResolvedValue({ code: 0, data: { merged_count: 0 } }),
  filterProviderModels: vi.fn().mockResolvedValue({ data: { models: [] } }),
  getProviderSeries: vi.fn().mockResolvedValue({ data: { series: [] } }),
  testConnection: vi.fn(),
}))
vi.mock('@/api/modules/models', () => ({
  listModels: (...a: any[]) => listModels(...a),
  updateModel: (...a: any[]) => updateModel(...a),
  deleteModel: vi.fn().mockResolvedValue({ data: null }),
  detectCapabilities: (...a: any[]) => detectCapabilities(...a),
}))
vi.mock('@/api/modules/settings', () => ({
  getSettings: vi.fn().mockResolvedValue({ data: {} }),
  updateSettings: vi.fn().mockResolvedValue({ data: {} }),
}))
vi.mock('@/api', () => ({
  request: { get: vi.fn().mockResolvedValue({ data: {} }), put: vi.fn(), post: vi.fn(), delete: vi.fn() },
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))
vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ user: { username: 'admin', role: 'admin' } }),
}))
const message = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() }))
vi.mock('ant-design-vue', () => ({ message }))

import ModelPage from '../ModelPage.vue'

const messages = {
  common: { search: '搜索', cancel: '取消', save: '保存', success: '成功', error: '失败', close: '关闭', confirm: '确认', add: '添加', delete: '删除', edit: '编辑' },
  model: {
    title: '模型管理', models: '模型', modelManagement: '模型管理', discover: '发现模型',
    detectCaps: '检测能力', detectCapsTip: '检测', detectCapsDone: '已检测 {n}',
    detectModelCapsTip: '一键检测', detectModelCapsDone: '检测完成：{detail}', detectModelCapsFailed: '检测失败',
    editModel: '编辑模型', editModelConfig: '编辑模型配置', smartConfig: '智能配置',
    smartConfigHint: 'h', contextWindow: '上下文窗口', contextWindowHint: 'h', contextWindowPlaceholder: 'p',
    maxOutputTokens: '最大输出 Token', maxOutputTokensHint: 'h', maxOutputTokensPlaceholder: 'p',
    advancedConfig: '高级配置', inputTypes: '输入类型', inputTypesHint: 'h',
    inputTypeText: '文本', inputTypeImage: '图片', inputTypeVideo: '视频', inputTypePdf: 'PDF',
    modelCapabilities: '模型能力', modelCapabilitiesHint: 'h',
    capStructuredOutput: '结构化输出', capNativeWebSearch: '原生联网搜索', capSystemMessages: '对话中系统消息',
    reasoningLevels: '推理等级（从低到高）', reasoningLevelsHint: 'h',
    reasoningParamMap: '推理参数映射', reasoningParamMapHint: 'h',
    reasoningParamsInvalid: 'JSON 必须是对象', reasoningLevelInvalid: '等级名非法',
    addLevel: '添加推理等级', addLevelPlaceholder: '等级名', removeLevel: '移除等级', resetForm: '重置表单',
    modelId: '模型 ID', modelNameOptional: '显示名称', userAdded: '手动添加', freeModels: '免费', builtin: '内置',
    settings: '设置', delete: '删除', searchProviders: '搜索服务商', searchModels: '搜索模型',
    noModels: '暂无模型', addModel: '添加模型', modelAlreadyExists: '模型 {name} 已存在',
  },
  nav: {},
  ui: { providerNsc: '国家超算互联网', providerSensetime: '商汤', providerXiaomi: '小米', text: '文本', egModelId: 'model-id', egModelName: 'name' },
}

const globalStubs = {
  GlassCard: { props: ['title', 'variant', 'padding'], template: '<div><slot name="header"/><slot/></div>' },
  GlassButton: { props: ['variant', 'size', 'loading', 'title'], emits: ['click'], template: '<button :title="title" :disabled="loading" @click="$emit(\'click\')"><slot/></button>' },
  'a-select': { props: ['value'], template: '<select><slot/></select>' },
  'a-select-option': { template: '<option><slot/></option>' },
  'a-switch': { props: ['checked'], template: '<button class="ant-switch" />' },
  'a-spin': { props: ['spinning'], template: '<div><slot/></div>' },
  'a-tag': { template: '<span><slot/></span>' },
  'a-badge': { template: '<span><slot/></span>' },
  'a-tooltip': { template: '<span><slot/></span>' },
  'a-popconfirm': { template: '<span><slot/></span>' },
}

function mountPage() {
  const i18n = createI18n({ legacy: false, locale: 'zh-CN', missingWarn: false, messages: { 'zh-CN': messages } })
  return mount(ModelPage, { global: { plugins: [i18n], stubs: globalStubs }, attachTo: document.body })
}

async function openModelManagement() {
  mountPage()
  await flushPromises()
  const card = [...document.querySelectorAll('.nr-pv-card')].find((c) => (c.textContent || '').includes('OpenAI'))
  ;(card!.querySelector('.nr-pv-actions .nr-action-btn.primary') as HTMLButtonElement).click()
  await flushPromises()
}

function setInput(el: HTMLInputElement | HTMLTextAreaElement, value: string) {
  el.value = value
  el.dispatchEvent(new Event('input'))
}

describe('ModelPage — 模型编辑弹窗与一键检测', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    listProviders.mockResolvedValue({
      data: [{ provider_id: 'openai', name: 'OpenAI', api_key: 'sk-test', models: [{ id: 'GLM-5.4', name: 'GLM-5.4' }] }],
    })
    listModels.mockResolvedValue({
      data: [{
        model_id: 'GLM-5.4', name: 'GLM-5.4', provider: 'openai',
        capabilities: ['text', 'reasoning', 'vision', 'video'],
        context_window: 500000, max_output_tokens: 128000,
        input_types: ['text', 'image', 'video'], structured_output: false,
        native_web_search: true, system_messages: true, smart_config: true,
        reasoning_levels: ['low', 'high', 'max'],
        reasoning_param_map: { high: { thinking: { type: 'enabled', budget_tokens: 4096 } } },
      }],
    })
  })

  afterEach(() => {
    document.body.innerHTML = ''
  })

  it('编辑弹窗按设计稿渲染并保存全部模型配置字段', async () => {
    await openModelManagement()
    const item = [...document.querySelectorAll('.nr-mm-list .nr-mm-item')].find((r) => (r.textContent || '').includes('GLM-5.4'))!
    const editBtn = [...item.querySelectorAll('.nr-mm-icon-btn')].find((b) => b.getAttribute('title') === '编辑模型')!
    ;(editBtn as HTMLButtonElement).click()
    await flushPromises()

    const modal = document.querySelector('.nr-edit-modal') as HTMLElement
    expect(modal, '应打开编辑模型配置弹窗').toBeTruthy()
    expect(modal.textContent).toContain('编辑模型配置')
    expect(modal.textContent).toContain('高级配置')
    expect(modal.textContent).toContain('结构化输出')
    expect(modal.textContent).toContain('原生联网搜索')
    expect(modal.textContent).toContain('对话中系统消息')
    expect(modal.textContent).toContain('推理等级（从低到高）')
    expect(modal.textContent).toContain('推理参数映射')

    setInput(modal.querySelector('[data-testid="model-edit-context"]') as HTMLInputElement, '600000')
    setInput(modal.querySelector('[data-testid="model-edit-max-output"]') as HTMLInputElement, '64000')
    ;(modal.querySelector('[data-testid="model-edit-type-pdf"]') as HTMLButtonElement).click()
    ;(modal.querySelector('[data-testid="model-edit-structured-output"]') as HTMLButtonElement).click()
    await flushPromises()

    ;(modal.querySelector('[data-testid="model-edit-save"]') as HTMLButtonElement).click()
    await flushPromises()

    expect(updateModel).toHaveBeenCalled()
    const [calledId, payload] = updateModel.mock.calls[0]
    expect(calledId).toBe('GLM-5.4')
    expect(payload).toMatchObject({
      id: 'GLM-5.4',
      provider_id: 'openai',
      context_window: 600000,
      max_output_tokens: 64000,
      smart_config: true,
      input_types: ['text', 'image', 'video', 'pdf'],
      structured_output: true,
      native_web_search: true,
      system_messages: true,
      reasoning_levels: ['low', 'high', 'max'],
      reasoning_param_map: { high: { thinking: { type: 'enabled', budget_tokens: 4096 } } },
    })
  })

  it('一键检测按钮走 deep 综合探测并就地显示结果', async () => {
    detectCapabilities.mockResolvedValue({
      code: 0,
      data: {
        detected: 1,
        results: [],
        result: {
          supported: true,
          context_window: 262144,
          max_output_tokens: 65536,
          input_types: ['text', 'image', 'video'],
        },
      },
    })
    await openModelManagement()
    const item = [...document.querySelectorAll('.nr-mm-list .nr-mm-item')].find((r) => (r.textContent || '').includes('GLM-5.4'))!
    const detectBtn = [...item.querySelectorAll('.nr-mm-icon-btn')].find((b) => b.getAttribute('title') === '一键检测')!
    expect(item.querySelectorAll('.nr-mm-icon-btn').length).toBe(4)
    ;(detectBtn as HTMLButtonElement).click()
    await flushPromises()

    expect(detectCapabilities).toHaveBeenCalledWith({
      provider_id: 'openai', model_id: 'GLM-5.4', force: true, deep: true,
    })
    const result = document.querySelector('.nr-mm-item-result') as HTMLElement
    expect(result).toBeTruthy()
    expect(result.className).toContain('result-success')
    expect(result.textContent).toContain('ctx 262K')
    expect(result.textContent).toContain('out 66K')
    expect(result.textContent).toContain('text/image/video')
  })
})
