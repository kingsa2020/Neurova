/**
 * 鸿蒙 H-18 守卫（Node 直跑）：ohosTest 注册完整性与恒真断言退役。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';

source('鸿蒙移动端审计 H-18：ohosTest List 注册与恒真断言退役');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

const listSrc = readSource('../../entry/src/ohosTest/ets/test/List.test.ets');
check('H-18 List 注册 HttpClient.test',
  listSrc.indexOf("from './HttpClient.test'") >= 0 && listSrc.indexOf('httpClientTest();') >= 0);
check('H-18 List 注册 StateManager.test',
  listSrc.indexOf("from './StateManager.test'") >= 0 && listSrc.indexOf('stateManagerTest();') >= 0);
check('H-18 List 注册 WsReliabilityState.test',
  listSrc.indexOf("from './WsReliabilityState.test'") >= 0 && listSrc.indexOf('wsReliabilityStateTest();') >= 0);

const abilitySrc = readSource('../../entry/src/ohosTest/ets/test/Ability.test.ets');
check('H-18 Ability.test 退役恒真断言并断言 EntryAbility 模块',
  abilitySrc.indexOf('expect(true)') < 0 &&
  abilitySrc.indexOf('EntryAbility') >= 0 &&
  abilitySrc.indexOf('assertEqual') >= 0);

const eventBusSrc = readSource('../../entry/src/ohosTest/ets/test/EventBus.test.ets');
check('H-18 EventBus 无订阅用例显式断言未抛异常',
  eventBusSrc.indexOf('expect(true)') < 0 &&
  eventBusSrc.indexOf('threw') >= 0 &&
  eventBusSrc.indexOf('assertFalse()') >= 0);
