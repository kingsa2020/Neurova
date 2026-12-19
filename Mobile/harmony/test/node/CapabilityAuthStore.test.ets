/**
 * CapabilityAuthStore 判据（Node 直跑）——审计 MOB-03 配套（鸿蒙端能力授权仓）
 *
 * - 默认全关（对齐安卓 DeviceAuthStore D4 口径）；
 * - setEnabled 授权/撤销，claimedCapabilities = 已授权 ∩ 可宣称集；
 * - 持久化往返（构造回调模拟 preferences）+ 重启恢复。
 */

import { CapabilityAuthStore, CLAIMED_CAPABILITIES } from '../../entry/src/main/ets/libs/capability/CapabilityAuthStore';
import { check, eqStr, source } from './Harness';

source('全仓审计 MOB-03（2026-12-01）：鸿蒙能力授权仓——默认全关+宣称交集+持久化');

// 场景一：默认全关
const memStore: Map<string, string> = new Map();
const store = new CapabilityAuthStore(
  (key: string, value: string) => { memStore.set(key, value); },
  (key: string) => { return memStore.has(key) ? memStore.get(key) ?? '' : ''; },
);
check('默认全关：open_url 未授权', !store.isEnabled('open_url'));
check('默认全关：claimedCapabilities 为空', store.claimedCapabilities().length === 0);

// 场景二：授权后宣称（宣称集只报已授权 ∩ 可宣称）
store.setEnabled('screen_capture', true);
check('授权截屏后宣称截屏',
  store.claimedCapabilities().length === 1 && store.claimedCapabilities()[0] === 'screen_capture');
store.setEnabled('open_url', true);
check('双授权报双能力',
  store.claimedCapabilities().length === 2 &&
  store.claimedCapabilities().indexOf('open_url') >= 0 &&
  store.claimedCapabilities().indexOf('screen_capture') >= 0);

// 场景三：撤销后不再宣称
store.setEnabled('screen_capture', false);
check('撤销截屏后不再宣称',
  store.claimedCapabilities().length === 1 && store.claimedCapabilities()[0] === 'open_url');

// 场景四：不可宣称的能力授权后也不进 hello（宣称集封闭）
store.setEnabled('screen_gesture', true);
check('未宣称能力（screen_gesture）不进 hello 快照',
  store.claimedCapabilities().indexOf('screen_gesture') < 0);

// 场景五：持久化往返 + 重启恢复
const persisted: Map<string, string> = new Map();
persisted.set('device_bridge.capabilities', 'open_url,screen_capture');
const restored = new CapabilityAuthStore(
  (key: string, value: string) => { persisted.set(key, value); },
  (key: string) => { return persisted.has(key) ? persisted.get(key) ?? '' : ''; },
);
check('重启恢复：open_url 已授权', restored.isEnabled('open_url'));
check('重启恢复：截屏已授权', restored.isEnabled('screen_capture'));
check('重启恢复：宣称集正确',
  restored.claimedCapabilities().length === 2);

// 场景六：宣称集全集封闭（与派发器 BACKGROUND_UNSAFE 对齐的截屏动作在列）
check('宣称集含截屏上报', CLAIMED_CAPABILITIES.indexOf('screen_capture') >= 0);

// 场景七：异步 load（StorageAdapter.get 返回 Promise）——ensureLoaded 恢复（NEW-MOB-7/C10）
const asyncPersisted: Map<string, string> = new Map();
asyncPersisted.set('device_bridge.capabilities', 'open_url,screen_capture');
const asyncStore = new CapabilityAuthStore(
  (key: string, value: string) => { asyncPersisted.set(key, value); },
  (key: string): Promise<string> => {
    return Promise.resolve(asyncPersisted.has(key) ? asyncPersisted.get(key) ?? '' : '');
  },
);
check('异步恢复：构造后未落定前为空', !asyncStore.isEnabled('open_url'));
await asyncStore.ensureLoaded();
check('异步恢复：ensureLoaded 后 open_url 已授权', asyncStore.isEnabled('open_url'));
check('异步恢复：ensureLoaded 后截屏已授权', asyncStore.isEnabled('screen_capture'));
check('异步恢复：宣称集正确',
  asyncStore.claimedCapabilities().length === 2 &&
  asyncStore.claimedCapabilities().indexOf('open_url') >= 0);

console.log('MOB-03 授权仓判据执行完毕');