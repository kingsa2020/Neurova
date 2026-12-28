/**
 * 后端响应信封解包单源契约（审计 §6.2：前端信封收口消 as any 热点）。
 *
 * 真实契约：axios 响应拦截器已剥掉 axios response 层，返回后端 ApiResponse
 * { code, message, data }；历史接口/测试夹具还可能出现再套一层 data 或仍带
 * axios data 层的形状，以及直接返回载荷。helper 统一剥至多两层 data。
 */
import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { unwrapApiEnvelope } from '@/api/envelope'

describe('unwrapApiEnvelope 契约', () => {
  it('剥 ApiResponse 单层 data', () => {
    expect(unwrapApiEnvelope({ code: 0, message: 'ok', data: { token_budget: 100 } })).toEqual({
      token_budget: 100,
    })
  })

  it('剥纯 { data } 壳', () => {
    expect(unwrapApiEnvelope({ data: { max_retries: 10 } })).toEqual({ max_retries: 10 })
  })

  it('兼容历史双层 data 夹具 { data: { data } } 与仍带 axios 层的 { data: { code, data } }', () => {
    expect(unwrapApiEnvelope({ data: { data: { rsi_phase: 1 } } })).toEqual({ rsi_phase: 1 })
    expect(unwrapApiEnvelope({ data: { code: 0, data: [1, 2] } })).toEqual([1, 2])
  })

  it('未包壳载荷原样返回；载荷自身的 data 子字段不被误剥', () => {
    const direct = { items: [1], total: 1 }
    expect(unwrapApiEnvelope(direct)).toBe(direct)
    const withData = { items: [], data: { nested: true } }
    expect(unwrapApiEnvelope(withData)).toBe(withData)
  })

  it('数组与空值原样返回不抛', () => {
    const arr = [{ id: 'a' }]
    expect(unwrapApiEnvelope(arr)).toBe(arr)
    expect(unwrapApiEnvelope(null)).toBeNull()
    expect(unwrapApiEnvelope(undefined)).toBeUndefined()
  })
})

describe('信封收口守卫（审计 §6.2 热点）', () => {
  const pages = ['src/pages/SettingPage.vue', 'src/pages/AgentSkillPage.vue']
  for (const rel of pages) {
    it(`${rel} 不再有信封解包 as any 热点`, () => {
      const src = readFileSync(resolve(process.cwd(), rel), 'utf-8')
      expect(src, `${rel} 仍含 as any`).not.toContain('as any')
      expect(src, `${rel} 应消费 unwrapApiEnvelope 单源`).toContain('unwrapApiEnvelope')
    })
  }
})
