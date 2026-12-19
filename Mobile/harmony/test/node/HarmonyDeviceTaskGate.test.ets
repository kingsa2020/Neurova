/**
 * 鸿蒙移动端审计 H-03 守卫（Node 直跑）
 *
 * - 本地任务窗口 armed 门（与 Android ExecutorGate 同边界）：task_id 必须匹配、
 *   服务端 window_expires_at 到期即失效、闲置 60s 自动解除、每次命令活动续期；
 * - 派发器在 armed 门未通过时结构化拒绝 task_window_required；
 * - 服务消费 device:task/device:cancel 并支持取消在途命令。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';

source('鸿蒙移动端审计 H-03：本地任务窗口 armed 门与 cancel 处理');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

let gateMod: Record<string, Object> | null = null;
try {
  gateMod = (await import('../../entry/src/main/ets/libs/capability/DeviceTaskWindowGate')) as Record<string, Object>;
} catch (e) {
  gateMod = null;
}
check('H-03 DeviceTaskWindowGate 纯逻辑模块存在', gateMod !== null);
if (gateMod !== null) {
  const GateCtor = gateMod['DeviceTaskWindowGate'] as new (idleMs?: number, clock?: () => number) => Record<string, Object>;
  let now = 1_000_000;
  const gate = new GateCtor(60_000, () => now);
  const arm = (gate['arm'] as (taskId: string, expiresAtMs: number) => boolean).bind(gate);
  const isArmed = (gate['isArmed'] as (taskId?: string) => boolean).bind(gate);
  const onActivity = (gate['onActivity'] as (taskId: string) => void).bind(gate);
  const disarm = (gate['disarm'] as (taskId?: string) => void).bind(gate);

  check('H-03 未武装时拒绝命令', isArmed('t1') === false);
  check('H-03 已过期窗口不可武装', arm('t1', now - 1) === false && isArmed('t1') === false);
  check('H-03 武装后仅匹配 task_id 通过', arm('t1', now + 120_000) === true &&
    isArmed('t1') === true && isArmed('t2') === false);

  now += 50_000;
  onActivity('t1');
  now += 59_000;
  check('H-03 活动续期（闲置 60s 内仍 armed）', isArmed('t1') === true);
  now += 61_000;
  check('H-03 闲置超时自动解除', isArmed('t1') === false);

  now = 1_000_000;
  arm('t1', now + 30_000);
  now += 30_001;
  check('H-03 服务端窗口到期即失效', isArmed('t1') === false);

  now = 1_000_000;
  arm('t1', now + 120_000);
  disarm('t2');
  check('H-03 disarm 他任务不影响当前窗口', isArmed('t1') === true);
  disarm('t1');
  check('H-03 disarm 当前任务解除武装', isArmed('t1') === false);
}

const dispatcherMod = await import('../../entry/src/main/ets/libs/capability/DeviceBridgeDispatcher');
const serviceSrc = readSource('../../entry/src/main/ets/libs/capability/DeviceBridgeService.ets');
check('H-03 Service 消费 device:task 与 device:cancel',
  serviceSrc.indexOf("bus.on('device:task'") >= 0 &&
  serviceSrc.indexOf("bus.on('device:cancel'") >= 0);
check('H-03 Service 维护取消命令集合并暴露任务窗口入口',
  serviceSrc.indexOf('cancelledCommands') >= 0 &&
  serviceSrc.indexOf('startTaskWindow(') >= 0 &&
  serviceSrc.indexOf('endTaskWindow(') >= 0);

let dispatcherGatedOk = false;
try {
  const GateCtor = (gateMod as Record<string, Object>)['DeviceTaskWindowGate'] as new (idleMs?: number, clock?: () => number) => Object;
  let now = 1_000_000;
  const gate = new GateCtor(60_000, () => now) as Record<string, Object>;
  (gate['arm'] as (taskId: string, expiresAtMs: number) => boolean).call(gate, 't1', now + 120_000);
  const DispatcherCtor = (dispatcherMod as Record<string, Object>)['DeviceBridgeDispatcher'] as
    new (executors: Object[], appState: () => string, dedup: number, cap: (a: string) => boolean, gate: Object) => Record<string, Object>;
  const exec = {
    action: 'clipboard_write',
    async execute() {
      return { status: 'ok', data: {} };
    },
  };
  const dispatcher = new DispatcherCtor([exec], () => 'foreground', 128, () => true, gate);
  const handleFrame = (dispatcher['handleFrame'] as (frame: Record<string, Object>) => Promise<Record<string, Object> | null>).bind(dispatcher);
  const noTask = await handleFrame({
    type: 'device:execute', command_id: 'c1', action: 'clipboard_write',
    payload: {}, window_expires_at: now + 120_000,
  });
  const withTask = await handleFrame({
    type: 'device:execute', command_id: 'c2', action: 'clipboard_write',
    payload: {}, task_id: 't1', window_expires_at: now + 120_000,
  });
  const wrongTask = await handleFrame({
    type: 'device:execute', command_id: 'c3', action: 'clipboard_write',
    payload: {}, task_id: 't2', window_expires_at: now + 120_000,
  });
  const noTaskErr = (noTask?.['error'] as Record<string, Object> | undefined)?.['code'];
  const wrongTaskErr = (wrongTask?.['error'] as Record<string, Object> | undefined)?.['code'];
  dispatcherGatedOk = noTaskErr === 'task_window_required' &&
    withTask?.['status'] === 'ok' &&
    wrongTaskErr === 'task_window_required';
} catch (e) {
  dispatcherGatedOk = false;
}
check('H-03 派发器 armed 门拒绝无窗口/错任务并放行有效窗口命令', dispatcherGatedOk);
