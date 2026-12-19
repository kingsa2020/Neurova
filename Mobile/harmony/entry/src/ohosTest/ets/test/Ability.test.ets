// Hypium 单元测试入口
import { describe, it, expect } from '@ohos/hypium';
import EntryAbility from '../../../main/ets/entryability/EntryAbility';

export default function abilityTest() {
  describe('EntryAbility', () => {
    it('entry_ability_module_exports_startup_class', 0, () => {
      // 真实断言：入口 Ability 模块可加载且导出可构造类（替代原恒真冒烟）
      expect(typeof EntryAbility).assertEqual('function');
      expect(EntryAbility.name.length > 0).assertTrue();
    });
  });
}
