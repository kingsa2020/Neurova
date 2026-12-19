/**
 * 鸿蒙移动端审计 H-11 / H-12 守卫（Node 直跑）
 *
 * - H-11：Push Kit 未集成前删除 push_token 假分支，避免登录/登出空转请求；
 * - H-12：EntryAbility 窗口就绪后注入屏幕 vp 尺寸；Index 订阅网络变化写入 AppStore。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';

source('鸿蒙移动端审计 H-11 / H-12：Push 死路径清理与平台屏幕/网络装配');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

const loginSrc = readSource('../../entry/src/main/ets/pages/LoginPage.ets');
check('H-11 LoginPage 不再读取不存在的 push_token 分支',
  loginSrc.indexOf('push_token') < 0 && loginSrc.indexOf('api.push.upsert') < 0);

const settingSrc = readSource('../../entry/src/main/ets/pages/SettingPage.ets');
check('H-11 SettingPage 登出不再读取不存在的 push_token 分支',
  settingSrc.indexOf('push_token') < 0 && settingSrc.indexOf('api.push.remove') < 0);

const abilitySrc = readSource('../../entry/src/main/ets/entryability/EntryAbility.ets');
check('H-12 EntryAbility 注入窗口屏幕尺寸',
  abilitySrc.indexOf('PlatformAdapter.getInstance().setScreenSize(') >= 0 &&
  abilitySrc.indexOf('getWindowProperties()') >= 0);

const indexSrc = readSource('../../entry/src/main/ets/pages/Index.ets');
check('H-12 Index 订阅网络变化并写入 AppStore',
  indexSrc.indexOf('onNetworkChange(') >= 0 &&
  indexSrc.indexOf('appStore.setOnline(') >= 0 &&
  indexSrc.indexOf('NetworkState') >= 0);
