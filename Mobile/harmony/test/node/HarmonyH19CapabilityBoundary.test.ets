/**
 * 鸿蒙移动端审计 H-19 守卫（Node 直跑）：占位按钮与固定抛错 API 退役。
 *
 * 判定：
 * 1. 页面源码不再出现「功能开发中」占位提示；
 * 2. API 模块不再保留纯 throw 占位方法（后端无此端点/暂未提供/待接入）；
 * 3. 无数据源页面（计算机任务/上下文消息/轨迹点）改为能力边界说明，不调用 API；
 * 4. 仍真实可用的列表/新建/删除链路保留；
 * 5. 页面不再调用已退役的占位方法。
 */

import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';

source('鸿蒙移动端审计 H-19：占位按钮与固定抛错 API 退役');

function readText(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

const API_DIR = '../../entry/src/main/ets/libs/api/modules/';
const PAGE_DIR = '../../entry/src/main/ets/pages/';

const apiFiles = readdirSync(fileURLToPath(new URL(API_DIR, import.meta.url)))
  .filter((name) => name.endsWith('.ets'));

const placeholderMarkers = ['后端暂未提供', '移动端文件上传通道待接入', '后端无此端点'];
const stubHits: string[] = [];
for (const name of apiFiles) {
  const text = readText(`${API_DIR}${name}`);
  for (const marker of placeholderMarkers) {
    if (text.includes(marker)) stubHits.push(`${name}: ${marker}`);
  }
}
check('H-19 API 模块无固定抛错占位方法', stubHits.length === 0, stubHits.slice(0, 4).join(' | '));

const pageFiles = readdirSync(fileURLToPath(new URL(PAGE_DIR, import.meta.url)))
  .filter((name) => name.endsWith('.ets'));
const placeholderPages = pageFiles.filter((name) =>
  readText(`${PAGE_DIR}${name}`).includes('功能开发中'));
check('H-19 页面无「功能开发中」占位提示', placeholderPages.length === 0,
  placeholderPages.slice(0, 4).join(','));

const retiredApiMethods = [
  'createFile', 'createMedia', 'updateMedia', 'removeTask',
  'listContextMessages', 'getContextMessage', 'removeContextMessage',
  'listComputerTasks', 'getComputerTask', 'createComputerTask', 'removeComputerTask',
  'removeTrace', 'listTrajectory', 'getTrajectoryPoint',
  'sessionSync.trigger', 'settings.reset',
];
const pageCallHits: string[] = [];
for (const name of pageFiles) {
  const text = readText(`${PAGE_DIR}${name}`);
  for (const method of retiredApiMethods) {
    if (text.includes(method)) pageCallHits.push(`${name}: ${method}`);
  }
}
check('H-19 页面不再调用已退役占位 API', pageCallHits.length === 0,
  pageCallHits.slice(0, 4).join(' | '));

const boundaryPages = ['AgentComputerPage.ets', 'ContextChannelPage.ets', 'AgentTrajectoryPage.ets'];
for (const name of boundaryPages) {
  const text = readText(`${PAGE_DIR}${name}`);
  check(`H-19 ${name} 改成能力边界说明且不调用 API`,
    text.includes('能力边界') && !text.includes('ApiFacade'), name);
}

const taskPage = readText(`${PAGE_DIR}TaskPage.ets`);
check('H-19 TaskPage 保留新建任务真实链路',
  taskPage.includes('api.collaboration.createTask('));
const filePage = readText(`${PAGE_DIR}AgentFilePage.ets`);
check('H-19 AgentFilePage 保留文件列表/删除真实链路',
  filePage.includes('api.capability.listFiles(') && filePage.includes('api.capability.removeFile('));
const tracePage = readText(`${PAGE_DIR}AgentTracePage.ets`);
check('H-19 AgentTracePage 保留追踪列表真实链路',
  tracePage.includes('api.runtime.listTraces('));
const syncPage = readText(`${PAGE_DIR}SessionSyncPage.ets`);
check('H-19 SessionSyncPage 保留列表/创建/删除真实链路',
  syncPage.includes('api.sessionSync.list(') && syncPage.includes('api.sessionSync.create(') &&
  syncPage.includes('api.sessionSync.remove('));

const OHOS_TEST_DIR = '../../entry/src/ohosTest/ets/test/';
const ohosFiles = readdirSync(fileURLToPath(new URL(OHOS_TEST_DIR, import.meta.url)))
  .filter((name) => name.endsWith('.ets'));
const removedTestCall = /api\.(?:createFile|createMedia|updateMedia|removeTask|listContextMessages|getContextMessage|removeContextMessage|listComputerTasks|getComputerTask|createComputerTask|removeComputerTask|removeTrace|listTrajectory|getTrajectoryPoint|getMetrics|getLog|removeLog|getStat|listMetrics|pushMetric|getNotification|getNeuron|updateNeuron|fireNeuron|trigger|reset)\s*\(/;
const staleTestHits: string[] = [];
for (const name of ohosFiles) {
  if (removedTestCall.test(readText(`${OHOS_TEST_DIR}${name}`))) {
    staleTestHits.push(name);
  }
}
check('H-19 ohosTest 不再调用已退役占位方法', staleTestHits.length === 0,
  staleTestHits.join(','));
