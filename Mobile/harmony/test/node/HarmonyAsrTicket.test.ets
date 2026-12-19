/**
 * 鸿蒙 ASR WS ticket 守卫（Node 直跑）——C8 残余（A-08 移动端 WS query token）。
 *
 * ASR 流式连接不再把登录 JWT 拼进 ?token=，改为先向 /auth/ws-ticket 换
 * 60s 单用途 ticket，再以 ?ticket= 握手（后端 session_sync/audio 同步兼容）。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';

source('C8 残余 / A-08：鸿蒙 ASR 流式 WS 改用短时 ticket');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

const asrSrc = readSource('../../entry/src/main/ets/libs/adapters/AsrStreamClient.ets');
check('ASR WS URL 不再携带 token 参数', asrSrc.indexOf("'token='") < 0 && asrSrc.indexOf('token=') < 0);
check('ASR WS URL 携带 ticket 参数', asrSrc.indexOf("'ticket='") >= 0);

const authApiSrc = readSource('../../entry/src/main/ets/libs/api/modules/AuthApi.ets');
check('AuthApi 提供 wsTicket 方法', authApiSrc.indexOf('async wsTicket(') >= 0);
check('AuthApi.wsTicket 请求 /auth/ws-ticket', authApiSrc.indexOf("'/auth/ws-ticket'") >= 0);

const chatSrc = readSource('../../entry/src/main/ets/pages/ChatPage.ets');
check('ChatPage 先换 asr ticket 再建连',
  chatSrc.indexOf(".wsTicket('asr')") >= 0 && chatSrc.indexOf('client.connect(url, ticket') >= 0);
