/**
 * B5 收口：ComputerUsePanel 消费 payload.overlay 的四形状渲染与摘要退化。
 */
import { describe, it, expect, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { nextTick } from 'vue'

vi.mock('@/api/modules/computer', () => ({
  screenshot: vi.fn(),
  click: vi.fn(),
  navigate: vi.fn(),
  shell: vi.fn(),
  desktopPause: vi.fn(),
  desktopResume: vi.fn(),
  desktopTakeover: vi.fn(),
  desktopRelease: vi.fn(),
  desktopRealtimeStop: vi.fn(),
}))
vi.mock('ant-design-vue', () => ({ message: { warning: vi.fn(), success: vi.fn(), error: vi.fn() } }))

import ComputerUsePanel from '../ComputerUsePanel.vue'
import { createComputerPanel } from '@/composables/useComputerPanel'

const messages = {
  computerPanel: {
    title: '电脑操作', pauseAgent: '暂停', resumeAgent: '恢复', takeover: '接管', release: '交还',
    refreshShot: '刷新', selectAgentFirst: '请先选择', screenshotFailed: '截图失败',
    actionFailed: '操作失败', clickHint: '点击', empty: '暂无画面', actionsTitle: '操作日志',
    windowListTitle: '窗口', winTitle: '标题', winClass: '类名', winPid: 'PID', winFocused: '焦点',
    live: '执行中', idle: '空闲', actionResultHint: '结果', navPlaceholder: '网址',
    go: '前往', shellPlaceholder: '命令', run: '执行',
  },
  ui: { expand: '展开', minimize: '最小化' },
  common: { close: '关闭' },
  computer: { click: '点击' },
}

function mountPanel() {
  const i18n = createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': messages } })
  return mount(ComputerUsePanel, {
    props: { agentId: 'agent-1', sessionId: 'sess-1' },
    global: { plugins: [i18n], stubs: { UiIcon: true } },
  })
}

describe('ComputerUsePanel · B5 覆盖层', () => {
  it('points/box/circle/arrow 在截图尺寸加载后渲染，并显示摘要退化', async () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_screenshot', params: {}, success: true, screenshot: 'QUJD',
    })
    panel.handleComputerAction({
      tool: 'computer_point_at',
      params: { target_description: '保存' },
      success: true,
      summary: '指向点 (10.0, 20.0)「保存」',
      overlay: {
        marks: [
          { shape: 'point', x: 10, y: 20, label: '保存' },
          { shape: 'box', x: 1, y: 2, width: 30, height: 40 },
          { shape: 'circle', x: 5, y: 6, radius: 12 },
          { shape: 'arrow', from_x: 1, from_y: 2, to_x: 30, to_y: 40 },
        ],
        summary: '指向点 (10.0, 20.0)「保存」',
      },
    })
    const wrapper = mountPanel()
    await nextTick()
    expect(wrapper.find('.cu-overlay-note').text()).toContain('指向点 (10.0, 20.0)')
    const img = wrapper.find('img')
    expect(img.exists()).toBe(true)
    Object.defineProperty(img.element, 'naturalWidth', { value: 1000, configurable: true })
    Object.defineProperty(img.element, 'naturalHeight', { value: 800, configurable: true })
    await img.trigger('load')
    await nextTick()
    expect(wrapper.find('.cu-overlay-svg').exists()).toBe(true)
    expect(wrapper.find('.cu-overlay-svg rect').attributes('width')).toBe('30')
    expect(wrapper.find('.cu-overlay-svg line').attributes('x2')).toBe('30')
    expect(wrapper.findAll('.cu-overlay-svg circle').length).toBe(2)
  })

  it('只有摘要没有截图/标记时仍显示文本退化', async () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_point_at', params: {}, success: true,
      overlay: { marks: [], summary: '指向点 (7.0, 8.0)' },
    })
    const wrapper = mountPanel()
    await nextTick()
    expect(wrapper.find('.cu-overlay-note').text()).toContain('指向点 (7.0, 8.0)')
    expect(wrapper.find('.cu-overlay-svg').exists()).toBe(false)
  })

  it('R3 实时 notes 渲染（文本/颜色/坐标随截图自然尺寸）并保留四形状与摘要', async () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_screenshot', params: {}, success: true, screenshot: 'QUJD',
    })
    panel.handleComputerAction({
      tool: 'realtime',
      kind: 'overlay',
      overlay: {
        marks: [{ shape: 'point', x: 10, y: 20, label: '保存' }],
        notes: [
          { text: '看这里', x: 100, y: 80, color: '#22d3ee', id: 'n1' },
          { text: '无坐标注记', id: 'n2' },
        ],
        summary: '指向点 (10.0, 20.0)「保存」；注记「看这里」；注记「无坐标注记」',
        revision: 1,
        coordinate_space: 'frame_px',
      },
    })
    const wrapper = mountPanel()
    await nextTick()
    expect(wrapper.find('.cu-overlay-note').text()).toContain('注记「看这里」')
    const img = wrapper.find('img')
    Object.defineProperty(img.element, 'naturalWidth', { value: 1000, configurable: true })
    Object.defineProperty(img.element, 'naturalHeight', { value: 800, configurable: true })
    await img.trigger('load')
    await nextTick()
    const items = wrapper.findAll('.cu-overlay-note-item')
    expect(items).toHaveLength(2)
    expect(items[0].text()).toBe('看这里')
    expect(items[0].attributes('style')).toContain('left: 10%')
    expect(items[0].attributes('style')).toContain('top: 10%')
    expect(items[0].attributes('style')).toMatch(/color:\s*(#22d3ee|rgb\(34,\s*211,\s*238\))/)
    expect(items[1].text()).toBe('无坐标注记')
    expect(wrapper.find('.cu-overlay-svg').exists()).toBe(true)
  })

  it('R3 实时 clear_all 空快照清除 notes/marks/summary，不残留', async () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_screenshot', params: {}, success: true, screenshot: 'QUJD',
    })
    panel.handleComputerAction({
      tool: 'realtime',
      kind: 'overlay',
      overlay: {
        marks: [{ shape: 'point', x: 10, y: 20 }],
        notes: [{ text: '看这里', x: 100, y: 80 }],
        summary: '指向点 (10.0, 20.0)；注记「看这里」',
        revision: 1,
        coordinate_space: 'frame_px',
      },
    })
    const wrapper = mountPanel()
    await nextTick()
    const img = wrapper.find('img')
    Object.defineProperty(img.element, 'naturalWidth', { value: 1000, configurable: true })
    Object.defineProperty(img.element, 'naturalHeight', { value: 800, configurable: true })
    await img.trigger('load')
    await nextTick()
    expect(wrapper.find('.cu-overlay-svg').exists()).toBe(true)
    expect(wrapper.findAll('.cu-overlay-note-item')).toHaveLength(1)
    expect(wrapper.find('.cu-overlay-note').exists()).toBe(true)
    panel.handleComputerAction({
      tool: 'realtime',
      kind: 'overlay',
      overlay: {
        marks: [], notes: [], summary: '',
        revision: 2, coordinate_space: 'frame_px',
      },
    })
    await nextTick()
    expect(wrapper.find('.cu-overlay-svg').exists()).toBe(false)
    expect(wrapper.findAll('.cu-overlay-note-item')).toHaveLength(0)
    expect(wrapper.find('.cu-overlay-note').exists()).toBe(false)
  })

  it('R3 无截图时 notes 仍以文本层渲染，不依赖画面', async () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'realtime',
      kind: 'overlay',
      overlay: {
        marks: [],
        notes: [{ text: '仅文本注记' }],
        summary: '注记「仅文本注记」',
        revision: 1,
        coordinate_space: 'frame_px',
      },
    })
    const wrapper = mountPanel()
    await nextTick()
    expect(wrapper.find('.cu-overlay-notes-detached').text()).toContain('仅文本注记')
  })
})
