/**
 * 鸿蒙 P2-9 守卫（Node 直跑）：配对确认请求字段必须走蛇形契约。
 *
 * 后端 ConfirmPairingRequest 字段为 device_name/device_type（pydantic 默认忽略
 * 未知字段）；鸿蒙此前直传驼峰 deviceName/deviceType 导致设备名丢失、平台回落
 * mobile。本套件锁定 MobilePairingApi.confirm 在边界把 UI 驼峰契约映射为蛇形
 * 请求体（ref/code 二选一），并保持裸响应归一契约。
 */

import { check, source } from './Harness';
import { HttpClient } from '../../entry/src/main/ets/libs/api/HttpClient';
import type { HttpBackend, HttpBackendResponse } from '../../entry/src/main/ets/libs/api/HttpClient';
import { MobilePairingApi } from '../../entry/src/main/ets/libs/api/modules/MobilePairingApi';
import type { ApiResponse } from '../../entry/src/main/ets/libs/types';

source('审计 P2-9（2026-12-29）：鸿蒙配对确认 deviceName/deviceType 与后端蛇形字段错位');

class RecordingBackend implements HttpBackend {
  requests: Record<string, Object>[] = [];
  response: ApiResponse<Object> = { code: 0, message: 'ok', data: {} };

  async request(
    method: string,
    url: string,
    body: Object | null,
    _headers: Record<string, string>,
  ): Promise<HttpBackendResponse> {
    const record: Record<string, Object> = {
      method: method,
      url: url,
      body: body === null ? {} : body,
    };
    this.requests.push(record);
    return { status: 200, data: this.response };
  }
}

const backend = new RecordingBackend();
const client = HttpClient.getInstanceWithBackend(backend);
client.setBaseUrl('https://api.example.com/api/v1');
const api = new MobilePairingApi(client);

const bareConfirmed: Record<string, Object> = {
  success: true,
  connect_ticket: 'ticket-1',
  ws_url: 'ws://api.example.com/ws',
  device_secret: 'secret-1',
  pairing_id: 'pair-1',
  message: '配对成功',
  expires_in: 300,
};
backend.response = bareConfirmed as Object as ApiResponse<Object>;

const res = await api.confirm({ code: '123456', deviceName: 'Harmony Mate', deviceType: 'harmony' });
const request = backend.requests[0];
const body = request['body'] as Record<string, Object>;
check(
  'P2-9 confirm 走 POST /mobile/pairing/confirm',
  request['method'] === 'POST' &&
    request['url'] === 'https://api.example.com/api/v1/mobile/pairing/confirm',
  `${String(request['method'])} ${String(request['url'])}`,
);
check(
  'P2-9 confirm 请求体发送 device_name 蛇形字段',
  body['device_name'] === 'Harmony Mate',
  JSON.stringify(body),
);
check(
  'P2-9 confirm 请求体发送 device_type 蛇形字段',
  body['device_type'] === 'harmony',
  JSON.stringify(body),
);
check(
  'P2-9 confirm 不再发送驼峰 deviceName/deviceType',
  !('deviceName' in body) && !('deviceType' in body),
  JSON.stringify(body),
);
check(
  'P2-9 confirm 响应仍归一为 camelCase PairingConfirmed',
  res.code === 0 &&
    res.data.wsToken === 'ticket-1' &&
    res.data.wsUrl === 'ws://api.example.com/ws' &&
    res.data.pairingId === 'pair-1' &&
    res.data.deviceSecret === 'secret-1',
  JSON.stringify(res),
);

backend.requests = [];
await api.confirm({ ref: 'ref-abc', deviceName: 'Harmony Mate', deviceType: 'harmony' });
const refBody = backend.requests[0]['body'] as Record<string, Object>;
check(
  'P2-9 confirm(ref) 仍发送 ref + 蛇形设备字段',
  refBody['ref'] === 'ref-abc' &&
    refBody['device_name'] === 'Harmony Mate' &&
    refBody['device_type'] === 'harmony' &&
    !('deviceName' in refBody) &&
    !('deviceType' in refBody),
  JSON.stringify(refBody),
);
