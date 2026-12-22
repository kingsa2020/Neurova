/**
 * 动态路由面包屑取值：`route.matched` 的 child.path 是路由模式
 * （/agent/:agentId/memory），不是实际地址；点击前必须用当前 params 替换占位符。
 */
export function resolveBreadcrumbPath(
  recordPath: string,
  params: Record<string, unknown>,
): string {
  if (!recordPath.includes(':')) return recordPath
  return recordPath.replace(/:([A-Za-z0-9_]+)(?:\([^)]*\))?(?:\*|\+|\?)?/g, (placeholder, name: string) => {
    const value = params[name]
    if (Array.isArray(value)) return value.map(String).join('/')
    return value == null ? placeholder : String(value)
  })
}
