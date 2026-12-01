/**
 * AuditPage lineage 表 row-key 唯一性契约。
 *
 * 后端 SwarmLineageAuditRow 的 subagent_id 可为空字符串——多条空串行
 * 会让 antd TableBody 抛 "Duplicate keys found during update"。
 * row-key 必须是函数式，空 subagent_id 降级用 agent_id:trace_id 组合键。
 */
import { describe, it, expect } from 'vitest'
import AuditPageSource from '@/pages/AuditPage.vue?raw'

describe('AuditPage lineage table row-key', () => {
  it('row-key 是函数式（不是字符串 "subagent_id"）', () => {
    // 剔注释后检查：row-key 必须绑定到函数，不是字符串
    const code = AuditPageSource.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '')
    expect(code).toMatch(/:row-key\s*=\s*"[^"]*"/)
    // 不允许出现 row-key="subagent_id" 字符串形态
    expect(code).not.toMatch(/row-key="subagent_id"/)
  })

  it('空 subagent_id 降级用 agent_id:trace_id 组合键', () => {
    const code = AuditPageSource.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '')
    // 函数体必须含降级分支
    expect(code).toMatch(/subagent_id\s*\|\|\s*`[^`]*agent_id[^`]*trace_id[^`]*`/)
  })
})