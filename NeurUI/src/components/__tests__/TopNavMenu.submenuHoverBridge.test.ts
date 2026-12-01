/**
 * TopNavMenu 子菜单悬浮桥接契约。
 *
 * 二级菜单组（AIGC工具等）的子面板 left: calc(100% + 4px)，组头与子面板
 * 之间留 4px 间隙——鼠标移向子面板时穿过间隙，:hover 断开，子面板消失。
 * .nr-glass-dropdown-submenu 必须有 ::after 透明桥接覆盖间隙。
 */
import { describe, it, expect } from 'vitest'
import source from '@/components/TopNavMenu.vue?raw'

const code = source.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '')

describe('TopNavMenu submenu hover bridge', () => {
  it('submenu 有透明桥接伪元素覆盖右间隙', () => {
    expect(code).toMatch(/&::after\s*\{/)
    expect(code).toMatch(/content:\s*''/)
    expect(code).toMatch(/left:\s*100%/)
  })

  it('桥接宽度覆盖子面板 4px 间隙（≥4px）', () => {
    expect(code).toMatch(/width:\s*(6|8|10|12)px/)
  })
})