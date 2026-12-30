/**
 * 鸿蒙 P2-10 守卫（Node 直跑）：渠道集成页删除必须作用于当前所选 Agent。
 *
 * 页面状态 selectedAgentId 支持切换 Agent；列表/保存/测试已用该状态，但删除此前
 * 固定传 DEFAULT_AGENT_ID，切到自定义 Agent 后会误删 default 配置或删不掉目标。
 * 本套件以源码契约锁定 channelIntegration 全部调用统一使用 this.selectedAgentId。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';

source('审计 P2-10（2026-12-29）：鸿蒙渠道集成页删除固定用 DEFAULT_AGENT_ID');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

const pageSource = readSource('../../entry/src/main/ets/pages/ChannelIntegrationPage.ets');
const integrationCalls = pageSource
  .split('\n')
  .filter((line) => line.indexOf('this.api.channelIntegration.') >= 0);

check(
  'P2-10 渠道集成调用点存在（list/saveConfig/testConfig/removeConfig）',
  integrationCalls.length >= 5,
  String(integrationCalls.length),
);
check(
  'P2-10 channelIntegration 全部调用均使用当前 selectedAgentId',
  integrationCalls.every((line) => line.indexOf('this.selectedAgentId') >= 0),
  integrationCalls.join(' | '),
);
check(
  'P2-10 channelIntegration 调用不再固定传 DEFAULT_AGENT_ID',
  integrationCalls.every((line) => line.indexOf('DEFAULT_AGENT_ID') < 0),
  integrationCalls.join(' | '),
);

const deleteStart = pageSource.indexOf('private async deleteIntegration(');
const deleteBlock = deleteStart >= 0
  ? pageSource.substring(deleteStart, pageSource.indexOf('\n  build()', deleteStart))
  : '';
check(
  'P2-10 deleteIntegration 以 this.selectedAgentId 调 removeConfig',
  deleteBlock.indexOf('removeConfig(this.selectedAgentId, channelType)') >= 0,
  deleteBlock.substring(0, 400),
);
check(
  'P2-10 切换 Agent 后刷新列表',
  pageSource.indexOf('this.selectedAgentId = a.id;') >= 0 &&
    pageSource.indexOf('this.loadIntegrations();') >= 0,
);
