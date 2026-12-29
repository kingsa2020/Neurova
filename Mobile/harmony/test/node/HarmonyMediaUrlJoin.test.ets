/**
 * 鸿蒙 P1-7 守卫：AIGC 产物 URL 不得把 baseUrl 已含的 /api/v1 再拼一次。
 *
 * 真实链路：ServerProfiles.getActiveApiBase() 返回 `{origin}/api/v1`
 * （或中继 `{relay}/t/{routeId}/api/v1`）→ ConfigManager.applyServerProfile →
 * HttpClient.baseUrl；后端账本 url 为 `/api/v1/generation/files/x.png`。
 * fileUrl 必须产出单前缀绝对地址后再附 ?ticket=。
 */

import { check, eqStr, source } from './Harness';
import { resolveMediaUrl } from '../../entry/src/main/ets/libs/api/mediaUrl';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

source('P1-7：鸿蒙 AIGC 产物 URL 单前缀拼接（getActiveApiBase 实测形态输入）');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

eqStr(
  '直连 getActiveApiBase + /api/v1 相对路径 → 单前缀',
  resolveMediaUrl('https://api.example.com/api/v1', '/api/v1/generation/files/a.png'),
  'https://api.example.com/api/v1/generation/files/a.png',
);
eqStr(
  '中继 getActiveApiBase（保留 /t/<routeId>）+ 相对路径 → 单前缀',
  resolveMediaUrl('https://relay.example.com/t/route123/api/v1', '/api/v1/generation/files/a.png'),
  'https://relay.example.com/t/route123/api/v1/generation/files/a.png',
);
eqStr(
  'baseUrl 带尾斜杠时去重',
  resolveMediaUrl('http://10.0.2.2:9527/api/v1/', '/api/v1/generation/files/a.png'),
  'http://10.0.2.2:9527/api/v1/generation/files/a.png',
);
eqStr(
  '相对路径自带 query 保留且不重复前缀',
  resolveMediaUrl('https://api.example.com/api/v1', '/api/v1/generation/files/a.mp4?x=1'),
  'https://api.example.com/api/v1/generation/files/a.mp4?x=1',
);
eqStr(
  '兼容未含 /api/v1 的 legacy base',
  resolveMediaUrl('https://api.example.com', '/api/v1/generation/files/a.png'),
  'https://api.example.com/api/v1/generation/files/a.png',
);
eqStr(
  '远端绝对 URL 原样返回',
  resolveMediaUrl('https://api.example.com/api/v1', 'https://cdn.example.com/x.mp4'),
  'https://cdn.example.com/x.mp4',
);

const aigcApiSrc = readSource('../../entry/src/main/ets/libs/api/modules/AigcApi.ets');
check(
  'AigcApi.fileUrl 使用 resolveMediaUrl 单源拼装',
  aigcApiSrc.indexOf("from '../mediaUrl'") >= 0 &&
  aigcApiSrc.indexOf('resolveMediaUrl(this.client.getBaseUrl(), url)') >= 0,
);
check(
  'AigcApi.fileUrl 不再直接拼 `${base}${url}`',
  aigcApiSrc.indexOf('`${base}${url}`') < 0,
);
