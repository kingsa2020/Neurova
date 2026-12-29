/**
 * P2-7 守卫：鸿蒙 HttpClient/ChannelIntegrationApi 非 2xx 与业务失败语义（Node 直跑）
 *
 * 审计事实：HttpClient 仅 401 抛错，其余 4xx/5xx 返回 response.data，调用方会把失败当成功；
 * ChannelIntegrationApi.removeConfig 把裸 {success:false} 归一成 code=0；ChannelIntegrationPage
 * 删除后不检查响应直接提示“删除成功”。本套件以真实 HttpClient + 真实 ChannelIntegrationApi
 * 驱动 mock HttpBackend，锁定根修后的错误语义。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, eqStr, source } from './Harness';
import {
  HttpClient,
  HttpError,
} from '../../entry/src/main/ets/libs/api/HttpClient';
import type { HttpBackendResponse } from '../../entry/src/main/ets/libs/api/HttpClient';
import {
  ChannelIntegrationApi,
} from '../../entry/src/main/ets/libs/api/modules/ChannelIntegrationApi';
import type { ApiResponse } from '../../entry/src/main/ets/libs/types';

source('审计 P2-7：鸿蒙 HttpClient 非 2xx/业务失败误报成功');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

class StubBackend {
  status: number = 200;
  data: Object = { code: 0, message: 'ok', data: { ok: true } };
  rawStatus: number = 200;
  rawData: Object = { code: 0, message: 'ok', data: { ok: true } };
  rawCalls: number = 0;

  async request(
    _method: string,
    _url: string,
    _body: Object | null,
    _headers: Record<string, string>,
  ): Promise<HttpBackendResponse> {
    return { status: this.status, data: this.data as Object as ApiResponse<Object> };
  }

  async requestRaw(
    _method: string,
    _url: string,
    _body: string | ArrayBuffer,
    _headers: Record<string, string>,
  ): Promise<HttpBackendResponse> {
    this.rawCalls += 1;
    return { status: this.rawStatus, data: this.rawData as Object as ApiResponse<Object> };
  }
}

async function captureError(promise: Promise<Object>): Promise<HttpError | null> {
  try {
    await promise;
    return null;
  } catch (e) {
    return e as HttpError;
  }
}

function newClient(status: number, data: Object): HttpClient {
  const backend = new StubBackend();
  backend.status = status;
  backend.data = data;
  const client = HttpClient.getInstanceWithBackend(backend);
  client.setBaseUrl('https://api.example.com');
  return client;
}

// ========== 2xx 保持原语义 ==========

{
  const client = newClient(200, { code: 0, message: 'ok', data: { id: 'u1' } });
  const ok = await client.get<Object>('/users/u1');
  check(
    'P2-7 2xx 正常返回 ApiResponse',
    ok.code === 0 && (ok.data as Record<string, Object>)['id'] === 'u1',
  );
}

// ========== 403：抛 HttpError + status/摘要 + http:error 事件 ==========

{
  const client = newClient(403, { code: 403, message: '无权限访问', data: {} });
  const bus = client.getEventBusForTest();
  let httpEvent: Record<string, Object> | null = null;
  const handler = (payload: Object): void => {
    httpEvent = payload as Record<string, Object>;
  };
  bus.on('http:error', handler);
  const err = await captureError(client.get('/admin'));
  bus.off('http:error', handler);

  check('P2-7 403 拒绝为 HttpError', err instanceof HttpError);
  check(
    'P2-7 403 HttpError 保留 status 与 http_403 错误码',
    err !== null && err.status === 403 && err.code === 'http_403',
  );
  check(
    'P2-7 403 HttpError 携带响应体摘要与用户可见消息',
    err !== null &&
      err.bodySummary.indexOf('无权限访问') >= 0 &&
      err.message.indexOf('无权限访问') >= 0,
  );
  const ev = httpEvent as Record<string, Object> | null;
  check(
    'P2-7 403 触发 http:error 事件并带 status/摘要',
    ev !== null &&
      ev['status'] === 403 &&
      String(ev['error'] ?? '').indexOf('无权限访问') >= 0,
  );
}

// ========== 404 FastAPI detail 摘要 ==========

{
  const client = newClient(404, { detail: "Channel 'feishu' not found" });
  const err = await captureError(client.delete('/channel-configs/feishu'));
  check(
    'P2-7 404 拒绝并提取 detail 摘要',
    err !== null &&
      err.status === 404 &&
      err.code === 'http_404' &&
      err.bodySummary.indexOf("Channel 'feishu' not found") >= 0,
  );
}

// ========== 500 非 JSON 响应体：保留状态与原文摘要 ==========

{
  const client = newClient(500, {
    code: -1,
    message: '响应体非 JSON 格式',
    data: 'Internal Server Error upstream text',
  });
  const err = await captureError(client.get('/boom'));
  check(
    'P2-7 500 非 JSON 响应体拒绝并保留原文摘要',
    err !== null &&
      err.status === 500 &&
      err.bodySummary.indexOf('Internal Server Error upstream text') >= 0,
  );
}

// ========== 429：既发限流事件又抛错 ==========

{
  const client = newClient(429, { detail: 'Too Many Requests' });
  const bus = client.getEventBusForTest();
  let rateLimited: Record<string, Object> | null = null;
  let httpEvent: Record<string, Object> | null = null;
  const rateHandler = (payload: Object): void => {
    rateLimited = payload as Record<string, Object>;
  };
  const errorHandler = (payload: Object): void => {
    httpEvent = payload as Record<string, Object>;
  };
  bus.on('api:rate-limited', rateHandler);
  bus.on('http:error', errorHandler);
  const err = await captureError(client.get('/models'));
  bus.off('api:rate-limited', rateHandler);
  bus.off('http:error', errorHandler);

  check(
    'P2-7 429 拒绝为 HttpError(status=429)',
    err !== null && err.status === 429 && err.code === 'http_429',
  );
  check(
    'P2-7 429 触发 api:rate-limited 与 http:error 双事件',
    rateLimited !== null && httpEvent !== null,
  );
}

// ========== 401：保持鉴权事件并统一抛错 ==========

{
  const client = newClient(401, { detail: 'Token expired' });
  const bus = client.getEventBusForTest();
  let unauthorized: Record<string, Object> | null = null;
  const handler = (payload: Object): void => {
    unauthorized = payload as Record<string, Object>;
  };
  bus.on('auth:unauthorized', handler);
  const err = await captureError(client.get('/me'));
  bus.off('auth:unauthorized', handler);

  check(
    'P2-7 401 保持 auth:unauthorized 事件且 HttpError.status=401',
    unauthorized !== null && err !== null && err.status === 401 && err.code === 'http_401',
  );
}

// ========== postMultipart 同契约 ==========

{
  const backend = new StubBackend();
  backend.rawStatus = 502;
  backend.rawData = { message: '上传网关失败' };
  const client = HttpClient.getInstanceWithBackend(backend);
  client.setBaseUrl('https://api.example.com');
  const err = await captureError(
    client.postMultipart('/knowledge/import', 'a.txt', new ArrayBuffer(4), 'text/plain'),
  );
  check(
    'P2-7 postMultipart 非 2xx 拒绝为 HttpError 并带摘要',
    err !== null &&
      err.status === 502 &&
      err.code === 'http_502' &&
      err.bodySummary.indexOf('上传网关失败') >= 0,
  );

  backend.rawStatus = 200;
  backend.rawData = { code: 0, message: 'ok', data: { accepted: true } };
  const ok = await client.postMultipart<Object>(
    '/knowledge/import',
    'a.txt',
    new ArrayBuffer(4),
    'text/plain',
  );
  check(
    'P2-7 postMultipart 2xx 正常返回且确实走了 requestRaw',
    ok.code === 0 && backend.rawCalls === 2,
  );
}

// ========== removeConfig：业务 success=false 不得归一为成功 ==========

{
  const backend = new StubBackend();
  backend.status = 200;
  backend.data = { success: false, message: '渠道配置不存在', agent_id: 'a1' };
  const client = HttpClient.getInstanceWithBackend(backend);
  client.setBaseUrl('https://api.example.com');
  const api = new ChannelIntegrationApi(client);
  const res = await api.removeConfig('a1', 'feishu');
  check('P2-7 removeConfig success=false 归一为非零 code', res.code !== 0);
  eqStr('P2-7 removeConfig 保留后端失败原因', res.message, '渠道配置不存在');

  backend.status = 404;
  backend.data = { detail: "Channel 'feishu' not found" };
  const err = await captureError(api.removeConfig('a1', 'feishu'));
  check(
    'P2-7 removeConfig HTTP 404 拒绝而非返回假成功',
    err !== null && err.status === 404 && err.bodySummary.indexOf("Channel 'feishu' not found") >= 0,
  );

  backend.status = 200;
  backend.data = { success: true, message: 'deleted', agent_id: 'a1' };
  const ok = await api.removeConfig('a1', 'feishu');
  check(
    'P2-7 removeConfig success=true 保持 code=0',
    ok.code === 0 && (ok.data as Record<string, Object>)['success'] === true,
  );
}

// ========== 页面调用点：删除必须检查 res.code，失败走 error 提示 ==========

{
  const pageSrc = readSource('../../entry/src/main/ets/pages/ChannelIntegrationPage.ets');
  const deleteStart = pageSrc.indexOf('private async deleteIntegration(');
  const deleteBlock = pageSrc.substring(
    deleteStart,
    pageSrc.indexOf('build()', deleteStart),
  );
  check(
    'P2-7 ChannelIntegrationPage 删除检查 res.code',
    deleteStart >= 0 &&
      deleteBlock.indexOf('const res = await this.api.channelIntegration.removeConfig(') >= 0 &&
      deleteBlock.indexOf('res.code !== 0') >= 0,
  );
  check(
    'P2-7 ChannelIntegrationPage 删除失败走 error 且成功提示在检查之后',
    deleteBlock.indexOf('this.msg.error(') >= 0 &&
      deleteBlock.indexOf('res.code !== 0') < deleteBlock.indexOf("this.msg.success('删除成功')"),
  );
}
