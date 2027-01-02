/**
 * R3 双击 Esc / Stop-Pause-Resume 控制面（ComputerUsePanel）。
 * 1 秒内双击 Esc = Stop：阻断 Agent 桌面变更（/desktop/pause），
 * 实时会话活动时一并停流（/desktop/realtime/stop）；恢复走既有 ▶（/desktop/resume）。
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { nextTick } from 'vue'

const apiMocks = vi.hoisted(() => ({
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

vi.mock('@/api/modules/computer', () => apiMocks)
vi.mock('ant-design-vue', () => ({
  message: { warning: vi.fn(), success: vi.fn(), error: vi.fn() },
}))

import ComputerUsePanel from '../ComputerUsePanel.vue'
import {
  createComputerPanel,
  resetComputerPanelForTest,
} from '@/composables/useComputerPanel'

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

function mountPanel(props: Record<string, unknown> = { agentId: 'agent-1', sessionId: 'sess-1' }) {
  const i18n = createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': messages } })
  return mount(ComputerUsePanel, {
    props,
    global: { plugins: [i18n], stubs: { UiIcon: true } },
  })
}

function pressEscape(init: KeyboardEventInit = {}) {
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', ...init }))
}

describe('ComputerUsePanel · R3 双击 Esc 控制面', () => {
  let now = 100000

  afterEach(() => {
    vi.restoreAllMocks()
    vi.clearAllMocks()
    resetComputerPanelForTest()
  })

  it('1 秒内双击 Esc 触发停止：调用既有 desktopPause，单次/超时不触发', async () => {
    vi.spyOn(Date, 'now').mockImplementation(() => now)
    apiMocks.desktopPause.mockResolvedValue({})
    apiMocks.desktopRealtimeStop.mockResolvedValue({})
    const panel = createComputerPanel()
    const wrapper = mountPanel()

    pressEscape()
    await flushPromises()
    expect(apiMocks.desktopPause).not.toHaveBeenCalled()

    now += 1001
    pressEscape()
    await flushPromises()
    expect(apiMocks.desktopPause).not.toHaveBeenCalled()

    now += 500
    pressEscape()
    await flushPromises()
    expect(apiMocks.desktopPause).toHaveBeenCalledTimes(1)
    expect(apiMocks.desktopPause).toHaveBeenCalledWith('sess-1')
    expect(apiMocks.desktopRealtimeStop).not.toHaveBeenCalled()
    expect(panel.state.realtimeActive).toBe(false)
    wrapper.unmount()
  })

  it('实时会话活动时双击 Esc 同时调用 realtime/stop 与 pause；已暂停且无实时会话则无操作', async () => {
    vi.spyOn(Date, 'now').mockImplementation(() => now)
    apiMocks.desktopPause.mockResolvedValue({})
    apiMocks.desktopRealtimeStop.mockResolvedValue({ stopped: true })
    const panel = createComputerPanel()
    const wrapper = mountPanel()
    panel.handleComputerAction({
      tool: 'realtime', kind: 'status', state: 'active', reason: '',
      params: {}, success: true,
    })
    expect(panel.state.realtimeActive).toBe(true)

    pressEscape()
    now += 400
    pressEscape()
    await flushPromises()
    expect(apiMocks.desktopRealtimeStop).toHaveBeenCalledTimes(1)
    expect(apiMocks.desktopRealtimeStop).toHaveBeenCalledWith('sess-1')
    expect(apiMocks.desktopPause).toHaveBeenCalledTimes(1)
    expect(apiMocks.desktopPause).toHaveBeenCalledWith('sess-1')

    vi.clearAllMocks()
    panel.handleComputerAction({
      tool: 'realtime', kind: 'status', state: 'stopped', reason: 'stopped',
      params: {}, success: true,
    })
    panel.handleComputerAction({
      tool: 'desktop_control', params: {}, success: true,
      paused: true, controller: 'user',
    })
    now += 1000
    pressEscape()
    now += 300
    pressEscape()
    await flushPromises()
    expect(apiMocks.desktopRealtimeStop).not.toHaveBeenCalled()
    expect(apiMocks.desktopPause).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('长按 repeat 忽略；非 Esc 键打断连击；组件卸载后监听移除', async () => {
    vi.spyOn(Date, 'now').mockImplementation(() => now)
    apiMocks.desktopPause.mockResolvedValue({})
    createComputerPanel()
    const wrapper = mountPanel()

    pressEscape()
    pressEscape({ repeat: true })
    pressEscape({ repeat: true })
    await flushPromises()
    expect(apiMocks.desktopPause).not.toHaveBeenCalled()

    now += 100
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'a' }))
    pressEscape()
    await flushPromises()
    expect(apiMocks.desktopPause).not.toHaveBeenCalled()

    now += 100
    pressEscape()
    await flushPromises()
    expect(apiMocks.desktopPause).toHaveBeenCalledTimes(1)

    vi.clearAllMocks()
    wrapper.unmount()
    now += 1000
    pressEscape()
    now += 100
    pressEscape()
    await flushPromises()
    expect(apiMocks.desktopPause).not.toHaveBeenCalled()
  })

  it('恢复走既有 ▶ 按钮（desktopResume）', async () => {
    apiMocks.desktopResume.mockResolvedValue({})
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'desktop_control', params: {}, success: true,
      paused: true, controller: 'user',
    })
    const wrapper = mountPanel()
    await nextTick()
    const resumeButton = wrapper
      .findAll('button')
      .find((btn) => btn.attributes('title') === '恢复')
    expect(resumeButton).toBeTruthy()
    await resumeButton!.trigger('click')
    await flushPromises()
    expect(apiMocks.desktopResume).toHaveBeenCalledTimes(1)
    expect(apiMocks.desktopResume).toHaveBeenCalledWith('sess-1')
    wrapper.unmount()
  })
})
