/**
 * 跨文件同名函数盘点守卫（Issue #192 收口）。
 *
 * 事故：Issue #192 的收口评论登记过一条「全仓另有 91 组同名函数……未强行合并」
 * 的待办。口头数字有三重问题——口径未落盘（不可复跑）、分类未做（真重复与
 * 语义各异混在一个数里）、结论未接线（后人无从判断该不该动）。
 *
 * 本守卫把口径与结论钉死，事实源只有两处：
 *   1. `scripts-qa/duplicate-function-audit.mjs` —— 口径与分档的唯一实现；
 *   2. `docs/05-reports/同名函数盘点台账_2026-09-25.md` —— 机器段由脚本生成。
 * 台账机器段与脚本实跑结果不一致即判红（禁止手抄第二份清单，修复教义第 6 条）。
 *
 * 三条判据：
 *   A. A 类（同名同体·无局部耦合）必须为空 —— 真重复一律收口到单一属主，
 *      否则两侧独立演进必然漂移（前例：removePendingFile 少了可选链抛 TypeError）；
 *   B. 台账机器段的 B/C 两组分组与文件清单必须与实跑结果逐组相等；
 *   C. C 类（同名异体）不得被"按名合并"成一个 —— 逐组锁住体数不降级。
 *
 * 基线归属（T04 收口）：
 *   - 跨机器强制的判据（A 类清零、C 类体数不降级、组数口径自洽）只用受跟踪的
 *     源码实时重算，任何环境（含干净 CI）都执行，不读本地生成物；
 *   - 台账是 docs/05-reports 下的本机资料（已退出跟踪），只作为**显式检查输入**
 *     生效：必须通过环境变量 NEUROVA_DUPLICATE_LEDGER 指名路径，未指名时跳过
 *     依赖台账的三格，不再自动嗅探本机旧台账污染默认结果；
 *   - 显式输入存在但读数过期时，先报告「台账已过期」并给出记录值与实扫值，
 *     再比对机器段，提示用 --write-ledger 重生成。
 */
import { describe, expect, it } from 'vitest'
import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import {
  CALIBER_BEGIN,
  CALIBER_END,
  LEDGER_BEGIN,
  LEDGER_END,
  auditDuplicateFunctions,
  inventoryPayload,
  renderCaliberBlock,
  renderLedgerBlock,
  reportCounts,
} from '../../scripts-qa/duplicate-function-audit.mjs'

const LEDGER_PATH = (process.env.NEUROVA_DUPLICATE_LEDGER ?? '').trim()
const LEDGER_REQUESTED = LEDGER_PATH.length > 0
const LEDGER_EXISTS = LEDGER_REQUESTED && existsSync(LEDGER_PATH)

function readLedger(): string {
  // 显式指名了路径却不存在必须判红：静默跳过会把拼错的输入藏起来。
  expect(
    LEDGER_EXISTS,
    `已显式指定本机台账输入 NEUROVA_DUPLICATE_LEDGER=${LEDGER_PATH}，但文件不存在或未指名`,
  ).toBe(true)
  // 行尾归一：台账是脚本 `--write-ledger` 用 `\n` 生成的，而 Windows 上 git 以 CRLF
  // 检出，逐行 join 出来的期望串与文件字节永远不等 ⇒ 整块比对在 Linux 绿、Windows 恒红。
  // 这一格要守的是"台账机器段与实跑口径逐组相等"，与行尾字节无关（同 canvasEdgesStyle
  // 那格同一族：判据绑了机器形态）。
  return readFileSync(LEDGER_PATH, 'utf-8').replace(/\r\n/g, '\n')
}

/** 从台账机器段的 JSON 块读出生成时记录的 scannedFiles，用于显式报告过期。 */
function recordedScannedFiles(ledger: string): number | null {
  const begin = ledger.indexOf(LEDGER_BEGIN)
  const end = ledger.indexOf(LEDGER_END)
  if (begin === -1 || end === -1) return null
  const block = ledger.slice(begin, end)
  const fence = /```json\s*\n([\s\S]*?)\n```/.exec(block)
  if (!fence) return null
  try {
    const payload = JSON.parse(fence[1]) as { scannedFiles?: unknown }
    return typeof payload.scannedFiles === 'number' ? payload.scannedFiles : null
  } catch {
    return null
  }
}

function assertLedgerFresh(ledger: string, report: ReturnType<typeof auditDuplicateFunctions>): void {
  const recorded = recordedScannedFiles(ledger)
  if (recorded === null) return
  expect(
    recorded,
    `本机台账已过期：台账记录 scannedFiles=${recorded}，当前实扫=${report.scannedFiles}。`
      + `台账是生成物，请重跑 node scripts-qa/duplicate-function-audit.mjs --write-ledger "${LEDGER_PATH}" 并复核差异`,
  ).toBe(report.scannedFiles)
}

describe('跨文件同名函数盘点', () => {
  it('A 类（同名同体·无局部耦合）已清零，真重复全部收口到单一属主', () => {
    const { tiers } = auditDuplicateFunctions()
    const remaining = tiers.A.map((group) => `${group.name} → ${group.sites.join(' , ')}`)
    expect(
      remaining,
      `以下同名同体函数仍在多处各留一份定义（各自漂移的起点），须收口到单一属主:\n${remaining.join('\n')}`,
    ).toEqual([])
  })

  it.skipIf(!LEDGER_REQUESTED)('显式台账输入与实跑结果逐组相等（本机生成物，非跨机器基线）', () => {
    const ledger = readLedger()
    const report = auditDuplicateFunctions()
    assertLedgerFresh(ledger, report)
    const expected = renderLedgerBlock(report)
    const begin = ledger.indexOf(LEDGER_BEGIN)
    const end = ledger.indexOf(LEDGER_END)
    expect(begin, '台账缺少机器段起始标记').toBeGreaterThan(-1)
    expect(end, '台账缺少机器段结束标记').toBeGreaterThan(begin)
    const actual = ledger.slice(begin, end + LEDGER_END.length)
    expect(
      actual,
      '台账机器段与实跑口径不一致：请重跑 node scripts-qa/duplicate-function-audit.mjs --write-ledger <台账>',
    ).toBe(expected)
  })

  it.skipIf(!LEDGER_REQUESTED)('B/C 两组在台账里有逐组处置行，不停留在「未强行合并」一句口头话', () => {
    const report = auditDuplicateFunctions()
    const ledger = readLedger()
    const payload = inventoryPayload(report)
    const missing = [...payload.tierB, ...payload.tierC]
      .filter((group) => !ledger.includes(`| ${group.name} |`))
      .map((group) => group.name)
    expect(
      missing,
      `以下同名函数组在台账里没有处置结论行（按模块评估的结论必须逐组可见）:\n${missing.join('\n')}`,
    ).toEqual([])
  })

  it('C 类（同名异体）不得被按名强行合并：逐组锁住体数不降级', () => {
    const { tiers } = auditDuplicateFunctions()
    const collapsed = tiers.C.filter((group) => (group.variants ?? 0) < 2).map((group) => group.name)
    expect(collapsed, '同名异体的「体数」掉到 1 说明已被按名合并').toEqual([])
    // 同名异体组里，至少这几组是"同名同意图、口径不同"的高危项，必须保留差异。
    // （formatDate 已于 2026-11-04 合法消亡：三页错误体被正确命名的单源
    //   formatEpochSecondDate 替代，仅剩 MetacognitionPage 的 ISO 语义体——
    //   不再构成同名异体组；若未来同名多体重现，把它加回本清单。
    //   getFileIcon 已于 2026-12-22 §4.7 F-32 合法消亡：AgentFilePage/FilePage
    //   两份 emoji 实现收口到 utils/fileKind.getFileEmoji，仅剩 Icon 名版本。）
    const hazardous = ['formatTime', 'formatSize']
    for (const name of hazardous) {
      const groups = tiers.C.filter((group) => group.name === name)
      expect(groups.length, `${name} 应作为同名异体登记在 C 类`).toBe(1)
    }
  })

  it.skipIf(!LEDGER_REQUESTED)('口径候选表是生成物：台账 §1.1 的每个读数都必须等于同一脚本的实跑值', () => {
    const ledger = readLedger()
    const report = auditDuplicateFunctions()
    assertLedgerFresh(ledger, report)
    const begin = ledger.indexOf(CALIBER_BEGIN)
    const end = ledger.indexOf(CALIBER_END)
    expect(begin, '台账缺少口径候选段起始标记').toBeGreaterThan(-1)
    expect(end, '台账缺少口径候选段结束标记').toBeGreaterThan(begin)
    const actual = ledger.slice(begin, end + CALIBER_END.length)
    expect(
      actual,
      '台账口径候选段与实跑口径不一致：手抄读数会脱节，请重跑 node scripts-qa/duplicate-function-audit.mjs --write-ledger <台账>',
    ).toBe(renderCaliberBlock(report))
  })

  it('组数口径自洽：唯一名字数等于三档名字并集，不得把重叠组当两条独立名字相加', () => {
    const report = auditDuplicateFunctions()
    const counts = reportCounts(report)
    const union = new Set(
      [...report.tiers.A, ...report.tiers.B, ...report.tiers.C].map((group) => group.name),
    )
    expect(counts.crossFileUniqueNames, '唯一名字数必须与三档名字并集相等').toBe(union.size)
    // 同一个名字可同时落在同体档与异体档：此时组数之和必然大于唯一名字数，
    // 任何「唯一名字 = 同体组数 + 异体组数」的写法都必须被这条咬住。
    if (counts.sameBodyGroups + counts.variantBodyGroups > counts.crossFileUniqueNames) {
      expect(
        counts.overlappingNames.length,
        '组数之和大于唯一名字数时，重叠名必须被逐个点名，否则读数无法复算',
      ).toBeGreaterThan(0)
    }
  })
})
