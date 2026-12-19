/**
 * SettingSavePlanner 判据（Node 直跑）——NEW-MOB-3 设置页重复 PUT 收口。
 *
 * 设置页 updateValue 即时保存成功后必须同步标记原始快照；否则 saveAll 仍按旧
 * originalGroups 比较并再次 PUT 同一项（即时保存 + 批量保存双重提交）。
 * 失败项不得被标记为已保存（保留脏态供重试）。
 */

import { SettingSavePlanner } from '../../entry/src/main/ets/libs/settings/SettingSavePlanner';
import { check, source } from './Harness';

source('审计 NEW-MOB-3：鸿蒙设置页即时保存 + saveAll 重复 PUT');

const original = [
  {
    key: 'appearance',
    items: [
      { key: 'theme', value: 'auto' },
      { key: 'font_size', value: 16 },
    ],
  },
];

const current = [
  {
    key: 'appearance',
    items: [
      { key: 'theme', value: 'dark' },
      { key: 'font_size', value: 16 },
    ],
  },
];

const dirty = SettingSavePlanner.collectDirty(original, current);
check('仅 dirty 项进入待保存列表', dirty.length === 1 && dirty[0].key === 'theme');
check('dirty 项携带新值', dirty[0].value === 'dark');

const savedSnapshot = SettingSavePlanner.applySaved(original, dirty);
check('保存成功后原始快照更新',
  savedSnapshot[0].items[0].value === 'dark' && savedSnapshot[0].items[1].value === 16);
check('即时保存成功后 saveAll 不再重复 PUT',
  SettingSavePlanner.collectDirty(savedSnapshot, current).length === 0);
check('未保存失败项仍保留脏态',
  SettingSavePlanner.collectDirty(original, current).length === 1);
check('未改动集合不产生脏项',
  SettingSavePlanner.collectDirty(savedSnapshot, savedSnapshot).length === 0);
