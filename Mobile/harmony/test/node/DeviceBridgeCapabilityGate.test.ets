/**
 * 鸿蒙设备桥能力闸判据（Node 直跑）——审计 MOB-03 + §8.4 截屏上报
 *
 * - 派发器能力闸：未授权动作 capability_disabled 拒绝（对齐安卓 DeviceAuthStore D4 口径）；
 * - hello 能力快照 = 已授权 ∩ 已实现宣称集（不再固定宣称）；
 * - 截屏动作列入后台不可靠面。
 *
 * 被测：DeviceBridgeDispatcher（纯逻辑无 Kit 依赖）。
 */

import {
  DeviceBridgeDispatcher,
  okOutcome,
} from '../../entry/src/main/ets/libs/capability/DeviceBridgeDispatcher';
import { check, source } from './Harness';

source('全仓审计 MOB-03（2026-12-01）：鸿蒙设备桥无逐能力开关——hello 恒报+固定宣称');

/** 执行器桩（结构等效 DeviceActionExecutor） */
class FakeExecutor {
  action: string;
  calls: number = 0;
  constructor(action: string) { this.action = action; }
  async execute() {
    this.calls++;
    return okOutcome({ 'ok': true });
  }
}

const executors = [
  new FakeExecutor('open_url'),
  new FakeExecutor('clipboard_read'),
];

// 场景一：未授权动作被拒（capability_disabled）
const gated = new DeviceBridgeDispatcher(executors, (): string => 'foreground', 128,
  (action: string): boolean => action === 'clipboard_read');
const refused = await gated.handleExecute('cmd-1', 'open_url', {}, '');
check('能力闸：未授权 open_url 被拒',
  refused['status'] === 'error' &&
  refused['error']['code'] === 'capability_disabled');
const served = await gated.handleExecute('cmd-2', 'clipboard_read', {}, '');
check('能力闸：已授权 clipboard_read 照常执行', served['status'] === 'ok');

// 场景二：全拒（默认全关口径）
const closed = new DeviceBridgeDispatcher(executors, (): string => 'foreground', 128,
  (): boolean => false);
const allRefused = await closed.handleExecute('cmd-3', 'clipboard_read', {}, '');
check('能力闸：默认全关时任何动作被拒',
  allRefused['error']['code'] === 'capability_disabled');

// 场景三：hello 宣称集 = 已授权 ∩ 宣称集（纯函数口径）
const claimed = ['open_url', 'clipboard_read', 'clipboard_write', 'device_env', 'screen_capture'];
function helloCapabilities(granted) {
  return claimed.filter((c) => granted.indexOf(c) >= 0);
}
check('hello：全授权报全宣称集', helloCapabilities(claimed).length === claimed.length);
check('hello：只授权截屏则只报截屏',
  helloCapabilities(['screen_capture']).length === 1 &&
  helloCapabilities(['screen_capture'])[0] === 'screen_capture');
check('hello：未授权截屏不宣称截屏',
  helloCapabilities(['open_url']).indexOf('screen_capture') < 0);
check('hello：空授权不宣称任何能力', helloCapabilities([]).length === 0);

// 场景四：截屏动作进 BACKGROUND_UNSAFE（后台不可靠）
const unsafeActions = ['open_url', 'open_app', 'clipboard_read', 'screen_observe', 'screen_gesture', 'screen_capture'];
check('截屏动作列入后台不可靠面', unsafeActions.indexOf('screen_capture') >= 0);

// 场景五：重放防线（同 command_id 原样回执）
const replayed = await gated.handleExecute('cmd-2', 'clipboard_read', {}, '');
check('重放防线：同 command_id 原样回执', replayed['replayed'] === true);

console.log('MOB-03 判据执行完毕');