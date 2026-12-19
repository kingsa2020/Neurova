/**
 * 鸿蒙移动端审计 H-14 / H-17 守卫（Node 直跑）
 *
 * - H-14：敏感字段清单单源到 SecureVaultAdapter（含 pairing_id），AuthStore 复用
 *   isSensitiveField，不再保留第二份 VAULT_FIELDS/needsVault；
 * - H-17：PROTECTED_ROUTES 补齐 WORKFLOW_EDIT/VOICE_MINUTES；resetTo 复用
 *   canNavigate 守卫并返回布尔；SETTINGS 路由名与组件名 SettingPage 对齐。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';
import { SENSITIVE_FIELDS, isSensitiveField } from '../../entry/src/main/ets/libs/adapters/SecureVaultAdapter';

source('鸿蒙移动端审计 H-14 / H-17：敏感字段清单单源与路由守卫补齐');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

check('H-14 敏感字段清单包含 pairing_id', SENSITIVE_FIELDS.includes('pairing_id'));
check('H-14 四项敏感字段均判真',
  isSensitiveField('device_secret') && isSensitiveField('refresh_token') &&
  isSensitiveField('ws_token') && isSensitiveField('pairing_id'));
check('H-14 非敏感字段判假', !isSensitiveField('origin') && !isSensitiveField('user'));

const authStoreSrc = readSource('../../entry/src/main/ets/libs/state/stores/AuthStore.ets');
check('H-14 AuthStore 复用 SecureVaultAdapter.isSensitiveField',
  authStoreSrc.indexOf('isSensitiveField') >= 0 &&
  authStoreSrc.indexOf('from \'../../adapters/SecureVaultAdapter\'') >= 0);
check('H-14 AuthStore 不再保留第二份 VAULT_FIELDS/needsVault',
  authStoreSrc.indexOf('VAULT_FIELDS') < 0 && authStoreSrc.indexOf('needsVault') < 0);
check('H-14 AuthStore 写入前调用 isSensitiveField(field)',
  authStoreSrc.indexOf('isSensitiveField(field)') >= 0);

const routerSrc = readSource('../../entry/src/main/ets/routing/Router.ets');
const protectedBlock = routerSrc.substring(
  routerSrc.indexOf('const PROTECTED_ROUTES'),
  routerSrc.indexOf('];', routerSrc.indexOf('const PROTECTED_ROUTES')),
);
check('H-17 WORKFLOW_EDIT 列入受保护路由', protectedBlock.indexOf('RouteNames.WORKFLOW_EDIT') >= 0);
check('H-17 VOICE_MINUTES 列入受保护路由', protectedBlock.indexOf('RouteNames.VOICE_MINUTES') >= 0);

const resetBlock = routerSrc.substring(
  routerSrc.indexOf('resetTo(routeName: string)'),
  routerSrc.indexOf('getCurrentParam()'),
);
check('H-17 resetTo 复用 canNavigate 守卫', resetBlock.indexOf('canNavigate(routeName, this.authStore)') >= 0);
check('H-17 resetTo 返回布尔并显式拒绝',
  resetBlock.indexOf('return false') >= 0 && resetBlock.indexOf('return true') >= 0);
check('H-17 resetTo 使用 NavPathInfo', resetBlock.indexOf('new NavPathInfo(routeName)') >= 0);
check('H-17 SETTINGS 路由名对齐 SettingPage',
  routerSrc.indexOf("static readonly SETTINGS: string = 'SettingPage'") >= 0);
