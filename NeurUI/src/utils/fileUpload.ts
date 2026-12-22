/**
 * 上传响应取字段的单一事实源（§4.7 F-34）。
 *
 * 后端 /files/upload 返回裸 FileInfo（无信封，字段 file_id/filename/path）；
 * 测试夹具偶有 .data 包裹形态，这里统一解包，页面不再各自写 `res?.data?.path || res?.path`。
 */
function unwrapUploadBody(res: unknown): Record<string, unknown> | null {
  const body =
    res && typeof res === 'object' && 'data' in res
      ? (res as { data?: unknown }).data ?? res
      : res
  if (!body || typeof body !== 'object') return null
  return body as Record<string, unknown>
}

export function extractUploadedFilePath(res: unknown): string {
  const body = unwrapUploadBody(res)
  const path = body?.path
  return typeof path === 'string' ? path : ''
}

export function extractUploadedFileIdFromBody(res: unknown): string {
  const body = unwrapUploadBody(res)
  const fid = body?.file_id ?? body?.id
  return typeof fid === 'string' ? fid : ''
}
