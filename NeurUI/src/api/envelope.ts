/**
 * 后端响应信封解包单点（审计 §6.2：收口前端 as any 信封解包热点）。
 *
 * 真实契约：axios 响应拦截器（`api/index.ts`）已剥掉 axios response 层，
 * 调用方拿到的是后端响应体 `ApiResponse<T> = { code, message, data: T }`。
 * 历史接口与测试夹具还会出现再套一层 data 的 `{ data: { data: T } }`、
 * 仍带 axios 层的 `{ data: { code, data: T } }`，或直接返回载荷本身。
 *
 * 规则：仅当对象带 `data` 且形态是信封（只含 `data`，或同时带 `code`/`success`）
 * 时剥一层 `data`，最多两层；未包壳载荷、数组、null/undefined 原样返回。
 * 载荷自身的 `data` 子字段不会被误剥，解包失败语义仍由调用方按原约定处理。
 */
const isRecord = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value)

function isEnvelope(value: unknown): value is Record<string, unknown> & { data: unknown } {
  if (!isRecord(value) || !('data' in value)) return false
  const keys = Object.keys(value)
  return keys.length === 1 || 'code' in value || 'success' in value
}

/** 解包后端响应外壳（最多两层 data），返回业务载荷。 */
export function unwrapApiEnvelope<T = unknown>(res: unknown): T {
  let current = res
  for (let depth = 0; depth < 2 && isEnvelope(current); depth++) {
    current = current.data
  }
  return current as T
}
