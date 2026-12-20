/**
 * 鸿蒙移动端审计 H-15 守卫（Node 直跑）：
 * 两对重复 API 模块按 R7 合并后，旧模块与旧消费面不得回流。
 * - 渠道配置：ChannelIntegrationApi 为唯一实现，AgentChannelsApi 退役；
 * - 文件域：CapabilityApi 为唯一实现，MonitorApi 不再保留文件方法；
 * - 页面、门面与 ohosTest 同步改指唯一实现。
 */

import { existsSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';

source('鸿蒙移动端审计 H-15：重复 API 模块合并与旧消费面退役');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

function exists(relativePath: string): boolean {
  return existsSync(fileURLToPath(new URL(relativePath, import.meta.url)));
}

const agentChannelsPath = '../../entry/src/main/ets/libs/api/modules/AgentChannelsApi.ets';
check('H-15 AgentChannelsApi 模块已退役', !exists(agentChannelsPath));

const facadeSrc = readSource('../../entry/src/main/ets/libs/api/ApiFacade.ets');
check('H-15 ApiFacade 不再暴露 agentChannels 平行模块',
  facadeSrc.indexOf('AgentChannelsApi') < 0 &&
  facadeSrc.indexOf('agentChannels') < 0 &&
  facadeSrc.indexOf('ChannelIntegrationApi') >= 0);

const channelApiSrc = readSource('../../entry/src/main/ets/libs/api/modules/ChannelIntegrationApi.ets');
check('H-15 ChannelIntegrationApi 单源保留渠道配置四端点与 DTO 归一',
  channelApiSrc.indexOf('saveConfig') >= 0 &&
  channelApiSrc.indexOf('removeConfig') >= 0 &&
  channelApiSrc.indexOf('testConfig') >= 0 &&
  channelApiSrc.indexOf('ChannelSaveResultDto') >= 0 &&
  channelApiSrc.indexOf('needs_scan') >= 0);

const agentChannelPageSrc = readSource('../../entry/src/main/ets/pages/AgentChannelPage.ets');
check('H-15 AgentChannelPage 全部改指 channelIntegration',
  agentChannelPageSrc.indexOf('agentChannels') < 0 &&
  agentChannelPageSrc.indexOf('AgentChannelsApi') < 0 &&
  agentChannelPageSrc.indexOf('channelIntegration.list(') >= 0 &&
  agentChannelPageSrc.indexOf('channelIntegration.saveConfig(') >= 0 &&
  agentChannelPageSrc.indexOf('channelIntegration.removeConfig(') >= 0 &&
  agentChannelPageSrc.indexOf('channelIntegration.testConfig(') >= 0 &&
  agentChannelPageSrc.indexOf('ChannelIntegrationApi') >= 0);

const monitorApiSrc = readSource('../../entry/src/main/ets/libs/api/modules/MonitorApi.ets');
check('H-15 MonitorApi 不再保留文件域重复方法与 /files 调用',
  monitorApiSrc.indexOf('listFiles') < 0 &&
  monitorApiSrc.indexOf('getFile(') < 0 &&
  monitorApiSrc.indexOf('updateFile(') < 0 &&
  monitorApiSrc.indexOf('removeFile(') < 0 &&
  monitorApiSrc.indexOf("'/files") < 0 &&
  monitorApiSrc.indexOf('FileItem') < 0);

const capabilityApiSrc = readSource('../../entry/src/main/ets/libs/api/modules/CapabilityApi.ets');
check('H-15 CapabilityApi 为文件域唯一实现并保留 DTO 映射',
  capabilityApiSrc.indexOf('listFiles(') >= 0 &&
  capabilityApiSrc.indexOf('getFile(') >= 0 &&
  capabilityApiSrc.indexOf('updateFile(') >= 0 &&
  capabilityApiSrc.indexOf('removeFile(') >= 0 &&
  capabilityApiSrc.indexOf('toAgentFile(') >= 0 &&
  capabilityApiSrc.indexOf('uploadedAt') >= 0);

const filePageSrc = readSource('../../entry/src/main/ets/pages/FilePage.ets');
check('H-15 FilePage 改指 capability 并映射 AgentFile 到 FileItem',
  filePageSrc.indexOf('api.monitor.listFiles') < 0 &&
  filePageSrc.indexOf('api.monitor.removeFile') < 0 &&
  filePageSrc.indexOf('api.capability.listFiles') >= 0 &&
  filePageSrc.indexOf('api.capability.removeFile') >= 0 &&
  filePageSrc.indexOf('uploadedAt') >= 0 &&
  filePageSrc.indexOf('modifiedAt') >= 0);

const listSrc = readSource('../../entry/src/ohosTest/ets/test/List.test.ets');
check('H-15 ohosTest List 移除 AgentChannelsApi 套件',
  listSrc.indexOf('AgentChannelsApi.test') < 0 &&
  listSrc.indexOf('agentChannelsApiTest') < 0);

check('H-15 重复套件文件 AgentChannelsApi.test.ets 已退役',
  !exists('../../entry/src/ohosTest/ets/test/AgentChannelsApi.test.ets'));

const channelTestSrc = readSource('../../entry/src/ohosTest/ets/test/ChannelIntegrationApi.test.ets');
check('H-15 渠道唯一套件承接裸数组/写结果/测试结果归一判据',
  channelTestSrc.indexOf('list_normalizes_bare_array_body') >= 0 &&
  channelTestSrc.indexOf('saveConfig_normalizes_success_dict') >= 0 &&
  channelTestSrc.indexOf('testConfig_normalizes_bare_result') >= 0);

const monitorTestSrc = readSource('../../entry/src/ohosTest/ets/test/MonitorApi.test.ets');
check('H-15 MonitorApi 套件同步移除文件方法判据',
  monitorTestSrc.indexOf('listFiles_gets_bare_array_from_files') < 0 &&
  monitorTestSrc.indexOf('api.listFiles') < 0);

const capabilityTestSrc = readSource('../../entry/src/ohosTest/ets/test/CapabilityApi.test.ets');
check('H-15 CapabilityApi 套件承接文件 DTO 映射与分页判据',
  capabilityTestSrc.indexOf('listFiles_normalizes_bare_array_and_maps_dto') >= 0);

const routeGuardSrc = readSource('../../entry/src/ohosTest/ets/test/ApiRouteGuard.test.ets');
check('H-15 ApiRouteGuard 移除旧模块与 MonitorApi 文件探测',
  routeGuardSrc.indexOf('AgentChannelsApi') < 0 &&
  routeGuardSrc.indexOf('agentChannels') < 0 &&
  routeGuardSrc.indexOf('monitor.listFiles') < 0);
