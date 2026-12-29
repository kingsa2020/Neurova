/**
 * AIGC 媒体 URL 拼接单源（P1-7）。
 *
 * 鸿蒙 HttpClient.baseUrl 为 ServerProfiles.getActiveApiBase() = `{origin}/api/v1`
 * （中继为 `{relay}/t/{routeId}/api/v1`），而后端账本产物 url 已带
 * `/api/v1/generation/files/...`。两者直接相加会产出 `/api/v1/api/v1/...`；
 * 此处以 base 的 `/api/v1` 尾缀为准去重，保留中继路径与 query。
 */

/** base 与相对路径 → 单前缀绝对 URL；http(s) 绝对地址原样返回。 */
export function resolveMediaUrl(base: string, path: string): string {
  const rawPath = (path || '').trim();
  if (rawPath.length === 0) {
    return '';
  }
  if (rawPath.startsWith('http://') || rawPath.startsWith('https://')) {
    return rawPath;
  }
  const normalizedBase = (base || '').replace(/\/+$/g, '');
  if (normalizedBase.length === 0) {
    return rawPath;
  }
  const withSlash = rawPath.startsWith('/') ? rawPath : '/' + rawPath;
  const apiSuffix = '/api/v1';
  if (
    normalizedBase.endsWith(apiSuffix) &&
    (withSlash === apiSuffix || withSlash.startsWith(apiSuffix + '/'))
  ) {
    return normalizedBase + withSlash.substring(apiSuffix.length);
  }
  return normalizedBase + withSlash;
}
