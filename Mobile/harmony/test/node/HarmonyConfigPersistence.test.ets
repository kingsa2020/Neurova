/**
 * 鸿蒙 P3-2 守卫：ConfigManager 本地配置持久化必须进入冷启动恢复链路。
 *
 * SettingPage 把 asr_channel 等本地偏好经 ConfigManager.saveToPreferences() 落盘，
 * 但此前 cold start 从未调用 loadFromPreferences()，配置只写不读（重启即丢）。
 * 本套件验：
 * - Node 桩 @kit.ArkData preferences 走真实持久化往返（save → 清内存 → load 恢复）；
 * - Index 冷启动在 applyServerProfile 之前调用 loadFromPreferences；
 * - applyServerProfile 仍会把终端地址落到 HttpClient 并随快照持久化。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';
import { ConfigManager } from '../../entry/src/main/ets/libs/config/ConfigManager';
import { HttpClient } from '../../entry/src/main/ets/libs/api/HttpClient';

source('审计 P3-2（2026-12-29）：鸿蒙 ConfigManager.loadFromPreferences 死方法接线');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

const fakeContext = {} as Context;
const cm = ConfigManager.getInstance();
cm.clear();
await cm.loadFromPreferences(fakeContext);
check('空快照加载后保持默认（asr_channel=auto）',
  cm.get<string>('asr_channel', 'auto') === 'auto');

cm.set<string>('asr_channel', 'backend');
await cm.saveToPreferences();
cm.clear();
check('模拟重启清空内存后回落默认',
  cm.get<string>('asr_channel', 'auto') === 'auto');
await cm.loadFromPreferences(fakeContext);
check('loadFromPreferences 恢复持久化的 asr_channel',
  cm.get<string>('asr_channel', 'auto') === 'backend');

await cm.applyServerProfile('http://127.0.0.1:9527/api/v1', fakeContext);
check('applyServerProfile 把终端地址落到 HttpClient',
  HttpClient.getInstance().getBaseUrl() === 'http://127.0.0.1:9527/api/v1');
cm.clear();
await cm.loadFromPreferences(fakeContext);
check('api_base_url 随快照持久化并在重启后读回',
  cm.get<string>('api_base_url', '') === 'http://127.0.0.1:9527/api/v1');
check('重启恢复同时保留其它本地偏好（asr_channel）',
  cm.get<string>('asr_channel', 'auto') === 'backend');

const indexSrc = readSource('../../entry/src/main/ets/pages/Index.ets');
const loadIdx = indexSrc.indexOf('ConfigManager.getInstance().loadFromPreferences(');
const applyIdx = indexSrc.indexOf('ConfigManager.getInstance().applyServerProfile(');
check('Index 冷启动调用 ConfigManager.loadFromPreferences', loadIdx >= 0);
check('Index 冷启动先恢复本地配置、再以终端档案覆盖 api_base_url',
  loadIdx >= 0 && applyIdx > loadIdx,
  `loadIdx=${loadIdx} applyIdx=${applyIdx}`);
