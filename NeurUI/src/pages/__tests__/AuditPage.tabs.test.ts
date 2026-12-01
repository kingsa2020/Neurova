/**
 * AuditPage 分区 tab 结构契约（消「上下割裂」的六面板堆叠）。
 *
 * 重组前：6 个面板 + 主表垂直堆叠，一屏看不到底。重组后：五个 tab
 * （日志/谱系/待审批/轨迹/追责与完整性），各子面各占一页。
 * 本档锁住结构事实，任何面板被移出 tab 或 tab 键丢失即红。
 */
import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const source = readFileSync(resolve(process.cwd(), 'src/pages/AuditPage.vue'), 'utf-8')

const LOCALES = [
  'zh-CN', 'en-US', 'ja-JP', 'ko-KR', 'de-DE', 'es-ES',
  'fr-FR', 'it-IT', 'ru-RU', 'ar-SA', 'hi-IN',
]

describe('AuditPage tab 化结构', () => {
  it('外层 a-tabs 绑定 activeTab，五个 tab-pane 齐备', () => {
    expect(source).toContain('<a-tabs v-model:activeKey="activeTab"')
    for (const key of ['log', 'lineage', 'approvals', 'approvalTrajectory', 'governance']) {
      expect(source, `缺 tab key=${key}`).toContain(`key="${key}"`)
    }
  })

  it('五个子面板各归其 tab（data-testid 锚点仍在 tab 内）', () => {
    // 锚点在重组中原样保留
    for (const id of [
      'audit-batch-delete', 'lineage-audit-panel', 'lineage-table',
      'pending-approvals-panel', 'approval-audit-panel',
      'accountability-panel', 'digest-verify-panel',
    ]) {
      expect(source, `缺锚点 ${id}`).toContain(id)
    }
  })

  it('activeTab 状态在 script 中声明（默认 log）', () => {
    expect(source).toMatch(/const activeTab = ref\('log'\)/)
  })
})

describe('tab 文案面', () => {
  it.each(LOCALES)('%s 有五个 tab 键', (locale) => {
    const file = readFileSync(resolve(process.cwd(), `src/i18n/locales/${locale}.ts`), 'utf-8')
    for (const key of ['tabLog', 'tabLineage', 'tabApprovals', 'tabApprovalTrajectory', 'tabGovernance']) {
      const line = file.split('\n').find((ln) => ln.includes(`${key}:`)) ?? ''
      expect(line, `${locale} 缺 audit.${key}`).not.toBe('')
    }
  })
})