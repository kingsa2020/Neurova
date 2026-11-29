// ComputerActionEvents 单元测试（HM0，加固批）—— computer_action 帧解析契约
//
// 测试范围：payloadOf 容错三形（payload/data/帧本体，含桌面动作标志位防呆）、
//           parseComputerAction 的 executed 三值诚实化、sideEffectPossible
//           声明三值、cached、U1 主机确认卡复用成卡、needs_credential 记 host。
// 说明：纯逻辑 ViewHelper 模式（无 UI 运行时依赖），对齐 AgentComputerPage.test.ets。
// 严格规则：一个测试 → 一个实现 → 循环（垂直切片）。
import { describe, it, expect } from '@ohos/hypium';
import { payloadOf, parseComputerAction } from '../../../main/ets/libs/chat/ComputerActionEvents';

export default function computerActionEventsTest() {
  describe('ComputerActionEvents', () => {
    // ========== 切片1: payloadOf 容错三形 ==========

    it('payload_wrapped_form', 0, () => {
      const inner = JSON.parse(JSON.stringify({ tool: 'computer_click' })) as Record<string, Object>;
      const frame = JSON.parse(JSON.stringify({ type: 'computer_action', payload: inner })) as Record<string, Object>;
      expect(payloadOf(frame) !== null).assertTrue();
    });

    it('data_wrapped_form', 0, () => {
      const inner = JSON.parse(JSON.stringify({ tool: 'computer_click' })) as Record<string, Object>;
      const frame = JSON.parse(JSON.stringify({ type: 'computer_action', data: inner })) as Record<string, Object>;
      expect(payloadOf(frame) !== null).assertTrue();
    });

    it('bare_frame_form', 0, () => {
      const frame = JSON.parse(JSON.stringify({
        'type': 'computer_action',
        'tool': 'computer_click',
        'success': true
      })) as Record<string, Object>;
      expect(payloadOf(frame) !== null).assertTrue();
    });

    it('non_desktop_frame_returns_null', 0, () => {
      const inner = JSON.parse(JSON.stringify({ content: 'hi' })) as Record<string, Object>;
      const frame = JSON.parse(JSON.stringify({ type: 'chat:chunk', data: inner })) as Record<string, Object>;
      expect(payloadOf(frame) === null).assertTrue();
    });

    // ========== 切片2: parseComputerAction 诚实三值 ==========

    it('executed_unknown_and_side_effect_true', 0, () => {
      const inner = JSON.parse(JSON.stringify({
        tool: 'computer_ssh_exec', success: false, executed: 'unknown',
        side_effect_possible: true, retry: 'never'
      })) as Record<string, Object>;
      const frame = JSON.parse(JSON.stringify({ type: 'computer_action', payload: inner })) as Record<string, Object>;
      const v = parseComputerAction('s1', frame);
      expect(v !== null).assertTrue();
      expect(v!.executed).assertEqual('unknown');
      expect(v!.sideEffectPossible === true).assertTrue();
      expect(v!.hostConfirm === null).assertTrue();
    });

    it('cached_hit_and_side_effect_false_explicit', 0, () => {
      const inner = JSON.parse(JSON.stringify({
        tool: 'computer_shell', success: true, cached: true,
        side_effect_possible: false, executed: false
      })) as Record<string, Object>;
      const frame = JSON.parse(JSON.stringify({ type: 'computer_action', payload: inner })) as Record<string, Object>;
      const v = parseComputerAction('s1', frame);
      expect(v!.cached).assertTrue();
      expect(v!.sideEffectPossible === false).assertTrue();
      expect(v!.executed).assertEqual('not_executed');
    });

    it('side_effect_undeclared_is_null', 0, () => {
      const inner = JSON.parse(JSON.stringify({ tool: 'computer_screenshot', success: true })) as Record<string, Object>;
      const frame = JSON.parse(JSON.stringify({ type: 'computer_action', payload: inner })) as Record<string, Object>;
      const v = parseComputerAction('s1', frame);
      expect(v!.sideEffectPossible === null).assertTrue();
    });

    // ========== 切片3: U1 主机确认卡复用成卡（与 chat:tool_result 同卡同源） ==========

    it('host_confirmation_card_parsed', 0, () => {
      const inner = JSON.parse(JSON.stringify({
        tool: 'computer_ssh_exec', success: false, needs_host_confirmation: true,
        host: 'h', port: 22, fingerprint: 'SHA256:abc', key_type: 'ssh-ed25519', agent_id: 'a1'
      })) as Record<string, Object>;
      const frame = JSON.parse(JSON.stringify({ type: 'computer_action', payload: inner })) as Record<string, Object>;
      const v = parseComputerAction('s1', frame);
      expect(v!.hostConfirm !== null).assertTrue();
      expect(v!.hostConfirm!.host).assertEqual('h');
      expect(v!.hostConfirm!.fingerprint).assertEqual('SHA256:abc');
    });

    // ========== 切片4: needs_credential 记 host（HM3 凭据卡消费） ==========

    it('needs_credential_records_host', 0, () => {
      const frame = JSON.parse(JSON.stringify({
        'type': 'computer_action',
        'tool': 'computer_ssh_exec',
        'needs_credential': true,
        'host': 'h2'
      })) as Record<string, Object>;
      const v = parseComputerAction('s1', frame);
      expect(v!.credentialHost).assertEqual('h2');
    });

    // ========== 切片5: 无 tool 载荷返回 null ==========


    // ========== 切片6: paused/controller 解析（HM1，加固批） ==========

    it('paused_and_controller_parsed', 0, () => {
      const inner = JSON.parse(JSON.stringify({
        tool: 'computer_wait', success: true, paused: true, controller: 'user'
      })) as Record<string, Object>;
      const frame = JSON.parse(JSON.stringify({ type: 'computer_action', payload: inner })) as Record<string, Object>;
      const v = parseComputerAction('s1', frame);
      expect(v!.paused === true).assertTrue();
      expect(v!.controller).assertEqual('user');
    });

    it('paused_undeclared_is_null', 0, () => {
      const inner = JSON.parse(JSON.stringify({ tool: 'computer_screenshot', success: true })) as Record<string, Object>;
      const frame = JSON.parse(JSON.stringify({ type: 'computer_action', payload: inner })) as Record<string, Object>;
      const v = parseComputerAction('s1', frame);
      expect(v!.paused === null).assertTrue();
      expect(v!.controller).assertEqual('');
    });

    it('payload_without_tool_returns_null', 0, () => {
      const inner = JSON.parse(JSON.stringify({ success: true })) as Record<string, Object>;
      const frame = JSON.parse(JSON.stringify({ type: 'computer_action', payload: inner })) as Record<string, Object>;
      expect(parseComputerAction('s1', frame) === null).assertTrue();
    });
  });
}
