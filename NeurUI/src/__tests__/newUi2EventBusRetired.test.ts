/**
 * NEW-UI-2 守卫：统一事件总线只有 emit、生产零订阅，已整体退役。
 *
 * 生产源码不得再引用 @/bus 或 bus.emit；bus 模块本身也不得复活。
 */
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const srcRoot = resolve(process.cwd(), 'src')

function walkProductionFiles(dir: string): string[] {
  const files: string[] = []
  for (const name of readdirSync(dir)) {
    const full = join(dir, name)
    if (statSync(full).isDirectory()) {
      if (name === '__tests__') continue
      files.push(...walkProductionFiles(full))
      continue
    }
    if (!/\.(ts|vue)$/.test(name) || /\.test\.ts$/.test(name)) continue
    files.push(full)
  }
  return files
}

describe('NEW-UI-2 事件总线已退役', () => {
  it('bus 模块不存在且生产源码零引用', () => {
    const offenders: string[] = []
    if (existsSync(join(srcRoot, 'bus', 'index.ts'))) {
      offenders.push('src/bus/index.ts')
    }
    for (const file of walkProductionFiles(srcRoot)) {
      const text = readFileSync(file, 'utf-8')
      if (
        /from\s+['"]@\/bus['"]/.test(text)
        || /\bbus\.emit\(/.test(text)
        || /\bfrom\s+['"][^'"]*\/bus(?:\/index)?['"]/.test(text)
      ) {
        offenders.push(file.slice(srcRoot.length + 1))
      }
    }
    expect(offenders).toEqual([])
  })
})
