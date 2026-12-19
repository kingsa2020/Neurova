/**
 * 鸿蒙移动端审计 H-09 守卫（Node 直跑，部分闭环）：
 * 21 个零引用死库/死 barrel 与只测死库的 ohosTest 套件必须退役，
 * 防止死库与主链路继续漂移；PairingProtocol.ets 因跨语言状态枚举守卫暂留。
 */

import { existsSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';

source('鸿蒙移动端审计 H-09：零引用死库与损坏 barrel 退役');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

function exists(relativePath: string): boolean {
  return existsSync(fileURLToPath(new URL(relativePath, import.meta.url)));
}

const deadFiles = [
  '../../entry/src/main/ets/libs/animation/AnimationManager.ets',
  '../../entry/src/main/ets/libs/animation/index.ets',
  '../../entry/src/main/ets/libs/animation/presets.ets',
  '../../entry/src/main/ets/libs/interaction/InteractionManager.ets',
  '../../entry/src/main/ets/libs/interaction/index.ets',
  '../../entry/src/main/ets/libs/layout/LayoutManager.ets',
  '../../entry/src/main/ets/libs/layout/index.ets',
  '../../entry/src/main/ets/libs/module/ModuleInterface.ets',
  '../../entry/src/main/ets/libs/module/ModuleManager.ets',
  '../../entry/src/main/ets/libs/module/index.ets',
  '../../entry/src/main/ets/libs/i18n/index.ets',
  '../../entry/src/main/ets/libs/state/stores/NotificationsStore.ets',
  '../../entry/src/main/ets/libs/state/index.ets',
  '../../entry/src/main/ets/libs/bus/index.ets',
  '../../entry/src/main/ets/libs/config/index.ets',
  '../../entry/src/main/ets/libs/error/index.ets',
  '../../entry/src/main/ets/libs/logger/index.ets',
  '../../entry/src/main/ets/libs/message/index.ets',
  '../../entry/src/main/ets/libs/style/index.ets',
  '../../entry/src/main/ets/libs/api/index.ets',
  '../../entry/src/main/ets/routing/index.ets',
];
const stillPresent = deadFiles.filter((p) => exists(p));
check('H-09 21 个零引用死库与死 barrel 已退役', stillPresent.length === 0, stillPresent.join(','));

const deadTests = [
  './AnimationManager.test',
  './InteractionManager.test',
  './LayoutManager.test',
  './ModuleManager.test',
];
const listSrc = readSource('../../entry/src/ohosTest/ets/test/List.test.ets');
const staleImports = deadTests.filter((p) => listSrc.indexOf(p) >= 0);
check('H-09 List.test 不再注册仅测死库的套件',
  staleImports.length === 0 && listSrc.indexOf('animationManagerTest()') < 0 &&
  listSrc.indexOf('layoutManagerTest()') < 0 &&
  listSrc.indexOf('interactionManagerTest()') < 0 &&
  listSrc.indexOf('moduleManagerTest()') < 0,
  staleImports.join(','));

const deadTestFiles = [
  '../../entry/src/ohosTest/ets/test/AnimationManager.test.ets',
  '../../entry/src/ohosTest/ets/test/InteractionManager.test.ets',
  '../../entry/src/ohosTest/ets/test/LayoutManager.test.ets',
  '../../entry/src/ohosTest/ets/test/ModuleManager.test.ets',
];
const staleTestFiles = deadTestFiles.filter((p) => exists(p));
check('H-09 死库测试文件同步删除', staleTestFiles.length === 0, staleTestFiles.join(','));

check('H-09 契约镜像 PairingProtocol 保留（Python 枚举守卫仍读取）',
  exists('../../entry/src/main/ets/libs/protocol/PairingProtocol.ets'));
