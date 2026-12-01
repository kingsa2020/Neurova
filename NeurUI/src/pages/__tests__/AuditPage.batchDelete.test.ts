/**
 * 审计日志全选批量删除契约。
 *
 * 后端 POST /audit/delete（admin 门）按 db_id 批量删除，删除与哈希链重建
 * 同事务（S4 完整性保持）。前端接线契约：
 * 1. 删除经 audit 模块单源（deleteAudit），不裸写 URL；
 * 2. 表格行勾选（row-selection + row-key=db_id）——全选由 antd 内建；
 * 3. 删除前有确认浮层（popconfirm），删除后清空选择并重拉列表；
 * 4. 文案键三件（batchDelete/batchDeleteConfirm/batchDeleted）11 语言齐平。
 */
import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const source = readFileSync(resolve(process.cwd(), 'src/pages/AuditPage.vue'), 'utf-8')
const auditApi = readFileSync(resolve(process.cwd(), 'src/api/modules/audit.ts'), 'utf-8')

const LOCALES = [
  'zh-CN', 'en-US', 'ja-JP', 'ko-KR', 'de-DE', 'es-ES',
  'fr-FR', 'it-IT', 'ru-RU', 'ar-SA', 'hi-IN',
]

describe('审计日志批量删除接线', () => {
  it('删除经 audit 模块单源（不裸写 URL）', () => {
    expect(source).toContain('deleteAudit')
    expect(auditApi).toContain("${BASE}/delete")
    expect(source).not.toMatch(/['"]\/audit\/delete['"]/)
  })

  it('表格行勾选 + row-key=db_id（全选由 antd 内建选择列）', () => {
    expect(source).toContain(':row-selection=')
    expect(source).toContain('row-key="db_id"')
    expect(source).toContain('onSelectionChange')
  })

  it('删除前有确认浮层，删除后清空选择并重拉列表', () => {
    expect(source).toContain('a-popconfirm')
    expect(source).toContain('@confirm="batchDelete"')
    expect(source).toMatch(/selectedRowKeys\.value = \[\]/)
    expect(source).toContain('await fetchAudit()')
  })

  it('okButtonProps 必须 v-bind 绑定（静态字符串触发 prop 类型警告）', () => {
    // kebab 属性写字符串值 = 把 "{ danger: true }" 原样传给 prop（Expected
    // Object, got String）；必须 :ok-button-props 绑定对象。
    // 行级判定：不得存在「行首无冒号」的 ok-button-props 静态写法
    const lines = source.split('\n')
    const staticForm = lines.filter(
      (ln) => /^\s*ok-button-props=/.test(ln) && !/^\s*:ok-button-props=/.test(ln),
    )
    expect(staticForm, `静态写法（缺 v-bind）: ${staticForm.join(' | ')}`).toEqual([])
    expect(source).toMatch(/:ok-button-props="\{ danger: true \}"/)
  })

  it('db_id 由后端列表投影带出（寻址键在前端不手拼）', () => {
    expect(source).toMatch(/data\?\.items/)
  })
})

describe('批量删除文案面', () => {
  it.each(LOCALES)('%s 有批量删除三键', (locale) => {
    const file = readFileSync(resolve(process.cwd(), `src/i18n/locales/${locale}.ts`), 'utf-8')
    for (const key of ['batchDelete', 'batchDeleteConfirm', 'batchDeleted']) {
      const line = file.split('\n').find((ln) => ln.includes(`${key}:`)) ?? ''
      expect(line, `${locale} 缺 audit.${key}`).not.toBe('')
    }
  })
})