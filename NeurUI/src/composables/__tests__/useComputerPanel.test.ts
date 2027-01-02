import { describe, it, expect, vi } from 'vitest'
import {
  actionBadgeText,
  createComputerPanel,
  describeComputerAction,
  isComputerTool,
  parseOverlayPayload,
  snapshotMetaText,
} from '@/composables/useComputerPanel'

describe('isComputerTool', () => {
  it('识别桌面与浏览器工具', () => {
    expect(isComputerTool('computer_click')).toBe(true)
    expect(isComputerTool('computer_screenshot')).toBe(true)
    expect(isComputerTool('browser_navigate')).toBe(true)
  })

  it('不误判普通工具', () => {
    expect(isComputerTool('web_search')).toBe(false)
    expect(isComputerTool('file_read')).toBe(false)
    expect(isComputerTool('')).toBe(false)
    expect(isComputerTool('computers_click')).toBe(false)
  })
})

describe('describeComputerAction', () => {
  it('为各类操作生成可读摘要', () => {
    expect(describeComputerAction('computer_screenshot', {})).toContain('截取')
    expect(describeComputerAction('computer_click', { x: 10, y: 20 })).toContain('10')
    expect(describeComputerAction('computer_shell', { command: 'ls -la' })).toContain('ls -la')
    expect(describeComputerAction('browser_navigate', { url: 'https://example.com' })).toContain(
      'https://example.com',
    )
    expect(describeComputerAction('browser_type', { selector: '#kw' })).toContain('#kw')
  })

  it('超长命令截断', () => {
    const summary = describeComputerAction('computer_shell', { command: 'x'.repeat(100) })
    expect(summary.length).toBeLessThan(80)
    expect(summary.endsWith('…')).toBe(true)
  })

  it('未知工具回退到工具名，空参数不抛异常', () => {
    expect(describeComputerAction('custom_tool', {})).toBe('custom_tool')
    expect(() => describeComputerAction('computer_click')).not.toThrow()
  })
})

describe('B5 覆盖层前端消费', () => {
  const overlayPayload = {
    marks: [
      { shape: 'point', x: 10, y: 20, label: '保存' },
      { shape: 'box', x: 1, y: 2, width: 30, height: 40, label: '区域' },
      { shape: 'circle', x: 5, y: 6, radius: 12 },
      { shape: 'arrow', from_x: 1, from_y: 2, to_x: 30, to_y: 40, label: '拖动' },
    ],
    summary: '指向点 (10.0, 20.0)「保存」',
  }

  it('解析四形状 overlay 并挂到条目与面板最新状态', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_point_at',
      params: { target_description: '保存' },
      success: true,
      summary: overlayPayload.summary,
      overlay: overlayPayload,
    })
    expect(panel.state.latestOverlay?.summary).toBe(overlayPayload.summary)
    expect(panel.state.latestOverlay?.marks).toHaveLength(4)
    expect(panel.state.latestOverlay?.marks[0]).toEqual({ shape: 'point', x: 10, y: 20, label: '保存' })
    expect(panel.state.actions[0].overlay?.summary).toBe(overlayPayload.summary)
  })

  it('过滤非法标记但保留摘要文本退化', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_point_at',
      params: {},
      success: true,
      overlay: {
        marks: [
          { shape: 'point', x: 'bad', y: 2 },
          { shape: 'box', x: 1, y: 2, width: 0, height: 5 },
          { shape: 'circle', x: 1, y: 2, radius: -1 },
          { shape: 'bogus', x: 1, y: 2 },
          { shape: 'point', x: 8, y: 9 },
        ],
        summary: '退化坐标说明 (8, 9)',
      },
    })
    expect(panel.state.latestOverlay?.marks).toEqual([{ shape: 'point', x: 8, y: 9 }])
    expect(panel.state.latestOverlay?.summary).toBe('退化坐标说明 (8, 9)')
  })

  it('只有摘要没有 marks 时仍可退化展示', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_point_at',
      params: {},
      success: true,
      overlay: { marks: [], summary: '框选区域 (1, 2, 3, 4)' },
    })
    expect(panel.state.latestOverlay).toEqual({
      marks: [],
      summary: '框选区域 (1, 2, 3, 4)',
    })
  })

  it('新截图到来或 clear 时清除旧覆盖层', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_point_at',
      params: {},
      success: true,
      overlay: overlayPayload,
    })
    expect(panel.state.latestOverlay).toBeDefined()
    panel.handleComputerAction({
      tool: 'computer_screenshot',
      params: {},
      success: true,
      screenshot: 'QUJD',
    })
    expect(panel.state.latestOverlay).toBeUndefined()

    panel.handleComputerAction({
      tool: 'computer_point_at',
      params: {},
      success: true,
      overlay: overlayPayload,
    })
    panel.clear()
    expect(panel.state.latestOverlay).toBeUndefined()
  })
})

describe('F3 加固批：暂停/接管状态面', () => {
  it('desktop_control 帧驱动 paused/controller 状态', () => {
    const panel = createComputerPanel()
    expect(panel.state.paused).toBe(false)
    expect(panel.state.controller).toBe('')
    panel.handleComputerAction({
      tool: 'desktop_control',
      params: {},
      success: true,
      paused: true,
      controller: 'user',
    })
    expect(panel.state.paused).toBe(true)
    expect(panel.state.controller).toBe('user')
    panel.handleComputerAction({
      tool: 'desktop_control',
      params: {},
      success: true,
      paused: false, // 后端恒带布尔（False 也是事实，缺省即歧义）
      controller: 'manual:alice',
    })
    expect(panel.state.paused).toBe(false)
    expect(panel.state.controller).toBe('manual:alice')
  })

  it('computer_action 动作帧携带的 paused/controller 透传进状态', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_click',
      params: { x: 1, y: 2 },
      success: true,
      paused: true,
      controller: 'manual:alice',
    })
    expect(panel.state.paused).toBe(true)
    expect(panel.state.controller).toBe('manual:alice')
  })

  it('desktop_control 帧不进操作日志（状态事件非动作）', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'desktop_control',
      params: {},
      success: true,
      paused: true,
      controller: 'user',
    })
    expect(panel.state.actions).toHaveLength(0)
  })
})

describe('F5 加固批：面板截图内存预算', () => {
  it('超过预算的旧条目释放截图 data URL，日志行保留', () => {
    const panel = createComputerPanel()
    for (let i = 0; i < 11; i++) {
      panel.handleComputerAction({
        tool: 'computer_screenshot',
        params: {},
        success: true,
        screenshot: 'c2hvdC0' + i, // 生产载荷是裸 base64（data URL 由面板拼）
      })
    }
    expect(panel.state.actions).toHaveLength(11)
    // 最早 8 条：日志行在、画面引用已释放（内存预算）
    for (let i = 0; i < 8; i++) {
      expect(panel.state.actions[i].screenshot).toBeUndefined()
    }
    // 最近 3 条保留
    for (let i = 8; i < 11; i++) {
      expect(panel.state.actions[i].screenshot).toContain('c2hvdC0' + i)
    }
    // latestScreenshot 是最新一张
    expect(panel.state.latestScreenshot).toContain('c2hvdC010')
  })
})

describe('F1 加固批：A1/A2 新契约字段提取', () => {
  it('SSH unknown 载荷的 side_effect_possible 进条目', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_ssh_exec',
      params: { host: 'h', command: 'c' },
      success: false,
      error: '已获部分输出后中断',
      executed: 'unknown',
      side_effect_possible: true,
      retry: 'never',
    })
    const entry = panel.state.actions[0]
    expect(entry.sideEffectPossible).toBe(true)
    expect(entry.success).toBe(false)
  })

  it('幂等缓存命中的 cached=true 进条目并出徽标文本', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_shell',
      params: { command: 'echo x', operation_id: 'op-1' },
      success: true,
      stdout: 'x',
      cached: true,
    })
    const entry = panel.state.actions[0]
    expect(entry.cached).toBe(true)
    expect(actionBadgeText(entry)).toContain('⟲cached')
  })

  it('A1 徽标文本：side_effect_possible 拼副作用警示', () => {
    expect(
      actionBadgeText({ sideEffectPossible: true } as never),
    ).toContain('side-effect')
    expect(actionBadgeText({} as never)).not.toContain('side-effect')
  })

  it('非 unknown 的 SSH 失败不误标副作用', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_ssh_exec',
      params: { host: 'h', command: 'c' },
      success: false,
      executed: false,
      side_effect_possible: false,
    })
    const entry = panel.state.actions[0]
    expect(entry.sideEffectPossible).toBe(false)
  })
})

describe('createComputerPanel', () => {
  it('handleComputerAction 记录动作并自动打开分屏', () => {
    const panel = createComputerPanel()
    expect(panel.state.open).toBe(false)

    panel.handleComputerAction({
      tool: 'browser_navigate',
      params: { url: 'https://example.com' },
      success: true,
      url: 'https://example.com',
    })

    expect(panel.state.open).toBe(true)
    expect(panel.state.actions).toHaveLength(1)
    const entry = panel.state.actions[0]
    expect(entry.tool).toBe('browser_navigate')
    expect(entry.kind).toBe('browser')
    expect(entry.success).toBe(true)
    expect(panel.state.browserUrl).toBe('https://example.com')
  })

  it('截图动作生成 data URL 并更新最新截图', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({ tool: 'computer_screenshot', params: {}, success: true, screenshot: 'QUJD' })
    expect(panel.state.latestScreenshot).toBe('data:image/png;base64,QUJD')
    expect(panel.state.actions[0].screenshot).toBe('data:image/png;base64,QUJD')
  })

  it('失败动作保留错误信息', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({ tool: 'computer_click', params: {}, success: false, error: '需要 pyautogui' })
    expect(panel.state.actions[0].success).toBe(false)
    expect(panel.state.actions[0].error).toBe('需要 pyautogui')
  })

  it('动作日志超过上限时丢弃最旧的', () => {
    const panel = createComputerPanel(3)
    for (let i = 0; i < 5; i++) {
      panel.handleComputerAction({ tool: 'computer_scroll', params: {}, success: true })
    }
    expect(panel.state.actions).toHaveLength(3)
    // 最旧的两条被移除
    expect(panel.state.actions[0].id).not.toBe(panel.state.actions.at(-1)!.id)
  })

  it('handleToolCall 仅对电脑类工具打开分屏并置忙碌', () => {
    const panel = createComputerPanel()
    panel.handleToolCall('web_search')
    expect(panel.state.open).toBe(false)

    panel.handleToolCall('computer_click')
    expect(panel.state.open).toBe(true)
    expect(panel.state.busy).toBe(true)
  })

  it('close/clear/toggleMinimized 状态切换', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({ tool: 'computer_scroll', params: {}, success: true })
    panel.toggleMinimized()
    expect(panel.state.minimized).toBe(true)

    panel.close()
    expect(panel.state.open).toBe(false)

    panel.clear()
    expect(panel.state.actions).toHaveLength(0)
    expect(panel.state.latestScreenshot).toBeUndefined()
  })

  it('无效 payload 安全忽略', () => {
    const panel = createComputerPanel()
    expect(() => panel.handleComputerAction(undefined as never)).not.toThrow()
    expect(() => panel.handleComputerAction({})).not.toThrow()
    expect(panel.state.actions).toHaveLength(0)
  })

  it('R2-5 refreshed 事件更新最近一条动作的画面而非新开日志行', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({ tool: 'computer_click', params: { x: 10, y: 20 }, success: true })
    expect(panel.state.actions).toHaveLength(1)
    expect(panel.state.actions[0].screenshot).toBeUndefined()

    panel.handleComputerAction({
      tool: 'computer_click',
      params: { x: 10, y: 20 },
      success: true,
      refreshed: true,
      screenshot: 'UkVGUkVTSA==',
    })
    // 不新增日志行
    expect(panel.state.actions).toHaveLength(1)
    // 该动作的画面被补上，且成为最新截图
    expect(panel.state.actions[0].screenshot).toBe('data:image/png;base64,UkVGUkVTSA==')
    expect(panel.state.latestScreenshot).toBe('data:image/png;base64,UkVGUkVTSA==')
  })

  it('R2-5 点击动作设置位置标记（供面板渲染 agent 点击点）', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_click',
      params: { x: 300, y: 200 },
      success: true,
    })
    expect(panel.state.clickMarker).toBeDefined()
    expect(panel.state.clickMarker!.x).toBe(300)
    expect(panel.state.clickMarker!.y).toBe(200)

    panel.clear()
    expect(panel.state.clickMarker).toBeUndefined()
  })

  it('R2-5 非 computer_click 动作不设置标记', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({ tool: 'computer_type', params: { text: 'x' }, success: true })
    expect(panel.state.clickMarker).toBeUndefined()
  })

  it('R2-5 ActionResult 契约字段落到日志条目', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_click_element',
      params: { index: 0 },
      success: true,
      action_result: {
        route: 'uia',
        effect: 'confirmed',
        delivery: 'background',
        evidence: ['delivery_ack'],
      },
    })
    const entry = panel.state.actions[0]
    expect(entry.route).toBe('uia')
    expect(entry.effect).toBe('confirmed')

    panel.handleComputerAction({
      tool: 'browser_click_role',
      params: { role: 'button' },
      success: false,
      error: '快照中未找到',
      action_result: { route: 'camofox_ref', effect: 'refused', refusal_code: 'ref_not_found' },
    })
    expect(panel.state.actions[1].route).toBe('camofox_ref')
    expect(panel.state.actions[1].refusalCode).toBe('ref_not_found')
  })

  it('T-01 delivery 与 evidence 落到条目（后台通道可证伪的前提）', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_click_element',
      params: { index: 0 },
      success: true,
      action_result: {
        route: 'app_post',
        effect: 'confirmed',
        delivery: 'background',
        evidence: ['delivery_ack'],
      },
    })
    const entry = panel.state.actions[0]
    expect(entry.route).toBe('app_post')
    // 现状：extractActionResult 只抽 route/effect/refusal_code，delivery 与 evidence
    // 到了前端被丢弃——"有没有碰用户桌面"在 dock 上不可见
    expect(entry.delivery).toBe('background')
    expect(entry.evidence).toEqual(['delivery_ack'])
  })

  it('T-01 escalation 点名"为何跳到下一级"不得被丢弃', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_click_element',
      params: { index: 0 },
      success: false,
      error: '后台不可投',
      action_result: {
        route: 'uia',
        effect: 'refused',
        refusal_code: 'background_unavailable',
        escalation: { target: 'pixel', reason: 'route_unavailable' },
      },
    })
    expect(panel.state.actions[0].escalation).toEqual({
      target: 'pixel',
      reason: 'route_unavailable',
    })
  })

  it('T-01 缺字段时不伪造：delivery/evidence  absent 即 undefined', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_click',
      params: { x: 1, y: 1 },
      success: true,
      action_result: { route: 'uia', effect: 'unverifiable' },
    })
    const entry = panel.state.actions[0]
    expect(entry.route).toBe('uia')
    expect(entry.delivery).toBeUndefined()
    expect(entry.evidence).toBeUndefined()
    expect(entry.escalation).toBeUndefined()
  })

  it('R2-5 新桌面工具生成可读摘要', () => {
    expect(describeComputerAction('computer_dom_snapshot', {})).toContain('桌面')
    expect(describeComputerAction('computer_click_element', { index: 3 })).toContain('3')
    expect(describeComputerAction('computer_set_value', { value: '你好世界' })).toContain('你好世界')
  })

  it('SSH 工具生成含 host 与命令的摘要', () => {
    expect(describeComputerAction('computer_ssh_exec', { host: '10.0.0.5', command: 'uptime' })).toContain('10.0.0.5')
    expect(describeComputerAction('computer_ssh_exec', { host: 'h', command: 'uptime' })).toContain('uptime')
  })
})

describe('T-01 投递事实徽标', () => {
  it('成功动作串起 route·delivery·effect，有证据才带 ✓', () => {
    expect(
      actionBadgeText({
        route: 'app_post',
        delivery: 'background',
        effect: 'confirmed',
        evidence: ['delivery_ack'],
      }),
    ).toBe('app_post·background·confirmed ✓')
  })

  it('foreground 必须可见——它就是"动了真实输入设备"的信号', () => {
    expect(
      actionBadgeText({ route: 'global_input', delivery: 'foreground', effect: 'confirmed' }),
    ).toContain('foreground')
  })

  it('无证据不得带 ✓（suspected_noop 是不被伪装的那一档）', () => {
    expect(
      actionBadgeText({ route: 'xdotool', delivery: 'background', effect: 'suspected_noop' }),
    ).toBe('xdotool·background·suspected_noop')
  })

  it('refused 显示精确拒绝码并点名跳级去向', () => {
    expect(
      actionBadgeText({
        effect: 'refused',
        refusalCode: 'background_unavailable',
        escalation: { target: 'pixel', reason: 'route_unavailable' },
      }),
    ).toBe('background_unavailable→pixel')
  })

  it('缺字段不伪造：只有 effect 时不硬拼分隔符', () => {
    expect(actionBadgeText({ effect: 'unverifiable' })).toBe('unverifiable')
    expect(actionBadgeText({})).toBe('')
  })
})

describe('SSH/shell 终端视图', () => {
  it('terminal 负载切到终端视口并累积转录', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_ssh_exec',
      params: { host: 'h1', command: 'ls' },
      success: true,
      terminal: { command: 'ls', stdout: 'file1\nfile2', stderr: '', host: 'h1', exit: 0 },
    })
    expect(panel.state.view).toBe('terminal')
    expect(panel.state.terminalTranscript).toContain('$ [h1] ls')
    expect(panel.state.terminalTranscript).toContain('file1')
  })

  it('非零退出码追加 exit 标记', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_ssh_exec',
      params: { host: 'h1', command: 'false' },
      success: false,
      terminal: { command: 'false', stdout: '', stderr: 'boom', host: 'h1', exit: 1 },
    })
    expect(panel.state.terminalTranscript).toContain('boom')
    expect(panel.state.terminalTranscript).toContain('[exit 1]')
  })

  it('截图动作把视口切回桌面', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_ssh_exec',
      params: { host: 'h1', command: 'ls' },
      success: true,
      terminal: { command: 'ls', stdout: 'x', stderr: '', host: 'h1', exit: 0 },
    })
    expect(panel.state.view).toBe('terminal')
    panel.handleComputerAction({
      tool: 'computer_screenshot',
      params: {},
      success: true,
      screenshot: 'AAAA',
    })
    expect(panel.state.view).toBe('desktop')
  })

  it('clear 重置终端转录与视口', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_ssh_exec',
      params: { host: 'h1', command: 'ls' },
      success: true,
      terminal: { command: 'ls', stdout: 'x', stderr: '', host: 'h1', exit: 0 },
    })
    panel.clear()
    expect(panel.state.terminalTranscript).toBe('')
    expect(panel.state.view).toBe('desktop')
  })
})

describe('增强①：重试建议上徽标', () => {
  it('refused 带 never 建议时徽标追加 ⛔never', () => {
    expect(
      actionBadgeText({ effect: 'refused', refusalCode: 'controller_busy', retry: 'never' }),
    ).toBe('controller_busy ⛔never')
  })

  it('refused 带跳级去向与 reobserve 时两者齐显', () => {
    expect(
      actionBadgeText({
        effect: 'refused',
        refusalCode: 'background_unavailable',
        escalation: { target: 'pixel', reason: 'route_unavailable' },
        retry: 'reobserve',
      }),
    ).toBe('background_unavailable→pixel ↻reobserve')
  })

  it('unverifiable 带 reobserve 建议时追加 ↻reobserve', () => {
    expect(
      actionBadgeText({
        route: 'global_input',
        delivery: 'foreground',
        effect: 'unverifiable',
        retry: 'reobserve',
      }),
    ).toBe('global_input·foreground·unverifiable ↻reobserve')
  })

  it('无 retry 字段不追加（既有徽标形态不变）', () => {
    expect(actionBadgeText({ effect: 'refused', refusalCode: 'backend_error' })).toBe(
      'backend_error',
    )
    expect(
      actionBadgeText({ route: 'app_post', delivery: 'background', effect: 'confirmed' }),
    ).toBe('app_post·background·confirmed')
  })
})

describe('增强③：窗口清单进面板状态', () => {
  it('handleComputerAction 吸收 payload.windows 并更新 latestWindows', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_list_windows',
      success: true,
      windows: [
        { title: '记事本', class_name: 'Notepad', pid: 1, hwnd: 10, rect: { x: 0, y: 0, w: 800, h: 600 }, focused: true },
        { title: '浏览器', class_name: 'Chrome', pid: 2, hwnd: 11, rect: { x: 0, y: 0, w: 800, h: 600 }, focused: false },
      ],
    })
    expect(panel.state.latestWindows?.length).toBe(2)
    expect(panel.state.latestWindows?.[0].title).toBe('记事本')
    expect(panel.state.latestWindows?.[0].focused).toBe(true)
    expect(panel.state.actions[0].windows?.length).toBe(2)
  })

  it('clear 清空窗口清单；无窗口载荷不残留', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_list_windows',
      success: true,
      windows: [{ title: 'w', class_name: 'c', pid: 1, hwnd: 9, rect: { x: 0, y: 0, w: 1, h: 1 }, focused: false }],
    })
    panel.clear()
    expect(panel.state.latestWindows).toBeUndefined()
    panel.handleComputerAction({ tool: 'computer_click', params: { x: 1, y: 2 }, success: true })
    expect(panel.state.latestWindows).toBeUndefined()
  })
})

describe('AD 批增强：dom_snapshot 快照质量元信息进面板', () => {
  it('depth 剪枝结果抽取 snapshotMeta', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_dom_snapshot',
      params: { max_depth: 1 },
      success: true,
      snapshot_meta: {
        truncated: true,
        depth_truncated: true,
        observed_max_depth: 1,
        skeleton: false,
        subtree_truncated_count: 5,
      },
    })
    const meta = panel.state.actions[0].snapshotMeta
    expect(meta).toBeDefined()
    expect(meta?.truncated).toBe(true)
    expect(meta?.depthTruncated).toBe(true)
    expect(meta?.observedMaxDepth).toBe(1)
    expect(meta?.skeleton).toBe(false)
    expect(meta?.subtreeTruncatedCount).toBe(5)
  })

  it('骨架折叠与下钻来源透传', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'computer_dom_snapshot',
      params: { skeleton: true, root_index: 3 },
      success: true,
      snapshot_meta: {
        truncated: false,
        depth_truncated: false,
        skeleton: true,
        omitted_count: 76,
        drilled_from: { index: 3, runtime_id: '42.1' },
        subtree_truncated_count: 0,
      },
    })
    const meta = panel.state.actions[0].snapshotMeta
    expect(meta?.skeleton).toBe(true)
    expect(meta?.omittedCount).toBe(76)
    expect(meta?.drilledFromIndex).toBe(3)
    expect(meta?.drilledFromRuntimeId).toBe('42.1')
  })

  it('无 snapshot_meta 的动作不残留该字段', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({ tool: 'computer_click', params: { x: 1, y: 2 }, success: true })
    expect(panel.state.actions[0].snapshotMeta).toBeUndefined()
  })

  it('snapshotMetaText 拼装可读摘要（只拼存在的维度）', () => {
    expect(
      snapshotMetaText({
        truncated: true,
        depthTruncated: true,
        observedMaxDepth: 8,
        skeleton: false,
        subtreeTruncatedCount: 3,
      }),
    ).toContain('8')
    expect(
      snapshotMetaText({
        truncated: false,
        depthTruncated: false,
        skeleton: true,
        omittedCount: 76,
        subtreeTruncatedCount: 0,
      }),
    ).toContain('76')
    expect(
      snapshotMetaText({
        truncated: false,
        depthTruncated: false,
        skeleton: false,
        subtreeTruncatedCount: 0,
      }),
    ).toBe('')
  })
})

describe('R3 实时覆盖层：notes / revision / clear / TTL', () => {
  it('parseOverlayPayload 解析 notes/revision/coordinate_space 并校验字段上限', () => {
    const parsed = parseOverlayPayload({
      marks: [],
      notes: [
        { text: '  看这里  ', x: 10, y: 20, color: '#ff0000', ttlMs: 500, id: 'n1' },
        { text: '非法颜色', color: 'red', ttlMs: -1, x: 'bad', id: 'x'.repeat(80) },
        { text: '   ' },
        { text: 'x'.repeat(400), ttlMs: 1.5 },
        { text: 123 },
      ],
      summary: '注记「看这里」',
      revision: 2,
      coordinate_space: 'frame_px',
    })
    expect(parsed).toBeDefined()
    expect(parsed!.revision).toBe(2)
    expect(parsed!.coordinate_space).toBe('frame_px')
    expect(parsed!.notes).toHaveLength(3)
    expect(parsed!.notes![0]).toEqual({
      text: '看这里', x: 10, y: 20, color: '#ff0000', ttlMs: 500, id: 'n1',
    })
    expect(parsed!.notes![1]).toEqual({ text: '非法颜色', id: 'x'.repeat(64) })
    expect(parsed!.notes![2].text).toHaveLength(280)
    expect(parsed!.notes![2].ttlMs).toBe(1)

    const many = Array.from({ length: 40 }, (_, i) => ({ text: `n${i}` }))
    const capped = parseOverlayPayload({ marks: [], notes: many, summary: '', revision: 1 })
    expect(capped!.notes).toHaveLength(32)
  })

  it('R3 实时覆盖层：parseOverlayPayload 空快照可识别、非法 revision 不伪造、旧四形状兼容', () => {
    expect(
      parseOverlayPayload({
        marks: [], notes: [], summary: '', revision: 3, coordinate_space: 'frame_px',
      }),
    ).toEqual({ marks: [], notes: [], summary: '', revision: 3, coordinate_space: 'frame_px' })
    expect(parseOverlayPayload({ marks: [], notes: [], summary: '', revision: -1 })).toEqual({
      marks: [], notes: [], summary: '',
    })
    expect(
      parseOverlayPayload({
        marks: [{ shape: 'point', x: 1, y: 2 }],
        summary: '指向点 (1.0, 2.0)',
      }),
    ).toEqual({ marks: [{ shape: 'point', x: 1, y: 2 }], summary: '指向点 (1.0, 2.0)' })
  })

  it('R3 实时覆盖层：消费实时 overlay 帧并按 revision 单调更新，不记普通动作日志行', () => {
    const panel = createComputerPanel()
    const frame = (rev: number, notes: any[], marks: any[] = []) => ({
      tool: 'realtime',
      kind: 'overlay',
      overlay: {
        marks,
        notes,
        summary: notes.length ? `注记「${notes[0].text}」` : marks.length ? '指向点 (5.0, 6.0)' : '',
        revision: rev,
        coordinate_space: 'frame_px',
      },
      summary: `实时覆盖层更新（rev ${rev}）`,
      params: {},
      success: true,
    })
    panel.handleComputerAction(frame(2, [{ text: '看这里', x: 1, y: 2, color: '#22d3ee', id: 'n1' }]))
    expect(panel.state.actions).toHaveLength(0)
    expect(panel.state.latestOverlay?.revision).toBe(2)
    expect(panel.state.latestOverlay?.notes?.[0].text).toBe('看这里')
    expect(panel.state.latestOverlay?.coordinate_space).toBe('frame_px')

    panel.handleComputerAction(frame(1, [{ text: '旧帧' }]))
    expect(panel.state.latestOverlay?.revision).toBe(2)
    expect(panel.state.latestOverlay?.notes?.[0].text).toBe('看这里')

    panel.handleComputerAction(frame(2, [{ text: '重复帧' }]))
    expect(panel.state.latestOverlay?.notes?.[0].text).toBe('看这里')

    panel.handleComputerAction(frame(3, [], [{ shape: 'point', x: 5, y: 6 }]))
    expect(panel.state.latestOverlay?.revision).toBe(3)
    expect(panel.state.latestOverlay?.marks).toHaveLength(1)
    expect(panel.state.actions).toHaveLength(0)
  })

  it('R3 实时覆盖层：clear/clear_all 空快照清空覆盖层且旧 revision 不再复活', () => {
    const panel = createComputerPanel()
    panel.handleComputerAction({
      tool: 'realtime', kind: 'overlay',
      overlay: {
        marks: [], notes: [{ text: '在' }], summary: '注记「在」',
        revision: 1, coordinate_space: 'frame_px',
      },
    })
    panel.handleComputerAction({
      tool: 'realtime', kind: 'overlay',
      overlay: {
        marks: [], notes: [], summary: '',
        revision: 2, coordinate_space: 'frame_px',
      },
    })
    expect(panel.state.latestOverlay).toBeUndefined()
    panel.handleComputerAction({
      tool: 'realtime', kind: 'overlay',
      overlay: {
        marks: [], notes: [{ text: '旧' }], summary: '注记「旧」',
        revision: 1, coordinate_space: 'frame_px',
      },
    })
    expect(panel.state.latestOverlay).toBeUndefined()
    panel.handleComputerAction({
      tool: 'realtime', kind: 'overlay',
      overlay: {
        marks: [], notes: [{ text: '新' }], summary: '注记「新」',
        revision: 3, coordinate_space: 'frame_px',
      },
    })
    expect(panel.state.latestOverlay?.notes?.[0].text).toBe('新')
    panel.handleComputerAction({
      tool: 'realtime', kind: 'overlay',
      overlay: {
        marks: [], notes: [], summary: '',
        revision: 4, coordinate_space: 'frame_px',
      },
    })
    expect(panel.state.latestOverlay).toBeUndefined()
    expect(panel.state.actions).toHaveLength(0)
  })

  it('R3 实时覆盖层：note ttlMs 与后端 purge 同语义（>0 到期移除，0/缺省不自动过期）', () => {
    vi.useFakeTimers()
    try {
      vi.setSystemTime(new Date('2027-01-02T00:00:00Z'))
      const panel = createComputerPanel()
      panel.handleComputerAction({
        tool: 'realtime', kind: 'overlay',
        overlay: {
          marks: [],
          notes: [
            { text: '短暂', ttlMs: 500, id: 'a' },
            { text: '常驻', ttlMs: 0, id: 'b' },
            { text: '无ttl', id: 'c' },
          ],
          summary: '注记「短暂」；注记「常驻」；注记「无ttl」',
          revision: 1,
          coordinate_space: 'frame_px',
        },
      })
      expect(panel.state.latestOverlay?.notes?.map((n) => n.text)).toEqual(['短暂', '常驻', '无ttl'])
      vi.advanceTimersByTime(499)
      expect(panel.state.latestOverlay?.notes?.map((n) => n.text)).toEqual(['短暂', '常驻', '无ttl'])
      vi.advanceTimersByTime(1)
      expect(panel.state.latestOverlay?.notes?.map((n) => n.text)).toEqual(['常驻', '无ttl'])
      expect(panel.state.latestOverlay?.summary).not.toContain('短暂')
      vi.advanceTimersByTime(60_000)
      expect(panel.state.latestOverlay?.notes?.map((n) => n.text)).toEqual(['常驻', '无ttl'])

      const panel2 = createComputerPanel()
      panel2.handleComputerAction({
        tool: 'realtime', kind: 'overlay',
        overlay: {
          marks: [], notes: [{ text: '仅此一条', ttlMs: 100 }],
          summary: '注记「仅此一条」', revision: 1, coordinate_space: 'frame_px',
        },
      })
      vi.advanceTimersByTime(100)
      expect(panel2.state.latestOverlay).toBeUndefined()
    } finally {
      vi.useRealTimers()
    }
  })

})
