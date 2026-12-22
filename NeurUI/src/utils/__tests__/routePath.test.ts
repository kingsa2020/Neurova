import { describe, it, expect } from 'vitest'
import { resolveBreadcrumbPath } from '@/utils/routePath'

describe('resolveBreadcrumbPath（§4.7 F-11）', () => {
  it('用当前 params 替换动态段占位符', () => {
    expect(resolveBreadcrumbPath('/agent/:agentId/memory', { agentId: 'a1' })).toBe('/agent/a1/memory')
    expect(resolveBreadcrumbPath('/projects/:id', { id: 'p-9' })).toBe('/projects/p-9')
  })

  it('静态路径原样返回', () => {
    expect(resolveBreadcrumbPath('/dashboard', {})).toBe('/dashboard')
  })

  it('缺失参数保留占位符，不生成 undefined 路径', () => {
    expect(resolveBreadcrumbPath('/agent/:agentId/memory', {})).toBe('/agent/:agentId/memory')
  })

  it('数组参数按路径段拼接', () => {
    expect(resolveBreadcrumbPath('/files/:pathMatch(.*)*', { pathMatch: ['a', 'b'] })).toBe('/files/a/b')
  })
})
