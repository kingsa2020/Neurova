/**
 * 鸿蒙移动端审计 H-01 / H-07 / H-08 守卫（Node 直跑）
 *
 * - H-01：ScreenCaptureExecutor 必须从 @kit.ArkUI 导入 screenshot（@kit.ArkUIKit 不存在）；
 * - H-07：KnowledgeEnterpriseApi.health 必须 GET 后端 /health 端点（原为 POST → 405）；
 * - H-08：CollaborationApi 更新/移动任务路径必须匹配后端 /v1/tasks + /tasks/{id}
 *   的实际地址 /tasks/tasks/{id}（原 /tasks/{id} → /api/v1/tasks/{id} 404）。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';

source('鸿蒙移动端审计 H-01 / H-07 / H-08：截屏导入与 API 契约端点');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

const screenCaptureSrc = readSource('../../entry/src/main/ets/libs/capability/ScreenCaptureExecutor.ets');
check('H-01 截屏从 @kit.ArkUI 导入 screenshot',
  screenCaptureSrc.indexOf('@kit.ArkUIKit') < 0 &&
  screenCaptureSrc.indexOf("import { screenshot } from '@kit.ArkUI';") >= 0);

const knowledgeSrc = readSource('../../entry/src/main/ets/libs/api/modules/KnowledgeEnterpriseApi.ets');
const healthBlock = knowledgeSrc.substring(
  knowledgeSrc.indexOf('async health('),
  knowledgeSrc.indexOf('async submitSource('),
);
check('H-07 企业源 health 使用 GET', healthBlock.indexOf('this.client.get<Object>') >= 0);
check('H-07 企业源 health 不再 POST', healthBlock.indexOf('this.client.post<') < 0);

const collabSrc = readSource('../../entry/src/main/ets/libs/api/modules/CollaborationApi.ets');
check('H-08 更新任务路径为 /tasks/tasks/{id}',
  collabSrc.indexOf('`/tasks/tasks/${taskId}`') >= 0 &&
  collabSrc.indexOf('`/tasks/${taskId}`') < 0);
check('H-08 移动任务路径为 /tasks/tasks/{id}/move',
  collabSrc.indexOf('`/tasks/tasks/${taskId}/move`') >= 0);
check('H-08 不再调用旧的 /tasks/{id}/move',
  collabSrc.indexOf('`/tasks/${taskId}/move`') < 0);
