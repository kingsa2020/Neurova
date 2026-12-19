/**
 * SettingsUpdatePlanner - 鸿蒙设置写入路径规划（H-06 纯逻辑，Node 可直跑）。
 *
 * 后端事实源（settings.py）：
 * - 平铺键（如 theme/auto_save）：PUT /settings/{key} body {value}；
 * - 结构化 section 子键（如 general.app_name）：单键 PUT 会落成 flat 键
 *   "general.app_name"（重载出现重复组/修改不生效），必须走 PUT /settings 整表
 *   body {settings: {section: {subkey: value}}}（后端 save_app_settings 按 section 合并）。
 */
export interface SettingsUpdatePlan {
  path: string;
  body: Record<string, Object>;
  wholeTable: boolean;
}

export function buildSettingsUpdate(key: string, value: Object): SettingsUpdatePlan {
  const dot = key.indexOf('.');
  if (dot > 0 && dot < key.length - 1) {
    const section = key.substring(0, dot);
    const subKey = key.substring(dot + 1);
    const sectionPatch: Record<string, Object> = {};
    sectionPatch[subKey] = value;
    const settings: Record<string, Object> = {};
    settings[section] = sectionPatch;
    const body: Record<string, Object> = {};
    body['settings'] = settings;
    return { path: '/settings', body: body, wholeTable: true };
  }
  const body: Record<string, Object> = {};
  body['value'] = value;
  return { path: `/settings/${key}`, body: body, wholeTable: false };
}
