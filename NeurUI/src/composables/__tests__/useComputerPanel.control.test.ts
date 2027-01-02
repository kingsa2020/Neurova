import { describe, it, expect } from 'vitest'
import {
  DOUBLE_ESCAPE_WINDOW_MS,
  createComputerPanel,
  createDoubleEscapeDetector,
} from '@/composables/useComputerPanel'

describe('R3 双击 Esc 检测器', () => {
  it('1 秒内连续两次 Esc 判定为双击，第三次单独不触发', () => {
    expect(DOUBLE_ESCAPE_WINDOW_MS).toBe(1000)
    const detector = createDoubleEscapeDetector()
    expect(detector.onKeydown({ key: 'Escape' }, 1000)).toBe(false)
    expect(detector.onKeydown({ key: 'Escape' }, 1800)).toBe(true)
    expect(detector.onKeydown({ key: 'Escape' }, 1900)).toBe(false)
    expect(detector.onKeydown({ key: 'Escape' }, 2000)).toBe(true)
  })

  it('超过窗口不触发；非 Esc 键打断计数；长按 repeat 忽略', () => {
    const detector = createDoubleEscapeDetector()
    expect(detector.onKeydown({ key: 'Escape' }, 1000)).toBe(false)
    expect(detector.onKeydown({ key: 'Escape' }, 2001)).toBe(false)
    expect(detector.onKeydown({ key: 'Escape' }, 2100)).toBe(true)

    expect(detector.onKeydown({ key: 'Escape' }, 3000)).toBe(false)
    expect(detector.onKeydown({ key: 'a' }, 3100)).toBe(false)
    expect(detector.onKeydown({ key: 'Escape' }, 3200)).toBe(false)
    expect(detector.onKeydown({ key: 'Escape' }, 3300)).toBe(true)

    expect(detector.onKeydown({ key: 'Escape' }, 4000)).toBe(false)
    expect(detector.onKeydown({ key: 'Escape', repeat: true }, 4100)).toBe(false)
    expect(detector.onKeydown({ key: 'Escape' }, 4200)).toBe(true)
  })

  it('reset 清空计数；时钟回拨按新起点处理', () => {
    const detector = createDoubleEscapeDetector()
    expect(detector.onKeydown({ key: 'Escape' }, 1000)).toBe(false)
    detector.reset()
    expect(detector.onKeydown({ key: 'Escape' }, 1100)).toBe(false)
    expect(detector.onKeydown({ key: 'Escape' }, 1200)).toBe(true)

    expect(detector.onKeydown({ key: 'Escape' }, 2000)).toBe(false)
    expect(detector.onKeydown({ key: 'Escape' }, 1500)).toBe(false)
    expect(detector.onKeydown({ key: 'Escape' }, 1600)).toBe(true)
  })
})

describe('R3 实时会话活动状态跟踪', () => {
  it('tool=realtime kind=status 帧驱动 realtimeActive，clear 重置', () => {
    const panel = createComputerPanel()
    expect(panel.state.realtimeActive).toBe(false)
    panel.handleComputerAction({
      tool: 'realtime', kind: 'status', state: 'active', reason: '',
      params: {}, success: true,
    })
    expect(panel.state.realtimeActive).toBe(true)
    panel.handleComputerAction({
      tool: 'realtime', kind: 'status', state: 'paused', reason: 'voice_stop',
      params: {}, success: true,
    })
    expect(panel.state.realtimeActive).toBe(true)
    panel.handleComputerAction({
      tool: 'realtime', kind: 'status', state: 'stopped', reason: 'stopped',
      params: {}, success: true,
    })
    expect(panel.state.realtimeActive).toBe(false)
    panel.handleComputerAction({
      tool: 'realtime', kind: 'status', state: 'connecting', reason: '',
      params: {}, success: true,
    })
    expect(panel.state.realtimeActive).toBe(true)
    panel.handleComputerAction({
      tool: 'realtime', kind: 'status', state: 'failed', reason: 'provider_closed',
      params: {}, success: true,
    })
    expect(panel.state.realtimeActive).toBe(false)
    panel.handleComputerAction({
      tool: 'realtime', kind: 'status', state: 'active', reason: '',
      params: {}, success: true,
    })
    panel.clear()
    expect(panel.state.realtimeActive).toBe(false)
  })

  it('overlay 帧与 desktop_control 帧不误改 realtimeActive', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'realtime', kind: 'overlay',
      overlay: {
        marks: [], notes: [{ text: '注记' }], summary: '注记「注记」',
        revision: 1, coordinate_space: 'frame_px',
      },
    })
    expect(panel.state.realtimeActive).toBe(false)
    panel.handleComputerAction({
      tool: 'desktop_control', params: {}, success: true,
      paused: true, controller: 'user',
    })
    expect(panel.state.realtimeActive).toBe(false)
  })
})
