// vue-router 4 迁移契约（VUE_ROUTER_R0025）：navigation guard 的 next() 回调形态已弃用，
// 必须返回值形态：`next()` → `return`、`next(false)` → `return false`、`next("/p")` → `return "/p"`。
// 本测试钉住 src/router/index.ts 的 beforeEach 守卫：不再声明 next 参数、不再调用 next()。
// 行为面（未认证跳转/受限模块兜底）的事实由既有页面级用例与 401 拦截器口径共用 loginHref
// 保证——本测试只守"弃用形态不复现"这一条迁移契约。
import { describe, expect, it } from 'vitest'

// 与 loginRedirectKeepsDestination.test.ts 同手法：vite ?raw 原样导入源码文本
import source from '../index.ts?raw'

const guardBody = source.match(/router\.beforeEach\(\([^)]*\)\s*=>\s*\{([\s\S]*?)\n\}\)/)
  ? source.match(/router\.beforeEach\(\([^)]*\)\s*=>\s*\{([\s\S]*?)\n\}\)/)![1]
  : ''

describe('navigation guard return style (VUE_ROUTER_R0025)', () => {
  it('beforeEach 守卫不再声明 next 回调参数', () => {
    expect(source).not.toMatch(/router\.beforeEach\(\s*\(\s*[^)]*\bnext\b/)
  })

  it('守卫体内不再调用 next()', () => {
    expect(guardBody).toBeTruthy()
    expect(guardBody).not.toMatch(/\bnext\s*\(/)
  })

  it('守卫沿用 return 值形态（重定向与放行都以 return 表达）', () => {
    expect(guardBody).toMatch(/return\s+loginHref\(/)
    expect(guardBody).toMatch(/return\s+\{\s*name:\s*'Dashboard'/)
    expect(guardBody).toMatch(/return\s*$/m)
  })
})