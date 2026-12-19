/**
 * SettingSavePlanner - 设置页保存差异计算与快照回写（NEW-MOB-3）。
 *
 * 纯逻辑无 UI 依赖（Node 直跑单测）；与 SettingPage 的 SettingViewHelper
 * 共用同一实现，避免“即时保存成功后原始快照未更新 → saveAll 再次 PUT”。
 */
import type { SettingGroup, SettingItem } from '../types';

export interface SettingSaveUpdate {
  key: string;
  value: Object;
}

export class SettingSavePlanner {
  /** 收集 current 相对 original 的脏项（按 value 严格比较，保持分组/条目顺序）。 */
  static collectDirty(originalGroups: SettingGroup[], groups: SettingGroup[]): SettingSaveUpdate[] {
    const updates: SettingSaveUpdate[] = [];
    for (const group of groups) {
      for (const item of group.items) {
        const orig = SettingSavePlanner.findItem(originalGroups, item.key);
        if (orig !== undefined && orig.value !== item.value) {
          updates.push({ key: item.key, value: item.value });
        }
      }
    }
    return updates;
  }

  /**
   * 将已确认保存的 updates 回写原始快照（不可变更新，保留全部设置字段）。
   * 仅成功项才应调用；失败项不回写，保持脏态供 saveAll 重试。
   */
  static applySaved(originalGroups: SettingGroup[], updates: SettingSaveUpdate[]): SettingGroup[] {
    let next: SettingGroup[] = originalGroups;
    for (const update of updates) {
      next = SettingSavePlanner.applyOne(next, update.key, update.value);
    }
    return next;
  }

  private static findItem(groups: SettingGroup[], key: string): SettingItem | undefined {
    for (const group of groups) {
      for (const item of group.items) {
        if (item.key === key) {
          return item;
        }
      }
    }
    return undefined;
  }

  private static applyOne(groups: SettingGroup[], key: string, newValue: Object): SettingGroup[] {
    return groups.map((group): SettingGroup => {
      const hasKey = group.items.some((it) => it.key === key);
      if (!hasKey) {
        return group;
      }
      const nextItems: SettingItem[] = group.items.map((it): SettingItem => {
        if (it.key === key) {
          // ArkTS 禁止对象展开，逐键拷贝（可选字段显式带回 undefined 亦合法）
          return {
            key: it.key,
            label: it.label,
            description: it.description,
            type: it.type,
            value: newValue,
            defaultValue: it.defaultValue,
            options: it.options,
            min: it.min,
            max: it.max,
            step: it.step,
            group: it.group,
            requiresRestart: it.requiresRestart,
          };
        }
        return it;
      });
      return {
        key: group.key,
        title: group.title,
        icon: group.icon,
        items: nextItems,
      };
    });
  }
}
