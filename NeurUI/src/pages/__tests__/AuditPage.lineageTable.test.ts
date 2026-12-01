/**
 * AuditPage lineage 表 row-key 唯一性契约（第二版：数据摄入处保证）。
 *
 * 实测演进：subagent_id 与 trace_id 都可能为空（蜂群 run 未落 subagent 前），
 * 纯字段降级塌缩成 "agent_id:"——同 agent 多行撞键（告警 Duplicate keys
 * "scr_writer:"）。唯一键改由 assignLineageRowKeys 在数据摄入处注入：
 * subagent_id → trace_id → agent_id → 序号 基值 + 撞号去重（-2/-3…）。
 */
import { describe, it, expect } from 'vitest'
import AuditPageSource from '@/pages/AuditPage.vue?raw'

const code = AuditPageSource.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '')

describe('AuditPage lineage table row-key', () => {
  it('row-key 读数据摄入处注入的 rowKey 字段', () => {
    expect(code).toMatch(/row-key="rowKey"/)
    // 旧的函数式降级链不再承担唯一性（已移入摄入函数）
    expect(code).not.toMatch(/:row-key\s*=\s*\(record/)
  })

  it('摄入函数按 subagent_id → trace_id → agent_id → 序号 取基值', () => {
    expect(code).toMatch(/assignLineageRowKeys/)
    expect(code).toMatch(/row\.subagent_id\s*\|\|\s*row\.trace_id\s*\|\|\s*row\.agent_id/)
  })

  it('基值撞号必须去重（同 agent 多行不塌缩）', () => {
    // used Set + 撞号追加 -2/-3… 的循环必须存在
    expect(code).toMatch(/used\.has\(key\)/)
    expect(code).toMatch(/\$\{base\}-\$\{suffix\+\+\}/)
  })
})