/**
 * NeurovaAgentExtensionAbility - 智能体扩展组件（2026-12-01 HM-B，§8.6；框架胶水真机档）。
 *
 * 事实源（OpenHarmony 官方文档，API 24+）：
 * - 一个 Agent = 一个 AgentExtensionAbility 实例；名片在 agent_config.json 配置，
 *   经 AgentExtensionContext.agentCard 读取；
 * - 宿主（小艺）经 agentManager 发现/连接（系统接口），本端只当被编排的 Server；
 * - onData(proxy, data: string) 收宿主任务 → dispatchIntent → proxy.sendData 回执。
 *
 * 协议：任务 JSON {"intentName","params"}（parseAgentTask 校验）；回执
 * IntentResult JSON（buildAgentReply）。三技能与 HM-A 意图注册表单源
 * （问智星/记到智星/查智星记忆），执行依赖登录态——未登录结构化拒绝。
 */
import { AgentExtensionAbility, Want } from '@kit.AbilityKit';
import { common } from '@kit.AbilityKit';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { parseAgentTask, buildAgentReply } from './NeurovaAgentCard';
import { dispatchIntent } from '../intent/NeurovaIntentExecutor';
import { IntentResult } from '../intent/NeurovaIntents';

const TAG: string = 'NeurovaAgentExt';

export default class NeurovaAgentExtensionAbility extends AgentExtensionAbility {

  onCreate(want: Want): void {
    hilog.info(0x0000, TAG, `onCreate: ${want.abilityName ?? ''}`);
    // 名片由 agent_config.json 提供（this.context.agentCard 只读，框架装配）
  }

  onConnect(want: Want, proxy: common.AgentHostProxy): void {
    hilog.info(0x0000, TAG, `onConnect（宿主 ${want.bundleName ?? ''}）`);
    // 连接即上报能力名片摘要（宿主可立即发现技能面）
    proxy.sendData(JSON.stringify({ type: 'hello', skills: ['AskNeurova', 'SaveToNeurova', 'SearchNeurovaMemory'] }));
  }

  /**
   * 宿主任务入口：JSON 任务 → 参数校验（HM-A dispatchIntent 内含）→
   * 结构化回执。失败如实回 error（不吞不改，R2）。
   */
  onData(proxy: common.AgentHostProxy, data: string): void {
    const task = parseAgentTask(data);
    if (task === null) {
      proxy.sendData(buildAgentReply({
        intentName: '',
        status: 'error',
        answer: '任务格式非法（需要 {intentName, params} JSON）',
      }));
      return;
    }
    dispatchIntent(task.intentName, task.params)
      .then((result: IntentResult) => {
        proxy.sendData(buildAgentReply(result));
      })
      .catch((e: Error) => {
        hilog.error(0x0000, TAG, `意图执行失败: ${e.message}`);
        proxy.sendData(buildAgentReply({
          intentName: task.intentName,
          status: 'error',
          answer: `执行失败：${e.message}`,
        }));
      });
  }

  onDisconnect(want: Want): void {
    hilog.info(0x0000, TAG, 'onDisconnect');
  }

  onDestroy(): void {
    hilog.info(0x0000, TAG, 'onDestroy');
  }
}