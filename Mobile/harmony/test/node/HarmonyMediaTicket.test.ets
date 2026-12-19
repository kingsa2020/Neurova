/**
 * 鸿蒙 AIGC 产物 URL ticket 守卫（Node 直跑）——C8 残余（A-08 媒体 URL token）。
 *
 * 产物 URL 不再拼 ?access_token=登录 JWT，改为先向
 * /generation/files/{name}/ticket 换 60s 单文件 ticket，再以 ?ticket= 访问。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';

source('C8 残余 / A-08：鸿蒙 AIGC 产物 URL 改用短时单文件 ticket');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

const aigcApiSrc = readSource('../../entry/src/main/ets/libs/api/modules/AigcApi.ets');
check('AigcApi 不再拼接 access_token 查询参数',
  aigcApiSrc.indexOf('access_token=') < 0);
check('AigcApi.fileUrl 改异步换 ticket',
  aigcApiSrc.indexOf('async fileUrl(') >= 0 &&
  aigcApiSrc.indexOf('/ticket') >= 0 &&
  aigcApiSrc.indexOf('ticket=') >= 0);

const pageSrc = readSource('../../entry/src/main/ets/pages/AIGCPage.ets');
check('AIGCPage 加载任务时 await fileUrl 换票',
  pageSrc.indexOf('await this.api.aigc.fileUrl(') >= 0);
