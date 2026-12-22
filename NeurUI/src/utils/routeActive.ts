/** 路由高亮判定（单一事实源）：精确命中或属于其子路径。 */
export function isActiveRoutePath(currentPath: string, target?: string): boolean {
  if (!target) return false
  return currentPath === target || currentPath.startsWith(target + '/')
}
