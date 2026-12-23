import { beforeEach, describe, expect, it } from 'vitest'
import {
  useThinkingEffort,
  _resetThinkingEffortForTest,
  isValidThinkingEffort,
  THINKING_EFFORTS,
} from '@/composables/useThinkingEffort'

describe('useThinkingEffort', () => {
  beforeEach(() => {
    localStorage.clear()
    _resetThinkingEffortForTest()
  })

  it('提供旧三档思考程度常量', () => {
    expect(THINKING_EFFORTS).toEqual(['light', 'standard', 'deep'])
  })

  it('默认 standard', () => {
    const { effort } = useThinkingEffort()
    expect(effort.value).toBe('standard')
  })

  it('setEffort 更新并持久化到 localStorage', () => {
    const { effort, setEffort } = useThinkingEffort()
    setEffort('deep')
    expect(effort.value).toBe('deep')
    expect(localStorage.getItem('neurova.thinkingEffort')).toBe('deep')
  })

  it('接受模型自定义推理等级（low/high/max 等）', () => {
    const { effort, setEffort } = useThinkingEffort()
    setEffort('MAX')
    expect(effort.value).toBe('max')
    expect(localStorage.getItem('neurova.thinkingEffort')).toBe('max')
  })

  it('重新挂载时从 localStorage 恢复', () => {
    localStorage.setItem('neurova.thinkingEffort', 'high')
    _resetThinkingEffortForTest() // 模拟重新挂载
    const { effort } = useThinkingEffort()
    expect(effort.value).toBe('high')
  })

  it('localStorage 中的非法值回退为 standard', () => {
    localStorage.setItem('neurova.thinkingEffort', 'bad value!')
    _resetThinkingEffortForTest()
    const { effort } = useThinkingEffort()
    expect(effort.value).toBe('standard')
  })

  it('setEffort 忽略非法档位', () => {
    const { effort, setEffort } = useThinkingEffort()
    expect(isValidThinkingEffort('bad value!')).toBe(false)
    setEffort('bad value!')
    expect(effort.value).toBe('standard')
  })
})
