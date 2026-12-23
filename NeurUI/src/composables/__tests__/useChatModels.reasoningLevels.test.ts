import { describe, it, expect, vi, beforeEach } from 'vitest'

const listModels = vi.hoisted(() => vi.fn())
const listProviders = vi.hoisted(() => vi.fn())

vi.mock('@/api/modules/models', () => ({ listModels: (...a: any[]) => listModels(...a) }))
vi.mock('@/api/modules/providers', () => ({ listProviders: (...a: any[]) => listProviders(...a) }))
vi.mock('@/stores/agents', () => ({ useAgentStore: () => ({ currentAgentId: '', updateAgent: vi.fn() }) }))
vi.mock('@/router', () => ({ default: { push: vi.fn() } }))
vi.mock('@/utils/message', () => ({ uiMessage: { success: vi.fn(), error: vi.fn() } }))

describe('useChatModels — 模型切换对齐模型推理等级', () => {
  beforeEach(() => {
    vi.resetModules()
    vi.clearAllMocks()
    listProviders.mockResolvedValue([])
    listModels.mockResolvedValue([
      {
        model_id: 'GLM-5.4', name: 'GLM-5.4', provider: 'openai',
        capabilities: ['text', 'reasoning'], context_window: 262144,
        reasoning_levels: ['low', 'high', 'max'], connectable: true,
      },
      {
        model_id: 'text-only', name: 'Text Only', provider: 'openai',
        capabilities: ['text'], context_window: 8192, connectable: true,
      },
    ])
  })

  it('选中模型暴露其 reasoning_levels（低→高）；未配置时为空数组回落旧三档', async () => {
    const { useChatModels } = await import('@/composables/useChatModels')
    const api = useChatModels()
    await api.loadChatModels(true)

    api.selectedModel.value = 'GLM-5.4'
    expect(api.selectedModelReasoningLevels.value).toEqual(['low', 'high', 'max'])

    api.selectedModel.value = 'text-only'
    expect(api.selectedModelReasoningLevels.value).toEqual([])

    api.selectedModel.value = ''
    expect(api.selectedModelReasoningLevels.value).toEqual([])
  })
})
