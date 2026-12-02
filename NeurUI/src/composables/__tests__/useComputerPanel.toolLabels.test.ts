/**
 * computerPanel — 新增 CUA 工具的摘要标签
 *
 * 面板对手工具事件是通用的（任何 computer_* 都会开屏），但
 * describeComputerAction 的 switch 此前没有新工具分支 → 日志里只能看到
 * 原始英文工具名。本文件把 13 个概念标签钉成可读中文摘要。
 */
import { describe, it, expect } from 'vitest'
import { describeComputerAction } from '@/composables/useComputerPanel'

describe('describeComputerAction — P0/P1/P2 新工具摘要', () => {
  it('语义等待', () => {
    expect(describeComputerAction('computer_wait_surface', { kind: 'menu' })).toContain('等待浮层 menu')
    expect(describeComputerAction('computer_wait_element', { role: 'button', name: 'OK' })).toContain(
      '等待控件 button「OK」',
    )
  })

  it('OCR 文本族', () => {
    expect(describeComputerAction('computer_read_text', {})).toContain('读取屏幕文本')
    expect(describeComputerAction('computer_find_element', { text: 'OK' })).toContain('查找屏幕文本「OK」')
    expect(describeComputerAction('computer_click_text', { text: 'OK' })).toContain('点击屏幕文本「OK」')
    expect(describeComputerAction('computer_wait_text', { text: 'OK' })).toContain('等待屏幕文本「OK」')
    expect(describeComputerAction('computer_assert_text_present', { text: 'OK' })).toContain(
      '断言屏幕文本「OK」',
    )
  })

  it('验证/备选重试', () => {
    expect(
      describeComputerAction('computer_verify', { conditions: [{ type: 'text_present' }, { type: 'text_absent' }] }),
    ).toContain('2 个条件')
    expect(
      describeComputerAction('computer_retry_alternative', { attempts: [{}, {}, {}] }),
    ).toContain('3 个方案')
  })

  it('历史/失败记忆', () => {
    expect(describeComputerAction('computer_history', {})).toContain('桌面操作历史')
    expect(describeComputerAction('computer_failure_memory', {})).toContain('CUA 失败记忆')
  })

  it('远程会话与录制', () => {
    expect(describeComputerAction('computer_remote_select', { session_id: 's1' })).toContain(
      '远程会话：select s1',
    )
    expect(describeComputerAction('computer_remote_open', {})).toContain('远程会话：open —')
    expect(describeComputerAction('computer_record_workflow', { action: 'start' })).toContain(
      '工作流录制：start',
    )
  })
})
