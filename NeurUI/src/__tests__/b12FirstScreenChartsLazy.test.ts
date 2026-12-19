/**
 * B12 残余守卫：ECharts / VChart 不得静态进入首屏入口。
 *
 * 图表只在 Dashboard/TokenActivity/AgentPersonality 等页面渲染；main.ts 必须
 * 通过异步组件按需加载，禁止静态 import echarts 或 vue-echarts。
 */
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const root = process.cwd()

describe('B12 首屏图表库懒加载', () => {
  it('main.ts 不静态引入 echarts/vue-echarts 且使用异步 VChart', () => {
    const main = readFileSync(resolve(root, 'src/main.ts'), 'utf-8')
    expect(main).not.toMatch(/from\s+['"]echarts(?:\/[^'"]*)?['"]/)
    expect(main).not.toMatch(/from\s+['"]vue-echarts['"]/)
    expect(main).toMatch(/AsyncVChart/)
    expect(existsSync(resolve(root, 'src/components/AsyncVChart.ts'))).toBe(true)
  })
})
