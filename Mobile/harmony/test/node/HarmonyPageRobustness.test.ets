/**
 * 鸿蒙移动端审计 H-16 / H-20 守卫（Node 直跑）
 *
 * - H-16：AIGCPage/FirewallPage 枚举映射对未知后端值不得抛异常，返回中性 token/原值；
 * - H-20：协作/Webhook 页面文件头不再声称 mock/TODO，改为真实 API 说明。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';

source('鸿蒙移动端审计 H-16 / H-20：页面枚举兜底与过期注释收口');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

const aigcSrc = readSource('../../entry/src/main/ets/pages/AIGCPage.ets');
const aigcBlock = aigcSrc.substring(
  aigcSrc.indexOf('export class AIGCViewHelper'),
  aigcSrc.indexOf('truncatePrompt('),
);
check('H-16 AIGC 视图映射不再 throw', aigcBlock.indexOf('throw new Error') < 0);
check('H-16 AIGC 类型颜色未知回退中性 token',
  aigcBlock.indexOf("return 'text_secondary';") >= 0);
check('H-16 AIGC 类型/状态标签未知回退原值',
  aigcBlock.indexOf('return `${type}`;') >= 0 && aigcBlock.indexOf('return `${status}`;') >= 0);
check('H-16 AIGC 图标未知回退中性图标',
  aigcBlock.indexOf("return '📄';") >= 0 && aigcBlock.indexOf("return '❔';") >= 0);

const firewallSrc = readSource('../../entry/src/main/ets/pages/FirewallPage.ets');
const firewallBlock = firewallSrc.substring(
  firewallSrc.indexOf('export class SystemFirewallViewHelper'),
  firewallSrc.indexOf('interface ActionFilterOption'),
);
check('H-16 Firewall 动作映射不再 throw', firewallBlock.indexOf('throw new Error') < 0);
check('H-16 Firewall 未知动作颜色回退中性 token',
  firewallBlock.indexOf("return 'text_secondary';") >= 0);
check('H-16 Firewall 未知动作图标/标签回退',
  firewallBlock.indexOf("return '❔';") >= 0 && firewallBlock.indexOf('return `${action}`;') >= 0);

const templateSrc = readSource('../../entry/src/main/ets/pages/CollaborationTemplatePage.ets');
const initiateSrc = readSource('../../entry/src/main/ets/pages/CollaborationInitiatePage.ets');
const webhookSrc = readSource('../../entry/src/main/ets/pages/WebhookPage.ets');

check('H-20 CollaborationTemplatePage 注释不再写 mock/TODO/占位',
  templateSrc.indexOf('mock') < 0 && templateSrc.indexOf('TODO M6') < 0 &&
  templateSrc.indexOf('仅作为占位') < 0);
check('H-20 CollaborationTemplatePage 注释说明真实 API 与端点',
  templateSrc.indexOf('api.collaboration.listTemplates') >= 0 &&
  templateSrc.indexOf('api.collaboration.createTemplate') >= 0);

check('H-20 CollaborationInitiatePage 注释不再写 mock/TODO/占位',
  initiateSrc.indexOf('mock') < 0 && initiateSrc.indexOf('TODO M6') < 0 &&
  initiateSrc.indexOf('仅作为占位') < 0);
check('H-20 CollaborationInitiatePage 注释说明真实 API 与端点',
  initiateSrc.indexOf('api.collaboration.listSessions') >= 0 &&
  initiateSrc.indexOf('api.collaboration.startCollaboration') >= 0);

check('H-20 WebhookPage 注释不再写 mock/TODO/占位',
  webhookSrc.indexOf('mock') < 0 && webhookSrc.indexOf('TODO M6') < 0 &&
  webhookSrc.indexOf('仅作为占位') < 0);
check('H-20 WebhookPage 注释说明真实 API 与端点',
  webhookSrc.indexOf('api.webhook.list') >= 0 &&
  webhookSrc.indexOf('api.webhook.create') >= 0 &&
  webhookSrc.indexOf('api.webhook.testTrigger') >= 0);
