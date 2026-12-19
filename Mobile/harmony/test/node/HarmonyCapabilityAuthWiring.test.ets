/**
 * 鸿蒙移动端审计 H-02 守卫（Node 直跑）
 *
 * 能力授权仓恢复已异步化，但缺少授权入口与 hello 重报：
 * - DeviceBridgeService 必须暴露能力查询/开关并在变更后 reportCapabilitiesChanged；
 * - SettingPage 必须渲染设备桥能力开关，切换写入 CapabilityAuthStore。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';

source('鸿蒙移动端审计 H-02：设备桥能力授权入口与 hello 重报');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

const serviceSrc = readSource('../../entry/src/main/ets/libs/capability/DeviceBridgeService.ets');
check('H-02 Service 暴露 setCapabilityEnabled 并重报 hello',
  serviceSrc.indexOf('setCapabilityEnabled(') >= 0 &&
  serviceSrc.indexOf('reportCapabilitiesChanged();') >= 0);
check('H-02 Service 暴露授权/宣称能力读取入口',
  serviceSrc.indexOf('getAuthorizedCapabilities(') >= 0 &&
  serviceSrc.indexOf('claimedCapabilities(') >= 0);

const settingSrc = readSource('../../entry/src/main/ets/pages/SettingPage.ets');
check('H-02 SettingPage 注入设备桥能力分组',
  settingSrc.indexOf('ensureDeviceBridgeGroup') >= 0 &&
  settingSrc.indexOf('DeviceBridgeService') >= 0);
check('H-02 SettingPage 能力开关写回 CapabilityAuthStore 并重报',
  settingSrc.indexOf("'device_cap.'") >= 0 &&
  settingSrc.indexOf('setCapabilityEnabled(') >= 0);
