/**
 * HTTP 失败语义单源（P2-7）。
 *
 * HttpClient 对所有非 2xx 统一抛 HttpError 之前，由本模块判定状态、抽取响应体摘要
 * 与用户可见消息：摘要兼容后端 detail/message/error/msg 与 HttpAdapter 的非 JSON 包装
 * （原文本暂存在 data 字段），并在 200 字符处截断，避免把整页 HTML 塞进提示。
 */

const MAX_BODY_SUMMARY_LENGTH = 200;

/** HTTP 状态是否属于成功区间（2xx）；其余（含 0）一律按失败处理。 */
export function isHttpSuccessStatus(status: number): boolean {
  return status >= 200 && status < 300;
}

/** 折叠换行并截断摘要，保留可读前缀。 */
function clipSummary(text: string): string {
  const normalized = text.replace(/\s+/g, ' ').trim();
  if (normalized.length <= MAX_BODY_SUMMARY_LENGTH) {
    return normalized;
  }
  return normalized.substring(0, MAX_BODY_SUMMARY_LENGTH) + '...';
}

function stringifyForSummary(value: Object): string {
  try {
    const text = JSON.stringify(value);
    if (!text) {
      return '';
    }
    return String(text);
  } catch (e) {
    return '';
  }
}

function fieldText(value: Object | null | undefined): string {
  if (value === null || value === undefined) {
    return '';
  }
  if (typeof value === 'string') {
    return (value as string).trim();
  }
  if (typeof value === 'number' || typeof value === 'boolean') {
    return String(value);
  }
  return stringifyForSummary(value);
}

/** 从响应体提取不超过 200 字符的错误摘要；无可用信息时返回空串。 */
export function summarizeHttpBody(data: Object): string {
  if (data === null || data === undefined) {
    return '';
  }
  if (typeof data === 'string') {
    return clipSummary(data as string);
  }
  if (typeof data === 'number' || typeof data === 'boolean') {
    return clipSummary(String(data));
  }
  if (Array.isArray(data)) {
    return clipSummary(stringifyForSummary(data));
  }

  const rec = data as Record<string, Object>;
  const messageText = fieldText(rec['message']);
  const rawText = typeof rec['data'] === 'string' ? (rec['data'] as string) : '';
  const adapterWrapped = rec['code'] === -1 &&
    (messageText === '响应体非 JSON 格式' || messageText === '不支持的响应体类型');
  if (adapterWrapped) {
    const rawSummary = clipSummary(rawText);
    if (rawSummary.length > 0) {
      return rawSummary;
    }
  }
  if (rec['code'] === 0 && messageText === '空响应体') {
    return '';
  }
  if (messageText.length > 0) {
    return clipSummary(messageText);
  }

  const detailText = fieldText(rec['detail']);
  if (detailText.length > 0) {
    return clipSummary(detailText);
  }
  const errorText = fieldText(rec['error']);
  if (errorText.length > 0) {
    return clipSummary(errorText);
  }
  const msgText = fieldText(rec['msg']);
  if (msgText.length > 0) {
    return clipSummary(msgText);
  }
  return clipSummary(stringifyForSummary(rec));
}

/** 组装 HttpError 的用户可见消息（含状态码与摘要；无摘要时给出状态兜底文案）。 */
export function buildHttpErrorMessage(status: number, summary: string): string {
  const trimmed = summary.trim();
  if (trimmed.length > 0) {
    return `HTTP ${status}: ${trimmed}`;
  }
  if (status === 401) {
    return '未授权';
  }
  return `HTTP ${status} 错误`;
}
