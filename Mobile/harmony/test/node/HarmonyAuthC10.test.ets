/**
 * 鸿蒙 C10 鉴权守卫（Node 直跑）：H-04/H-05/H-13 源码形态。
 *
 * - AuthStore 订阅 auth:unauthorized 并走单飞刷新/失败清理；
 * - 登出调用后端 /auth/logout（携带 refresh_token），SettingPage await 完成；
 * - 登出先递增 writeEpoch、排空 pendingWrites 再清理，异步 HUKS 密封结果
 *   在 epoch 变化后不得写回（H-13）。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';

source('C10 / H-04/H-05/H-13：鸿蒙 401 监听、登出调后端、异步写入 epoch 排空');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

const authSrc = readSource('../../entry/src/main/ets/libs/state/stores/AuthStore.ets');
check('AuthStore 订阅 auth:unauthorized 事件',
  authSrc.indexOf("on('auth:unauthorized'") >= 0);
check('AuthStore 401 处理走单飞门 AuthSessionPolicy',
  authSrc.indexOf('UnauthorizedRefreshGate') >= 0 && authSrc.indexOf('handleUnauthorized') >= 0);
check('AuthStore 登出递增 writeEpoch 并排空 pendingWrites',
  authSrc.indexOf('this.writeEpoch++') >= 0 && authSrc.indexOf('drainPendingWrites') >= 0);
check('AuthStore 异步密封写入前校验 epoch',
  authSrc.indexOf('epoch !== this.writeEpoch') >= 0);
check('AuthStore 登出调用后端 logout 且携带 refreshToken',
  authSrc.indexOf('.logout(refreshToken)') >= 0);

const apiSrc = readSource('../../entry/src/main/ets/libs/api/modules/AuthApi.ets');
check('AuthApi.logout 接收 refreshToken 并写入 refresh_token 字段',
  apiSrc.indexOf('logout(refreshToken') >= 0 && apiSrc.indexOf("'refresh_token'") >= 0);

const settingSrc = readSource('../../entry/src/main/ets/pages/SettingPage.ets');
check('SettingPage 退出登录 await AuthStore.logout',
  settingSrc.indexOf('await this.authStore.logout()') >= 0);
