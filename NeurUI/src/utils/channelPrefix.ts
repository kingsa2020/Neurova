/** 渠道 bot_prefix 提取（单一事实源）：缺省或非字符串一律空串。 */
export function botPrefixOf(
  savedExtras: Record<string, Record<string, unknown>>,
  backendType: string,
): string {
  const extra = savedExtras[backendType] || {}
  return typeof extra.bot_prefix === 'string' ? extra.bot_prefix : ''
}
