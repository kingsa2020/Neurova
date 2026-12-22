import { describe, it, expect } from 'vitest'
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const root = process.cwd()
const exists = (rel: string) => existsSync(resolve(root, rel))

const RETIRED_API_MODULES = [
  'agent-communication',
  'agent-enhancement',
  'builder',
  'image',
  'logs-api',
  'plugins',
  'runtime',
  'shared-config',
  'synonyms',
]

describe('§4.7 死客户端退役守卫', () => {
  it('9 个零生产引用 API 模块文件已退役', () => {
    for (const name of RETIRED_API_MODULES) {
      expect(exists(`src/api/modules/${name}.ts`), `${name}.ts 仍在`).toBe(false)
    }
  })

  it('barrel 只再导出有真实消费者的 4 个命名空间', () => {
    const text = readFileSync(resolve(root, 'src/api/modules/index.ts'), 'utf-8')
    const exports = [...text.matchAll(/^export \* as (\w+) from '\.\/([\w-]+)'/gm)].map((m) => m[1])
    expect(exports.sort()).toEqual(['enhancedUsersApi', 'sandboxApi', 'statsApi', 'tasksApi'])
  })

  it('死装客户端/死类型/死动画测试镜像已退役', () => {
    expect(exists('src/api/computer.ts')).toBe(false)
    expect(exists('src/types/computer.ts')).toBe(false)
    expect(exists('src/api/__tests__/computerClient.test.ts')).toBe(false)
    expect(exists('src/animations/index.ts')).toBe(false)
    expect(exists('src/types/api.ts')).toBe(false)
    expect(exists('src/styles/tokens.ts')).toBe(false)
    expect(exists('src/styles/__tests__/tokensFixture.ts')).toBe(true)
  })

  it('console 死导出已退役（sendConsoleMessage/uploadConsoleFile/getConsoleWSUrl）', () => {
    const text = readFileSync(resolve(root, 'src/api/modules/console.ts'), 'utf-8')
    for (const dead of ['sendConsoleMessage', 'uploadConsoleFile', 'getConsoleWSUrl']) {
      expect(text).not.toContain(dead)
    }
  })
})
