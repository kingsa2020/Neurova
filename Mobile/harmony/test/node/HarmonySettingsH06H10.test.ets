/**
 * 鸿蒙移动端审计 H-06 / H-10 守卫（Node 直跑）
 *
 * - H-06：settings 嵌套键（section.subkey）走 PUT /settings 结构化 section，
 *   平铺键仍走 PUT /settings/{key}；语言键走本地 I18nManager，不再写后端退役键；
 * - H-10：SettingPage 语言切换接入 I18nManager.setLocale；base 补 13 个 swarm_* 键；
 *   11 个 locale 补 agent_extension_desc / reason_screen_capture。
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { check, source } from './Harness';

source('鸿蒙移动端审计 H-06 / H-10：设置嵌套 section 写入与语言切换接线');

function readSource(relativePath: string): string {
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), 'utf8');
}

let planner: Record<string, Object> | null = null;
try {
  planner = (await import('../../entry/src/main/ets/libs/settings/SettingsUpdatePlanner')) as Record<string, Object>;
} catch (e) {
  planner = null;
}
check('H-06 SettingsUpdatePlanner 纯逻辑模块存在', planner !== null);
if (planner !== null) {
  const build = planner['buildSettingsUpdate'] as (key: string, value: Object) => Record<string, Object>;
  const nested = build('general.app_name', 'Neurova');
  const nestedBody = nested['body'] as Record<string, Object>;
  const nestedSettings = nestedBody['settings'] as Record<string, Object>;
  const nestedGeneral = nestedSettings['general'] as Record<string, Object>;
  check('H-06 嵌套键走整表 PUT /settings',
    nested['path'] === '/settings' && nested['wholeTable'] === true &&
    nestedGeneral['app_name'] === 'Neurova');
  const flat = build('theme', 'dark');
  const flatBody = flat['body'] as Record<string, Object>;
  check('H-06 平铺键仍走 PUT /settings/{key}',
    flat['path'] === '/settings/theme' && flat['wholeTable'] === false && flatBody['value'] === 'dark');
}

const settingsApiSrc = readSource('../../entry/src/main/ets/libs/api/modules/SettingsApi.ets');
check('H-06 SettingsApi.update 使用 SettingsUpdatePlanner',
  settingsApiSrc.indexOf('buildSettingsUpdate(') >= 0 &&
  settingsApiSrc.indexOf('wholeTable') >= 0);

const settingPageSrc = readSource('../../entry/src/main/ets/pages/SettingPage.ets');
const languageIdx = settingPageSrc.indexOf("if (key === 'language')");
const languageBlock = languageIdx >= 0
  ? settingPageSrc.substring(languageIdx, settingPageSrc.indexOf('try {', languageIdx))
  : '';
check('H-10 SettingPage 语言分支本地处理并提前返回（不写退役后端键）',
  languageBlock.indexOf('return;') >= 0 && languageBlock.indexOf('api.settings.update') < 0 &&
  languageBlock.indexOf('appStore.setLanguage') >= 0);

const appStoreSrc = readSource('../../entry/src/main/ets/libs/state/stores/AppStore.ets');
check('H-10 AppStore.setLanguage 委托 I18nManager.setLocale',
  appStoreSrc.indexOf('I18nManager.getInstance().setLocale(') >= 0 &&
  appStoreSrc.indexOf("this.bus.emit('language:changed'") < 0);

const baseJson = JSON.parse(readSource('../../entry/src/main/resources/base/element/string.json')) as Record<string, Object>;
const baseKeys = (baseJson['string'] as Array<Record<string, string>>).map((x) => x['name']);
const swarmNames = [
  'swarm_title', 'swarm_empty', 'swarm_legend_spawn', 'swarm_legend_dependency',
  'swarm_legend_approval', 'swarm_legend_candidate', 'swarm_truncated_hint',
  'swarm_incomplete_hint', 'swarm_external_badge', 'swarm_load_failed',
  'swarm_members_unit', 'swarm_edges_unit', 'swarm_revision_label',
];
check('H-10 base 资源补齐 13 个 swarm_* 键',
  swarmNames.every((n) => baseKeys.indexOf(n) >= 0));

const locales = ['zh_CN', 'en_US', 'ja_JP', 'ko_KR', 'fr_FR', 'de_DE', 'es_ES', 'ru_RU', 'ar_SA', 'hi_IN', 'it_IT'];
const missingLocaleKeys: string[] = [];
for (const loc of locales) {
  const json = JSON.parse(readSource(`../../entry/src/main/resources/${loc}/element/string.json`)) as Record<string, Object>;
  const keys = (json['string'] as Array<Record<string, string>>).map((x) => x['name']);
  if (keys.indexOf('agent_extension_desc') < 0) {
    missingLocaleKeys.push(`${loc}:agent_extension_desc`);
  }
  if (keys.indexOf('reason_screen_capture') < 0) {
    missingLocaleKeys.push(`${loc}:reason_screen_capture`);
  }
}
check('H-10 11 个 locale 补齐 agent_extension_desc/reason_screen_capture',
  missingLocaleKeys.length === 0, missingLocaleKeys.join(','));
