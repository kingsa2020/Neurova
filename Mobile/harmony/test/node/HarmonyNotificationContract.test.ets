/**
 * 鸿蒙 P2-8 守卫（Node 直跑）：通知列表筛选参数方向与未读数契约。
 *
 * 后端契约（neurova/api/endpoints/notifications.py）：
 * - GET /notifications?read=true|false 中 read 为已读筛选；不传=全部；
 * - GET /notifications 返回 data={items,total}，条目字段
 *   id/type/title/message/read/created_at/data；
 * - GET /notifications/unread-count 返回 data={total,unread_count}。
 *
 * 锁定：listNotifications(false) 不得反向映射成 read=true；getUnreadCount 返回
 * 契约对象并可解析出数值；条目字段映射到前端 NotificationItem（message→body、
 * created_at→createdAt）；Dashboard/Setting 页面统一走 resolveUnreadCount。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';
import { HttpClient } from '../../entry/src/main/ets/libs/api/HttpClient';
import type { HttpBackend, HttpBackendResponse } from '../../entry/src/main/ets/libs/api/HttpClient';
import type { ApiResponse } from '../../entry/src/main/ets/libs/types';

source('审计 P2-8（2026-12-29）：鸿蒙通知列表 read 反向映射与未读数 NaN');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

class RecordingBackend implements HttpBackend {
  requests: Record<string, Object>[] = [];
  response: ApiResponse<Object> = { code: 0, message: 'ok', data: {} };

  async request(
    method: string,
    url: string,
    body: Object | null,
    _headers: Record<string, string>,
  ): Promise<HttpBackendResponse> {
    const record: Record<string, Object> = { method: method, url: url };
    this.requests.push(record);
    return { status: 200, data: this.response };
  }
}

interface MonitorApiLike {
  listNotifications(unreadOnly?: boolean): Promise<ApiResponse<Object[]>>;
  getUnreadCount(): Promise<ApiResponse<Record<string, Object>>>;
}

let monitorModule: Record<string, Object> | null = null;
try {
  monitorModule = (await import('../../entry/src/main/ets/libs/api/modules/MonitorApi')) as Record<string, Object>;
} catch (e) {
  monitorModule = null;
}
check('P2-8 MonitorApi 模块可在 Node 直跑导入', monitorModule !== null);

if (monitorModule !== null) {
  const MonitorApiClass = monitorModule['MonitorApi'] as new (client: HttpClient) => MonitorApiLike;
  const backend = new RecordingBackend();
  const client = HttpClient.getInstanceWithBackend(backend);
  client.setBaseUrl('https://api.example.com/api/v1');
  const api = new MonitorApiClass(client);

  // 1) listNotifications(false)：本意加载全部 → 不得携带 read 过滤
  backend.requests = [];
  backend.response = {
    code: 0,
    message: 'ok',
    data: {
      items: [
        {
          id: 'n1',
          type: 'info',
          title: '标题',
          message: '正文',
          read: false,
          created_at: '2026-01-01T00:00:00Z',
          data: {},
        },
      ],
      total: 1,
    },
  };
  const allRes = await api.listNotifications(false);
  const allUrl = String(backend.requests[0]['url']);
  check(
    'P2-8 listNotifications(false) 不携带 read 筛选参数（加载全部）',
    allUrl === 'https://api.example.com/api/v1/notifications',
    allUrl,
  );
  const first = (allRes.data[0] ?? {}) as Record<string, Object>;
  check('P2-8 后端 message 映射为前端 body', first['body'] === '正文', JSON.stringify(first));
  check(
    'P2-8 后端 created_at 映射为前端 createdAt',
    first['createdAt'] === '2026-01-01T00:00:00Z',
    JSON.stringify(first),
  );

  // 2) listNotifications(true)：仅未读 → read=false
  backend.requests = [];
  backend.response = { code: 0, message: 'ok', data: { items: [], total: 0 } };
  await api.listNotifications(true);
  const unreadOnlyUrl = String(backend.requests[0]['url']);
  check(
    'P2-8 listNotifications(true) 映射为 read=false',
    unreadOnlyUrl.indexOf('read=false') >= 0,
    unreadOnlyUrl,
  );

  // 3) listNotifications()：无筛选
  backend.requests = [];
  await api.listNotifications();
  const defaultUrl = String(backend.requests[0]['url']);
  check('P2-8 listNotifications() 不携带 read 参数', defaultUrl.indexOf('read=') < 0, defaultUrl);

  // 4) getUnreadCount：契约对象 + resolveUnreadCount 单源解析
  backend.requests = [];
  backend.response = {
    code: 0,
    message: 'ok',
    data: { total: 7, unread_count: 3 },
  };
  const unreadRes = await api.getUnreadCount();
  const unreadUrl = String(backend.requests[0]['url']);
  check(
    'P2-8 getUnreadCount 请求 /notifications/unread-count',
    unreadUrl === 'https://api.example.com/api/v1/notifications/unread-count',
    unreadUrl,
  );
  const unreadData = unreadRes.data as Record<string, Object>;
  check(
    'P2-8 getUnreadCount 返回契约对象（total/unread_count）',
    unreadData['total'] === 7 && unreadData['unread_count'] === 3,
    JSON.stringify(unreadData),
  );
  const resolveFn = monitorModule['resolveUnreadCount'] as
    | ((data?: Record<string, Object> | null) => number)
    | undefined;
  check('P2-8 resolveUnreadCount 单源解析函数导出', typeof resolveFn === 'function');
  if (typeof resolveFn === 'function') {
    check(
      'P2-8 resolveUnreadCount 优先取 unread_count',
      resolveFn(unreadData) === 3,
      String(resolveFn(unreadData)),
    );
    check(
      'P2-8 resolveUnreadCount 缺 unread_count 回退 total',
      resolveFn({ total: 5 }) === 5,
      String(resolveFn({ total: 5 })),
    );
    check(
      'P2-8 resolveUnreadCount 空/非法输入归 0',
      resolveFn(null) === 0 && resolveFn({}) === 0,
      `${resolveFn(null)}/${resolveFn({})}`,
    );
  }

  const monitorSource = readSource('../../entry/src/main/ets/libs/api/modules/MonitorApi.ets');
  check(
    'P2-8 MonitorApi.getUnreadCount 返回契约类型 UnreadCountDto',
    monitorSource.indexOf('getUnreadCount(): Promise<ApiResponse<UnreadCountDto>>') >= 0,
  );
  check(
    'P2-8 MonitorApi 不再把 unreadOnly 反向取反为 read',
    monitorSource.indexOf("query['read'] = !unreadOnly") < 0,
  );

  const dashboardSource = readSource('../../entry/src/main/ets/pages/DashboardPage.ets');
  check(
    'P2-8 DashboardPage 用 resolveUnreadCount 解析未读数',
    dashboardSource.indexOf('resolveUnreadCount(') >= 0 &&
      dashboardSource.indexOf('Number(nres.data)') < 0,
  );
  const settingSource = readSource('../../entry/src/main/ets/pages/SettingPage.ets');
  check(
    'P2-8 SettingPage 用 resolveUnreadCount 解析未读数',
    settingSource.indexOf('resolveUnreadCount(') >= 0 &&
      settingSource.indexOf('Number(res.data)') < 0,
  );
}
