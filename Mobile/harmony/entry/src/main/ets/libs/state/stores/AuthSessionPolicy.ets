/**
 * AuthSessionPolicy - 401 统一刷新门（C10 / H-04，纯逻辑 Node 可测）。
 *
 * HttpClient 在 401 广播 auth:unauthorized；AuthStore 据此单飞刷新一次，
 * 但 login/logout/refresh 自身的 401 不进入刷新，避免递归/登出循环。
 */

export function shouldRefreshOnUnauthorized(url: string): boolean {
  const path = String(url || '');
  if (path.indexOf('/auth/refresh') >= 0) return false;
  if (path.indexOf('/auth/login') >= 0) return false;
  if (path.indexOf('/auth/logout') >= 0) return false;
  return true;
}

export class UnauthorizedRefreshGate {
  private inFlight: boolean = false;

  /** 抢到单飞刷新权返回 true；并发 401 与 auth 自身端点返回 false。 */
  tryStart(url: string): boolean {
    if (!shouldRefreshOnUnauthorized(url)) return false;
    if (this.inFlight) return false;
    this.inFlight = true;
    return true;
  }

  finish(): void {
    this.inFlight = false;
  }
}
