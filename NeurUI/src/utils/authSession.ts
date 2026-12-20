/**
 * 会话凭据内存单源 + 旧 localStorage 键清理（C8-B）。
 *
 * 浏览器 access token 只存 JS 内存（页面刷新后由 HttpOnly refresh Cookie 换新），
 * refresh token 由 HttpOnly Cookie 承载，二者都不再写入 localStorage。
 * 三把旧键（auth_token / refresh_token / user）只用于升级迁移：
 * 启动时读取旧 refresh_token 换一次 Cookie，随后连同旧 access/user 一起清除。
 *
 * 键名仍只允许这一处定义，由 `src/utils/__tests__/sessionKeysSingleSource.test.ts`
 * 与 `authSessionOwnerContract.test.ts` 常驻钉住。
 */
import { secureStorage } from '@/utils/security'

export const AUTH_TOKEN_KEY = 'auth_token'
export const AUTH_REFRESH_TOKEN_KEY = 'refresh_token'
export const AUTH_USER_KEY = 'user'

let memoryAccessToken: string | null = null

/** 无凭证给空串而不是 null：调用方拼 `Bearer ${…}` 不会拼出字面 "Bearer null"。 */
export function readAccessToken(): string {
  return memoryAccessToken ?? ''
}

export function storeAccessToken(token: string): void {
  memoryAccessToken = token && token.length > 0 ? token : null
}

export function clearAccessToken(): void {
  memoryAccessToken = null
}

/** 清掉旧版 localStorage 三键（不触碰其他偏好键）。 */
export function clearLegacyAuthStorage(): void {
  secureStorage.remove(AUTH_TOKEN_KEY)
  secureStorage.remove(AUTH_REFRESH_TOKEN_KEY)
  secureStorage.remove(AUTH_USER_KEY)
}

/** 取旧版 localStorage refresh_token 用于一次性迁移，并立即清理三把旧键。 */
export function takeLegacyRefreshToken(): string | null {
  const legacyRefresh = secureStorage.get(AUTH_REFRESH_TOKEN_KEY)
  clearLegacyAuthStorage()
  return legacyRefresh && legacyRefresh.length > 0 ? legacyRefresh : null
}

/** 仅供测试隔离使用：清空内存态（不触碰 DOM storage）。 */
export function resetAccessTokenForTest(): void {
  memoryAccessToken = null
}
